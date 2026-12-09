"""ProjectsManager: the project registry behind the AI CTO, moved out of
server.py.

Cut out unchanged. server.py re-exports it, so `server.ProjectsManager` and
`handlers.server.ProjectsManager` are this same class.

It still reads a few names that live in server.py. Importing server for them
would be a cycle, and in the pod (`python3 server.py`, so `__main__`) it would
execute a second copy of the file. server.py hands them over with `bind()`
instead, just before its `__main__` block; until then each is a placeholder.
`bind()` copies values, so a test that changes one of these must change it on
this module (`projects_manager.MemoryManager = fake`), not on server.
"""
from observability_logging import legacy_log
import os
import sys
import json
import time
import re

from task_manager import ClaudeTaskManager


#: What server.py hands over in bind().
_FROM_SERVER = ('CronManager', 'WebhookManager', 'WorkspaceManager',
                '_mc_git_branch', 'MemoryManager', 'devcontainer',
                '_DEVCONTAINER_AVAILABLE', 'cr')

CronManager = WebhookManager = WorkspaceManager = _mc_git_branch = None
MemoryManager = devcontainer = cr = None
_DEVCONTAINER_AVAILABLE = False


def bind(module):
    """Copy the `_FROM_SERVER` names from server.py's module object."""
    g = globals()
    for name in _FROM_SERVER:
        g[name] = getattr(module, name)


