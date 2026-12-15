"""Software Factory v1 tests — deterministic verification gate (#1030),
PR delivery & one-tap merge (#1031), and Factory metrics (#1032).

Run:  python3 -m unittest tests.boards_factory_test   (from charts/workspace/)
"""

import copy
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

try:
    import fcntl  # noqa: F401
except ImportError:  # pragma: no cover - platform shim
    import types
    _shim = types.ModuleType('fcntl')
    _shim.flock = lambda *a, **k: None
    _shim.lockf = lambda *a, **k: None
    _shim.LOCK_EX = _shim.LOCK_UN = _shim.LOCK_SH = _shim.LOCK_NB = 0
    _shim._kube_coder_shim = True
    sys.modules['fcntl'] = _shim

import safe_http  # noqa: E402
import server  # noqa: E402
from boards import factory, review, runs  # noqa: E402
from tests import board_fixtures as fx  # noqa: E402

BM = server.BoardsManager
BCM = server.BoardCredentialsManager
RM = server.BoardRunsManager
BRM = server.BoardReviewManager
BMM = server.BoardMetricsManager
CTM = server.ClaudeTaskManager


def J(obj, status=200, headers=None):
    return (status, headers or {}, json.dumps(obj).encode('utf-8'))


def issues(n, start=1):
    return [{'id': str(i), 'key': f'SUP-{i}',
             'fields': {'summary': f'Ticket {i}', 'description': 'body',
                        'status': {'name': 'Open'},
                        'priority': {'name': 'High'},
                        'labels': ['factory'],
                        'updated': f'2026-06-0{min(i, 9)}T00:00:00Z'}}
            for i in range(start, start + n)]


class FactoryPureTests(unittest.TestCase):
    def test_validate_factory_config_defaults_and_guards(self):
        cfg, errs = factory.validate_factory_config({}, has_workdir=False, isolate=False)
        self.assertEqual(errs, [])
        self.assertEqual(cfg, {'verify': False, 'max_check_retries': 2, 'deliver': 'branch'})

        cfg, errs = factory.validate_factory_config({}, has_workdir=True, isolate=True)
        self.assertEqual(errs, [])
        self.assertTrue(cfg['verify'])

        _, errs = factory.validate_factory_config({'verify': True}, has_workdir=False)
        self.assertTrue(any('workdir' in e for e in errs))

        _, errs = factory.validate_factory_config({'max_check_retries': 9}, has_workdir=True)
        self.assertTrue(any('max_check_retries' in e for e in errs))

        _, errs = factory.validate_factory_config({'max_check_retries': True}, has_workdir=True)
        self.assertTrue(any('max_check_retries' in e for e in errs))

        _, errs = factory.validate_factory_config({'deliver': 'pr'}, has_workdir=True, isolate=False)
        self.assertTrue(any('isolate' in e for e in errs))

        cfg, errs = factory.validate_factory_config({'deliver': 'pr'}, has_workdir=True, isolate=True)
        self.assertEqual(errs, [])
        self.assertEqual(cfg['deliver'], 'pr')

    def test_compact_verification_and_retry_decision(self):
        v_pass = factory.compact_verification({
            'state': 'passed', 'source': 'repo',
            'results': [{'name': 'test', 'kind': 'test', 'required': True,
                         'status': 'passed', 'exit_code': 0, 'duration_ms': 120}],
            'blocking_failures': [],
        }, attempt=1, max_retries=2)
        self.assertTrue(v_pass['first_pass'])
        self.assertEqual(factory.check_retry_decision(v_pass, retries_used=0, max_retries=2), 'pass')

        v_pass2 = factory.compact_verification({'state': 'passed', 'results': []}, attempt=2, max_retries=2)
        self.assertFalse(v_pass2['first_pass'])

        v_to = factory.compact_verification({
            'state': 'timed_out', 'source': 'repo',
            'results': [{'name': 'test', 'kind': 'test', 'required': True,
                         'status': 'timed_out', 'timed_out': True, 'tail': 'hung'}],
            'blocking_failures': [{'name': 'test', 'kind': 'test',
                                   'status': 'timed_out', 'timed_out': True, 'tail': 'hung'}],
        }, attempt=1, max_retries=2)
        self.assertFalse(v_to['first_pass'])
        self.assertEqual(factory.check_retry_decision(v_to, retries_used=0, max_retries=2), 'retry')
        self.assertEqual(factory.check_retry_decision(v_to, retries_used=2, max_retries=2), 'exhausted')
        prompt = factory.format_check_retry_prompt(v_to, attempt=1, max_retries=2)
        self.assertIn('TIMED OUT', prompt)
        self.assertIn('hung', prompt)

        v_none = factory.compact_verification({'state': 'none', 'results': []}, attempt=1)
        self.assertIsNone(v_none['first_pass'])
        self.assertEqual(factory.check_retry_decision(v_none, retries_used=0, max_retries=0), 'pass')

    def test_aggregate_factory_metrics(self):
        empty = factory.aggregate_factory_metrics([], runs=[])
        self.assertIsNone(empty['first_pass_check_rate'])
        self.assertIsNone(empty['check_pass_rate'])
        self.assertEqual(empty['in_flight'], 0)
        self.assertEqual(empty['shipped'], 0)

        entries = [
            {'state': 'verified', 'ok': True, 'first_pass': True, 'verification_state': 'passed'},
            {'state': 'verified', 'ok': True, 'first_pass': False, 'verification_state': 'passed'},
            {'state': 'verified', 'ok': False, 'first_pass': False, 'verification_state': 'timed_out'},
            {'state': 'pr_opened', 'ok': True},
            {'state': 'pr_merged', 'ok': True},
            {'state': 'approved', 'ok': True},
        ]
        live_runs = [
            {'status': 'running', 'counts': {'claimed': 1, 'working': 2, 'done': 3}},
            {'status': 'done', 'counts': {'working': 5}},
        ]
        m = factory.aggregate_factory_metrics(entries, runs=live_runs)
        self.assertEqual(m['verified_total'], 3)
        self.assertEqual(m['verified_first_pass'], 1)
        self.assertAlmostEqual(m['first_pass_check_rate'], 1 / 3)
        self.assertAlmostEqual(m['check_pass_rate'], 2 / 3)
        self.assertEqual(m['prs_opened'], 1)
        self.assertEqual(m['prs_merged'], 1)
        self.assertEqual(m['shipped'], 1)
        self.assertEqual(m['in_flight'], 3)


