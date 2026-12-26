"""Scheduled triggers when the chart withheld the CronJob grant (#1115).

With rbac.scheduledTriggers=false the workspace ServiceAccount holds no
cronjobs grant and only the chart's KC_SCHEDULED_TRIGGERS=0 tells the server
so. Every kubectl call the schedule code makes would then come back Forbidden.
What matters is that the server refuses up front with the reason, saves no
trigger that has no timer behind it, and leaves kubectl alone, including the
boot-time reconcile. Unset has to mean on, since that is the chart default and
the only state a workspace on an older chart can be in.

kubectl is stubbed. Any call at all while the feature is off is a failure.

Run:  python3 -m unittest tests.scheduled_triggers_gate_test   (from charts/workspace/)
"""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# The sibling suite's fixtures: temp trigger dirs, a fixed identity, and the
# fcntl shim + sys.path setup that importing server needs.
from cron_internal_url_test import _Base, server  # noqa: E402
import cron_manager  # noqa: E402  (bound by server's import; the keeper push lives here)


class _NoKubectl:
    """subprocess.run stand-in that records every call it gets."""

    def __init__(self):
        self.calls = []

    def __call__(self, argv, **kw):
        self.calls.append(argv)

        class R:
            returncode = 0
            stdout = ''
            stderr = ''
        return R()


class SwitchTests(unittest.TestCase):
    def test_unset_means_on(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('KC_SCHEDULED_TRIGGERS', None)
            self.assertTrue(server.CronManager.schedules_enabled())

    def test_chart_values(self):
        for value, want in (('1', True), ('0', False)):
            with mock.patch.dict(os.environ, {'KC_SCHEDULED_TRIGGERS': value}):
                self.assertIs(server.CronManager.schedules_enabled(), want)


class DisabledTests(_Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, {'KC_SCHEDULED_TRIGGERS': '0'})
        p.start()
        self.addCleanup(p.stop)
        self.kube = _NoKubectl()
        p = mock.patch.object(server.subprocess, 'run', self.kube)
        p.start()
        self.addCleanup(p.stop)

    def test_cron_create_is_refused_with_the_reason_and_saves_nothing(self):
        cfg, err = server.CronManager.create_or_update(
            {'id': 'nightly', 'schedule': '0 3 * * *', 'prompt_template': 'tidy up'})
        self.assertIsNone(cfg)
        self.assertEqual(err, server.CronManager.SCHEDULES_DISABLED)
        self.assertIn('rbac.scheduledTriggers=false', err)
        self.assertEqual(os.listdir(server.CronManager.CRONS_DIR), [])
        self.assertEqual(self.kube.calls, [])

    def test_page_watch_create_is_refused_before_fetching_the_page(self):
        def fetch(*a, **k):
            raise AssertionError('fetched a page for a watch that cannot be scheduled')
        cfg, err = server.PageWatchManager.create_or_update(
            {'id': 'docs', 'url': 'https://example.com/status', 'schedule': '*/10 * * * *',
             'prompt_template': 'something changed'}, fetch=fetch)
        self.assertIsNone(cfg)
        self.assertEqual(err, server.CronManager.SCHEDULES_DISABLED)
        self.assertEqual(os.listdir(server.PageWatchManager.PAGE_WATCHES_DIR), [])
        self.assertEqual(self.kube.calls, [])

    def test_run_now_is_refused_without_creating_a_job(self):
        self.write_cron()
        ok, msg = server.CronManager.run_now('nightly')
        self.assertFalse(ok)
        self.assertEqual(msg, server.CronManager.SCHEDULES_DISABLED)
        self.assertEqual(self.kube.calls, [])

    def test_boot_reconcile_does_not_touch_kubectl(self):
        # A trigger saved before the grant was withdrawn would otherwise cost a
        # Forbidden `kubectl get` (and an apply attempt) on every boot.
        self.write_cron()
        self.write_watch()
        self.assertEqual(server.CronManager.reconcile_internal_url(), 0)
        self.assertEqual(self.kube.calls, [])


class EnabledTests(_Base):
    def test_cron_create_still_applies_the_cronjob(self):
        kube = _NoKubectl()
        with mock.patch.dict(os.environ, {'KC_SCHEDULED_TRIGGERS': '1'}), \
                mock.patch.object(server.subprocess, 'run', kube), \
                mock.patch.object(cron_manager, '_push_triggers_to_keeper', lambda *a, **k: None):
            cfg, err = server.CronManager.create_or_update(
                {'id': 'nightly', 'schedule': '0 3 * * *', 'prompt_template': 'tidy up'})
        self.assertIsNone(err)
        self.assertEqual(cfg['id'], 'nightly')
        self.assertIn(['kubectl', 'apply', '-f', '-'], [c[:4] for c in kube.calls])


if __name__ == '__main__':
    unittest.main()
