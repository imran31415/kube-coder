"""The public-demo file gate on reads and on the folder listing (#1174).

In AUTH_MODE=none (the unauthenticated public demo) every file endpoint stays
inside PUBLIC_FILE_ROOT, when one is set, and never shows a hidden (dot) path:

  * A PUBLIC_FILE_ROOT that doesn't resolve under /home/dev fails closed:
    every public read answers 503, it never widens to all of /home/dev.
  * GET /api/files/list applies the same rule as the reads to the folder it
    lists (404, whether or not the folder exists), and judges each entry by
    where it resolves, so a link to a hidden or out-of-root file isn't listed.

Authed modes are unchanged; their list tests live in files_api_test.py.
Every suite runs over a temp dir (the CI runner has no /home/dev).

Run with:
    cd charts/workspace && python3 -m unittest tests.files_public_gate_test
"""

import logging
import os
import shutil
import tempfile
import unittest
import urllib.parse
from unittest import mock

from tests.files_api_test import _Base, server  # noqa: E402

UNAVAILABLE = {'error': 'Files are not available.', 'code': 'files_unavailable'}
NOT_A_DIR = {'error': 'not a directory', 'code': 'not_a_directory'}


class _PublicBase(_Base):
    READONLY = True
    AUTH_MODE = 'none'
    # None leaves server.PUBLIC_FILE_ROOT empty for the suite.
    PUBLIC_FILE_ROOT = None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._pfr_save = server.PUBLIC_FILE_ROOT
        server.PUBLIC_FILE_ROOT = cls.PUBLIC_FILE_ROOT or ''

    @classmethod
    def tearDownClass(cls):
        server.PUBLIC_FILE_ROOT = cls._pfr_save
        super().tearDownClass()

    def _get(self, endpoint, rel):
        q = urllib.parse.quote(rel, safe='')
        return self._req('GET', f'/api/files/{endpoint}?path={q}')[:2]

    def _names(self, rel):
        status, body = self._get('list', rel)
        self.assertEqual(status, 200, body)
        return [e['name'] for e in body['entries']]


class PublicBadRootReadTests(_PublicBase):
    """(a) A PUBLIC_FILE_ROOT that escapes /home/dev refuses every public read,
    with the same answer whether or not the file exists."""

    PUBLIC_FILE_ROOT = '../outside-home'
    READS = ('download', 'raw', 'stat', 'preview', 'view')

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # A media file and a document, so raw and view can't refuse on type.
        with open(os.path.join(cls.tmpdir, 'pic.png'), 'wb') as f:
            f.write(b'\x89PNG\r\n')
        with open(os.path.join(cls.tmpdir, 'doc.pdf'), 'wb') as f:
            f.write(b'%PDF-1.4\n')

    def _assert_unavailable(self, endpoint, rel):
        with self.assertLogs('workspace', level='ERROR') as logs:
            status, body = self._get(endpoint, rel)
        self.assertEqual((status, body), (503, UNAVAILABLE), f'{endpoint} {rel}')
        events = [r for r in logs.records if getattr(r, 'event', None) == 'files_public_root_invalid']
        self.assertTrue(events, logs.output)
        self.assertEqual(events[0].fields, {'endpoint': endpoint,
                                            'public_file_root': '../outside-home'})

    def test_every_read_of_an_existing_file_is_refused(self):
        targets = {'download': 'hello.txt', 'raw': 'pic.png', 'stat': 'hello.txt',
                   'preview': 'hello.txt', 'view': 'doc.pdf'}
        for endpoint in self.READS:
            with self.subTest(endpoint=endpoint):
                self._assert_unavailable(endpoint, targets[endpoint])

    def test_a_missing_file_gets_the_same_answer(self):
        for endpoint in self.READS:
            with self.subTest(endpoint=endpoint):
                self._assert_unavailable(endpoint, 'no-such-file.txt')

    def test_the_listing_is_refused_too(self):
        self._assert_unavailable('list', '')
        self._assert_unavailable('list', 'sub')

    def test_a_path_that_leaves_home_is_still_a_400(self):
        status, _ = self._get('download', '../../etc/passwd')
        self.assertEqual(status, 400)


class PublicSymlinkedRootTests(_PublicBase):
    """(a) A root that resolves out of /home/dev through a symlink fails closed
    the same way."""

    PUBLIC_FILE_ROOT = 'demo-link'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.outside = os.path.realpath(tempfile.mkdtemp(prefix='kc-outside-'))
        with open(os.path.join(cls.outside, 'there.txt'), 'w') as f:
            f.write('outside\n')
        os.symlink(cls.outside, os.path.join(cls.tmpdir, 'demo-link'))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.outside, ignore_errors=True)
        super().tearDownClass()

    def test_reads_are_refused(self):
        with self.assertLogs('workspace', level='ERROR'):
            self.assertEqual(self._get('download', 'hello.txt'), (503, UNAVAILABLE))
            self.assertEqual(self._get('stat', 'sub'), (503, UNAVAILABLE))
            self.assertEqual(self._get('list', ''), (503, UNAVAILABLE))


