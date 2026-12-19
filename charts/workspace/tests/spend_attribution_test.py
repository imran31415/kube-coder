"""Tests for Agent Spend attribution (#573, Phase 3)."""

import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from http.server import HTTPServer
from unittest import mock

_WORKSPACE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if _WORKSPACE_DIR not in sys.path:
    sys.path.insert(0, _WORKSPACE_DIR)

import spend_attribution as sa
import token_usage as tu


def _epoch(day: str, hour: int = 12) -> float:
    return datetime.fromisoformat(f'{day}T{hour:02d}:00:00+00:00').timestamp()


def _usage(model: str, inp: int = 0, cache_read: int = 0,
           cache_write: int = 0, out: int = 0, records: int = 1):
    return {
        'schema': tu.SCHEMA_VERSION,
        'input': inp,
        'cache_read': cache_read,
        'cache_write': cache_write,
        'output': out,
        'records': records,
        'by_model': {
            model: {
                'input': inp,
                'cache_read': cache_read,
                'cache_write': cache_write,
                'output': out,
                'records': records,
            },
        },
    }


PROJECTS = [
    {'id': 'home', 'name': 'Home', 'workdirs': ['/home/dev']},
    {'id': 'kube-coder', 'name': 'Kube Coder', 'workdirs': ['/home/dev/kube-coder']},
    {'id': 'other-app', 'name': 'Other App', 'workdirs': ['/home/dev/other-app']},
]


class ResolveProjectTest(unittest.TestCase):
    def test_stamped_project_id_wins_over_workdir(self):
        pid, pname, unattr = sa.resolve_project(
            {'project_id': 'other-app', 'workdir': '/home/dev/kube-coder'},
            PROJECTS,
        )
        self.assertEqual((pid, pname, unattr), ('other-app', 'Other App', False))

    def test_longest_workdir_prefix_wins(self):
        # /home/dev/kube-coder/charts matches both /home/dev and /home/dev/kube-coder;
        # the more specific project must win.
        pid, pname, unattr = sa.resolve_project(
            {'project_id': '', 'workdir': '/home/dev/kube-coder/charts'},
            PROJECTS,
        )
        self.assertEqual((pid, pname, unattr), ('kube-coder', 'Kube Coder', False))

    def test_outside_any_project_lands_in_unattributed(self):
        pid, pname, unattr = sa.resolve_project(
            {'project_id': '', 'workdir': '/tmp/scratch'},
            PROJECTS,
        )
        self.assertEqual(
            (pid, pname, unattr),
            (sa.UNATTRIBUTED_PROJECT_ID, sa.UNATTRIBUTED_PROJECT_NAME, True),
        )

    def test_custom_workdir_matcher_attributes_linked_worktree(self):
        def matcher(wd, pws):
            return wd.startswith('/home/dev/.worktrees/kube-coder/') and '/home/dev/kube-coder' in pws

        pid, pname, unattr = sa.resolve_project(
            {'project_id': '', 'workdir': '/home/dev/.worktrees/kube-coder/feat-x'},
            PROJECTS,
            workdir_matcher=matcher,
        )
        self.assertEqual((pid, pname, unattr), ('kube-coder', 'Kube Coder', False))


