"""The phone app's one-time "Open in app" link (#963): the code store, and the
two endpoints over a real server.

Run with:
    cd charts/workspace && python3 -m unittest tests.mobile_pairing_test
"""
import json
import os
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import mobile_pairing  # noqa: E402
from mobile_pairing import Pairing, TTL_SECONDS  # noqa: E402


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def events(logs):
    return [(r.event, r.fields.get('reason')) for r in logs.records if hasattr(r, 'event')]


class PairingTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.pairing = Pairing(self.clock)

    def test_a_code_works_once(self):
        code = self.pairing.create()
        self.assertRegex(code, r'^[A-Za-z0-9_-]{32}$')
        with self.assertLogs('workspace', 'INFO') as logs:
            self.assertTrue(self.pairing.claim(code))
            self.assertFalse(self.pairing.claim(code))
        self.assertEqual(events(logs), [('mobile_pair_claimed', None), ('mobile_pair_rejected', 'used')])

    def test_a_code_expires_after_five_minutes(self):
        code = self.pairing.create()
        self.clock.now += TTL_SECONDS + 1
        with self.assertLogs('workspace', 'INFO') as logs:
            self.assertFalse(self.pairing.claim(code))
            self.assertFalse(self.pairing.claim(code))   # an expired code is gone, not retried
        self.assertEqual(events(logs), [('mobile_pair_rejected', 'expired'), ('mobile_pair_rejected', 'none')])

    def test_exactly_at_the_limit_still_works(self):
        code = self.pairing.create()
        self.clock.now += TTL_SECONDS
        self.assertTrue(self.pairing.claim(code))

    def test_a_new_code_replaces_the_old_one(self):
        old = self.pairing.create()
        new = self.pairing.create()
        with self.assertLogs('workspace', 'INFO') as logs:
            self.assertFalse(self.pairing.claim(old))
        self.assertEqual(events(logs), [('mobile_pair_rejected', 'mismatch')])
        self.assertTrue(self.pairing.claim(new))

    def test_a_wrong_code_does_not_burn_the_real_one(self):
        code = self.pairing.create()
        for _ in range(50):
            self.assertFalse(self.pairing.claim('x' * 32))
        self.assertTrue(self.pairing.claim(code))

    def test_malformed_codes_are_refused_without_a_lookup(self):
        self.pairing.create()
        for bad in (None, 7, '', 'short', 'a' * 33, 'a' * 31 + '!', 'a' * 31 + '\n'):
            with self.subTest(bad=bad), self.assertLogs('workspace', 'INFO') as logs:
                self.assertFalse(self.pairing.claim(bad))
                self.assertEqual(events(logs), [('mobile_pair_rejected', 'malformed')])

    def test_clear_drops_a_pending_code(self):
        code = self.pairing.create()
        self.pairing.clear()
        self.assertFalse(self.pairing.claim(code))

    def test_two_claims_at_once_get_one_token(self):
        code = self.pairing.create()
        results = []
        start = threading.Barrier(8)

        def claim():
            start.wait()
            results.append(self.pairing.claim(code))

        threads = [threading.Thread(target=claim) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(results), [False] * 7 + [True])

    def test_the_code_is_never_logged(self):
        with self.assertLogs('workspace', 'INFO') as logs:
            code = self.pairing.create()
            self.pairing.claim('y' * 32)
            self.pairing.claim(code)
        self.assertNotIn(code, '\n'.join(logs.output + [json.dumps(r.fields) for r in logs.records]))


try:
    import server  # noqa: E402  (POSIX only: imports fcntl)
    from http_harness import EndpointTestCase  # noqa: E402
except ImportError:   # pragma: no cover - Windows dev machines
    server = None
    EndpointTestCase = unittest.TestCase

BROWSER = {'X-Auth-Request-User': 'octocat', 'Content-Type': 'application/json'}
JSON = {'Content-Type': 'application/json'}


