"""Tests for `usage_limits.py` (#1164): each provider's adapter against a fake
HTTP layer and temp credential files, the cache and refresh throttle, and the
rule that no token or key ever reaches an answer.

No test touches the network, /home/dev/.claude or /home/dev/.codex.

Run with:
    cd charts/workspace && python3 -m unittest tests.usage_limits_test
"""

import http.server
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import usage_limits as ul  # noqa: E402

NOW = 1_798_000_000.0           # 2026-12-23
TOKEN = 'sk-ant-oat01-SECRET-ACCESS-TOKEN'
REFRESH = 'sk-ant-ort01-SECRET-REFRESH-TOKEN'
OR_KEY = 'sk-or-v1-SECRET-OPENROUTER'
DS_KEY = 'sk-SECRET-DEEPSEEK'


class FakeHttp:
    """`http_get` stand-in: url -> (status, body, retry_after), or an
    exception to raise. Records every call with its headers."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def __call__(self, url, headers, timeout=ul.TIMEOUT):
        self.calls.append((url, dict(headers)))
        got = self.answers[url]
        if isinstance(got, Exception):
            raise got
        if callable(got):
            return got()
        return got


def claude_body(**over):
    body = {
        'five_hour': None,
        'seven_day': {'utilization': 30.0, 'utilization_precise': 30.4,
                      'resets_at': '2026-12-29T23:00:00+00:00', 'limit_dollars': None,
                      'used_dollars': None, 'remaining_dollars': None, 'locked_reason': None},
        'seven_day_opus': None,
        'seven_day_sonnet': None,
        'extra_usage': {'is_enabled': True, 'monthly_limit': 1000, 'used_credits': 250.0,
                        'currency': 'USD', 'decimal_places': 2},
        # Code-named keys the endpoint also sends; never read.
        'iguana_necktie': {'utilization': 99.0, 'resets_at': '2027-01-01T00:00:00Z'},
        'amber_gauge': None,
    }
    body.update(over)
    return body


class TempDirCase(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, rel, data):
        path = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as f:
            f.write(data if isinstance(data, str) else json.dumps(data))
        return path

    def creds(self, expires_ms=(NOW + 3600) * 1000, **extra):
        oauth = {'accessToken': TOKEN, 'refreshToken': REFRESH, 'expiresAt': expires_ms,
                 'subscriptionType': 'max', 'rateLimitTier': 'default_claude_max_5x', **extra}
        return self.write('claude/.credentials.json', {'claudeAiOauth': oauth})


class ClaudeTests(TempDirCase):

    def read(self, body=None, status=200, expires_ms=(NOW + 3600) * 1000):
        http = FakeHttp({ul.CLAUDE_USAGE_URL: (status, body if body is not None else claude_body(), None)})
        return ul.read_claude(self.creds(expires_ms), http, now=NOW), http

    def test_five_hour_null_and_seven_day_thirty_percent(self):
        e, http = self.read()
        self.assertEqual((e['state'], e['plan'], e['source']), ('ok', 'Max 5x', 'provider'))
        five, week = e['windows'][:2]
        self.assertEqual((five['name'], five['used_percent'], five['note']),
                         ('5-hour', None, 'No active session'))
        self.assertEqual((week['name'], week['scope'], week['used_percent'], week['resets_at']),
                         ('Weekly', 'all models', 30.4, '2026-12-29T23:00:00Z'))
        self.assertFalse(e['locked'])
        # The request carries the token and the beta header, and nothing else is asked.
        (url, headers), = http.calls
        self.assertEqual(headers['Authorization'], 'Bearer ' + TOKEN)
        self.assertEqual(headers['anthropic-beta'], 'oauth-2025-04-20')

    def test_unknown_keys_are_ignored(self):
        e, _ = self.read()
        self.assertEqual([w['name'] for w in e['windows']], ['5-hour', 'Weekly'])
        self.assertNotIn('iguana', json.dumps(e))

    def test_extra_usage_is_a_used_of_limit_line_in_dollars(self):
        e, _ = self.read()
        self.assertEqual(e['balances'], [{'label': 'Extra usage this month', 'kind': 'used',
                                          'amount': 2.5, 'limit': 10.0, 'currency': 'USD'}])

    def test_per_model_windows_appear_when_sent(self):
        e, _ = self.read(claude_body(seven_day_opus={'utilization': 12, 'resets_at': None}))
        self.assertEqual([(w['scope'], w['used_percent']) for w in e['windows']],
                         [('all models', None), ('all models', 30.4), ('Opus', 12.0)])

    def test_locked_reason_locks_the_window_and_the_card(self):
        body = claude_body(five_hour={'utilization': 100, 'resets_at': '2026-12-23T05:00:00Z',
                                      'locked_reason': 'rate_limited'})
        e, _ = self.read(body)
        self.assertTrue(e['locked'])
        self.assertTrue(e['windows'][0]['locked'])
        # The reason itself is the provider's word, not shown.
        self.assertNotIn('rate_limited', json.dumps(e))

    def test_an_expired_token_is_stale_and_nothing_is_asked_or_refreshed(self):
        path = self.creds((NOW - 60) * 1000)
        with open(path) as f:
            before = f.read()
        http = FakeHttp({})
        e = ul.read_claude(path, http, now=NOW)
        self.assertEqual((e['state'], e['message']), ('stale', ul.MESSAGES['claude_stale']))
        self.assertEqual(http.calls, [])
        # The credential file is never written.
        with open(path) as f:
            self.assertEqual(f.read(), before)

    def test_a_401_is_stale_with_a_fixed_line(self):
        e, _ = self.read(status=401)
        self.assertEqual((e['state'], e['message']), ('stale', ul.MESSAGES['claude_rejected']))

    def test_a_429_and_a_500_raise_their_codes(self):
        for status, code in ((429, 'busy'), (500, 'unreachable')):
            with self.assertRaises(ul.ProviderError) as cm:
                self.read(status=status)
            self.assertEqual(cm.exception.code, code)

    def test_a_renamed_field_is_not_available_not_an_error(self):
        body = claude_body(seven_day={'used': 30, 'resets': 'soon'})
        e, _ = self.read(body)
        self.assertEqual(e['state'], 'ok')
        self.assertEqual(e['windows'][1]['used_percent'], None)
        self.assertEqual(e['windows'][1]['note'], 'Not reported')

    def test_an_answer_with_nothing_we_understand_is_unreadable(self):
        with self.assertRaises(ul.ProviderError) as cm:
            self.read({'something_else': 1})
        self.assertEqual(cm.exception.code, 'unreadable')

    def test_a_missing_credentials_file_is_not_connected(self):
        e = ul.read_claude(os.path.join(self.tmp, 'nope', '.credentials.json'), FakeHttp({}))
        self.assertEqual(e['state'], 'not_connected')

    def test_an_uncreatable_path_is_not_connected(self):
        # The CI runner has no /home/dev.
        e = ul.read_claude('/proc/nonexistent/dir/.credentials.json', FakeHttp({}))
        self.assertEqual(e['state'], 'not_connected')

    def test_a_file_without_a_token_is_not_connected(self):
        path = self.write('c.json', {'claudeAiOauth': {'refreshToken': REFRESH}})
        self.assertEqual(ul.read_claude(path, FakeHttp({}))['state'], 'not_connected')


def rollout_line(primary=None, secondary=None, ts='2026-12-23T00:00:00Z', plan='plus'):
    rl = {'primary': primary, 'secondary': secondary, 'plan_type': plan}
    return json.dumps({'timestamp': ts, 'type': 'event_msg',
                       'payload': {'type': 'token_count', 'info': None, 'rate_limits': rl}})


class CodexTests(TempDirCase):

    def home(self, *lines, auth=None, day='2026/12/23', name='rollout-2026-12-23T00-00-00-x.jsonl'):
        if auth is not None:
            self.write('codex/auth.json', auth)
        if lines:
            self.write(f'codex/sessions/{day}/{name}', '\n'.join(lines) + '\n')
        return os.path.join(self.tmp, 'codex')

    def test_a_rollout_with_rate_limits(self):
        home = self.home(
            json.dumps({'timestamp': '2026-12-22T23:00:00Z', 'type': 'session_meta', 'payload': {}}),
            rollout_line({'used_percent': 10, 'window_minutes': 300, 'resets_at': NOW + 600},
                         {'used_percent': 40, 'window_minutes': 10080, 'resets_at': NOW + 86400},
                         ts='2026-12-22T23:30:00Z'),
            rollout_line({'used_percent': 22.5, 'window_minutes': 300, 'resets_at': NOW + 3600},
                         {'used_percent': 41, 'window_minutes': 10080, 'resets_at': NOW + 86400}),
            json.dumps({'timestamp': '2026-12-23T00:00:01Z', 'type': 'response_item', 'payload': {}}),
            auth={'tokens': {'id_token': 'x'}})
        e = ul.read_codex(home, now=NOW)
        self.assertEqual((e['state'], e['source'], e['plan'], e['as_of']),
                         ('ok', 'last_run', 'Plus', '2026-12-23T00:00:00Z'))
        # The newest record wins.
        self.assertEqual([(w['name'], w['used_percent']) for w in e['windows']],
                         [('5-hour', 22.5), ('Weekly', 41.0)])
        self.assertEqual(e['windows'][0]['resets_at'], ul._iso(NOW + 3600))

    def test_resets_in_seconds_counts_from_the_record(self):
        home = self.home(rollout_line({'used_percent': 5, 'window_minutes': 300,
                                       'resets_in_seconds': 120}))
        e = ul.read_codex(home, now=NOW)
        at = ul._parse_iso('2026-12-23T00:00:00Z')
        self.assertEqual(e['windows'][0]['resets_at'], ul._iso(at + 120))

    def test_a_rollout_without_rate_limits_is_not_available(self):
        home = self.home(json.dumps({'timestamp': 'x', 'type': 'event_msg',
                                     'payload': {'type': 'token_count', 'info': {}}}),
                         auth={'tokens': {'id_token': 'x'}})
        e = ul.read_codex(home, now=NOW)
        self.assertEqual((e['state'], e['message']), ('unsupported', ul.MESSAGES['codex_no_limits']))

    def test_windows_that_reset_since_the_run_are_stale(self):
        home = self.home(rollout_line({'used_percent': 90, 'window_minutes': 300,
                                       'resets_at': NOW - 10}))
        e = ul.read_codex(home, now=NOW)
        self.assertEqual((e['state'], e['windows'][0]['used_percent']), ('stale', None))

    def test_a_full_window_locks_the_card(self):
        home = self.home(rollout_line({'used_percent': 100, 'window_minutes': 300,
                                       'resets_at': NOW + 60}))
        self.assertTrue(ul.read_codex(home, now=NOW)['locked'])

    def test_no_auth_and_no_sessions_is_not_connected(self):
        self.assertEqual(ul.read_codex(os.path.join(self.tmp, 'none'))['state'], 'not_connected')
        self.assertEqual(ul.read_codex('/proc/nonexistent/.codex')['state'], 'not_connected')

    def test_an_api_key_login_has_no_plan_limits(self):
        home = self.home(auth={'OPENAI_API_KEY': 'sk-SECRET'})
        e = ul.read_codex(home, now=NOW)
        self.assertEqual(e['state'], 'unsupported')
        self.assertNotIn('sk-SECRET', json.dumps(e))

    def test_the_newest_file_is_read_first(self):
        old = self.home(rollout_line({'used_percent': 1, 'window_minutes': 300, 'resets_at': NOW + 60}),
                        day='2026/12/01', name='rollout-old.jsonl')
        self.home(rollout_line({'used_percent': 77, 'window_minutes': 300, 'resets_at': NOW + 60}),
                  day='2026/12/23', name='rollout-new.jsonl')
        os.utime(os.path.join(old, 'sessions/2026/12/01/rollout-old.jsonl'), (NOW - 999, NOW - 999))
        self.assertEqual(ul.read_codex(old, now=NOW)['windows'][0]['used_percent'], 77.0)

    def test_the_older_window_shape_is_read_too(self):
        home = self.home(json.dumps({'timestamp': '2026-12-23T00:00:00Z', 'type': 'event_msg',
                                     'payload': {'type': 'token_count', 'rate_limits': {
                                         'primary_limit': {'used_percent': 33, 'window_minutes': 300,
                                                           'resets_at': NOW + 60}}}}))
        self.assertEqual(ul.read_codex(home, now=NOW)['windows'][0]['used_percent'], 33.0)


class OpenRouterTests(unittest.TestCase):

    def read(self, key_body, credits=(200, {'data': {'total_credits': 20, 'total_usage': 12.58}}, None)):
        http = FakeHttp({ul.OPENROUTER_KEY_URL: (200, {'data': key_body}, None),
                         ul.OPENROUTER_CREDITS_URL: credits})
        return ul.read_openrouter(OR_KEY, http), http

    def test_a_key_with_a_limit(self):
        e, http = self.read({'label': 'x', 'usage': 7.5, 'limit': 10, 'limit_remaining': 2.5,
                             'is_free_tier': False, 'limit_reset': 'monthly'})
        self.assertEqual((e['state'], e['plan']), ('ok', 'Pay as you go'))
        self.assertEqual([(w['name'], w['scope'], w['used_percent']) for w in e['windows']],
                         [('Key limit', 'resets monthly', 75.0)])
        self.assertEqual([(b['label'], b['amount'], b['limit']) for b in e['balances']],
                         [('Credits left', 7.42, 20.0), ('Key limit left', 2.5, 10.0)])
        self.assertTrue(all(h['Authorization'] == 'Bearer ' + OR_KEY for _, h in http.calls))

    def test_a_key_without_a_limit(self):
        e, _ = self.read({'usage': 3.1, 'limit': None, 'limit_remaining': None, 'is_free_tier': True})
        self.assertEqual((e['state'], e['plan'], e['windows']), ('ok', 'Free tier', []))
        self.assertEqual([b['label'] for b in e['balances']], ['Credits left'])

    def test_credits_that_cannot_be_read_still_show_the_key(self):
        e, _ = self.read({'usage': 3.1, 'limit': None}, credits=(403, None, None))
        self.assertEqual([(b['label'], b['amount']) for b in e['balances']],
                         [('Used by this key', 3.1)])

    def test_a_spent_key_limit_locks_the_card(self):
        e, _ = self.read({'usage': 10, 'limit': 10, 'limit_remaining': 0})
        self.assertTrue(e['locked'])

    def test_a_rejected_key(self):
        http = FakeHttp({ul.OPENROUTER_KEY_URL: (401, None, None)})
        with self.assertRaises(ul.ProviderError) as cm:
            ul.read_openrouter(OR_KEY, http)
        self.assertEqual(cm.exception.code, 'openrouter_rejected')

    def test_no_key_is_not_connected_and_asks_nothing(self):
        http = FakeHttp({})
        self.assertEqual(ul.read_openrouter(None, http)['state'], 'not_connected')
        self.assertEqual(http.calls, [])


class DeepSeekTests(unittest.TestCase):

    def test_a_balance_in_two_currencies(self):
        # The live API sends amounts as strings.
        http = FakeHttp({ul.DEEPSEEK_BALANCE_URL: (200, {'is_available': True, 'balance_infos': [
            {'currency': 'CNY', 'total_balance': '110.00', 'granted_balance': '10.00',
             'topped_up_balance': '100.00'},
            {'currency': 'USD', 'total_balance': '4.5', 'granted_balance': '0',
             'topped_up_balance': '4.5'}]}, None)})
        e = ul.read_deepseek(DS_KEY, http)
        self.assertEqual(e['state'], 'ok')
        self.assertEqual([(b['currency'], b['amount']) for b in e['balances']],
                         [('CNY', 110.0), ('USD', 4.5)])
        self.assertFalse(e['locked'])

    def test_unavailable_locks_the_card(self):
        http = FakeHttp({ul.DEEPSEEK_BALANCE_URL: (200, {'is_available': False,
                                                         'balance_infos': []}, None)})
        e = ul.read_deepseek(DS_KEY, http)
        self.assertTrue(e['locked'])
        self.assertEqual(e['message'], ul.MESSAGES['deepseek_unavailable'])


class UnsupportedTests(unittest.TestCase):

    def test_gemini_is_unsupported_with_a_console_link(self):
        e = ul.read_keyed_unsupported('gemini', 'AIza-SECRET')
        self.assertEqual((e['state'], e['source']), ('unsupported', 'kubecoder'))
        self.assertTrue(e['console_url'].startswith('https://'))
        self.assertNotIn('AIza', json.dumps(e))

    def test_no_key_is_not_connected(self):
        self.assertEqual(ul.read_keyed_unsupported('gemini', None)['state'], 'not_connected')
        self.assertEqual(ul.read_keyed_unsupported('anthropic_api', '')['state'], 'not_connected')


class _Recorder(http.server.BaseHTTPRequestHandler):
    """A tiny HTTP server: `answer(handler)` writes the reply, and every
    request's headers are kept in `seen`."""

    def do_GET(self):
        self.server.seen.append(dict(self.headers))
        self.server.answer(self)

    def log_message(self, *args):
        pass