class OwedDeliveryTests(unittest.TestCase):
    """`factory.owed_delivery` — what a run still owes an item before its
    review card can be decided (#1058)."""

    RUN = {'status': 'running', 'verify': True, 'workdir': '/repo',
           'isolate': True, 'deliver': 'pr'}

    def owed(self, run_over=None, **row):
        run = dict(self.RUN, **(run_over or {}))
        return factory.owed_delivery(run, dict({'state': 'working'}, **row))

    def test_stages_in_order(self):
        self.assertEqual(self.owed(), 'agent')
        self.assertEqual(self.owed(disposition='completed'), 'checks')
        passed = {'state': 'passed'}
        self.assertEqual(self.owed(disposition='completed', verification=passed), 'pr')
        self.assertIsNone(self.owed(disposition='completed', verification=passed,
                                    pr={'number': 1}))

    def test_check_retry_still_owes_checks(self):
        # The agent is fixing a failed check: its disposition was parked.
        self.assertEqual(self.owed(awaiting_check_retry=True,
                                   pre_verify_disposition='needs_review',
                                   verification={'state': 'failed'}), 'checks')

    def test_exhausted_checks_owe_nothing(self):
        self.assertIsNone(self.owed(disposition='completed',
                                    verification={'state': 'failed'}))

    def test_dispositions_without_delivery_are_decidable_at_once(self):
        for disp in ('blocked', 'needs_rescoping', 'rejected', 'failed'):
            self.assertIsNone(self.owed(disposition=disp), disp)

    def test_no_checks_or_pr_owes_nothing(self):
        self.assertIsNone(self.owed({'verify': False, 'deliver': 'branch'},
                                    disposition='completed'))
        self.assertIsNone(self.owed({'workdir': ''}, disposition='completed'))

    def test_verify_only_and_pr_only(self):
        self.assertIsNone(self.owed({'deliver': 'branch'}, disposition='completed',
                                    verification={'state': 'none'}))
        self.assertEqual(self.owed({'verify': False}, disposition='completed'), 'pr')

    def test_a_stopped_run_or_released_item_owes_nothing(self):
        self.assertIsNone(self.owed({'status': 'stopped'}, disposition='completed'))
        self.assertIsNone(self.owed(disposition='completed', state='done'))
        self.assertIsNone(factory.owed_delivery(None, {'state': 'working'}))
        self.assertIsNone(factory.owed_delivery(self.RUN, None))


class VerificationGateIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='kc-factory-')
        self.repo_dir = os.path.join(self.tmp, 'repo')
        os.makedirs(self.repo_dir, exist_ok=True)
        self.patches = [
            mock.patch.object(BM, 'HOME_ROOT', self.tmp),
            mock.patch.object(BCM, 'HOME_ROOT', self.tmp),
            mock.patch.object(safe_http, 'is_safe_url', lambda *a, **k: True),
            mock.patch.object(RM, '_spawn_driver', lambda *a, **k: None),
            mock.patch.object(CTM, 'TASKS_DIR', os.path.join(self.tmp, 'tasks')),
            mock.patch.object(CTM, 'token_health', lambda: (True, '')),
            mock.patch.object(CTM, 'count_live_tasks', lambda: 0),
            mock.patch.object(server.WorktreeManager, 'check_run_workdir',
                              classmethod(lambda cls, wd, **k: (wd, ''))),
            mock.patch.object(server.WorktreeManager, 'clamp_run_items',
                              classmethod(lambda cls, bid, wd, items: (items, 0, ''))),
            mock.patch.object(server.FeedManager, 'emit',
                              classmethod(lambda cls, *a, **k: {'id': 'f1', **k})),
        ]
        for p in self.patches:
            p.start()
        BCM.set('JIRA_TOKEN', 'tok', username='u@e.com', fmt='basic')
        cfg = copy.deepcopy(fx.JIRA)
        cfg['id'] = 'factory-jira'
        cfg['credential_ref'] = '@board-creds/JIRA_TOKEN'
        self.cfg, err = BM.create_or_update(cfg)
        self.assertIsNone(err)
        self.items = issues(1)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _start_run(self, *, mode='propose', max_check_retries=2, verify=True,
                   deliver='branch'):
        payload = {
            'mode': mode,
            'workdir': self.repo_dir,
            'isolate': True,
            'verify': verify,
            'max_check_retries': max_check_retries,
            'deliver': deliver,
        }
        with mock.patch.object(safe_http, 'fetch',
                               return_value=J({'issues': self.items, 'isLast': True})):
            run, err = RM.create(self.cfg, payload)
        self.assertIsNone(err)
        with mock.patch.object(CTM, 'create_task',
                               return_value={'task_id': 'task-1', 'status': 'running'}):
            RM._dispatch(run['id'])
        # Agent reports completed disposition.
        RM.note_disposition(run['id'], '1', 'completed', reason='implemented fix')
        return run['id']

    def test_first_pass_verification_records_evidence_and_metric(self):
        run_id = self._start_run()
        passed = {
            'state': 'passed', 'source': 'repo',
            'results': [{'name': 'test', 'kind': 'test', 'required': True,
                         'status': 'passed', 'exit_code': 0, 'duration_ms': 55, 'tail': 'ok'}],
            'blocking_failures': [],
        }
        with mock.patch.object(CTM, 'task_status', return_value='waiting-for-input'), \
                mock.patch.object(CTM, 'run_checks', return_value=(passed, None, 200)):
            RM._reap(run_id)

        run = RM.get(run_id)
        row = run['items']['1']
        self.assertEqual(row['state'], 'done')
        self.assertEqual(row['disposition'], 'completed')
        self.assertEqual(row['verification']['state'], 'passed')
        self.assertTrue(row['verification']['first_pass'])
        self.assertIsNone(RM._leases(self.cfg['id']).owner('1'))

        metrics = BMM.for_board(self.cfg['id'])
        self.assertEqual(metrics['verified_total'], 1)
        self.assertEqual(metrics['verified_first_pass'], 1)
        self.assertEqual(metrics['first_pass_check_rate'], 1.0)

    def test_fail_then_retry_then_pass(self):
        run_id = self._start_run(max_check_retries=2)
        failed = {
            'state': 'failed', 'source': 'repo',
            'results': [{'name': 'pytest', 'kind': 'test', 'required': True,
                         'status': 'failed', 'exit_code': 1, 'duration_ms': 40,
                         'tail': 'AssertionError: expected 2 got 1'}],
            'blocking_failures': [{'name': 'pytest', 'kind': 'test',
                                   'status': 'failed', 'exit_code': 1,
                                   'tail': 'AssertionError: expected 2 got 1'}],
        }
        passed = {
            'state': 'passed', 'source': 'repo',
            'results': [{'name': 'pytest', 'kind': 'test', 'required': True,
                         'status': 'passed', 'exit_code': 0, 'duration_ms': 42, 'tail': 'ok'}],
            'blocking_failures': [],
        }
        sent = []

        def fake_followup(tid, msg):
            sent.append((tid, msg))
            return ({'task_id': tid, 'status': 'running'}, None)

        with mock.patch.object(CTM, 'task_status', return_value='waiting-for-input'), \
                mock.patch.object(CTM, 'run_checks', return_value=(failed, None, 200)), \
                mock.patch.object(CTM, 'send_followup', side_effect=fake_followup):
            RM._reap(run_id)

        # Item stayed working with lease held and check_retries incremented.
        run = RM.get(run_id)
        row = run['items']['1']
        self.assertEqual(row['state'], 'working')
        self.assertEqual(row['check_retries'], 1)
        self.assertTrue(row['awaiting_check_retry'])
        self.assertIsNotNone(RM._leases(self.cfg['id']).owner('1'))
        self.assertEqual(len(sent), 1)
        self.assertIn('AssertionError', sent[0][1])

        # Agent finishes fix (even without re-calling board_report) and checks pass.
        with mock.patch.object(CTM, 'task_status', return_value='waiting-for-input'), \
                mock.patch.object(CTM, 'run_checks', return_value=(passed, None, 200)):
            RM._reap(run_id)

        run = RM.get(run_id)
        row = run['items']['1']
        self.assertEqual(row['state'], 'done')
        self.assertEqual(row['disposition'], 'completed')
        self.assertEqual(row['verification']['state'], 'passed')
        self.assertEqual(row['verification']['attempt'], 2)
        self.assertFalse(row['verification']['first_pass'])

        metrics = BMM.for_board(self.cfg['id'])
        self.assertEqual(metrics['verified_total'], 1)
        self.assertEqual(metrics['verified_first_pass'], 0)
        self.assertEqual(metrics['first_pass_check_rate'], 0.0)

    def test_timeout_exhausts_retries_and_routes_to_review_not_completed(self):
        run_id = self._start_run(mode='propose', max_check_retries=0)
        timed_out = {
            'state': 'timed_out', 'source': 'repo',
            'results': [{'name': 'e2e', 'kind': 'test', 'required': True,
                         'status': 'timed_out', 'timed_out': True, 'tail': 'hung 300s'}],
            'blocking_failures': [{'name': 'e2e', 'kind': 'test',
                                   'status': 'timed_out', 'timed_out': True, 'tail': 'hung 300s'}],
        }
        with mock.patch.object(CTM, 'task_status', return_value='waiting-for-input'), \
                mock.patch.object(CTM, 'run_checks', return_value=(timed_out, None, 200)):
            RM._reap(run_id)

        run = RM.get(run_id)
        row = run['items']['1']
        self.assertEqual(row['state'], 'done')
        self.assertEqual(row['disposition'], 'needs_review')
        self.assertIn('timed out', row['reason'].lower())

        rec = BRM.get(self.cfg['id'], '1')
        self.assertIsNotNone(rec)
        self.assertEqual(rec['state'], 'pending')
        self.assertEqual(rec['disposition'], 'needs_review')
        self.assertEqual(rec['verification']['state'], 'timed_out')

    def test_autonomous_mode_fails_on_exhausted_checks(self):
        run_id = self._start_run(mode='autonomous', max_check_retries=0)
        failed = {
            'state': 'failed', 'source': 'repo',
            'results': [{'name': 'build', 'kind': 'build', 'required': True,
                         'status': 'failed', 'exit_code': 2, 'tail': 'compile err'}],
            'blocking_failures': [{'name': 'build', 'kind': 'build',
                                   'status': 'failed', 'exit_code': 2, 'tail': 'compile err'}],
        }
        with mock.patch.object(CTM, 'task_status', return_value='waiting-for-input'), \
                mock.patch.object(CTM, 'run_checks', return_value=(failed, None, 200)):
            RM._reap(run_id)

        run = RM.get(run_id)
        row = run['items']['1']
        self.assertEqual(row['state'], 'failed')
        self.assertIn('build', row['error'])

    def test_no_confirmed_checks_passes_without_inflating_rate(self):
        run_id = self._start_run()
        none_res = {'state': 'none', 'source': 'none', 'results': [], 'blocking_failures': []}
        with mock.patch.object(CTM, 'task_status', return_value='waiting-for-input'), \
                mock.patch.object(CTM, 'run_checks', return_value=(none_res, None, 200)):
            RM._reap(run_id)

        run = RM.get(run_id)
        self.assertEqual(run['items']['1']['state'], 'done')
        metrics = BMM.for_board(self.cfg['id'])
        self.assertEqual(metrics['verified_total'], 0)
        self.assertIsNone(metrics['first_pass_check_rate'])


