"""Workspace file browser: list, read, upload, mkdir, rename, delete (#100).

Everything under `/api/files`, rooted at `/home/dev`. The first migrated
domain that spans three verbs, and the one that brings the query-string
wrinkle into the table.

## The query string

`do_GET` strips the query off before routing, so its six read endpoints match
plain paths even though every one of them takes `?path=<rel>`. Every *other*
verb routes on `_strip_route_prefix(self.path)`, which leaves the query
attached — which is why the chain spelled the delete branch
`path.split('?', 1)[0] == '/api/files'`. That is now the route's
`strip_query=True` column (see handlers/routing.py); the three POST routes
take JSON bodies or headers, so they match plain paths like the reads.

## What stays a guard rather than a route

The traversal confinement (`_resolve_under_home_dev`), the public-demo
confidentiality gate (`_public_lookup`) and the dotfile/filename checks
are per-handler guards, not dispatch. They move with the handlers unchanged —
`HOME_DEV` and the size limits stay class attributes on the mixin, so the
suites that pin them to a tempdir (`server.BrowserHandler.HOME_DEV = …`) keep
working: the assignment lands on BrowserHandler and shadows the mixin's value
for every `cls.HOME_DEV` read.

`AUTH_MODE` and `PUBLIC_FILE_ROOT` still live in server.py and are reached
through `handlers.server` so they stay late-bound — the gate has to read
whatever the process (or a test) set, not a value captured at import.

## Errors and logs (list + stat, #940)

A refusal answers `{'error': <text>, 'code': <stable id>}` and logs a
`files_request_refused` event carrying the endpoint, code and path, so a
"Files showed an error" report can be matched to its cause. An unexpected
failure answers the shared `problem()` body: a safe message plus an
`error_id` the dashboard shows, while the real reason and traceback go only
to the log under that same id.
"""

import heapq
import json
import logging
import mimetypes
import os
import re
import sys
import time
import urllib.parse
import zipfile

import handlers
import upload_storage
from handlers.routing import RouteTable
from observability_logging import event, legacy_log, problem



# What a PUBLIC_FILE_ROOT that resolves but can't be used does to the public
# demo; logged at startup, and docs/environment-variables.md says the same.
_UNUSABLE_ROOT_EFFECT = {
    'hidden': 'nothing is served: with AUTH_MODE=none every file read and listing '
              'answers 404, home included, because hidden paths are never public',
    'missing': 'nothing is served: with AUTH_MODE=none home lists nothing and every '
               'other file read and listing answers 404 until the folder exists',
    'not_a_folder': 'with AUTH_MODE=none only that one file can be read; home lists '
                    'just its name and every other read and listing answers 404',
}


def log_public_file_root(setting: str) -> None:
    """The startup line for a set PUBLIC_FILE_ROOT: where public reads are
    confined, or a warning that it doesn't resolve under /home/dev (public
    file access is off rather than widened, #1174), or that it resolves to a
    hidden path, nothing, or a file. server.py calls this next to its
    PUBLIC_DEMO_ACK warning. The requests resolve the root again each time,
    so a folder created after boot is picked up; this only reports boot."""
    try:
        root = FilesRoutes._resolve_under_home_dev(setting)
    except ValueError:
        event('workspace', 'files_public_root_invalid', logging.WARNING,
              public_file_root=setting,
              effect='public file access is disabled: with AUTH_MODE=none every public '
                     'file read and listing answers 503 until PUBLIC_FILE_ROOT names a folder '
                     'under /home/dev')
        return
    if FilesRoutes._path_has_hidden_segment(root):
        problem = 'hidden'
    elif not os.path.exists(root):
        problem = 'missing'
    elif not os.path.isdir(root):
        problem = 'not_a_folder'
    else:
        legacy_log('workspace', f'[server.py] PUBLIC_FILE_ROOT={setting!r} — public file reads '
                   'are confined to this subdir of /home/dev.', file=sys.stderr)
        return
    event('workspace', 'files_public_root_unusable', logging.WARNING,
          public_file_root=setting, problem=problem, effect=_UNUSABLE_ROOT_EFFECT[problem])


class _LaterPathFirst(str):
    """A path that sorts before the paths it would follow: in find's min-heap
    of (mtime, path), an mtime tie drops the later path first, so the kept
    matches are the newest, then the first by path."""

    __slots__ = ()

    def __lt__(self, other):
        return str.__gt__(self, other)

    def __gt__(self, other):
        return str.__lt__(self, other)

