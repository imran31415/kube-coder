"""The public-demo file gate on reads (#1174).

In AUTH_MODE=none (the unauthenticated public demo) every file endpoint stays
inside PUBLIC_FILE_ROOT, when one is set, and never shows a hidden (dot) path:

  * A PUBLIC_FILE_ROOT that doesn't resolve under /home/dev fails closed:
    every public read answers 503, it never widens to all of /home/dev.
Authed modes are unchanged.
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


class AuthedUnchangedTests(_Base):
    """The public gate never touches an authed read."""

    AUTH_MODE = 'oauth2'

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
