"""Stale file references in memories (#956, memory/stale_refs.py).

A memory that names a file which no longer exists is flagged so the agent
checks before relying on it (acceptance 2). Absolute workspace paths are
checked as written; repo-relative paths only against a working folder that
has the path's first folder. Everything runs against a temp folder standing
in for /home/dev.

Run with:    python3 -m unittest tests.stale_refs_test
(from charts/workspace/)
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from memory import stale_refs  # noqa: E402
from memory.stale_refs import find_stale_refs  # noqa: E402


class StaleRefsTestCase(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # POSIX-style paths, as in the workspace, whatever the test host.
        self.root = tmp.name.replace(os.sep, '/')
        self.repo = self.root + '/repo'
        os.makedirs(self.repo + '/src')
        open(self.repo + '/src/app.py', 'w').close()
        open(self.root + '/notes.md', 'w').close()

    def stale(self, text, base_dir=None):
        return find_stale_refs(text, base_dir, root=self.root)


class AbsolutePathTests(StaleRefsTestCase):

    def test_present_and_missing(self):
        text = f'Notes in {self.root}/notes.md, config in {self.root}/gone/config.yaml'
        self.assertEqual(self.stale(text), [f'{self.root}/gone/config.yaml'])

    def test_trailing_punctuation_is_not_part_of_the_path(self):
        self.assertEqual(self.stale(f'See {self.root}/notes.md. Then {self.root}/x.txt,'),
                         [f'{self.root}/x.txt'])

    def test_a_url_or_home_shorthand_is_not_a_workspace_path(self):
        self.assertEqual(self.stale(f'https://example.com{self.root}/gone.txt'), [])
        self.assertEqual(self.stale(f'~{self.root}/gone.txt'), [])

    def test_nothing_is_checked_when_the_root_does_not_exist(self):
        missing_root = self.root + '/no-such-home'
        self.assertEqual(find_stale_refs(f'{missing_root}/x.txt', root=missing_root), [])

    def test_bounded_and_deduplicated(self):
        many = ' '.join(f'{self.root}/gone{i}.txt' for i in range(15))
        self.assertEqual(len(self.stale(many)), stale_refs.MAX_REFS)
        twice = f'{self.root}/a.txt and {self.root}/a.txt'
        self.assertEqual(self.stale(twice), [f'{self.root}/a.txt'])

    def test_only_the_first_part_of_a_long_value_is_scanned(self):
        text = 'x' * stale_refs.SCAN_CHARS + f' {self.root}/gone.txt'
        self.assertEqual(self.stale(text), [])

    def test_a_path_that_cannot_be_checked_counts_as_present(self):
        with mock.patch.object(stale_refs.os.path, 'exists',
                               side_effect=OSError('permission denied')):
            self.assertEqual(self.stale(f'{self.root}/locked.txt'), [])

    def test_non_text_is_ignored(self):
        for value in (None, 42, '', ['a']):
            self.assertEqual(self.stale(value), [])


class RelativePathTests(StaleRefsTestCase):

    def test_checked_inside_the_working_folder(self):
        text = 'Entry point src/app.py; helper src/util/helpers.py'
        self.assertEqual(self.stale(text, self.repo), ['src/util/helpers.py'])

    def test_dot_slash_is_normalised_and_parent_paths_skipped(self):
        self.assertEqual(self.stale('./src/gone.py and ../other/x.py', self.repo),
                         ['src/gone.py'])

    def test_a_path_from_another_repo_is_not_reported(self):
        # This repo has no `charts/` folder: the memory is about another repo.
        self.assertEqual(self.stale('see charts/workspace/start.sh', self.repo), [])

    def test_words_without_an_extension_are_not_paths(self):
        self.assertEqual(self.stale('and/or, owner/repo, src/folder', self.repo), [])

    def test_without_a_working_folder_only_absolute_paths_are_checked(self):
        self.assertEqual(self.stale('src/gone.py'), [])


class AnnotateTests(unittest.TestCase):

    def test_adds_the_field_only_when_something_is_missing(self):
        with tempfile.TemporaryDirectory() as repo:
            os.makedirs(os.path.join(repo, 'src'))
            rows = [{'key': 'a', 'value': 'see src/gone.py'},
                    {'key': 'b', 'value': 'plain text'},
                    'not a row']
            out = stale_refs.annotate(rows, base_dir=repo)
        self.assertIs(out[0], rows[0])
        self.assertEqual(out[0]['stale_refs'], ['src/gone.py'])
        self.assertNotIn('stale_refs', out[1])
        self.assertEqual(out[2], 'not a row')

    def test_warning_line(self):
        self.assertEqual(stale_refs.warning_line(['/home/dev/a', 'src/b.py']),
                         'Names files that no longer exist: /home/dev/a, src/b.py. '
                         'Check before relying on it.')


if __name__ == '__main__':
    unittest.main()
