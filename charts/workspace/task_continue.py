"""Continue a Build that a pod restart stopped (#957).

A restart kills every tmux session, and the reconciler marks those Builds
`terminated`, a terminal status that never changes again. "Continue" does
not reopen them: it starts a NEW Build in the same folder (the same worktree
for an isolated Build) whose prompt carries everything the next agent needs:

  * the original task, and the last messages a human sent the old Build;
  * the old Build's progress note (`$KC_PROGRESS_FILE`, kept by the agent);
  * the folder's git state (branch, recent commits, uncommitted files).

It is always a fresh agent, never `claude --resume`: a resumed Build records
no session of its own, so its tokens and tool trace would go unrecorded and
its outcome could never be verified (#951).

This module is the deterministic half: eligibility, placement, the prompt,
and the user-facing error text. `ClaudeTaskManager.continue_task` does the
I/O and the bookkeeping. Nothing here launches anything.
"""

import os

from observability_logging import legacy_log

try:
    # Guarded like server.py's import: without it the git section is simply
    # left out of the prompt, and Continue still works.
    import worktrees
except ImportError:      # pragma: no cover - module always ships beside this one
    worktrees = None

#: The agent-kept note, in the Build's own task folder (never in git, never
#: in a PR, never swept with a worktree).
PROGRESS_FILENAME = 'progress.md'

PROGRESS_MAX_CHARS = 6000
PROGRESS_READ_BYTES = 64 * 1024
FOLLOWUPS_MAX = 5
FOLLOWUP_MAX_CHARS = 1000
GIT_LOG_COMMITS = 10
GIT_STATUS_MAX_LINES = 40
GIT_TIMEOUT_S = 10
TITLE_MAX_CHARS = 60
NAME_MAX_CHARS = 100
NAME_SUFFIX = ' (continued)'

#: code -> (HTTP status, the one short sentence a user sees). Web and phone
#: both render this text, so it is the single source of truth for the wording.
ERRORS = {
    'not_found': (404, 'This build no longer exists.'),
    'not_terminated': (409, 'Only a build stopped by a restart can be continued.'),
    'already_continued': (409, 'This build was already continued.'),
    'busy': (409, 'Already starting. One moment.'),
    'folder_in_use': (409, 'Another build is working in this folder right now.'),
    'not_supported': (422, "This kind of build can't be continued."),
    'folder_missing': (422, "Its folder is gone, so it can't continue there."),
    'agent_not_ready': (422, "Its agent isn't connected. Connect it in Settings, then try again."),
    'at_capacity': (429, 'Too many builds are running. Try again when one finishes.'),
    'worktree_cap': (429, 'No free worktree slots. Remove an old one, then try again.'),
    'launch_failed': (500, "Couldn't start the new build. Try again."),
}


def error_response(code, **extra):
    """(HTTP status, JSON body) for a refusal code. Unknown codes read as a
    failed launch, so a new server-side code can never leak to a user raw."""
    status, text = ERRORS.get(code) or ERRORS['launch_failed']
    body = {'error': text, 'code': code if code in ERRORS else 'launch_failed'}
    body.update({k: v for k, v in extra.items() if v})
    return status, body


def refusal(meta):
    """Why this Build cannot be continued, or None when it can.

    The ONE eligibility rule: the API, the Build detail payload and the
    Mission Control card all ask this, so no client re-derives it.
    """
    if not isinstance(meta, dict):
        return 'not_found'
    if meta.get('status') != 'terminated':
        return 'not_terminated'
    if meta.get('continued_by'):
        return 'already_continued'
    # A board item is re-dispatched through its run's lease (docs/boards.md);
    # a terminal session has no agent; an orchestrator sub-agent ran headless
    # with skip-permissions and would come back as a REPL nobody answers.
    if (meta.get('board_id') or meta.get('kind') == 'terminal'
            or meta.get('depth') or meta.get('mode')):
        return 'not_supported'
    return None


def placement(meta):
    """`(create_task kwargs, None)` for where the continuation runs, or
    `(None, 'folder_missing')`.

    An isolated Build continues in the SAME worktree, by slug: `ensure`
    reuses it once its owner is not live, re-adds a removed folder from its
    `kc/<slug>` branch, or recreates it from `base_sha` when the branch went
    too (only a pristine worktree loses its branch, so nothing is lost).
    Mirrors BoardRunsManager._placement, the send-back path.
    """
    wt = meta.get('worktree') if isinstance(meta.get('worktree'), dict) else {}
    if wt.get('slug') and wt.get('source_workdir'):
        if not os.path.isdir(wt['source_workdir']):
            return None, 'folder_missing'
        out = {'isolate': True, 'workdir': wt['source_workdir'],
               'worktree_slug': wt['slug']}
        if wt.get('base_sha'):
            out['base_sha'] = wt['base_sha']
            # The recorded commit decides where a rebuilt worktree starts;
            # the ref is kept only as its label.
            if wt.get('base_ref'):
                out['base_ref'] = wt['base_ref']
        return out, None
    workdir = meta.get('workdir') or '/home/dev'
    if not os.path.isdir(workdir):
        return None, 'folder_missing'
    return {'workdir': workdir}, None


