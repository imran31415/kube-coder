"""Tests for the usage limits route (`handlers/usage.py`, #1164).

The table, then the endpoint over a real server: who may call it, the
public demo's made-up answer, and a signed-in answer with the providers
faked.

Run with:
    cd charts/workspace && python3 -m unittest tests.usage_routes_test
"""

import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import server  # noqa: E402  (binds the handlers package)
import usage_limits as ul  # noqa: E402
from handlers import usage  # noqa: E402
from tests.http_harness import (  # noqa: E402
    DomainEndpointTests, DomainRouteTests, EndpointTestCase)

SIGNED_IN = {'X-Auth-Request-User': 'someone'}
PATH = '/api/usage-limits'


class UsageRouteTableTests(DomainRouteTests, unittest.TestCase):

    table = usage.ROUTES
    foreign_paths = (('GET', '/api/usage-limits/'), ('GET', '/api/usage-limits/claude'),
                     ('GET', '/api/usage'), ('GET', '/api/usage-limitsx'))
    oauth_samples = (('GET', PATH),)
    wrong_verb_samples = (('POST', PATH), ('DELETE', PATH), ('PUT', PATH))
    query_handlers = {'handle_usage_limits'}


class UsageEndpointTests(DomainEndpointTests, EndpointTestCase):

    oauth_reachable = (('GET', PATH),)
    unmatched_shapes = (('GET', PATH + '/claude'),)

    def fake_reader(self, entries):
        rd = mock.Mock()
        rd.read.return_value = entries
        rd.next_refresh_in.return_value = 42
        return rd

    def read(self, path=PATH, entries=None, spend=None):
        rd = self.fake_reader(entries if entries is not None else [ul.entry('claude', 'ok')])
        with mock.patch.object(usage, 'reader', return_value=rd), \
                mock.patch.object(usage, '_spend', return_value=spend or {}):
            status, body = self.get(path, headers=SIGNED_IN)
        return status, json.loads(body), rd

    def test_signed_out_is_401_and_reads_nothing(self):
        rd = mock.Mock()
        with mock.patch.object(usage, 'reader', return_value=rd):
            status, _ = self.get(PATH)
        self.assertEqual(status, 401)
        rd.read.assert_not_called()

    def test_a_signed_in_read_answers_every_provider(self):
        entries = [ul.entry('claude', 'ok'), ul.entry('gemini', 'unsupported')]
        status, body, rd = self.read(entries=entries,
                                     spend={'claude': {'usd': 4.0, 'tokens': 9, 'runs': 1}})
        self.assertEqual(status, 200)
        self.assertEqual([e['provider'] for e in body['providers']], ['claude', 'gemini'])
        self.assertEqual(body['providers'][0]['own_spend'], {'usd': 4.0, 'tokens': 9, 'days': 7})
        self.assertEqual((body['refresh_in'], body['spend_days']), (42, 7))
        rd.read.assert_called_once_with(refresh=False)

    def test_refresh_reaches_the_reader(self):
        _, _, rd = self.read(PATH + '?refresh=1')
        rd.read.assert_called_once_with(refresh=True)

    def test_the_public_demo_gets_made_up_numbers_and_reads_nothing(self):
        rd = mock.Mock()
        with mock.patch.object(server, '_public_mode_active', return_value=True), \
                mock.patch.object(usage, 'reader', return_value=rd):
            status, body = self.get(PATH)
        self.assertEqual(status, 200)
        self.assertEqual({e['provider'] for e in json.loads(body)['providers']}, set(ul.PROVIDERS))
        rd.read.assert_not_called()

    def test_missing_credential_files_are_not_connected_not_a_500(self):
        # The CI runner has no /home/dev: point every source at nowhere.
        sources = ul.default_sources(lambda var: None,
                                     claude_creds='/proc/nonexistent/.credentials.json',
                                     codex_home='/proc/nonexistent/.codex')
        rd = ul.UsageReader(sources)
        with mock.patch.object(usage, 'reader', return_value=rd), \
                mock.patch.object(usage, '_spend', return_value={}):
            status, body = self.get(PATH, headers=SIGNED_IN)
        self.assertEqual(status, 200)
        self.assertEqual({e['state'] for e in json.loads(body)['providers']}, {'not_connected'})

    def test_no_key_reaches_the_answer(self):
        keys = {'GEMINI_API_KEY': 'AIza-SECRET-KEY', 'ANTHROPIC_API_KEY': 'sk-ant-SECRET'}
        sources = ul.default_sources(keys.get, claude_creds='/proc/nonexistent/c.json',
                                     codex_home='/proc/nonexistent/.codex')
        with mock.patch.object(usage, 'reader', return_value=ul.UsageReader(sources)), \
                mock.patch.object(usage, '_spend', return_value={}):
            status, body = self.get(PATH, headers=SIGNED_IN)
        self.assertEqual(status, 200)
        self.assertNotIn(b'SECRET', body)


class KeyLookupTests(unittest.TestCase):

    def test_a_stored_key_wins_over_the_environment(self):
        with mock.patch.object(server.ProviderKeysManager, 'env_overlay',
                               return_value={'GEMINI_API_KEY': ' stored '}), \
                mock.patch.dict(os.environ, {'GEMINI_API_KEY': 'env'}):
            self.assertEqual(usage.key_for('GEMINI_API_KEY'), 'stored')

    def test_the_environment_is_the_fallback_and_blank_is_none(self):
        with mock.patch.object(server.ProviderKeysManager, 'env_overlay', return_value={}), \
                mock.patch.dict(os.environ, {'GEMINI_API_KEY': ' '}):
            self.assertIsNone(usage.key_for('GEMINI_API_KEY'))


if __name__ == '__main__':
    unittest.main()