class PRDeliveryAndMergeTests(VerificationGateIntegrationTests):
    def test_pr_delivery_opens_pr_and_one_tap_merge_closes_loop(self):
        run_id = self._start_run(mode='propose', deliver='pr')
        # Stage a tracker comment action as well.
        item = {'id': '1', 'key': 'SUP-1', 'title': 'Ticket 1', 'url': '',
                'body': 'body', 'status': {'normalized': 'OPEN', 'raw': 'Open'},
                'priority': {'normalized': 'HIGH', 'raw': 'High'},
                'tags': ['factory'], 'updated_at': '2026-06-01T00:00:00Z'}
        BRM.stage(self.cfg, item, 'comment', {'body': 'Fixed in PR'},
                  run_id=run_id, task_id='task-1', preview='Fixed in PR')

        passed = {
            'state': 'passed', 'source': 'repo',
            'results': [{'name': 'test', 'kind': 'test', 'required': True,
                         'status': 'passed', 'exit_code': 0, 'duration_ms': 30, 'tail': 'ok'}],
            'blocking_failures': [],
        }
        fake_pub = mock.MagicMock()
        fake_pub.publish_factory_pr.return_value = {
            'number': 42, 'url': 'https://github.com/acme/repo/pull/42',
            'repo': 'acme/repo', 'state': 'open', 'draft': False,
            'head_sha': 'abc1234567890',
        }
        fake_pub.github.merge_pr.return_value = {
            'merged': True, 'sha': 'merge999', 'already_merged': False, 'message': 'Merged',
        }

        with mock.patch.object(CTM, 'task_status', return_value='waiting-for-input'), \
                mock.patch.object(CTM, 'run_checks', return_value=(passed, None, 200)), \
                mock.patch.object(server, 'build_publisher', return_value=fake_pub):
            RM._reap(run_id)

        run = RM.get(run_id)
        row = run['items']['1']
        self.assertEqual(row['state'], 'done')
        self.assertEqual(row['pr']['number'], 42)
        self.assertEqual(row['pr']['head_sha'], 'abc1234567890')

        rec = BRM.get(self.cfg['id'], '1')
        self.assertEqual(rec['state'], 'pending')
        self.assertEqual(rec['pr']['number'], 42)
        self.assertEqual(rec['verification']['state'], 'passed')

        metrics = BMM.for_board(self.cfg['id'])
        self.assertEqual(metrics['prs_opened'], 1)
        self.assertEqual(metrics['prs_merged'], 0)

        # Stale head_sha MUST be refused (409 / stale) without merging.
        with mock.patch.object(safe_http, 'fetch',
                               return_value=J({'issues': self.items, 'isLast': True})), \
                mock.patch.object(server, 'build_publisher', return_value=fake_pub):
            res, err = BRM.approve(
                self.cfg, '1', content_hash=rec['content_hash'],
                approval_id='appr-stale-sha-1', merge_pr=True,
                pr_head_sha='deadbeef')
        self.assertIsNone(res)
        self.assertEqual(err.code, 'stale')
        fake_pub.github.merge_pr.assert_not_called()

        # Matching head_sha merges PR + fires staged tracker write.
        with mock.patch.object(safe_http, 'fetch',
                               return_value=J({'issues': self.items, 'isLast': True})), \
                mock.patch.object(BM, 'run_action', return_value=({'ok': True}, None)) as run_act, \
                mock.patch.object(server, 'build_publisher', return_value=fake_pub):
            res, err = BRM.approve(
                self.cfg, '1', content_hash=rec['content_hash'],
                approval_id='appr-merge-ok-1', merge_pr=True,
                pr_head_sha='abc1234567890', merge_method='squash')
        self.assertIsNone(err)
        self.assertFalse(res['replayed'])
        self.assertTrue(res['result']['ok'])
        self.assertTrue(res['result']['pr_merge']['merged'])
        fake_pub.github.merge_pr.assert_called_once_with(
            'acme/repo', 42, head_sha='abc1234567890', method='squash')
        run_act.assert_called_once()

        # Replay of the same approval_id does NOT merge again.
        with mock.patch.object(safe_http, 'fetch',
                               return_value=J({'issues': self.items, 'isLast': True})), \
                mock.patch.object(server, 'build_publisher', return_value=fake_pub):
            replay_res, replay_err = BRM.approve(
                self.cfg, '1', content_hash=rec['content_hash'],
                approval_id='appr-merge-ok-1', merge_pr=True,
                pr_head_sha='abc1234567890')
        self.assertIsNone(replay_err)
        self.assertTrue(replay_res['replayed'])
        self.assertEqual(fake_pub.github.merge_pr.call_count, 1)

        final_rec = BRM.get(self.cfg['id'], '1')
        self.assertTrue(final_rec['pr']['merged'])
        self.assertEqual(final_rec['pr']['state'], 'merged')
        self.assertIn('PR #42 merged', server.boards.outcome.result_line(row, final_rec))

        metrics = BMM.for_board(self.cfg['id'])
        self.assertEqual(metrics['prs_merged'], 1)
        self.assertEqual(metrics['shipped'], 1)

    def test_pr_merge_failure_skips_tracker_writes_and_marks_partial(self):
        run_id = self._start_run(mode='propose', deliver='pr')
        item = {'id': '1', 'key': 'SUP-1', 'title': 'Ticket 1', 'url': '',
                'body': 'body', 'status': {'normalized': 'OPEN', 'raw': 'Open'},
                'priority': {'normalized': 'HIGH', 'raw': 'High'},
                'tags': ['factory'], 'updated_at': '2026-06-01T00:00:00Z'}
        BRM.stage(self.cfg, item, 'comment', {'body': 'Done'},
                  run_id=run_id, task_id='task-1', preview='Done')

        fake_pub = mock.MagicMock()
        fake_pub.publish_factory_pr.return_value = {
            'number': 43, 'url': 'https://github.com/acme/repo/pull/43',
            'repo': 'acme/repo', 'state': 'open', 'draft': False,
            'head_sha': 'sha43',
        }
        fake_pub.github.merge_pr.side_effect = RuntimeError('merge conflict')

        with mock.patch.object(CTM, 'task_status', return_value='waiting-for-input'), \
                mock.patch.object(CTM, 'run_checks',
                                  return_value=({'state': 'none', 'results': []}, None, 200)), \
                mock.patch.object(server, 'build_publisher', return_value=fake_pub):
            RM._reap(run_id)

        rec = BRM.get(self.cfg['id'], '1')
        with mock.patch.object(safe_http, 'fetch',
                               return_value=J({'issues': self.items, 'isLast': True})), \
                mock.patch.object(BM, 'run_action') as run_act, \
                mock.patch.object(server, 'build_publisher', return_value=fake_pub):
            res, err = BRM.approve(
                self.cfg, '1', content_hash=rec['content_hash'],
                approval_id='appr-merge-fail-1', merge_pr=True,
                pr_head_sha='sha43')
        self.assertIsNone(err)
        self.assertFalse(res['result']['ok'])
        self.assertEqual(res['result']['status'], 'partial')
        run_act.assert_not_called()
        after = BRM.get(self.cfg['id'], '1')
        self.assertEqual(after['state'], 'partial')
        self.assertFalse(after['pr']['merged'])
        self.assertIn('merge conflict', after['pr']['merge_error'])

    def test_pr_delivery_failure_routes_to_review(self):
        run_id = self._start_run(mode='propose', deliver='pr_draft')
        fake_pub = mock.MagicMock()
        fake_pub.publish_factory_pr.side_effect = RuntimeError('no changes to propose')

        with mock.patch.object(CTM, 'task_status', return_value='waiting-for-input'), \
                mock.patch.object(CTM, 'run_checks',
                                  return_value=({'state': 'none', 'results': []}, None, 200)), \
                mock.patch.object(server, 'build_publisher', return_value=fake_pub):
            RM._reap(run_id)

        row = RM.get(run_id)['items']['1']
        self.assertEqual(row['disposition'], 'needs_review')
        self.assertIn('no changes', row['reason'])
        rec = BRM.get(self.cfg['id'], '1')
        self.assertEqual(rec['state'], 'pending')
        self.assertIn('no changes', rec['reason'])

    def _write_task_meta(self, task_id, *, status, tmux_session):
        task_dir = os.path.join(CTM.TASKS_DIR, task_id)
        os.makedirs(task_dir, exist_ok=True)
        meta = {
            'task_id': task_id,
            'workdir': self.repo_dir,
            'status': status,
            'tmux_session': tmux_session,
            'worktree': {
                'path': self.repo_dir,
                'branch': 'kc/b-acme-1',
                'repo_root': self.repo_dir,
            },
        }
        with open(os.path.join(task_dir, 'task.json'), 'w', encoding='utf-8') as f:
            json.dump(meta, f)
        return meta

    def test_pr_delivery_ends_idle_build_session_and_passes_real_publish_idle_gate(self):
        run_id = self._start_run(mode='autonomous', deliver='pr')
        session = 'kube-coder-task-1'
        self._write_task_meta('task-1', status='waiting-for-input', tmux_session=session)
        live_sessions = {session}

        def fake_tmux(argv, *a, **k):
            if argv[:2] == ['tmux', 'list-sessions']:
                return mock.Mock(returncode=0, stdout='\n'.join(sorted(live_sessions)) + '\n', stderr='')
            if argv[:2] == ['tmux', 'kill-session']:
                live_sessions.discard(argv[-1].lstrip('='))
                return mock.Mock(returncode=0, stdout='', stderr='')
            return mock.Mock(returncode=0, stdout='', stderr='')

        def real_idle_then_pr(task_id, **kw):
            meta = CTM.read_meta(task_id)
            server._publish_idle(meta)
            return {
                'number': 91, 'url': 'https://github.com/acme/repo/pull/91',
                'repo': 'acme/repo', 'state': 'open', 'draft': False,
                'head_sha': 'sha91',
            }

        fake_pub = mock.MagicMock()
        fake_pub.publish_factory_pr.side_effect = real_idle_then_pr

        with mock.patch('server.subprocess.run', side_effect=fake_tmux), \
                mock.patch('task_manager.subprocess.run', side_effect=fake_tmux), \
                mock.patch.object(CTM, 'task_status', return_value='waiting-for-input'), \
                mock.patch.object(CTM, 'run_checks',
                                  return_value=({'state': 'none', 'results': []}, None, 200)), \
                mock.patch.object(server.WorktreeManager, 'snapshot_async', lambda *a, **k: None), \
                mock.patch.object(server, 'build_publisher', return_value=fake_pub):
            RM._reap(run_id)

        row = RM.get(run_id)['items']['1']
        self.assertEqual(row['state'], 'done', row.get('error'))
        self.assertEqual(row['pr']['number'], 91)
        self.assertNotIn(session, live_sessions)
        self.assertEqual(CTM.read_meta('task-1')['status'], 'completed')

    def test_complete_for_publish_never_kills_running_build(self):
        from publish_git import PublishError

        session = 'kube-coder-task-running'
        meta = self._write_task_meta('task-running', status='running', tmux_session=session)
        live_sessions = {session}

        def fake_tmux(argv, *a, **k):
            if argv[:2] == ['tmux', 'list-sessions']:
                return mock.Mock(returncode=0, stdout='\n'.join(sorted(live_sessions)) + '\n', stderr='')
            if argv[:2] == ['tmux', 'kill-session']:
                live_sessions.discard(argv[-1].lstrip('='))
                return mock.Mock(returncode=0, stdout='', stderr='')
            return mock.Mock(returncode=0, stdout='', stderr='')

        with mock.patch('server.subprocess.run', side_effect=fake_tmux), \
                mock.patch('task_manager.subprocess.run', side_effect=fake_tmux):
            CTM.complete_for_publish('task-running')
            self.assertIn(session, live_sessions)
            self.assertEqual(CTM.read_meta('task-running')['status'], 'running')
            with self.assertRaises(PublishError) as cm:
                server._publish_idle(meta)
            self.assertEqual(cm.exception.code, 'writer_active')

    def test_complete_for_publish_cleans_lingering_shell_on_completed_build(self):
        session = 'kube-coder-task-done'
        meta = self._write_task_meta('task-done', status='completed', tmux_session=session)
        live_sessions = {session}

        def fake_tmux(argv, *a, **k):
            if argv[:2] == ['tmux', 'list-sessions']:
                return mock.Mock(returncode=0, stdout='\n'.join(sorted(live_sessions)) + '\n', stderr='')
            if argv[:2] == ['tmux', 'kill-session']:
                live_sessions.discard(argv[-1].lstrip('='))
                return mock.Mock(returncode=0, stdout='', stderr='')
            return mock.Mock(returncode=0, stdout='', stderr='')

        with mock.patch('server.subprocess.run', side_effect=fake_tmux), \
                mock.patch('task_manager.subprocess.run', side_effect=fake_tmux):
            CTM.complete_for_publish('task-done')
            self.assertNotIn(session, live_sessions)
            server._publish_idle(meta)


