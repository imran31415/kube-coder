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

import json
import logging
import os
import shutil
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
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

    def test_a_path_that_leaves_home_gets_the_same_answer(self):
        # Not a 400: in the public demo the answer never depends on the path.
        self._assert_unavailable('download', '../../etc/passwd')
        self._assert_unavailable('stat', '.ssh/../..')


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
        # Home has four dot entries; the public isn't told even that.
        self.assertEqual(body['hidden_count'], 0)

    def test_no_public_listing_counts_hidden_entries(self):
        with open(os.path.join(self.tmpdir, 'sub', '.secret'), 'w') as f:
            f.write('x\n')
        self.addCleanup(os.unlink, os.path.join(self.tmpdir, 'sub', '.secret'))
        status, body = self._get('list', 'sub')
        self.assertEqual((status, body['hidden_count']), (200, 0))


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
        self.assertEqual(body['entries'], [{'name': 'demo', 'kind': 'dir', 'size': 0, 'mtime': 0}])
        self.assertEqual(body['hidden_count'], 0)

    def test_the_root_listing_counts_no_hidden_entries(self):
        with open(os.path.join(self.tmpdir, 'demo', '.env'), 'w') as f:
            f.write('x\n')
        self.addCleanup(os.unlink, os.path.join(self.tmpdir, 'demo', '.env'))
        status, body = self._get('list', 'demo')
        self.assertEqual((status, body['hidden_count']), (200, 0))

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

    def test_a_step_entry_shows_no_size_or_change_time(self):
        # The folder's mtime would say when something next to the root last
        # changed; size and mtime are 0 on every step.
        for rel, name in (('', 'site'), ('site', 'public')):
            with self.subTest(rel=rel):
                status, body = self._get('list', rel)
                self.assertEqual(status, 200)
                self.assertEqual(body['entries'], [{'name': name, 'kind': 'dir', 'size': 0, 'mtime': 0}])
                self.assertEqual(body['hidden_count'], 0)
        self.assertEqual(self._get('list', 'site/private'), (404, NOT_A_DIR))

    def test_stat_answers_for_the_folders_the_listing_shows(self):
        # The Files page stats each folder it opens before listing it.
        self.assertEqual(self._get('stat', 'site'), (200, {'path': 'site', 'kind': 'dir', 'dir': 'site'}))
        self.assertEqual(self._get('stat', 'site/public')[0], 200)
        self.assertEqual(self._get('stat', 'site/private')[0], 404)
        self.assertEqual(self._get('stat', 'site/secret.txt')[0], 404)
        self.assertEqual(self._get('download', 'site/secret.txt')[0], 404)


class _ProbeBase(_PublicBase):
    """Review of #1175: whether a path exists must not change a public answer.
    Each probe asks the same request with a symlink in place and again with
    it removed, and compares status, content type and body byte for byte."""

    def _raw(self, endpoint, query):
        url = self._url(f'/api/files/{endpoint}?{query}')
        try:
            with urllib.request.urlopen(url, timeout=5) as resp:
                return resp.status, resp.headers.get('Content-Type'), resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get('Content-Type'), e.read()

    def _probe(self, link, target, endpoint, query):
        """(answer with the link, answer without it)."""
        path = os.path.join(self.tmpdir, link)
        os.symlink(target, path)
        try:
            with_link = self._raw(endpoint, query)
        finally:
            os.unlink(path)
        return with_link, self._raw(endpoint, query)

    def _assert_same(self, link, target, endpoint, rel):
        q = 'path=' + urllib.parse.quote(rel, safe='')
        with_link, without = self._probe(link, target, endpoint, q)
        self.assertEqual(with_link, without, f'{endpoint} {rel}')
        return without


