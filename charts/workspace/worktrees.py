"""Isolated git worktrees for Builds (#701).

One git worktree + one `kc/<slug>` branch + one leased port per agent, so
parallel Builds, Board items and sub-agents stop sharing a checkout, an index,
a branch and port 3000. This module is the ONE implementation: server.py
imports it, mcp_agent_orchestrator.py imports it, and the `worktree` skill's
shell script delegates to its CLI. Three copies of a port-lease algorithm is
how two of them end up leasing the same port.

Stdlib only, no `server` import — it ships as a top-level file the Dockerfile
already copies to /tmp/browser, and it must work inside the orchestrator's
stdio subprocess where server.py is not loaded.

Design rules, each the alternative to something that looks simpler and is
wrong:

- **One cross-process lock** (`<root>/.kc-worktrees.lock`, `flock`) around the
  cap count, the port lease, `git worktree add`, the manifest write and
  removal. The board driver thread, an HTTP request, an orchestrator process
  and a human running the shell skill can all create at once; a lease that is
  "lowest port nobody has claimed yet" is only correct if the claim and the
  write happen inside one lock.
- **Nothing half-created.** Every failure after `worktree add` rolls back the
  directory, and deletes the branch only if THIS call created it — through a
  compare-and-swap `update-ref -d <ref> <old>`, so a branch that moved in the
  meantime is never lost.
- **A removal never deletes a branch.** Only the sweep does, and only a branch
  we created whose tip is still exactly its base: it holds nothing unique.
- **git runs hardened.** argv only (never a shell), hooks disabled (a repo's
  post-checkout hook must not run inside the server), `--no-optional-locks`
  (a status poll must never take the index lock out from under the agent's
  `git commit`), no external diff drivers, a bounded timeout on every call, and
  secret-looking variables stripped from the environment.
- **`_RUN` is captured at import.** Tests patch `server.subprocess.run` to stub
  tmux; that patch replaces the attribute on the shared `subprocess` module, and
  would silently stub git too. Holding our own reference keeps git real.
"""

import errno
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import task_status

try:
    import fcntl
except ImportError:          # pragma: no cover - a Windows dev box
    fcntl = None

# Captured at import — see the module docstring.
_RUN = subprocess.run

API_VERSION = 1
MANIFEST = '.kc-worktree.json'
# Files this feature writes INTO a worktree. They are excluded from git and
# ignored when deciding whether a tree is dirty — otherwise every worktree is
# "dirty" from birth and nothing could ever be removed without --force.
OWN_FILES = (MANIFEST, '.kc-issue-prompt.md')
LOCK_NAME = '.kc-worktrees.lock'
REPO_MARKER = '.kc-repo'
BRANCH_PREFIX = 'kc/'
SLUG_MAX = 40
MANIFEST_VERSION = 2
HISTORY_MAX = 10

# kube-coder's in-pod ports (server.py AppsManager.INTERNAL_PORTS). Pinned to
# that set by a test rather than imported, because this module must not import
# server.
RESERVED_PORTS = frozenset({22, 2376, 5900, 6080, 6081, 7681, 8080})

DEFAULT_HOME = '/home/dev'

# ── error codes ───────────────────────────────────────────────────────────
# Grouped by how a caller should answer them. server.py maps these to HTTP
# statuses; the CLI maps them to exit codes. Every code is a stable string a
# UI can switch on — never parse `message`.

#: The request is wrong: a path, a ref, a repo that cannot be isolated.
INVALID_CODES = frozenset({
    'outside_home', 'not_dir', 'not_git', 'home_is_repo', 'empty_repo',
    'bare_repo', 'bad_ref', 'unknown_ref', 'bad_slug', 'inside_root',
})
#: The workspace is full. Try again after cleaning up.
REJECT_CODES = frozenset({'worktree_cap', 'no_port'})
#: Something else holds what this request needs.
CONFLICT_CODES = frozenset({'busy', 'path_conflict', 'branch_in_use'})
#: Removal refusals.
REMOVE_CODES = frozenset({'live', 'dirty', 'repo_missing', 'not_worktree'})


class WorktreeError(Exception):
    """A refusal with a stable `code` and a message fit to show a human."""

    def __init__(self, code, message, **detail):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail

    def as_dict(self):
        out = {'error': self.message, 'code': self.code}
        out.update(self.detail)
        return out


# ── configuration ─────────────────────────────────────────────────────────

def _int_env(name, default, lo=None):
    try:
        v = int(os.environ.get(name, '') or default)
    except (TypeError, ValueError):
        v = default
    if lo is not None and v < lo:
        v = default
    return v


def default_root():
    return os.environ.get('KC_WORKTREE_ROOT') or os.path.join(DEFAULT_HOME, '.worktrees')


def port_range():
    """`[lo, hi]`. 3100 rather than 3000 at the bottom: an UN-isolated dev
    server still defaults to 3000, and a lease must not hand that out."""
    lo = _int_env('KC_WT_PORT_LO', 3100, lo=1)
    hi = _int_env('KC_WT_PORT_HI', 3999, lo=1)
    if hi < lo:
        lo, hi = 3100, 3999
    return lo, min(hi, 65535)


def git_timeout():
    return _int_env('KC_GIT_TIMEOUT', 15, lo=1)


def git_add_timeout():
    return _int_env('KC_GIT_ADD_TIMEOUT', 180, lo=1)


def git_remove_timeout():
    """Seconds for deleting a worktree. Its own limit because most of a
    worktree is `node_modules` (40,000+ files here), and cutting a delete off
    halfway is what leaves a folder nothing can list or remove (#853)."""
    return _int_env('KC_GIT_REMOVE_TIMEOUT', 600, lo=1)


def lock_timeout():
    return _int_env('KC_WT_LOCK_TIMEOUT', 60, lo=1)


# ── git ───────────────────────────────────────────────────────────────────

# Variables that would point git at a DIFFERENT repository than the one we
# name with -C. A server started from inside a git hook inherits these.
_GIT_REDIRECT_ENV = (
    'GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_COMMON_DIR',
    'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES',
    'GIT_NAMESPACE', 'GIT_PREFIX',
)
_SECRET_ENV = re.compile(
    r'(TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|API_KEY|PRIVATE_KEY|'
    r'^ANTHROPIC_|^OPENAI_|^GH_|^GITHUB_|^AWS_)', re.I)


def _git_env():
    env = {k: v for k, v in os.environ.items()
           if k not in _GIT_REDIRECT_ENV and not _SECRET_ENV.search(k)}
    env['GIT_TERMINAL_PROMPT'] = '0'
    env['LC_ALL'] = 'C'
    return env


def launch_writer(workdir, argv, *, runner=None, wt_root=None, **kwargs):
    """Serialize managed writer launch with publication and cleanup.

    Task metadata must be on disk before launching, so publication can see
    the session after this lock is released. Unmanaged paths cost no lock.
    """
    from pathlib import Path
    path = Path(os.path.realpath(workdir or '/home/dev'))
    managed = next((p for p in (path, *path.parents) if (p / MANIFEST).is_file()), None)
    run = runner or _RUN
    if managed is None:
        return run(argv, **kwargs)
    try:
        with locked(wt_root):
            manifest = read_manifest(str(managed))
            if not manifest or manifest.get('publication'):
                return subprocess.CompletedProcess(argv, 1, '', 'Worktree publication is in progress; retry after it finishes.')
            if manifest.get('removing_at'):
                # Half-deleted (#853): an agent here would see every missing
                # file as its own change, and could commit the deletions.
                return subprocess.CompletedProcess(argv, 1, '', 'Removing this worktree was interrupted; cleanup will finish it. Start the Build again to rebuild it from its branch.')
            return run(argv, **kwargs)
    except WorktreeError as e:
        # A long delete holds this lock (#853). Callers read a failed launch
        # from the result, so a timeout must not reach them as an exception.
        return subprocess.CompletedProcess(argv, 1, '', e.message)


def _git(args, cwd, *, timeout=None, check=True, binary=False):
    """Run one git command. Returns the CompletedProcess.

    Raises WorktreeError('git_timeout' | 'git_missing' | 'git_failed').
    `check=False` hands back a non-zero result for the caller to judge — used
    where git's exit status is an answer (`show-ref --verify`) not a failure.
    """
    argv = ['git', '--no-optional-locks',
            '-c', 'core.hooksPath=/dev/null',
            '-c', 'core.fsmonitor=false',
            '-c', 'core.quotePath=false',
            '-C', cwd] + list(args)
    kwargs = {'capture_output': True, 'env': _git_env(),
              'timeout': timeout or git_timeout()}
    if not binary:
        kwargs.update(text=True, encoding='utf-8', errors='replace')
    try:
        proc = _RUN(argv, **kwargs)
    except subprocess.TimeoutExpired:
        raise WorktreeError('git_timeout',
                            f'git {args[0]} timed out after '
                            f'{kwargs["timeout"]}s')
    except FileNotFoundError:
        raise WorktreeError('git_missing', 'git is not installed')
    if check and proc.returncode != 0:
        err = proc.stderr if not binary else proc.stderr.decode('utf-8', 'replace')
        raise WorktreeError('git_failed',
                            f'git {args[0]} failed: {(err or "").strip()[:400]}')
    return proc


def _out(args, cwd, **kw):
    return (_git(args, cwd, **kw).stdout or '').strip()


# ── names ─────────────────────────────────────────────────────────────────

_SLUG_RE = re.compile(r'^[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?$')
_SHA_RE = re.compile(r'^[0-9a-f]{40}(?:[0-9a-f]{24})?$')
# A base ref is a branch, a remote branch, a tag, a SHA or HEAD~N. Deliberately
# narrow: no ':' (tree:path syntax), no '{' (reflog syntax), no leading '-'
# (an option), no '..' (a range). Anything wider is a thing a caller did not
# mean to be able to say.
_REF_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._/~^-]{0,199}$')


def slugify(text, maxlen=SLUG_MAX):
    """Lowercase, runs of anything but [a-z0-9] become '-', trimmed, capped.
    Mirrors worktree.sh's `slugify` exactly (a test holds them together)."""
    s = re.sub(r'[^a-z0-9]+', '-', str(text or '').lower()).strip('-')
    return s[:maxlen].strip('-')


def valid_slug(slug):
    return isinstance(slug, str) and bool(_SLUG_RE.fullmatch(slug))


def board_slug(board_id, item_id):
    """One slug per (board, item) — so one branch per ticket, and a send-back
    lands on the same path.

    The hash is what makes it safe: item ids are vendor-shaped (GitHub GraphQL
    ids carry ':' and '=', `A:1` and `a-1` slugify identically) and a slug
    collision between two tickets would hand one ticket's worktree to the
    other. At most 2+14+1+12+1+8 = 38 characters.
    """
    digest = hashlib.sha1(f'{board_id}\0{item_id}'.encode('utf-8')).hexdigest()[:8]
    b = slugify(board_id, 14) or 'x'
    i = slugify(item_id, 12) or 'x'
    return f'b-{b}-{i}-{digest}'


def validate_ref_text(ref):
    if (not isinstance(ref, str) or not _REF_RE.fullmatch(ref) or '..' in ref
            or '//' in ref or ref.endswith(('/', '.', '.lock'))):
        raise WorktreeError('bad_ref',
                            f'{ref!r} is not a branch, tag or commit this can '
                            f'branch from')


def branch_for(slug):
    return BRANCH_PREFIX + slug


# ── paths ─────────────────────────────────────────────────────────────────

def _real(path):
    return os.path.realpath(path)


