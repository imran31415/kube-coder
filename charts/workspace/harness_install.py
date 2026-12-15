#!/usr/bin/env python3
"""On-demand agent-harness installs into the workspace PVC (#1039).

devlaptop/Dockerfile bakes every agent CLI (claude, opencode, codex, dsh + a
side-by-side Node 22, agy, ante, librefang) into the image, so everyone
downloads all seven, and bumping one version rebuilds the image. This module
is the first step away from that: a declarative manifest
(``harness_manifest.json``) plus an installer that puts a harness on the
persistent volume when it is needed, with every artifact verified against a
pinned digest before anything from it runs.

Layout under ``KC_HARNESS_ROOT`` (default ``/home/dev/.local/harnesses``):

    bin/<binary>                     generated shim, the only thing on PATH
    pkgs/<id>/<version>/             one installed version of one harness
    pkgs/<id>/<version>/.kc-harness.json   install receipt, written LAST
    runtimes/<id>/<version>/         a runtime a harness needs (Node 22 for dsh)
    .locks/<id>.lock                 flock: one installer per entry at a time

A version directory without a receipt is a partial install and is wiped on
the next attempt. The receipt carries the version and digest it was installed
from, so a repeat install of the same pin is a no-op that touches no network
(idempotent), and a changed pin is a real reinstall.

Integrity is fail-closed. npm entries pin the registry's SRI ``integrity`` of
the package tarball: we ``npm pack`` the exact version, hash the tarball
ourselves, and refuse a mismatch before ``npm install`` sees it (the
transitive tree is then verified by npm against registry metadata, as the
image build does today). Tarball entries pin a per-arch sha256/sha512 and are
hashed while they stream to disk; nothing is extracted until the digest
matches, and extraction uses tarfile's ``data`` filter (no absolute paths, no
``..``, no device files, no links out of the tree).

The PVC ``bin/`` is PREPENDED to PATH (``ensure_on_path``; start.sh seeds the
same entry into login shells), so an explicit install wins over a baked-in
copy: that is what lets one harness be updated without an image rebuild. An
empty ``bin/`` changes nothing.

CLI (installed as ``kc-harnesses`` by start.sh):

    kc-harnesses list                 one line per harness: id, pin, state
    kc-harnesses status [--json]      the same, machine-readable
    kc-harnesses install ID [ID...]   install / update to the manifest pin
    kc-harnesses install --from-env   install KC_PREINSTALL_HARNESSES (boot)
    kc-harnesses path                 print the shim directory
"""

import base64
import contextlib
import fcntl
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request

MANIFEST_SCHEMA = 1
DEFAULT_ROOT = '/home/dev/.local/harnesses'
RECEIPT = '.kc-harness.json'
_HERE = os.path.dirname(os.path.abspath(__file__))
_DEFAULT_MANIFEST = os.path.join(_HERE, 'harness_manifest.json')

_ID_RE = re.compile(r'^[a-z][a-z0-9-]{0,31}$')
_BIN_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
_VERSION_RE = re.compile(r'^v?[0-9][0-9A-Za-z.+-]{0,63}$')
_NPM_PKG_RE = re.compile(r'^(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*$')
_SRI_RE = re.compile(r'^(sha256|sha384|sha512)-[A-Za-z0-9+/]+={0,2}$')
_HEX = {'sha256': 64, 'sha512': 128}
ARCHES = ('amd64', 'arm64')
STRATEGIES = ('npm', 'tarball')
DOWNLOAD_TIMEOUT = 60
NPM_TIMEOUT = 900


class HarnessError(Exception):
    """Base class: a harness could not be resolved or installed."""


class ManifestError(HarnessError):
    """The manifest is malformed. Lists every problem, not just the first."""

    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__('invalid harness manifest:\n  - ' + '\n  - '.join(self.problems))


class ChecksumMismatch(HarnessError):
    """A downloaded artifact did not match its pinned digest; nothing was installed."""


# ───────────────────────── manifest ─────────────────────────

def manifest_path():
    return os.environ.get('KC_HARNESS_MANIFEST') or _DEFAULT_MANIFEST


def load_manifest(path=None):
    with open(path or manifest_path(), encoding='utf-8') as fh:
        data = json.load(fh)
    validate_manifest(data)
    return data


