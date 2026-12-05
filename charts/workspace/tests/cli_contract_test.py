"""Unit tests for charts/workspace/cli_contract.py (#944)."""

import os
import subprocess
import sys
import unittest
from unittest import mock

WORKSPACE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if WORKSPACE_DIR not in sys.path:
    sys.path.insert(0, WORKSPACE_DIR)

import cli_contract  # noqa: E402


class SplitCommandAndFlagsTests(unittest.TestCase):
    def test_claude_flags_and_equals_syntax(self):
        cmd, flags = cli_contract.split_command_and_flags(
            ['claude', '-p', 'hi', '--output-format=stream-json', '--verbose']
        )
        self.assertEqual(cmd, ('claude',))
        self.assertEqual(flags, ['-p', '--output-format', '--verbose'])

    def test_codex_exec_and_resume_subcommands(self):
        cmd, flags = cli_contract.split_command_and_flags(
            ['codex', 'exec', '--json', '-C', '/tmp', 'hi']
        )
        self.assertEqual(cmd, ('codex', 'exec'))
        self.assertEqual(flags, ['--json', '-C'])

        cmd_r, flags_r = cli_contract.split_command_and_flags(
            ['codex', 'exec', 'resume', '--json', 'sid-1', 'hi']
        )
        self.assertEqual(cmd_r, ('codex', 'exec', 'resume'))
        self.assertEqual(flags_r, ['--json'])

    def test_opencode_run_subcommand(self):
        cmd, flags = cli_contract.split_command_and_flags(
            ['opencode', 'run', 'hi', '--format', 'json', '-s', 'sid-1']
        )
        self.assertEqual(cmd, ('opencode', 'run'))
        self.assertEqual(flags, ['--format', '-s'])


class FlagInHelpTests(unittest.TestCase):
    def test_short_flag_does_not_match_long_flag_substring(self):
        help_text = '  --strict-mcp-config\n  --no-skills\n'
        self.assertFalse(cli_contract.flag_in_help('-s', help_text))
        self.assertTrue(cli_contract.flag_in_help('-s', '  -s, --session <id>\n'))

    def test_long_flag_does_not_match_prefix_of_longer_flag(self):
        help_text = '  --tools-extra <x>\n'
        self.assertFalse(cli_contract.flag_in_help('--tools', help_text))
        self.assertTrue(cli_contract.flag_in_help('--tools', '  --tools <tools...>\n'))
        self.assertTrue(cli_contract.flag_in_help('--strict-mcp-config', '  --strict-mcp-config\n'))


class CollectCliContractsTests(unittest.TestCase):
    def test_extracts_expected_flags_from_runtime_sources(self):
        contracts = cli_contract.collect_cli_contracts()
        for flag in (
            '-p', '--output-format', '--verbose', '--permission-mode',
            '--mcp-config', '--strict-mcp-config', '--settings',
            '--append-system-prompt', '--resume', '--session-id',
            '--dangerously-skip-permissions', '--model',
            '--tools', '--disable-slash-commands', '--setting-sources',
            '--system-prompt',
        ):
            self.assertIn(flag, contracts[('claude',)])

        for flag in (
            '--json', '--skip-git-repo-check',
            '--dangerously-bypass-approvals-and-sandbox',
            '-C', '--model', '-c', '-m',
        ):
            self.assertIn(flag, contracts[('codex', 'exec')])

        for flag in (
            '--json', '--skip-git-repo-check',
            '--dangerously-bypass-approvals-and-sandbox',
            '--model', '-c',
        ):
            self.assertIn(flag, contracts[('codex', 'exec', 'resume')])

        for flag in ('--format', '--model', '-s'):
            self.assertIn(flag, contracts[('opencode', 'run')])

        for flag in ('-p', '--output-format', '--permission-mode', '--yolo', '-r',
                     '--append-system-prompt'):
            self.assertIn(flag, contracts[('ante',)])

        for flag in ('-p', '--output-format', '--dangerously-skip-permissions',
                     '--model', '--effort', '--conversation'):
            self.assertIn(flag, contracts[('agy',)])