def _serve(answer):
    srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Recorder)
    srv.seen, srv.answer = [], answer
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f'http://127.0.0.1:{srv.server_address[1]}'


class RedirectTests(TempDirCase):
    """A provider that answers with a redirect must never get the token or
    key carried to wherever it points, and its target is never read."""

    def setUp(self):
        super().setUp()
        def ok(h):
            body = json.dumps(claude_body()).encode()
            h.send_response(200)
            h.send_header('Content-Type', 'application/json')
            h.send_header('Content-Length', str(len(body)))
            h.end_headers()
            h.wfile.write(body)
        self.other, other_url = _serve(ok)

        def moved(h):
            h.send_response(302)
            h.send_header('Location', other_url + '/steal')
            h.send_header('Content-Length', '0')
            h.end_headers()
        self.provider, self.provider_url = _serve(moved)

    def tearDown(self):
        for srv in (self.other, self.provider):
            srv.shutdown()
            srv.server_close()
        super().tearDown()

    def test_claude_redirect_carries_no_token_and_reads_as_unreachable(self):
        with mock.patch.object(ul, 'CLAUDE_USAGE_URL', self.provider_url + '/api/oauth/usage'):
            creds = self.creds((time.time() + 3600) * 1000)
            reader = ul.UsageReader({'claude': lambda: ul.read_claude(creds)},
                                    ttl=300, refresh_min=60)
            e, = reader.read()
        self.assertEqual(len(self.provider.seen), 1)
        self.assertEqual(self.provider.seen[0].get('Authorization'), 'Bearer ' + TOKEN)
        # The redirect target was never asked, so no header could reach it.
        self.assertEqual(self.other.seen, [])
        self.assertEqual((e['state'], e['message']), ('error', ul.MESSAGES['unreachable']))

    def test_openrouter_redirect_carries_no_key(self):
        with mock.patch.object(ul, 'OPENROUTER_KEY_URL', self.provider_url + '/api/v1/key'):
            with self.assertRaises(ul.ProviderError) as cm:
                ul.read_openrouter(OR_KEY)
        self.assertEqual(cm.exception.code, 'unreachable')
        self.assertEqual(self.other.seen, [])

    def test_every_3xx_is_refused(self):
        for code in (301, 303, 307, 308):
            def moved(h, code=code):
                h.send_response(code)
                h.send_header('Location', 'http://127.0.0.1:9/elsewhere')
                h.send_header('Content-Length', '0')
                h.end_headers()
            srv, url = _serve(moved)
            try:
                status, body, _ = ul._http_get(url, {'Authorization': 'Bearer x'})
            finally:
                srv.shutdown()
                srv.server_close()
            self.assertEqual((status, body), (code, None), code)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class ReaderTests(TempDirCase):

    def reader(self, sources, **kw):
        self.clock = Clock()
        return ul.UsageReader(sources, ttl=300, refresh_min=60, clock=self.clock,
                              wall=lambda: NOW, **kw)

    def counting(self, state='ok'):
        calls = []

        def source():
            calls.append(1)
            return ul.entry('gemini', state)
        return source, calls

    def test_answers_are_cached_for_five_minutes(self):
        src, calls = self.counting()
        r = self.reader({'gemini': src})
        r.read()
        self.clock.t += 299
        r.read()
        self.assertEqual(len(calls), 1)
        self.clock.t += 2
        r.read()
        self.assertEqual(len(calls), 2)

    def test_refresh_rereads_at_most_once_a_minute(self):
        src, calls = self.counting()
        r = self.reader({'gemini': src})
        r.read()
        self.clock.t += 30
        r.read(refresh=True)
        self.assertEqual(len(calls), 1)
        self.assertEqual(r.next_refresh_in(), 30)
        self.clock.t += 30
        r.read(refresh=True)
        self.assertEqual(len(calls), 2)
        self.assertEqual(r.next_refresh_in(), 60)

    def test_one_provider_timing_out_does_not_hold_the_others(self):
        gate = threading.Event()

        def hangs():
            gate.wait(5)
            return ul.entry('openrouter', 'ok')
        r = self.reader({'gemini': lambda: ul.entry('gemini', 'unsupported'),
                         'openrouter': hangs}, timeout=0.2)
        started = time.monotonic()
        got = {e['provider']: e for e in r.read()}
        gate.set()
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(got['gemini']['state'], 'unsupported')
        self.assertEqual((got['openrouter']['state'], got['openrouter']['message']),
                         ('error', ul.MESSAGES['unreachable']))

    def test_a_real_request_timeout_is_an_error_for_that_provider_only(self):
        http = FakeHttp({ul.DEEPSEEK_BALANCE_URL: ul.ProviderError('unreachable'),
                         ul.OPENROUTER_KEY_URL: (200, {'data': {'usage': 1, 'limit': None}}, None),
                         ul.OPENROUTER_CREDITS_URL: (200, {'data': {'total_credits': 5,
                                                                    'total_usage': 1}}, None)})
        keys = {'DEEPSEEK_API_KEY': DS_KEY, 'OPENROUTER_API_KEY': OR_KEY}
        sources = ul.default_sources(keys.get, claude_creds=os.path.join(self.tmp, 'none'),
                                     codex_home=os.path.join(self.tmp, 'none'), http_get=http)
        got = {e['provider']: e['state'] for e in self.reader(sources).read()}
        self.assertEqual(got, {'claude': 'not_connected', 'anthropic_api': 'not_connected',
                               'codex': 'not_connected', 'openrouter': 'ok',
                               'deepseek': 'error', 'gemini': 'not_connected'})

    def test_an_error_is_retried_after_the_throttle_not_the_full_ttl(self):
        calls = []

        def fails():
            calls.append(1)
            raise ul.ProviderError('busy', 429)
        r = self.reader({'gemini': fails})
        self.assertEqual(r.read()[0]['message'], ul.MESSAGES['busy'])
        self.clock.t += 61
        r.read()
        self.assertEqual(len(calls), 2)

    def test_a_crashing_adapter_is_an_error_entry(self):
        def boom():
            raise KeyError('x')
        self.assertEqual(self.reader({'gemini': boom}).read()[0]['state'], 'error')

    def test_no_token_or_key_in_any_answer(self):
        creds = self.creds()
        codex = os.path.join(self.tmp, 'codex')
        self.write('codex/auth.json', {'tokens': {'access_token': 'codex-SECRET-TOKEN'}})
        http = FakeHttp({
            ul.CLAUDE_USAGE_URL: (200, claude_body(), None),
            ul.OPENROUTER_KEY_URL: (200, {'data': {'label': OR_KEY[:12], 'usage': 1,
                                                   'limit': 5, 'limit_remaining': 4}}, None),
            ul.OPENROUTER_CREDITS_URL: (401, None, None),
            ul.DEEPSEEK_BALANCE_URL: (401, None, None),
        })
        keys = {'OPENROUTER_API_KEY': OR_KEY, 'DEEPSEEK_API_KEY': DS_KEY,
                'ANTHROPIC_API_KEY': 'sk-ant-api03-SECRET', 'GEMINI_API_KEY': 'AIza-SECRET'}
        sources = ul.default_sources(keys.get, claude_creds=creds, codex_home=codex, http_get=http)
        out = json.dumps(ul.payload(self.reader(sources).read()))
        for secret in (TOKEN, REFRESH, OR_KEY, DS_KEY, 'sk-ant-api03', 'AIza', 'codex-SECRET',
                       'SECRET'):
            self.assertNotIn(secret, out)


