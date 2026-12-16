"""Unit tests for gpu_registry.py (#1072) — remote GPU server registry,
SSH config sync, masking, injection validation, and connection probes.

Run with:
    cd charts/workspace && python3 -m unittest tests.gpu_registry_test
"""

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import gpu_registry  # noqa: E402


class GpuRegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='gpu-reg-test-')
        self._patches = [
            mock.patch.object(gpu_registry, 'REGISTRY_FILE', os.path.join(self.tmp, 'store', 'gpu-servers.json')),
            mock.patch.object(gpu_registry, 'KEYS_DIR', os.path.join(self.tmp, 'store', 'gpu-keys')),
            mock.patch.object(gpu_registry, 'GPU_ENV_FILE', os.path.join(self.tmp, 'store', 'gpu.env')),
            mock.patch.object(gpu_registry, 'SSH_CONFIG_FILE', os.path.join(self.tmp, 'ssh', 'config')),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_set_masks_secrets_writes_0600_key_and_syncs_ssh_and_env(self):
        secret_key = '-----BEGIN OPENSSH PRIVATE KEY-----\nFAKE-SECRET-KEY\n-----END OPENSSH PRIVATE KEY-----'
        ok, err = gpu_registry.set_server(
            'runpod-l4',
            host='203.0.113.10',
            port=22022,
            username='ubuntu',
            ssh_key=secret_key,
            remote_workdir='/workspace/jepa-llm',
            api_base_url='https://gpu.example.com/v1',
            api_key='sk-super-secret-token-9876',
        )
        self.assertTrue(ok, err)
        self.assertIsNone(err)

        # Public view MUST mask secrets and never leak raw key material.
        rows = gpu_registry.public_view()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row['name'], 'runpod-l4')
        self.assertEqual(row['host'], '203.0.113.10')
        self.assertEqual(row['port'], 22022)
        self.assertEqual(row['username'], 'ubuntu')
        self.assertTrue(row['is_default'])
        self.assertEqual(row['ssh_alias'], 'kc-gpu')
        self.assertTrue(row['has_ssh_key'])
        self.assertTrue(row['has_api_key'])
        self.assertEqual(row['api_key_hint'], '…9876')
        serialized = json.dumps(rows)
        self.assertNotIn('FAKE-SECRET-KEY', serialized)
        self.assertNotIn('sk-super-secret-token-9876', serialized)

        # Key file permissions are 0600
        key_file = os.path.join(self.tmp, 'store', 'gpu-keys', 'runpod-l4')
        self.assertTrue(os.path.exists(key_file))
        self.assertEqual(stat.S_IMODE(os.stat(key_file).st_mode), 0o600)

        # ~/.ssh/config contains managed block with kc-gpu + kc-gpu-runpod-l4
        with open(os.path.join(self.tmp, 'ssh', 'config'), encoding='utf-8') as f:
            ssh_cfg = f.read()
        self.assertIn(gpu_registry.SSH_BLOCK_BEGIN, ssh_cfg)
        self.assertIn('Host kc-gpu kc-gpu-runpod-l4', ssh_cfg)
        self.assertIn('HostName 203.0.113.10', ssh_cfg)
        self.assertIn('Port 22022', ssh_cfg)
        self.assertIn('User ubuntu', ssh_cfg)
        self.assertIn(f'IdentityFile {key_file}', ssh_cfg)

        # gpu.env contains shell-safe exports
        with open(os.path.join(self.tmp, 'store', 'gpu.env'), encoding='utf-8') as f:
            env_txt = f.read()
        self.assertIn('export KC_GPU_ALIAS=kc-gpu', env_txt)
        self.assertIn('export KC_GPU_HOST=203.0.113.10', env_txt)
        self.assertIn('export KC_GPU_WORKDIR=/workspace/jepa-llm', env_txt)
        self.assertIn('export KC_GPU_API_BASE=https://gpu.example.com/v1', env_txt)

    def test_edit_with_blank_secrets_preserves_existing_key_and_api_key(self):
        gpu_registry.set_server(
            'box1', host='198.51.100.5', username='dev',
            ssh_key='-----BEGIN KEY-----\nABC\n-----END KEY-----',
            api_base_url='https://api.example.com/v1', api_key='secret-1234',
        )
        ok, err = gpu_registry.set_server(
            'box1', host='198.51.100.6', port=2222, username='dev',
            ssh_key='', api_base_url='https://api.example.com/v1', api_key='',
        )
        self.assertTrue(ok, err)
        row = gpu_registry.public_view()[0]
        self.assertEqual(row['host'], '198.51.100.6')
        self.assertEqual(row['port'], 2222)
        self.assertTrue(row['has_ssh_key'])
        self.assertTrue(row['has_api_key'])
        self.assertEqual(row['api_key_hint'], '…1234')

    def test_ssh_config_preserves_user_entries_outside_managed_block(self):
        ssh_path = os.path.join(self.tmp, 'ssh', 'config')
        os.makedirs(os.path.dirname(ssh_path), exist_ok=True)
        with open(ssh_path, 'w', encoding='utf-8') as f:
            f.write('Host github.com\n    User git\n')

        gpu_registry.set_server('a100', host='198.51.100.9', username='ubuntu')
        with open(ssh_path, encoding='utf-8') as f:
            cfg = f.read()
        self.assertIn('Host github.com', cfg)
        self.assertIn('Host kc-gpu kc-gpu-a100', cfg)

        self.assertTrue(gpu_registry.delete_server('a100'))
        with open(ssh_path, encoding='utf-8') as f:
            cfg_after = f.read()
        self.assertIn('Host github.com', cfg_after)
        self.assertNotIn('kc-gpu-a100', cfg_after)

    def test_rejects_injection_and_invalid_inputs(self):
        bad_cases = [
            ('bad name', {'host': '1.2.3.4'}),
            ('../escape', {'host': '1.2.3.4'}),
            ('ok1', {'host': '-oProxyCommand=evil'}),
            ('ok2', {'host': '1.2.3.4\nProxyCommand evil'}),
            ('ok3', {'host': '1.2.3.4', 'username': 'root;rm -rf /'}),
            ('ok4', {'host': '1.2.3.4', 'port': 99999}),
            ('ok5', {'host': '', 'api_base_url': ''}),
            ('ok6', {'api_base_url': 'ftp://evil.example.com'}),
            ('ok7', {'host': '1.2.3.4', 'remote_workdir': '/tmp\nProxyCommand x'}),
        ]
        for name, kwargs in bad_cases:
            ok, err = gpu_registry.set_server(name, **kwargs)
            self.assertFalse(ok, f'Expected failure for {name} {kwargs}')
            self.assertIsNotNone(err)

    def test_default_switching_and_delete_promotion(self):
        gpu_registry.set_server('gpu-a', host='198.51.100.1', username='ubuntu')
        gpu_registry.set_server('gpu-b', host='198.51.100.2', username='ubuntu')
        ok, err = gpu_registry.set_default('gpu-b')
        self.assertTrue(ok, err)
        by_name = {r['name']: r for r in gpu_registry.public_view()}
        self.assertTrue(by_name['gpu-b']['is_default'])
        self.assertFalse(by_name['gpu-a']['is_default'])

        self.assertTrue(gpu_registry.delete_server('gpu-b'))
        rows = gpu_registry.public_view()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['name'], 'gpu-a')
        self.assertTrue(rows[0]['is_default'])

    def test_probe_parses_nvidia_smi_and_torch_cuda(self):
        gpu_registry.set_server('l4', host='203.0.113.20', username='ubuntu')
        fake_proc = subprocess.CompletedProcess(
            args=['ssh'],
            returncode=0,
            stdout='NVIDIA L4, 23034, 22410, 550.90.07\n__TORCH__\nTrue 2.5.1+cu124\n',
            stderr='',
        )
        with mock.patch.object(gpu_registry.subprocess, 'run', return_value=fake_proc) as m_run:
            probe, err = gpu_registry.test_server('l4')
        self.assertIsNone(err)
        self.assertTrue(probe['ok'])
        self.assertTrue(probe['cuda_available'])
        self.assertEqual(len(probe['gpus']), 1)
        self.assertEqual(probe['gpus'][0]['name'], 'NVIDIA L4')
        self.assertEqual(probe['gpus'][0]['memory_total_mb'], 23034)
        # Verify shell=False was strictly enforced
        self.assertFalse(m_run.call_args.kwargs.get('shell', False))
        # Persisted into public_view().last_probe
        self.assertEqual(gpu_registry.public_view()[0]['last_probe']['gpus'][0]['name'], 'NVIDIA L4')


if __name__ == '__main__':
    unittest.main()
