"""The offline-DNS guard and the board fixtures' resolver patch (#1147).

The guard (tests/dns_guard.py) is what `make python-tests` runs the suite
through; these check that it refuses real lookups, lets offline ones through
and names the offender. `board_fixtures.public_dns_patch()` must keep a board
save off the network WITHOUT weakening the SSRF check it feeds.
"""

import io
import os
import socket
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

import safe_http  # noqa: E402
from tests import board_fixtures as fx  # noqa: E402
from tests import dns_guard  # noqa: E402


class DnsGuardTests(unittest.TestCase):
    def setUp(self):
        # Under `make python-tests` the guard is already on for the whole run;
        # run alone, turn it on just for this test.
        if not dns_guard._installed:
            dns_guard.install()
            self.addCleanup(dns_guard.uninstall)
        # The lookups below are refused ON PURPOSE. Drop their records so the
        # run's end-of-suite report does not count them against the suite.
        mark = len(dns_guard.hits())

        def forget():
            with dns_guard._lock:
                del dns_guard._hits[mark:]
        self.addCleanup(forget)
        self.mark = mark

    def test_a_hostname_is_refused_like_an_outage(self):
        with self.assertRaises(dns_guard.RealDNSLookup) as cm:
            socket.getaddrinfo('api.github.com', 443)
        # A gaierror, so code under test sees exactly what an outage looks like.
        self.assertIsInstance(cm.exception, socket.gaierror)
        self.assertIn('api.github.com', str(cm.exception))

    def test_every_resolver_entry_point_is_guarded(self):
        for fn in (socket.gethostbyname, socket.gethostbyname_ex):
            with self.subTest(fn=fn.__name__):
                with self.assertRaises(socket.gaierror):
                    fn('acme.atlassian.net')

    def test_offline_lookups_still_resolve(self):
        for host in ('127.0.0.1', '::1', 'localhost', None):
            with self.subTest(host=host):
                self.assertTrue(socket.getaddrinfo(host, 80))
        self.assertEqual(socket.gethostbyname('127.0.0.1'), '127.0.0.1')

    def test_a_refused_lookup_is_reported_with_the_test_that_made_it(self):
        # Code under test that catches the error (as a fail-closed check does)
        # must not hide the lookup: it is recorded either way.
        with self.assertRaises(socket.gaierror):
            socket.getaddrinfo('api.twilio.com', 443)
        new = dns_guard.hits()[self.mark:]
        self.assertEqual([h[0] for h in new], ['api.twilio.com'])
        self.assertIn('dns_guard_test.py', new[0][2])
        out = io.StringIO()
        self.assertGreaterEqual(dns_guard.report(out), 1)
        self.assertIn('api.twilio.com', out.getvalue())


class PublicDnsPatchTests(unittest.TestCase):
    """The resolver is patched, not the check: the real `is_safe_url` →
    `resolve_and_pin` → `public_ip` path still runs under the patch."""

    def setUp(self):
        p = fx.public_dns_patch()
        p.start()
        self.addCleanup(p.stop)

    def test_vendor_hosts_resolve_to_a_public_address_offline(self):
        for cfg in fx.ALL.values():
            with self.subTest(base_url=cfg['base_url']):
                self.assertTrue(safe_http.is_safe_url(cfg['base_url']))
        self.assertEqual(safe_http.resolve_and_pin('api.github.com', 443),
                         fx.PUBLIC_TEST_IP)

    def test_internal_targets_are_still_refused(self):
        for url in ('http://127.0.0.1:8080', 'http://10.0.0.1/', 'http://[::1]/',
                    'http://169.254.169.254/latest/meta-data/', 'http://localhost/'):
            with self.subTest(url=url):
                self.assertFalse(safe_http.is_safe_url(url))

    def test_the_patch_is_undone(self):
        patched = socket.getaddrinfo
        p = fx.public_dns_patch()
        p.start()
        p.stop()
        self.assertIs(socket.getaddrinfo, patched)


if __name__ == '__main__':
    unittest.main()
