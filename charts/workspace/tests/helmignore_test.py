"""The workspace chart must not bundle the Python backend.

Helm stores every release (chart files included) in a Secret capped at
1048576 bytes. The backend ships in the image (devlaptop/Dockerfile ->
/opt/browser-src), and no template reads a .py file, yet .helmignore used to
name modules one by one. Each module split out of server.py was bundled again
until #985's task_manager.py pushed v1.93.0's release Secret over the cap:
"Secret ... is invalid: data: Too long: may not be more than 1048576 bytes".

Run with:    python3 -m unittest tests.helmignore_test
(from charts/workspace/)
"""

import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CHART = os.path.dirname(HERE)


def _ignore_lines():
    with open(os.path.join(CHART, '.helmignore'), encoding='utf-8') as f:
        return {ln.strip() for ln in f
                if ln.strip() and not ln.lstrip().startswith('#')}


class HelmignoreTest(unittest.TestCase):
    def test_every_python_module_is_excluded_by_pattern(self):
        self.assertIn('*.py', _ignore_lines())

    def test_every_python_package_directory_is_excluded(self):
        ignored = _ignore_lines()
        # Directories the chart does need (templates/) or already drops
        # wholesale (tests/), and the SPA, whose own rules are listed per file.
        skip = {'templates', 'tests', 'web', '__pycache__'}
        for name in sorted(os.listdir(CHART)):
            path = os.path.join(CHART, name)
            if not os.path.isdir(path) or name in skip or name.startswith('.'):
                continue
            has_py = any(fn.endswith('.py')
                         for _root, _dirs, files in os.walk(path)
                         for fn in files)
            if has_py:
                with self.subTest(package=name):
                    self.assertIn(f'{name}/', ignored,
                                  f'{name}/ holds Python and would be bundled '
                                  'into the chart (and the release Secret)')

    def test_no_template_reads_a_python_file(self):
        """The premise of excluding them: nothing renders from them."""
        tdir = os.path.join(CHART, 'templates')
        pat = re.compile(r'\.Files\.(?:Get|Glob|Lines|AsConfig|AsSecrets)'
                         r'\s+"[^"]*\.py')
        for name in os.listdir(tdir):
            with open(os.path.join(tdir, name), encoding='utf-8') as f:
                with self.subTest(template=name):
                    self.assertIsNone(pat.search(f.read()))


if __name__ == '__main__':
    unittest.main()