class PublicListHiddenTests(_PublicBase):
    """(b) No root set: a hidden folder isn't listed, and a link to a hidden
    file or folder isn't an entry."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        os.symlink(os.path.join(cls.tmpdir, '.claude-tasks', '.api-token'),
                   os.path.join(cls.tmpdir, 'sub', 'token.txt'))
        os.symlink(os.path.join(cls.tmpdir, '.ssh'), os.path.join(cls.tmpdir, 'keys'))
        os.symlink(os.path.join(cls.tmpdir, 'hello.txt'), os.path.join(cls.tmpdir, 'sub', 'hi.txt'))

    def test_a_hidden_folder_is_a_404(self):
        for rel in ('.ssh', '.claude-tasks', '.config/gh'):
            with self.subTest(rel=rel):
                self.assertEqual(self._get('list', rel), (404, NOT_A_DIR))

    def test_a_missing_hidden_folder_gets_the_same_answer(self):
        self.assertEqual(self._get('list', '.nope'), (404, NOT_A_DIR))
        self.assertEqual(self._get('list', 'nope'), (404, NOT_A_DIR))

    def test_a_link_to_a_hidden_folder_is_a_404(self):
        self.assertEqual(self._get('list', 'keys'), (404, NOT_A_DIR))

    def test_a_link_to_a_hidden_target_is_not_an_entry(self):
        # (d): token.txt -> .claude-tasks/.api-token must not report its size.
        names = self._names('sub')
        self.assertNotIn('token.txt', names)
        self.assertIn('nested.txt', names)
        self.assertNotIn('keys', self._names(''))

    def test_a_link_to_a_public_file_is_listed(self):
        status, body = self._get('list', 'sub')
        self.assertEqual(status, 200)
        hi = [e for e in body['entries'] if e['name'] == 'hi.txt']
        self.assertEqual(len(hi), 1)
        self.assertEqual(hi[0]['size'], len('hello world\n'))

    def test_home_lists_ordinary_entries(self):
        status, body = self._get('list', '')
        self.assertEqual(status, 200)
        self.assertEqual([e['name'] for e in body['entries']],
                         ['emptydir', 'sub', 'binary.bin', 'hello.txt'])
        self.assertEqual(body['hidden_count'], 4)


class PublicListRootTests(_PublicBase):
    """(c) With a root set, a folder outside it isn't listed, and a link inside
    it is judged by where it points."""

    PUBLIC_FILE_ROOT = 'demo'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        demo = os.path.join(cls.tmpdir, 'demo')
        os.makedirs(os.path.join(demo, 'deep'))
        with open(os.path.join(demo, 'sample.txt'), 'w') as f:
            f.write('sample\n')
        os.symlink(os.path.join(cls.tmpdir, 'hello.txt'), os.path.join(demo, 'outside.txt'))
        os.symlink(os.path.join(cls.tmpdir, 'sub'), os.path.join(demo, 'outside-dir'))
        os.symlink(os.path.join(cls.tmpdir, '.env'), os.path.join(demo, 'env.txt'))
        os.symlink(os.path.join(demo, 'sample.txt'), os.path.join(demo, 'inside.txt'))

    def test_a_folder_outside_the_root_is_a_404(self):
        self.assertEqual(self._get('list', 'sub'), (404, NOT_A_DIR))
        self.assertEqual(self._get('list', 'emptydir'), (404, NOT_A_DIR))

    def test_a_missing_folder_outside_the_root_gets_the_same_answer(self):
        self.assertEqual(self._get('list', 'no-such-dir'), (404, NOT_A_DIR))

    def test_a_link_into_a_folder_outside_the_root_is_a_404(self):
        self.assertEqual(self._get('list', 'demo/outside-dir'), (404, NOT_A_DIR))

    def test_the_root_lists_only_what_the_reads_serve(self):
        self.assertEqual(self._names('demo'), ['deep', 'inside.txt', 'sample.txt'])

    def test_a_folder_inside_the_root_lists(self):
        self.assertEqual(self._names('demo/deep'), [])

    def test_home_shows_only_the_way_to_the_root(self):
        # Home is the Files page's first folder: it leads to the root and
        # shows nothing else, not even how many hidden entries it has.
        status, body = self._get('list', '')
        self.assertEqual(status, 200)
        self.assertEqual([e['name'] for e in body['entries']], ['demo'])
        self.assertEqual(body['entries'][0]['kind'], 'dir')
        self.assertEqual(body['hidden_count'], 0)

    def test_reads_outside_the_root_still_404(self):
        self.assertEqual(self._get('download', 'hello.txt')[0], 404)
        self.assertEqual(self._get('download', 'demo/outside.txt')[0], 404)
        self.assertEqual(self._get('download', 'demo/sample.txt')[0], 200)


class PublicNestedRootTests(_PublicBase):
    """A root two levels down: each folder above it shows only the next step."""

    PUBLIC_FILE_ROOT = 'site/public'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        os.makedirs(os.path.join(cls.tmpdir, 'site', 'public'))
        os.makedirs(os.path.join(cls.tmpdir, 'site', 'private'))
        with open(os.path.join(cls.tmpdir, 'site', 'secret.txt'), 'w') as f:
            f.write('x\n')

    def test_each_folder_above_the_root_leads_to_it(self):
        self.assertEqual(self._names(''), ['site'])
        self.assertEqual(self._names('site'), ['public'])
        self.assertEqual(self._get('list', 'site/private'), (404, NOT_A_DIR))

    def test_stat_answers_for_the_folders_the_listing_shows(self):
        # The Files page stats each folder it opens before listing it.
        self.assertEqual(self._get('stat', 'site'), (200, {'path': 'site', 'kind': 'dir', 'dir': 'site'}))
        self.assertEqual(self._get('stat', 'site/public')[0], 200)
        self.assertEqual(self._get('stat', 'site/private')[0], 404)
        self.assertEqual(self._get('stat', 'site/secret.txt')[0], 404)
        self.assertEqual(self._get('download', 'site/secret.txt')[0], 404)


class AuthedListUnchangedTests(_Base):
    """The public gate never touches an authed listing: hidden folders list and
    a link reports its target's details, as before."""

    AUTH_MODE = 'oauth2'

    def test_authed_lists_a_hidden_folder(self):
        status, body, _ = self._req('GET', '/api/files/list?path=.ssh')
        self.assertEqual(status, 200)
        self.assertEqual([e['name'] for e in body['entries']], ['id_ed25519'])

    def test_authed_lists_a_link_with_its_targets_details(self):
        link = os.path.join(self.tmpdir, 'sub', 'token.txt')
        os.symlink(os.path.join(self.tmpdir, '.claude-tasks', '.api-token'), link)
        self.addCleanup(os.unlink, link)
        status, body, _ = self._req('GET', '/api/files/list?path=sub')
        self.assertEqual(status, 200)
        token = [e for e in body['entries'] if e['name'] == 'token.txt']
        self.assertEqual(token[0]['size'], len('secret-token\n'))

    def test_authed_reads_ignore_a_bad_root(self):
        with mock.patch.object(server, 'PUBLIC_FILE_ROOT', '../outside-home'):
            status, body, _ = self._req('GET', '/api/files/download?path=hello.txt')
        self.assertEqual((status, body), (200, b'hello world\n'))