def _check_digest_fields(where, art, problems):
    algos = [a for a in _HEX if a in art]
    if len(algos) != 1:
        problems.append(f'{where}: exactly one of sha256/sha512 is required')
        return
    algo = algos[0]
    if not re.fullmatch(r'[0-9a-f]{%d}' % _HEX[algo], str(art[algo])):
        problems.append(f'{where}: {algo} must be {_HEX[algo]} lowercase hex chars')


def _check_tarball(where, entry, problems):
    arts = entry.get('artifacts')
    if not isinstance(arts, dict) or not arts:
        problems.append(f'{where}: tarball strategy needs a non-empty artifacts map')
        return
    for arch, art in arts.items():
        if arch not in ARCHES:
            problems.append(f'{where}: unknown arch {arch!r} (want one of {ARCHES})')
            continue
        if not isinstance(art, dict):
            problems.append(f'{where}.{arch}: artifact must be an object')
            continue
        url = art.get('url')
        if not isinstance(url, str) or not url.startswith('https://'):
            problems.append(f'{where}.{arch}: url must be https://')
        _check_digest_fields(f'{where}.{arch}', art, problems)
    bins = entry.get('bins')
    if not isinstance(bins, dict) or not bins:
        problems.append(f'{where}: tarball bins must map binary name -> path in the archive')
    else:
        for name, rel in bins.items():
            if not _BIN_RE.match(str(name)):
                problems.append(f'{where}: bad binary name {name!r}')
            if not isinstance(rel, str) or rel.startswith('/') or '..' in rel.split('/'):
                problems.append(f'{where}: bin path {rel!r} must be relative and inside the archive')
    members = entry.get('members')
    if members is not None and not (isinstance(members, list) and all(isinstance(m, str) for m in members)):
        problems.append(f'{where}: members must be a list of archive paths')
    sc = entry.get('strip_components', 0)
    if not isinstance(sc, int) or sc < 0:
        problems.append(f'{where}: strip_components must be a non-negative int')


def validate_manifest(data):
    """Raise ManifestError listing every problem; return None when valid."""
    p = []
    if not isinstance(data, dict):
        raise ManifestError(['top level must be an object'])
    if data.get('schema') != MANIFEST_SCHEMA:
        p.append(f'schema must be {MANIFEST_SCHEMA}')
    runtimes = data.get('runtimes')
    harnesses = data.get('harnesses')
    if not isinstance(runtimes, dict):
        p.append('runtimes must be an object')
        runtimes = {}
    if not isinstance(harnesses, dict) or not harnesses:
        p.append('harnesses must be a non-empty object')
        harnesses = {}

    for rid, rt in runtimes.items():
        where = f'runtimes.{rid}'
        if not _ID_RE.match(str(rid)) or not isinstance(rt, dict):
            p.append(f'{where}: bad id or not an object')
            continue
        if not isinstance(rt.get('min_major'), int):
            p.append(f'{where}: min_major (int) is required')
        strategy = rt.get('strategy')
        if strategy == 'system':
            if not _BIN_RE.match(str(rt.get('binary', ''))):
                p.append(f'{where}: system runtime needs a binary name')
        elif strategy == 'tarball':
            if not _VERSION_RE.match(str(rt.get('version', ''))):
                p.append(f'{where}: version must be an exact pin')
            _check_tarball(where, rt, p)
            if 'node' not in (rt.get('bins') or {}):
                p.append(f'{where}: a node runtime must expose a `node` bin')
        else:
            p.append(f'{where}: strategy must be system or tarball')

    seen_bins = {}
    for hid, h in harnesses.items():
        where = f'harnesses.{hid}'
        if not _ID_RE.match(str(hid)) or not isinstance(h, dict):
            p.append(f'{where}: bad id or not an object')
            continue
        if not isinstance(h.get('title'), str) or not h['title']:
            p.append(f'{where}: title is required')
        if not isinstance(h.get('assistants', []), list):
            p.append(f'{where}: assistants must be a list')
        version = str(h.get('version', ''))
        if not _VERSION_RE.match(version) or version in ('latest', 'next'):
            p.append(f'{where}: version must be an exact pin, got {version!r}')
        strategy = h.get('strategy')
        if strategy == 'npm':
            if not _NPM_PKG_RE.match(str(h.get('package', ''))):
                p.append(f'{where}: package must be an npm package name')
            if not _SRI_RE.match(str(h.get('integrity', ''))):
                p.append(f'{where}: integrity must be an SRI string (sha512-…)')
            if h.get('runtime') not in runtimes:
                p.append(f'{where}: runtime {h.get("runtime")!r} is not declared under runtimes')
            ov = h.get('overrides', {})
            if not isinstance(ov, dict) or not all(
                    _NPM_PKG_RE.match(str(k)) and _VERSION_RE.match(str(v)) for k, v in ov.items()):
                p.append(f'{where}: overrides must map package -> exact version')
            bins = h.get('bins')
            if not isinstance(bins, list) or not bins or not all(_BIN_RE.match(str(b)) for b in bins):
                p.append(f'{where}: npm bins must be a non-empty list of binary names')
                bins = []
        elif strategy == 'tarball':
            _check_tarball(where, h, p)
            bins = list((h.get('bins') or {}).keys()) if isinstance(h.get('bins'), dict) else []
        else:
            p.append(f'{where}: strategy must be one of {STRATEGIES}')
            bins = []
        for b in bins:
            if b in seen_bins:
                p.append(f'{where}: binary {b!r} is also provided by {seen_bins[b]}')
            seen_bins[b] = hid
    if p:
        raise ManifestError(p)