class PublicSymlinkProbeTests(_ProbeBase):
    """No root set: hidden links, dot-dot through them, links out of home."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.outside = os.path.realpath(tempfile.mkdtemp(prefix='kc-outside-'))
        with open(os.path.join(cls.outside, 'secret'), 'w') as f:
            f.write('x\n')
        with open(os.path.join(cls.tmpdir, 'pic.png'), 'wb') as f:
            f.write(b'\x89PNG\r\n')
        with open(os.path.join(cls.tmpdir, 'doc.pdf'), 'wb') as f:
            f.write(b'%PDF-1.4\n')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.outside, ignore_errors=True)
        super().tearDownClass()

    def test_dot_dot_through_a_hidden_link_lists_and_stats_the_same(self):
        # Real pods create /home/dev/.ssh as a symlink at boot.
        ssh = os.path.join(self.tmpdir, '.ssh')
        for endpoint in ('stat', 'list'):
            with self.subTest(endpoint=endpoint):
                status, _, _ = self._assert_same('.sshlink', ssh, endpoint, '.sshlink/..')
                self.assertEqual(status, 404)

    def test_reads_through_a_hidden_link_answer_the_same(self):
        # The link goes two levels down, like .ssh -> .credentials/.ssh, so
        # ../.. through it lands back in home; without it, the path escapes.
        gh = os.path.join(self.tmpdir, '.config', 'gh')
        for endpoint, name in (('download', 'hello.txt'), ('preview', 'hello.txt'),
                               ('raw', 'pic.png'), ('view', 'doc.pdf')):
            with self.subTest(endpoint=endpoint):
                status, _, _ = self._assert_same('.ghlink', gh, endpoint, f'.ghlink/../../{name}')
                self.assertEqual(status, 404)

    def test_a_hidden_link_out_of_home_answers_like_a_missing_one(self):
        for endpoint in ('stat', 'list', 'download', 'preview', 'raw', 'view'):
            with self.subTest(endpoint=endpoint):
                status, _, _ = self._assert_same('.outlink', self.outside, endpoint, '.outlink/secret')
                self.assertEqual(status, 404)

    def test_a_visible_link_out_of_home_answers_like_a_missing_one(self):
        for endpoint in ('stat', 'list', 'download', 'preview', 'raw', 'view'):
            with self.subTest(endpoint=endpoint):
                self._assert_same('escape', self.outside, endpoint, 'escape/secret')

    def test_a_visible_link_to_a_hidden_target_answers_like_a_missing_one(self):
        token = os.path.join(self.tmpdir, '.claude-tasks', '.api-token')
        ssh = os.path.join(self.tmpdir, '.ssh')
        for endpoint in ('stat', 'list', 'download', 'preview'):
            with self.subTest(endpoint=endpoint):
                self._assert_same('sub/token.txt', token, endpoint, 'sub/token.txt')
                self._assert_same('keys', ssh, endpoint, 'keys')
                self._assert_same('keys', ssh, endpoint, 'keys/id_ed25519')

    def test_a_stat_through_a_visible_private_link_reads_as_missing(self):
        token = os.path.join(self.tmpdir, '.claude-tasks', '.api-token')
        _, _, body = self._assert_same('sub/token.txt', token, 'stat', 'sub/token.txt')
        self.assertEqual(json.loads(body), {'path': 'sub/token.txt', 'kind': 'missing', 'dir': 'sub'})

    def test_a_path_out_of_home_is_the_public_404(self):
        missing = self._raw('download', 'path=no-such-file')
        for endpoint in ('download', 'stat'):
            with self.subTest(endpoint=endpoint):
                status, _, _ = self._raw(endpoint, 'path=' + urllib.parse.quote('../../etc/passwd'))
                self.assertEqual(status, 404)
        self.assertEqual(self._raw('download', 'path=' + urllib.parse.quote('../../etc/passwd')), missing)
        self.assertEqual(self._raw('list', 'path=..'), self._raw('list', 'path=no-such-dir'))

    def test_find_answers_the_same_for_a_hidden_link(self):
        ssh = os.path.join(self.tmpdir, '.ssh')
        with_link, without = self._probe('.sshlink', ssh, 'find', 'name=.sshlink')
        self.assertEqual(with_link, without)
        self.assertEqual(json.loads(without[2])['matches'], [])


class PublicRootSymlinkProbeTests(_ProbeBase):
    """With a root set: the same probes inside it."""

    PUBLIC_FILE_ROOT = 'demo'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        os.makedirs(os.path.join(cls.tmpdir, 'demo'))
        with open(os.path.join(cls.tmpdir, 'demo', 'ok.txt'), 'w') as f:
            f.write('ok\n')

    def test_dot_dot_through_a_hidden_link_in_the_root(self):
        gh = os.path.join(self.tmpdir, '.config', 'gh')
        for endpoint in ('download', 'stat', 'list'):
            with self.subTest(endpoint=endpoint):
                status, _, _ = self._assert_same('.ghlink', gh, endpoint, '.ghlink/../../demo/ok.txt')
                self.assertEqual(status, 404)

    def test_a_link_in_the_root_to_outside_it_reads_as_missing(self):
        hello = os.path.join(self.tmpdir, 'hello.txt')
        sub = os.path.join(self.tmpdir, 'sub')
        for endpoint in ('stat', 'download', 'preview'):
            with self.subTest(endpoint=endpoint):
                self._assert_same('demo/out.txt', hello, endpoint, 'demo/out.txt')
        for endpoint in ('stat', 'list'):
            with self.subTest(endpoint=endpoint):
                self._assert_same('demo/outdir', sub, endpoint, 'demo/outdir')
                self._assert_same('demo/outdir', sub, endpoint, 'demo/outdir/nested.txt')

    def test_a_link_to_home_is_not_a_way_in(self):
        # Home lists only the way to the root, but only when reached by name:
        # a link to it answers like a missing folder.
        self._assert_same('demo/up', self.tmpdir, 'list', 'demo/up')
        self._assert_same('homelink', self.tmpdir, 'list', 'homelink')
        self._assert_same('homelink', self.tmpdir, 'stat', 'homelink')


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
    """The pod's startup log says when PUBLIC_FILE_ROOT is set but unusable:
    it doesn't resolve under /home/dev, or it is hidden, missing or a file."""

    def _boot_lines(self, setting, make=None):
        home = os.path.realpath(tempfile.mkdtemp(prefix='kc-boot-'))
        self.addCleanup(shutil.rmtree, home, True)
        if make:
            make(home)
        with mock.patch.object(server.files_routes.FilesRoutes, 'HOME_DEV', home), \
                mock.patch.object(server, 'PUBLIC_FILE_ROOT', setting), \
                mock.patch.object(server, 'AUTH_MODE', 'none'), \
                mock.patch.object(server, 'READONLY_MODE', True), \
                self.assertLogs('workspace', level='INFO') as logs:
            server._check_safety_invariants()
        return logs

    @staticmethod
    def _events(logs, name):
        return [r for r in logs.records if getattr(r, 'event', None) == name]

    def test_an_invalid_root_warns_at_startup(self):
        logs = self._boot_lines('../srv')
        warned = self._events(logs, 'files_public_root_invalid')
        self.assertEqual(len(warned), 1, logs.output)
        self.assertEqual(warned[0].levelno, logging.WARNING)
        self.assertEqual(warned[0].fields['public_file_root'], '../srv')
        self.assertIn('disabled', warned[0].fields['effect'])

    def _assert_unusable(self, setting, problem, make=None):
        logs = self._boot_lines(setting, make)
        warned = self._events(logs, 'files_public_root_unusable')
        self.assertEqual(len(warned), 1, logs.output)
        self.assertEqual(warned[0].levelno, logging.WARNING)
        self.assertEqual(warned[0].fields['public_file_root'], setting)
        self.assertEqual(warned[0].fields['problem'], problem)
        self.assertFalse(any('confined to' in line for line in logs.output), logs.output)

    def test_a_hidden_root_warns_at_startup(self):
        self._assert_unusable('.demo', 'hidden', lambda h: os.makedirs(os.path.join(h, '.demo')))
        self._assert_unusable('site/.demo', 'hidden',
                              lambda h: os.makedirs(os.path.join(h, 'site', '.demo')))

    def test_a_missing_root_warns_at_startup(self):
        self._assert_unusable('demo', 'missing')

    def test_a_file_root_warns_at_startup(self):
        def make(home):
            with open(os.path.join(home, 'demo.txt'), 'w') as f:
                f.write('x\n')
        self._assert_unusable('demo.txt', 'not_a_folder', make)

    def test_a_valid_root_logs_the_confinement(self):
        logs = self._boot_lines('demo', lambda h: os.makedirs(os.path.join(h, 'demo')))
        self.assertFalse(self._events(logs, 'files_public_root_invalid'))
        self.assertFalse(self._events(logs, 'files_public_root_unusable'))
        self.assertTrue(any("PUBLIC_FILE_ROOT='demo'" in line for line in logs.output), logs.output)


