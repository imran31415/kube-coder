"""Unit & integration tests for check_registry.py (#952).

Covers:
- Registry precedence: .kc/checks.yaml > project checks > none (+ suggested[]).
- Auto-detection proposals (package.json, Makefile, pyproject.toml, go.mod,
  Cargo.toml) never execute automatically.
- Execution: passed / failed / timed_out (timeouts NEVER count as passed).
- Project brief + Build preamble exposure.
- MCP run_checks (mcp_agent_orchestrator + mcp_dashboard) feeding check_runs
  into task_outcome verification (#951 integration).
- Build publish verifying stage at the exact snapshot revision:
  - no registry -> state: none, unchanged behavior
  - passing registry -> real per-check table in PR ## Testing
  - failing / timed-out required check -> blocks publish with tail
  - explicit override_checks -> publishes and records override in PR body

Run with:    python3 -m unittest tests.check_registry_test
(from charts/workspace/)
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import build_publish as bp  # noqa: E402
import check_registry as cr  # noqa: E402
import mcp_agent_orchestrator as mao  # noqa: E402
import mcp_dashboard as md  # noqa: E402
import server  # noqa: E402
import task_outcome as to  # noqa: E402
from tests.build_publish_test import FakeGitHub, PublishFixture  # noqa: E402
from tests import git_fixtures as gf  # noqa: E402
from tests.git_fixtures import write as write_file  # noqa: E402

CTM = server.ClaudeTaskManager
PM = server.ProjectsManager


class RegistryResolutionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='kctest-checks-')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_precedence_repo_yaml_over_project_over_suggestions(self):
        # Empty repo -> none
        reg0 = cr.resolve_registry(self.tmp, None)
        self.assertEqual(reg0['source'], 'none')
        self.assertEqual(reg0['checks'], [])
        self.assertEqual(reg0['suggested'], [])

        # Add package.json + go.mod -> proposed in suggested[], NOT active checks!
        with open(os.path.join(self.tmp, 'package.json'), 'w') as f:
            json.dump({'scripts': {'test': 'vitest run', 'lint': 'eslint .', 'typecheck': 'tsc --noEmit'}}, f)
        with open(os.path.join(self.tmp, 'go.mod'), 'w') as f:
            f.write('module example.com/app\n')
        reg1 = cr.resolve_registry(self.tmp, None)
        self.assertEqual(reg1['source'], 'none')
        self.assertEqual(reg1['checks'], [])
        sug_names = [c['name'] for c in reg1['suggested']]
        self.assertIn('test', sug_names)
        self.assertIn('lint', sug_names)
        self.assertIn('typecheck', sug_names)
        self.assertIn('go-test', sug_names)

        # Confirmed project checks take effect
        proj_cfg = {'checks': [{'name': 'proj-unit', 'run': 'pytest', 'kind': 'test', 'timeout': 120}]}
        reg2 = cr.resolve_registry(self.tmp, proj_cfg)
        self.assertEqual(reg2['source'], 'project')
        self.assertEqual([c['name'] for c in reg2['checks']], ['proj-unit'])

        # In-repo .kc/checks.yaml wins over project checks
        os.makedirs(os.path.join(self.tmp, '.kc'), exist_ok=True)
        with open(os.path.join(self.tmp, '.kc', 'checks.yaml'), 'w') as f:
            f.write(
                'checks:\n'
                '  - name: unit\n'
                '    run: npm test --silent\n'
                '    timeout: 600\n'
                '    kind: test\n'
                '    required: true\n'
            )
        reg3 = cr.resolve_registry(self.tmp, proj_cfg)
        self.assertEqual(reg3['source'], 'repo_yaml')
        self.assertEqual(len(reg3['checks']), 1)
        self.assertEqual(reg3['checks'][0]['name'], 'unit')
        self.assertEqual(reg3['checks'][0]['timeout'], 600)

    def test_ignores_npm_default_placeholder_test_script(self):
        with open(os.path.join(self.tmp, 'package.json'), 'w') as f:
            json.dump({'scripts': {'test': 'echo "Error: no test specified" && exit 1'}}, f)
        self.assertEqual(cr.detect_suggestions(self.tmp), [])


class CheckExecutionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='kctest-runchecks-')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_passed_failed_and_timed_out_semantics(self):
        checks = cr.normalize_checks([
            {'name': 'ok', 'run': 'echo all-good', 'kind': 'test', 'timeout': 10, 'required': True},
            {'name': 'opt-fail', 'run': 'exit 1', 'kind': 'lint', 'timeout': 10, 'required': False},
        ])
        res = cr.run_checks(checks, self.tmp)
        self.assertEqual(res['state'], 'passed')  # required passed; optional failed
        self.assertEqual(res['results'][0]['status'], 'passed')
        self.assertEqual(res['results'][0]['exit_code'], 0)
        self.assertEqual(res['results'][1]['status'], 'failed')
        self.assertEqual(res['results'][1]['exit_code'], 1)

        # Required check failing -> state='failed' with tail
        fail_checks = cr.normalize_checks([
            {'name': 'unit', 'run': 'echo FAIL_LINE >&2; exit 2', 'kind': 'test', 'timeout': 10, 'required': True},
        ])
        res_fail = cr.run_checks(fail_checks, self.tmp)
        self.assertEqual(res_fail['state'], 'failed')
        self.assertEqual(res_fail['results'][0]['exit_code'], 2)
        self.assertIn('FAIL_LINE', res_fail['results'][0]['tail'])
        self.assertEqual(len(res_fail['blocking_failures']), 1)

        # Timed-out check -> status='timed_out', NEVER 'passed'!
        def timeout_runner(*args, **kwargs):
            raise subprocess.TimeoutExpired(cmd=args[0], timeout=1, output=b'hanging...')

        res_to = cr.run_checks(fail_checks, self.tmp, runner=timeout_runner)
        self.assertEqual(res_to['state'], 'timed_out')
        self.assertEqual(res_to['results'][0]['status'], 'timed_out')
        self.assertTrue(res_to['results'][0]['timed_out'])
        self.assertIsNone(res_to['results'][0]['exit_code'])
        self.assertIn('hanging...', res_to['results'][0]['tail'])

    def test_no_checks_returns_state_none(self):
        res = cr.run_checks([], self.tmp)
        self.assertEqual(res['state'], 'none')
        self.assertEqual(res['results'], [])


class ProjectBriefAndMcpIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='kctest-projchecks-')
        self.proj_dir = os.path.join(self.tmp, 'projects')
        self.tasks_dir = os.path.join(self.tmp, 'tasks')
        self.repo_dir = os.path.join(self.tmp, 'myrepo')
        os.makedirs(self.proj_dir)
        os.makedirs(self.tasks_dir)
        os.makedirs(self.repo_dir)
        self._patches = [
            mock.patch.object(PM, 'PROJECTS_DIR', self.proj_dir),
            mock.patch.object(PM, 'HOME_ROOT', self.tmp),
            mock.patch.object(CTM, 'TASKS_DIR', self.tasks_dir),
            mock.patch.object(mao, 'TASKS_DIR', self.tasks_dir),
            mock.patch.object(mao, 'PROJECTS_DIR', self.proj_dir),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_brief_shows_confirmed_checks_and_mcp_run_checks_feeds_outcome(self):
        cfg, err = PM.create({
            'id': 'myrepo',
            'name': 'My Repo',
            'workdirs': [self.repo_dir],
            'checks': [
                {'name': 'unit', 'run': 'echo tests-pass', 'kind': 'test', 'timeout': 30, 'required': True},
            ],
        })
        self.assertIsNone(err)
        self.assertEqual(len(cfg['checks']), 1)

        brief = PM.brief('myrepo')
        self.assertEqual(brief['checks']['source'], 'project')
        self.assertIn('## Checks (1 · project)', brief['brief_markdown'])
        self.assertIn('`unit`', brief['brief_markdown'])

        # Create a Build bound to this project and call run_checks via MCP
        task_dir = os.path.join(self.tasks_dir, 't-chk-1')
        os.makedirs(task_dir)
        meta = {
            'task_id': 't-chk-1',
            'status': 'completed',
            'assistant': 'codex',  # even without Claude transcript, check_runs verifies!
            'workdir': self.repo_dir,
            'project_id': 'myrepo',
            'trace': {'coverage': 'none', 'tool_calls': 0, 'last_edit_at': time.time() - 5},
        }
        with open(os.path.join(task_dir, 'task.json'), 'w') as f:
            json.dump(meta, f)

        with mock.patch.dict(os.environ, {'KC_TASK_ID': 't-chk-1'}):
            mcp_res = mao._tool_run_checks({})
        self.assertNotIn('isError', mcp_res)
        body = json.loads(mcp_res['content'][0]['text'])
        self.assertEqual(body['state'], 'passed')
        self.assertEqual(body['results'][0]['name'], 'unit')
        self.assertEqual(body['results'][0]['exit_code'], 0)

        # check_runs on task.json feeds report_outcome verification as first-class evidence!
        with open(os.path.join(task_dir, 'task.json')) as f:
            on_disk = json.load(f)
        self.assertEqual(len(on_disk['check_runs']), 1)

        with mock.patch.dict(os.environ, {'KC_TASK_ID': 't-chk-1'}):
            out_res = mao._tool_report_outcome({
                'claim': 'done',
                'checks': [{'cmd': 'unit', 'exit_code': 0}],
            })
        self.assertNotIn('isError', out_res)
        out_parsed = json.loads(out_res['content'][0]['text'])
        self.assertEqual(out_parsed['outcome']['label'], 'autonomous_verified_success')
        self.assertEqual(out_parsed['outcome']['verified_checks'][0]['reason'], 'check_registry')

        # mcp_dashboard.run_checks forwards to POST /api/claude/tasks/<id>/checks/run
        with mock.patch.dict(os.environ, {'KC_TASK_ID': 't-chk-1'}), \
             mock.patch.object(md, '_call', return_value={'ok': True}) as call_mock:
            md._t_run_checks({'names': ['unit']})
        call_mock.assert_called_once_with(
            'POST', '/api/claude/tasks/t-chk-1/checks/run', body={'names': ['unit']})


class TaskCheckRunRevisionTest(unittest.TestCase):
    """#1080: a task check run is pinned to the HEAD it ran on."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='kctest-checkrev-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.tasks_dir = os.path.join(self.tmp, 'tasks')
        os.makedirs(self.tasks_dir)
        self._env = mock.patch.dict(os.environ, gf.git_config_env(self.tmp))
        self._env.start()
        self.addCleanup(self._env.stop)

    def _task(self, task_id, workdir):
        task_dir = os.path.join(self.tasks_dir, task_id)
        os.makedirs(task_dir)
        write_file(os.path.join(task_dir, 'task.json'),
                   json.dumps({'task_id': task_id, 'status': 'running', 'workdir': workdir}))
        return task_dir

    def _run(self, task_id):
        return cr.run_task_checks_on_disk(
            self.tasks_dir, task_id,
            atomic_update_meta=CTM._atomic_update_meta,
            get_project_fn=lambda _pid: {'checks': [{'name': 'unit', 'run': 'echo ok', 'timeout': 30}]},
            project_for_workdir_fn=lambda _d: 'p1')

    def test_revision_is_head_of_the_checkout(self):
        repo = gf.make_repo(self.tmp, 'app', commits=2)
        head = gf.git(repo, 'rev-parse', 'HEAD')
        task_dir = self._task('t-rev', repo)
        res, err, status = self._run('t-rev')
        self.assertIsNone(err)
        self.assertEqual(status, 200)
        self.assertEqual(res['revision'], head)
        with open(os.path.join(task_dir, 'task.json')) as f:
            on_disk = json.load(f)
        self.assertEqual(on_disk['check_runs'][0]['revision'], head)

    def test_revision_is_empty_outside_git_without_failing(self):
        plain = os.path.join(self.tmp, 'plain')
        os.makedirs(plain)
        self._task('t-plain', plain)
        res, err, _ = self._run('t-plain')
        self.assertIsNone(err)
        self.assertEqual(res['state'], 'passed')
        self.assertEqual(res['revision'], '')
        self.assertEqual(cr._head_revision(''), '')


