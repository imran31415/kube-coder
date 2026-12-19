"""Software Factory v1 end-to-end test (#1033).

Exercises the complete Software Factory assembly line over real HTTP sockets,
real `safe_http` (with `allow_internal`), real `boards.store` file locks, a
real temporary git repository with a real `.kc/checks.yaml` executed by
`check_registry`, and the real HTTP routes:

  create board -> start repo-backed run (verify=true, deliver=pr)
  -> agent writes buggy file + stages tracker comment + reports completed
  -> real check_registry executes `.kc/checks.yaml` and FAILS
  -> server keeps lease and sends bounded failure tail back via send_followup
  -> agent fixes file
  -> real check_registry executes `.kc/checks.yaml` and PASSES
  -> Publisher opens PR on item branch
  -> GET /review surfaces verification + PR metadata
  -> POST /staged/<id>/approve with wrong pr_head_sha returns 409 (stale)
  -> POST /staged/<id>/approve with matching pr_head_sha merges PR + posts comment
  -> replay with same approval_id returns replayed=true without double-merge/comment
  -> GET /metrics reports shipped, first_pass_check_rate, prs_opened, prs_merged
  -> re-run skips the already-processed issue

Run:  python3 -m unittest tests.factory_e2e_test -v   (from charts/workspace/)
"""

import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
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

import server  # noqa: E402
from boards import templates as btemplates  # noqa: E402
from tests import board_fixtures as fx  # noqa: E402

BM = server.BoardsManager
BCM = server.BoardCredentialsManager
RM = server.BoardRunsManager
CTM = server.ClaudeTaskManager


class StubGitHubIssues:
    """Real HTTP server speaking GitHub Issues list + comment POST."""

    def __init__(self):
        self.issues = [{
            'id': 5001,
            'number': 17,
            'title': 'Fix calculator add()',
            'body': 'add(2, 2) returns 5 instead of 4.',
            'state': 'open',
            'state_reason': None,
            'labels': [{'id': 1, 'name': 'factory'}],
            'assignee': None,
            'user': {'id': 9, 'login': 'imran'},
            'repository_url': 'https://github.com/acme/calc',
            'html_url': 'https://github.com/acme/calc/issues/17',
            'created_at': '2026-12-01T00:00:00Z',
            'updated_at': '2026-12-01T00:00:00Z',
        }]
        self.comments = []
        self.patches = []

    def handler_cls(self):
        vendor = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj):
                raw = json.dumps(obj).encode('utf-8')
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path.startswith('/repos/acme/calc/issues/17/comments'):
                    self._send(200, vendor.comments)
                elif self.path.startswith('/repos/acme/calc/issues'):
                    if 'state=open' in self.path:
                        items = [i for i in vendor.issues if i.get('state') == 'open']
                    else:
                        items = vendor.issues
                    self._send(200, items)
                else:
                    self._send(404, {'message': 'not found'})

            def do_POST(self):
                length = int(self.headers.get('Content-Length') or 0)
                body = json.loads(self.rfile.read(length).decode('utf-8')) if length else {}
                if self.path == '/repos/acme/calc/issues/17/comments':
                    entry = {'id': 100 + len(vendor.comments), 'body': body.get('body', '')}
                    vendor.comments.append(entry)
                    self._send(201, entry)
                else:
                    self._send(404, {'message': 'not found'})

            def do_PATCH(self):
                length = int(self.headers.get('Content-Length') or 0)
                body = json.loads(self.rfile.read(length).decode('utf-8')) if length else {}
                if self.path == '/repos/acme/calc/issues/17':
                    vendor.patches.append(dict(body))
                    vendor.issues[0]['state'] = body.get('state', vendor.issues[0]['state'])
                    vendor.issues[0]['state_reason'] = body.get(
                        'state_reason', vendor.issues[0]['state_reason'])
                    self._send(200, vendor.issues[0])
                else:
                    self._send(404, {'message': 'not found'})

        return H


