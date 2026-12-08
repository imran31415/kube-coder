"""Codex passes the Build/chat ids to the workspace MCP servers (#955).

Codex 0.169.0 starts a stdio MCP server with only HOME, PATH and a few other
variables, plus that server's `env_vars` list. codex_mcp_env.py adds the ids to
`env_vars` for the memory and dashboard servers. These tests pin that it does
exactly that to the file Codex itself writes, changes nothing else, and leaves
the file alone whenever anything is off.

The CONFIG below is verbatim what `codex mcp add` (0.169.0) wrote for the
three built-in servers on top of two unrelated settings.

Run with:    python3 -m unittest tests.codex_mcp_env_test
(from charts/workspace/)
"""

import io
import os
import stat
import sys
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import codex_mcp_env as cme  # noqa: E402

CONFIG = '''model = "gpt-5"

[tui]
notifications = true

[mcp_servers.agent-orchestrator]
command = "python3"
args = ["/tmp/browser/mcp_agent_orchestrator.py"]

[mcp_servers.memory]
command = "python3"
args = ["/home/dev/.claude-memory/mcp_memory.py"]

[mcp_servers.dashboard]
command = "python3"
args = ["/tmp/browser/mcp_dashboard.py"]
'''

IDS = ['KC_TASK_ID', 'KC_HYPERVISOR_THREAD_ID', 'KC_RUNNER_CONTEXT']


class PatchTests(unittest.TestCase):

    def test_adds_the_ids_to_memory_and_dashboard_only(self):
        text, patched = cme.patch(CONFIG)
        self.assertEqual(patched, ['memory', 'dashboard'])
        cfg = tomllib.loads(text)
        self.assertEqual(cfg['mcp_servers']['memory']['env_vars'], IDS)
        self.assertEqual(cfg['mcp_servers']['dashboard']['env_vars'], IDS)
        self.assertNotIn('env_vars', cfg['mcp_servers']['agent-orchestrator'])
        # Everything else is exactly as Codex wrote it.
        self.assertEqual(cfg['model'], 'gpt-5')
        self.assertEqual(cfg['tui'], {'notifications': True})
        self.assertEqual(cfg['mcp_servers']['memory']['args'],
                         ['/home/dev/.claude-memory/mcp_memory.py'])
        self.assertEqual(text.replace(cme._LINE + '\n', ''), CONFIG)

    def test_running_again_changes_nothing(self):
        once, _ = cme.patch(CONFIG)
        twice, patched = cme.patch(once)
        self.assertEqual((twice, patched), (once, []))

    def test_env_vars_set_on_purpose_are_left_alone(self):
        own = CONFIG.replace('[mcp_servers.memory]\n',
                             '[mcp_servers.memory]\nenv_vars = ["MY_VAR"]\n')
        text, patched = cme.patch(own)
        self.assertEqual(patched, ['dashboard'])
        self.assertEqual(tomllib.loads(text)['mcp_servers']['memory']['env_vars'], ['MY_VAR'])

    def test_a_quoted_header_and_a_missing_server(self):
        quoted = '[mcp_servers."memory"]\ncommand = "python3"\nargs = []'
        text, patched = cme.patch(quoted)
        self.assertEqual(patched, ['memory'])
        self.assertEqual(tomllib.loads(text)['mcp_servers']['memory']['env_vars'], IDS)
        self.assertEqual(cme.patch('model = "x"\n'), ('model = "x"\n', []))

    def test_an_inline_table_is_not_touched(self):
        inline = 'mcp_servers = { memory = { command = "python3" } }\n'
        self.assertEqual(cme.patch(inline), (inline, []))

    def test_a_broken_file_raises_instead_of_guessing(self):
        with self.assertRaises(tomllib.TOMLDecodeError):
            cme.patch('[mcp_servers.memory\ncommand = ')


class MainTests(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, 'config.toml')

    def run_main(self, path=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cme.main(['codex_mcp_env.py', path or self.path])
        return code, out.getvalue(), err.getvalue()

    def write(self, text, mode=0o600):
        with open(self.path, 'w', encoding='utf-8') as f:
            f.write(text)
        os.chmod(self.path, mode)

    def read(self):
        with open(self.path, encoding='utf-8') as f:
            return f.read()

    def test_patches_the_file_in_place_and_keeps_its_mode(self):
        self.write(CONFIG, 0o600)
        code, out, _ = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn('Codex now passes KC_TASK_ID', out)
        self.assertEqual(tomllib.loads(self.read())['mcp_servers']['memory']['env_vars'], IDS)
        if os.name == 'posix':
            self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertFalse(os.path.exists(self.path + '.tmp'))
        # A second boot finds it already set.
        code, out, _ = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn('nothing to add', out)

    def test_a_broken_file_is_left_unchanged_with_a_warning(self):
        self.write('[mcp_servers.memory\n')
        code, _, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn('left unchanged', err)
        self.assertEqual(self.read(), '[mcp_servers.memory\n')

    def test_no_config_yet_is_fine(self):
        code, out, _ = self.run_main(os.path.join(self.dir.name, 'absent.toml'))
        self.assertEqual(code, 0)
        self.assertIn('does not exist', out)


if __name__ == '__main__':
    unittest.main()
