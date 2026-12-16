"""Tests for Walkie-Talkie Slice 2 (#1066):
- Loopback-guarded local Whisper STT (SSRF protection, redirect blocking,
  zero cloud-key leakage, HYPERVISOR_STT_BASE_URL, probe).
- Opt-in Realtime Voice session minting (OpenAI Realtime + Gemini Live).
- Curated RealtimeToolBridge (allowlist, READONLY_MODE, stop_build confirmation).
- HTTP handler routes for /api/settings/voice*, /api/voice/realtime/*, and
  /api/hypervisor/config.

Run: python3 -m unittest tests.voice_runtime_test
"""

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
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

import server  # noqa: E402
import voice_runtime  # noqa: E402
from handlers import hypervisor as hv_routes  # noqa: E402
from handlers import settings as settings_routes  # noqa: E402


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def read(self):
        return json.dumps(self._payload).encode('utf-8')

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class LoopbackSsrfGuardTests(unittest.TestCase):
    def test_accepts_and_normalizes_loopback_urls(self):
        cases = [
            ('http://127.0.0.1:8178', 'http://127.0.0.1:8178/v1/audio/transcriptions'),
            ('http://127.0.0.1:8178/v1', 'http://127.0.0.1:8178/v1/audio/transcriptions'),
            ('http://localhost:8178/v1/', 'http://localhost:8178/v1/audio/transcriptions'),
            ('http://127.0.0.1:8178/inference', 'http://127.0.0.1:8178/inference'),
            ('http://[::1]:8178/v1/audio/transcriptions', 'http://[::1]:8178/v1/audio/transcriptions'),
            ('http://127.0.0.2:9000', 'http://127.0.0.2:9000/v1/audio/transcriptions'),
        ]
        for raw, expected in cases:
            norm, err = voice_runtime.normalize_and_validate_loopback_stt_url(raw)
            self.assertIsNone(err, f'unexpected error for {raw}: {err}')
            self.assertEqual(norm, expected)

    def test_rejects_non_loopback_and_ssrf_targets(self):
        bad = [
            '',
            'http://169.254.169.254/latest/meta-data/',
            'http://10.0.0.1:8178/v1/audio/transcriptions',
            'http://192.168.1.5:8178/v1',
            'http://0.0.0.0:8178/v1',
            'http://[::]:8178/v1',
            'http://evil.example.com/v1',
            'http://127.0.0.1.nip.io:8178/v1',
            'file:///etc/passwd',
            'http://user:pass@127.0.0.1:8178/v1',
            'http://127.0.0.1:8178/v1?redirect=http://evil.com',
        ]
        for raw in bad:
            norm, err = voice_runtime.normalize_and_validate_loopback_stt_url(raw)
            self.assertIsNone(norm, f'should reject {raw!r}')
            self.assertIsNotNone(err)

    def test_no_redirect_handler_blocks_302(self):
        handler = voice_runtime.NoRedirectHandler()
        req = urllib.request.Request('http://127.0.0.1:8178/v1/audio/transcriptions')
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            handler.redirect_request(
                req, io.BytesIO(b''), 302, 'Found', {},
                'http://169.254.169.254/latest/meta-data/',
            )
        self.assertEqual(ctx.exception.code, 302)

    def test_probe_rejects_non_loopback_without_connecting(self):
        connect_mock = mock.Mock()
        res = voice_runtime.probe_loopback_stt(
            'http://169.254.169.254:80', connect_fn=connect_mock,
        )
        self.assertFalse(res['ok'])
        self.assertFalse(res['reachable'])
        connect_mock.assert_not_called()

    def test_probe_reports_reachable_loopback(self):
        fake_sock = mock.Mock()
        res = voice_runtime.probe_loopback_stt(
            'http://127.0.0.1:8178', connect_fn=lambda addr, timeout=None: fake_sock,
        )
        self.assertTrue(res['ok'])
        self.assertTrue(res['reachable'])
        self.assertEqual(res['url'], 'http://127.0.0.1:8178/v1/audio/transcriptions')
        fake_sock.close.assert_called_once()


class LocalWhisperSttTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix='kctest-voice-')
        self._orig_keys = server.ProviderKeysManager.KEYS_FILE
        self._orig_prefs = server.UserPreferencesManager.FILE
        server.ProviderKeysManager.KEYS_FILE = os.path.join(self.tmpdir, 'keys.json')
        server.UserPreferencesManager.FILE = os.path.join(self.tmpdir, 'prefs.json')
        self._env_backup = {
            k: os.environ.pop(k, None)
            for k in ('OPENAI_API_KEY', 'GEMINI_API_KEY', 'HYPERVISOR_STT_BASE_URL', 'HYPERVISOR_STT_URL')
        }

    def tearDown(self):
        server.ProviderKeysManager.KEYS_FILE = self._orig_keys
        server.UserPreferencesManager.FILE = self._orig_prefs
        for k, v in self._env_backup.items():
            if v is not None:
                os.environ[k] = v
            else:
                os.environ.pop(k, None)
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_local_mode_available_without_openai_key_and_strips_auth_header(self):
        ok, err = server.UserPreferencesManager.set_voice_settings({
            'stt_mode': 'local',
            'local_stt_url': 'http://127.0.0.1:8178',
            'local_stt_model': 'ggml-base.en',
        })
        self.assertTrue(ok, err)
        self.assertTrue(server.SpeechTranscriber.available())

        # Even if an OpenAI key exists, local loopback requests must NEVER leak it.
        server.ProviderKeysManager.set('OPENAI_API_KEY', 'sk-secret-must-not-leak')
        captured = {}

        def fake_open_loopback(req, timeout=60.0, **kwargs):
            captured['req'] = req
            return _FakeResponse({'text': 'local transcript ok'})

        with mock.patch.object(voice_runtime, 'open_loopback_request', fake_open_loopback):
            text, terr = server.SpeechTranscriber.transcribe(b'WAVDATA', 'audio/wav')

        self.assertIsNone(terr)
        self.assertEqual(text, 'local transcript ok')
        req = captured['req']
        self.assertEqual(req.full_url, 'http://127.0.0.1:8178/v1/audio/transcriptions')
        self.assertIsNone(req.get_header('Authorization'))
        self.assertIn(b'ggml-base.en', req.data)

    def test_env_base_url_loopback_activates_in_auto_mode(self):
        os.environ['HYPERVISOR_STT_BASE_URL'] = 'http://localhost:8178/v1'
        target = server.SpeechTranscriber.resolved_target()
        self.assertEqual(target['effective_mode'], 'local')
        self.assertTrue(target['available'])
        self.assertEqual(target['url'], 'http://localhost:8178/v1/audio/transcriptions')
        self.assertFalse(target['send_auth'])

    def test_env_base_url_non_loopback_is_refused(self):
        os.environ['HYPERVISOR_STT_BASE_URL'] = 'http://169.254.169.254/v1'
        target = server.SpeechTranscriber.resolved_target()
        self.assertFalse(target['available'])
        self.assertIn('loopback', (target['error'] or '').lower())
        text, err = server.SpeechTranscriber.transcribe(b'AUDIO', 'audio/wav')
        self.assertIsNone(text)
        self.assertEqual(err[0], 400)


class RealtimeSessionTests(unittest.TestCase):
    def test_disabled_by_default_returns_403(self):
        cfg = voice_runtime.default_voice_settings()
        sess, err = voice_runtime.mint_realtime_session(
            cfg, openai_key='sk-test', gemini_key='gm-test',
        )
        self.assertIsNone(sess)
        self.assertEqual(err[0], 403)

    def test_openai_mints_ephemeral_secret_and_never_exposes_api_key(self):
        cfg = voice_runtime.normalize_voice_settings({
            'realtime_enabled': True,
            'realtime_provider': 'openai',
            'realtime_voice': 'verse',
        })
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured['url'] = req.full_url
            captured['auth'] = req.get_header('Authorization')
            captured['body'] = json.loads(req.data.decode('utf-8'))
            return _FakeResponse({
                'client_secret': {'value': 'ek_ephemeral_123', 'expires_at': 1899999999},
            })

        sess, err = voice_runtime.mint_realtime_session(
            cfg, openai_key='sk-long-lived-secret', gemini_key=None, urlopen=fake_urlopen,
        )
        self.assertIsNone(err)
        self.assertEqual(sess['provider'], 'openai')
        self.assertEqual(sess['transport'], 'webrtc')
        self.assertEqual(sess['client_secret'], 'ek_ephemeral_123')
        self.assertNotIn('sk-long-lived-secret', json.dumps(sess))
        self.assertEqual(captured['auth'], 'Bearer sk-long-lived-secret')
        self.assertEqual(captured['body']['voice'], 'verse')
        tool_names = [t['name'] for t in captured['body']['tools']]
        self.assertIn('get_workspace_status', tool_names)
        self.assertIn('stop_build', tool_names)

    def test_gemini_mints_constrained_ephemeral_token(self):
        cfg = voice_runtime.normalize_voice_settings({
            'realtime_enabled': True,
            'realtime_provider': 'gemini',
            'realtime_voice': 'Kore',
        })
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured['url'] = req.full_url
            captured['key'] = req.get_header('X-goog-api-key')
            captured['body'] = json.loads(req.data.decode('utf-8'))
            return _FakeResponse({'name': 'auth_tokens/ephemeral-xyz'})

        sess, err = voice_runtime.mint_realtime_session(
            cfg, openai_key=None, gemini_key='AIza-long-lived', urlopen=fake_urlopen,
        )
        self.assertIsNone(err)
        self.assertEqual(sess['provider'], 'gemini')
        self.assertEqual(sess['transport'], 'websocket')
        self.assertEqual(sess['ephemeral_token'], 'auth_tokens/ephemeral-xyz')
        self.assertNotIn('AIza-long-lived', json.dumps(sess))
        self.assertEqual(captured['key'], 'AIza-long-lived')
        self.assertEqual(captured['body']['uses'], 1)

    def test_missing_key_returns_503(self):
        cfg = voice_runtime.normalize_voice_settings({
            'realtime_enabled': True,
            'realtime_provider': 'openai',
        })
        sess, err = voice_runtime.mint_realtime_session(
            cfg, openai_key=None, gemini_key=None,
        )
        self.assertIsNone(sess)
        self.assertEqual(err[0], 503)


