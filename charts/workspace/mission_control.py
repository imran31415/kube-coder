"""Mission Control queue and card-detail aggregation, moved out of server.py."""
from observability_logging import legacy_log
import json
import os
import re
import subprocess
import sys
import time

import task_continue
import task_status
import worktree_conflicts
from task_manager import (
    ClaudeTaskManager, _PROMPT_OPTION_RE, _normalize_prompt_line,
    parse_screen_prompt, strip_ansi,
)


#: What server.py hands over in bind().
_FROM_SERVER = ('HYPERVISOR_DIR', 'HypervisorSession', 'MC_RECENT_SECONDS',
                '_HYPERVISOR_AVAILABLE', '_TASK_OUTCOME_AVAILABLE',
                '_TOKEN_USAGE_AVAILABLE', '_TOOL_TRACE_AVAILABLE',
                'hv_build_activity', 'to', 'tt', 'tu')

HYPERVISOR_DIR = HypervisorSession = hv_build_activity = None
to = tt = tu = None
MC_RECENT_SECONDS = 3600
_HYPERVISOR_AVAILABLE = _TASK_OUTCOME_AVAILABLE = False
_TOKEN_USAGE_AVAILABLE = _TOOL_TRACE_AVAILABLE = False
_server = None


def bind(module):
    """Copy the `_FROM_SERVER` names from server.py's module object."""
    global _server
    _server = module
    g = globals()
    for name in _FROM_SERVER:
        g[name] = getattr(module, name)


def _hv_available():
    return getattr(_server, '_HYPERVISOR_AVAILABLE', _HYPERVISOR_AVAILABLE)


def _hv_dir():
    return getattr(_server, 'HYPERVISOR_DIR', HYPERVISOR_DIR)


def _hv_session():
    return getattr(_server, 'HypervisorSession', HypervisorSession)


_MC_TAIL_BYTES = 6144
_MC_HEADLINE_MAX = 140


def _mc_tail(path, max_bytes=_MC_TAIL_BYTES):
    """Last max_bytes of a file as text ('' on any error)."""
    try:
        with open(path, 'rb') as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            return f.read().decode('utf-8', errors='replace')
    except OSError:
        return ''


def _mc_clip(text, limit=_MC_HEADLINE_MAX):
    text = ' '.join((text or '').split())
    if len(text) > limit:
        return text[:limit - 1].rstrip() + '…'
    return text


def _mc_headline_from_text(text, fallback=''):
    """Derived one-liner: the last meaningful output line of a task.

    Headlines are honest rather than clever — the latest thing the agent
    printed, ANSI-stripped, box-drawing and status-bar chrome skipped.
    Deterministic by design (no LLM pass).
    """
    for line in reversed(text.splitlines()):
        s = _normalize_prompt_line(line)
        # Skip prompt-menu options and pure chrome; keep real content.
        if not s or _PROMPT_OPTION_RE.match(s):
            continue
        if len(s) < 4:
            continue
        return _mc_clip(s)
    return _mc_clip(fallback)


# --- Evidence chips (#425) --------------------------------------------------
# Deterministic parse of a finished task's output tail into chips like
# "vitest 449", "tsc 2 errors", "PR #431" — so a Done card carries proof of
# what happened without opening the session. Each chip is {label, ok, link}:
# ok True/False colours ✓/✕, ok None is neutral (a link, e.g. a PR). Scanning
# is line-ordered and last-occurrence-wins per signal, so a red run that was
# re-run green reports green. No LLM — regex over the same bounded tail the
# headline reads.

_MC_EV_VITEST_RE = re.compile(
    r'\bTests\s+(?:(\d+) failed \| )?(\d+) passed\b')
_MC_EV_JEST_RE = re.compile(          # jest and helm-unittest share this shape
    r'\bTests:\s+(?:(\d+) failed, )?(\d+) passed, \d+ total\b')
_MC_EV_PYTEST_RE = re.compile(
    r'\b(?:(\d+) failed, )?(\d+) passed\b[^\n]*\bin [\d.]+s')
_MC_EV_UNITTEST_RAN_RE = re.compile(r'^Ran (\d+) tests? in\b')
_MC_EV_UNITTEST_VERDICT_RE = re.compile(r'^(OK\b|FAILED\b)')
_MC_EV_TSC_RE = re.compile(r'\berror TS\d+:')
_MC_EV_PR_RE = re.compile(r'https://github\.com/[\w.-]+/[\w.-]+/pull/(\d+)')