class PublicFileRootStartupLogTests(unittest.TestCase):
    """The pod's startup log says when PUBLIC_FILE_ROOT is set but invalid."""

    def _boot_lines(self, setting):
        home = os.path.realpath(tempfile.mkdtemp(prefix='kc-boot-'))
        self.addCleanup(shutil.rmtree, home, True)
        with mock.patch.object(server.files_routes.FilesRoutes, 'HOME_DEV', home), \
                mock.patch.object(server, 'PUBLIC_FILE_ROOT', setting), \
                mock.patch.object(server, 'AUTH_MODE', 'none'), \
                mock.patch.object(server, 'READONLY_MODE', True), \
                self.assertLogs('workspace', level='INFO') as logs:
            server._check_safety_invariants()
        return logs

    def test_an_invalid_root_warns_at_startup(self):
        logs = self._boot_lines('../srv')
        warned = [r for r in logs.records if getattr(r, 'event', None) == 'files_public_root_invalid']
        self.assertEqual(len(warned), 1, logs.output)
        self.assertEqual(warned[0].levelno, logging.WARNING)
        self.assertEqual(warned[0].fields['public_file_root'], '../srv')
        self.assertIn('disabled', warned[0].fields['effect'])

    def test_a_valid_root_logs_the_confinement(self):
        logs = self._boot_lines('demo')
        self.assertFalse([r for r in logs.records
                          if getattr(r, 'event', None) == 'files_public_root_invalid'])
        self.assertTrue(any("PUBLIC_FILE_ROOT='demo'" in line for line in logs.output), logs.output)


if __name__ == '__main__':
    unittest.main()
