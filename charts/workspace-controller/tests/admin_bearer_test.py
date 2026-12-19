"""Dedicated bearer-only admin API listener (:8083) security & routing tests (#1024).

Verifies that the bearer-only listener:
- Accepts valid `Authorization: Bearer <ADMIN_TOKEN>` on allowlist & admin /api/* endpoints.
- NEVER trusts X-Forwarded-* / X-Auth-Request-* / Remote-User headers, even when
  TRUSTED_PROXY=True and the header names an allowed admin.
- Rejects CONTROLLER_DEV_TOKEN and wrong/missing tokens.
- Refuses browser-only routes (`allow_token=False`, e.g. /api/admin/token) even
  when given the valid ADMIN_TOKEN.
- Returns 404 for non-/api/* paths while allowing /health.
"""

import http.client
import http.server
import json
import os
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import admin_bearer
import controller
from signup_allowlist_test import github_lookup
from signup_test import fixture


class BearerAdminListenerTests(unittest.TestCase):
    def setUp(self):
        self.service = fixture()
        self.service.backend.lookup.side_effect = github_lookup
        self.token = 'prod-admin-secret-token-xyz'
        for name, value in (
            ('SIGNUP_SERVICE', self.service),
            ('SIGNUP_ENABLED', True),
            ('TRUSTED_PROXY', True),
            ('ADMIN_USERS', {'alice'}),
            ('DEV_TOKEN', 'local-dev-token'),
            ('ADMIN_TOKEN', self.token),
        ):
            patcher = patch.object(controller, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), controller.Handler)
        self.server.bearer_only = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        hdrs = dict(headers or {})
        if body is not None:
            hdrs.setdefault('Content-Type', 'application/json')
        conn.request(method, path, body, hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        try:
            return resp.status, json.loads(raw)
        except ValueError:
            return resp.status, raw

    def test_valid_bearer_token_drives_allowlist_lookup_add_list_delete(self):
        auth = {'Authorization': f'Bearer {self.token}'}

        st, looked = self.call('GET', '/api/allowlist/lookup?login=mona', headers=auth)
        self.assertEqual(st, 200, looked)
        self.assertEqual(looked['githubId'], '456')

        st, added = self.call(
            'POST', '/api/allowlist',
            json.dumps({'login': 'mona', 'githubId': '456', 'note': 'from waitlist'}),
            headers=auth,
        )
        self.assertEqual(st, 201, added)

        st, listed = self.call('GET', '/api/allowlist', headers=auth)
        self.assertEqual(st, 200, listed)
        self.assertTrue(any(e.get('githubId') == '456' for e in listed.get('entries', [])))

        st, removed = self.call('DELETE', '/api/allowlist/456', headers=auth)
        self.assertEqual(st, 200, removed)

    def test_forged_proxy_headers_and_dev_token_are_rejected(self):
        bad_headers = [
            {},
            {'X-Forwarded-Preferred-Username': 'alice', 'X-Forwarded-Email': 'alice@example.test'},
            {'X-Forwarded-User': 'alice'},
            {'X-Auth-Request-User': 'alice'},
            {'Remote-User': 'alice'},
            {'Authorization': 'Bearer local-dev-token'},
            {'Authorization': 'Bearer wrong-token'},
        ]
        for hdrs in bad_headers:
            with self.subTest(headers=hdrs):
                st, _ = self.call('GET', '/api/allowlist', headers=hdrs)
                self.assertEqual(st, 401)
                st, _ = self.call(
                    'POST', '/api/allowlist',
                    json.dumps({'login': 'mona', 'githubId': '456'}),
                    headers=hdrs,
                )
                self.assertEqual(st, 401)
                st, _ = self.call('DELETE', '/api/allowlist/456', headers=hdrs)
                self.assertEqual(st, 401)

    def test_browser_only_token_reveal_endpoint_is_refused(self):
        # Even with the real ADMIN_TOKEN or forged proxy headers, /api/admin/token
        # (allow_token=False) MUST return 401 on the bearer-only listener.
        for hdrs in (
            {'Authorization': f'Bearer {self.token}'},
            {'X-Forwarded-Preferred-Username': 'alice'},
        ):
            with self.subTest(headers=hdrs):
                st, _ = self.call('GET', '/api/admin/token', headers=hdrs)
                self.assertEqual(st, 401)

    def test_non_api_paths_return_404_and_health_returns_200(self):
        auth = {'Authorization': f'Bearer {self.token}'}
        for path in ('/', '/index.html', '/assets/app.js', '/oauth2/start'):
            with self.subTest(path=path):
                st, _ = self.call('GET', path, headers=auth)
                self.assertEqual(st, 404)
        st, body = self.call('GET', '/health')
        self.assertEqual(st, 200)
        self.assertEqual(body, b'ok')

    def test_start_bearer_listener_guards_and_disabled_mode(self):
        with self.assertRaises(ValueError):
            admin_bearer.start_bearer_listener(
                http.server.ThreadingHTTPServer, controller.Handler,
                admin_token='secret', port=8080, reserved_ports=(8080, 8081),
            )
        self.assertIsNone(admin_bearer.start_bearer_listener(
            http.server.ThreadingHTTPServer, controller.Handler,
            admin_token='', port=8083, reserved_ports=(8080, 8081),
        ))
        self.assertEqual(admin_bearer.admin_api_port({}), 8083)
        self.assertEqual(admin_bearer.admin_api_port({'CONTROLLER_ADMIN_API_PORT': '8090'}), 8090)
        with self.assertRaises(ValueError):
            admin_bearer.admin_api_port({'CONTROLLER_ADMIN_API_PORT': '0'})


if __name__ == '__main__':
    unittest.main()