class BuildAttributionTest(unittest.TestCase):
    def setUp(self):
        self.threads = [
            {
                'kind': 'thread',
                'id': 'th-1',
                'title': 'Plan Phase 3',
                'project_id': 'kube-coder',
                'workdir': '',
                'assistant': 'claude',
                'coverage': tu.COVERAGE_MEASURED,
                'timestamp': _epoch('2026-12-19', 10),
                'day': '2026-12-19',
                # 100k input ($0.30) + 20k output ($0.30) = $0.60
                'usage': _usage('claude-sonnet-4-6', inp=100_000, out=20_000),
            },
            {
                'kind': 'thread',
                'id': 'th-2',
                'title': 'Gemini chat',
                'project_id': 'other-app',
                'workdir': '',
                'assistant': 'antigravity',
                'coverage': tu.COVERAGE_MEASURED,
                'timestamp': _epoch('2026-12-18', 15),
                'day': '2026-12-18',
                # 1M input ($1.25) = $1.25
                'usage': _usage('gemini-2.5-pro', inp=1_000_000),
            },
        ]
        self.tasks = [
            {
                'kind': 'build',
                'id': 'task-kc',
                'title': 'Build pricing module',
                'project_id': '',
                'workdir': '/home/dev/kube-coder/charts/workspace',
                'assistant': 'claude',
                'coverage': tu.COVERAGE_MEASURED,
                'timestamp': _epoch('2026-12-19', 14),
                'day': '2026-12-19',
                # 200k input ($1.00) + 1M cache_read ($0.50) + 50k output ($1.25) = $2.75
                'usage': _usage('claude-opus-4-6', inp=200_000, cache_read=1_000_000, out=50_000),
            },
            {
                'kind': 'build',
                'id': 'task-unattr',
                'title': 'Scratch script',
                'project_id': '',
                'workdir': '/tmp/one-off',
                'assistant': 'claude',
                'coverage': tu.COVERAGE_MEASURED,
                'timestamp': _epoch('2026-12-10', 9),
                'day': '2026-12-10',
                # 500k input ($0.50) on haiku-4-5
                'usage': _usage('claude-haiku-4-5-20251001', inp=500_000),
            },
            {
                'kind': 'build',
                'id': 'task-codex',
                'title': 'Codex build',
                'project_id': 'other-app',
                'workdir': '/home/dev/other-app',
                'assistant': 'codex',
                'coverage': tu.COVERAGE_NOT_INSTRUMENTED,
                'timestamp': _epoch('2026-12-19', 16),
                'day': '2026-12-19',
                'usage': None,
            },
            {
                'kind': 'build',
                'id': 'task-nosess',
                'title': 'Legacy Claude build',
                'project_id': 'kube-coder',
                'workdir': '/home/dev/kube-coder',
                'assistant': 'claude',
                'coverage': tu.COVERAGE_NO_SESSION,
                'timestamp': None,
                'day': sa.UNKNOWN_DAY,
                'usage': None,
            },
        ]

    def test_reconciles_totals_across_every_dimension(self):
        res = sa.build_attribution(self.threads, self.tasks, PROJECTS)
        self.assertTrue(res['is_estimate'])
        self.assertEqual(res['currency'], 'USD')
        # Total: $0.60 + $1.25 + $2.75 + $0.50 = $5.10
        self.assertEqual(res['totals']['cost']['estimated_usd'], 5.1)
        self.assertEqual(res['totals']['threads'], 2)
        self.assertEqual(res['totals']['builds'], 4)
        self.assertEqual(res['items_total'], 6)

        # Conservation: every dimension sums exactly to totals.
        for dim in ('by_project', 'by_assistant', 'by_day'):
            self.assertEqual(
                sum(e['tokens']['total'] for e in res[dim]),
                res['totals']['tokens']['total'],
                f'{dim} tokens mismatch',
            )
            self.assertEqual(
                sum(e['cost']['estimated_microdollars'] for e in res[dim]),
                res['totals']['cost']['estimated_microdollars'],
                f'{dim} cost mismatch',
            )

        # Explicit unattributed bucket is present, never dropped.
        by_pid = {e['project_id']: e for e in res['by_project']}
        self.assertIn(sa.UNATTRIBUTED_PROJECT_ID, by_pid)
        unattr = by_pid[sa.UNATTRIBUTED_PROJECT_ID]
        self.assertTrue(unattr['is_unattributed'])
        self.assertEqual(unattr['cost']['estimated_usd'], 0.5)
        self.assertEqual(by_pid['kube-coder']['cost']['estimated_usd'], 3.35)
        self.assertEqual(by_pid['kube-coder']['coverage']['no_session_id'], 1)
        self.assertEqual(by_pid['other-app']['cost']['estimated_usd'], 1.25)
        self.assertEqual(by_pid['other-app']['coverage']['not_instrumented'], 1)

        # Assistants surface instrumentation honesty.
        by_asst = {e['assistant']: e for e in res['by_assistant']}
        self.assertTrue(by_asst['claude']['instrumented_builds'])
        self.assertFalse(by_asst['antigravity']['instrumented_builds'])
        self.assertTrue(by_asst['antigravity']['instrumented_threads'])
        self.assertFalse(by_asst['codex']['instrumented_builds'])
        self.assertEqual(by_asst['codex']['coverage']['not_instrumented'], 1)

        # Days sorted ascending with 'unknown' last.
        self.assertEqual(
            [d['day'] for d in res['by_day']],
            ['2026-12-10', '2026-12-18', '2026-12-19', sa.UNKNOWN_DAY],
        )

    def test_days_project_assistant_and_limit_filters(self):
        # 7-day window ending 2026-12-19 includes 2026-12-18 and 2026-12-19,
        # excludes 2026-12-10 and 'unknown'.
        res = sa.build_attribution(
            self.threads, self.tasks, PROJECTS,
            days=7, now=_epoch('2026-12-19', 18),
        )
        self.assertEqual([d['day'] for d in res['by_day']], ['2026-12-18', '2026-12-19'])
        self.assertEqual(res['totals']['cost']['estimated_usd'], 4.6)

        # Filter to unattributed bucket only.
        unattr_only = sa.build_attribution(
            self.threads, self.tasks, PROJECTS,
            project_id=sa.UNATTRIBUTED_PROJECT_ID,
        )
        self.assertEqual(len(unattr_only['by_project']), 1)
        self.assertEqual(unattr_only['by_project'][0]['project_id'], sa.UNATTRIBUTED_PROJECT_ID)
        self.assertEqual(unattr_only['totals']['cost']['estimated_usd'], 0.5)

        # Item limit caps returned items while preserving items_total.
        capped = sa.build_attribution(self.threads, self.tasks, PROJECTS, item_limit=2)
        self.assertEqual(len(capped['items']), 2)
        self.assertEqual(capped['items_total'], 6)
        self.assertEqual(capped['items'][0]['id'], 'task-kc')  # highest spend ($2.75)