class FilesRoutes:
    """BrowserHandler methods backing `ROUTES`, plus their shared guards."""

    # ── File upload + browse (rooted at /home/dev) ─────────────────────
    # We deliberately keep these endpoints scoped to /home/dev with a
    # realpath-based traversal check so a crafted X-Dest-Path can't escape
    # the user's home directory (e.g. via ".." or absolute paths).
    HOME_DEV = '/home/dev'
    MAX_UPLOAD_BYTES = 200 * 1024 * 1024  # 200 MiB
    # Storage bounds (#556): chart values files.uploadQuota / files.minFreeSpace.
    # Class attributes like the limits above, so a suite can pin them.
    UPLOAD_QUOTA_BYTES = upload_storage.parse_size_bytes(
        os.environ.get('UPLOAD_QUOTA'), upload_storage.DEFAULT_QUOTA_BYTES, 'UPLOAD_QUOTA')
    UPLOAD_MIN_FREE_BYTES = upload_storage.parse_size_bytes(
        os.environ.get('UPLOAD_MIN_FREE'), upload_storage.DEFAULT_MIN_FREE_BYTES, 'UPLOAD_MIN_FREE')

    @classmethod
    def _resolve_under_home_dev(cls, rel_path: str) -> str:
        rel = (rel_path or '').strip()
        # Treat leading slashes as relative to /home/dev — users naturally
        # type "/screenshots" or "screenshots" interchangeably.
        rel = rel.lstrip('/')
        abs_path = os.path.realpath(os.path.join(cls.HOME_DEV, rel))
        if abs_path != cls.HOME_DEV and not abs_path.startswith(cls.HOME_DEV + os.sep):
            raise ValueError('path escapes /home/dev')
        return abs_path

    @classmethod
    def _path_has_hidden_segment(cls, abs_path: str) -> bool:
        """True if any path segment of abs_path *below* HOME_DEV starts with a
        dot (e.g. .claude-tasks, .config, .ssh, .git). HOME_DEV itself is never
        counted — only the portion a request can address."""
        try:
            rel = os.path.relpath(abs_path, cls.HOME_DEV)
        except ValueError:
            return True  # different drive / unrelatable → treat as hidden
        if rel in ('', '.'):
            return False
        return any(seg.startswith('.') for seg in rel.split(os.sep)
                   if seg not in ('', '.', '..'))

    def _public_lookup(self, rel: str, endpoint: str):
        """The public demo's view of a `?path=`: the confidentiality gate of
        finding 3. READONLY_MODE protects integrity, not confidentiality, so
        in AUTH_MODE=none (the unauthenticated public demo) a hidden (dot)
        path, and anything outside PUBLIC_FILE_ROOT when one is set, must not
        be readable, listable, or even confirmed to exist. Authed modes are
        untouched: this returns None there and the caller goes on as before.

        In the public demo it returns False after answering — 503 when
        PUBLIC_FILE_ROOT doesn't resolve (#1174), the endpoint's missing-path
        404 for a raw path with a dot segment — or (root, target, visible):
        `target` the resolved path (None when it leaves /home/dev) and
        `visible` whether the public may see it.

        The raw path is judged before it is resolved (review of #1175): a
        segment starting with a dot (`.ssh`, `..`) answers the missing-path
        404 whether or not anything is there, so a hidden symlink can't change
        the answer, and a path that leaves /home/dev is not a 400 here, which
        a missing path would never get. Callers run this before they look at
        the file, and answer a target that isn't visible exactly as they
        answer a missing one."""
        if handlers.server.AUTH_MODE != 'none':
            return None
        try:
            root = self._public_root()
        except ValueError:
            self._send_public_root_invalid(endpoint)
            return False
        if any(seg.startswith('.') and seg != '.' for seg in rel.strip().lstrip('/').split('/')):
            self._send_public_not_found(endpoint, rel)
            return False
        try:
            target = self._resolve_under_home_dev(rel)
        except ValueError:
            return root, None, False
        return root, target, self._public_visible(target, root, rel)

    def _public_read_refused(self, rel: str, endpoint: str) -> bool:
        """The gate for the file reads (raw, download, preview, view): True
        when it has answered and the caller stops. A path the public may not
        see gets the 404 a missing file gets."""
        looked = self._public_lookup(rel, endpoint)
        if looked is None:
            return False
        if looked and not looked[2]:
            self._send_public_not_found(endpoint, rel)
        return not (looked and looked[2])

    def _public_visible(self, real: str, public_root: str, rel: str) -> bool:
        """Whether the public may see resolved path `real`, asked for as
        `rel`: inside the root with no hidden segment, or a folder above the
        root reached by name, not through a link."""
        if self._public_allows(real, public_root):
            return True
        named = os.path.normpath(os.path.join(self.HOME_DEV, rel.strip().lstrip('/')))
        return real == named and self._public_step_toward(real, public_root) is not None

    def _send_public_not_found(self, endpoint: str, rel: str) -> None:
        """The 404 a missing path gets from `endpoint`, byte for byte."""
        event('workspace', 'files_request_refused', logging.INFO, endpoint=endpoint,
              status=404, code='public_read_refused', path=rel)
        if endpoint == 'list':
            self.send_json({'error': 'not a directory', 'code': 'not_a_directory'}, 404)
        else:
            self.send_json({'error': 'not a file'}, 404)

    @classmethod
    def _public_root(cls) -> str:
        """Where public reads are confined: PUBLIC_FILE_ROOT resolved under
        HOME_DEV, or HOME_DEV itself when it is empty. Raises ValueError when
        it is set but resolves outside HOME_DEV (`../srv`, or a symlink out).
        The one place the reads, the listing and find resolve the root, so
        they can't disagree about it. Resolved per request (one realpath), so
        a root folder created after boot counts."""
        setting = handlers.server.PUBLIC_FILE_ROOT
        if not setting:
            return cls.HOME_DEV
        return cls._resolve_under_home_dev(setting)

    def _public_allows(self, real: str, public_root: str) -> bool:
        """The public read rule for a resolved path: inside the public root,
        with no hidden segment."""
        if real != public_root and not real.startswith(public_root + os.sep):
            return False
        return not self._path_has_hidden_segment(real)

    def _send_public_root_invalid(self, endpoint: str) -> None:
        """Refuse a public read because PUBLIC_FILE_ROOT doesn't resolve: the
        same fixed answer for every path, and an error naming the setting."""
        event('workspace', 'files_public_root_invalid', logging.ERROR,
              endpoint=endpoint, public_file_root=handlers.server.PUBLIC_FILE_ROOT)
        self.send_json({'error': 'Files are not available.', 'code': 'files_unavailable'}, 503)

    @staticmethod
    def _safe_filename(name: str) -> bool:
        if not name or name in ('.', '..'):
            return False
        if '/' in name or '\\' in name or '\x00' in name:
            return False
        if len(name) > 255:
            return False
        return True

    # ── Shared by list + stat (#940) ───────────────────────────────────

    def _query_rel(self) -> str:
        """The request's `?path=` value, stripped ('' when absent)."""
        qs = urllib.parse.urlparse(self.path).query
        return (urllib.parse.parse_qs(qs).get('path', [''])[0] or '').strip()

    def _rel_of(self, abs_path: str) -> str:
        """abs_path relative to HOME_DEV; '' for HOME_DEV itself."""
        rel = os.path.relpath(abs_path, self.HOME_DEV)
        return '' if rel == '.' else rel

    def _send_files_error(self, status: int, code: str, message: str,
                          endpoint: str, rel: str) -> None:
        """Answer a refusal and log it with the path that caused it. 400 is a
        path that tried to leave /home/dev, so it logs as a warning."""
        level = logging.WARNING if status == 400 else logging.INFO
        event('workspace', 'files_request_refused', level,
              endpoint=endpoint, status=status, code=code, path=rel)
        self.send_json({'error': message, 'code': code}, status)

    def _send_files_failure(self, endpoint: str, rel: str, exc: Exception) -> None:
        """Answer an unexpected failure. The client gets a safe message and an
        error_id; the OS error and traceback go only to the log, under that id."""
        body = problem('workspace', 'internal_error', exc_info=sys.exc_info(),
                       detail=f'files.{endpoint} {rel!r}: {exc}')
        self.send_json(body, 500)

    def _locate(self, target: str):
        """Where the Files page should land for a resolved path under HOME_DEV.

        Returns (kind, folder): ('dir', target), ('file', its parent), or
        ('missing', the nearest existing ancestor folder). Raises
        FileNotFoundError when HOME_DEV itself is gone (nothing to fall back to)."""
        if os.path.isdir(target):
            return 'dir', target
        if os.path.isfile(target):
            return 'file', os.path.dirname(target)
        folder = target
        # target is confined under HOME_DEV, so walking up reaches it; the
        # parent == folder check only stops a walk that somehow hits '/'.
        while folder != self.HOME_DEV:
            parent = os.path.dirname(folder)
            if parent == folder:
                break
            folder = parent
            if os.path.isdir(folder):
                return 'missing', folder
        raise FileNotFoundError(f'workspace home is missing: {self.HOME_DEV}')

    def handle_files_list(self):
        """GET /api/files/list?path=<rel> — one folder's entries, dirs first.

        Dot entries are skipped and counted in `hidden_count`, so the page can
        say why something the agent named isn't in the list (#940); the public
        demo always gets 0.

        In the public demo (#1174) the folder goes through the same rule as the
        reads: inside PUBLIC_FILE_ROOT, no hidden segment, else 404 exactly as
        for a missing folder. Each entry is judged by where it resolves, so a
        link to a hidden or out-of-root target is left out rather than listed
        with its target's size and mtime. A folder above the root (home, when
        the root is `demo`) lists only the folder that leads to the root, so
        the Files page can open at home and walk in."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        rel_dir = self._query_rel()
        looked = self._public_lookup(rel_dir, 'list')
        if looked is False:
            return
        public_root = None
        if looked:
            public_root, target, visible = looked
            if not visible:
                self._send_public_not_found('list', rel_dir)
                return
            step = self._public_step_toward(target, public_root)
            if step is not None:
                self._send_listing(target, [step], None, step=True)
                return
        else:
            try:
                target = self._resolve_under_home_dev(rel_dir)
            except ValueError as e:
                self._send_files_error(400, 'outside_home', str(e), 'list', rel_dir)
                return
        if not os.path.isdir(target):
            self._send_files_error(404, 'not_a_directory', 'not a directory', 'list', rel_dir)
            return
        try:
            names = sorted(os.listdir(target), key=str.lower)
        except OSError as e:
            self._send_files_failure('list', rel_dir, e)
            return
        self._send_listing(target, names, public_root)

    def _public_step_toward(self, folder: str, public_root: str):
        """The one entry a public listing of `folder` may show when `folder`
        is a strict ancestor of the public root: the name of its child on the
        way to the root. None when `folder` is not such an ancestor, or the
        root is hidden (nothing under it is ever served)."""
        if folder == public_root or not public_root.startswith(folder.rstrip(os.sep) + os.sep):
            return None
        if self._path_has_hidden_segment(public_root):
            return None
        return os.path.relpath(public_root, folder).split(os.sep)[0]

    def _send_listing(self, target: str, names, public_root, step=False) -> None:
        """Answer the listing of `target` from `names`. Dot names are skipped
        and counted in hidden_count. With `public_root` set (public demo), an
        entry is also left out when it resolves somewhere the public reads
        wouldn't serve, so its target's size and mtime never show, and
        hidden_count is 0: the public isn't told what it can't see. A `step`
        listing (a folder above the root) is public too, and its one entry
        has size and mtime 0, so it doesn't say when the folder last changed."""
        public = step or public_root is not None
        entries = []
        hidden_count = 0
        for name in names:
            if name.startswith('.'):  # hide dotfiles
                hidden_count += 1
                continue
            full = os.path.join(target, name)
            if public_root is not None and not self._public_target_ok(full, public_root):
                continue
            try:
                st = os.stat(full)
            except OSError:
                continue
            entries.append({
                'name': name,
                'kind': 'dir' if os.path.isdir(full) else 'file',
                'size': 0 if step else st.st_size,
                'mtime': 0 if step else int(st.st_mtime),
            })
        # Surface dirs first so the UI can render a sensible tree.
        entries.sort(key=lambda e: (0 if e['kind'] == 'dir' else 1, e['name'].lower()))
        self.send_json({'path': self._rel_of(target), 'entries': entries,
                        'hidden_count': 0 if public else hidden_count})

    def _public_target_ok(self, full: str, public_root: str) -> bool:
        """Whether the public reads would serve what `full` resolves to: a
        link is judged by its target, and one that leaves /home/dev is not."""
        try:
            real = self._resolve_under_home_dev(os.path.relpath(full, self.HOME_DEV))
        except ValueError:
            return False
        return self._public_allows(real, public_root)

    def handle_file_stat(self):
        """GET /api/files/stat?path=<rel> — where a Files deep link lands (#940).

        Answers {'path', 'kind': 'dir'|'file'|'missing', 'dir'}. `dir` is the
        folder the page opens: the folder itself, a file's parent, or the
        nearest existing ancestor of a path that doesn't exist yet (the agent
        often names a file the user still has to create).

        This lives on the server because listings hide dot-names: from
        /api/files/list alone the client can't tell /home/dev/.env (exists,
        hidden) from a missing file. A missing path is an answer (kind
        'missing'), not a 404. In the public demo, hidden paths and paths
        outside PUBLIC_FILE_ROOT 404 through the same gate as direct reads,
        whether or not they exist, so this reveals nothing the reads don't.
        A folder above the root answers, as the listing shows it (#1174), and
        a path that reaches a private place through a visible link answers as
        though the link weren't there (_send_public_stat_as_missing)."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        rel = self._query_rel()
        looked = self._public_lookup(rel, 'stat')
        if looked is False:
            return
        if looked:
            root, target, visible = looked
            if not visible:
                self._send_public_stat_as_missing(rel, root)
                return
        else:
            try:
                target = self._resolve_under_home_dev(rel)
            except ValueError as e:
                self._send_files_error(400, 'outside_home', str(e), 'stat', rel)
                return
        try:
            kind, folder = self._locate(target)
        except OSError as e:
            self._send_files_failure('stat', rel, e)
            return
        body = {'path': self._rel_of(target), 'kind': kind, 'dir': self._rel_of(folder)}
        event('workspace', 'files_location_resolved', logging.INFO, **body)
        self.send_json(body)

    def _send_public_stat_as_missing(self, rel: str, root: str) -> None:
        """Public stat for a path the public may not see: the answer the same
        path would get if the first link on it that leads somewhere private
        (or out of /home/dev) didn't exist — 'missing' under the nearest
        folder before it, or the 404 a missing path outside the root gets.
        Walks `rel` one name at a time; the raw path has no dot segment."""
        names = [n for n in rel.strip().lstrip('/').split('/') if n not in ('', '.')]
        here = self.HOME_DEV
        pretend = None
        for i, name in enumerate(names):
            step = os.path.join(here, name)
            step_rel = os.path.relpath(step, self.HOME_DEV)
            try:
                real = self._resolve_under_home_dev(step_rel)
            except ValueError:
                real = None
            if real is None or not self._public_visible(real, root, step_rel):
                pretend = os.path.join(step, *names[i + 1:])
                break
            here = real
        if pretend is None or not self._public_allows(pretend, root):
            self._send_public_not_found('stat', rel)
            return
        folder = here
        while folder != self.HOME_DEV and not os.path.isdir(folder):
            folder = os.path.dirname(folder)
        body = {'path': self._rel_of(pretend), 'kind': 'missing', 'dir': self._rel_of(folder)}
        event('workspace', 'files_location_resolved', logging.INFO, **body)
        self.send_json(body)

    # ── Find by name (chat file links) ─────────────────────────────────
    # Folders a name search never enters: dependency trees and caches that
    # hold thousands of files nobody means when they name one in chat.
    FIND_SKIP_DIRS = frozenset({
        'node_modules', '__pycache__', 'venv', 'site-packages', 'dist-packages',
        'vendor', 'bower_components', 'target', 'Pods', 'DerivedData',
    })
    FIND_MAX_RESULTS = 20
    FIND_MAX_DIRS = 20000
    FIND_MAX_SECONDS = 2.0

    def handle_file_find(self):
        """GET /api/files/find?name=<file name> — where a file of that name is.

        A chat reply often names a file without its folder (`NOTE-v1.md`).
        When the chat's own steps never touched it, the link opens Files with
        this search. Read-only and confined to /home/dev: the walk never
        follows a symlink, never enters a hidden (dot) folder or a dependency
        tree, and stops after FIND_MAX_DIRS folders or FIND_MAX_SECONDS, saying
        so with `truncated`. Hidden folders are never searched and never
        matched, by design: a file inside `.config/` is not found, and neither
        is a folder named `.git` (a hidden *file* is, when asked for by its
        dot-name outside the public demo). The name is matched whole and
        case-insensitively
        against files and folders. The FIND_MAX_RESULTS newest matches come
        back, newest first; `truncated` also says some were dropped or a
        folder could not be read. A root that can't be listed is an error
        (500), not an empty answer:
        {'name', 'matches': [{'path', 'kind', 'size', 'mtime'}], 'truncated'}.
        In the public demo, the walk starts at PUBLIC_FILE_ROOT when one is set,
        and a match is listed only when the reads would serve it: inside that
        root, no hidden segment, a symlink judged by its target. A
        PUBLIC_FILE_ROOT that doesn't resolve fails closed (503), never a
        search of all of /home/dev."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        qs = urllib.parse.urlparse(self.path).query
        name = (urllib.parse.parse_qs(qs).get('name', [''])[0] or '').strip()
        if not self._safe_filename(name):
            self._send_files_error(400, 'bad_name', 'name must be one file name, without a folder',
                                   'find', name)
            return
        root = self.HOME_DEV
        public = handlers.server.AUTH_MODE == 'none'
        if public:
            try:
                root = self._public_root()
            except ValueError:
                # Never widen a public search to all of /home/dev.
                event('workspace', 'files_find_public_root_invalid', logging.ERROR,
                      public_file_root=handlers.server.PUBLIC_FILE_ROOT)
                self.send_json({'error': 'File search is not available.',
                                'code': 'search_unavailable'}, 503)
                return
        if public and name.startswith('.'):
            # Never a match in the public demo, so no walk: the answer can't
            # depend on what is there.
            self.send_json({'name': name, 'matches': [], 'truncated': False})
            return
        # A hidden file is listed only when it was asked for by its dot-name.
        want_hidden = name.startswith('.') and not public
        needle = name.lower()
        try:
            matches, truncated = self._find_named(root, needle, want_hidden,
                                                  public_root=root if public else None)
        except OSError as e:
            self._send_files_failure('find', name, e)
            return
        event('workspace', 'files_find', logging.INFO, file_name=name,
              matches=len(matches), truncated=truncated)
        self.send_json({'name': name, 'matches': matches, 'truncated': truncated})

    def _find_named(self, root: str, needle: str, want_hidden: bool, public_root=None):
        """Walk `root` for entries named `needle` (lowercase). Returns
        (the FIND_MAX_RESULTS newest matches, newest first; truncated).

        The walk goes on past FIND_MAX_RESULTS matches, within the folder and
        time limits, so a newer match found late is not missed: a heap keeps
        the newest, and dropping one sets `truncated`. Raises OSError when
        `root` itself can't be listed; an unreadable subfolder only sets
        `truncated` (and is logged). `public_root` (public demo only) applies the
        read endpoints' rule to each match's resolved target, so a visibly
        named link to a dotfile or out of the public root is not listed."""
        deadline = time.monotonic() + self.FIND_MAX_SECONDS
        newest = []  # min-heap of (mtime, _LaterPathFirst(path), match): the oldest on top
        dirs_seen = 0
        truncated = False
        unreadable = []
        root_error = []

        def on_error(err: OSError) -> None:
            if err.filename == root:
                root_error.append(err)
            else:
                unreadable.append(err.filename)

        for dirpath, dirnames, filenames in os.walk(root, onerror=on_error, followlinks=False):
            dirs_seen += 1
            if dirs_seen > self.FIND_MAX_DIRS or time.monotonic() > deadline:
                truncated = True
                break
            # Prune before descending: no dot folders, no dependency trees.
            dirnames[:] = sorted(d for d in dirnames
                                 if not d.startswith('.') and d not in self.FIND_SKIP_DIRS)
            hits = [(n, 'dir') for n in dirnames if n.lower() == needle]
            hits += [(n, 'file') for n in filenames
                     if n.lower() == needle and (want_hidden or not n.startswith('.'))]
            for n, kind in hits:
                full = os.path.join(dirpath, n)
                try:
                    # A link whose target leaves /home/dev is not a workspace file.
                    real = self._resolve_under_home_dev(os.path.relpath(full, self.HOME_DEV))
                    if public_root is not None and not self._public_allows(real, public_root):
                        continue
                    st = os.stat(full)
                except (ValueError, OSError):
                    continue
                match = {'path': self._rel_of(full), 'kind': kind,
                         'size': st.st_size if kind == 'file' else 0,
                         'mtime': int(st.st_mtime)}
                item = (match['mtime'], _LaterPathFirst(match['path']), match)
                if len(newest) < self.FIND_MAX_RESULTS:
                    heapq.heappush(newest, item)
                else:
                    heapq.heappushpop(newest, item)
                    truncated = True
        if root_error:
            raise root_error[0]
        if unreadable:
            truncated = True
            event('workspace', 'files_find_unreadable', logging.WARNING,
                  folders=len(unreadable), first=self._rel_of(unreadable[0]) if unreadable[0] else '')
        matches = [m for _, _, m in sorted(newest, reverse=True)]
        return matches, truncated

    def handle_file_raw(self):
        """GET /api/files/raw?path=<rel> — stream a workspace MEDIA file.

        Auth-gated + traversal-guarded (reuses _resolve_under_home_dev). Powers
        the Hypervisor chat's image/video rendering: the agent saves a file under
        /home/dev and shows it via show_media(path=...), and the client fetches
        the bytes here.

        SECURITY: restricted to image/* and video/* by content type. The
        dashboard is served from this same origin with no CSP, so serving an
        arbitrary /home/dev HTML/JS file here would be stored XSS — refuse
        anything that isn't media, and send nosniff + inline disposition.
        Supports a single Range request so <video> seeking works.
        """
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        qs = urllib.parse.urlparse(self.path).query
        rel = (urllib.parse.parse_qs(qs).get('path', [''])[0] or '').strip()
        if self._public_read_refused(rel, 'raw'):
            return
        try:
            target = self._resolve_under_home_dev(rel)
        except ValueError as e:
            self.send_json({'error': str(e)}, 400)
            return
        if not os.path.isfile(target):
            self.send_json({'error': 'not a file'}, 404)
            return
        ctype = mimetypes.guess_type(target)[0] or ''
        if not (ctype.startswith('image/') or ctype.startswith('video/')):
            self.send_json(
                {'error': 'only image/* and video/* files can be served here'}, 415)
            return
        try:
            size = os.path.getsize(target)
            start, end = 0, size - 1
            is_range = False
            rng = self.headers.get('Range', '')
            m = re.match(r'^bytes=(\d*)-(\d*)$', rng.strip()) if rng else None
            if m and size > 0:
                s, e = m.group(1), m.group(2)
                if s:
                    start = int(s)
                    end = int(e) if e else size - 1
                elif e:  # suffix range: last N bytes
                    start = max(0, size - int(e))
                    end = size - 1
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header('Content-Range', f'bytes */{size}')
                    self.end_headers()
                    return
                is_range = True
            length = end - start + 1
            with open(target, 'rb') as fh:
                self.send_response(206 if is_range else 200)
                self.send_header('Content-Type', ctype)
                self.send_header('Content-Length', str(length))
                self.send_header('Accept-Ranges', 'bytes')
                if is_range:
                    self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
                self.send_header('Content-Disposition', 'inline')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.send_header('Cache-Control', 'private, max-age=60')
                self.end_headers()
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass  # client went away mid-stream; headers already sent
        except OSError as e:
            try:
                self.send_json({'error': f'read failed: {e}'}, 500)
            except Exception:
                pass

    # Zip-extract guardrails (issue #356): a hostile archive must not be able
    # to fill the disk via a compression bomb (total uncompressed size is
    # checked against MAX_UPLOAD_BYTES BEFORE extracting) or exhaust inodes
    # with millions of tiny members.
    MAX_ZIP_MEMBERS = 10000

    def _extract_zip_upload(self, zip_path: str, dest_dir: str, reservation) -> int:
        """Extract an uploaded .zip into dest_dir. Returns the number of files
        written. Raises ValueError for unsafe or oversized archives,
        UploadCapacityError when the expansion would breach a storage bound
        (#556), and zipfile.BadZipFile for non-zip bytes.

        Zip-slip: member names with an absolute path, a `..` segment, or a
        backslash are rejected outright (the whole upload fails, rather than
        silently skipping — a partial extract would be confusing). Symlink
        members are skipped: zipfile.extract would write them as regular
        files holding the target path, which is never what anyone wants.

        Members land in a staging directory and only move into dest_dir once
        all of them have extracted, so a corrupt member or a full disk leaves
        nothing behind."""
        with zipfile.ZipFile(zip_path) as zf:
            infos = zf.infolist()
            if len(infos) > self.MAX_ZIP_MEMBERS:
                raise ValueError(f'zip has too many entries (max {self.MAX_ZIP_MEMBERS})')
            total = sum(i.file_size for i in infos)
            if total > self.MAX_UPLOAD_BYTES:
                raise ValueError(
                    f'zip expands to {total} bytes (max {self.MAX_UPLOAD_BYTES})')
            real_dest = os.path.realpath(dest_dir)
            for info in infos:
                name = info.filename
                if name.startswith('/') or '\\' in name or '..' in name.split('/'):
                    raise ValueError(f'unsafe path in zip: {name!r}')
                # Belt-and-braces: the resolved target must stay under dest.
                target = os.path.realpath(os.path.join(real_dest, name))
                if target != real_dest and not target.startswith(real_dest + os.sep):
                    raise ValueError(f'unsafe path in zip: {name!r}')
            # After the safety checks: a malicious archive is a 400, not a 507.
            reservation.charge_expansion(total)
            staging = reservation.staging_path(real_dest)
            os.mkdir(staging)
            count = 0
            for info in infos:
                if (info.external_attr >> 16) & 0o170000 == 0o120000:
                    continue  # symlink member
                zf.extract(info, staging)
                if not info.is_dir():
                    count += 1
            reservation.commit(lambda: upload_storage.promote_tree(staging, real_dest))
            return count

    def _drain_request_body(self, length: int) -> None:
        """Read and discard a refused upload's body. nginx treats an upstream
        that hangs up mid-request as a failure and answers 502, which would
        replace the actionable refusal with a generic error. `length` is
        already bounded by MAX_UPLOAD_BYTES at the only call site."""
        try:
            while length > 0:
                chunk = self.rfile.read(min(64 * 1024, length))
                if not chunk:
                    return
                length -= len(chunk)
        except OSError:
            pass  # client went away; there is nobody left to answer

    def _missing_dirs(self, path: str) -> list:
        """The directories makedirs(path) would create, deepest first."""
        missing = []
        while path != self.HOME_DEV and not os.path.isdir(path):
            missing.append(path)
            path = os.path.dirname(path)
        return missing

    def _store_upload(self, reservation, dest_dir, filename, extract, content_length):
        """Stream the body into staging and move it into place. Returns the
        (payload, status) to answer with; the caller owns cleanup."""
        try:
            os.makedirs(dest_dir, exist_ok=True)
        except OSError as e:
            if upload_storage.is_disk_full(e):
                return upload_storage.disk_full_payload(), 507
            return {'error': f'mkdir failed: {e}'}, 500
        final_path = os.path.join(dest_dir, filename)
        # Always staged, never written in place: a partial file must not appear
        # under the name an agent is about to be told to read.
        write_path = reservation.staging_path(dest_dir)
        # Stream to disk in 64 KiB chunks so a 200 MiB upload doesn't have to
        # fully buffer in memory before we touch the filesystem.
        try:
            with open(write_path, 'wb') as fh:
                remaining = content_length
                while remaining > 0:
                    chunk = self.rfile.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    fh.write(chunk)
                    remaining -= len(chunk)
        except OSError as e:
            if upload_storage.is_disk_full(e):
                return upload_storage.disk_full_payload(), 507
            return {'error': f'write failed: {e}'}, 500
        if remaining > 0:
            return {'error': (f'upload interrupted: received '
                              f'{content_length - remaining} of {content_length} bytes')}, 400
        if extract:
            try:
                count = self._extract_zip_upload(write_path, dest_dir, reservation)
            except zipfile.BadZipFile:
                return {'error': 'not a valid zip archive'}, 400
            except upload_storage.UploadCapacityError as e:
                return e.payload, 507
            except ValueError as e:
                return {'error': str(e)}, 400
            except OSError as e:
                if upload_storage.is_disk_full(e):
                    return upload_storage.disk_full_payload(), 507
                return {'error': f'extract failed: {e}'}, 500
            rel_out = os.path.relpath(dest_dir, self.HOME_DEV)
            if rel_out == '.':
                rel_out = ''
            return {
                'ok': True,
                'path': rel_out,
                'absolute_path': dest_dir,
                'extracted': count,
            }, 201
        # Match perms to existing files in the target dir — workspace pods
        # run as a non-root user, so this is mostly a safety net.
        try:
            os.chmod(write_path, 0o644)
        except OSError:
            pass
        try:
            reservation.commit(lambda: os.replace(write_path, final_path))
        except OSError as e:
            return {'error': f'write failed: {e}'}, 500
        return {
            'ok': True,
            'path': os.path.relpath(final_path, self.HOME_DEV),
            'absolute_path': final_path,
            'size': content_length,
        }, 201

    def handle_file_upload(self):
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        # Client URL-encodes both headers because HTTP header values are
        # ISO-8859-1; Unicode filenames (smart quotes, emoji, CJK, accented
        # letters) would otherwise trip fetch() in the browser. Decode here
        # before applying the safe-filename / under-home checks so the
        # validation runs on the actual intended path.
        rel_dir = urllib.parse.unquote((self.headers.get('X-Dest-Path') or '').strip())
        filename = urllib.parse.unquote((self.headers.get('X-Filename') or '').strip())
        # X-Extract: zip → body is a .zip archive; unpack it into X-Dest-Path
        # instead of storing the archive itself (issue #356).
        extract = (self.headers.get('X-Extract') or '').strip().lower() in ('1', 'true', 'zip')
        if not self._safe_filename(filename):
            self.send_json({'error': 'invalid X-Filename header'}, 400)
            return
        if extract and not filename.lower().endswith('.zip'):
            self.send_json({'error': 'X-Extract requires a .zip filename'}, 400)
            return
        try:
            dest_dir = self._resolve_under_home_dev(rel_dir)
        except ValueError as e:
            self.send_json({'error': str(e)}, 400)
            return
        try:
            content_length = int(self.headers.get('Content-Length', 0) or 0)
        except ValueError:
            self.send_json({'error': 'invalid Content-Length'}, 400)
            return
        if content_length <= 0:
            self.send_json({'error': 'empty body'}, 400)
            return
        if content_length > self.MAX_UPLOAD_BYTES:
            self.send_json({'error': f'file too large (max {self.MAX_UPLOAD_BYTES} bytes)'}, 413)
            return
        # 507 Insufficient Storage, not the 413 above: the file is a fine size,
        # there is simply nowhere to put it. Before makedirs, so a refused
        # upload leaves no empty directory behind.
        try:
            reservation = upload_storage.reserve(
                self.HOME_DEV, dest_dir, content_length,
                self.UPLOAD_QUOTA_BYTES, self.UPLOAD_MIN_FREE_BYTES)
        except upload_storage.UploadCapacityError as e:
            self._drain_request_body(content_length)
            self.send_json(e.payload, 507)
            return
        created_dirs = self._missing_dirs(dest_dir)
        payload, status = None, 0
        try:
            payload, status = self._store_upload(
                reservation, dest_dir, filename, extract, content_length)
        finally:
            reservation.release()
            if status != 201:
                # A later refusal (a zip's expansion, say) must not leave the
                # fresh destination behind. rmdir only removes an empty one.
                for path in created_dirs:
                    try:
                        os.rmdir(path)
                    except OSError:
                        break
        self.send_json(payload, status)

    def handle_file_mkdir(self):
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        try:
            content_length = int(self.headers.get('Content-Length', 0) or 0)
            raw = self.rfile.read(content_length).decode('utf-8') if content_length else '{}'
            body = json.loads(raw) if raw else {}
        except (ValueError, json.JSONDecodeError):
            self.send_json({'error': 'invalid JSON body'}, 400)
            return
        rel_dir = (body.get('path') or '').strip()
        if not rel_dir:
            self.send_json({'error': 'path is required'}, 400)
            return
        try:
            target = self._resolve_under_home_dev(rel_dir)
        except ValueError as e:
            self.send_json({'error': str(e)}, 400)
            return
        try:
            os.makedirs(target, exist_ok=True)
        except OSError as e:
            self.send_json({'error': f'mkdir failed: {e}'}, 500)
            return
        rel_out = os.path.relpath(target, self.HOME_DEV)
        if rel_out == '.':
            rel_out = ''
        self.send_json({'ok': True, 'path': rel_out}, 201)

    # Text preview is capped so a multi-gigabyte log can't be slurped into
    # memory (and shipped to the browser) by a single click. Larger files fall
    # back to download.
    PREVIEW_MAX_BYTES = 256 * 1024

    def handle_file_download(self):
        """GET /api/files/download?path=<rel> — stream ANY workspace file as an
        attachment (traversal-guarded via _resolve_under_home_dev).

        SECURITY: unlike /api/files/raw (which serves image/* + video/* inline
        for the Hypervisor chat), this can serve arbitrary bytes — including an
        HTML/JS file that would be stored XSS if rendered on this same (CSP-less)
        origin. We defuse that by ALWAYS sending `Content-Disposition:
        attachment` + `X-Content-Type-Options: nosniff` + a neutral
        application/octet-stream type, so the browser downloads rather than
        renders. Directories can't be downloaded."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        qs = urllib.parse.urlparse(self.path).query
        rel = (urllib.parse.parse_qs(qs).get('path', [''])[0] or '').strip()
        if self._public_read_refused(rel, 'download'):
            return
        try:
            target = self._resolve_under_home_dev(rel)
        except ValueError as e:
            self.send_json({'error': str(e)}, 400)
            return
        if not os.path.isfile(target):
            self.send_json({'error': 'not a file'}, 404)
            return
        name = os.path.basename(target)
        # RFC 6266: ASCII fallback (with quotes/backslashes/control chars
        # stripped) plus a UTF-8 filename* so non-ASCII names survive.
        ascii_name = re.sub(r'[^\x20-\x7e]', '_', name).replace('\\', '_').replace('"', '_')
        star = urllib.parse.quote(name, safe='')
        try:
            size = os.path.getsize(target)
            with open(target, 'rb') as fh:
                self.send_response(200)
                self.send_header('Content-Type', 'application/octet-stream')
                self.send_header('Content-Length', str(size))
                self.send_header(
                    'Content-Disposition',
                    f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{star}",
                )
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.send_header('Cache-Control', 'private, no-store')
                self.end_headers()
                while True:
                    chunk = fh.read(64 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass  # client went away mid-stream; headers already sent
        except OSError as e:
            try:
                self.send_json({'error': f'read failed: {e}'}, 500)
            except Exception:
                pass

    def handle_file_preview(self):
        """GET /api/files/preview?path=<rel> — JSON preview descriptor for the
        Files pane. Text files (size-capped) return their content with a
        truncation marker; images signal the client to render via
        /api/files/raw; everything else (binary / oversized) signals download."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        qs = urllib.parse.urlparse(self.path).query
        rel = (urllib.parse.parse_qs(qs).get('path', [''])[0] or '').strip()
        if self._public_read_refused(rel, 'preview'):
            return
        try:
            target = self._resolve_under_home_dev(rel)
        except ValueError as e:
            self.send_json({'error': str(e)}, 400)
            return
        if not os.path.isfile(target):
            self.send_json({'error': 'not a file'}, 404)
            return
        rel_out = os.path.relpath(target, self.HOME_DEV)
        try:
            size = os.path.getsize(target)
        except OSError as e:
            self.send_json({'error': f'stat failed: {e}'}, 500)
            return
        ctype = mimetypes.guess_type(target)[0] or ''
        if ctype.startswith('image/'):
            self.send_json({'kind': 'image', 'path': rel_out, 'mime': ctype, 'size': size})
            return
        if ctype.startswith('video/'):
            self.send_json({'kind': 'video', 'path': rel_out, 'mime': ctype, 'size': size})
            return
        # Peek only the first PREVIEW_MAX_BYTES: a huge text log still previews
        # (truncated, with a marker), while a huge binary never gets slurped in.
        try:
            with open(target, 'rb') as fh:
                raw = fh.read(self.PREVIEW_MAX_BYTES + 1)
        except OSError as e:
            self.send_json({'error': f'read failed: {e}'}, 500)
            return
        # A NUL byte is the classic "this is binary" tell; also treat anything
        # that isn't valid UTF-8 as binary rather than mangling it.
        if b'\x00' in raw:
            self.send_json({'kind': 'binary', 'path': rel_out, 'mime': ctype, 'size': size,
                            'reason': 'binary'})
            return
        truncated = len(raw) > self.PREVIEW_MAX_BYTES
        body = raw[:self.PREVIEW_MAX_BYTES]
        try:
            text = body.decode('utf-8')
        except UnicodeDecodeError:
            self.send_json({'kind': 'binary', 'path': rel_out, 'mime': ctype, 'size': size,
                            'reason': 'binary'})
            return
        self.send_json({'kind': 'text', 'path': rel_out, 'mime': ctype or 'text/plain',
                        'size': size, 'content': text, 'truncated': truncated})

    # Document types the Hypervisor chat renders in a sandboxed <iframe>/WebView
    # (markdown/text/code are rendered client-side from /api/files/preview, and
    # image/video stream from /api/files/raw, so only these need serving inline).
    VIEW_INLINE_MIME = {
        'application/pdf',
        'text/html', 'application/xhtml+xml',
        'image/svg+xml',
        'text/xml', 'application/xml',
    }

    def handle_file_view(self):
        """GET /api/files/view?path=<rel> — stream a workspace DOCUMENT inline so
        the Hypervisor chat can render it in a sandboxed frame (PDF, HTML, SVG).

        Auth-gated + traversal-guarded (reuses _resolve_under_home_dev), like
        /api/files/raw. Restricted to a small document allowlist (VIEW_INLINE_MIME).

        SECURITY: the dashboard is served from this same origin with no CSP, so
        serving an arbitrary HTML/JS file inline would be stored XSS. We defuse
        that with `Content-Security-Policy: sandbox` (no allow-scripts, no
        allow-same-origin) on every response *except* application/pdf — the
        browser's PDF viewer already isolates any embedded JS, and the sandbox
        directive would break it. Always send nosniff + inline. PDFs support a
        single Range so large-file seeking works.
        """
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        qs = urllib.parse.urlparse(self.path).query
        rel = (urllib.parse.parse_qs(qs).get('path', [''])[0] or '').strip()
        if self._public_read_refused(rel, 'view'):
            return
        try:
            target = self._resolve_under_home_dev(rel)
        except ValueError as e:
            self.send_json({'error': str(e)}, 400)
            return
        if not os.path.isfile(target):
            self.send_json({'error': 'not a file'}, 404)
            return
        ctype = mimetypes.guess_type(target)[0] or ''
        if ctype not in self.VIEW_INLINE_MIME:
            self.send_json(
                {'error': f'{ctype or "this file type"} cannot be viewed inline; '
                          'use /api/files/preview (text) or /api/files/download'}, 415)
            return
        is_pdf = ctype == 'application/pdf'
        try:
            size = os.path.getsize(target)
            start, end = 0, size - 1
            is_range = False
            # Range only matters for the PDF viewer; text/HTML docs are small.
            rng = self.headers.get('Range', '') if is_pdf else ''
            m = re.match(r'^bytes=(\d*)-(\d*)$', rng.strip()) if rng else None
            if m and size > 0:
                s, e = m.group(1), m.group(2)
                if s:
                    start = int(s)
                    end = int(e) if e else size - 1
                elif e:  # suffix range: last N bytes
                    start = max(0, size - int(e))
                    end = size - 1
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header('Content-Range', f'bytes */{size}')
                    self.end_headers()
                    return
                is_range = True
            length = end - start + 1
            with open(target, 'rb') as fh:
                self.send_response(206 if is_range else 200)
                self.send_header('Content-Type', ctype)
                self.send_header('Content-Length', str(length))
                if is_pdf:
                    self.send_header('Accept-Ranges', 'bytes')
                    if is_range:
                        self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
                else:
                    # Neutralize any active content in HTML/SVG/XML: unique origin,
                    # no scripts, no access to the dashboard's cookies/DOM.
                    self.send_header('Content-Security-Policy', 'sandbox')
                self.send_header('Content-Disposition', 'inline')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.send_header('Cache-Control', 'private, max-age=60')
                self.end_headers()
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass  # client went away mid-stream; headers already sent
        except OSError as e:
            try:
                self.send_json({'error': f'read failed: {e}'}, 500)
            except Exception:
                pass

    def handle_file_delete(self):
        """DELETE /api/files?path=<rel> — remove a file or an EMPTY directory
        (traversal-guarded). Refuses to recurse into a non-empty directory so a
        stray click can't wipe a subtree; refuses to delete /home/dev itself."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        qs = urllib.parse.urlparse(self.path).query
        rel = (urllib.parse.parse_qs(qs).get('path', [''])[0] or '').strip()
        try:
            target = self._resolve_under_home_dev(rel)
        except ValueError as e:
            self.send_json({'error': str(e)}, 400)
            return
        if target == self.HOME_DEV:
            self.send_json({'error': 'refusing to delete /home/dev'}, 400)
            return
        # lexists so a dangling/relative symlink can still be removed (a symlink
        # ESCAPING /home/dev is already rejected above: realpath resolved its
        # target and failed the containment check).
        if not os.path.lexists(target):
            self.send_json({'error': 'not found'}, 404)
            return
        try:
            if os.path.isdir(target) and not os.path.islink(target):
                if os.listdir(target):
                    self.send_json({'error': 'directory not empty'}, 409)
                    return
                os.rmdir(target)
            else:
                os.remove(target)
        except OSError as e:
            self.send_json({'error': f'delete failed: {e}'}, 500)
            return
        self.send_json({'ok': True})

    def handle_file_rename(self):
        """POST /api/files/rename {from,to} — move/rename within /home/dev. Both
        endpoints are traversal-guarded; `to` may name a new path but must not
        already exist (no silent overwrite) and its parent must exist."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        try:
            content_length = int(self.headers.get('Content-Length', 0) or 0)
            raw = self.rfile.read(content_length).decode('utf-8') if content_length else '{}'
            body = json.loads(raw) if raw else {}
        except (ValueError, json.JSONDecodeError):
            self.send_json({'error': 'invalid JSON body'}, 400)
            return
        src_rel = (body.get('from') or '').strip()
        dst_rel = (body.get('to') or '').strip()
        if not src_rel or not dst_rel:
            self.send_json({'error': 'both from and to are required'}, 400)
            return
        try:
            src = self._resolve_under_home_dev(src_rel)
            dst = self._resolve_under_home_dev(dst_rel)
        except ValueError as e:
            self.send_json({'error': str(e)}, 400)
            return
        if src == self.HOME_DEV:
            self.send_json({'error': 'refusing to move /home/dev'}, 400)
            return
        if not os.path.lexists(src):
            self.send_json({'error': 'source not found'}, 404)
            return
        if os.path.lexists(dst):
            self.send_json({'error': 'destination already exists'}, 409)
            return
        if not os.path.isdir(os.path.dirname(dst)):
            self.send_json({'error': 'destination directory does not exist'}, 400)
            return
        try:
            os.rename(src, dst)
        except OSError as e:
            self.send_json({'error': f'rename failed: {e}'}, 500)
            return
        rel_out = os.path.relpath(dst, self.HOME_DEV)
        self.send_json({'ok': True, 'path': rel_out})