class _UnusableRootBase(_PublicBase):
    def _assert_404(self, endpoint, rel):
        self.assertEqual(self._get(endpoint, rel)[0], 404, f'{endpoint} {rel}')


class PublicHiddenRootTests(_UnusableRootBase):
    """What docs/environment-variables.md says a hidden root does: nothing
    is served or listed, home included."""

    PUBLIC_FILE_ROOT = '.config'

    def test_everything_is_a_404(self):
        self._assert_404('list', '')
        self._assert_404('list', 'sub')
        self._assert_404('download', 'hello.txt')
        self._assert_404('download', '.config/gh/hosts.yml')
        self._assert_404('stat', '')


class PublicMissingRootTests(_UnusableRootBase):
    """A missing root: home lists nothing, every read and listing is a 404."""

    PUBLIC_FILE_ROOT = 'no-such-root'

    def test_home_is_empty_and_the_rest_404s(self):
        status, body = self._get('list', '')
        self.assertEqual((status, body['entries']), (200, []))
        self._assert_404('list', 'no-such-root')
        self._assert_404('list', 'sub')
        self._assert_404('download', 'hello.txt')


class PublicFileRootTests(_UnusableRootBase):
    """A root that is a file: that one file is readable, nothing is listed
    but its name at home."""

    PUBLIC_FILE_ROOT = 'hello.txt'

    def test_only_that_file_is_served(self):
        status, body = self._get('list', '')
        self.assertEqual(status, 200)
        self.assertEqual([e['name'] for e in body['entries']], ['hello.txt'])
        self._assert_404('list', 'hello.txt')
        self._assert_404('list', 'sub')
        self._assert_404('download', 'binary.bin')
        self.assertEqual(self._req('GET', '/api/files/download?path=hello.txt')[:2],
                         (200, b'hello world\n'))


if __name__ == '__main__':
    unittest.main()