class SpendHttpEndpointTest(unittest.TestCase):
    def setUp(self):
        import server
        self.server_mod = server
        self.tmp = tempfile.TemporaryDirectory()
        self.hv_dir = os.path.join(self.tmp.name, 'hv')
        self.tasks_dir = os.path.join(self.tmp.name, 'tasks')
        self.proj_dir = os.path.join(self.tmp.name, 'projects')
        os.makedirs(self.hv_dir)
        os.makedirs(self.tasks_dir)
        os.makedirs(self.proj_dir)

        # Register one project.
        with open(os.path.join(self.proj_dir, 'alpha.json'), 'w') as f:
            json.dump({'id': 'alpha', 'name': 'Alpha', 'workdirs': ['/home/dev/alpha']}, f)

        # One active thread + one deleted thread (must be excluded).
        os.makedirs(os.path.join(self.hv_dir, 't-live'))
        with open(os.path.join(self.hv_dir, 't-live', 'thread.json'), 'w') as f:
            json.dump({
                'id': 't-live',
                'title': 'Live thread',
                'project_id': 'alpha',
                'assistant': 'claude',
                'updated_at': _epoch('2026-12-19', 11),
                'product': {'tokens': _usage('claude-sonnet-4-6', inp=100_000, out=0)},
            }, f)
        os.makedirs(os.path.join(self.hv_dir, 't-del'))
        with open(os.path.join(self.hv_dir, 't-del', 'thread.json'), 'w') as f:
            json.dump({
                'id': 't-del',
                'title': 'Deleted thread',
                'project_id': 'alpha',
                'deleted_at': _epoch('2026-12-19', 12),
                'product': {'tokens': _usage('claude-sonnet-4-6', inp=999_999, out=0)},
            }, f)

        # One unattributed Build.
        os.makedirs(os.path.join(self.tasks_dir, 'b-1'))
        with open(os.path.join(self.tasks_dir, 'b-1', 'task.json'), 'w') as f:
            json.dump({
                'task_id': 'b-1',
                'name': 'Outside build',
                'workdir': '/tmp/nowhere',
                'assistant': 'claude',
                'created_at': _epoch('2026-12-19', 12),
                'usage': {
                    **_usage('claude-haiku-4-5', inp=1_000_000),
                    'coverage': tu.COVERAGE_MEASURED,
                },
            }, f)

        self.httpd = HTTPServer(('127.0.0.1', 0), server.BrowserHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def _get(self, path: str, auth: bool = True):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        headers = {'Authorization': 'Bearer test-token'} if auth else {}
        conn.request('GET', path, headers=headers)
        resp = conn.getresponse()
        body = json.loads(resp.read().decode('utf-8'))
        conn.close()
        return resp.status, body

    def test_get_api_spend_endpoint(self):
        server = self.server_mod
        with mock.patch.object(server.BrowserHandler, 'check_claude_auth',
                               lambda h: h.headers.get('Authorization') == 'Bearer test-token'), \
             mock.patch.object(server.ClaudeTaskManager, 'TASKS_DIR', self.tasks_dir), \
             mock.patch.object(server.ProjectsManager, 'PROJECTS_DIR', self.proj_dir), \
             mock.patch('hypervisor_session.HYPERVISOR_DIR', self.hv_dir):
            status, _ = self._get('/api/spend', auth=False)
            self.assertEqual(status, 401)

            status, err = self._get('/api/spend?days=0')
            self.assertEqual(status, 400)
            self.assertIn('days', err['error'])

            status, err = self._get('/api/spend?limit=abc')
            self.assertEqual(status, 400)
            self.assertIn('limit', err['error'])

            status, body = self._get('/api/spend')
            self.assertEqual(status, 200)
            self.assertTrue(body['is_estimate'])
            # alpha thread: 100k sonnet input = $0.30; unattributed build: 1M haiku input = $1.00.
            # Deleted thread must NOT be counted.
            self.assertEqual(body['totals']['cost']['estimated_usd'], 1.3)
            by_pid = {p['project_id']: p for p in body['by_project']}
            self.assertEqual(set(by_pid), {'alpha', sa.UNATTRIBUTED_PROJECT_ID})
            self.assertEqual(by_pid['alpha']['cost']['estimated_usd'], 0.3)
            self.assertEqual(by_pid[sa.UNATTRIBUTED_PROJECT_ID]['cost']['estimated_usd'], 1.0)


if __name__ == '__main__':
    unittest.main()