def progress_path(task_dir):
    return os.path.join(task_dir, PROGRESS_FILENAME)


def read_progress(task_dir):
    """The note's last PROGRESS_MAX_CHARS, or '' when there is none.

    Only the tail of a large file is read: the latest plan and next steps are
    at the end, and an agent that wrote megabytes must not stall a click.
    """
    path = progress_path(task_dir)
    try:
        with open(path, 'rb') as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - PROGRESS_READ_BYTES))
            text = f.read().decode('utf-8', errors='replace').strip()
    except FileNotFoundError:
        return ''
    except OSError as e:
        legacy_log('workspace', f'[continue] reading progress note {path} failed: {e}')
        return ''
    if len(text) > PROGRESS_MAX_CHARS:
        text = '(earlier lines cut)\n' + text[-PROGRESS_MAX_CHARS:]
    return text


def _git_out(args, cwd):
    """stdout of one read-only git command, or None on any failure."""
    if worktrees is None:
        return None
    try:
        proc = worktrees._git(args, cwd, timeout=GIT_TIMEOUT_S, check=False)
    except (worktrees.WorktreeError, OSError) as e:
        legacy_log('workspace', f'[continue] git {args[0]} failed in {cwd}: {e}')
        return None
    if proc.returncode != 0:
        return None
    return (proc.stdout or '').strip()


def git_state(meta):
    """Branch, recent commits and uncommitted files of the Build's folder,
    or '' when it is not a git repo (or git fails: the agent can look itself).

    When an isolated Build's folder was swept, its branch still answers from
    the source repo, so the commits are still listed.
    """
    workdir = meta.get('workdir') or ''
    wt = meta.get('worktree') if isinstance(meta.get('worktree'), dict) else {}
    log_args = ['log', '--oneline', f'-{GIT_LOG_COMMITS}']
    if workdir and os.path.isdir(workdir):
        branch = _git_out(['rev-parse', '--abbrev-ref', 'HEAD'], workdir)
        if branch is None:
            return ''
        log = _git_out(log_args, workdir)
        status = _git_out(['status', '--short'], workdir)
    elif wt.get('branch') and wt.get('source_workdir') and os.path.isdir(wt['source_workdir']):
        branch = wt['branch']
        log = _git_out(log_args + [branch, '--'], wt['source_workdir'])
        status = None
    else:
        return ''
    lines = [f'Branch: {branch}']
    if log:
        lines += ['Recent commits:', log]
    if status:
        rows = status.splitlines()
        shown = rows[:GIT_STATUS_MAX_LINES]
        lines += ['Uncommitted changes:', *shown]
        if len(rows) > len(shown):
            lines.append(f'... and {len(rows) - len(shown)} more')
    elif status == '':
        lines.append('Uncommitted changes: none')
    return '\n'.join(lines)


def _one_line(text, limit):
    flat = ' '.join(str(text or '').split())
    return flat if len(flat) <= limit else flat[:limit - 1].rstrip() + '…'


def original_prompt(meta):
    """The task as first given. A continuation stores it, so a chain of
    continues never nests one assembled prompt inside the next."""
    return (meta.get('original_prompt') or meta.get('prompt') or '').strip()


def title(meta):
    return (meta.get('name') or '').strip() or \
        _one_line(original_prompt(meta), TITLE_MAX_CHARS) or meta.get('task_id', '')


def continued_name(meta):
    """'<old title> (continued)', at most NAME_MAX_CHARS, never stacked."""
    base = title(meta)
    if base.endswith(NAME_SUFFIX):
        base = base[:-len(NAME_SUFFIX)]
    base = _one_line(base, NAME_MAX_CHARS - len(NAME_SUFFIX))
    return f'{base}{NAME_SUFFIX}'


def _followups(meta):
    rows = meta.get('followups') if isinstance(meta.get('followups'), list) else []
    texts = [r.get('prompt') for r in rows if isinstance(r, dict)]
    texts = [t.strip() for t in texts if isinstance(t, str) and t.strip()]
    return [_one_line(t, FOLLOWUP_MAX_CHARS) for t in texts[-FOLLOWUPS_MAX:]]


def build_prompt(meta, progress='', git=''):
    """The continuation's prompt. Empty sections are left out entirely."""
    parts = [
        f'[This build continues "{title(meta)}", which a workspace restart stopped '
        'before it finished. Pick up where it left off. Check what is already '
        'done before you change anything. Keep your own progress note in '
        '$KC_PROGRESS_FILE, starting from the one below.]',
        '## Original task\n' + original_prompt(meta),
    ]
    messages = _followups(meta)
    if messages:
        parts.append('## Messages sent to it\n' + '\n'.join(f'- {m}' for m in messages))
    if progress and progress.strip():
        parts.append('## Its progress note\n' + progress.strip())
    if git and git.strip():
        parts.append('## Git state of this folder\n' + git.strip())
    return '\n\n'.join(parts) + '\n'