class ResolveBinaryTests(unittest.TestCase):
    def test_prefers_which_and_falls_back_to_opt(self):
        with mock.patch('cli_contract.shutil.which', return_value='/usr/local/bin/claude'):
            self.assertEqual(cli_contract.resolve_binary('claude'), '/usr/local/bin/claude')

        with mock.patch('cli_contract.shutil.which', return_value=None), \
             mock.patch('cli_contract.os.path.isfile', return_value=True), \
             mock.patch('cli_contract.os.access', return_value=True):
            self.assertEqual(cli_contract.resolve_binary('ante'), '/opt/ante/ante')
            self.assertEqual(cli_contract.resolve_binary('agy'), '/opt/antigravity/agy')
            self.assertIsNone(cli_contract.resolve_binary('claude'))


class RunSmokeCheckTests(unittest.TestCase):
    def _contracts(self):
        return {
            ('claude',): ['-p', '--output-format', '--max-turns'],
            ('codex', 'exec'): ['--json', '-C'],
            ('opencode', 'run'): ['--format', '-s'],
            ('ante',): ['-p', '--yolo'],
            ('agy',): ['-p', '--output-format'],
        }

    def test_passes_when_all_versions_and_help_flags_present(self):
        def fake_runner(argv, **kwargs):
            if argv[1:] == ['--version']:
                return subprocess.CompletedProcess(argv, 0, stdout='1.0.0\n', stderr='')
            if argv[0].endswith('opencode') and argv[1:] == ['run', '--help']:
                # opencode writes --help to stderr
                return subprocess.CompletedProcess(argv, 0, stdout='', stderr='  --format\n  -s, --session\n')
            if argv[0].endswith('agy'):
                return subprocess.CompletedProcess(argv, 0, stdout='', stderr='  -p\n  --output-format\n')
            if argv[0].endswith('claude'):
                # --max-turns is in _UNLISTED_HELP_FLAGS so omitting it still passes
                return subprocess.CompletedProcess(argv, 0, stdout='  -p, --print\n  --output-format\n', stderr='')
            if argv[0].endswith('codex'):
                return subprocess.CompletedProcess(argv, 0, stdout='  --json\n  -C, --cd\n', stderr='')
            return subprocess.CompletedProcess(argv, 0, stdout='  -p\n  --yolo\n', stderr='')

        ok, report = cli_contract.run_smoke_check(
            runner=fake_runner,
            resolver=lambda b: f'/usr/local/bin/{b}',
            contracts=self._contracts(),
        )
        self.assertTrue(ok, '\n'.join(report))

    def test_fails_when_flag_missing_from_help(self):
        def fake_runner(argv, **kwargs):
            if argv[1:] == ['--version']:
                return subprocess.CompletedProcess(argv, 0, stdout='1.0.0\n', stderr='')
            if argv[0].endswith('codex'):
                return subprocess.CompletedProcess(argv, 0, stdout='  -C, --cd\n', stderr='')
            return subprocess.CompletedProcess(argv, 0, stdout='  -p\n  --output-format\n  --format\n  -s\n  --yolo\n', stderr='')

        ok, report = cli_contract.run_smoke_check(
            runner=fake_runner,
            resolver=lambda b: f'/usr/local/bin/{b}',
            contracts=self._contracts(),
        )
        self.assertFalse(ok)
        self.assertTrue(any('codex exec: missing flags in --help: --json' in line for line in report))

    def test_fails_when_binary_missing_or_version_nonzero(self):
        def fake_runner(argv, **kwargs):
            if argv[0].endswith('claude') and argv[1:] == ['--version']:
                return subprocess.CompletedProcess(argv, 2, stdout='', stderr='boom')
            return subprocess.CompletedProcess(argv, 0, stdout='  -p  --output-format  --json  -C  --format  -s  --yolo\n', stderr='')

        def fake_resolver(name):
            return None if name == 'ante' else f'/usr/local/bin/{name}'

        ok, report = cli_contract.run_smoke_check(
            runner=fake_runner,
            resolver=fake_resolver,
            contracts=self._contracts(),
        )
        self.assertFalse(ok)
        self.assertTrue(any('FAIL ante: binary not found' in line for line in report))
        self.assertTrue(any('FAIL claude --version (rc=2)' in line for line in report))


if __name__ == '__main__':
    unittest.main()
