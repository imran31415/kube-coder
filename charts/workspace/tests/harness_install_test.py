"""On-demand harness installs into the PVC (#1039).

Covers the acceptance criteria this slice owns: manifest validation, an
idempotent install, refusal on a failed checksum (with the previous install
left working), and PATH discovery. No network: tarball downloads go through
the `_open_url` seam, and npm installs drive a fake `npm` on a fake runtime.
"""

import base64
import copy
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

WORKSPACE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if WORKSPACE_DIR not in sys.path:
    sys.path.insert(0, WORKSPACE_DIR)

import harness_install as hi  # noqa: E402
import runtimes  # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(WORKSPACE_DIR))


def _tarball(files, prefix=''):
    """In-memory .tar.gz of {name: (bytes, mode)}."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz') as tf:
        for name, (data, mode) in files.items():
            info = tarfile.TarInfo(prefix + name)
            info.size, info.mode = len(data), mode
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _script(text):
    return ('#!/bin/sh\n' + text + '\n').encode(), 0o755


def _tar_manifest(version, blob, digest=None, **extra):
    entry = {
        'title': 'Tool', 'assistants': [], 'strategy': 'tarball', 'version': version,
        'bins': {'tool': 'tool'},
        'artifacts': {'amd64': {'url': f'https://example.invalid/tool-{version}.tgz',
                                'sha256': digest or hashlib.sha256(blob).hexdigest()}},
    }
    entry.update(extra)
    return {'schema': 1, 'runtimes': {}, 'harnesses': {'tool': entry}}


class _Served:
    """Patch the download seam: serve `blobs[url]`, record every fetch."""

    def __init__(self, blobs):
        self.blobs, self.calls = blobs, []

    def __call__(self, url):
        self.calls.append(url)
        return io.BytesIO(self.blobs[url])


class _Root(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.addCleanup(self._tmp.cleanup)

    def run_shim(self, name='tool'):
        return subprocess.run([os.path.join(hi.bin_dir(self.root), name)],
                              capture_output=True, text=True, check=True).stdout.strip()


# ───────────────────────── manifest ─────────────────────────

class ShippedManifestTest(unittest.TestCase):
    def setUp(self):
        self.m = hi.load_manifest(os.path.join(WORKSPACE_DIR, 'harness_manifest.json'))

    def test_declares_all_seven_harnesses(self):
        self.assertEqual(set(self.m['harnesses']),
                         {'claude', 'opencode', 'codex', 'dsh', 'agy', 'ante', 'librefang'})

    def test_every_assistant_id_is_a_real_runtime(self):
        for hid, h in self.m['harnesses'].items():
            for a in h['assistants']:
                self.assertIn(a, runtimes.RUNTIMES, f'{hid} names unknown assistant {a}')

    def test_every_tarball_pins_both_arches(self):
        for coll in ('harnesses', 'runtimes'):
            for eid, e in self.m[coll].items():
                if e['strategy'] == 'tarball':
                    self.assertEqual(set(e['artifacts']), {'amd64', 'arm64'}, eid)

    def test_dsh_runs_on_node22_with_the_image_overrides(self):
        dsh = self.m['harnesses']['dsh']
        self.assertEqual(dsh['runtime'], 'node22')
        self.assertEqual(self.m['runtimes']['node22']['min_major'], 22)
        self.assertEqual(set(dsh['overrides']), {'undici', 'fflate', '@modelcontextprotocol/client'})

    def test_versions_mirror_the_dockerfile_while_it_still_bakes_them(self):
        # Until #1038's core/full split drops the baked CLIs, two pins exist for
        # each harness. A drift would mean the PVC install and the image disagree
        # about which version a workspace runs; fail loudly so they bump together.
        with open(os.path.join(REPO_ROOT, 'devlaptop', 'Dockerfile'), encoding='utf-8') as fh:
            args = dict(re.findall(r'^ARG (\w+)=(\S+)$', fh.read(), re.M))
        pairs = {'claude': 'CLAUDE_CODE_VERSION', 'opencode': 'OPENCODE_VERSION',
                 'codex': 'CODEX_VERSION', 'dsh': 'DSH_VERSION', 'agy': 'AGY_VERSION',
                 'ante': 'ANTE_VERSION', 'librefang': 'LIBREFANG_VERSION'}
        for hid, arg in pairs.items():
            if arg in args:
                self.assertEqual(
                    self.m['harnesses'][hid]['version'], args[arg],
                    f'devlaptop/Dockerfile ARG {arg} and harness_manifest.json `{hid}` disagree. '
                    'Bump the manifest version AND its digest (npm: `npm view <pkg>@<ver> '
                    'dist.integrity`; tarballs: the vendor sha256/sha512) in the same change.')


class ValidateManifestTest(unittest.TestCase):
    def _bad(self, mutate):
        m = hi.load_manifest(os.path.join(WORKSPACE_DIR, 'harness_manifest.json'))
        m = copy.deepcopy(m)
        mutate(m)
        with self.assertRaises(hi.ManifestError) as cm:
            hi.validate_manifest(m)
        return '\n'.join(cm.exception.problems)

    def test_floating_version_is_rejected(self):
        self.assertIn('exact pin', self._bad(lambda m: m['harnesses']['codex'].update(version='latest')))

    def test_npm_entry_without_integrity_is_rejected(self):
        self.assertIn('integrity', self._bad(lambda m: m['harnesses']['claude'].pop('integrity')))

    def test_plain_http_artifact_is_rejected(self):
        def mut(m):
            m['harnesses']['ante']['artifacts']['amd64']['url'] = 'http://download.ante.run/x.tgz'
        self.assertIn('https://', self._bad(mut))

    def test_malformed_digest_is_rejected(self):
        def mut(m):
            m['harnesses']['librefang']['artifacts']['arm64']['sha256'] = 'abc'
        self.assertIn('64 lowercase hex', self._bad(mut))

    def test_undeclared_runtime_is_rejected(self):
        self.assertIn('not declared', self._bad(lambda m: m['harnesses']['dsh'].update(runtime='node99')))

    def test_bin_path_escaping_the_archive_is_rejected(self):
        self.assertIn('inside the archive',
                      self._bad(lambda m: m['harnesses']['agy'].update(bins={'agy': '../../etc/x'})))

    def test_two_harnesses_cannot_claim_one_binary(self):
        self.assertIn('also provided by',
                      self._bad(lambda m: m['harnesses']['codex'].update(bins=['claude'])))

    def test_reports_every_problem_not_just_the_first(self):
        def mut(m):
            m['harnesses']['codex']['version'] = 'latest'
            m['harnesses']['claude'].pop('integrity')
        self.assertEqual(len(self._bad(mut).splitlines()), 2)


# ───────────────────────── tarball installs ─────────────────────────

class TarballInstallTest(_Root):
    def _install(self, manifest, served):
        with mock.patch.object(hi, '_open_url', served):
            return hi.install('tool', manifest, root=self.root, arch='amd64')

    def test_install_writes_a_working_shim_and_a_receipt(self):
        blob = _tarball({'tool': _script('echo tool-1.0')})
        m = _tar_manifest('1.0', blob)
        res = self._install(m, _Served({'https://example.invalid/tool-1.0.tgz': blob}))
        self.assertTrue(res['changed'])
        self.assertEqual(self.run_shim(), 'tool-1.0')
        rec = hi._read_receipt(os.path.join(self.root, 'pkgs', 'tool', '1.0'))
        self.assertEqual(rec['version'], '1.0')
        self.assertEqual(rec['pin'], 'sha256:' + hashlib.sha256(blob).hexdigest())

    def test_second_install_is_a_no_op_without_network(self):
        blob = _tarball({'tool': _script('echo ok')})
        m = _tar_manifest('1.0', blob)
        served = _Served({'https://example.invalid/tool-1.0.tgz': blob})
        self._install(m, served)
        res = self._install(m, served)
        self.assertFalse(res['changed'])
        self.assertEqual(len(served.calls), 1)

    def test_checksum_mismatch_is_refused_and_installs_nothing(self):
        blob = _tarball({'tool': _script('echo evil')})
        m = _tar_manifest('1.0', blob, digest='0' * 64)
        with self.assertRaises(hi.ChecksumMismatch):
            self._install(m, _Served({'https://example.invalid/tool-1.0.tgz': blob}))
        self.assertFalse(os.path.exists(os.path.join(hi.bin_dir(self.root), 'tool')))
        self.assertFalse(os.path.exists(os.path.join(self.root, 'pkgs', 'tool', '1.0')))

    def test_failed_update_leaves_the_previous_version_working(self):
        v1 = _tarball({'tool': _script('echo v1')})
        v2 = _tarball({'tool': _script('echo v2-tampered')})
        self._install(_tar_manifest('1.0', v1), _Served({'https://example.invalid/tool-1.0.tgz': v1}))
        with self.assertRaises(hi.ChecksumMismatch):
            self._install(_tar_manifest('2.0', v2, digest='f' * 64),
                          _Served({'https://example.invalid/tool-2.0.tgz': v2}))
        self.assertEqual(self.run_shim(), 'v1')
        self.assertTrue(os.path.isdir(os.path.join(self.root, 'pkgs', 'tool', '1.0')))

    def test_update_switches_the_shim_and_prunes_the_old_version(self):
        v1 = _tarball({'tool': _script('echo v1')})
        v2 = _tarball({'tool': _script('echo v2')})
        self._install(_tar_manifest('1.0', v1), _Served({'https://example.invalid/tool-1.0.tgz': v1}))
        self._install(_tar_manifest('2.0', v2), _Served({'https://example.invalid/tool-2.0.tgz': v2}))
        self.assertEqual(self.run_shim(), 'v2')
        self.assertEqual(os.listdir(os.path.join(self.root, 'pkgs', 'tool')), ['2.0'])

    def test_partial_install_without_receipt_is_redone(self):
        blob = _tarball({'tool': _script('echo ok')})
        partial = os.path.join(self.root, 'pkgs', 'tool', '1.0')
        os.makedirs(partial)
        open(os.path.join(partial, 'junk'), 'w').close()
        served = _Served({'https://example.invalid/tool-1.0.tgz': blob})
        self.assertTrue(self._install(_tar_manifest('1.0', blob), served)['changed'])
        self.assertFalse(os.path.exists(os.path.join(partial, 'junk')))

    def test_members_and_rename_extract_only_the_named_binary(self):
        # agy's shape: the archive ships `antigravity`, the shim is `agy`.
        blob = _tarball({'antigravity': _script('echo agy'), 'README': (b'x', 0o644)})
        m = _tar_manifest('1.0', blob, members=['antigravity'], bins={'tool': 'antigravity'})
        self._install(m, _Served({'https://example.invalid/tool-1.0.tgz': blob}))
        self.assertEqual(self.run_shim(), 'agy')
        self.assertFalse(os.path.exists(os.path.join(self.root, 'pkgs', 'tool', '1.0', 'README')))

    def test_strip_components(self):
        blob = _tarball({'bin/tool': _script('echo stripped')}, prefix='tool-1.0/')
        m = _tar_manifest('1.0', blob, strip_components=1, bins={'tool': 'bin/tool'})
        self._install(m, _Served({'https://example.invalid/tool-1.0.tgz': blob}))
        self.assertEqual(self.run_shim(), 'stripped')

    def test_archive_escaping_its_directory_is_refused(self):
        blob = _tarball({'../escape': (b'x', 0o644), 'tool': _script('echo ok')})
        with self.assertRaises(hi.HarnessError):
            self._install(_tar_manifest('1.0', blob),
                          _Served({'https://example.invalid/tool-1.0.tgz': blob}))
        self.assertFalse(os.path.exists(os.path.join(self.root, 'pkgs', 'tool', 'escape')))
        self.assertFalse(os.path.exists(os.path.join(hi.bin_dir(self.root), 'tool')))

    def test_unknown_harness_and_unpinned_arch(self):
        blob = _tarball({'tool': _script('echo ok')})
        with self.assertRaises(hi.HarnessError):
            hi.install('nope', _tar_manifest('1.0', blob), root=self.root, arch='amd64')
        with self.assertRaises(hi.HarnessError):
            hi.install('tool', _tar_manifest('1.0', blob), root=self.root, arch='arm64')


# ───────────────────────── npm installs ─────────────────────────

_FAKE_NODE = '#!/bin/sh\necho v22.9.0\n'
# Fake npm: `pack` copies the fixture tarball in and prints npm's --json shape;
# `install` reads package.json, records the overrides it saw and creates the
# .bin entry. Every call is appended to $FAKE_NPM_LOG.
_FAKE_NPM = r'''#!/bin/sh
echo "$*" >> "$FAKE_NPM_LOG"
case "$1" in
  pack)
    cp "$FAKE_NPM_TARBALL" "$4/pkg-1.0.0.tgz"
    echo '[{"filename":"pkg-1.0.0.tgz"}]' ;;
  install)
    mkdir -p "$3/node_modules/.bin"
    cp "$3/package.json" "$3/seen-package.json"
    printf '#!/bin/sh\necho npm-tool via $(node --version)\n' > "$3/node_modules/.bin/tool"
    chmod 755 "$3/node_modules/.bin/tool" ;;
esac
'''


class NpmInstallTest(_Root):
    def setUp(self):
        super().setUp()
        self.rt = os.path.join(self.root, 'fake-node22', 'bin')
        os.makedirs(self.rt)
        for name, body in (('node', _FAKE_NODE), ('npm', _FAKE_NPM)):
            p = os.path.join(self.rt, name)
            with open(p, 'w') as fh:
                fh.write(body)
            os.chmod(p, 0o755)
        self.tgz = os.path.join(self.root, 'fixture.tgz')
        with open(self.tgz, 'wb') as fh:
            fh.write(b'pretend npm tarball')
        self.log = os.path.join(self.root, 'npm.log')
        env = mock.patch.dict(os.environ, {'FAKE_NPM_TARBALL': self.tgz, 'FAKE_NPM_LOG': self.log})
        env.start()
        self.addCleanup(env.stop)

    def _manifest(self, integrity=None):
        sri = 'sha512-' + base64.b64encode(hashlib.sha512(b'pretend npm tarball').digest()).decode()
        return {'schema': 1,
                'runtimes': {'node22': {'title': 'n', 'strategy': 'tarball', 'version': '22.0.0',
                                        'min_major': 22, 'system_paths': [self.rt],
                                        'bins': {'node': 'bin/node'},
                                        'artifacts': {'amd64': {'url': 'https://example.invalid/n.tgz',
                                                                'sha256': '0' * 64}}}},
                'harnesses': {'tool': {'title': 'Tool', 'strategy': 'npm', 'runtime': 'node22',
                                       'package': '@x/tool', 'version': '1.0.0',
                                       'integrity': integrity or sri,
                                       'overrides': {'undici': '8.12.4'}, 'bins': ['tool']}}}

    def _calls(self):
        with open(self.log) as fh:
            return [line.split()[0] for line in fh]

    def test_verified_tarball_is_installed_with_overrides_on_the_pinned_runtime(self):
        m = self._manifest()
        hi.validate_manifest(m)
        res = hi.install('tool', m, root=self.root, arch='amd64')
        self.assertTrue(res['changed'])
        self.assertEqual(self._calls(), ['pack', 'install'])
        dest = os.path.join(self.root, 'pkgs', 'tool', '1.0.0')
        with open(os.path.join(dest, 'seen-package.json')) as fh:
            pkg = json.load(fh)
        self.assertEqual(pkg['dependencies'], {'@x/tool': 'file:./pkg-1.0.0.tgz'})
        self.assertEqual(pkg['overrides'], {'undici': '8.12.4'})
        # The shim puts the harness's own runtime first, so it runs under Node 22.
        self.assertEqual(self.run_shim(), 'npm-tool via v22.9.0')

    def test_integrity_mismatch_refuses_before_npm_install(self):
        bad = 'sha512-' + base64.b64encode(hashlib.sha512(b'other').digest()).decode()
        with self.assertRaises(hi.ChecksumMismatch):
            hi.install('tool', self._manifest(bad), root=self.root, arch='amd64')
        self.assertEqual(self._calls(), ['pack'])
        self.assertFalse(os.path.exists(os.path.join(self.root, 'pkgs', 'tool', '1.0.0')))
        self.assertFalse(os.path.exists(os.path.join(hi.bin_dir(self.root), 'tool')))

    def test_reinstall_is_idempotent(self):
        m = self._manifest()
        hi.install('tool', m, root=self.root, arch='amd64')
        self.assertFalse(hi.install('tool', m, root=self.root, arch='amd64')['changed'])
        self.assertEqual(self._calls(), ['pack', 'install'])

    def test_runtime_too_old_and_not_installable_fails_cleanly(self):
        with open(os.path.join(self.rt, 'node'), 'w') as fh:
            fh.write('#!/bin/sh\necho v20.1.0\n')
        m = self._manifest()
        with mock.patch.object(hi, '_open_url', _Served({'https://example.invalid/n.tgz': b'x'})):
            with self.assertRaises(hi.ChecksumMismatch):
                hi.install('tool', m, root=self.root, arch='amd64')
        self.assertFalse(os.path.exists(self.log))


# ───────────────────────── PATH discovery & status ─────────────────────────

class PathDiscoveryTest(_Root):
    def test_shim_dir_is_prepended_once(self):
        b = hi.bin_dir(self.root)
        self.assertEqual(hi.path_with_harnesses('/usr/bin:/bin', self.root), f'{b}:/usr/bin:/bin')
        self.assertEqual(hi.path_with_harnesses(f'/usr/bin:{b}:/bin', self.root), f'{b}:/usr/bin:/bin')

    def test_ensure_on_path_is_idempotent(self):
        env = {'PATH': '/usr/bin'}
        hi.ensure_on_path(env, self.root)
        hi.ensure_on_path(env, self.root)
        self.assertEqual(env['PATH'], f'{hi.bin_dir(self.root)}:/usr/bin')

    def test_pvc_install_wins_over_an_image_binary(self):
        image = os.path.join(self.root, 'image-bin')
        os.makedirs(image)
        for d in (image, hi.bin_dir(self.root)):
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, 'tool')
            with open(p, 'w') as fh:
                fh.write('#!/bin/sh\n')
            os.chmod(p, 0o755)
        self.assertEqual(hi.which('tool', self.root, path=image),
                         os.path.join(hi.bin_dir(self.root), 'tool'))
        self.assertIsNone(hi.which('nope', self.root, path=image))

    def test_status_reports_each_state(self):
        blob = _tarball({'tool': _script('echo ok')})
        m = _tar_manifest('1.0', blob)
        image = os.path.join(self.root, 'image-bin')
        os.makedirs(image)
        st = lambda: hi.status(m, self.root, path=image)[0]['state']  # noqa: E731
        self.assertEqual(st(), 'available')
        p = os.path.join(image, 'tool')
        with open(p, 'w') as fh:
            fh.write('#!/bin/sh\n')
        os.chmod(p, 0o755)
        self.assertEqual(st(), 'image')
        with mock.patch.object(hi, '_open_url', _Served({'https://example.invalid/tool-1.0.tgz': blob})):
            hi.install('tool', m, root=self.root, arch='amd64')
        self.assertEqual(st(), 'installed')
        m['harnesses']['tool']['version'] = '2.0'
        row = hi.status(m, self.root, path=image)[0]
        self.assertEqual((row['state'], row['installed_version']), ('outdated', '1.0'))


class CliTest(_Root):
    def test_from_env_installs_the_preinstall_list(self):
        blob = _tarball({'tool': _script('echo ok')})
        mpath = os.path.join(self.root, 'm.json')
        with open(mpath, 'w') as fh:
            json.dump(_tar_manifest('1.0', blob), fh)
        env = {'KC_HARNESS_ROOT': self.root, 'KC_HARNESS_MANIFEST': mpath,
               'KC_PREINSTALL_HARNESSES': 'tool, tool'}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(hi, 'current_arch', return_value='amd64'), \
                mock.patch.object(hi, '_open_url', _Served({'https://example.invalid/tool-1.0.tgz': blob})), \
                mock.patch('sys.stdout', new_callable=io.StringIO) as out:
            self.assertEqual(hi.main(['install', '--from-env']), 0)
            self.assertEqual(hi.main(['install', '--from-env']), 0)
        self.assertIn('tool 1.0 installed', out.getvalue())
        self.assertIn('tool 1.0 already installed', out.getvalue())

    def test_unknown_id_exits_nonzero(self):
        with mock.patch('sys.stderr', new_callable=io.StringIO):
            self.assertEqual(hi.main(['install', 'not-a-harness']), 1)

    def test_empty_preinstall_is_not_an_error(self):
        with mock.patch.dict(os.environ, {'KC_PREINSTALL_HARNESSES': ''}), \
                mock.patch('sys.stderr', new_callable=io.StringIO):
            self.assertEqual(hi.main(['install', '--from-env']), 0)


class HarnessManagerTest(_Root):
    def setUp(self):
        super().setUp()
        hi.HarnessManager.reset()

    def tearDown(self):
        hi.HarnessManager.reset()
        super().tearDown()

    def test_unknown_harness_returns_404(self):
        blob = _tarball({'tool': _script('echo ok')})
        m = _tar_manifest('1.0', blob)
        ok, payload, code = hi.HarnessManager.start_install('missing', manifest=m, root=self.root, path='')
        self.assertFalse(ok)
        self.assertEqual(code, 404)
        self.assertIn('missing', payload)

    def test_async_install_transitions_state_and_is_idempotent(self):
        import threading
        import time

        blob = _tarball({'tool': _script('echo ok')})
        m = _tar_manifest('1.0', blob)
        gate = threading.Event()
        calls = []

        def fake_install(hid, manifest=None, root=None, log=None):
            calls.append(hid)
            if log:
                log('downloading tool 1.0')
            gate.wait(timeout=5)
            with mock.patch.object(hi, '_open_url', _Served({'https://example.invalid/tool-1.0.tgz': blob})):
                return hi.install(hid, manifest=manifest, root=root, arch='amd64', log=log)

        ok, payload, code = hi.HarnessManager.start_install(
            'tool', manifest=m, root=self.root, path='', installer=fake_install)
        self.assertTrue(ok)
        self.assertEqual(code, 202)
        self.assertEqual(payload['harness']['state'], 'installing')
        self.assertTrue(payload['harness']['installing'])

        # Second call while still running does not launch a second worker.
        ok2, payload2, code2 = hi.HarnessManager.start_install(
            'tool', manifest=m, root=self.root, path='', installer=fake_install)
        self.assertTrue(ok2)
        self.assertEqual(code2, 202)
        self.assertEqual(payload2['harness']['state'], 'installing')

        gate.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            row = hi.HarnessManager.list_status(manifest=m, root=self.root, path='')[0]
            if not row['installing']:
                break
            time.sleep(0.02)

        self.assertEqual(calls, ['tool'])
        self.assertEqual(row['state'], 'installed')
        self.assertEqual(row['installed_version'], '1.0')
        self.assertIsNone(row['error'])

    def test_async_install_records_error_on_failure(self):
        import time

        blob = _tarball({'tool': _script('echo ok')})
        m = _tar_manifest('1.0', blob)

        def boom(*_a, **_kw):
            raise hi.ChecksumMismatch('digest mismatch')

        ok, _, code = hi.HarnessManager.start_install(
            'tool', manifest=m, root=self.root, path='', installer=boom)
        self.assertTrue(ok)
        self.assertEqual(code, 202)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            row = hi.HarnessManager.list_status(manifest=m, root=self.root, path='')[0]
            if not row['installing']:
                break
            time.sleep(0.02)
        self.assertEqual(row['state'], 'available')
        self.assertIn('digest mismatch', row['error'])


class HarnessRoutesTest(unittest.TestCase):
    def _fake_handler(self, authed=True):
        import handlers
        from handlers import settings as settings_mod

        class _Stub(settings_mod.SettingsRoutes):
            def __init__(self):
                self.replies = []

            def check_claude_auth(self, allow_none_mode=True):
                return authed

            def send_json(self, body, status=200):
                self.replies.append((status, body))

        return _Stub(), handlers, settings_mod

    def test_routes_registered_and_auth_gated(self):
        stub, _, settings_mod = self._fake_handler(authed=False)
        get_match = settings_mod.ROUTES.match('GET', '/api/harnesses', '/api/harnesses')
        self.assertIsNotNone(get_match)
        self.assertEqual(get_match[0].handler, 'handle_harnesses_list')
        post_match = settings_mod.ROUTES.match(
            'POST', '/api/harnesses/codex/install', '/api/harnesses/codex/install')
        self.assertIsNotNone(post_match)
        self.assertEqual(post_match[0].handler, 'handle_harness_install')
        self.assertEqual(post_match[1], ('codex',))
        stub.handle_harnesses_list()
        stub.handle_harness_install('codex')
        self.assertEqual([s for s, _ in stub.replies], [401, 401])

    def test_get_and_post_delegate_to_manager(self):
        stub, handlers, _ = self._fake_handler(authed=True)
        fake_row = {'id': 'codex', 'state': 'available', 'installing': False}
        fake_mgr = mock.Mock()
        fake_mgr.list_status.return_value = [fake_row]
        fake_mgr.start_install.return_value = (True, {'ok': True, 'harness': {**fake_row, 'state': 'installing'}}, 202)
        fake_server = mock.Mock(HarnessManager=fake_mgr)
        with mock.patch.object(handlers, 'server', fake_server):
            stub.handle_harnesses_list()
            stub.handle_harness_install('codex')
        self.assertEqual(stub.replies[0], (200, {'harnesses': [fake_row]}))
        self.assertEqual(stub.replies[1][0], 202)
        self.assertTrue(stub.replies[1][1]['ok'])
        fake_mgr.start_install.assert_called_once_with('codex')


if __name__ == '__main__':
    unittest.main()