# ───────────────────────── paths & discovery ─────────────────────────

def root_dir():
    return os.environ.get('KC_HARNESS_ROOT') or DEFAULT_ROOT


def bin_dir(root=None):
    return os.path.join(root or root_dir(), 'bin')


def path_with_harnesses(path, root=None):
    """PATH with the shim dir prepended exactly once (an existing entry moves to the front)."""
    bdir = bin_dir(root)
    parts = [x for x in (path or '').split(os.pathsep) if x and x != bdir]
    return os.pathsep.join([bdir] + parts)


def ensure_on_path(environ=None, root=None):
    """Prepend the shim dir to ``environ['PATH']`` (os.environ by default).

    Called once when the dashboard backend imports task_manager, so
    ``shutil.which('dsh')`` and every tmux task the server spawns see a
    harness installed into the PVC without a restart of anything."""
    env = os.environ if environ is None else environ
    env['PATH'] = path_with_harnesses(env.get('PATH', ''), root)
    return env['PATH']


def which(binary, root=None, path=None):
    """Resolve ``binary`` the way a launched task would: PVC shims first, then PATH."""
    search = path_with_harnesses(os.environ.get('PATH', '') if path is None else path, root)
    return shutil.which(binary, path=search)


def current_arch():
    m = platform.machine().lower()
    return {'x86_64': 'amd64', 'amd64': 'amd64', 'aarch64': 'arm64', 'arm64': 'arm64'}.get(m, m)


def _read_receipt(dirpath):
    try:
        with open(os.path.join(dirpath, RECEIPT), encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _pin_of(entry, arch):
    """The digest an install of ``entry`` must be checked against (for the receipt)."""
    if entry.get('strategy') == 'npm':
        return entry['integrity']
    art = (entry.get('artifacts') or {}).get(arch) or {}
    for algo in _HEX:
        if algo in art:
            return f'{algo}:{art[algo]}'
    return None


# ───────────────────────── verified download & extract ─────────────────────────

def _open_url(url):
    """Seam for tests; production only ever opens manifest-validated https URLs."""
    return urllib.request.urlopen(url, timeout=DOWNLOAD_TIMEOUT)  # noqa: S310 - https enforced by validate_manifest


def _download_verified(url, algo, expected, dest):
    h = hashlib.new(algo)
    with _open_url(url) as resp, open(dest, 'wb') as out:
        while True:
            chunk = resp.read(1 << 16)
            if not chunk:
                break
            h.update(chunk)
            out.write(chunk)
    got = h.hexdigest()
    if got != expected:
        with contextlib.suppress(OSError):
            os.unlink(dest)
        raise ChecksumMismatch(f'{url}: {algo} mismatch (pinned {expected}, downloaded {got}); refusing to install')


def _sri_of(path, algo):
    h = hashlib.new(algo)
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b''):
            h.update(chunk)
    return f'{algo}-' + base64.b64encode(h.digest()).decode('ascii')