class ProjectsManager:
    """First-class project registry backing the AI CTO (#464).

    A project is a thin JSON record at /home/dev/.claude-projects/<id>.json
    that BINDS existing primitives — task workdirs, memory namespaces, git
    repos, triggers — under one identity. Nothing is duplicated: tasks,
    memories, and triggers keep living in their own stores; the /brief
    endpoint aggregates them on read. Same JSON-per-record, atomic-write
    pattern as WebhookManager; the server stays fully deterministic — no LLM
    here. The CTO chat that consumes this rides the hypervisor (#465).

    Record shape:
        {
          "id": "kube-coder", "name": "kube-coder",
          "workdirs": ["/home/dev/kube-coder"],
          "repo": "imran31415/kube-coder",
          "memory_namespace": "project.kube-coder",
          "status": "active",              # active | paused | archived
          "north_star": "one-line goal",
          # Per-project assistant configuration (#483/#362). '' = inherit the
          # workspace default. New CTO threads and dispatched builds for this
          # project run on these unless the caller passes its own.
          "default_assistant": "claude", "default_model": "opus",
          "default_effort": "xhigh",
          "last_seen_at": <epoch|null>,    # set when viewed in /cto (delta strip)
          "created_at": <epoch>, "updated_at": <epoch>
        }
    """

    PROJECTS_DIR = '/home/dev/.claude-projects'
    # Every project workdir lives under this root (see _normalize). A constant
    # so tests can point the whole registry at a tmpdir.
    HOME_ROOT = '/home/dev'
    # Lowercase slug, starts alphanumeric — used unescaped as a filename, so no
    # dots (path-traversal) and no underscore (keeps _discover unambiguous).
    _ID_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,63}$')
    STATUSES = ('active', 'paused', 'archived')
    _MUTABLE_FIELDS = ('name', 'workdirs', 'repo', 'memory_namespace',
                       'status', 'north_star', 'last_seen_at', 'checks',
                       'default_assistant', 'default_model', 'default_effort')
    # The three fields above, as one tuple — used by _normalize and defaults_for.
    _ASSISTANT_FIELDS = ('default_assistant', 'default_model', 'default_effort')

    # Brief caps — keep the injected digest ~1-2k tokens (#464 note 2).
    _BRIEF_GOALS = 8
    _BRIEF_DECISIONS = 8
    _BRIEF_TASKS = 8
    _BRIEF_MEMORIES = 6
    _BRIEF_FAILURES = 6
    # Known failures true in every project (e.g. an expired token), shown in
    # each brief next to the project's own `project.<id>.failures.*` (#956).
    # Under `user` because that is the one root every scoped read includes.
    _SHARED_FAILURES_NS = 'user.failures'
    _BRIEF_MEMORY_SCAN = 2000   # bound the memory-list scan
    _BRIEF_MARKDOWN_CAP = 6000  # hard char ceiling on the digest (~1.5k tokens)

    # workdir -> (cached_at, main checkout when the workdir is a linked git
    # worktree, '' otherwise). Filled by _attribution_paths; bounded so a
    # long-lived server can't grow it without limit, and TTL'd so a worktree
    # created after a lookup still attributes. Tests clear it between fixtures.
    _WORKTREE_ROOTS = {}
    _WORKTREE_CACHE_MAX = 512
    _WORKTREE_CACHE_TTL = 300   # seconds
    _WORKTREE_MAX_DEPTH = 8     # levels walked up looking for the checkout

    # ── storage primitives (WebhookManager pattern) ──────────────────────

    @staticmethod
    def ensure_dir():
        os.makedirs(ProjectsManager.PROJECTS_DIR, mode=0o700, exist_ok=True)

    @staticmethod
    def _config_path(project_id):
        return os.path.join(ProjectsManager.PROJECTS_DIR, f'{project_id}.json')

    @staticmethod
    def valid_id(project_id):
        return bool(project_id) and bool(ProjectsManager._ID_RE.match(project_id))

    @staticmethod
    def _slugify(text):
        s = re.sub(r'[^a-z0-9-]+', '-', (text or '').strip().lower())
        s = re.sub(r'-{2,}', '-', s).strip('-')
        return s[:64]

    @staticmethod
    def _write(cfg):
        ProjectsManager.ensure_dir()
        path = ProjectsManager._config_path(cfg['id'])
        tmp = path + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(cfg, f, indent=2)
        os.chmod(tmp, 0o600)
        os.rename(tmp, path)

    @staticmethod
    def _load_all():
        ProjectsManager.ensure_dir()
        out = []
        try:
            entries = sorted(os.listdir(ProjectsManager.PROJECTS_DIR))
        except OSError:
            return out
        for name in entries:
            if not name.endswith('.json'):
                continue
            try:
                with open(os.path.join(ProjectsManager.PROJECTS_DIR, name)) as f:
                    out.append(json.load(f))
            except (OSError, json.JSONDecodeError):
                continue
        return out

    @staticmethod
    def get_project(project_id):
        if not ProjectsManager.valid_id(project_id):
            return None
        try:
            with open(ProjectsManager._config_path(project_id)) as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError):
            return None

    @staticmethod
    def defaults_for(project_id):
        """(default_assistant, default_model, default_effort) for a project —
        the per-project assistant configuration from #483/#362.

        All three are '' when the project is unknown, unset, or unreadable, so
        every caller can write `explicit or project_default` and let the
        workspace default win last. Never raises: a registry hiccup must not
        stop a build from launching."""
        empty = ('', '', '')
        if not project_id:
            return empty
        try:
            cfg = ProjectsManager.get_project(project_id)
        except Exception as e:  # pragma: no cover - defensive
            legacy_log('workspace', f'[projects] defaults lookup failed: {e}', file=sys.stderr)
            return empty
        if not cfg:
            return empty
        return tuple(
            (cfg.get(k) or '').strip() if isinstance(cfg.get(k), str) else ''
            for k in ProjectsManager._ASSISTANT_FIELDS)

    @staticmethod
    def delete(project_id):
        if not ProjectsManager.valid_id(project_id):
            return False
        try:
            os.remove(ProjectsManager._config_path(project_id))
            return True
        except OSError:
            return False

    # ── validation / mutation ────────────────────────────────────────────

    @staticmethod
    def _normalize(cfg):
        """Validate + normalize a record in place. Returns an error string or
        None. workdirs are constrained to /home/dev so a project can never bind
        (and later shell git against) an arbitrary path."""
        wds = cfg.get('workdirs') or []
        if not isinstance(wds, list):
            return 'workdirs must be a list of absolute paths'
        clean = []
        for w in wds:
            if not isinstance(w, str):
                return 'workdirs must be strings'
            w = os.path.normpath(w.strip())
            if not w or w == '.':
                continue
            home = ProjectsManager.HOME_ROOT
            if not (w == home or w.startswith(home + os.sep)):
                return f'workdirs must live under {home}'
            if w not in clean:
                clean.append(w)
        cfg['workdirs'] = clean

        status = cfg.get('status', 'active')
        if status not in ProjectsManager.STATUSES:
            return f'status must be one of {ProjectsManager.STATUSES}'
        cfg['status'] = status

        for k in ('name', 'repo', 'memory_namespace', 'north_star',
                  *ProjectsManager._ASSISTANT_FIELDS):
            v = cfg.get(k)
            if v is None:
                continue
            if not isinstance(v, str):
                return f'{k} must be a string'
            cfg[k] = v.strip()

        ls = cfg.get('last_seen_at')
        if ls is not None and not isinstance(ls, (int, float)):
            return 'last_seen_at must be a number'
        if 'checks' in cfg and cfg['checks'] is not None and cr is not None:
            try:
                cfg['checks'] = cr.normalize_checks(cfg['checks'])
            except cr.CheckError as e:
                return e.detail
        return None

    @staticmethod
    def create(data):
        """Create a new project. Returns (cfg, error_str)."""
        project_id = (data.get('id') or '').strip() \
            or ProjectsManager._slugify(data.get('name') or '')
        if not ProjectsManager.valid_id(project_id):
            return None, ('invalid id (1-64 chars, lowercase [a-z0-9-], '
                          'must start alphanumeric)')
        if ProjectsManager.get_project(project_id):
            return None, f'project {project_id!r} already exists'
        now = time.time()
        cfg = {
            'id': project_id,
            'name': (data.get('name') or project_id),
            'workdirs': data.get('workdirs') or [],
            'repo': data.get('repo') or '',
            'memory_namespace': data.get('memory_namespace') or f'project.{project_id}',
            'status': data.get('status', 'active'),
            'north_star': data.get('north_star') or '',
            'default_assistant': data.get('default_assistant') or '',
            'default_model': data.get('default_model') or '',
            'default_effort': data.get('default_effort') or '',
            'checks': data.get('checks') if data.get('checks') is not None else [],
            'last_seen_at': data.get('last_seen_at'),
            'created_at': now,
            'updated_at': now,
        }
        err = ProjectsManager._normalize(cfg)
        if err:
            return None, err
        if not cfg['name']:
            cfg['name'] = project_id
        if not cfg['memory_namespace']:
            cfg['memory_namespace'] = f'project.{project_id}'
        # Auto-derive the repo slug from the first workdir's origin remote.
        if not cfg['repo'] and cfg['workdirs']:
            cfg['repo'] = ProjectsManager._git_remote(cfg['workdirs'][0])
        ProjectsManager._write(cfg)
        return cfg, None

    @staticmethod
    def update(project_id, fields):
        """Partial-merge update of an existing project. Returns (cfg, err);
        (None, 'not found') when the project doesn't exist."""
        cfg = ProjectsManager.get_project(project_id)
        if cfg is None:
            return None, 'not found'
        for k in ProjectsManager._MUTABLE_FIELDS:
            if k in fields:
                cfg[k] = fields[k]
        err = ProjectsManager._normalize(cfg)
        if err:
            return None, err
        cfg['id'] = project_id  # id is immutable
        cfg.setdefault('created_at', time.time())
        cfg['updated_at'] = time.time()
        ProjectsManager._write(cfg)
        return cfg, None

    # ── git helpers (pure file reads — run on list endpoints) ────────────

    @staticmethod
    def _git_common_dir(workdir):
        """Absolute path of the .git dir a workdir reads its config from, ''
        when it isn't a checkout. A linked worktree's `.git` is a *file* whose
        `gitdir:` pointer + `commondir` lead back to the main repo's .git, so
        worktrees resolve to the shared dir. Pure file reads (no subprocess)."""
        if not workdir:
            return ''
        git_path = os.path.join(workdir, '.git')
        if os.path.isdir(git_path):
            return git_path
        if not os.path.isfile(git_path):
            return ''
        try:
            with open(git_path) as f:
                first = f.readline().strip()
        except OSError:
            return ''
        if not first.startswith('gitdir:'):
            return ''
        gitdir = first.split(':', 1)[1].strip()
        if not os.path.isabs(gitdir):
            gitdir = os.path.normpath(os.path.join(workdir, gitdir))
        try:
            with open(os.path.join(gitdir, 'commondir')) as f:
                rel = f.read().strip()
        except OSError:
            return gitdir
        return os.path.normpath(os.path.join(gitdir, rel))

    @staticmethod
    def _git_remote(workdir):
        """owner/repo slug for a workdir's origin remote, '' when none. Reads
        .git/config directly (no subprocess). Resolves a linked-worktree .git
        pointer file to its common dir so worktrees find the shared config."""
        common = ProjectsManager._git_common_dir(workdir)
        if not common:
            return ''
        try:
            with open(os.path.join(common, 'config')) as f:
                cfg_text = f.read()
        except OSError:
            return ''
        m = re.search(r'^\s*url\s*=\s*(\S+)', cfg_text, re.MULTILINE)
        return ProjectsManager._parse_repo_slug(m.group(1)) if m else ''

    @staticmethod
    def _parse_repo_slug(url):
        url = (url or '').strip()
        if url.endswith('.git'):
            url = url[:-4]
        url = url.rstrip('/')
        if '://' in url:
            path = re.sub(r'^[a-zA-Z]+://[^/]+/', '', url)
        elif ':' in url:  # scp-like: git@github.com:owner/repo
            path = url.split(':', 1)[1]
        else:
            path = url
        segs = [s for s in path.split('/') if s]
        return '/'.join(segs[-2:]) if len(segs) >= 2 else ''

    # ── task scan + workdir matching (shared by pulse + brief) ───────────

    @staticmethod
    def _scan_task_metas():
        """Light scan of every task.json (raw fields only — no tmux reconcile,
        so the rail stays cheap; the background TaskReconciler keeps status
        ~10s fresh)."""
        ClaudeTaskManager.ensure_tasks_dir()
        metas = []
        try:
            entries = os.listdir(ClaudeTaskManager.TASKS_DIR)
        except OSError:
            return metas
        for entry in entries:
            meta_path = os.path.join(ClaudeTaskManager.TASKS_DIR, entry, 'task.json')
            if not os.path.isfile(meta_path):
                continue
            try:
                with open(meta_path) as f:
                    metas.append(json.load(f))
            except (OSError, json.JSONDecodeError):
                continue
        return metas

    @staticmethod
    def _attribution_paths(workdir):
        """Every path a workdir may attribute through: itself, plus the main
        checkout when it's a linked git worktree. The kc-issue skill launches
        every task in `/home/dev/.worktrees/<proj>/<branch>`, which no project
        workdir prefixes — resolving it back to `/home/dev/<proj>` is what makes
        those tasks countable at all (#533). Memoized: the mapping is a property
        of the path, and the pulse scan asks tasks×projects times."""
        if not workdir:
            return []
        wd = os.path.normpath(workdir)
        cached = ProjectsManager._WORKTREE_ROOTS.get(wd)
        now = time.time()
        root = cached[1] if (
            cached and now - cached[0] < ProjectsManager._WORKTREE_CACHE_TTL) else None
        if root is None:
            # Walk up to the nearest checkout — a task may run in a subdir of a
            # worktree, not only at its root — then resolve that checkout's
            # shared .git back to the main working copy.
            cur, common = wd, ''
            for _ in range(ProjectsManager._WORKTREE_MAX_DEPTH):
                common = ProjectsManager._git_common_dir(cur)
                if common:
                    break
                parent = os.path.dirname(cur)
                if parent == cur:
                    break
                cur = parent
            root = ''
            if common and os.path.basename(common) == '.git':
                main = os.path.normpath(os.path.dirname(common))
                if main != wd:
                    root = main
            if (wd in ProjectsManager._WORKTREE_ROOTS
                    or len(ProjectsManager._WORKTREE_ROOTS)
                    < ProjectsManager._WORKTREE_CACHE_MAX):
                ProjectsManager._WORKTREE_ROOTS[wd] = (now, root)
        return [wd, root] if root else [wd]

    @staticmethod
    def _task_matches(workdir, project_workdirs):
        """True when a task/trigger workdir is a project workdir, under one, or
        is a linked worktree of one."""
        if not workdir:
            return False
        paths = ProjectsManager._attribution_paths(workdir)
        for pw in project_workdirs or []:
            pw = os.path.normpath(pw)
            for wd in paths:
                if wd == pw or wd.startswith(pw + os.sep):
                    return True
        return False

    @staticmethod
    def _meta_matches(meta, project):
        """True when a task meta belongs to a project. A `project_id` stamped at
        creation attributes on its own (that's how a CTO-dispatched build stays
        with its project no matter where it runs); path matching still applies
        on top, so tasks created before #533 — and tasks merely living inside a
        project's tree — keep attributing too."""
        pid = (meta.get('project_id') or '').strip()
        if pid and pid == project.get('id'):
            return True
        return ProjectsManager._task_matches(
            meta.get('workdir'), project.get('workdirs'))

    @staticmethod
    def project_for_workdir(workdir):
        """Registered project id owning a workdir ('' when none) — what gets
        stamped onto a new task.json so attribution survives the workdir moving
        (a worktree being pruned, a build cd-ing elsewhere). The most specific
        workdir wins, so /home/dev/kube-coder beats a broader /home/dev entry."""
        best, best_len = '', -1
        try:
            projects = ProjectsManager._load_all()
        except Exception:
            return ''
        for p in projects:
            for pw in p.get('workdirs') or []:
                if not ProjectsManager._task_matches(workdir, [pw]):
                    continue
                if len(os.path.normpath(pw)) > best_len:
                    best, best_len = p.get('id') or '', len(os.path.normpath(pw))
        return best

    @staticmethod
    def _pulse_by_project(projects, metas=None):
        """One-pass {id: {running, waiting, last_activity_at}} over all tasks,
        so GET /api/projects never fans out N×/brief for the rail (F5)."""
        if metas is None:
            metas = ProjectsManager._scan_task_metas()
        out = {p['id']: {'running': 0, 'waiting': 0, 'last_activity_at': None}
               for p in projects}
        for meta in metas:
            status = meta.get('status')
            la = meta.get('last_activity_at') or meta.get('created_at')
            for p in projects:
                if not ProjectsManager._meta_matches(meta, p):
                    continue
                pu = out[p['id']]
                if status == 'running':
                    pu['running'] += 1
                elif status == 'waiting-for-input':
                    pu['waiting'] += 1
                if la and (pu['last_activity_at'] is None or la > pu['last_activity_at']):
                    pu['last_activity_at'] = la
        return out

    @staticmethod
    def list_projects():
        """All projects with embedded lightweight pulse counts, most-recently-
        active first."""
        projects = ProjectsManager._load_all()
        pulse = ProjectsManager._pulse_by_project(projects)
        for p in projects:
            p['pulse'] = pulse.get(
                p['id'], {'running': 0, 'waiting': 0, 'last_activity_at': None})
        projects.sort(
            key=lambda p: (p['pulse'].get('last_activity_at') or 0,
                           p.get('updated_at') or 0),
            reverse=True)
        return projects

    # ── discovery / auto-provision (#464 UX addendum) ────────────────────

    @staticmethod
    def _workdir_project_id(workdir):
        """Infer a project id from a task workdir: the dir name directly under
        /home/dev, or the project segment of a .worktrees/<proj>/… path."""
        wd = os.path.normpath(workdir or '')
        home = ProjectsManager.HOME_ROOT
        if not wd.startswith(home + os.sep):
            return ''
        parts = wd[len(home) + 1:].split(os.sep)
        if not parts or not parts[0]:
            return ''
        if parts[0] == '.worktrees' and len(parts) >= 2:
            base = parts[1]
        elif parts[0].startswith('.'):
            return ''  # hidden tooling dir (.claude-tasks, .credentials, …)
        else:
            base = parts[0]
        return ProjectsManager._slugify(base)

    @staticmethod
    def _implied_workdirs(project_id):
        """Existing dirs a project id plausibly names, for backfilling projects
        discovered from a memory namespace alone — those landed with
        `workdirs: []`, which made them structurally uncountable (#533).

        `/home/dev/<id>`, plus the dir a `home-dev-…` path slug came from (the
        memory hook names a namespace after the cwd, so `/home/dev/kube-coder`
        becomes `claude.home-dev-kube-coder`). `/home/dev` itself is never
        implied: a workdir of the whole home dir would swallow every task in the
        workspace, so a bare `home-dev` project stays deliberately
        unattributable."""
        home = ProjectsManager.HOME_ROOT
        out = []
        cands = [os.path.join(home, project_id)]
        prefix = ProjectsManager._slugify(home) + '-'   # '/home/dev' → 'home-dev-'
        if project_id.startswith(prefix):
            cands.append(os.path.join(home, project_id[len(prefix):]))
        for c in cands:
            c = os.path.normpath(c)
            if c != home and c not in out and os.path.isdir(c):
                out.append(c)
        return out

    @staticmethod
    def _discover_memory_namespaces():
        """{project_id: namespace_root} for every project.<x>.* / claude.<x>.*
        namespace seen in memory. project.* wins when both exist for one id."""
        out = {}
        if MemoryManager is None:
            return out
        try:
            rows = MemoryManager.list(limit=ProjectsManager._BRIEF_MEMORY_SCAN)
        except Exception:
            return out
        for r in rows:
            ns = r.get('namespace') or ''
            seg = ns.split('.')
            if seg[0] not in ('project', 'claude') or len(seg) < 2 or not seg[1]:
                continue
            pid = ProjectsManager._slugify(seg[1])
            if not ProjectsManager.valid_id(pid):
                continue
            root = f'{seg[0]}.{seg[1]}'
            # Prefer a project.* root over a claude.* one for the same id.
            if pid not in out or (out[pid].startswith('claude.')
                                  and root.startswith('project.')):
                out[pid] = root
        return out

    @staticmethod
    def discover(auto_provision=True):
        """Union candidate projects from workspace dirs, memory namespaces, and
        task workdirs. When auto_provision, silently register every confident
        candidate (git remote OR an associated task/memory namespace); bare
        marker-file dirs stay 'low' confidence until touched. Returns
        {candidates: [...], registered: [ids]}."""
        existing_ids = {p['id'] for p in ProjectsManager._load_all()}
        candidates = {}

        def _ensure(pid, name):
            c = candidates.get(pid)
            if c is None:
                c = {
                    'id': pid, 'name': name or pid, 'workdirs': [], 'repo': '',
                    'memory_namespace': f'project.{pid}', 'reasons': [],
                    'has_git_remote': False, 'has_task': False,
                    'has_memory': False, 'has_devcontainer': False,
                }
                candidates[pid] = c
            return c

        # 1. Workspace project dirs
        for d in WorkspaceManager.list_dirs():
            if not d.get('is_project'):
                continue
            pid = ProjectsManager._slugify(d['label'])
            if not ProjectsManager.valid_id(pid):
                continue
            c = _ensure(pid, d['label'])
            if d['path'] not in c['workdirs']:
                c['workdirs'].append(d['path'])
            c['reasons'].append('workspace-dir')
            if d.get('has_devcontainer'):
                # A devcontainer.json is a human saying "this is a project" in
                # so many words (#594) — stronger than a marker file, so it
                # counts toward `high` confidence. Its `name`, when set, also
                # beats the bare directory label for a candidate nobody has
                # named yet; a user-chosen name is never overwritten because
                # discover() only ever *creates* records.
                c['has_devcontainer'] = True
                c['reasons'].append('devcontainer')
                dc_name = ProjectsManager._devcontainer_name(d['path'])
                if dc_name and c['name'] == d['label']:
                    c['name'] = dc_name
            if d.get('is_git_repo'):
                remote = ProjectsManager._git_remote(d['path'])
                if remote:
                    c['repo'] = remote
                    c['has_git_remote'] = True
                    c['reasons'].append('git-remote')

        # 2. Memory namespaces project.* / claude.*
        for pid, ns in ProjectsManager._discover_memory_namespaces().items():
            c = _ensure(pid, pid)
            c['memory_namespace'] = ns
            c['has_memory'] = True
            c['reasons'].append('memory-namespace')

        # 3. Task workdirs (attributes worktree tasks to their canonical root)
        home = ProjectsManager.HOME_ROOT
        for meta in ProjectsManager._scan_task_metas():
            pid = ProjectsManager._workdir_project_id(meta.get('workdir'))
            if not pid or not ProjectsManager.valid_id(pid):
                continue
            c = _ensure(pid, pid)
            c['has_task'] = True
            c['reasons'].append('task-workdir')
            canonical = os.path.join(home, pid)
            if os.path.isdir(canonical) and canonical not in c['workdirs']:
                c['workdirs'].append(canonical)

        registered = []
        backfilled = []
        for c in candidates.values():
            # 4. Memory-only candidates have no path yet — imply one from the id
            #    so they aren't born permanently unattributable (#533).
            if not c['workdirs']:
                c['workdirs'] = ProjectsManager._implied_workdirs(c['id'])
                if c['workdirs']:
                    c['reasons'].append('implied-workdir')
            c['confidence'] = 'high' if (
                c['has_git_remote'] or c['has_task'] or c['has_memory']
                or c.get('has_devcontainer')) else 'low'
            c['registered'] = c['id'] in existing_ids
            c['reasons'] = sorted(set(c['reasons']))
            if auto_provision and c['confidence'] == 'high' and not c['registered']:
                cfg, err = ProjectsManager.create({
                    'id': c['id'], 'name': c['name'], 'workdirs': c['workdirs'],
                    'repo': c['repo'], 'memory_namespace': c['memory_namespace'],
                })
                if cfg and not err:
                    c['registered'] = True
                    registered.append(c['id'])
            elif auto_provision and c['registered'] and c['workdirs']:
                # Heal projects already registered with `workdirs: []` — they
                # predate the backfill and would count 0 tasks forever. Only
                # ever fills an empty list; a user-curated one is never touched.
                stored = ProjectsManager.get_project(c['id'])
                if stored is not None and not (stored.get('workdirs') or []):
                    _, err = ProjectsManager.update(
                        c['id'], {'workdirs': c['workdirs']})
                    if not err:
                        backfilled.append(c['id'])
        return {
            'candidates': sorted(candidates.values(), key=lambda x: x['id']),
            'registered': registered,
            'backfilled': backfilled,
        }

    @staticmethod
    def _devcontainer_name(workdir):
        """`name` from a devcontainer.json, '' for anything else. Best-effort:
        discovery must never fail because a repo shipped broken JSON."""
        if not _DEVCONTAINER_AVAILABLE:
            return ''
        try:
            summary = devcontainer.summarize(workdir)
        except Exception:
            return ''
        return summary.get('name') or '' if summary.get('found') else ''

    @staticmethod
    def _devcontainer_brief(workdirs):
        """Read-through devcontainer summary per workdir, same discipline as the
        `git` field: pure file reads, no subprocess, nothing cached. Wrapped so
        an unparseable file yields an `error` row instead of breaking the whole
        brief."""
        if not _DEVCONTAINER_AVAILABLE:
            return []
        out = []
        for wd in workdirs:
            try:
                summary = devcontainer.summarize(wd)
            except Exception as e:
                summary = {'found': True, 'error': str(e)[:200]}
            if summary.get('found'):
                summary['workdir'] = wd
                out.append(summary)
        return out

    # ── brief aggregation (the heart of the feature) ─────────────────────

    @staticmethod
    def _is_failure(namespace, tags):
        """A known-failures entry (#956): tagged `failure`, or filed under a
        `failures` namespace segment (`project.<id>.failures.*`)."""
        return 'failure' in tags or 'failures' in namespace.split('.')

    @staticmethod
    def _project_memories(namespace):
        """Ranked (goals, decisions, failures, others) memories under a
        namespace prefix, plus the workspace-wide known failures under
        `user.failures` (#956), which belong in every project's brief.
        secret-tagged entries are excluded. Each list is importance-then-recency
        ranked; capping happens in brief()."""
        goals, decisions, failures, others = [], [], [], []
        if MemoryManager is None or not namespace:
            return goals, decisions, failures, others
        try:
            rows = MemoryManager.list(limit=ProjectsManager._BRIEF_MEMORY_SCAN)
        except Exception:
            return goals, decisions, failures, others
        prefix = namespace + '.'
        shared = ProjectsManager._SHARED_FAILURES_NS
        for r in rows:
            rns = r.get('namespace') or ''
            in_project = rns == namespace or rns.startswith(prefix)
            in_shared = rns == shared or rns.startswith(shared + '.')
            if not (in_project or in_shared):
                continue
            tags = r.get('tags_list') or []
            if 'secret' in tags:
                continue
            item = {
                'namespace': rns, 'key': r.get('key'), 'value': r.get('value'),
                'tags': tags, 'importance': r.get('importance'),
                'updated_at': r.get('updated_at'),
            }
            if in_shared or ProjectsManager._is_failure(rns, tags):
                failures.append(item)
            elif 'decision' in tags:
                decisions.append(item)
            elif 'goal' in tags:
                goals.append(item)
            else:
                others.append(item)

        def _rank(xs):
            return sorted(xs, key=lambda m: (m.get('importance') or 0,
                                             m.get('updated_at') or 0), reverse=True)
        return _rank(goals), _rank(decisions), _rank(failures), _rank(others)

    @staticmethod
    def _project_triggers(workdirs):
        out = []
        try:
            for wh in WebhookManager.list_webhooks():
                if ProjectsManager._task_matches(wh.get('workdir'), workdirs):
                    out.append({'kind': 'webhook', 'id': wh.get('id'),
                                'workdir': wh.get('workdir')})
        except Exception:
            pass
        try:
            for cr in CronManager.list_crons():
                if ProjectsManager._task_matches(cr.get('workdir'), workdirs):
                    out.append({'kind': 'cron', 'id': cr.get('id'),
                                'workdir': cr.get('workdir'),
                                'schedule': cr.get('schedule')})
        except Exception:
            pass
        return out

    @staticmethod
    def brief(project_id):
        """Aggregate everything bound to a project. Returns structured JSON with
        a compact `brief_markdown` digest (one formatter, two consumers — the
        SPA panel and the later get_project_brief MCP tool). None if unknown."""
        cfg = ProjectsManager.get_project(project_id)
        if cfg is None:
            return None
        workdirs = cfg.get('workdirs') or []
        namespace = cfg.get('memory_namespace') or f'project.{project_id}'

        # Tasks (project_id- or path-attributed, recency-sorted)
        proj_tasks = [m for m in ProjectsManager._scan_task_metas()
                      if ProjectsManager._meta_matches(m, cfg)]
        proj_tasks.sort(
            key=lambda m: (m.get('last_activity_at') or m.get('created_at') or 0),
            reverse=True)
        running = sum(1 for m in proj_tasks if m.get('status') == 'running')
        waiting = sum(1 for m in proj_tasks if m.get('status') == 'waiting-for-input')
        recent = [{
            'task_id': m.get('task_id'),
            'status': m.get('status'),
            'prompt': (m.get('prompt') or '')[:120],
            'workdir': m.get('workdir'),
            'assistant': m.get('assistant'),
            'last_activity_at': m.get('last_activity_at') or m.get('created_at'),
        } for m in proj_tasks[:ProjectsManager._BRIEF_TASKS]]

        goals_all, decisions_all, failures_all, others_all = \
            ProjectsManager._project_memories(namespace)
        git = [{'workdir': wd, 'branch': _mc_git_branch(wd),
                'exists': os.path.isdir(wd)} for wd in workdirs]

        brief = {
            'project': cfg,
            'tasks': {'running': running, 'waiting': waiting,
                      'total': len(proj_tasks), 'recent': recent},
            'goals': goals_all[:ProjectsManager._BRIEF_GOALS],
            'decisions': decisions_all[:ProjectsManager._BRIEF_DECISIONS],
            'failures': failures_all[:ProjectsManager._BRIEF_FAILURES],
            'memories': others_all[:ProjectsManager._BRIEF_MEMORIES],
            'git': git,
            'checks': (cr.resolve_registry(workdirs[0] if workdirs else '', cfg) if cr is not None else None),
            'devcontainer': ProjectsManager._devcontainer_brief(workdirs),
            'triggers': ProjectsManager._project_triggers(workdirs),
            'counts': {'goals': len(goals_all), 'decisions': len(decisions_all),
                       'failures': len(failures_all),
                       'memories': len(others_all), 'tasks': len(proj_tasks)},
        }
        brief['brief_markdown'] = ProjectsManager._format_brief_markdown(brief)
        return brief

    @staticmethod
    def _one_line(text, cap=110):
        s = ' '.join((text or '').split())
        return (s[:cap] + '…') if len(s) > cap else s

    @staticmethod
    def _failure_line(value):
        """The line a known failure is listed by: its `Symptom:` line when it
        follows the Symptom/Cause/Fix convention, else its first line."""
        lines = [ln.strip() for ln in str(value or '').splitlines() if ln.strip()]
        for ln in lines:
            if ln.lower().startswith('symptom:'):
                return ln[len('symptom:'):].strip() or ln
        return lines[0] if lines else ''

    @staticmethod
    def _format_brief_markdown(brief):
        """Compact markdown digest, top-N per section with '+K more' notes and
        a hard char ceiling — safe to inject into a preamble (#465)."""
        p = brief['project']
        c = brief['counts']
        L = [f"# {p.get('name') or p.get('id')} — project brief"]
        if p.get('north_star'):
            L.append(f"**North star:** {ProjectsManager._one_line(p['north_star'], 160)}")
        meta = f"**Status:** {p.get('status', 'active')}"
        if p.get('repo'):
            meta += f" · **Repo:** {p['repo']}"
        L.append(meta)

        t = brief['tasks']
        L.append("")
        L.append(f"## Tasks — {t['running']} running · {t['waiting']} waiting "
                 f"· {t['total']} total")
        for m in t['recent']:
            L.append(f"- [{m['status']}] {ProjectsManager._one_line(m['prompt'])}")
        if not t['recent']:
            L.append("- (none)")

        def _section(title, items, total):
            L.append("")
            L.append(f"## {title} ({total})")
            for it in items:
                L.append(f"- {ProjectsManager._one_line(it.get('value'), 160)}")
            if not items:
                L.append("- (none)")
            elif total > len(items):
                L.append(f"- _(+{total - len(items)} more — use memory tools)_")

        _section('Goals', brief['goals'], c['goals'])
        _section('Decisions', brief['decisions'], c['decisions'])
        # Known failures (#956) right after the decision log, ahead of
        # anything the char cap trims first. Omitted when there are none, so
        # every preamble does not carry an empty heading.
        failures = brief.get('failures') or []
        if failures:
            L.append("")
            L.append(f"## Known failures ({c.get('failures', len(failures))})")
            for it in failures:
                line = ProjectsManager._failure_line(it.get('value'))
                L.append(f"- {ProjectsManager._one_line(line, 160)}")
            if c.get('failures', 0) > len(failures):
                L.append(f"- _(+{c['failures'] - len(failures)} more — "
                         "memory_search \"failure <symptom>\")_")
        _section('Memories', brief['memories'], c['memories'])

        if brief['git']:
            L.append("")
            L.append("## Git")
            for g in brief['git']:
                b = g['branch'] or ('missing' if not g['exists'] else '?')
                L.append(f"- `{g['workdir']}` @ {b}")

        if brief.get('checks') and cr is not None:
            L.extend(cr.format_brief_checks(brief['checks']))
        if brief['triggers']:
            L.append("")
            L.append("## Triggers")
            for tr in brief['triggers']:
                L.append(f"- {tr['kind']}: {tr.get('id')}")

        # Dev container LAST and capped at 3 workdirs (#594). _BRIEF_MARKDOWN_CAP
        # truncates from the END, so anything appended here is what gets cut
        # first — which is the correct order of sacrifice: losing the goals or
        # the decision log to make room for a port list would be a regression.
        if brief.get('devcontainer'):
            L.append("")
            L.append("## Dev container")
            for d in brief['devcontainer'][:3]:
                if d.get('error'):
                    L.append(f"- `{d.get('workdir')}` — unreadable: "
                             f"{ProjectsManager._one_line(d['error'], 100)}")
                    continue
                bits = []
                if d.get('ports'):
                    bits.append(f"{d['ports']} ports")
                if d.get('extensions'):
                    bits.append(f"{d['extensions']} extensions")
                hooks = ', '.join(sorted((d.get('hooks') or {}).keys()))
                if hooks:
                    bits.append(hooks)
                label = d.get('name') or d.get('path') or 'devcontainer.json'
                L.append(f"- {label}" + (f" — {' · '.join(bits)}" if bits else ""))
                if d.get('blocking'):
                    L.append(f"  - ⚠ cannot be applied here: "
                             f"{', '.join(d.get('blocking_keys') or [])}")
            if len(brief['devcontainer']) > 3:
                L.append(f"- _(+{len(brief['devcontainer']) - 3} more)_")

        md = '\n'.join(L)
        if len(md) > ProjectsManager._BRIEF_MARKDOWN_CAP:
            md = md[:ProjectsManager._BRIEF_MARKDOWN_CAP].rstrip() + \
                "\n\n_(brief truncated — use memory/task tools for full detail)_"
        return md