# Fixed chip order; families are keyed so the latest tally per runner wins.
_MC_EV_TEST_FAMILIES = ('vitest', 'jest', 'pytest', 'unittest')


def _mc_test_chip(family, failed, passed):
    failed = int(failed or 0)
    if failed:
        return {'label': f'{family} {failed} failed · {passed} passed',
                'ok': False, 'link': None}
    return {'label': f'{family} {passed}', 'ok': True, 'link': None}


def _mc_evidence_from_log(text):
    """Chips from a finished task's ANSI-stripped output tail."""
    tests = {}          # family → chip (last tally wins)
    tsc_errors = 0
    prs = {}            # number → url (dict keeps first url, dedupes mentions)
    unittest_ran = None  # count from "Ran N tests", awaiting OK/FAILED verdict
    for line in text.splitlines():
        line = line.strip()
        if unittest_ran is not None:
            m = _MC_EV_UNITTEST_VERDICT_RE.match(line)
            if m:
                if m.group(1) == 'OK':
                    failed = 0
                else:  # "FAILED (failures=2, errors=1)" — sum what it names
                    failed = sum(int(n) for n in re.findall(
                        r'(?:failures|errors)=(\d+)', line)) or unittest_ran
                tests['unittest'] = _mc_test_chip(
                    'unittest', failed, max(unittest_ran - failed, 0))
                unittest_ran = None
        m = _MC_EV_UNITTEST_RAN_RE.match(line)
        if m:
            unittest_ran = int(m.group(1))
        m = _MC_EV_VITEST_RE.search(line)
        if m:
            tests['vitest'] = _mc_test_chip('vitest', m.group(1), m.group(2))
        m = _MC_EV_JEST_RE.search(line)
        if m:
            tests['jest'] = _mc_test_chip('jest', m.group(1), m.group(2))
        elif _MC_EV_PYTEST_RE.search(line):
            m = _MC_EV_PYTEST_RE.search(line)
            tests['pytest'] = _mc_test_chip('pytest', m.group(1), m.group(2))
        if _MC_EV_TSC_RE.search(line):
            tsc_errors += 1
        for m in _MC_EV_PR_RE.finditer(line):
            prs.setdefault(m.group(1), m.group(0))
    chips = [tests[f] for f in _MC_EV_TEST_FAMILIES if f in tests]
    if tsc_errors:
        s = 's' if tsc_errors > 1 else ''
        chips.append({'label': f'tsc {tsc_errors} error{s}',
                      'ok': False, 'link': None})
    # Newest PR mention last in the log is usually the one that matters; cap
    # at 2 so a chatty log can't flood the card.
    for num, url in list(prs.items())[-2:]:
        chips.append({'label': f'PR #{num}', 'ok': None, 'link': url})
    return chips


def _mc_is_reviewable(card):
    """True when a finished card has a PR chip and a verified outcome (or human
    override), with no red log evidence (#951)."""
    if _TASK_OUTCOME_AVAILABLE:
        return to.is_reviewable_outcome(card)
    outcome = card.get('outcome') or {}
    return bool(outcome.get('ok')) and any(
        chip.get('link') and str(chip.get('label', '')).startswith('PR #')
        for chip in card.get('evidence') or ())


def _mc_headline_from_events(events_path, fallback=''):
    """Latest human-meaningful event of a hypervisor thread."""
    best = ''
    for line in _mc_tail(events_path).splitlines():
        try:
            e = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        etype = e.get('type')
        if etype == 'message' and e.get('role') == 'assistant':
            best = e.get('text') or best
        elif etype == 'tool_call':
            tool = e.get('tool') or e.get('name') or 'tool'
            best = f'Using {tool}'
        elif etype == 'error':
            best = e.get('text') or best
    return _mc_clip(best or fallback)


