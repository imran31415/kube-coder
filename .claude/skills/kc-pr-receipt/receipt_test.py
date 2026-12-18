#!/usr/bin/env python3
"""Tests for the kc-pr-receipt helper (#1080).

Runs ``receipt.py`` as a subprocess against a throwaway git repo and a fake
Build API, offline. The properties that matter:

* every line of the receipt comes from a server field, and a failed call is
  written as ``not run (<reason>)`` instead of being dropped or guessed;
* the receipt describes exactly one commit (dirty tree and moved HEAD refuse);
* test weakening is visible in the text AND in the exit code;
* local mode (no Build) still produces real Checks / Test integrity lines.

Run:  python3 .claude/skills/kc-pr-receipt/receipt_test.py
"""

import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, 'receipt.py')
WORKSPACE_MODULES = os.path.realpath(os.path.join(HERE, '..', '..', '..', 'charts', 'workspace'))

sys.path.insert(0, HERE)
import receipt  # noqa: E402

CHECKS_OK = {
    'task_id': 't1', 'state': 'passed', 'source': 'repo_yaml', 'revision': '',
    'results': [
        {'name': 'server-tests', 'run': 'make python-tests', 'kind': 'test', 'required': True,
         'status': 'passed', 'exit_code': 0, 'duration_ms': 221000, 'timed_out': False, 'tail': 'OK'},
        {'name': 'shell-syntax', 'run': 'bash -n x.sh', 'kind': 'lint', 'required': True,
         'status': 'passed', 'exit_code': 0, 'duration_ms': 1800, 'timed_out': False, 'tail': ''},
        {'name': 'helm-lint', 'run': 'helm lint', 'kind': 'lint', 'required': False,
         'status': 'failed', 'exit_code': 127, 'duration_ms': 20, 'timed_out': False, 'tail': 'helm: not found'},
    ],
    'blocking_failures': [],
}
AUDIT_CLEAN = {'exists': True, 'worktree': {'path': '/x'}, 'entropy_audit': {
    'version': 1, 'max_severity': 0, 'scores': {}, 'findings': [],
    'test_weakening': False, 'unsafe': False, 'acknowledged': False, 'fingerprint': 'abc'}}
AUDIT_WEAK = {'exists': True, 'worktree': {'path': '/x'}, 'entropy_audit': {
    'version': 1, 'max_severity': 3, 'scores': {'test_weakening': 3},
    'findings': [{'category': 'test_weakening', 'severity': 3, 'path': 'tests/auth_test.py',
                  'summary': 'Net assertion count decreased by 2 in tests/auth_test.py'}],
    'test_weakening': True, 'unsafe': True, 'acknowledged': False, 'fingerprint': 'def'}}
OUTCOME_OK = {'task_id': 't1', 'outcome': {
    'ok': True, 'label': 'autonomous_verified_success', 'reasons': [],
    'verified_checks': [{'cmd': 'server-tests', 'exit_code': 0, 'verified': True, 'reason': 'check_registry'}]}}
OUTCOME_STALE = {'task_id': 't1', 'outcome': {
    'ok': False, 'label': 'unverified_success', 'reasons': ['before_last_edit: server-tests'],
    'verified_checks': [{'cmd': 'server-tests', 'exit_code': 0, 'verified': False, 'reason': 'before_last_edit'}]}}


class FakeApi:
    """A tiny Build API: routes by (method, path) → (status, body). Records
    every request body; ``on_request`` runs before answering (for the stale test)."""

    def __init__(self):
        self.routes = {}
        self.requests = []
        self.on_request = None
        self.token = 'secret-token'
        api = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):  # keep test output clean
                pass

            def _serve(self, method):
                length = int(self.headers.get('Content-Length') or 0)
                raw = self.rfile.read(length) if length else b''
                path = self.path.split('?')[0]
                api.requests.append({'method': method, 'path': path, 'query': self.path,
                                     'body': json.loads(raw) if raw else None,
                                     'auth': self.headers.get('Authorization'),
                                     'task_header': self.headers.get('X-KC-Task-Id')})
                if api.on_request:
                    api.on_request(method, path)
                if self.headers.get('Authorization') != f'Bearer {api.token}':
                    status, body = 401, {'error': 'Unauthorized'}
                else:
                    status, body = api.routes.get((method, path), (404, {'error': 'Task not found'}))
                data = json.dumps(body).encode() if not isinstance(body, bytes) else body
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._serve('GET')

            def do_POST(self):
                self._serve('POST')

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base_url(self):
        return f'http://127.0.0.1:{self.port}'

    def ok_routes(self, task='t1', checks=CHECKS_OK, audit=AUDIT_CLEAN, outcome=OUTCOME_OK):
        self.routes = {
            ('POST', f'/api/claude/tasks/{task}/checks/run'): (200, checks),
            ('GET', f'/api/claude/tasks/{task}/worktree'): (200, audit),
            ('POST', f'/api/claude/tasks/{task}/outcome'): (200, outcome),
        }

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def free_closed_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