class GitHubMergeUnitTests(unittest.TestCase):
    def test_merge_pr_guards_and_undraft(self):
        from publish_github import GitHub
        from publish_git import PublishError

        gh = GitHub()
        calls = []

        def fake_request(path, body=None, method=None):
            calls.append((method or ('POST' if body is not None else 'GET'), path, body))
            if path == 'repos/acme/repo/pulls/7':
                return {
                    'number': 7, 'html_url': 'https://github.com/acme/repo/pull/7',
                    'state': 'open', 'draft': True, 'merged': False,
                    'head': {'sha': 'head777'}, 'node_id': 'PR_node7',
                    'mergeable': True, 'mergeable_state': 'clean',
                }
            if path == 'graphql':
                return {'data': {'markPullRequestReadyForReview': {'pullRequest': {'isDraft': False}}}}
            if path == 'repos/acme/repo/pulls/7/merge':
                return {'merged': True, 'sha': 'merged777', 'message': 'Pull Request successfully merged'}
            raise AssertionError(f'unexpected path: {path}')

        with mock.patch.object(gh, 'request', side_effect=fake_request):
            with self.assertRaises(PublishError) as cm:
                gh.merge_pr('acme/repo', 7, head_sha='wrongsha')
            self.assertEqual(cm.exception.code, 'stale')

            res = gh.merge_pr('acme/repo', 7, head_sha='head777', method='squash')
            self.assertTrue(res['merged'])
            self.assertEqual(res['sha'], 'merged777')
            methods_paths = [(m, p) for m, p, _ in calls]
            self.assertIn(('POST', 'graphql'), methods_paths)
            self.assertIn(('PUT', 'repos/acme/repo/pulls/7/merge'), methods_paths)


if __name__ == '__main__':
    unittest.main()