def _mc_git_branch(workdir):
    """Current branch of workdir, '' when unknown. Pure file reads (no git
    subprocess — this runs per card on a list endpoint). Follows one level of
    `gitdir:` indirection so linked worktrees resolve too."""
    if not workdir:
        return ''
    try:
        git_path = os.path.join(workdir, '.git')
        if os.path.isfile(git_path):  # linked worktree: .git is a pointer file
            with open(git_path) as f:
                first = f.readline().strip()
            if not first.startswith('gitdir:'):
                return ''
            head_path = os.path.join(first.split(':', 1)[1].strip(), 'HEAD')
        else:
            head_path = os.path.join(git_path, 'HEAD')
        with open(head_path) as f:
            head = f.read().strip()
        if head.startswith('ref: '):
            return head.rsplit('/', 1)[-1]
        return head[:12]  # detached
    except OSError:
        return ''


#: Tasks whose Factory reference was already reported as unreadable. The
#: queue is polled, so the line is written once per task, not once per poll.
_mc_bad_board_refs = set()


def _mc_board_ref(meta, task_id):
    """The Factory source and item a Build works, or None for any other Build.

    The Overview shows it as a "Factory" chip, so the same agent is not read
    as two different pieces of work on the two views of the Factory page.
    A value of the wrong type is left out and logged: one bad task.json must
    not cost the whole queue.
    """
    board_id = meta.get('board_id')
    item_id = meta.get('board_item_id')
    if not board_id:
        return None
    if not isinstance(board_id, str) or not isinstance(item_id, (str, int, type(None))):
        if task_id not in _mc_bad_board_refs:
            _mc_bad_board_refs.add(task_id)
            legacy_log('workspace', f'[missioncontrol] task {task_id}: Factory '
                       'reference in task.json is not text, chip left out')
        return None
    return {'id': board_id, 'item_id': '' if item_id is None else str(item_id)}


def _mc_task_card(meta, task_dir, now):
    """One queue card from a task's meta (already status-reconciled), or None
    when the task is outside the board's working set."""
    status = meta.get('status', 'unknown')
    finished_at = meta.get('finished_at') or meta.get('killed_at')
    if status == 'running':
        state = 'running'
    elif status == 'waiting-for-input':
        state = 'waiting'
    elif status in task_status.TERMINAL_STATUSES:
        if not finished_at or (now - finished_at) > MC_RECENT_SECONDS:
            return None
        state = 'done'
    else:
        return None

    task_id = meta.get('task_id') or os.path.basename(task_dir)
    kind = 'subagent' if meta.get('parent_task_id') else 'build'
    # The task as asked: a continuation's `prompt` is generated (#957).
    prompt = meta.get('original_prompt') or meta.get('prompt', '')
    workdir = meta.get('workdir') or ''
    # One bounded tail read feeds both the headline and (for finished tasks)
    # the evidence chips.
    log_text = strip_ansi(_mc_tail(os.path.join(task_dir, 'output.log')))

    card = {
        'id': f'{kind}:{task_id}',
        'ref_id': task_id,
        'kind': kind,
        'state': state,
        'title': meta.get('name') or _mc_clip(prompt, 60) or task_id,
        'headline': _mc_headline_from_text(log_text, fallback=prompt),
        'assistant': meta.get('assistant'),
        'model': '',
        'workdir': workdir,
        'repo': os.path.basename(workdir.rstrip('/')) if workdir else '',
        # The project the Build belongs to (#533), '' when none; picks where a
        # "Save as known failure" from this card is filed (#956).
        'project_id': meta.get('project_id') or '',
        'branch': _mc_git_branch(workdir),
        'created_at': meta.get('created_at'),
        'updated_at': meta.get('last_activity_at') or meta.get('created_at'),
        'finished_at': finished_at,
        'waiting_since': meta.get('last_activity_at') if state == 'waiting' else None,
        'waiting_prompt': None,
        'waiting_reason': meta.get('waiting_reason') if state == 'waiting' else None,
        'outcome': None,
        'evidence': _mc_evidence_from_log(log_text) if state == 'done' else [],
        'parent_id': (f"build:{meta['parent_task_id']}"
                      if meta.get('parent_task_id') else None),
        'children': [],  # filled by the assembler from sub_task_ids
        '_sub_task_ids': meta.get('sub_task_ids', []),
        'auto_approve': bool(meta.get('auto_approve')),
        'trace': (tt.trace_view(meta, tu.is_instrumented)
                  if (_TOOL_TRACE_AVAILABLE and _TOKEN_USAGE_AVAILABLE) else None),
        'privileged_ops': list(meta.get('privileged_ops') or []),
        # #957: a restart-stopped Build offers Continue; its continuation
        # links back to it.
        'can_continue': task_continue.refusal(meta) is None,
        'continued_from': meta.get('continued_from') or None,
        'board': _mc_board_ref(meta, task_id),
    }

    if meta.get('worktree'):
        card['has_worktree'] = True
        try:
            from build_publish import read as read_publish
            root = os.environ.get('KC_PUBLISH_DIR') or os.path.join(ClaudeTaskManager.TASKS_DIR, 'publishing')
            published = read_publish(os.path.join(root, task_id, 'state.json'))
            card['publication'] = {'stage': (published.get('operation') or {}).get('stage'), 'pr': published.get('pr')}
            pr = published.get('pr')
            if pr and pr.get('url'):
                card['evidence'].append({'label': 'PR #' + str(pr['number']), 'ok': None, 'link': pr['url']})
        except Exception:
            card['publication'] = {'stage': 'recovery_required', 'pr': None}

    if state == 'waiting':
        # Mirror get_task's pending_prompt so quick-reply buttons render on
        # the board itself (#204/#276). One tmux capture per *waiting* task
        # only — bounded, and only these rows need it.
        session_name = meta.get('tmux_session', f'kube-coder-{task_id}')
        try:
            result = subprocess.run(
                ['tmux', 'capture-pane', '-J', '-t', session_name,
                 '-p', '-S', '-50'],
                capture_output=True, text=True, timeout=5,
            )
            if result.returncode == 0:
                card['waiting_prompt'] = parse_screen_prompt(result.stdout)
                ClaudeTaskManager._apply_detected_prompt(
                    card, card['waiting_prompt'])
                if card['waiting_prompt'] and not card['headline']:
                    card['headline'] = _mc_clip(
                        card['waiting_prompt'].get('question') or '')
        except (OSError, subprocess.SubprocessError):
            pass
    elif state == 'done':
        if _TASK_OUTCOME_AVAILABLE:
            rows = tt.load_trace(task_dir) if _TOOL_TRACE_AVAILABLE else None
            card['outcome'] = to.evaluate_outcome(meta, rows)
        elif status == 'completed':
            card['outcome'] = {'ok': True, 'detail': 'completed'}
        if _mc_is_reviewable(card):
            card['state'] = 'review'
    return card