#: Consulted by do_GET, do_POST and do_DELETE where each verb's branches used
#: to sit. Registration order is match order; no two patterns here overlap, so
#: the order is the chain's and carries no hazard.
ROUTES = RouteTable()

ROUTES.add('GET', '/api/files/list', 'handle_files_list')
# Where a Files deep link lands: dir, file (open its parent) or missing (#940).
ROUTES.add('GET', '/api/files/stat', 'handle_file_stat')
# Where a file of this name is: chat links to a name with no folder.
ROUTES.add('GET', '/api/files/find', 'handle_file_find')
# Stream a workspace media file (Hypervisor image/video rendering).
ROUTES.add('GET', '/api/files/raw', 'handle_file_raw')
# Download any workspace file as an attachment (Files manager).
ROUTES.add('GET', '/api/files/download', 'handle_file_download')
# Inline preview descriptor for the Files pane (text/image/binary).
ROUTES.add('GET', '/api/files/preview', 'handle_file_preview')
# Stream a document inline for the Hypervisor chat's sandboxed viewer
# (PDF/HTML/SVG). Markdown/text render client-side via /preview.
ROUTES.add('GET', '/api/files/view', 'handle_file_view')

# Raw body (X-Dest-Path + X-Filename headers) / JSON bodies — no query string.
ROUTES.add('POST', '/api/files/upload', 'handle_file_upload')
ROUTES.add('POST', '/api/files/mkdir', 'handle_file_mkdir')
ROUTES.add('POST', '/api/files/rename', 'handle_file_rename')

# The one route whose parameter rides the query string on a verb that routes
# on the un-stripped path — see the module docstring.
ROUTES.add('DELETE', '/api/files', 'handle_file_delete', strip_query=True)