class HungProviderTests(unittest.TestCase):
    """A provider that never answers (a hung DNS lookup is not covered by the
    socket timeout) must cost the route one deadline, never one per provider,
    and must never starve the providers that only read a local file."""

    def setUp(self):
        self.gate = threading.Event()
        self.addCleanup(self.gate.set)

    def hangs(self, name, entered=None):
        def source():
            if entered is not None:
                entered.set()
            self.gate.wait(10)
            return ul.entry(name, 'ok')
        return source

    def test_three_hanging_providers_cost_one_deadline_not_three(self):
        r = ul.UsageReader({'claude': self.hangs('claude'), 'openrouter': self.hangs('openrouter'),
                            'deepseek': self.hangs('deepseek'),
                            'gemini': lambda: ul.entry('gemini', 'unsupported')},
                           ttl=300, refresh_min=60, timeout=0.4)
        started = time.monotonic()
        got = {e['provider']: e['state'] for e in r.read()}
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 0.8)       # one deadline (0.4 s), not three (1.2 s)
        self.assertEqual(got, {'claude': 'error', 'openrouter': 'error',
                               'deepseek': 'error', 'gemini': 'unsupported'})

    def test_local_providers_answer_while_remote_ones_hang_under_concurrent_requests(self):
        r = ul.UsageReader({'claude': self.hangs('claude'), 'openrouter': self.hangs('openrouter'),
                            'codex': lambda: ul.entry('codex', 'ok'),
                            'anthropic_api': lambda: ul.entry('anthropic_api', 'unsupported')},
                           ttl=300, refresh_min=60, timeout=0.5)
        results = []
        threads = [threading.Thread(target=lambda: results.append(r.read())) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
        results.append(r.read())
        self.assertEqual(len(results), 7)
        for res in results:
            by = {e['provider']: e['state'] for e in res}
            self.assertEqual((by['codex'], by['anthropic_api']), ('ok', 'unsupported'))
            self.assertIn(by['claude'], ('error', 'pending'))

    def test_a_read_already_running_answers_in_progress_without_waiting(self):
        entered = threading.Event()
        r = ul.UsageReader({'claude': self.hangs('claude', entered)}, ttl=300, refresh_min=60,
                           timeout=0.3)
        first = threading.Thread(target=r.read)
        first.start()
        self.assertTrue(entered.wait(2))
        started = time.monotonic()
        e, = r.read()
        self.assertLess(time.monotonic() - started, 0.2)
        self.assertEqual((e['state'], e['message']), ('pending', ul.MESSAGES['pending']))
        first.join(2)

    def test_a_read_already_running_answers_the_cached_entry_when_there_is_one(self):
        calls, entered = [], threading.Event()

        def source():
            calls.append(1)
            if len(calls) == 1:
                return ul.entry('claude', 'ok', windows=[{'name': 'Weekly'}])
            entered.set()
            self.gate.wait(10)
            return ul.entry('claude', 'ok')
        r = ul.UsageReader({'claude': source}, ttl=300, refresh_min=0, timeout=0.3)
        r.read()
        refreshing = threading.Thread(target=r.read, kwargs={'refresh': True})
        refreshing.start()
        self.assertTrue(entered.wait(2))
        started = time.monotonic()
        e, = r.read(refresh=True)
        self.assertLess(time.monotonic() - started, 0.2)
        self.assertEqual((e['state'], e['windows']), ('ok', [{'name': 'Weekly'}]))
        refreshing.join(2)


class SpendTests(unittest.TestCase):

    ATTRIBUTION = {'by_assistant': [
        {'assistant': 'claude', 'threads': 3, 'builds': 2,
         'tokens': {'total': 1_000_000}, 'cost': {'estimated_usd': 12.345}},
        {'assistant': 'librefang', 'threads': 0, 'builds': 1,
         'tokens': {'total': 500}, 'cost': {'estimated_usd': 0.01}},
        {'assistant': 'codex', 'threads': 1, 'builds': 0,
         'tokens': {'total': 0}, 'cost': {'estimated_usd': 0}},
        'junk',
    ]}

    def test_own_spend_sums_the_providers_assistants(self):
        entries = [ul.entry('claude', 'ok'), ul.entry('codex', 'ok'),
                   ul.entry('deepseek', 'not_connected'), ul.entry('gemini', 'unsupported')]
        ul.add_own_spend(entries, ul.spend_by_assistant(self.ATTRIBUTION))
        claude, codex, deepseek, gemini = entries
        self.assertEqual(claude['own_spend'], {'usd': 12.36, 'tokens': 1_000_500, 'days': 7})
        self.assertTrue(claude['in_use'])
        # Used, but nothing measured: in use, no spend line.
        self.assertEqual((codex['in_use'], codex['own_spend']), (True, None))
        self.assertEqual((deepseek['in_use'], deepseek['own_spend']), (False, None))
        self.assertEqual(gemini['own_spend'], None)

    def test_subscription_only_gives_claude_runs_to_the_subscription_card(self):
        entries = [ul.entry('claude', 'ok'), ul.entry('anthropic_api', 'not_connected')]
        ul.add_own_spend(entries, ul.spend_by_assistant(self.ATTRIBUTION))
        claude, api = entries
        self.assertEqual(claude['own_spend']['tokens'], 1_000_500)
        self.assertTrue(claude['in_use'])
        # Not connected: never in use, never a spend line, so it stays collapsed.
        self.assertEqual((api['in_use'], api['own_spend']), (False, None))

    def test_with_an_api_key_claude_runs_are_counted_once_on_the_key_card(self):
        entries = [ul.entry('claude', 'ok'), ul.entry('anthropic_api', 'unsupported')]
        ul.add_own_spend(entries, ul.spend_by_assistant(self.ATTRIBUTION))
        claude, api = entries
        self.assertEqual(api['own_spend'], {'usd': 12.36, 'tokens': 1_000_500, 'days': 7})
        self.assertTrue(api['in_use'])
        self.assertEqual((claude['in_use'], claude['own_spend']), (False, None))
        counted = sum(e['own_spend']['tokens'] for e in entries if e['own_spend'])
        self.assertEqual(counted, 1_000_500)

    def test_a_not_connected_provider_is_never_in_use(self):
        entries = [ul.entry('codex', 'not_connected')]
        ul.add_own_spend(entries, ul.spend_by_assistant(self.ATTRIBUTION))
        self.assertFalse(entries[0]['in_use'])

    def test_no_attribution_is_no_spend(self):
        entries = [ul.entry('claude', 'ok')]
        ul.add_own_spend(entries, ul.spend_by_assistant(None))
        self.assertEqual(entries[0]['own_spend'], None)


class HelperTests(unittest.TestCase):

    def test_window_names(self):
        self.assertEqual([ul.window_name(m) for m in (300, 10080, 1440, 43200, 90, None)],
                         ['5-hour', 'Weekly', '1-day', '30-day', '90-minute', 'Window'])

    def test_demo_payload_has_every_kind_and_reads_nothing(self):
        p = ul.demo_payload(now=NOW)
        states = {e['provider']: e['state'] for e in p['providers']}
        self.assertEqual(states['claude'], 'ok')
        self.assertEqual(states['gemini'], 'unsupported')
        self.assertIn('not_connected', states.values())
        self.assertEqual(set(states), set(ul.PROVIDERS))


if __name__ == '__main__':
    unittest.main()