def _mc_thread_card(summary, now):
    """One queue card from a hypervisor thread summary, or None when the
    thread is outside the working set (deleted, or idle beyond the window)."""
    if summary.get('deleted_at'):
        return None
    status = summary.get('status')
    updated_at = summary.get('updated_at') or summary.get('created_at') or 0
    if status == 'running':
        state = 'running'
    elif status == 'error':
        if (now - updated_at) > MC_RECENT_SECONDS:
            return None
        state = 'done'
    else:  # idle → parked, resumable
        if (now - updated_at) > MC_RECENT_SECONDS:
            return None
        state = 'done'

    thread_id = summary.get('id')
    thread_dir = os.path.join(_hv_dir(), thread_id) \
        if _hv_available() else ''
    card = {
        'id': f'chat:{thread_id}',
        'ref_id': thread_id,
        'kind': 'chat',
        # AI CTO threads (#467) surface their persona + bound project so the
        # board can badge them and route their card to /cto instead of /chat.
        'persona': summary.get('persona') or '',
        'project_id': summary.get('project_id') or '',
        'state': state,
        'title': summary.get('title') or 'New chat',
        'headline': _mc_headline_from_events(
            os.path.join(thread_dir, 'events.jsonl'),
            fallback=summary.get('title') or '') if thread_dir else '',
        'assistant': summary.get('assistant'),
        'model': summary.get('model') or '',
        'workdir': '',
        'repo': '',
        'branch': '',
        'created_at': summary.get('created_at'),
        'updated_at': updated_at,
        'finished_at': None,
        'waiting_since': None,
        'waiting_prompt': None,
        'waiting_reason': None,
        'outcome': None,
        'evidence': [],  # chips are log-derived; chats have no output.log
        'parent_id': None,
        'children': [],
        '_sub_task_ids': [],
    }
    if state == 'done':
        card['outcome'] = ({'ok': False, 'detail': 'error'}
                           if status == 'error'
                           else {'ok': True, 'detail': 'idle — resumable'})
    return card


