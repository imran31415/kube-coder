"""Tests for OpenCode config reconciliation & Zen free model catalogue (#1020, #1022)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

WORKSPACE_DIR = Path(__file__).resolve().parent.parent
if str(WORKSPACE_DIR) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_DIR))

import opencode_config  # noqa: E402
import runtimes  # noqa: E402
import server  # noqa: E402


class OpencodeConfigUnitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='kc-opencode-cfg-')
        self.cfg_path = os.path.join(self.tmp, 'opencode', 'opencode.json')
        self.keys_path = os.path.join(self.tmp, 'provider-keys.json')

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_skipped_when_no_provider_configured(self):
        res = opencode_config.reconcile(
            config_path=self.cfg_path,
            base_env={},
            keys_file=self.keys_path,
        )
        self.assertEqual(res, 'skipped')
        self.assertFalse(os.path.exists(self.cfg_path))

    def test_zen_key_from_provider_keys_file_writes_provider_and_default_mcp(self):
        with open(self.keys_path, 'w', encoding='utf-8') as f:
            json.dump({'OPENCODE_API_KEY': 'sk-zen-runtime'}, f)

        res = opencode_config.reconcile(
            config_path=self.cfg_path,
            base_env={},
            keys_file=self.keys_path,
        )
        self.assertEqual(res, 'written')
        cfg = json.loads(Path(self.cfg_path).read_text(encoding='utf-8'))

        self.assertEqual(cfg['$schema'], 'https://opencode.ai/config.json')
        zen = cfg['provider']['opencode-zen']
        self.assertEqual(zen['npm'], '@ai-sdk/openai-compatible')
        self.assertEqual(zen['options']['apiKey'], '{env:OPENCODE_API_KEY}')
        self.assertEqual(zen['options']['baseURL'], 'https://opencode.ai/zen/v1')
        # Single source of truth: every model in runtimes.OPENCODE_ZEN_FREE_MODELS
        # is declared with tool_call=True.
        self.assertEqual(list(zen['models'].keys()), list(runtimes.OPENCODE_ZEN_FREE_MODELS))
        for spec in zen['models'].values():
            self.assertEqual(spec, {'tool_call': True})
        # Default kube-coder MCP servers are registered.
        for name in ('agent-orchestrator', 'memory', 'dashboard'):
            self.assertIn(name, cfg['mcp'])
            self.assertTrue(cfg['mcp'][name]['enabled'])

    def test_reconcile_preserves_user_added_mcp_servers(self):
        os.makedirs(os.path.dirname(self.cfg_path), exist_ok=True)
        Path(self.cfg_path).write_text(
            json.dumps({
                '$schema': 'https://opencode.ai/config.json',
                'mcp': {
                    'custom-db': {
                        'type': 'local',
                        'command': ['npx', '-y', 'custom-mcp'],
                        'enabled': True,
                    },
                },
            }),
            encoding='utf-8',
        )
        res = opencode_config.reconcile(
            {'OPENCODE_API_KEY': 'sk-zen'},
            config_path=self.cfg_path,
            base_env={},
        )
        self.assertEqual(res, 'written')
        cfg = json.loads(Path(self.cfg_path).read_text(encoding='utf-8'))
        self.assertIn('custom-db', cfg['mcp'])
        self.assertIn('dashboard', cfg['mcp'])
        self.assertIn('opencode-zen', cfg['provider'])

    def test_extra_zen_models_and_fallback_provider(self):
        base_env = {
            'OPENCODE_API_KEY': 'sk-zen',
            'KC_OPENCODE_ZEN_MODEL': 'custom-zen-model',
            'KC_OPENCODE_ZEN_MODELS': 'extra-a, extra-b',
            'KC_FALLBACK_BASE_URL': 'http://ollama:11434/v1',
            'KC_FALLBACK_MODEL': 'qwen3:32b',
        }
        res = opencode_config.reconcile(
            config_path=self.cfg_path,
            base_env=base_env,
            keys_file=self.keys_path,
        )
        self.assertEqual(res, 'written')
        cfg = json.loads(Path(self.cfg_path).read_text(encoding='utf-8'))
        zen_models = cfg['provider']['opencode-zen']['models']
        for extra in ('custom-zen-model', 'extra-a', 'extra-b'):
            self.assertEqual(zen_models[extra], {'tool_call': True})
        fb = cfg['provider']['kube-coder-fallback']
        self.assertEqual(fb['options'], {'baseURL': 'http://ollama:11434/v1'})
        self.assertEqual(fb['models'], {'qwen3:32b': {'tool_call': True}})

    def test_openrouter_only_writes_mcp_without_stub_provider_block(self):
        res = opencode_config.reconcile(
            {'OPENROUTER_API_KEY': 'sk-or'},
            config_path=self.cfg_path,
            base_env={},
        )
        self.assertEqual(res, 'written')
        cfg = json.loads(Path(self.cfg_path).read_text(encoding='utf-8'))
        self.assertNotIn('provider', cfg)
        self.assertIn('dashboard', cfg['mcp'])

    def test_removing_zen_key_cleans_stale_provider_stanza(self):
        opencode_config.reconcile(
            {'OPENCODE_API_KEY': 'sk-zen'},
            config_path=self.cfg_path,
            base_env={},
        )
        res = opencode_config.reconcile(
            {},
            config_path=self.cfg_path,
            base_env={},
        )
        self.assertEqual(res, 'cleaned')
        cfg = json.loads(Path(self.cfg_path).read_text(encoding='utf-8'))
        self.assertNotIn('provider', cfg)
        self.assertIn('dashboard', cfg['mcp'])

    def test_provider_keys_manager_set_and_delete_reconcile_opencode_config(self):
        with mock.patch.object(server.ProviderKeysManager, 'KEYS_FILE', self.keys_path), \
             mock.patch.object(opencode_config, 'OPENCODE_CONFIG', self.cfg_path), \
             mock.patch.dict(os.environ, {}, clear=False):
            for k in ('OPENCODE_API_KEY', 'OPENROUTER_API_KEY', 'DEEPSEEK_API_KEY',
                      'KC_FALLBACK_BASE_URL'):
                os.environ.pop(k, None)
            ok, err = server.ProviderKeysManager.set('OPENCODE_API_KEY', 'sk-zen-ui')
            self.assertTrue(ok, err)
            self.assertTrue(os.path.exists(self.cfg_path))
            cfg = json.loads(Path(self.cfg_path).read_text(encoding='utf-8'))
            self.assertIn('opencode-zen', cfg['provider'])
            self.assertIn('dashboard', cfg['mcp'])

            removed = server.ProviderKeysManager.delete('OPENCODE_API_KEY')
            self.assertTrue(removed)
            cfg_after = json.loads(Path(self.cfg_path).read_text(encoding='utf-8'))
            self.assertNotIn('provider', cfg_after)

    def test_cli_entrypoint_reads_provider_keys_file(self):
        with open(self.keys_path, 'w', encoding='utf-8') as f:
            json.dump({'OPENCODE_API_KEY': 'sk-zen-cli'}, f)
        env = {'PATH': os.environ.get('PATH', ''), 'KC_PROVIDER_KEYS_FILE': self.keys_path}
        proc = subprocess.run(
            [sys.executable, str(WORKSPACE_DIR / 'opencode_config.py'), self.cfg_path],
            env=env, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        cfg = json.loads(Path(self.cfg_path).read_text(encoding='utf-8'))
        self.assertIn('opencode-zen', cfg['provider'])
        self.assertIn('dashboard', cfg['mcp'])


if __name__ == '__main__':
    unittest.main()