@unittest.skipIf(server is None, 'server.py needs a POSIX system')
class PairingEndpointTest(EndpointTestCase):
    """Over a real server: who may mint, who may claim, and what they get."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        CTM = server.ClaudeTaskManager
        cls.saved = (server.TRUSTED_PROXY, CTM.TASKS_DIR, CTM.TOKEN_FILE)
        cls.tmp = tempfile.mkdtemp(prefix='kc-pair-')
        server.TRUSTED_PROXY = True
        CTM.TASKS_DIR = os.path.join(cls.tmp, '.claude-tasks')
        CTM.TOKEN_FILE = os.path.join(CTM.TASKS_DIR, '.api-token')

    @classmethod
    def tearDownClass(cls):
        CTM = server.ClaudeTaskManager
        server.TRUSTED_PROXY, CTM.TASKS_DIR, CTM.TOKEN_FILE = cls.saved
        super().tearDownClass()

    def setUp(self):
        mobile_pairing.PAIRING.clear()

    def mint(self, path='/oauth/api/claude/auth/pair', headers=BROWSER):
        status, body = self.request(path, method='POST', body=b'{}', headers=headers)
        return status, json.loads(body)

    def claim(self, code, path='/bearer-api/api/claude/auth/pair/claim', raw=None):
        body = raw if raw is not None else json.dumps({'code': code}).encode()
        status, payload = self.request(path, method='POST', body=body, headers=JSON)
        return status, json.loads(payload)

    def test_the_browser_mints_and_the_phone_claims_once(self):
        status, minted = self.mint()
        self.assertEqual((status, minted['expiresIn']), (200, TTL_SECONDS))
        # The phone arrives through the bearer ingress, with no token yet.
        status, claimed = self.claim(minted['code'])
        self.assertEqual((status, claimed['token']), (200, server.ClaudeTaskManager.get_or_create_token()))
        status, again = self.claim(minted['code'])
        self.assertEqual((status, again['code']), (410, 'pairing_expired'))
        self.assertIn('Open it again from Settings', again['error'])

    def test_minting_needs_the_browser_session(self):
        self.assertEqual(self.mint(headers=JSON)[0], 401)
        # The bearer ingress is not behind oauth2-proxy: a forged identity
        # header there must not mint a code.
        self.assertEqual(self.mint('/bearer-api/api/claude/auth/pair')[0], 401)
        token = server.ClaudeTaskManager.get_or_create_token()
        self.assertEqual(self.mint('/bearer-api/api/claude/auth/pair',
                                   dict(JSON, Authorization=f'Bearer {token}'))[0], 401)

    def test_minting_needs_json(self):
        status, payload = self.mint(headers={'X-Auth-Request-User': 'octocat', 'Content-Type': 'text/plain'})
        self.assertEqual((status, payload['code']), (400, 'invalid_request'))

    def test_bad_requests_get_a_short_reason(self):
        for raw in (b'not json', b'[]', b'{}', b'{"code": 7}', b'{"code": "' + b'a' * 2000 + b'"}'):
            with self.subTest(raw=raw[:20]):
                status, payload = self.claim(None, raw=raw)
                self.assertEqual((status, payload['code']), (400, 'invalid_request'))
        status, payload = self.claim('z' * 32)
        self.assertEqual((status, payload['code']), (410, 'pairing_expired'))

    def test_rotating_the_token_kills_a_pending_link(self):
        _, minted = self.mint()
        status, _ = self.request('/oauth/api/claude/auth/token/regenerate', method='POST', body=b'{}', headers=BROWSER)
        self.assertEqual(status, 200)
        self.assertEqual(self.claim(minted['code'])[0], 410)

    def test_neither_code_nor_token_reaches_the_logs(self):
        with self.assertLogs('workspace', 'INFO') as logs:
            _, minted = self.mint()
            _, claimed = self.claim(minted['code'])
        text = '\n'.join(logs.output + [json.dumps(getattr(r, 'fields', {})) for r in logs.records])
        self.assertNotIn(minted['code'], text)
        self.assertNotIn(claimed['token'], text)


if __name__ == '__main__':
    unittest.main()