def _extract(archive, dest, strip=0, members=None):
    with tarfile.open(archive) as tf:
        picked = []
        for m in tf.getmembers():
            parts = m.name.split('/')
            if strip:
                if len(parts) <= strip:
                    continue
                m.name = '/'.join(parts[strip:])
                if m.islnk():
                    lparts = m.linkname.split('/')
                    m.linkname = '/'.join(lparts[strip:])
            if members is not None and m.name not in members:
                continue
            picked.append(m)
        if members is not None:
            missing = set(members) - {m.name for m in picked}
            if missing:
                raise HarnessError(f'{os.path.basename(archive)}: missing {sorted(missing)}')
        # `data` filter: rejects absolute paths, `..`, devices and links that
        # leave dest — a hostile archive cannot write outside the version dir.
        try:
            tf.extractall(dest, members=picked, filter='data')
        except tarfile.TarError as e:
            raise HarnessError(f'{os.path.basename(archive)}: refusing unsafe archive: {e}') from None


# ───────────────────────── install ─────────────────────────

@contextlib.contextmanager
def _locked(root, name):
    ldir = os.path.join(root, '.locks')
    os.makedirs(ldir, exist_ok=True)
    with open(os.path.join(ldir, f'{name}.lock'), 'w') as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _write_receipt(dirpath, data):
    tmp = os.path.join(dirpath, RECEIPT + '.tmp')
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, indent=1, sort_keys=True)
    os.replace(tmp, os.path.join(dirpath, RECEIPT))


def _fresh_dir(path):
    if os.path.lexists(path):
        shutil.rmtree(path)
    os.makedirs(path)


def _prune_others(parent, keep):
    for name in os.listdir(parent):
        if name != keep and not name.startswith('.'):
            shutil.rmtree(os.path.join(parent, name), ignore_errors=True)


def _write_shim(root, binary, target, extra_path=None):
    bdir = bin_dir(root)
    os.makedirs(bdir, exist_ok=True)
    q = "'" + target.replace("'", "'\\''") + "'"
    lines = ['#!/bin/sh', '# managed by kube-coder harness_install.py (#1039) - do not edit']
    if extra_path:
        lines.append('PATH=' + "'" + extra_path.replace("'", "'\\''") + "'" + ':"$PATH"; export PATH')
    lines.append(f'exec {q} "$@"')
    tmp = os.path.join(bdir, f'.{binary}.tmp')
    with open(tmp, 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(lines) + '\n')
    os.chmod(tmp, 0o755)
    os.replace(tmp, os.path.join(bdir, binary))


def _node_major(node):
    try:
        out = subprocess.run([node, '--version'], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.match(r'v(\d+)\.', out.strip())
    return int(m.group(1)) if m else None


def _install_tarball(entry, dest, arch):
    art = (entry.get('artifacts') or {}).get(arch)
    if not art:
        raise HarnessError(f'no pinned artifact for arch {arch}')
    algo = next(a for a in _HEX if a in art)
    with tempfile.TemporaryDirectory(dir=os.path.dirname(dest)) as tmp:
        archive = os.path.join(tmp, 'artifact')
        _download_verified(art['url'], algo, art[algo], archive)
        _extract(archive, dest, entry.get('strip_components', 0), entry.get('members'))
    bins = {}
    for name, rel in entry['bins'].items():
        path = os.path.join(dest, rel)
        if not os.path.isfile(path):
            raise HarnessError(f'{rel} not found in the archive')
        os.chmod(path, os.stat(path).st_mode | 0o755)
        bins[name] = path
    return bins


def resolve_runtime(manifest, rid, root=None, arch=None, log=None):
    """Return the bin dir of a usable ``rid`` runtime, installing it if needed."""
    root = root or root_dir()
    rt = manifest['runtimes'][rid]
    want = rt['min_major']
    if rt['strategy'] == 'system':
        node = shutil.which(rt['binary'])
        if node and (_node_major(node) or 0) >= want:
            return os.path.dirname(node)
        raise HarnessError(f'runtime {rid}: needs {rt["binary"]} >= {want} on PATH')
    for d in rt.get('system_paths', []):
        node = os.path.join(d, 'node')
        if os.access(node, os.X_OK) and (_node_major(node) or 0) >= want:
            return d
    arch = arch or current_arch()
    parent = os.path.join(root, 'runtimes', rid)
    dest = os.path.join(parent, rt['version'])
    with _locked(root, f'runtime-{rid}'):
        rec = _read_receipt(dest)
        if not (rec and rec.get('version') == rt['version'] and rec.get('pin') == _pin_of(rt, arch)):
            if log:
                log(f'installing runtime {rid} {rt["version"]}')
            _fresh_dir(dest)
            _install_tarball(rt, dest, arch)
            _write_receipt(dest, {'id': rid, 'version': rt['version'], 'pin': _pin_of(rt, arch),
                                  'arch': arch, 'installed_at': int(time.time())})
            _prune_others(parent, rt['version'])
    return os.path.dirname(os.path.join(dest, rt['bins']['node']))


def _run(cmd, env, cwd=None):
    res = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=NPM_TIMEOUT)
    if res.returncode != 0:
        tail = (res.stderr or res.stdout or '').strip().splitlines()[-15:]
        raise HarnessError(f'{" ".join(cmd[:3])} failed ({res.returncode}):\n' + '\n'.join(tail))
    return res.stdout