def missioncontrol_queue():
    """Assemble the normalized queue: cards + pulse. Pure read — safe to poll."""
    now = time.time()
    cards = []

    # Builds + sub-agents (sub-agents are ordinary tasks with parent_task_id).
    ClaudeTaskManager.ensure_tasks_dir()
    try:
        entries = sorted(os.listdir(ClaudeTaskManager.TASKS_DIR), reverse=True)
    except OSError:
        entries = []
    for entry in entries:
        task_dir = os.path.join(ClaudeTaskManager.TASKS_DIR, entry)
        meta_path = os.path.join(task_dir, 'task.json')
        if not os.path.isfile(meta_path):
            continue
        try:
            with open(meta_path) as f:
                meta = json.load(f)
            ClaudeTaskManager._reconcile_status(meta, task_dir)
            card = _mc_task_card(meta, task_dir, now)
            if card:
                cards.append(card)
        except (json.JSONDecodeError, OSError):
            continue
    worktree_conflicts.attach_to_cards(cards, ClaudeTaskManager.TASKS_DIR)

    # Hypervisor chats.
    if _hv_available():
        try:
            for summary in _hv_session().list():
                card = _mc_thread_card(summary, now)
                if card:
                    cards.append(card)
        except Exception as e:
            legacy_log('workspace', f'[missioncontrol] thread listing failed: {e}',
                  file=sys.stderr)

    # Lineage: resolve children shallowly from sub_task_ids.
    by_ref = {c['ref_id']: c for c in cards if c['kind'] != 'chat'}
    for card in cards:
        for child_id in card.pop('_sub_task_ids'):
            child = by_ref.get(child_id)
            if child:
                card['children'].append({
                    'id': child['id'],
                    'title': child['title'],
                    'state': child['state'],
                })

    # Urgency first (waiting → running → done), newest within a group. Waiting
    # cards with no detected question go after the ones that need the human.
    order = {'waiting': 0, 'running': 1, 'review': 2, 'done': 3}
    cards.sort(key=lambda c: (order.get(c['state'], 9),
                              c['waiting_reason'] == 'idle',
                              -(c['updated_at'] or 0)))

    waiting = [c for c in cards if c['state'] == 'waiting']
    oldest_wait_s = 0
    if waiting:
        stamps = [c['waiting_since'] or c['updated_at'] or now for c in waiting]
        oldest_wait_s = int(max(0, now - min(stamps)))
    day_ago = now - 24 * 3600
    pulse = {
        'running': sum(1 for c in cards if c['state'] == 'running'),
        'waiting': len(waiting),
        # The subset of `waiting` that needs the human. A card with no reason
        # counts: unknown must never read as "nothing for you here".
        'needs_you': sum(1 for c in waiting if c['waiting_reason'] != 'idle'),
        'review': sum(1 for c in cards if c['state'] == 'review'),
        # Reviewable cards ARE finished work, so they keep counting toward
        # done_today — promoting a card to Review must not make the day's
        # tally go down.
        'done_today': sum(
            1 for c in cards
            if c['state'] in ('done', 'review')
            and (c['finished_at'] or c['updated_at'] or 0) >= day_ago),
        'oldest_wait_s': oldest_wait_s,
        'generated_at': now,
    }
    return {'cards': cards, 'pulse': pulse}


# Detail drawer (#425 phase 3): the tail is a window, not a transcript.
_MC_DETAIL_TAIL_LINES = 80
_MC_DETAIL_TIMELINE_MAX = 100


def _mc_primary_arg(tool_input):
    """Best-effort "primary argument" of a tool call for a timeline detail
    line — mirrors routes/hypervisor/activity.ts primaryArg so web and API
    consumers describe a call the same way."""
    if tool_input is None:
        return ''
    if isinstance(tool_input, str):
        return tool_input
    if not isinstance(tool_input, dict):
        return str(tool_input)
    for key in ('command', 'prompt', 'query', 'path', 'file_path', 'name',
                'message', 'namespace', 'url', 'port'):
        value = tool_input.get(key)
        if isinstance(value, str) and value.strip():
            return value
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value)
    return ''