class FactoryE2ETest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix='kc-factory-e2e-'))
        cls.tok_patch = fx.workspace_token_patch()
        cls.tok_patch.start()
        cls.addClassCleanup(cls.tok_patch.stop)

        cls._saved_home, BM.HOME_ROOT = BM.HOME_ROOT, cls.tmp
        cls._saved_cred, BCM.HOME_ROOT = BCM.HOME_ROOT, cls.tmp
        cls._saved_tasks, CTM.TASKS_DIR = CTM.TASKS_DIR, os.path.join(cls.tmp, 'tasks')
        cls._auth_save = server.BrowserHandler.check_claude_auth
        server.BrowserHandler.check_claude_auth = lambda self: True
        cls._ro_save, server.READONLY_MODE = server.READONLY_MODE, False

        cls.vendor = StubGitHubIssues()
        cls.vendor_srv = http.server.ThreadingHTTPServer(
            ('127.0.0.1', 0), cls.vendor.handler_cls())
        cls.vendor_port = cls.vendor_srv.server_address[1]
        threading.Thread(target=cls.vendor_srv.serve_forever, daemon=True).start()

        cls.app_srv = http.server.ThreadingHTTPServer(
            ('127.0.0.1', 0), server.BrowserHandler)
        cls.app_port = cls.app_srv.server_address[1]
        threading.Thread(target=cls.app_srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.app_srv.shutdown()
        cls.app_srv.server_close()
        cls.vendor_srv.shutdown()
        cls.vendor_srv.server_close()
        BM.HOME_ROOT = cls._saved_home
        BCM.HOME_ROOT = cls._saved_cred
        CTM.TASKS_DIR = cls._saved_tasks
        server.BrowserHandler.check_claude_auth = cls._auth_save
        server.READONLY_MODE = cls._ro_save
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _api(self, method, path, body=None):
        data = json.dumps(body).encode('utf-8') if body is not None else None
        req = urllib.request.Request(
            f'http://127.0.0.1:{self.app_port}{path}',
            data=data, method=method,
            headers={'Content-Type': 'application/json'} if data is not None else {},
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode('utf-8'))

    def _init_repo(self, name='calc-repo', *, buggy=True):
        repo = os.path.join(self.tmp, name)
        os.makedirs(os.path.join(repo, '.kc'), exist_ok=True)
        with open(os.path.join(repo, 'calc.py'), 'w', encoding='utf-8') as f:
            f.write('def add(a, b):\n    return a + b%s\n' % (' + 1' if buggy else ''))
        with open(os.path.join(repo, 'test_calc.py'), 'w', encoding='utf-8') as f:
            f.write(
                'import calc\n'
                'assert calc.add(2, 2) == 4, f"got {calc.add(2, 2)}"\n'
                'print("PASS")\n'
            )
        with open(os.path.join(repo, '.kc', 'checks.yaml'), 'w', encoding='utf-8') as f:
            f.write(
                'checks:\n'
                '  - name: unit\n'
                '    kind: test\n'
                '    run: python3 test_calc.py\n'
                '    timeout: 30\n'
            )
        subprocess.run(['git', 'init'], cwd=repo, check=True, capture_output=True)
        subprocess.run(['git', 'config', 'user.email', 'bot@example.com'], cwd=repo, check=True)
        subprocess.run(['git', 'config', 'user.name', 'Bot'], cwd=repo, check=True)
        subprocess.run(['git', 'add', '.'], cwd=repo, check=True)
        subprocess.run(['git', 'commit', '-m', 'init'], cwd=repo, check=True, capture_output=True)
        return repo

    def test_full_software_factory_loop(self):
        repo = self._init_repo()
        BCM.set('GH_STUB', 'stub-token', fmt='token')

        connector, fill_err = btemplates.fill(
            'github-issues', {'OWNER': 'acme', 'REPO': 'calc'},
            board_id='calc-factory', display_name='acme/calc')
        self.assertIsNone(fill_err)
        connector['base_url'] = f'http://127.0.0.1:{self.vendor_port}'
        connector['allow_internal'] = True
        connector['credential_ref'] = '@board-creds/GH_STUB'
        status, created = self._api('POST', '/api/boards', connector)
        self.assertEqual(status, 201, created)

        task_id = 'factory-task-1'
        task_dir = os.path.join(CTM.TASKS_DIR, task_id)
        os.makedirs(task_dir, exist_ok=True)
        with open(os.path.join(task_dir, 'task.json'), 'w', encoding='utf-8') as f:
            json.dump({
                'task_id': task_id,
                'workdir': repo,
                'status': 'running',
                'worktree': {'path': repo, 'branch': 'kc/b-calc-factory-5001', 'repo_root': repo},
            }, f)

        fake_pub = mock.MagicMock()
        fake_pub.publish_factory_pr.return_value = {
            'number': 88,
            'url': 'https://github.com/acme/calc/pull/88',
            'repo': 'acme/calc',
            'state': 'open',
            'draft': False,
            'head_sha': 'sha-pr-88',
        }
        fake_pub.github.merge_pr.return_value = {
            'merged': True, 'sha': 'merge-sha-88', 'already_merged': False, 'message': 'Merged',
        }
        retry_prompts = []

        def fake_followup(tid, msg):
            retry_prompts.append(msg)
            # Simulate the agent reading the check tail and fixing calc.py!
            with open(os.path.join(repo, 'calc.py'), 'w', encoding='utf-8') as f:
                f.write('def add(a, b):\n    return a + b\n')
            return ({'task_id': tid, 'status': 'running'}, None)

        with mock.patch.object(RM, '_spawn_driver', lambda *a, **k: None), \
                mock.patch.object(CTM, 'count_live_tasks', lambda: 0), \
                mock.patch.object(server.WorktreeManager, 'check_run_workdir',
                                  classmethod(lambda cls, wd, **k: (wd, ''))), \
                mock.patch.object(server.WorktreeManager, 'clamp_run_items',
                                  classmethod(lambda cls, bid, wd, items: (items, 0, ''))), \
                mock.patch.object(server.FeedManager, 'emit',
                                  classmethod(lambda cls, *a, **k: {'id': 'feed-1', **k})):
            # 1. Start Factory run with verify=true & deliver=pr.
            status, run = self._api('POST', '/api/boards/calc-factory/runs', {
                'mode': 'propose',
                'workdir': repo,
                'isolate': True,
                'verify': True,
                'max_check_retries': 2,
                'deliver': 'pr',
            })
            self.assertEqual(status, 201, run)
            run_id = run['id']
            self.assertTrue(run['verify'])
            self.assertEqual(run['deliver'], 'pr')

            # 2. Dispatch worker Build.
            with mock.patch.object(CTM, 'create_task',
                                   return_value={'task_id': task_id, 'status': 'running'}):
                RM._dispatch(run_id)

            # 3. Agent stages tracker comment + reports completed through real routes.
            st_act, _ = self._api('POST', '/api/boards/calc-factory/items/5001/actions', {
                'action': 'comment', 'params': {'body': 'Fixed add() in PR #88'},
            })
            self.assertEqual(st_act, 202)
            st_disp, _ = self._api('POST', '/api/boards/calc-factory/items/5001/disposition', {
                'disposition': 'completed', 'reason': 'Fixed calculator bug',
            })
            self.assertEqual(st_disp, 200)

            # 4. First reap: REAL check_registry runs `.kc/checks.yaml` -> FAILS -> auto-retry!
            with mock.patch.object(CTM, 'task_status', return_value='waiting-for-input'), \
                    mock.patch.object(CTM, 'send_followup', side_effect=fake_followup), \
                    mock.patch.object(server, 'build_publisher', return_value=fake_pub):
                RM._reap(run_id)

            self.assertEqual(len(retry_prompts), 1)
            self.assertIn('got 5', retry_prompts[0])
            mid_run = RM.get(run_id)
            self.assertEqual(mid_run['items']['5001']['state'], 'working')
            self.assertEqual(mid_run['items']['5001']['check_retries'], 1)
            fake_pub.publish_factory_pr.assert_not_called()

            # 5. Second reap: REAL check_registry runs again -> PASSES -> Publisher opens PR!
            with mock.patch.object(CTM, 'task_status', return_value='waiting-for-input'), \
                    mock.patch.object(server, 'build_publisher', return_value=fake_pub):
                RM._reap(run_id)

            fake_pub.publish_factory_pr.assert_called_once()
            done_run = RM.get(run_id)
            self.assertEqual(done_run['items']['5001']['state'], 'done')
            self.assertEqual(done_run['items']['5001']['verification']['state'], 'passed')
            self.assertEqual(done_run['items']['5001']['verification']['attempt'], 2)
            self.assertEqual(done_run['items']['5001']['pr']['number'], 88)

            # 6. GET /review surfaces verification + PR metadata.
            st_rev, rev = self._api('GET', '/api/boards/calc-factory/review')
            self.assertEqual(st_rev, 200)
            self.assertEqual(rev['open'], 1)
            card = rev['groups'][0]['items'][0]
            self.assertEqual(card['verification']['state'], 'passed')
            self.assertEqual(card['pr']['number'], 88)
            content_hash = card['content_hash']

            # 7. Stale pr_head_sha MUST be refused (409) — nothing merged or posted.
            with mock.patch.object(server, 'build_publisher', return_value=fake_pub):
                st_stale, _ = self._api(
                    'POST', '/api/boards/calc-factory/staged/5001/approve', {
                        'content_hash': content_hash,
                        'approval_id': 'e2e-factory-stale-1',
                        'merge_pr': True,
                        'pr_head_sha': 'wrong-sha',
                    })
            self.assertEqual(st_stale, 409)
            fake_pub.github.merge_pr.assert_not_called()
            self.assertEqual(len(self.vendor.comments), 0)

            # 8. Matching pr_head_sha merges PR + posts tracker comment once.
            with mock.patch.object(server, 'build_publisher', return_value=fake_pub):
                st_ok, approved = self._api(
                    'POST', '/api/boards/calc-factory/staged/5001/approve', {
                        'content_hash': content_hash,
                        'approval_id': 'e2e-factory-merge-1',
                        'merge_pr': True,
                        'pr_head_sha': 'sha-pr-88',
                    })
            self.assertEqual(st_ok, 200, approved)
            self.assertTrue(approved['result']['ok'])
            self.assertTrue(approved['result']['pr_merge']['merged'])
            self.assertTrue(approved['result']['item_close']['closed'])
            self.assertEqual(len(self.vendor.comments), 1)
            self.assertIn('Fixed add()', self.vendor.comments[0]['body'])
            self.assertEqual(len(self.vendor.patches), 1)
            self.assertEqual(self.vendor.patches[0], {
                'state': 'closed', 'state_reason': 'completed',
            })

            # 9. Replay with same approval_id does NOT merge, comment, or close twice,
            # even though issue #17 is now closed and absent from `state=open`.
            with mock.patch.object(server, 'build_publisher', return_value=fake_pub):
                st_rep, replayed = self._api(
                    'POST', '/api/boards/calc-factory/staged/5001/approve', {
                        'content_hash': content_hash,
                        'approval_id': 'e2e-factory-merge-1',
                        'merge_pr': True,
                        'pr_head_sha': 'sha-pr-88',
                    })
            self.assertEqual(st_rep, 200)
            self.assertTrue(replayed['replayed'])
            self.assertEqual(fake_pub.github.merge_pr.call_count, 1)
            self.assertEqual(len(self.vendor.comments), 1)
            self.assertEqual(len(self.vendor.patches), 1)

            # 10. GET /metrics reports full Factory KPIs.
            st_met, metrics = self._api('GET', '/api/boards/calc-factory/metrics')
            self.assertEqual(st_met, 200)
            self.assertEqual(metrics['verified_total'], 1)
            self.assertEqual(metrics['verified_first_pass'], 0)
            self.assertEqual(metrics['first_pass_check_rate'], 0.0)
            self.assertEqual(metrics['prs_opened'], 1)
            self.assertEqual(metrics['prs_merged'], 1)
            self.assertEqual(metrics['shipped'], 1)
            self.assertEqual(metrics['approval_rate'], 1.0)

            # 11. Mark run finished, then re-run sees no open issues to re-work.
            RM._finish(run_id, 'done', '')
            st_re, rerun = self._api('POST', '/api/boards/calc-factory/runs', {
                'mode': 'propose',
                'workdir': repo,
                'isolate': True,
            })
            self.assertEqual(st_re, 201)
            self.assertEqual(len(rerun['items']), 0)
            self.assertEqual(self.vendor.issues[0]['state'], 'closed')


class FactoryEarlyDecisionTest(FactoryE2ETest):
    """A Factory card cannot be decided before its checks and PR (#1058).

    The review card used to open as soon as the agent reported. Approving then
    posted the tracker comment before the checks ran; rejecting then was
    ignored and the PR was opened anyway, putting the card back to pending.
    """

    test_full_software_factory_loop = None      # the parent's loop, not re-run

    def _start(self, board_id, task_id, repo, deliver='pr'):
        """Board + propose run with verify and PR delivery; the agent stages a
        comment and reports `completed`. Returns `(run_id, fake_pub, feed)`."""
        BCM.set('GH_STUB', 'stub-token', fmt='token')
        connector, fill_err = btemplates.fill(
            'github-issues', {'OWNER': 'acme', 'REPO': 'calc'},
            board_id=board_id, display_name='acme/calc')
        self.assertIsNone(fill_err)
        connector['base_url'] = f'http://127.0.0.1:{self.vendor_port}'
        connector['allow_internal'] = True
        connector['credential_ref'] = '@board-creds/GH_STUB'
        status, created = self._api('POST', '/api/boards', connector)
        self.assertEqual(status, 201, created)

        task_dir = os.path.join(CTM.TASKS_DIR, task_id)
        os.makedirs(task_dir, exist_ok=True)
        with open(os.path.join(task_dir, 'task.json'), 'w', encoding='utf-8') as f:
            json.dump({'task_id': task_id, 'workdir': repo, 'status': 'running',
                       'worktree': {'path': repo, 'branch': f'kc/b-{board_id}-5001',
                                    'repo_root': repo}}, f)
        fake_pub = mock.MagicMock()
        fake_pub.publish_factory_pr.return_value = {
            'number': 91, 'url': 'https://github.com/acme/calc/pull/91',
            'repo': 'acme/calc', 'state': 'open', 'draft': False,
            'head_sha': 'sha-pr-91',
        }
        feed = []
        for patch in (
                mock.patch.object(RM, '_spawn_driver', lambda *a, **k: None),
                mock.patch.object(CTM, 'count_live_tasks', lambda: 0),
                mock.patch.object(server.WorktreeManager, 'check_run_workdir',
                                  classmethod(lambda cls, wd, **k: (wd, ''))),
                mock.patch.object(server.WorktreeManager, 'clamp_run_items',
                                  classmethod(lambda cls, bid, wd, items: (items, 0, ''))),
                mock.patch.object(server.FeedManager, 'emit', classmethod(
                    lambda cls, *a, **k: feed.append(k) or {'id': 'feed-1', **k})),
                mock.patch.object(server, 'build_publisher', return_value=fake_pub),
                mock.patch.object(CTM, 'task_status', return_value='waiting-for-input')):
            patch.start()
            self.addCleanup(patch.stop)

        status, run = self._api('POST', f'/api/boards/{board_id}/runs', {
            'mode': 'propose', 'workdir': repo, 'isolate': True,
            'verify': True, 'deliver': deliver})
        self.assertEqual(status, 201, run)
        with mock.patch.object(CTM, 'create_task',
                               return_value={'task_id': task_id, 'status': 'running'}):
            RM._dispatch(run['id'])
        st, _ = self._api('POST', f'/api/boards/{board_id}/items/5001/actions', {
            'action': 'comment', 'params': {'body': 'Fixed add() in PR #91'}})
        self.assertEqual(st, 202)
        st, _ = self._api('POST', f'/api/boards/{board_id}/items/5001/disposition', {
            'disposition': 'completed', 'reason': 'Fixed calculator bug'})
        self.assertEqual(st, 200)
        return run['id'], fake_pub, feed

    def _card(self, board_id):
        st, rev = self._api('GET', f'/api/boards/{board_id}/review')
        self.assertEqual(st, 200, rev)
        return rev['groups'][0]['items'][0]

    def _waiting(self, feed):
        return [k for k in feed if k.get('waiting')]

    def test_decisions_are_refused_until_checks_and_pr_are_done(self):
        board_id = 'calc-early'
        repo = self._init_repo('calc-repo-early', buggy=False)
        run_id, fake_pub, feed = self._start(board_id, 'factory-early-1', repo)
        comments_before = len(self.vendor.comments)

        # Reported, but the run has neither checked it nor opened its PR: the
        # card says so and nobody has been told it is waiting on them.
        card = self._card(board_id)
        self.assertEqual(card['delivery'], 'checks')
        self.assertTrue(card['open'])
        self.assertEqual(self._waiting(feed), [])

        st, err = self._api('POST', f'/api/boards/{board_id}/staged/5001/approve', {
            'content_hash': card['content_hash'], 'approval_id': 'early-approve-1'})
        self.assertEqual((st, err['code']), (409, 'still_checking'), err)
        self.assertEqual(len(self.vendor.comments), comments_before)

        st, err = self._api('POST', f'/api/boards/{board_id}/staged/5001/reject', {
            'approval_id': 'early-reject-1'})
        self.assertEqual((st, err['code']), (409, 'still_checking'), err)

        st, err = self._api('POST', f'/api/boards/{board_id}/staged/5001/send-back', {
            'approval_id': 'early-sendback-1', 'note': 'try again'})
        self.assertEqual((st, err['code']), (409, 'still_checking'), err)

        card = self._card(board_id)
        self.assertEqual(card['state'], 'pending')

        # The reap runs the checks (they pass) and opens the PR. Now the card
        # can be decided, and the human is told.
        RM._reap(run_id)
        fake_pub.publish_factory_pr.assert_called_once()
        self.assertEqual(RM.get(run_id)['items']['5001']['state'], 'done')
        card = self._card(board_id)
        self.assertIsNone(card['delivery'])
        self.assertEqual(card['state'], 'pending')
        self.assertEqual(card['pr']['number'], 91)
        self.assertEqual(len(self._waiting(feed)), 1)

        # Deciding after the PR is attached works as it always has.
        st, out = self._api('POST', f'/api/boards/{board_id}/staged/5001/reject', {
            'approval_id': 'late-reject-1', 'reason': 'not wanted'})
        self.assertEqual(st, 200, out)
        self.assertEqual(self._card(board_id)['state'], 'rejected')
        self.assertEqual(len(self.vendor.comments), comments_before)

    def test_checks_only_run_notifies_once_the_checks_pass(self):
        board_id = 'calc-early-branch'
        repo = self._init_repo('calc-repo-branch', buggy=False)
        run_id, fake_pub, feed = self._start(
            board_id, 'factory-early-3', repo, deliver='branch')
        self.assertEqual(self._card(board_id)['delivery'], 'checks')
        self.assertEqual(self._waiting(feed), [])

        RM._reap(run_id)
        fake_pub.publish_factory_pr.assert_not_called()
        card = self._card(board_id)
        self.assertIsNone(card['delivery'])
        self.assertEqual(card['verification']['state'], 'passed')
        self.assertEqual(len(self._waiting(feed)), 1)

        st, out = self._api('POST', f'/api/boards/{board_id}/staged/5001/approve', {
            'content_hash': card['content_hash'], 'approval_id': 'branch-approve-1'})
        self.assertEqual(st, 200, out)

    def test_a_rejection_that_got_through_stops_delivery(self):
        """Safety net: if a rejection is on record before the reap, no checks
        run, no PR is opened and the card does not come back."""
        board_id = 'calc-early-net'
        repo = self._init_repo('calc-repo-net', buggy=False)
        run_id, fake_pub, feed = self._start(board_id, 'factory-early-2', repo)

        def reject(rec):
            server.boards.review.consume(
                rec, 'net-reject-1', state='rejected', decided_by='test',
                result={'ok': True, 'detail': 'rejected'})
        server.BoardReviewManager._book(board_id).update('5001', reject)

        with mock.patch.object(CTM, 'run_checks') as run_checks:
            RM._reap(run_id)
        run_checks.assert_not_called()
        fake_pub.publish_factory_pr.assert_not_called()
        self.assertEqual(RM.get(run_id)['items']['5001']['state'], 'done')
        card = self._card(board_id)
        self.assertEqual(card['state'], 'rejected')
        self.assertIsNone(card['delivery'])
        self.assertEqual(self._waiting(feed), [])

        # And a PR attached to a declined record leaves the decision alone.
        server.BoardReviewManager.attach_pr(
            board_id, '5001', {'number': 92, 'url': 'https://x/pull/92',
                               'repo': 'acme/calc', 'head_sha': 's'},
            run_id=run_id, reopen_open=True)
        self.assertEqual(self._card(board_id)['state'], 'rejected')
        self.assertEqual(self._waiting(feed), [])


if __name__ == '__main__':
    unittest.main()