def _install_npm(manifest, entry, dest, root, arch, log=None):
    rt_bin = resolve_runtime(manifest, entry['runtime'], root, arch, log)
    env = dict(os.environ, PATH=rt_bin + os.pathsep + os.environ.get('PATH', ''),
               npm_config_update_notifier='false', npm_config_fund='false', npm_config_audit='false')
    npm = os.path.join(rt_bin, 'npm')
    npm = npm if os.access(npm, os.X_OK) else 'npm'
    spec = f'{entry["package"]}@{entry["version"]}'
    out = _run([npm, 'pack', spec, '--pack-destination', dest, '--json'], env, cwd=dest)
    try:
        tarball = os.path.join(dest, json.loads(out)[0]['filename'])
    except (ValueError, LookupError, TypeError):
        raise HarnessError(f'npm pack {spec}: unexpected output') from None
    algo = entry['integrity'].split('-', 1)[0]
    got = _sri_of(tarball, algo)
    if got != entry['integrity']:
        raise ChecksumMismatch(f'{spec}: integrity mismatch (pinned {entry["integrity"]}, '
                               f'downloaded {got}); refusing to install')
    # Install the VERIFIED tarball as a private project's only dependency:
    # overrides only apply at a project root (never to `npm install -g`), and
    # `shallow` gives the same layout the image build uses for dsh.
    pkg = {'private': True, 'dependencies': {entry['package']: 'file:./' + os.path.basename(tarball)}}
    if entry.get('overrides'):
        pkg['overrides'] = entry['overrides']
    with open(os.path.join(dest, 'package.json'), 'w', encoding='utf-8') as fh:
        json.dump(pkg, fh, indent=1)
    _run([npm, 'install', '--prefix', dest, '--install-strategy=shallow',
          '--no-package-lock', '--no-audit', '--no-fund'], env, cwd=dest)
    os.unlink(tarball)
    bins = {}
    for b in entry['bins']:
        path = os.path.join(dest, 'node_modules', '.bin', b)
        if not os.path.exists(path):
            raise HarnessError(f'{spec} installed but provides no `{b}` binary')
        bins[b] = path
    return bins, rt_bin


