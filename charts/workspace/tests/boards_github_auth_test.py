"""Tests for #1069: GitHub Issues boards work with both personal GitHub login
(`gh auth token`) and GitHub App token via the shared mode-aware lookup.

Run: python3 -m unittest tests.boards_github_auth_test
"""

import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

try:
    import fcntl  # noqa: F401
except ImportError:  # pragma: no cover
    import types
    _shim = types.ModuleType('fcntl')
    _shim.flock = lambda *a, **k: None
    _shim.LOCK_EX = _shim.LOCK_UN = _shim.LOCK_SH = _shim.LOCK_NB = 0
    sys.modules['fcntl'] = _shim

import publish_github  # noqa: E402
import server  # noqa: E402
from boards import engine  # noqa: E402
from tests import board_fixtures as fx  # noqa: E402


class WorkspaceGitHubBoardAuthTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix='kctest-gh-auth-')
        self.mode_file = os.path.join(self.tmpdir, '.github-auth-mode')
        self.token_file = os.path.join(self.tmpdir, '.github-token')
        self._orig_mode = server.GitHubManager.AUTH_MODE_FILE
        self._orig_token = server.GitHubManager.TOKEN_FILE
        server.GitHubManager.AUTH_MODE_FILE = self.mode_file
        server.GitHubManager.TOKEN_FILE = self.token_file

    def tearDown(self):
        server.GitHubManager.AUTH_MODE_FILE = self._orig_mode
        server.GitHubManager.TOKEN_FILE = self._orig_token
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_personal_mode_signed_in_without_app_token_fetches_and_comments(self):
        with open(self.mode_file, 'w') as f:
            f.write('personal\n')
        # Deliberately no App token file on disk.
        self.assertFalse(os.path.exists(self.token_file))

        fake_proc = subprocess.CompletedProcess(
            args=['gh', 'auth', 'token'], returncode=0, stdout='gho_personal_tok_123\n', stderr='',
        )
        with mock.patch.object(publish_github, '_RUN', return_value=fake_proc):
            val, err = server.BoardsManager._credential_for('@workspace-github')
            self.assertIsNone(err)
            self.assertEqual(val, 'gho_personal_tok_123')

            # Verify engine fetch & comment action send the personal Bearer token.
            cfg = copy.deepcopy(fx.GITHUB)
            seen_headers = []

            def fake_http(url, method='GET', headers=None, body=None, timeout=15):
                seen_headers.append((method, url, dict(headers or {})))
                if method == 'GET' and url.endswith('/comments'):
                    return 200, {}, b'[]'
                if method == 'GET':
                    return 200, {}, json.dumps([{
                        'id': 5017, 'number': 17, 'title': 'Fix bug', 'body': 'details',
                        'state': 'open', 'state_reason': None, 'labels': [],
                        'assignee': None, 'user': {'id': 1, 'login': 'imran'},
                        'repository_url': 'https://api.github.com/repos/imran31415/kube-coder',
                        'html_url': 'https://github.com/imran31415/kube-coder/issues/17',
                        'created_at': '2026-12-01T00:00:00Z', 'updated_at': '2026-12-01T00:00:00Z',
                    }]).encode('utf-8')
                return 201, {}, json.dumps({'id': 99}).encode('utf-8')

            listing = engine.fetch_items(cfg, fake_http, credential=val)
            self.assertEqual(len(listing['items']), 1)
            res = engine.run_action(
                cfg, listing['items'][0], 'comment', {'body': 'Done'},
                fake_http, credential=val, board_id='gh-board',
            )
            self.assertTrue(res['ok'])
            self.assertTrue(
                all(h.get('Authorization') == 'Bearer gho_personal_tok_123'
                    for _, _, h in seen_headers)
            )

    def test_app_mode_reads_token_file_as_before(self):
        with open(self.mode_file, 'w') as f:
            f.write('app\n')
        with open(self.token_file, 'w') as f:
            f.write('ghs_app_installation_tok\n')
        val, err = server.BoardsManager._credential_for('@workspace-github')
        self.assertIsNone(err)
        self.assertEqual(val, 'ghs_app_installation_tok')

    def test_personal_mode_signed_out_reports_clear_guidance(self):
        with open(self.mode_file, 'w') as f:
            f.write('personal\n')
        fake_proc = subprocess.CompletedProcess(
            args=['gh', 'auth', 'token'], returncode=1, stdout='', stderr='not logged in',
        )
        with mock.patch.object(publish_github, '_RUN', return_value=fake_proc):
            status = server.BoardsManager.credential_status({'credential_ref': '@workspace-github'})
        self.assertFalse(status['set'])
        self.assertIn('not connected', status['detail'].lower())
        self.assertIn('Settings', status['detail'])


if __name__ == '__main__':
    unittest.main()
