"""scripts/check-start-sh.sh syntax-checks the RENDERED boot script (#1001).

charts/workspace/start.sh is a Helm template, so raw `bash -n` on it always
fails. The script renders the entrypoint configmap for two value sets (chart
defaults, and codeServer + t3 disabled), extracts data["start.sh"] and runs
`bash -n` on each. These tests run it against the real chart (must pass) and
against a copy of the chart whose start.sh has a bash syntax error inside one
side of a conditional (must fail, naming only the value set that renders it).

Needs helm; skipped without it. CI runs it in the helm-lint job.
"""

import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CHART = os.path.dirname(HERE)
REPO = os.path.dirname(os.path.dirname(CHART))
SCRIPT = os.path.join(REPO, 'scripts', 'check-start-sh.sh')

DEFAULTS = 'chart defaults'
DISABLED = 'codeServer+t3 disabled'

# A line only the codeServer.enabled=true branch renders, and one only the
# t3.enabled=false branch renders. A syntax error after either must be caught
# by exactly one of the two value sets.
CODE_SERVER_ON_LINE = '    /home/dev > /tmp/code-server.log 2>&1 &\nfi\n{{- else }}\n'
T3_OFF_LINE = 'log_stage "T3 Code disabled (t3.enabled=false); skipping launch"\n'
BROKEN = 'if then fi ((\n'


def run(chart=None):
    args = ['bash', SCRIPT] + ([chart] if chart else [])
    return subprocess.run(args, capture_output=True, text=True, timeout=120)


@unittest.skipUnless(shutil.which('helm'), 'needs helm')
class CheckStartShTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def chart_with(self, anchor, inject_before=True):
        """Copy the chart and put a bash syntax error next to `anchor`."""
        dst = os.path.join(self.tmp, 'workspace')
        shutil.copytree(CHART, dst, ignore=shutil.ignore_patterns(
            'web', 'node_modules', '__pycache__', '*.pyc'))
        path = os.path.join(dst, 'start.sh')
        with open(path) as f:
            src = f.read()
        self.assertEqual(src.count(anchor), 1, f'anchor not unique in start.sh: {anchor!r}')
        if inject_before:
            # anchor starts inside the branch: break the line right after it
            first, rest = anchor.split('\n', 1)
            src = src.replace(anchor, first + '\n' + BROKEN + rest)
        else:
            src = src.replace(anchor, anchor + BROKEN)
        with open(path, 'w') as f:
            f.write(src)
        return dst

    def test_real_chart_passes_both_value_sets(self):
        r = run()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f'ok   [{DEFAULTS}]', r.stdout)
        self.assertIn(f'ok   [{DISABLED}]', r.stdout)

    def test_error_in_enabled_branch_fails_and_names_defaults(self):
        r = run(self.chart_with(CODE_SERVER_ON_LINE))
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f'FAIL [{DEFAULTS}]', r.stderr)
        self.assertIn(f'ok   [{DISABLED}]', r.stdout)

    def test_error_in_disabled_branch_fails_and_names_disabled_set(self):
        r = run(self.chart_with(T3_OFF_LINE, inject_before=False))
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f'FAIL [{DISABLED}]', r.stderr)
        self.assertIn(f'ok   [{DEFAULTS}]', r.stdout)


if __name__ == '__main__':
    unittest.main()