def _mc_entry(at, kind, text, detail='', link=None, status='ok'):
    """One normalized timeline entry — the drawer's unit of history."""
    return {'at': at, 'kind': kind, 'text': _mc_clip(text, 140),
            'detail': _mc_clip(detail, 140), 'link': link, 'status': status}


def _mc_task_timeline(meta, card, children, task_dir=None):
    """Activity timeline for a Build/sub-agent card (#950): combines lifecycle
    anchors with tool calls from tool_trace.jsonl in the build_activity shape."""
    if _TOOL_TRACE_AVAILABLE:
        return tt.task_timeline(
            meta, card, children, task_dir, _mc_entry, _mc_primary_arg,
            max_entries=_MC_DETAIL_TIMELINE_MAX)
    entries = [_mc_entry(meta.get('created_at'), 'start', 'Started',
                         detail=meta.get('prompt', ''))]
    entries.sort(key=lambda e: e['at'] or 0)
    return entries


def _mc_chat_timeline(session, summary):
    """Chat card timeline: the hypervisor activity classifier's view (#298),
    re-normalized to the same entry shape task timelines use."""
    entries = [_mc_entry(summary.get('created_at'), 'start', 'Started',
                         detail=summary.get('title') or '')]
    if hv_build_activity is None:
        return entries
    act = hv_build_activity(session.read_events())['timeline']
    if _TOOL_TRACE_AVAILABLE:
        entries.extend(tt.activity_to_mc_entries(act, _mc_entry, _mc_primary_arg))
    if len(entries) > _MC_DETAIL_TIMELINE_MAX:
        entries = entries[:1] + entries[-(_MC_DETAIL_TIMELINE_MAX - 1):]
    return entries


def missioncontrol_card_detail(card_id):
    """Drawer payload for one board card (#425 phase 3): the card itself plus
    a normalized activity timeline and, for tasks, a bounded ANSI-stripped
    output tail. Returns None when the card is not on the board (unknown id,
    deleted thread, or a task aged out of the working set). Pure read."""
    kind, _, ref_id = card_id.partition(':')
    now = time.time()

    if kind in ('build', 'subagent'):
        task_dir = os.path.join(ClaudeTaskManager.TASKS_DIR, ref_id)
        meta_path = os.path.join(task_dir, 'task.json')
        try:
            with open(meta_path) as f:
                meta = json.load(f)
            ClaudeTaskManager._reconcile_status(meta, task_dir)
        except (OSError, json.JSONDecodeError):
            return None
        card = _mc_task_card(meta, task_dir, now)
        if card is None:
            return None
        card.pop('_sub_task_ids', None)
        # Resolve children once, shared by the card's lineage line and the
        # timeline's spawn entries (the queue assembler does this globally;
        # here the scope is just this card's sub_task_ids).
        children = []
        for child_id in meta.get('sub_task_ids', []):
            child_path = os.path.join(
                ClaudeTaskManager.TASKS_DIR, child_id, 'task.json')
            try:
                with open(child_path) as f:
                    child = json.load(f)
            except (OSError, json.JSONDecodeError):
                continue
            children.append((child_id, child))
            card['children'].append({
                'id': f'subagent:{child_id}',
                'title': child.get('name') or child_id,
                'state': task_status.MISSION_STATE.get(
                    child.get('status'), child.get('status', 'unknown')),
            })
        tail = strip_ansi(_mc_tail(os.path.join(task_dir, 'output.log')))
        tail = '\n'.join(tail.splitlines()[-_MC_DETAIL_TAIL_LINES:])
        import task_interventions as _ti
        interventions = _ti.load_events(task_dir)
        card['interventions_count'] = len(interventions)
        return {
            'card': card,
            'timeline': _mc_task_timeline(meta, card, children, task_dir=task_dir),
            'interventions': interventions,
            'output_tail': tail,
        }

    if kind == 'chat':
        if not _hv_available():
            return None
        session = _hv_session().get(ref_id)
        if session is None:
            return None
        summary = session.summary()
        card = _mc_thread_card(summary, now)
        if card is None:
            return None
        card.pop('_sub_task_ids', None)
        return {
            'card': card,
            'timeline': _mc_chat_timeline(session, summary),
            'output_tail': '',
        }

    return None