class ReceiptTest(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='kc-receipt-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        cfg = os.path.join(self.tmp, 'gitconfig')
        with open(cfg, 'w', encoding='utf-8') as f:
            f.write('[user]\n\tname = kc test\n\temail = kc@example.test\n'
                    '[init]\n\tdefaultBranch = main\n[commit]\n\tgpgsign = false\n')
        self.env = {k: v for k, v in os.environ.items() if k not in ('KC_TASK_ID', 'KC_WORKSPACE_MODULES')}
        self.env.update({'GIT_CONFIG_GLOBAL': cfg, 'GIT_CONFIG_NOSYSTEM': '1'})
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.repo)
        self.git('init', '-q', '-b', 'main')
        self.commit('a.txt', 'one\n')
        self.token_file = os.path.join(self.tmp, 'api-token')
        with open(self.token_file, 'w', encoding='utf-8') as f:
            f.write('secret-token\n')
        self.api = FakeApi()
        self.addCleanup(self.api.close)

    def git(self, *args):
        return subprocess.run(['git', '-C', self.repo, *args], capture_output=True, text=True,
                              env=self.env, check=True).stdout.strip()

    def commit(self, name, text):
        with open(os.path.join(self.repo, name), 'w', encoding='utf-8') as f:
            f.write(text)
        self.git('add', '--', name)
        self.git('commit', '-q', '-m', f'add {name}')
        return self.git('rev-parse', 'HEAD')

    def run_receipt(self, *extra, task='t1', base_url=None):
        args = [sys.executable, '-I', SCRIPT, '--repo', self.repo, '--token-file', self.token_file,
                '--base-url', base_url or self.api.base_url, '--timeout', '5']
        if task:
            args += ['--task-id', task]
        args += list(extra)
        return subprocess.run(args, capture_output=True, text=True, encoding='utf-8',
                              env=self.env, cwd=self.repo)

    @staticmethod
    def lines(stdout):
        return {l.split('**')[1]: l for l in stdout.splitlines() if l.startswith('**')}

    @staticmethod
    def payload(stdout):
        for l in stdout.splitlines():
            if l.startswith(receipt.JSON_PREFIX):
                return json.loads(l[len(receipt.JSON_PREFIX):-len(' -->')])
        raise AssertionError('no kc-receipt-json comment')

    # ── happy path ────────────────────────────────────────────────────────────

    def test_full_receipt_from_server_fields(self):
        self.api.ok_routes()
        head = self.git('rev-parse', 'HEAD')
        res = self.run_receipt('--out', os.path.join(self.tmp, 'r.md'))
        self.assertEqual(res.returncode, 0, res.stderr)
        out = res.stdout
        self.assertTrue(out.startswith(receipt.MARK_START))
        self.assertTrue(out.rstrip().endswith(receipt.MARK_END))
        lines = self.lines(out)
        self.assertIn(f'`{head[:7]}`', lines['Commit'])
        self.assertEqual(lines['Checks'], '**Checks** (run by KubeCoder) · ✅ server-tests 3m 41s · ✅ shell-syntax 2s · ⚠ helm-lint (optional) failed')
        self.assertEqual(lines['Test integrity'], '**Test integrity** · ✅ no tests weakened')
        self.assertEqual(lines['Claims vs activity'], '**Claims vs activity** · ✅ verified (autonomous_verified_success)')
        data = self.payload(out)
        self.assertEqual(data['sha'], head)
        self.assertEqual(data['mode'], 'build')
        self.assertEqual(data['checks']['results'][0]['tail_sha256'], receipt.hashlib.sha256(b'OK').hexdigest()[:16])
        with open(os.path.join(self.tmp, 'r.md'), encoding='utf-8') as f:
            self.assertEqual(f.read(), out)
        # Order and payload: checks, then the audit (fresh=1), then the outcome
        # reported with the registry NAMES and the bearer token.
        calls = [(r['method'], r['path']) for r in self.api.requests]
        self.assertEqual(calls, [('POST', '/api/claude/tasks/t1/checks/run'),
                                 ('GET', '/api/claude/tasks/t1/worktree'),
                                 ('POST', '/api/claude/tasks/t1/outcome')])
        self.assertIn('fresh=1', self.api.requests[1]['query'])
        outcome_body = self.api.requests[2]['body']
        self.assertEqual(outcome_body['claim'], 'done')
        self.assertEqual([c['cmd'] for c in outcome_body['checks']], ['server-tests', 'shell-syntax', 'helm-lint'])
        self.assertEqual(self.api.requests[0]['task_header'], 't1')

    def test_requirements_file_is_forwarded(self):
        self.api.ok_routes()
        req_file = os.path.join(self.tmp, 'req.json')
        with open(req_file, 'w', encoding='utf-8') as f:
            json.dump([{'text': 'endpoint returns 200', 'status': 'met', 'evidence': ['curl …']}], f)
        res = self.run_receipt('--requirements', req_file)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.api.requests[2]['body']['requirements'][0]['text'], 'endpoint returns 200')

    # ── failures stay in the text ─────────────────────────────────────────────

    def test_checks_endpoint_error_is_written_not_guessed(self):
        self.api.ok_routes()
        self.api.routes[('POST', '/api/claude/tasks/t1/checks/run')] = (500, {'error': 'boom'})
        res = self.run_receipt()
        self.assertEqual(res.returncode, 0, res.stderr)
        lines = self.lines(res.stdout)
        self.assertEqual(lines['Checks'], '**Checks** (run by KubeCoder) · not run (server said 500: boom)')
        self.assertEqual(lines['Test integrity'], '**Test integrity** · ✅ no tests weakened')
        # The outcome was still reported, without checks it cannot vouch for.
        self.assertNotIn('checks', self.api.requests[2]['body'])

    def test_server_down_every_line_says_so(self):
        port = free_closed_port()
        res = self.run_receipt(base_url=f'http://127.0.0.1:{port}')
        self.assertEqual(res.returncode, 0, res.stderr)
        lines = self.lines(res.stdout)
        self.assertEqual(lines['Checks'], f'**Checks** (run by KubeCoder) · not run (server unreachable at 127.0.0.1:{port})')
        self.assertEqual(lines['Test integrity'], f'**Test integrity** · not checked (server unreachable at 127.0.0.1:{port})')
        self.assertEqual(lines['Claims vs activity'], f'**Claims vs activity** · not verified (server unreachable at 127.0.0.1:{port})')

    def test_bad_token_and_missing_token(self):
        self.api.ok_routes()
        with open(self.token_file, 'w', encoding='utf-8') as f:
            f.write('wrong\n')
        res = self.run_receipt()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('not run (API token rejected (401))', self.lines(res.stdout)['Checks'])
        os.remove(self.token_file)
        res = self.run_receipt()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(f'not run (no API token at {self.token_file})', self.lines(res.stdout)['Checks'])

    def test_no_worktree_means_integrity_not_checked(self):
        self.api.ok_routes(audit={'exists': False, 'worktree': None})
        res = self.run_receipt()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.lines(res.stdout)['Test integrity'],
                         '**Test integrity** · not checked (no isolated worktree for this Build)')

    def test_unverified_outcome_reads_as_one_plain_clause(self):
        self.api.ok_routes(outcome=OUTCOME_STALE)
        res = self.run_receipt()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.lines(res.stdout)['Claims vs activity'],
                         '**Claims vs activity** · ⚠ unverified: server-tests ran before the last edit')

    # ── one commit, one receipt ───────────────────────────────────────────────

    def test_test_weakening_is_visible_and_exit_4(self):
        self.api.ok_routes(audit=AUDIT_WEAK)
        res = self.run_receipt()
        self.assertEqual(res.returncode, receipt.EXIT_WEAKENED, res.stderr)
        self.assertEqual(self.lines(res.stdout)['Test integrity'],
                         '**Test integrity** · ⚠ Net assertion count decreased by 2 in tests/auth_test.py')
        self.assertTrue(self.payload(res.stdout)['integrity']['test_weakening'])

    def test_commit_during_generation_is_stale_exit_2(self):
        self.api.ok_routes()
        self.api.on_request = lambda m, p: p.endswith('/checks/run') and self.commit('b.txt', 'two\n')
        res = self.run_receipt()
        self.assertEqual(res.returncode, receipt.EXIT_STALE, res.stderr)
        self.assertEqual(res.stdout, '')
        self.assertIn('stale', res.stderr)

    def test_dirty_tree_exit_3(self):
        with open(os.path.join(self.repo, 'a.txt'), 'a', encoding='utf-8') as f:
            f.write('more\n')
        res = self.run_receipt()
        self.assertEqual(res.returncode, receipt.EXIT_DIRTY, res.stderr)
        self.assertEqual(res.stdout, '')
        self.assertEqual(self.api.requests, [])

    def test_not_a_repo_exit_5(self):
        plain = os.path.join(self.tmp, 'plain')
        os.makedirs(plain)
        res = subprocess.run([sys.executable, '-I', SCRIPT, '--repo', plain, '--task-id', 't1',
                              '--base-url', self.api.base_url, '--token-file', self.token_file],
                             capture_output=True, text=True, encoding='utf-8', env=self.env)
        self.assertEqual(res.returncode, receipt.EXIT_NO_REPO, res.stderr)

    # ── local mode ────────────────────────────────────────────────────────────

    def test_local_mode_runs_registry_and_audit_without_a_build(self):
        # The skill ships inside the kube-coder repo, so the server modules are
        # always three levels up; a missing file here means the layout moved.
        self.assertTrue(os.path.isfile(os.path.join(WORKSPACE_MODULES, 'check_registry.py')),
                        f'check_registry.py not found under {WORKSPACE_MODULES}')
        os.makedirs(os.path.join(self.repo, '.kc'))
        self.commit('.kc/checks.yaml', 'checks:\n  - name: unit\n    run: echo tests-pass\n    kind: test\n    timeout: 30\n')
        self.env['KC_WORKSPACE_MODULES'] = WORKSPACE_MODULES
        res = self.run_receipt(task='')
        self.assertEqual(res.returncode, 0, res.stderr)
        lines = self.lines(res.stdout)
        self.assertTrue(lines['Checks'].startswith('**Checks** (run by KubeCoder) · ✅ unit'), lines['Checks'])
        self.assertEqual(lines['Test integrity'], '**Test integrity** · ✅ no tests weakened')
        self.assertEqual(lines['Claims vs activity'], '**Claims vs activity** · not available outside a Build')
        self.assertEqual(self.payload(res.stdout)['mode'], 'local')
        self.assertEqual(self.api.requests, [])

    def test_local_mode_without_modules_says_why(self):
        res = self.run_receipt(task='')
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('not run (check_registry.py not found', self.lines(res.stdout)['Checks'])