def _inside(child, parent):
    child, parent = _real(child), _real(parent)
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def confine(path, home_root=DEFAULT_HOME):
    """Realpath of `path`, which must be a directory inside `home_root`.
    Realpath-compared with a separator, so neither `/home/dev/../etc` nor a
    lookalike sibling like `/home/devious` passes."""
    if not path or not isinstance(path, str):
        raise WorktreeError('not_dir', 'a working directory is required')
    real = _real(path)
    if not _inside(real, home_root):
        raise WorktreeError('outside_home',
                            f'{path} is not inside {home_root}')
    if not os.path.isdir(real):
        raise WorktreeError('not_dir', f'{path} is not a directory')
    return real


def _read_json(path):
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_json(path, data):
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix='.kc-wt-', dir=d)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_manifest(path):
    """The manifest in worktree `path`, defaults filled for v1 files written
    by the pre-#701 shell script. None when there is no readable manifest."""
    data = _read_json(os.path.join(path, MANIFEST))
    if data is None:
        return None
    data.setdefault('version', 1)
    data.setdefault('slug', os.path.basename(path.rstrip(os.sep)))
    data.setdefault('branch', branch_for(data['slug']))
    data.setdefault('task_id', '')
    data.setdefault('base_ref', '')
    data.setdefault('base_sha', '')
    data.setdefault('created_by', 'worktree.sh' if data['version'] < 2 else '')
    data.setdefault('branch_created', False)
    data.setdefault('history', [])
    if not data.get('created_at'):
        try:
            data['created_at'] = os.stat(path).st_mtime
        except OSError:
            data['created_at'] = 0
    return data


# ── the lock ──────────────────────────────────────────────────────────────

# In-process serialisation on top of flock. flock alone already excludes two
# threads (each call opens its own file description), but a platform without
# a working fcntl would otherwise have no lock at all.
_THREAD_LOCK = threading.Lock()


def real_flock():
    """Whether flock actually locks here (it is a no-op shim on a Windows dev
    box). Mutual-exclusion tests skip when this is False."""
    if fcntl is None or getattr(fcntl, '_kube_coder_shim', False):
        return False
    return getattr(fcntl.flock, '__module__', '') == 'fcntl'