def install(hid, manifest=None, root=None, arch=None, log=None):
    """Install harness ``hid`` at its manifest pin. Idempotent.

    Returns ``{'id', 'version', 'changed', 'bins'}``; ``changed`` is False when
    the pinned version was already installed (no network was touched).
    Raises ChecksumMismatch / HarnessError and leaves any previously installed
    version and its shims untouched on failure."""
    manifest = manifest or load_manifest()
    root = root or root_dir()
    arch = arch or current_arch()
    entry = manifest['harnesses'].get(hid)
    if entry is None:
        raise HarnessError(f'unknown harness {hid!r} (known: {", ".join(sorted(manifest["harnesses"]))})')
    version, pin = entry['version'], _pin_of(entry, arch)
    if pin is None:
        raise HarnessError(f'{hid}: no pinned artifact for arch {arch}')
    parent = os.path.join(root, 'pkgs', hid)
    dest = os.path.join(parent, version)
    with _locked(root, hid):
        rec = _read_receipt(dest)
        if rec and rec.get('version') == version and rec.get('pin') == pin and all(
                os.path.exists(os.path.join(bin_dir(root), b)) for b in rec.get('bins', {})):
            return {'id': hid, 'version': version, 'changed': False, 'bins': rec['bins']}
        if log:
            log(f'installing {hid} {version}')
        _fresh_dir(dest)
        try:
            if entry['strategy'] == 'npm':
                bins, rt_bin = _install_npm(manifest, entry, dest, root, arch, log)
            else:
                bins, rt_bin = _install_tarball(entry, dest, arch), None
        except BaseException:
            shutil.rmtree(dest, ignore_errors=True)
            raise
        _write_receipt(dest, {'id': hid, 'version': version, 'pin': pin, 'arch': arch,
                              'bins': bins, 'runtime_bin': rt_bin, 'installed_at': int(time.time())})
        for b, target in bins.items():
            _write_shim(root, b, target, rt_bin)
        _prune_others(parent, version)
    return {'id': hid, 'version': version, 'changed': True, 'bins': bins}


# ───────────────────────── status ─────────────────────────

def status(manifest=None, root=None, path=None):
    """Per-harness availability for pickers and Settings.

    ``state`` is one of:
      installed   — the manifest pin is installed on the PVC
      outdated    — an older/different version is installed on the PVC
      image       — not on the PVC, but the binary is baked into the image
      available   — not present anywhere; installable on demand
    """
    manifest = manifest or load_manifest()
    root = root or root_dir()
    bdir = bin_dir(root)
    sys_path = os.pathsep.join(
        x for x in (os.environ.get('PATH', '') if path is None else path).split(os.pathsep)
        if x and x != bdir)
    out = []
    for hid, entry in manifest['harnesses'].items():
        bins = entry['bins'] if isinstance(entry['bins'], list) else list(entry['bins'])
        parent = os.path.join(root, 'pkgs', hid)
        rec = None
        if os.path.isdir(parent):
            for name in sorted(os.listdir(parent)):
                r = _read_receipt(os.path.join(parent, name))
                if r:
                    rec = r
        image = bool(shutil.which(bins[0], path=sys_path))
        if rec and rec.get('version') == entry['version']:
            state = 'installed'
        elif rec:
            state = 'outdated'
        elif image:
            state = 'image'
        else:
            state = 'available'
        out.append({
            'id': hid, 'title': entry['title'], 'assistants': entry.get('assistants', []),
            'bins': bins, 'pinned_version': entry['version'],
            'installed_version': rec.get('version') if rec else None,
            'image_provided': image, 'state': state,
        })
    return out


# ───────────────────────── async job manager (#1039) ─────────────────────────