class _RecordingGitHub(FakeGitHub):
    def __init__(self, destination):
        super().__init__(destination)
        self.created_prs = []

    def publish(self, d, op):
        pr = super().publish(d, op)
        self.created_prs.append({'title': op['title'], 'body': op['body'], 'pr': pr})
        return pr


class PublishVerifyingStageTest(PublishFixture):
    def setUp(self):
        super().setUp()
        self.github = _RecordingGitHub(self.dest)

    def _edit(self, rel, content):
        full = os.path.join(self.path, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        write_file(full, content)

    def _make_publisher(self, run_checks_fn):
        return bp.Publisher(
            self.root,
            lambda tid: self.meta if tid == self.meta['task_id'] else None,
            lambda meta: None,
            wt_root=self.wt_root,
            github=self.github,
            summary=lambda p, prompt: {'title': 'Fix', 'body': 'Summary', 'summary_status': 'ready'},
            run_checks=run_checks_fn,
            background=False,
        )

    def _prepare_and_submit(self, pub, **extra):
        tid = self.meta['task_id']
        s = pub.prepare(tid)
        p = s['preparation']
        body = {
            'preparation_id': p['id'],
            'fingerprint': p['fingerprint'],
            'draft_revision': p['draft_revision'],
            'idempotency_key': f'key-{time.time_ns()}',
            **extra,
        }
        pub.submit(tid, body)
        pub.run(tid)
        return pub.status(tid)

    def test_no_registry_publishes_unchanged(self):
        self._edit('app.txt', 'v2\n')
        pub = self._make_publisher(lambda m, path, rev: cr.publish_run_checks(m, path, rev))
        st = self._prepare_and_submit(pub)
        self.assertEqual(st['operation']['stage'], 'published')
        self.assertEqual(st['operation']['checks']['state'], 'none')
        self.assertIsNotNone(st['pr'])

    def test_passing_registry_writes_per_check_table_in_pr_body(self):
        self._edit('.kc/checks.yaml', 'checks:\n  - name: unit\n    run: echo ok\n    timeout: 30\n    kind: test\n    required: true\n')
        pub = self._make_publisher(lambda m, path, rev: cr.publish_run_checks(m, path, rev))
        st = self._prepare_and_submit(pub)
        self.assertEqual(st['operation']['stage'], 'published')
        self.assertEqual(st['operation']['checks']['state'], 'passed')
        self.assertTrue(st['operation']['checks']['revision_match'])
        pr_body = self.github.created_prs[-1]['body']
        self.assertIn('| `unit` | test | yes | `passed` | 0 |', pr_body)
        self.assertNotIn('have not been verified', pr_body)

    def test_failing_required_check_blocks_publish_and_can_be_overridden(self):
        self._edit('.kc/checks.yaml', 'checks:\n  - name: unit\n    run: echo BOOM_TAIL >&2; exit 1\n    timeout: 30\n    kind: test\n    required: true\n')
        pub = self._make_publisher(lambda m, path, rev: cr.publish_run_checks(m, path, rev))

        # First attempt without override -> stops at verifying (stage='failed', no commit/PR)
        st1 = self._prepare_and_submit(pub)
        self.assertEqual(st1['operation']['stage'], 'failed')
        self.assertEqual(st1['operation']['error']['code'], 'checks_failed')
        self.assertIsNone(st1['operation']['commit_sha'])
        self.assertEqual(st1['operation']['checks']['state'], 'failed')
        self.assertIn('BOOM_TAIL', st1['operation']['checks']['results'][0]['tail'])
        self.assertEqual(self.github.created_prs, [])

        # Second attempt with explicit override -> publishes and notes override in PR body!
        tid = self.meta['task_id']
        p = st1['preparation']
        pub.submit(tid, {
            'preparation_id': p['id'],
            'fingerprint': p['fingerprint'],
            'draft_revision': p['draft_revision'],
            'idempotency_key': f'override-{time.time_ns()}',
            'override_checks': True,
            'override_reason': 'flaky external test',
        })
        pub.run(tid)
        st2 = pub.status(tid)
        self.assertEqual(st2['operation']['stage'], 'published')
        pr_body = self.github.created_prs[-1]['body']
        self.assertIn('Check override:', pr_body)
        self.assertIn('flaky external test', pr_body)
        self.assertIn('| `unit` | test | yes | `failed` | 1 |', pr_body)

    def test_timed_out_required_check_blocks_as_checks_timed_out(self):
        self._edit('.kc/checks.yaml', 'checks:\n  - name: slow\n    run: sleep 5\n    timeout: 1\n    kind: test\n    required: true\n')

        def timeout_runner(*args, **kwargs):
            raise subprocess.TimeoutExpired(cmd=args[0], timeout=1, output=b'stuck')

        pub = self._make_publisher(
            lambda m, path, rev: cr.publish_run_checks(m, path, rev, runner=timeout_runner))
        st = self._prepare_and_submit(pub)
        self.assertEqual(st['operation']['stage'], 'failed')
        self.assertEqual(st['operation']['error']['code'], 'checks_timed_out')
        self.assertEqual(st['operation']['checks']['state'], 'timed_out')
        self.assertEqual(st['operation']['checks']['results'][0]['status'], 'timed_out')
        self.assertIsNone(st['pr'])


if __name__ == '__main__':
    unittest.main()