class RealtimeToolBridgeTests(unittest.TestCase):
    def _bridge(self, *, readonly=False):
        self.killed = []
        self.switched = []
        self.memories = []
        self.sent = []
        return voice_runtime.RealtimeToolBridge(
            list_tasks=lambda: [
                {'id': 'task-1', 'status': 'running', 'assistant': 'claude', 'prompt': 'Build UI'},
                {'id': 'task-2', 'status': 'completed', 'assistant': 'codex', 'prompt': 'Fix tests'},
            ],
            kill_task=lambda tid: self.killed.append(tid),
            list_projects=lambda: [{'id': 'kc', 'name': 'kube-coder', 'status': 'active'}],
            list_assistants=lambda: [{'id': 'claude', 'default': True}, {'id': 'codex', 'default': False}],
            set_default_assistant=lambda a: (self.switched.append(a) or True, None),
            search_memory=lambda q, limit=5: [{'namespace': 'user', 'key': 'pref', 'value': f'match:{q}', 'tags': 'note'}],
            add_memory=lambda **kw: (self.memories.append(kw) or kw),
            send_to_hypervisor=lambda msg: (self.sent.append(msg) or {'action': 'dispatched', 'thread_id': 'th-1'}),
            readonly_mode=readonly,
        )

    def test_rejects_unknown_tool(self):
        bridge = self._bridge()
        res, status = bridge.execute('exec_shell', {'cmd': 'rm -rf /'})
        self.assertEqual(status, 400)
        self.assertFalse(res['ok'])

    def test_status_projects_memory_and_hypervisor_tools(self):
        bridge = self._bridge()
        res, status = bridge.execute('get_workspace_status', {})
        self.assertEqual(status, 200)
        self.assertEqual(res['running_builds'], 1)
        self.assertEqual(res['default_assistant'], 'claude')

        mres, _ = bridge.execute('search_memory', json.dumps({'query': 'dark theme'}))
        self.assertTrue(mres['ok'])
        self.assertEqual(mres['results'][0]['value'], 'match:dark theme')

        ares, _ = bridge.execute('add_memory', {'namespace': 'notes', 'key': 'k1', 'value': 'v1'})
        self.assertTrue(ares['ok'])
        self.assertEqual(len(self.memories), 1)

        sres, _ = bridge.execute('send_to_hypervisor', {'message': 'Refactor router'})
        self.assertTrue(sres['ok'])
        self.assertEqual(self.sent, ['Refactor router'])

    def test_stop_build_requires_explicit_confirmation(self):
        bridge = self._bridge()
        res1, status1 = bridge.execute('stop_build', {'task_id': 'task-1'})
        self.assertEqual(status1, 200)
        self.assertFalse(res1['ok'])
        self.assertTrue(res1['requires_confirmation'])
        self.assertEqual(self.killed, [])

        res2, status2 = bridge.execute('stop_build', {'task_id': 'task-1', 'confirmed': True})
        self.assertEqual(status2, 200)
        self.assertTrue(res2['ok'])
        self.assertEqual(self.killed, ['task-1'])

    def test_readonly_blocks_mutating_tools(self):
        bridge = self._bridge(readonly=True)
        for tool, args in (
            ('add_memory', {'namespace': 'n', 'key': 'k', 'value': 'v'}),
            ('switch_assistant', {'assistant': 'codex'}),
            ('stop_build', {'task_id': 'task-1', 'confirmed': True}),
            ('send_to_hypervisor', {'message': 'do work'}),
        ):
            res, _ = bridge.execute(tool, args)
            self.assertFalse(res['ok'])
            self.assertIn('read-only', res['error'].lower())


class VoiceRouteTableTests(unittest.TestCase):
    def test_routes_registered(self):
        self.assertEqual(
            settings_routes.ROUTES.match('GET', '/api/settings/voice', '/api/settings/voice')[0].handler,
            'handle_voice_settings_get',
        )
        self.assertEqual(
            settings_routes.ROUTES.match('POST', '/api/settings/voice', '/api/settings/voice')[0].handler,
            'handle_voice_settings_set',
        )
        self.assertEqual(
            settings_routes.ROUTES.match('POST', '/api/settings/voice/stt/test', '/api/settings/voice/stt/test')[0].handler,
            'handle_voice_stt_test',
        )
        self.assertEqual(
            hv_routes.ROUTES.match('POST', '/api/voice/realtime/session', '/api/voice/realtime/session')[0].handler,
            'handle_voice_realtime_session',
        )
        self.assertEqual(
            hv_routes.ROUTES.match('POST', '/api/voice/realtime/tool', '/api/voice/realtime/tool')[0].handler,
            'handle_voice_realtime_tool',
        )


if __name__ == '__main__':
    unittest.main()