class HarnessManager:
    """In-process async installer for dashboard/mobile Settings (#1039 slice 2).

    Installing an npm harness (especially `dsh` with its side-by-side Node
    runtime) can outlast the HTTP server's 60s request timeout, so POST
    `/api/harnesses/<id>/install` starts a background thread and returns 202.
    GET `/api/harnesses` merges live job state (`installing`, `log`, `error`)
    onto `status()` so clients poll cleanly until completion.
    """

    _lock = threading.Lock()
    # hid -> {'installing': bool, 'log': str, 'error': Optional[str], 'updated_at': float}
    _jobs = {}

    @classmethod
    def reset(cls):
        """Clear in-memory job state (for tests)."""
        with cls._lock:
            cls._jobs.clear()

    @classmethod
    def _merge(cls, row):
        with cls._lock:
            job = dict(cls._jobs.get(row['id']) or {})
        installing = bool(job.get('installing'))
        merged = dict(row)
        if installing:
            merged['state'] = 'installing'
        merged['installing'] = installing
        merged['log'] = job.get('log') or ''
        merged['error'] = job.get('error')
        return merged

    @classmethod
    def list_status(cls, manifest=None, root=None, path=None):
        rows = status(manifest=manifest, root=root, path=path)
        return [cls._merge(r) for r in rows]

    @classmethod
    def start_install(cls, hid, manifest=None, root=None, path=None, installer=None):
        """Kick off an async install for `hid`.

        Returns `(ok, payload, http_status)`. Idempotent while an install for
        `hid` is already running.
        """
        m = manifest or load_manifest()
        if hid not in m.get('harnesses', {}):
            return False, f'unknown harness {hid!r}', 404
        resolved_root = root or root_dir()
        ensure_on_path(root=resolved_root)
        run_install = installer or install

        with cls._lock:
            existing = cls._jobs.get(hid)
            already = bool(existing and existing.get('installing'))
            if not already:
                cls._jobs[hid] = {
                    'installing': True,
                    'log': f'Starting install of {hid}…',
                    'error': None,
                    'updated_at': time.time(),
                }

        if not already:
            def _on_log(msg):
                with cls._lock:
                    cur = cls._jobs.get(hid)
                    if cur is not None:
                        cur['log'] = str(msg)
                        cur['updated_at'] = time.time()

            def _worker():
                try:
                    res = run_install(hid, manifest=m, root=resolved_root, log=_on_log)
                    ensure_on_path(root=resolved_root)
                    ver = res.get('version') if isinstance(res, dict) else ''
                    changed = res.get('changed', True) if isinstance(res, dict) else True
                    summary = (
                        f'Installed {hid} {ver}'.strip()
                        if changed else f'{hid} {ver} already installed'.strip()
                    )
                    with cls._lock:
                        cls._jobs[hid] = {
                            'installing': False,
                            'log': summary,
                            'error': None,
                            'updated_at': time.time(),
                        }
                except Exception as exc:
                    with cls._lock:
                        cls._jobs[hid] = {
                            'installing': False,
                            'log': '',
                            'error': str(exc) or exc.__class__.__name__,
                            'updated_at': time.time(),
                        }

            t = threading.Thread(target=_worker, name=f'harness-install-{hid}', daemon=True)
            t.start()

        rows = cls.list_status(manifest=m, root=resolved_root, path=path)
        row = next((r for r in rows if r['id'] == hid), None)
        return True, {'ok': True, 'harness': row}, 202


# ───────────────────────── CLI ─────────────────────────

def _preinstall_ids(value):
    return [x for x in re.split(r'[\s,]+', value or '') if x]


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog='kc-harnesses', description=__doc__.split('\n\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('list')
    st = sub.add_parser('status')
    st.add_argument('--json', action='store_true')
    ins = sub.add_parser('install')
    ins.add_argument('ids', nargs='*')
    ins.add_argument('--from-env', action='store_true',
                     help='install the ids listed in KC_PREINSTALL_HARNESSES')
    sub.add_parser('path')
    args = ap.parse_args(argv)

    if args.cmd == 'path':
        print(bin_dir())
        return 0
    try:
        manifest = load_manifest()
    except (OSError, ValueError, ManifestError) as e:
        print(f'kc-harnesses: {e}', file=sys.stderr)
        return 2
    if args.cmd in ('list', 'status'):
        rows = status(manifest)
        if getattr(args, 'json', False):
            print(json.dumps(rows, indent=1))
        else:
            for r in rows:
                have = f' (have {r["installed_version"]})' if r['state'] == 'outdated' else ''
                print(f'{r["id"]:<10} {r["pinned_version"]:<14} {r["state"]}{have}')
        return 0
    ids = list(args.ids)
    if args.from_env:
        ids += _preinstall_ids(os.environ.get('KC_PREINSTALL_HARNESSES', ''))
    if not ids:
        print('kc-harnesses: nothing to install', file=sys.stderr)
        return 0 if args.from_env else 2
    rc = 0
    for hid in dict.fromkeys(ids):
        try:
            res = install(hid, manifest, log=lambda m: print(f'kc-harnesses: {m}', flush=True))
            print(f'kc-harnesses: {hid} {res["version"]} '
                  + ('installed' if res['changed'] else 'already installed'), flush=True)
        except HarnessError as e:
            print(f'kc-harnesses: {hid}: {e}', file=sys.stderr, flush=True)
            rc = 1
    return rc


if __name__ == '__main__':
    sys.exit(main())