class _Locked:
    def __init__(self, root, timeout=None):
        self.root = root
        self.timeout = lock_timeout() if timeout is None else timeout
        self._fd = None
        self._held_thread = False

    def __enter__(self):
        deadline = time.monotonic() + self.timeout
        if not _THREAD_LOCK.acquire(timeout=max(0.0, self.timeout)):
            raise WorktreeError('lock_timeout',
                                'another worktree operation is still running; '
                                'try again in a moment')
        self._held_thread = True
        try:
            os.makedirs(self.root, exist_ok=True)
            self._fd = os.open(os.path.join(self.root, LOCK_NAME),
                               os.O_RDWR | os.O_CREAT, 0o644)
            if fcntl is not None:
                delay = 0.05
                while True:
                    try:
                        fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except OSError as e:
                        if e.errno not in (errno.EAGAIN, errno.EACCES,
                                           errno.EWOULDBLOCK):
                            raise
                        if time.monotonic() >= deadline:
                            raise WorktreeError(
                                'lock_timeout',
                                'another worktree operation is still '
                                'running; try again in a moment')
                        time.sleep(delay)
                        delay = min(delay * 2, 0.5)
        except BaseException:
            self._release()
            raise
        return self

    def _release(self):
        if self._fd is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(self._fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(self._fd)
            self._fd = None
        if self._held_thread:
            self._held_thread = False
            _THREAD_LOCK.release()

    def __exit__(self, *exc):
        self._release()
        return False


def locked(root=None, timeout=None):
    return _Locked(root or default_root(), timeout)


# ── repositories ──────────────────────────────────────────────────────────

def _worktree_list(root):
    """`[{path, head, branch, bare, detached, prunable}]` from porcelain."""
    out = _git(['worktree', 'list', '--porcelain'], root).stdout or ''
    entries, cur = [], None
    for line in out.splitlines():
        if line.startswith('worktree '):
            cur = {'path': _real(line[len('worktree '):]), 'head': '',
                   'branch': '', 'bare': False, 'detached': False}
            entries.append(cur)
        elif cur is None:
            continue
        elif line.startswith('HEAD '):
            cur['head'] = line[5:]
        elif line.startswith('branch '):
            cur['branch'] = line[len('branch '):]
        elif line == 'bare':
            cur['bare'] = True
        elif line == 'detached':
            cur['detached'] = True
    return entries


def resolve_repo(workdir, *, home_root=DEFAULT_HOME, wt_root=None):
    """Everything needed to isolate a Build launched in `workdir`.

    Returns `{root, toplevel, common_dir, subdir, head_sha}`:
    - `root` is the MAIN checkout even when `workdir` is itself a linked
      worktree (a sub-agent spawned from an isolated parent), because every
      worktree hangs off the main repository and the layout keys on it;
    - `subdir` is where `workdir` sits inside its checkout, so a Build started
      in `app/web` starts in `<worktree>/web`, not at the repo root;
    - `head_sha` is the workdir's own HEAD — the default base.
    """
    path = confine(workdir, home_root)
    probe = _git(['rev-parse', '--show-toplevel'], path, check=False)
    if probe.returncode != 0:
        bare = _git(['rev-parse', '--is-bare-repository'], path, check=False)
        if bare.returncode == 0 and (bare.stdout or '').strip() == 'true':
            raise WorktreeError('bare_repo',
                                f'{workdir} is a bare repository; pick a '
                                f'checkout instead')
        raise WorktreeError('not_git',
                            f'{workdir} is not inside a git repository, so it '
                            f'cannot be isolated. Pick a git folder, or turn '
                            f'isolation off.')
    toplevel = _real(probe.stdout.strip())
    common = _real(_out(['rev-parse', '--path-format=absolute',
                         '--git-common-dir'], path))
    entries = _worktree_list(path)
    main = entries[0] if entries else None
    if main is None or main['bare']:
        raise WorktreeError('bare_repo',
                            f'{workdir} belongs to a bare repository; isolate '
                            f'from a regular checkout instead')
    root = main['path']
    if _real(root) == _real(home_root):
        raise WorktreeError('home_is_repo',
                            f'{home_root} is itself a git repository; pick the '
                            f'project folder inside it')
    if not _inside(root, home_root):
        raise WorktreeError('outside_home',
                            f'the repository for {workdir} is not inside '
                            f'{home_root}')
    if wt_root and _inside(root, wt_root):
        raise WorktreeError('inside_root',
                            f'{root} is inside the worktree area {wt_root}')
    head = _git(['rev-parse', '--verify', '-q', 'HEAD^{commit}'], path,
                check=False)
    if head.returncode != 0:
        raise WorktreeError('empty_repo',
                            f'{toplevel} has no commits yet; make a first '
                            f'commit before isolating a Build in it')
    subdir = os.path.relpath(path, toplevel)
    if subdir == os.curdir:
        subdir = ''
    return {'root': root, 'toplevel': toplevel, 'common_dir': common,
            'subdir': subdir.replace(os.sep, '/'),
            'head_sha': head.stdout.strip()}


def resolve_base(repo, base_ref=None, base_sha=None):
    """`(base_ref, base_sha)`. A recorded SHA wins (a send-back rebuilds from
    exactly the commit the original started from); then a named ref; then the
    workdir's own HEAD."""
    root = repo['root']
    if base_sha:
        if not isinstance(base_sha, str) or not _SHA_RE.fullmatch(base_sha):
            raise WorktreeError('bad_ref', f'{base_sha!r} is not a commit id')
        probe = _git(['rev-parse', '--verify', '-q', '--end-of-options',
                      f'{base_sha}^{{commit}}'], root, check=False)
        if probe.returncode == 0:
            return (base_ref or base_sha), probe.stdout.strip()
        if not base_ref:
            raise WorktreeError('unknown_ref',
                                f'commit {base_sha[:12]} is not in this '
                                f'repository any more')
    if base_ref:
        validate_ref_text(base_ref)
        probe = _git(['rev-parse', '--verify', '-q', '--end-of-options',
                      f'{base_ref}^{{commit}}'], root, check=False)
        if probe.returncode != 0:
            raise WorktreeError('unknown_ref',
                                f'{base_ref!r} does not name a commit in '
                                f'{root}')
        return base_ref, probe.stdout.strip()
    return 'HEAD', repo['head_sha']


def _try_fetch_branch(root, remote, branch, *, timeout=15):
    """Best-effort fetch of one remote branch; never fails a run offline."""
    try:
        _git(['fetch', '--no-tags', '--', remote, branch],
             root, timeout=timeout, check=False)
    except WorktreeError:
        return False
    return True


def _ref_exists(root, ref):
    probe = _git(['rev-parse', '--verify', '-q', '--end-of-options',
                  f'{ref}^{{commit}}'], root, check=False)
    return probe.returncode == 0


def default_base_ref(repo, *, fetch=False, fetch_timeout=15):
    """Resolve a repository's default base ref without inheriting feature HEAD.

    Precedence:
      1. `refs/remotes/origin/HEAD` (e.g. `origin/main` or `origin/master`),
         with optional best-effort `git fetch --no-tags origin <branch>`.
      2. Existing `origin/main` or `origin/master` remote-tracking branch.
      3. Local `main` or `master` branch (for remote-less repositories).
      4. `''` so callers fall back to `HEAD`.
    """
    root = repo['root'] if isinstance(repo, dict) else repo
    sym = _git(['symbolic-ref', '-q', '--short', 'refs/remotes/origin/HEAD'],
               root, check=False)
    if sym.returncode == 0:
        ref = sym.stdout.strip()
        if ref:
            if fetch and ref.startswith('origin/'):
                _try_fetch_branch(root, 'origin', ref[len('origin/'):],
                                  timeout=fetch_timeout)
            if _ref_exists(root, ref):
                return ref
    for branch in ('main', 'master'):
        ref = f'origin/{branch}'
        if _ref_exists(root, ref):
            if fetch:
                _try_fetch_branch(root, 'origin', branch, timeout=fetch_timeout)
            return ref
    for branch in ('main', 'master'):
        if _ref_exists(root, f'refs/heads/{branch}'):
            return branch
    return ''


def _repo_key(wt_root, root):
    """The directory under `wt_root` that holds this repository's worktrees.

    Keyed on the MAIN checkout. The basename alone collides — `/home/dev/app`
    and `/home/dev/clients/app` would share `app/` and hand each other's
    worktrees out — so a `.kc-repo` marker records which root owns a key, and
    a second root with the same name gets a hashed key.
    """
    name = slugify(os.path.basename(root.rstrip(os.sep)), 40) or 'repo'
    hashed = f'{name[:33]}-{hashlib.sha1(root.encode("utf-8")).hexdigest()[:6]}'
    for key in (name, hashed):
        d = os.path.join(wt_root, key)
        if os.path.islink(d):
            continue
        marker = os.path.join(d, REPO_MARKER)
        if not os.path.exists(d):
            os.makedirs(d, exist_ok=True)
            with open(marker, 'w', encoding='utf-8') as f:
                f.write(root + '\n')
            return key
        if not os.path.isdir(d):
            continue
        try:
            with open(marker, encoding='utf-8') as f:
                owner = f.read().strip()
        except OSError:
            owner = None
        if owner is not None:
            if _real(owner) == _real(root):
                return key
            continue
        # A key directory without a marker predates it (the shell skill made
        # it). Adopt it only if nothing in it belongs to another repository.
        roots = {_real(m.get('source_root') or '') for m in _manifests_in(d)}
        roots.discard(_real(''))
        if not roots or all(_same_repo(r, root) for r in roots):
            with open(marker, 'w', encoding='utf-8') as f:
                f.write(root + '\n')
            return key
    raise WorktreeError('path_conflict',
                        f'the worktree folders for {root} are taken by another '
                        f'repository')


def _same_repo(a, b):
    """Whether checkouts `a` and `b` share a repository (one may be a linked
    worktree of the other)."""
    if _real(a) == _real(b):
        return True
    try:
        ca = _out(['rev-parse', '--path-format=absolute', '--git-common-dir'], a)
        cb = _out(['rev-parse', '--path-format=absolute', '--git-common-dir'], b)
    except WorktreeError:
        return False
    return _real(ca) == _real(cb)


def _manifests_in(key_dir):
    out = []
    try:
        names = sorted(os.listdir(key_dir))
    except OSError:
        return out
    for name in names:
        if name.startswith('.'):
            continue
        p = os.path.join(key_dir, name)
        if os.path.islink(p) or not os.path.isdir(p):
            continue
        m = read_manifest(p)
        if m is not None:
            m['path'] = _real(p)
            out.append(m)
    return out


def list_all(wt_root=None):
    """Every worktree this feature (or the shell skill) made, newest first.
    Pure file reads — no git — so it is cheap enough for a list endpoint."""
    wt_root = wt_root or default_root()
    out = []
    try:
        keys = sorted(os.listdir(wt_root))
    except OSError:
        return out
    for key in keys:
        if key.startswith('.'):
            continue
        d = os.path.join(wt_root, key)
        if os.path.islink(d) or not os.path.isdir(d):
            continue
        for m in _manifests_in(d):
            m['repo_key'] = key
            out.append(m)
    out.sort(key=lambda m: m.get('created_at') or 0, reverse=True)
    return out


def find(wt_root, slug, repo_root=None):
    """The manifest for `slug`, preferring `repo_root`'s key. None if absent.
    Raises `path_conflict` when the slug is ambiguous across repositories."""
    hits = [m for m in list_all(wt_root) if m.get('slug') == slug]
    if repo_root:
        mine = [m for m in hits if _real(m.get('source_root') or '') == _real(repo_root)]
        if mine:
            return mine[0]
    if len(hits) > 1:
        raise WorktreeError('path_conflict',
                            f'slug {slug!r} exists in more than one repository: '
                            + ', '.join(m['path'] for m in hits))
    return hits[0] if hits else None


# ── ports ─────────────────────────────────────────────────────────────────

def listen_ports():
    """Ports with a LISTEN socket on any address, from /proc (no ss/netstat
    dependency). Empty where /proc is absent."""
    ports = set()
    for name in ('/proc/net/tcp', '/proc/net/tcp6'):
        try:
            with open(name, encoding='ascii', errors='replace') as f:
                next(f, None)
                for line in f:
                    parts = line.split()
                    if len(parts) > 3 and parts[3] == '0A':
                        try:
                            ports.add(int(parts[1].rsplit(':', 1)[1], 16))
                        except (ValueError, IndexError):
                            pass
        except OSError:
            continue
    return ports


def _pick_port(wt_root, *, reserved=RESERVED_PORTS, rng=None, listening=None):
    lo, hi = rng or port_range()
    taken = set(reserved)
    taken.update(int(m['port']) for m in list_all(wt_root)
                 if isinstance(m.get('port'), int))
    taken.update(listen_ports() if listening is None else listening)
    for p in range(lo, hi + 1):
        if p not in taken:
            return p
    raise WorktreeError('no_port',
                        f'no free port in {lo}-{hi}; remove finished worktrees '
                        f'in Settings → Worktrees')


def free_port(wt_root=None, **kw):
    """A port nobody leases or listens on — WITHOUT leasing it."""
    return _pick_port(wt_root or default_root(), **kw)


# ── ensure ────────────────────────────────────────────────────────────────

def _branch_exists(root, branch):
    return _git(['show-ref', '--verify', '--quiet', f'refs/heads/{branch}'],
                root, check=False).returncode == 0


def _add_excludes(common_dir):
    """Keep our own files out of `git status` and commits. `info/exclude`
    lives in the common dir, so one write covers every worktree."""
    info = os.path.join(common_dir, 'info')
    path = os.path.join(info, 'exclude')
    try:
        os.makedirs(info, exist_ok=True)
        try:
            with open(path, encoding='utf-8') as f:
                have = set(f.read().splitlines())
        except OSError:
            have = set()
        missing = [n for n in OWN_FILES if n not in have]
        if missing:
            with open(path, 'a', encoding='utf-8') as f:
                f.write(''.join(f'{n}\n' for n in missing))
    except OSError:
        pass            # the dirty checks filter OWN_FILES regardless


def _cas_delete_branch(root, branch, expected_sha):
    """Delete `branch` only if it still points at `expected_sha`. Returns
    True when deleted. A branch that moved keeps its new commits."""
    if not expected_sha:
        return False
    proc = _git(['update-ref', '-d', f'refs/heads/{branch}', expected_sha],
                root, check=False)
    return proc.returncode == 0


def _cwd_for(path, subdir):
    if subdir:
        candidate = os.path.join(path, *subdir.split('/'))
        if os.path.isdir(candidate):
            return candidate
    return path


def ensure(repo, slug, *, wt_root=None, base_ref=None, base_sha=None,
           task_id='', created_by='server', max_worktrees=None,
           is_owner_live=None, allow_owner='', reclaim=None, occupied_by=None,
           reserved=RESERVED_PORTS, rng=None, listening=None, timeout=None):
    """Create — or reuse — the worktree `slug` for `repo`. Returns a dict:

        {path, cwd, slug, branch, port, repo_root, repo_key, subdir,
         base_ref, base_sha, created, branch_created, reused}

    Idempotent by design, because three different callers need the same
    answer from it (a fresh Build, a send-back that must land on the SAME path
    so `--resume` finds its transcript, a re-run of an edited ticket):

    1. the path is our worktree already → reuse it (its port and base stay);
    2. the directory is gone but `kc/<slug>` survives → re-add it from the
       branch, commits intact;
    3. neither → a new branch from the base SHA, `--no-track` so an agent's
       bare `git push` can never be aimed at the base branch.

    `created` / `branch_created` describe what THIS call made; `rollback()`
    undoes exactly that and nothing more. `reclaim(pristine_only=True)` is
    called (inside the lock) when the cap is reached, before refusing, and
    `occupied_by` (see `occupancy()`) lets the refusal say how much of the
    cap is held by live tasks and so cannot be cleaned up (#791).
    """
    wt_root = wt_root or default_root()
    if not valid_slug(slug):
        raise WorktreeError('bad_slug', f'{slug!r} is not a usable worktree name')
    branch = branch_for(slug)
    root = repo['root']
    info = None
    with locked(wt_root, timeout):
        key = _repo_key(wt_root, root)
        key_dir = os.path.join(wt_root, key)
        path = os.path.join(key_dir, slug)
        if os.path.islink(key_dir) or os.path.islink(path):
            raise WorktreeError('path_conflict', f'{path} is a symlink')
        # Clears "already checked out" entries for directories that vanished
        # (deleted by hand, lost with a pod) so they cannot block us.
        _git(['worktree', 'prune'], root, check=False)
        registered = {e['path']: e for e in _worktree_list(root)}
        real_path = _real(path)

        interrupted = read_manifest(path) if os.path.exists(path) else None
        if interrupted is not None and interrupted.get('removing_at'):
            # Half-deleted (#853), so it cannot be reused. Finish the job; the
            # branch survives and the code below re-adds it, commits intact.
            _refuse_if_resume_is_unsafe(interrupted, real_path,
                                        mine=(task_id, allow_owner),
                                        is_owner_live=is_owner_live,
                                        occupied_by=occupied_by)
            _finish_removal(root, real_path, interrupted)
            registered = {e['path']: e for e in _worktree_list(root)}

        if os.path.exists(path):
            manifest = read_manifest(path)
            if real_path in registered and manifest is not None:
                if manifest.get('publication'):
                    raise WorktreeError('busy', 'This worktree is being published; retry after publishing finishes.')
                owner = manifest.get('task_id') or ''
                if (owner and owner != task_id and owner != allow_owner
                        and is_owner_live is not None and is_owner_live(owner)):
                    raise WorktreeError(
                        'busy',
                        f'worktree {slug} is in use by Build {owner}',
                        owner_task_id=owner, path=real_path)
                if task_id and owner != task_id:
                    hist = [h for h in (manifest.get('history') or []) if h]
                    if owner:
                        hist.append(owner)
                    manifest['history'] = hist[-HISTORY_MAX:]
                    manifest['task_id'] = task_id
                manifest['last_used_at'] = time.time()
                _write_json(os.path.join(path, MANIFEST), manifest)
                return {
                    'path': real_path, 'cwd': _cwd_for(real_path, repo.get('subdir')),
                    'slug': slug, 'branch': manifest.get('branch') or branch,
                    'port': manifest.get('port'), 'repo_root': root,
                    'repo_key': key, 'subdir': repo.get('subdir', ''),
                    'base_ref': manifest.get('base_ref') or 'HEAD',
                    'base_sha': manifest.get('base_sha') or '',
                    'created': False, 'branch_created': False, 'reused': True,
                }
            try:
                empty = os.path.isdir(path) and not os.listdir(path)
            except OSError:
                empty = False
            if empty and real_path not in registered:
                os.rmdir(path)          # a leftover of an interrupted create
            else:
                raise WorktreeError(
                    'path_conflict',
                    f'{path} already exists and is not a worktree this '
                    f'workspace manages; remove it under Leftover folders in '
                    f'Settings → Worktrees, or move it aside', path=real_path)

        if max_worktrees:
            rows = list_all(wt_root)
            if len(rows) >= max_worktrees and reclaim is not None:
                try:
                    reclaim()
                except WorktreeError:
                    pass
                rows = list_all(wt_root)
            if len(rows) >= max_worktrees:
                count = len(rows)
                held = held_by_live(rows, is_owner_live=is_owner_live,
                                    occupied_by=occupied_by)
                raise WorktreeError(
                    'worktree_cap',
                    f'worktree limit reached ({count}/{max_worktrees}'
                    f'{_held_phrase(held)}). Remove finished worktrees in '
                    f'Settings → Worktrees, or raise KC_MAX_WORKTREES.',
                    count=count, max=max_worktrees, live_count=held)

        port = _pick_port(wt_root, reserved=reserved, rng=rng, listening=listening)

        branch_created = False
        created = False
        rec_ref = rec_sha = ''
        try:
            if _branch_exists(root, branch):
                holder = next((p for p, e in registered.items()
                               if e.get('branch') == f'refs/heads/{branch}'), None)
                if holder:
                    raise WorktreeError(
                        'branch_in_use',
                        f'branch {branch} is already checked out at {holder}',
                        path=holder)
                tip = _out(['rev-parse', f'refs/heads/{branch}'], root)
                if base_sha and _SHA_RE.fullmatch(base_sha):
                    rec_ref, rec_sha = (base_ref or base_sha), base_sha
                else:
                    mb = _git(['merge-base', tip, repo['head_sha']], root, check=False)
                    rec_sha = (mb.stdout or '').strip() if mb.returncode == 0 else tip
                    rec_ref = base_ref or 'HEAD'
                created = True
                _git(['worktree', 'add', path, branch], root,
                     timeout=git_add_timeout())
            else:
                rec_ref, rec_sha = resolve_base(repo, base_ref, base_sha)
                created = True
                _git(['worktree', 'add', '--no-track', '-b', branch, path, rec_sha],
                     root, timeout=git_add_timeout())
                branch_created = True
            manifest = {
                'version': MANIFEST_VERSION, 'slug': slug, 'repo': key,
                'path': real_path, 'branch': branch, 'port': port,
                'source_root': root, 'task_id': task_id or '',
                'base_ref': rec_ref, 'base_sha': rec_sha,
                'created_at': time.time(), 'created_by': created_by,
                'branch_created': branch_created, 'history': [],
            }
            _write_json(os.path.join(path, MANIFEST), manifest)
            _add_excludes(repo.get('common_dir') or os.path.join(root, '.git'))
        except BaseException as e:
            # `path` did not exist before this call (checked above), so
            # anything there now is ours to take away.
            _rollback_locked(root, path, created=created, branch=branch,
                             branch_created=branch_created, base_sha=rec_sha)
            if isinstance(e, WorktreeError) and e.code == 'git_failed':
                raise _classify_add_failure(e, branch, path)
            raise
        info = {
            'path': real_path, 'cwd': _cwd_for(real_path, repo.get('subdir')),
            'slug': slug, 'branch': branch, 'port': port, 'repo_root': root,
            'repo_key': key, 'subdir': repo.get('subdir', ''),
            'base_ref': rec_ref, 'base_sha': rec_sha,
            'created': True, 'branch_created': branch_created, 'reused': False,
        }
    return info


def _classify_add_failure(err, branch, path):
    msg = err.message.lower()
    if 'already checked out' in msg or 'is already used by worktree' in msg:
        return WorktreeError('branch_in_use',
                             f'branch {branch} is already checked out elsewhere')
    if 'already exists' in msg:
        return WorktreeError('path_conflict', f'{path} already exists')
    return err


def _rollback_locked(root, path, *, created, branch, branch_created, base_sha):
    if created:
        _git(['worktree', 'remove', '--force', path], root, check=False)
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        _git(['worktree', 'prune'], root, check=False)
    if branch_created:
        _cas_delete_branch(root, branch, base_sha)
    _forget_status(path)


def rollback(info, *, wt_root=None, timeout=None):
    """Undo exactly what one `ensure()` call made. A reused worktree is left
    alone — rolling back a failed launch must never take away work that
    existed before it."""
    if not info or not info.get('created'):
        return False
    with locked(wt_root or default_root(), timeout):
        _rollback_locked(info['repo_root'], info['path'], created=True,
                         branch=info['branch'],
                         branch_created=bool(info.get('branch_created')),
                         base_sha=info.get('base_sha') or '')
    return True


# ── status / diff ─────────────────────────────────────────────────────────

_STATUS_CACHE = {}
_STATUS_CACHE_LOCK = threading.Lock()
_STATUS_CACHE_MAX = 64

_SIZE_CACHE = {}
_SIZE_CACHE_LOCK = threading.Lock()
# Room for every worktree plus leftover on a busy PVC (a live pod had 238):
# the stale-while-revalidate listing relies on entries surviving, and an
# evicted entry would read as "size unknown". Each entry is a few dozen bytes.
_SIZE_CACHE_MAX = 4096


def _status_ttl():
    return _int_env('KC_WT_STATUS_TTL', 5, lo=0)


def _size_ttl():
    return _int_env('KC_WT_SIZE_TTL', 60, lo=0)


def _forget_status(path):
    real = _real(path)
    with _STATUS_CACHE_LOCK:
        for k in [k for k in _STATUS_CACHE if k[0] == real]:
            _STATUS_CACHE.pop(k, None)
    with _SIZE_CACHE_LOCK:
        _SIZE_CACHE.pop(real, None)


def _walk_size_bytes(path):
    """Fallback recursive size in bytes without following symlinks."""
    total = 0
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


def _measure_size_bytes(real):
    """Blocking measurement: `du -sk` with a short timeout, else a scandir
    walk. None only when `real` is no longer a directory."""
    if not os.path.isdir(real):
        return None
    size = None
    try:
        proc = _RUN(['du', '-sk', real], capture_output=True, text=True,
                    timeout=5, check=False)
        if proc.returncode == 0 and proc.stdout:
            first = proc.stdout.strip().split()[0]
            size = int(first) * 1024
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        size = None
    if size is None:
        size = _walk_size_bytes(real)
    return size


def _store_size(real, now, size):
    with _SIZE_CACHE_LOCK:
        if real not in _SIZE_CACHE and len(_SIZE_CACHE) >= _SIZE_CACHE_MAX:
            _SIZE_CACHE.pop(next(iter(_SIZE_CACHE)), None)
        _SIZE_CACHE[real] = (now, size)


# Stale-while-revalidate for `dir_size_bytes(..., stale_ok=True)`: paths whose
# size is missing or expired are queued here and measured one at a time by a
# single daemon thread, so a polled listing never waits on `du` and the refresh
# never fans out across the pod's few cores. The thread exits when the queue
# drains and is restarted by the next miss.
_SIZE_REFRESH_QUEUE = []
_SIZE_REFRESH_PENDING = set()
_SIZE_REFRESH_THREAD = None


def _size_refresh_worker():
    global _SIZE_REFRESH_THREAD
    while True:
        with _SIZE_CACHE_LOCK:
            if not _SIZE_REFRESH_QUEUE:
                _SIZE_REFRESH_THREAD = None
                return
            real = _SIZE_REFRESH_QUEUE.pop(0)
        try:
            size = _measure_size_bytes(real)
            if size is not None:
                _store_size(real, time.monotonic(), size)
        except Exception as e:  # pragma: no cover - never kill the worker
            print(f'[worktrees] size refresh failed for {real}: {e}',
                  file=sys.stderr)
        finally:
            with _SIZE_CACHE_LOCK:
                _SIZE_REFRESH_PENDING.discard(real)


def _schedule_size_refresh(real):
    global _SIZE_REFRESH_THREAD
    with _SIZE_CACHE_LOCK:
        if real in _SIZE_REFRESH_PENDING:
            return
        _SIZE_REFRESH_PENDING.add(real)
        _SIZE_REFRESH_QUEUE.append(real)
        if _SIZE_REFRESH_THREAD is None:
            t = threading.Thread(target=_size_refresh_worker,
                                 name='kc-wt-size-refresh', daemon=True)
            _SIZE_REFRESH_THREAD = t
            t.start()


def _wait_size_refresh(timeout=10.0):
    """Block until queued size refreshes finish (tests and benchmarks)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with _SIZE_CACHE_LOCK:
            t = _SIZE_REFRESH_THREAD
        if t is None:
            return True
        t.join(max(0.0, deadline - time.monotonic()))
    with _SIZE_CACHE_LOCK:
        return _SIZE_REFRESH_THREAD is None


def dir_size_bytes(path, *, use_cache=True, stale_ok=False):
    """Disk usage in bytes of directory `path`, or None if unavailable.

    Uses `du -sk` with a short timeout and falls back to `os.scandir`. Cached
    for KC_WT_SIZE_TTL (60s) so Settings polling does not repeatedly walk
    large trees like `node_modules`.

    `stale_ok=True` never blocks: a fresh hit is returned as usual, an expired
    one is returned as-is and re-measured in the background, and a path never
    measured yet returns None (size unknown) while its first measurement runs
    in the background. The cost is disk walking, not process spawn, so batching
    or parallelising `du` barely helps; taking it off the request path does.
    """
    real = _real(path)
    if not os.path.isdir(real):
        return None
    ttl = _size_ttl()
    now = time.monotonic()
    if use_cache and ttl:
        with _SIZE_CACHE_LOCK:
            hit = _SIZE_CACHE.get(real)
        if hit and now - hit[0] < ttl:
            return hit[1]
        if stale_ok:
            _schedule_size_refresh(real)
            return hit[1] if hit else None
    size = _measure_size_bytes(real)
    if size is None:
        return None
    if use_cache and ttl:
        _store_size(real, now, size)
    return size


def _porcelain(path):
    """`{path: 'XY'}` of changed and untracked files, own files filtered."""
    raw = _git(['status', '--porcelain=v1', '-z', '--untracked-files=normal',
                '--no-renames'], path).stdout or ''
    out = {}
    for rec in raw.split('\0'):
        if len(rec) < 4:
            continue
        xy, name = rec[:2], rec[3:]
        if name in OWN_FILES:
            continue
        out[name] = xy
    return out


def _is_named_ref(ref):
    return bool(ref) and ref != 'HEAD' and not _SHA_RE.fullmatch(ref) \
        and not ref.startswith('HEAD')


def status(path, *, base_sha, base_ref='', max_files=500, use_cache=True):
    """What changed in worktree `path` since `base_sha` — committed AND
    uncommitted, because a reviewer cares what the agent did, not what it got
    round to committing.

    Git-backed; callers on a hot path read the snapshot kept in task.json
    instead. Cached for KC_WT_STATUS_TTL (5s) so a tab that re-renders does
    not re-run git.
    """
    real = _real(path)
    if not os.path.isdir(real):
        raise WorktreeError('missing', f'{path} no longer exists')
    key = (real, base_sha, base_ref, max_files)
    ttl = _status_ttl()
    now = time.monotonic()
    if use_cache and ttl:
        with _STATUS_CACHE_LOCK:
            hit = _STATUS_CACHE.get(key)
        if hit and now - hit[0] < ttl:
            return dict(hit[1])

    porcelain = _porcelain(real)
    head = _git(['rev-parse', '--verify', '-q', 'HEAD'], real, check=False)
    head_sha = (head.stdout or '').strip() if head.returncode == 0 else ''
    sym = _git(['symbolic-ref', '-q', '--short', 'HEAD'], real, check=False)
    branch = (sym.stdout or '').strip() if sym.returncode == 0 else ''

    ahead = behind = None
    base_ok = bool(base_sha) and _git(
        ['rev-parse', '--verify', '-q', f'{base_sha}^{{commit}}'], real,
        check=False).returncode == 0
    files = {}
    if base_ok and head_sha:
        ahead = int(_out(['rev-list', '--count', f'{base_sha}..HEAD'], real) or 0)
        if _is_named_ref(base_ref):
            probe = _git(['rev-parse', '--verify', '-q', '--end-of-options',
                          f'{base_ref}^{{commit}}'], real, check=False)
            if probe.returncode == 0:
                behind = int(_out(['rev-list', '--count',
                                   f'HEAD..{probe.stdout.strip()}'], real) or 0)
        names = _git(['diff', '--name-status', '-z', '--no-renames',
                      '--no-ext-diff', '--no-textconv', base_sha, '--'],
                     real).stdout or ''
        parts = names.split('\0')
        for i in range(0, len(parts) - 1, 2):
            st, name = parts[i], parts[i + 1]
            if name and name not in OWN_FILES:
                files[name] = {'path': name, 'status': st[:1] or 'M',
                               'added': None, 'deleted': None, 'binary': False}
        nums = _git(['diff', '--numstat', '-z', '--no-renames', '--no-ext-diff',
                     '--no-textconv', base_sha, '--'], real).stdout or ''
        for rec in nums.split('\0'):
            cols = rec.split('\t', 2)
            if len(cols) != 3 or cols[2] not in files:
                continue
            f = files[cols[2]]
            if cols[0] == '-' or cols[1] == '-':
                f['binary'] = True
            else:
                f['added'], f['deleted'] = int(cols[0]), int(cols[1])
    for name, xy in porcelain.items():
        if xy == '??' and name not in files:
            files[name] = {'path': name, 'status': '?', 'added': None,
                           'deleted': None, 'binary': False}
    for name, f in files.items():
        f['uncommitted'] = name in porcelain

    ordered = sorted(files.values(), key=lambda f: f['path'])
    dirty = sum(1 for xy in porcelain.values() if xy != '??')
    untracked = sum(1 for xy in porcelain.values() if xy == '??')
    result = {
        'branch': branch, 'head_sha': head_sha, 'detached': not branch,
        'ahead': ahead, 'behind': behind, 'dirty': dirty, 'untracked': untracked,
        'files_changed': len(ordered),
        'insertions': sum(f['added'] or 0 for f in ordered),
        'deletions': sum(f['deleted'] or 0 for f in ordered),
        'files': ordered[:max_files], 'truncated': len(ordered) > max_files,
        'base_known': base_ok, 'computed_at': time.time(),
    }
    if use_cache and ttl:
        with _STATUS_CACHE_LOCK:
            if len(_STATUS_CACHE) >= _STATUS_CACHE_MAX:
                _STATUS_CACHE.pop(next(iter(_STATUS_CACHE)), None)
            _STATUS_CACHE[key] = (now, dict(result))
    return result


def stat_snapshot(st):
    """The small, list-safe summary of a `status()` result."""
    return {k: st.get(k) for k in ('files_changed', 'insertions', 'deletions',
                                   'ahead', 'dirty', 'untracked', 'branch')} | {
        'at': st.get('computed_at') or time.time()}


def diff(path, *, base_sha, file, max_bytes=512 * 1024):
    """Unified diff of ONE file against the base. The file must be one
    `status()` reports as changed — this is a diff viewer, not a file reader,
    and the name is passed after `--` so it can never be read as an option."""
    real = _real(path)
    st = status(real, base_sha=base_sha, max_files=100000)
    entry = next((f for f in st['files'] if f['path'] == file), None)
    if entry is None:
        raise WorktreeError('not_changed',
                            f'{file!r} has no changes in this worktree')
    if entry['status'] == '?':
        proc = _git(['diff', '--no-index', '--no-color', '--no-ext-diff', '--',
                     os.devnull, file], real, check=False, binary=True)
    else:
        proc = _git(['diff', '--no-color', '--no-ext-diff', '--no-textconv',
                     base_sha, '--', file], real, binary=True)
    data = proc.stdout or b''
    truncated = len(data) > max_bytes
    text = data[:max_bytes].decode('utf-8', 'replace')
    binary = entry['binary'] or text.lstrip().startswith('Binary files') \
        or '\nBinary files ' in text
    return {'file': file, 'diff': text, 'truncated': truncated, 'binary': binary,
            'status': entry['status']}


# ── remove ────────────────────────────────────────────────────────────────

def _delete_tree(real):
    """Delete `real`, bounded by the removal timeout. True once it is gone.

    `rm`, not `shutil.rmtree`, because rmtree cannot be given a time limit and
    this runs under the worktree lock. The chmod pass is for trees rm cannot
    enter on its own: the Go module cache is written read-only."""
    limit = git_remove_timeout()
    for argv in (['rm', '-rf', '--', real],
                 ['chmod', '-R', 'u+rwX', '--', real],
                 ['rm', '-rf', '--', real]):
        if not os.path.lexists(real):
            return True
        try:
            _RUN(argv, capture_output=True, timeout=limit)
        except (OSError, subprocess.TimeoutExpired):
            return False
    return not os.path.lexists(real)


def _finish_removal(root, real, manifest):
    """Complete a removal that was cut off partway. `removing_at` is written
    only after every check passed, and a half-deleted tree reports nothing but
    deletions, so there is nothing left here to re-check."""
    if not _delete_tree(real):
        _mark_removing(real, manifest)
        raise WorktreeError('remove_incomplete',
                            f'could not finish deleting {real}; cleanup will '
                            f'try again', path=real)
    if root:
        _git(['worktree', 'prune'], root, check=False)
    _forget_status(real)
    return {'removed': True, 'already': False, 'path': real,
            'branch': manifest.get('branch') or '', 'branch_kept': True,
            'resumed': True}


def _refuse_if_resume_is_unsafe(manifest, real, *, mine, is_owner_live,
                                occupied_by):
    """`ensure` is about to delete what is left of `real`. The same holds that
    stop `_remove_locked` stop this: `removing_at` says a delete began, not
    that nobody has reserved or entered the folder since. `mine` are the tasks
    this call is starting or replacing."""
    if manifest.get('publication'):
        raise WorktreeError('busy', 'This worktree is being published; retry after publishing finishes.', path=real)
    owner = manifest.get('task_id') or ''
    tenant = occupied_by(real) if occupied_by is not None else ''
    if owner and owner not in mine and is_owner_live is not None and is_owner_live(owner):
        holder = owner
    else:
        holder = tenant if tenant not in mine else ''
    if holder:
        raise WorktreeError('busy', f'task {holder} is working in this worktree; stop it first',
                            owner_task_id=holder, path=real)


def _restore_own_files(real, saved):
    for name, data in saved.items():
        try:
            with open(os.path.join(real, name), 'wb') as f:
                f.write(data)
        except OSError:
            pass


def _mark_removing(real, manifest):
    """Put the manifest back on a half-deleted worktree and say so — without
    it nothing in this workspace can see the folder again (#853)."""
    if not os.path.isdir(real):
        return
    try:
        _write_json(os.path.join(real, MANIFEST),
                    dict(manifest, removing_at=time.time()))
    except OSError:
        pass


def _is_leftover_slot(wt_root, real):
    """Whether `real` sits exactly where a worktree would: `<root>/<key>/<name>`.
    Keeps a forced removal off the key directory and anything inside a tree."""
    parts = os.path.relpath(real, _real(wt_root)).split(os.sep)
    return (len(parts) == 2 and not any(p.startswith('.') for p in parts)
            and os.path.isdir(real))


def _remove_leftover_locked(wt_root, real, *, force, occupied_by=None):
    """Delete a folder with no manifest. Only ever by an explicit `force`:
    nothing records what such a folder holds, so no check can vouch for it."""
    if not force or not _is_leftover_slot(wt_root, real):
        raise WorktreeError('not_worktree', f'{real} is not a managed worktree')
    tenant = occupied_by(real) if occupied_by is not None else ''
    if tenant:
        raise WorktreeError('live', f'task {tenant} is working in this folder; '
                                    f'stop it first', owner_task_id=tenant)
    if not _delete_tree(real):
        raise WorktreeError('remove_incomplete',
                            f'could not finish deleting {real}', path=real)
    root = ''
    try:
        with open(os.path.join(os.path.dirname(real), REPO_MARKER),
                  encoding='utf-8') as f:
            root = f.read().strip()
    except OSError:
        pass
    if root and os.path.isdir(root):
        _git(['worktree', 'prune'], root, check=False)
    _forget_status(real)
    return {'removed': True, 'already': False, 'path': real, 'branch': '',
            'branch_kept': True, 'leftover': True}


def list_leftovers(wt_root=None, *, min_age_s=0, now=None):
    """Folders in worktree slots with no readable manifest: a removal killed
    partway, or one made by hand (#853). `list_all` cannot see them, so they
    hold disk space that no count, cleanup pass or Remove button knows about.

    `min_age_s` hides a worktree still being created: `ensure` writes the
    manifest only after `git worktree add` returns. Pure file reads."""
    wt_root = wt_root or default_root()
    now = time.time() if now is None else now
    out = []
    try:
        keys = sorted(os.listdir(wt_root))
    except OSError:
        return out
    for key in keys:
        d = os.path.join(wt_root, key)
        if key.startswith('.') or os.path.islink(d) or not os.path.isdir(d):
            continue
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for name in names:
            p = os.path.join(d, name)
            if (name.startswith('.') or os.path.islink(p)
                    or not os.path.isdir(p) or read_manifest(p) is not None):
                continue
            try:
                mtime = os.stat(p).st_mtime
            except OSError:
                continue
            if now - mtime < min_age_s:
                continue
            out.append({'repo_key': key, 'slug': name, 'path': _real(p),
                        'has_git': os.path.exists(os.path.join(p, '.git')),
                        'modified_at': mtime})
    return out


def _count_unpushed(root, rev, *, unknown):
    """Commits reachable from `rev` that no remote-tracking ref contains, or
    `unknown` when git cannot say."""
    proc = _git(['rev-list', '--count', rev, '--not', '--remotes'], root,
                check=False)
    if proc.returncode != 0:
        return unknown
    try:
        return int((proc.stdout or '').strip())
    except ValueError:
        return unknown


def unique_unpushed(root, branch):
    """Commits on `branch` that no remote-tracking ref contains. A repository
    with no remotes counts every commit — conservative on purpose: the sweep
    must never mistake "nowhere to push" for "already pushed"."""
    return _count_unpushed(root, f'refs/heads/{branch}', unknown=0)


def head_unpushed(root, head_sha):
    """Commits reachable from what a worktree has CHECKED OUT that no remote
    has. The recorded branch is not enough: a commit on a detached HEAD is on
    no ref at all, so removing the worktree would orphan it (#853). Fails
    closed — an answer we could not get must not read as "already pushed"."""
    return _count_unpushed(root, head_sha, unknown=1) if head_sha else 1



def unsaved_work(path):
    """Why stopping the agent that works in `path` could strand its work, or
    '' when there is nothing git could lose (#928).

    'dirty' — uncommitted or untracked changes; 'unpushed' — the checked-out
    commit, or one behind it, is on no remote (a repository with no remotes
    counts, as in the sweep); 'unknown' — git could not say. A folder outside
    any repository, or one that no longer exists, has nothing to lose. Fails
    closed: every answer git could not give is a reason to keep the agent.
    """
    if not path or not os.path.isdir(path):
        return ''
    try:
        top = _git(['rev-parse', '--show-toplevel'], path, check=False)
        if top.returncode != 0:
            return '' if 'not a git repository' in (top.stderr or '') else 'unknown'
        root = (top.stdout or '').strip() or path
        st = _git(['status', '--porcelain', '--untracked-files=normal'], path,
                  check=False)
        if st.returncode != 0:
            return 'unknown'
        if (st.stdout or '').strip():
            return 'dirty'
        head = _git(['rev-parse', '--verify', '-q', 'HEAD'], path, check=False)
        sha = (head.stdout or '').strip() if head.returncode == 0 else ''
        if sha and head_unpushed(root, sha) > 0:
            return 'unpushed'
    except WorktreeError:
        return 'unknown'
    return ''

# Ignored files that exist nowhere else and cannot be regenerated. Matched on
# the file's own name; the `.example`-style variants hold no secrets.
_ENV_STYLE_NAME = re.compile(
    r'^(?:\.env(?!\.(?:example|sample|template|dist|defaults)$)(?:\..+)?'
    r'|\.envrc|\.netrc|\.npmrc|\.pypirc'
    r'|.+\.(?:pem|key|p12|pfx)'
    r'|credentials(?:\.json)?|secrets?\.(?:json|ya?ml|toml))$', re.I)


def env_style_ignored(path):
    """Ignored files in worktree `path` that look like hand-placed secrets.
    Git cannot rebuild these from the branch, unlike `node_modules`, so the
    sweep must not delete them (#853). A directory entry is skipped: a Python
    virtualenv is commonly called `.env`."""
    raw = _git(['status', '--porcelain=v1', '-z', '--ignored=matching',
                '--untracked-files=normal', '--no-renames'], path).stdout or ''
    return [rec[3:] for rec in raw.split('\0')
            if rec[:2] == '!!' and not rec.endswith('/')
            and _ENV_STYLE_NAME.match(os.path.basename(rec[3:]))]


#: tmux session prefixes a task runs under: Builds as `kube-coder-<id>`,
#: orchestrator sub-agents as `claude-<id>`.
SESSION_PREFIXES = ('kube-coder-', 'claude-')


def session_task_id(name):
    """The task id a tmux session belongs to, or '' for a session that is not
    a task (the user's own shell, ttyd, the hypervisor)."""
    for prefix in SESSION_PREFIXES:
        if name.startswith(prefix):
            tid = name[len(prefix):]
            return tid if re.fullmatch(r'[A-Za-z0-9_-]+', tid) else ''
    return ''


def live_task_dirs(sessions, meta_of):
    """`{real directory: task_id}` — where every live task is working.

    The piece a worktree's manifest cannot answer (#791). A task launched with
    `workdir=<an existing worktree>` — the `kc-issue` script mode, a hand-made
    worktree from the shell skill, a send-back into a folder someone else
    created — never writes itself into that manifest, so `task_id` stays empty
    and the worktree reads as nobody's. It is still being worked in.
    """
    out = {}
    for name in sessions:
        tid = session_task_id(name)
        if not tid:
            continue
        meta = meta_of(tid) or {}
        for d in (meta.get('workdir') or '',
                  (meta.get('worktree') or {}).get('path') or ''):
            if isinstance(d, str) and d:
                out.setdefault(_real(d), tid)
    return out


def occupancy(sessions, meta_of):
    """An `occupied_by(path) -> task_id` callable for `remove`/`sweep`.

    Answers the question the filesystem cannot: "hasn't produced anything
    yet" and "finished, merged and safe to delete" are the same clean, pushed,
    branchless worktree — only a live task tells them apart (#791).
    """
    dirs = live_task_dirs(sessions, meta_of)

    def occupied_by(path):
        real = _real(path)
        for d, tid in dirs.items():
            if _inside(d, real):       # the task may sit in a SUBDIR of it
                return tid
        return ''
    return occupied_by


def held_by_live(rows, *, is_owner_live=None, occupied_by=None):
    """How many of `rows` (from `list_all`) a live task holds — its owner
    runs, or some task is working in it. These are exactly the worktrees
    removal refuses, so a cap refusal that tells you to go and prune should
    say how many of them pruning cannot touch (#791)."""
    held = 0
    for m in rows:
        owner = m.get('task_id') or ''
        if owner and is_owner_live is not None and is_owner_live(owner):
            held += 1
        elif occupied_by is not None and occupied_by(m['path']):
            held += 1
    return held


def _held_phrase(held):
    """The '; N owned by running tasks' tail of a cap refusal, or ''."""
    if not held:
        return ''
    return (f'; {held} owned by a running task and not removable' if held == 1
            else f'; {held} owned by running tasks and not removable')


def _remove_locked(wt_root, path, *, force, is_owner_live=None, allow_owner='',
                   occupied_by=None):
    real = _real(path)
    if not _inside(real, wt_root) or real == _real(wt_root) or os.path.islink(path):
        raise WorktreeError('not_worktree', f'{path} is not a managed worktree')
    manifest = read_manifest(real)
    if manifest is None:
        if not os.path.exists(real):
            return {'removed': False, 'already': True, 'path': real}
        return _remove_leftover_locked(wt_root, real, force=force,
                                       occupied_by=occupied_by)
    # Ahead of the `removing_at` resume below: a reservation outranks finishing
    # a delete, and `force` does not override it.
    if manifest.get('publication'):
        raise WorktreeError('busy', 'This worktree is reserved by a publishing operation.')
    owner = manifest.get('task_id') or ''
    if (owner and owner != allow_owner and is_owner_live is not None
            and is_owner_live(owner)):
        raise WorktreeError('live',
                            f'Build {owner} is still running in this worktree; '
                            f'stop it first', owner_task_id=owner)
    tenant = occupied_by(real) if occupied_by is not None else ''
    if tenant and tenant != allow_owner:
        raise WorktreeError('live',
                            f'task {tenant} is working in this worktree '
                            f'(launched into it, so the manifest does not '
                            f'name it); stop it first', owner_task_id=tenant)
    root = manifest.get('source_root') or ''
    branch = manifest.get('branch') or ''
    repo_ok = bool(root) and os.path.isdir(root) and _git(
        ['rev-parse', '--git-dir'], root, check=False).returncode == 0
    if manifest.get('removing_at'):
        return _finish_removal(root if repo_ok else '', real, manifest)
    if not repo_ok:
        if not force:
            raise WorktreeError('repo_missing',
                                f'the repository {root or "?"} for this '
                                f'worktree is gone; remove with force to '
                                f'delete the folder')
        shutil.rmtree(real, ignore_errors=True)
        _forget_status(real)
        return {'removed': True, 'already': False, 'path': real,
                'branch': branch, 'branch_kept': True, 'repo_missing': True}

    dirty_n = untracked_n = 0
    if not force:
        porcelain = _porcelain(real)
        dirty_n = sum(1 for xy in porcelain.values() if xy != '??')
        untracked_n = sum(1 for xy in porcelain.values() if xy == '??')
        if dirty_n or untracked_n:
            raise WorktreeError(
                'dirty',
                f'this worktree has {dirty_n} uncommitted and {untracked_n} '
                f'untracked file(s); commit them, or remove with force to '
                f'discard them', dirty=dirty_n, untracked=untracked_n)

    saved = {}
    for name in OWN_FILES:
        p = os.path.join(real, name)
        try:
            with open(p, 'rb') as f:
                saved[name] = f.read()
            os.unlink(p)
        except OSError:
            pass
    args = ['worktree', 'remove'] + (['--force'] if force else []) + [real]
    limit = git_remove_timeout()
    try:
        proc = _git(args, root, check=False, timeout=limit)
        if proc.returncode != 0 and not force and 'submodule' in (proc.stderr or '').lower():
            # git refuses a worktree with initialised submodules without --force
            # even when it is clean; our own check above already said it is.
            proc = _git(['worktree', 'remove', '--force', real], root,
                        check=False, timeout=limit)
    except WorktreeError:
        # The delete was killed partway. Without this the folder has no
        # manifest and drops out of every list (#853).
        if os.path.isdir(real):
            _restore_own_files(real, saved)
            _mark_removing(real, manifest)
        raise
    if proc.returncode != 0:
        if os.path.isdir(real):
            _restore_own_files(real, saved)
            # Git's refusals happen before it deletes anything; this one means
            # it got partway, so a later pass has to finish rather than judge
            # a tree that now reports every missing file as a change.
            if 'failed to delete' in (proc.stderr or ''):
                _mark_removing(real, manifest)
        raise WorktreeError('git_failed',
                            f'git worktree remove failed: '
                            f'{(proc.stderr or "").strip()[:400]}')
    _git(['worktree', 'prune'], root, check=False)
    _forget_status(real)
    return {'removed': True, 'already': False, 'path': real, 'branch': branch,
            'branch_kept': True,
            'delete_branch_command': (f'git -C {shlex.quote(root)} branch -D '
                                      f'{shlex.quote(branch)}') if branch else ''}


def remove(path, *, wt_root=None, force=False, is_owner_live=None,
           allow_owner='', occupied_by=None, timeout=None):
    """Remove worktree `path`. Refuses while its owner runs or while any live
    task works in it (even with `force` — pulling the directory out from under
    a live agent is not a cleanup), and refuses a dirty tree unless `force`.
    Never deletes the branch: the commits on it are the reason the worktree
    existed.

    `occupied_by` is how the caller supplies task liveness (`occupancy()`);
    without it only the manifest's owner is protected, which a task launched
    with `workdir=<worktree>` never is (#791).
    """
    wt_root = wt_root or default_root()
    with locked(wt_root, timeout):
        return _remove_locked(wt_root, path, force=force,
                              is_owner_live=is_owner_live,
                              allow_owner=allow_owner,
                              occupied_by=occupied_by)


# ── sweep ─────────────────────────────────────────────────────────────────

TERMINAL_STATUSES = task_status.TERMINAL_STATUSES


def _owners(m):
    """Every task that ever ran in a worktree — the ones whose task.json
    should learn that it is gone."""
    ids = [m.get('task_id') or ''] + list(m.get('history') or [])
    return {'task_id': m.get('task_id') or '',
            'task_ids': [t for t in dict.fromkeys(ids) if t]}


def _dirty_file_names(path, st):
    names = [f['path'] for f in st.get('files') or [] if f.get('uncommitted')]
    if not names and (st.get('dirty') or st.get('untracked')):
        try:
            names = sorted(_porcelain(path).keys())
        except WorktreeError:
            names = []
    return names


def is_branch_merged(root, branch, *, base_ref=''):
    """Whether `branch` is already integrated into its target branch.

    Checks `merge-base --is-ancestor`, `git cherry` (rebased/cherry-picked
    patches), and `git merge-tree --write-tree` (squash merges). Fails closed.
    """
    empty = {'merged': False, 'target': '', 'method': ''}
    if not root or not branch or not os.path.isdir(root):
        return empty
    candidates = []
    if base_ref and _is_named_ref(base_ref):
        candidates.append(base_ref)
    candidates.extend(['origin/main', 'origin/master', 'main', 'master'])
    target = ''
    for ref in candidates:
        if ref == branch:
            continue
        probe = _git(['rev-parse', '--verify', '-q', '--end-of-options',
                      f'{ref}^{{commit}}'], root, check=False)
        if probe.returncode == 0:
            target = ref
            break
    if not target:
        return empty
    try:
        anc = _git(['merge-base', '--is-ancestor', branch, target],
                   root, check=False)
        if anc.returncode == 0:
            return {'merged': True, 'target': target, 'method': 'ancestor'}
        cherry = _git(['cherry', target, branch], root, check=False)
        if cherry.returncode == 0:
            lines = [ln for ln in (cherry.stdout or '').splitlines() if ln.strip()]
            if lines and all(ln.startswith('- ') for ln in lines):
                return {'merged': True, 'target': target, 'method': 'cherry'}
        mt = _git(['merge-tree', '--write-tree', target, branch],
                  root, check=False)
        if mt.returncode == 0 and mt.stdout:
            merged_tree = mt.stdout.splitlines()[0].strip()
            tgt_tree = _git(['rev-parse', '--verify', '-q', f'{target}^{{tree}}'],
                            root, check=False)
            if tgt_tree.returncode == 0 and merged_tree == (tgt_tree.stdout or '').strip():
                return {'merged': True, 'target': target, 'method': 'merge-tree'}
    except WorktreeError:
        return empty
    return {'merged': False, 'target': target, 'method': ''}


def _sweep_locked(wt_root, *, is_owner_live, owner_meta, now, gc_days, grace_s,
                  dry_run=False, pristine_only=False,
                  delete_pristine_branches=True, occupied_by=None):
    removed, kept = [], []
    roots = set()

    def keep(m, reason, **extra):
        entry = {'path': m['path'], 'slug': m.get('slug'),
                 'repo_key': m.get('repo_key'), 'reason': reason}
        if extra:
            entry.update(extra)
        kept.append(entry)

    for m in list_all(wt_root):
        if m.get('publication'):
            keep(m, 'publishing')
            continue
        age = now - (m.get('created_at') or 0)
        owner = m.get('task_id') or ''
        if age < grace_s:
            keep(m, 'recent')
            continue
        if owner and is_owner_live(owner):
            keep(m, 'live')
            continue
        # An unowned manifest is not an unused worktree: a task launched with
        # `workdir=<worktree>` works in one it does not own (#791).
        if occupied_by is not None and occupied_by(m['path']):
            keep(m, 'live')
            continue
        if m.get('removing_at'):
            if not dry_run:
                try:
                    _remove_locked(wt_root, m['path'], force=False,
                                   is_owner_live=is_owner_live,
                                   occupied_by=occupied_by)
                except WorktreeError as e:
                    keep(m, e.code)
                    continue
            removed.append(dict(_owners(m), path=m['path'], slug=m.get('slug'),
                                repo_key=m.get('repo_key'), reason='resumed',
                                branch_deleted=False))
            continue
        finished = m.get('created_at') or 0
        if owner:
            meta = owner_meta(owner)
            if meta is not None:
                if meta.get('status') not in TERMINAL_STATUSES:
                    keep(m, 'not_terminal')
                    continue
                finished = (meta.get('finished_at') or meta.get('killed_at')
                            or meta.get('created_at') or finished)
        root = m.get('source_root') or ''
        if not root or not os.path.isdir(root):
            keep(m, 'repo_missing')
            continue
        try:
            st = status(m['path'], base_sha=m.get('base_sha') or '',
                        use_cache=False)
        except WorktreeError as e:
            keep(m, 'git_timeout' if e.code == 'git_timeout' else 'error')
            continue
        if st['dirty'] or st['untracked']:
            dirty_files = _dirty_file_names(m['path'], st)
            keep(m, 'dirty', dirty_files=dirty_files[:10],
                 dirty_count=len(dirty_files))
            continue
        try:
            if env_style_ignored(m['path']):
                keep(m, 'ignored_secrets')
                continue
        except WorktreeError as e:
            keep(m, 'git_timeout' if e.code == 'git_timeout' else 'error')
            continue
        branch = m.get('branch') or ''
        base = m.get('base_sha') or ''
        tip = _git(['rev-parse', '--verify', '-q', f'refs/heads/{branch}'],
                   root, check=False)
        tip_sha = (tip.stdout or '').strip() if tip.returncode == 0 else ''
        pristine = bool(base) and st['head_sha'] == base and tip_sha in ('', base)
        old = now - finished >= gc_days * 86400
        if pristine and (owner or old):
            if not dry_run:
                try:
                    _remove_locked(wt_root, m['path'], force=False,
                                   is_owner_live=is_owner_live,
                                   occupied_by=occupied_by)
                except WorktreeError as e:
                    keep(m, e.code)
                    continue
                branch_deleted = False
                if (delete_pristine_branches and m.get('branch_created')
                        and tip_sha == base):
                    branch_deleted = _cas_delete_branch(root, branch, base)
                roots.add(root)
            else:
                branch_deleted = False
            removed.append(dict(_owners(m), path=m['path'], slug=m.get('slug'),
                                repo_key=m.get('repo_key'), reason='pristine',
                                branch_deleted=branch_deleted))
            continue
        if pristine_only:
            keep(m, 'not_pristine')
            continue
        if not old:
            keep(m, 'recent')
            continue
        if (unique_unpushed(root, branch) > 0
                or head_unpushed(root, st['head_sha']) > 0):
            keep(m, 'unpushed')
            continue
        if not dry_run:
            try:
                _remove_locked(wt_root, m['path'], force=False,
                               is_owner_live=is_owner_live)
            except WorktreeError as e:
                keep(m, e.code)
                continue
            roots.add(root)
        removed.append(dict(_owners(m), path=m['path'], slug=m.get('slug'),
                            repo_key=m.get('repo_key'), reason='pushed',
                            branch_deleted=False))
    for root in roots:
        _git(['worktree', 'prune'], root, check=False)
    return {'removed': removed, 'kept': kept, 'at': now, 'dry_run': dry_run}


def sweep(*, wt_root=None, is_owner_live, owner_meta, now=None, gc_days=7,
          grace_s=600, dry_run=False, pristine_only=False,
          delete_pristine_branches=True, occupied_by=None, timeout=None):
    """Remove worktrees nobody needs. Never removes one that is live, recent,
    dirty, holds `.env`-style ignored files, or has a commit no remote has on
    its branch or on whatever is checked out.

    - **pristine** (clean, HEAD and branch still at the base): nothing to
      lose, so it goes as soon as its owner has finished — branch too, if we
      created it (compare-and-swap, so a branch that moved is kept);
    - **pushed** (clean, every commit on some remote, owner finished more than
      `gc_days` ago): the directory goes, the branch stays;
    - **resumed** (a removal that was cut off, see `_mark_removing`): finished;
    - everything else is kept, with a reason Settings can show.

    Worktrees with no owner (made by hand with the shell skill) are only
    removed when pristine AND older than `gc_days` — and never while a live
    task is working in one (`occupied_by`, #791).
    """
    wt_root = wt_root or default_root()
    with locked(wt_root, timeout):
        return _sweep_locked(
            wt_root, is_owner_live=is_owner_live, owner_meta=owner_meta,
            now=time.time() if now is None else now, gc_days=gc_days,
            grace_s=grace_s, dry_run=dry_run, pristine_only=pristine_only,
            delete_pristine_branches=delete_pristine_branches,
            occupied_by=occupied_by)


def reclaimer(wt_root, *, is_owner_live, owner_meta, grace_s=600, gc_days=7,
              occupied_by=None):
    """A zero-argument callable for `ensure(reclaim=...)`: a pristine-only
    sweep that runs INSIDE the lock `ensure` already holds."""
    def _reclaim():
        return _sweep_locked(wt_root, is_owner_live=is_owner_live,
                             owner_meta=owner_meta, now=time.time(),
                             gc_days=gc_days, grace_s=grace_s,
                             pristine_only=True, occupied_by=occupied_by)
    return _reclaim


def _fmt_idle(seconds):
    s = max(0, int(seconds or 0))
    if s < 60:
        return f'{s}s'
    if s < 3600:
        return f'{s // 60}m'
    h, rem = divmod(s, 3600)
    return f'{h}h {rem // 60}m' if rem >= 60 else f'{h}h'


def suggest_cleanup(*, wt_root=None, is_owner_live, owner_meta, now=None,
                    gc_days=7, grace_s=600, occupied_by=None, idle_since=None,
                    is_session_attached=None, is_board_item=None):
    """Non-blocking dry-run preview of worktrees and idle sessions that are
    safe to clean up with explicit user approval (#853).

    Never acquires the global worktree lock so it cannot stall behind a long
    removal, and never suggests removing active Builds, Board items, attached
    sessions, dirty/untracked trees, `.env`-style ignored files, or unpushed
    commits (including detached HEAD).
    """
    wt_root = wt_root or default_root()
    now = time.time() if now is None else now
    candidates, kept = [], []
    total_bytes = 0

    def keep(m, reason, *, size_bytes=None, **extra):
        entry = {'path': m['path'], 'slug': m.get('slug'),
                 'repo': m.get('repo_key'), 'reason': reason,
                 'size_bytes': size_bytes}
        if extra:
            entry.update(extra)
        kept.append(entry)

    for m in list_all(wt_root):
        size_bytes = dir_size_bytes(m['path'])
        if isinstance(size_bytes, int):
            total_bytes += size_bytes
        if m.get('publication'):
            keep(m, 'publishing', size_bytes=size_bytes)
            continue
        owner = m.get('task_id') or ''
        tenant = occupied_by(m['path']) if occupied_by is not None else ''
        meta = owner_meta(owner) if owner else None
        owner_live = bool(owner and is_owner_live(owner))

        if m.get('removing_at'):
            if owner_live or tenant:
                keep(m, 'live', size_bytes=size_bytes)
                continue
            candidates.append({
                'repo': m.get('repo_key') or '',
                'slug': m.get('slug') or '',
                'path': m['path'],
                'branch': m.get('branch') or '',
                'task_id': owner,
                'owner_name': ((meta or {}).get('name')
                               or ((meta or {}).get('prompt') or '')[:80]),
                'state': 'incomplete',
                'action': 'finish_removal',
                'requires_stop': False,
                'leftover': False,
                'idle_seconds': None,
                'waiting_reason': '',
                'size_bytes': size_bytes,
                'pristine': False,
                'pushed': False,
                'merged': False,
                'merge_method': '',
                'merge_target': '',
                'reasons': ['interrupted removal ready to finish'],
                'what': 'Finish deleting partially removed worktree folder (branch kept)',
            })
            continue

        if tenant and tenant != owner:
            keep(m, 'live', size_bytes=size_bytes)
            continue

        is_live = owner_live or bool(tenant)
        idle_seconds = None
        waiting_reason = ''
        if is_live:
            if meta is None or meta.get('status') != task_status.WAITING:
                keep(m, 'live', size_bytes=size_bytes)
                continue
            if is_board_item is not None and is_board_item(meta):
                keep(m, 'board_item', size_bytes=size_bytes)
                continue
            if is_session_attached is not None and is_session_attached(owner, meta):
                keep(m, 'attached', size_bytes=size_bytes)
                continue
            waiting_reason = meta.get('waiting_reason') or ''
            if idle_since is not None:
                since = idle_since(meta)
                if since:
                    idle_seconds = max(0, int(now - since))
        else:
            if meta is not None and meta.get('status') not in TERMINAL_STATUSES:
                if (is_board_item is not None and is_board_item(meta)
                        and meta.get('status') == task_status.WAITING):
                    keep(m, 'board_item', size_bytes=size_bytes)
                else:
                    keep(m, 'not_terminal', size_bytes=size_bytes)
                continue

        root = m.get('source_root') or ''
        if not root or not os.path.isdir(root):
            keep(m, 'repo_missing', size_bytes=size_bytes)
            continue
        try:
            st = status(m['path'], base_sha=m.get('base_sha') or '',
                        use_cache=True)
        except WorktreeError as e:
            keep(m, 'git_timeout' if e.code == 'git_timeout' else 'error',
                 size_bytes=size_bytes)
            continue
        if st['dirty'] or st['untracked']:
            dirty_files = _dirty_file_names(m['path'], st)
            keep(m, 'dirty', size_bytes=size_bytes,
                 dirty_files=dirty_files[:10], dirty_count=len(dirty_files))
            continue
        try:
            if env_style_ignored(m['path']):
                keep(m, 'ignored_secrets', size_bytes=size_bytes)
                continue
        except WorktreeError as e:
            keep(m, 'git_timeout' if e.code == 'git_timeout' else 'error',
                 size_bytes=size_bytes)
            continue

        branch = m.get('branch') or ''
        base = m.get('base_sha') or ''
        tip = _git(['rev-parse', '--verify', '-q', f'refs/heads/{branch}'],
                   root, check=False)
        tip_sha = (tip.stdout or '').strip() if tip.returncode == 0 else ''
        pristine = bool(base) and st['head_sha'] == base and tip_sha in ('', base)
        unpushed = (unique_unpushed(root, branch) > 0
                    or head_unpushed(root, st['head_sha']) > 0)
        merged_info = (
            {'merged': False, 'target': '', 'method': ''}
            if pristine else is_branch_merged(
                root, branch, base_ref=m.get('base_ref') or ''))

        if not pristine and unpushed and not merged_info['merged']:
            keep(m, 'unpushed', size_bytes=size_bytes)
            continue

        reasons = []
        if is_live:
            reasons.append(
                f'idle for {_fmt_idle(idle_seconds)}'
                if idle_seconds is not None else 'idle (waiting for input)')
        if pristine:
            reasons.append('no changes from base')
        else:
            if merged_info['merged']:
                reasons.append(
                    f"merged into {merged_info['target']} ({merged_info['method']})")
            if not unpushed:
                reasons.append('clean & all commits pushed')

        if is_live:
            what = (f'Stop idle Build session {owner} and delete worktree folder '
                    f'(branch {branch} kept)')
        elif pristine:
            what = f'Delete worktree folder (pristine; branch {branch} may be pruned)'
        else:
            what = f'Delete worktree folder (branch {branch} kept)'

        state = ('idle' if is_live else
                 ('manual' if not owner else
                  ('orphaned' if meta is None else 'finished')))
        candidates.append({
            'repo': m.get('repo_key') or '',
            'slug': m.get('slug') or '',
            'path': m['path'],
            'branch': branch,
            'task_id': owner,
            'owner_name': ((meta or {}).get('name')
                           or ((meta or {}).get('prompt') or '')[:80]),
            'state': state,
            'action': 'stop_and_remove' if is_live else 'remove_worktree',
            'requires_stop': is_live,
            'leftover': False,
            'idle_seconds': idle_seconds,
            'waiting_reason': waiting_reason,
            'size_bytes': size_bytes,
            'pristine': pristine,
            'pushed': not unpushed,
            'merged': merged_info['merged'],
            'merge_method': merged_info['method'],
            'merge_target': merged_info['target'],
            'reasons': reasons,
            'what': what,
        })

    for o in list_leftovers(wt_root, min_age_s=grace_s):
        size_bytes = dir_size_bytes(o['path'])
        if isinstance(size_bytes, int):
            total_bytes += size_bytes
        if occupied_by is not None and occupied_by(o['path']):
            keep({'path': o['path'], 'slug': o['slug'], 'repo_key': o['repo_key']},
                 'live', size_bytes=size_bytes)
            continue
        candidates.append({
            'repo': o['repo_key'],
            'slug': o['slug'],
            'path': o['path'],
            'branch': '',
            'task_id': '',
            'owner_name': '',
            'state': 'leftover',
            'action': 'remove_leftover',
            'requires_stop': False,
            'leftover': True,
            'idle_seconds': None,
            'waiting_reason': '',
            'size_bytes': size_bytes,
            'pristine': False,
            'pushed': False,
            'merged': False,
            'merge_method': '',
            'merge_target': '',
            'reasons': ['leftover folder with no manifest'],
            'what': 'Delete leftover folder (force)',
        })

    candidates.sort(key=lambda c: (-(c.get('size_bytes') or 0),
                                   -(c.get('idle_seconds') or 0),
                                   c.get('slug') or ''))
    reclaimable = sum(c['size_bytes'] for c in candidates
                      if isinstance(c.get('size_bytes'), int))
    return {
        'candidates': candidates,
        'kept': kept,
        'reclaimable_bytes': reclaimable,
        'total_bytes': total_bytes,
        'at': now,
    }


# ── what a Build is told and records (shared by server + orchestrator) ────

def task_meta(info, source_workdir):
    """task.json `worktree` for a Build launched in `info`'s worktree. One
    shape for Builds and sub-agents, so the Changes tab, the task list and
    Settings read them the same way."""
    return {
        'path': info['path'], 'slug': info['slug'], 'branch': info['branch'],
        'port': info.get('port'), 'repo_root': info['repo_root'],
        'repo_key': info.get('repo_key', ''),
        'source_workdir': source_workdir,
        'subdir': info.get('subdir', ''), 'base_ref': info.get('base_ref', ''),
        'base_sha': info.get('base_sha', ''),
        'created': bool(info.get('created')),
        'branch_created': bool(info.get('branch_created')),
        'reused': bool(info.get('reused')),
        'created_at': time.time(), 'removed_at': None, 'stat': None,
    }


def session_env(info):
    """The variables an isolated agent's session starts with."""
    env = {'KC_WT': info['path'], 'KC_WT_BRANCH': info['branch']}
    if info.get('port'):
        env['PORT'] = str(info['port'])
        env['KC_PORT'] = str(info['port'])
    return env


def isolation_note(info):
    """Prepended to an isolated agent's first prompt."""
    port = info.get('port')
    serve = (f' If you run a dev server, bind port {port} (it is in $PORT) '
             f'so it does not collide with other Builds.' if port else '')
    return (
        '[System: This Build runs in an ISOLATED git worktree at '
        f'{info["path"]} on its own branch {info["branch"]}. Commit your '
        'work on this branch. Do not check out or switch to another branch, '
        f'and do not edit the original checkout at {info["repo_root"]}.'
        f'{serve} Files git ignores (node_modules, .venv, .env) are not '
        'copied into a worktree — install or create them here if you need '
        'them.]\n\n')


# ── push helpers ──────────────────────────────────────────────────────────

def push_remote(root):
    """The remote a push should go to: `fork` when there is one (a workspace
    identity usually cannot push to `origin`), else `origin`, else the first."""
    proc = _git(['remote'], root, check=False)
    names = [n.strip() for n in (proc.stdout or '').splitlines() if n.strip()]
    for pref in ('fork', 'origin'):
        if pref in names:
            return pref
    return names[0] if names else None


def push_command(path, branch, remote):
    if not remote or not branch:
        return None
    return (f'git -C {shlex.quote(path)} push -u {shlex.quote(remote)} '
            f'{shlex.quote(branch)}')


# ── default owner probes (CLI / orchestrator) ─────────────────────────────

def _tasks_dir():
    home = os.environ.get('KC_WORKSPACE_HOME') or DEFAULT_HOME
    return os.path.join(home, '.claude-tasks')


def default_owner_meta(task_id):
    if not task_id or not re.match(r'^[A-Za-z0-9_-]+$', task_id):
        return None
    return _read_json(os.path.join(_tasks_dir(), task_id, 'task.json'))


def live_sessions():
    """Every tmux session name, in ONE call — the occupancy map asks about
    all of them at once."""
    try:
        proc = _RUN(['tmux', 'list-sessions', '-F', '#{session_name}'],
                    capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return set()
    if proc.returncode != 0:
        return set()
    return set((proc.stdout or '').split())


def default_occupancy():
    """`occupancy()` over this workspace's tasks — what the CLI and the shell
    skill pass to `remove`/`sweep` so they refuse a worktree someone is
    working in (#791)."""
    return occupancy(live_sessions(), default_owner_meta)


def default_is_owner_live(task_id):
    """A task is live while its tmux session exists. Builds run as
    `kube-coder-<id>`, orchestrator sub-agents as `claude-<id>`."""
    if not task_id or not re.match(r'^[A-Za-z0-9_-]+$', task_id):
        return False
    meta = default_owner_meta(task_id) or {}
    names = [meta.get('tmux_session')] if meta.get('tmux_session') else []
    names += [f'kube-coder-{task_id}', f'claude-{task_id}']
    for name in names:
        try:
            proc = _RUN(['tmux', 'has-session', '-t', f'={name}'],
                        capture_output=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return False
        if proc.returncode == 0:
            return True
    return False


# ── CLI ───────────────────────────────────────────────────────────────────

def _emit(obj, as_json):
    if as_json:
        print(json.dumps(obj, indent=2, sort_keys=True))


def main(argv=None):
    """`python3 worktrees.py <command> ...` — the shell skill delegates here.

    Exit status: 0 ok, 2 usage, 3 a refusal (message on stderr; with --json the
    refusal is also printed as JSON on stdout).
    """
    import argparse
    p = argparse.ArgumentParser(prog='worktrees.py')
    p.add_argument('--api-version', action='store_true')
    sub = p.add_subparsers(dest='cmd')

    e = sub.add_parser('ensure')
    e.add_argument('--repo', default=os.getcwd())
    e.add_argument('--slug', default='')
    e.add_argument('--base', default='')
    e.add_argument('--task-id', default=os.environ.get('KC_TASK_ID', ''))
    e.add_argument('--created-by', default='cli')
    e.add_argument('--emit-shell', action='store_true')
    e.add_argument('--json', action='store_true')

    s = sub.add_parser('status')
    s.add_argument('--path', default=os.getcwd())
    s.add_argument('--json', action='store_true')

    r = sub.add_parser('remove')
    r.add_argument('--slug', default='')
    r.add_argument('--path', default='')
    r.add_argument('--force', action='store_true')
    r.add_argument('--json', action='store_true')

    ls = sub.add_parser('list')
    ls.add_argument('--repo', default='')
    ls.add_argument('--json', action='store_true')

    sub.add_parser('port')

    sw = sub.add_parser('sweep')
    sw.add_argument('--dry-run', action='store_true')
    sw.add_argument('--gc-days', type=int,
                    default=_int_env('KC_WORKTREE_GC_DAYS', 7, lo=0))
    sw.add_argument('--json', action='store_true')

    args = p.parse_args(argv)
    if args.api_version:
        print(API_VERSION)
        return 0
    wt_root = default_root()
    home = os.environ.get('KC_WORKSPACE_HOME') or DEFAULT_HOME
    as_json = bool(getattr(args, 'json', False))
    try:
        if args.cmd == 'ensure':
            repo = resolve_repo(args.repo, home_root=home, wt_root=wt_root)
            occupied = default_occupancy()
            slug = slugify(args.slug or args.task_id or
                           f'{time.strftime("%H%M%S")}-{os.getpid()}')
            if not slug:
                raise WorktreeError('bad_slug', 'empty slug')
            info = ensure(
                repo, slug, wt_root=wt_root, base_ref=args.base or None,
                task_id=args.task_id, created_by=args.created_by,
                max_worktrees=_int_env('KC_MAX_WORKTREES', 20, lo=1),
                is_owner_live=default_is_owner_live,
                allow_owner=os.environ.get('KC_TASK_ID', ''),
                occupied_by=occupied,
                reclaim=reclaimer(wt_root, is_owner_live=default_is_owner_live,
                                  owner_meta=default_owner_meta,
                                  occupied_by=occupied))
            if args.emit_shell:
                print(f'worktree ready:\n  path    {info["path"]}\n'
                      f'  branch  {info["branch"]}\n  port    {info["port"]}   '
                      f'(preview: /api/app-proxy/{info["port"]}/)\n'
                      f'  cd {shlex.quote(info["cwd"])}', file=sys.stderr)
                print(f'export KC_WT={shlex.quote(info["path"])}')
                print(f'export KC_WT_BRANCH={shlex.quote(info["branch"])}')
                print(f'export PORT={info["port"]} KC_PORT={info["port"]}')
            else:
                _emit(info, True)
        elif args.cmd == 'status':
            m = read_manifest(_real(args.path)) or {}
            _emit(status(args.path, base_sha=m.get('base_sha') or '',
                         base_ref=m.get('base_ref') or ''), True)
        elif args.cmd == 'remove':
            if args.path:
                target = args.path
            else:
                slug = slugify(args.slug)
                root = None
                try:
                    root = resolve_repo(os.getcwd(), home_root=home)['root']
                except WorktreeError:
                    pass
                m = find(wt_root, slug, root) if slug else None
                if m is None:
                    raise WorktreeError('not_worktree',
                                        f'no worktree with slug {args.slug!r}')
                target = m['path']
            out = remove(target, wt_root=wt_root, force=args.force,
                         is_owner_live=default_is_owner_live,
                         occupied_by=default_occupancy(),
                         allow_owner=os.environ.get('KC_TASK_ID', ''))
            if as_json:
                _emit(out, True)
            else:
                print(f'removed {out["path"]}', file=sys.stderr)
                if out.get('branch'):
                    print(f"branch '{out['branch']}' KEPT — delete when done: "
                          f"{out.get('delete_branch_command')}", file=sys.stderr)
        elif args.cmd == 'list':
            items = list_all(wt_root)
            if args.repo:
                root = resolve_repo(args.repo, home_root=home)['root']
                items = [m for m in items
                         if _real(m.get('source_root') or '') == _real(root)]
            if as_json:
                _emit(items, True)
            else:
                for m in items:
                    print(f"  {m.get('slug')}\tport {m.get('port')}\t"
                          f"branch {m.get('branch')}\t{m['path']}")
        elif args.cmd == 'port':
            print(free_port(wt_root))
        elif args.cmd == 'sweep':
            _emit(sweep(wt_root=wt_root, is_owner_live=default_is_owner_live,
                        owner_meta=default_owner_meta, gc_days=args.gc_days,
                        grace_s=_int_env('KC_WORKTREE_GRACE_S', 600, lo=0),
                        occupied_by=default_occupancy(),
                        dry_run=args.dry_run), True)
        else:
            p.print_help(sys.stderr)
            return 2
    except WorktreeError as err:
        print(f'worktree: {err.message}', file=sys.stderr)
        if as_json:
            _emit(err.as_dict(), True)
        return 3
    return 0


if __name__ == '__main__':
    sys.exit(main())