class RenderUnitTest(unittest.TestCase):
    def test_humanize_reason(self):
        self.assertEqual(receipt.humanize_reason('before_last_edit: make test'), 'make test ran before the last edit')
        self.assertEqual(receipt.humanize_reason('no_trace_match: lint'), 'lint was not seen in the activity log')
        self.assertEqual(receipt.humanize_reason('no checks reported'), 'no checks reported')

    def test_json_comment_never_closes_early(self):
        r = {'v': 1, 'sha': 'a' * 40, 'generated_at': 0, 'mode': 'build', 'task_id': 't',
             'checks': receipt.section_error('x --> y'), 'integrity': receipt.section_error('e'),
             'claims': receipt.section_error('e')}
        text = receipt.render(r)
        comment = text.split(receipt.JSON_PREFIX, 1)[1].split('\n', 1)[0]
        self.assertEqual(comment.count('-->'), 1)
        self.assertTrue(comment.endswith(' -->'))
        self.assertIn('x --\\u003e y', comment)
        self.assertEqual(json.loads(comment[:-len(' -->')])['checks']['error'], 'x --> y')

    def test_duration(self):
        self.assertEqual(receipt.fmt_duration(500), '<1s')
        self.assertEqual(receipt.fmt_duration(41200), '41s')
        self.assertEqual(receipt.fmt_duration(221000), '3m 41s')
        self.assertEqual(receipt.fmt_duration(None), '')


if __name__ == '__main__':
    unittest.main(verbosity=1)
