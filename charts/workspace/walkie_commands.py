#!/usr/bin/env python3
"""Instant zero-LLM voice commands & confirmation gate for Walkie-Talkie (#1066).

Inspired by Freefall's `instant.py` + `safety/` pattern: common workspace
control utterances ("what's running", "switch to codex", "continue build",
"repeat that", "kill build foo") are parsed deterministically in <1 ms with
zero LLM tokens and zero API keys.

Design invariants:
  * Multi-clause ("tasky") utterances — anything with conjunctions or compound
    instructions like "status and then refactor auth" — return None and fall
    straight through to the Hypervisor LLM. Never misfire on real tasks.
  * Safe read/switch/resume actions run immediately with crisp, spoken-friendly
    replies (`meta={'instant': True, 'command': ...}`).
  * Destructive actions (killing a build, clearing/deleting a chat) NEVER run
    on a single utterance: they resolve the concrete target, stage a bounded
    30-second PendingConfirmation, and reply with `quick_replies=['Confirm',
    'Cancel']`. Only an explicit "confirm"/"yes" (spoken or tapped) within the
    TTL executes the action; anything else cancels cleanly.
  * Pure Python stdlib; all workspace side effects are injected callables so
    the parser, confirmation state machine, and router unit-test in milliseconds.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple


DEFAULT_CONFIRM_TTL = 30.0

# Leading wake/politeness prefixes stripped before matching.
_POLITE_PREFIX_RE = re.compile(
    r'^(?:'
    r'(?:hey|ok|okay)\s+(?:kube[-\s]?coder|assistant|cto)[,\s]+'
    r'|please\s+'
    r'|can\s+you\s+'
    r'|could\s+you\s+'
    r'|would\s+you\s+'
    r')+',
    re.IGNORECASE,
)
_POLITE_SUFFIX_RE = re.compile(r'(?:\s+please)?[\s.!?]*$', re.IGNORECASE)

# Multi-clause / compound-task markers: if present, let the LLM handle it
# rather than risking a false-positive instant command.
_TASKY_RE = re.compile(
    r'\b(?:and|then|because|after|before|until|while|when|if|unless|so\s+that|which|also)\b|[,;]',
    re.IGNORECASE,
)

# Spoken confirmation responses (only evaluated while a confirmation is pending).
_CONFIRM_WORDS = frozenset({
    'confirm', 'yes', 'yes confirm', 'yes do it', 'do it',
    'go ahead', 'proceed', 'approve', 'confirmed', 'yup', 'yeah',
})
_DENY_WORDS = frozenset({
    'cancel', 'no', 'nope', 'never mind', 'nevermind',
    'abort', 'stop', "don't", 'dont', 'no cancel',
})

# Spoken ordinals / numbers for "pick option N".
_ORDINAL_MAP = {
    '1': 1, 'one': 1, 'first': 1, '1st': 1,
    '2': 2, 'two': 2, 'second': 2, '2nd': 2,
    '3': 3, 'three': 3, 'third': 3, '3rd': 3,
    '4': 4, 'four': 4, 'fourth': 4, '4th': 4,
    '5': 5, 'five': 5, 'fifth': 5, '5th': 5,
}

# Spoken assistant aliases -> canonical assistant id in runtimes.RUNTIMES.
ASSISTANT_ALIASES: Dict[str, str] = {
    'claude': 'claude',
    'claude code': 'claude',
    'anthropic': 'claude',
    'codex': 'codex',
    'openai': 'codex',
    'openai codex': 'codex',
    'deepseek': 'deepseek-harness',
    'deepseek harness': 'deepseek-harness',
    'dsh': 'deepseek-harness',
    'opencode deepseek': 'opencode-deepseek',
    'antigravity': 'antigravity',
    'agy': 'antigravity',
    'gemini': 'antigravity',
    'openrouter': 'opencode-openrouter',
    'opencode': 'opencode-openrouter',
    'opencode openrouter': 'opencode-openrouter',
    'zen': 'opencode-zen',
    'opencode zen': 'opencode-zen',
    'ante': 'ante',
    'librefang': 'librefang',
}

# Patterns for deterministic instant commands.
_STATUS_RE = re.compile(
    r'^(?:'
    r'status'
    r'|workspace\s+status'
    r'|build\s+status'
    r"|what'?s\s+running"
    r'|what\s+is\s+running'
    r'|whats\s+running'
    r'|any\s+builds?\s+(?:running|waiting|active)'
    r'|how\s+are\s+(?:my\s+|the\s+)?builds?'
    r'|(?:list|show)\s+(?:all\s+|my\s+|the\s+)?builds?'
    r')$',
    re.IGNORECASE,
)

_REPEAT_RE = re.compile(
    r'^(?:repeat(?:\s+that)?|say\s+that\s+again|read\s+(?:the\s+)?last\s+(?:reply|message|response))$',
    re.IGNORECASE,
)

_CONTINUE_RE = re.compile(
    r'^(?:continue|resume)\s+(?:the\s+)?build(?:\s+(.+))?$',
    re.IGNORECASE,
)

_KILL_ALL_RE = re.compile(
    r'^(?:kill|terminate|stop)\s+all\s+(?:running\s+)?builds?$',
    re.IGNORECASE,
)

_KILL_BUILD_RE = re.compile(
    r'^(?:kill|terminate|stop)\s+(?:the\s+)?build(?:\s+(.+))?$',
    re.IGNORECASE,
)

_DELETE_CHAT_RE = re.compile(
    r'^(?:delete|clear)\s+(?:this\s+|the\s+)?(?:chat|thread|conversation)$',
    re.IGNORECASE,
)

_SWITCH_ASSISTANT_RE = re.compile(
    r'^(?:use|switch\s+(?:agent|assistant|model)\s+to|set\s+(?:default\s+)?(?:agent|assistant)\s+to)\s+(.+)$',
    re.IGNORECASE,
)

_SWITCH_PROJECT_RE = re.compile(
    r'^(?:switch\s+project\s+to|open\s+project|focus\s+project)\s+(.+)$',
    re.IGNORECASE,
)

_SWITCH_TO_RE = re.compile(r'^switch\s+to\s+(.+)$', re.IGNORECASE)

_PICK_OPTION_RE = re.compile(
    r'^(?:(?:pick|choose|select)\s+)?(?:option\s+|choice\s+)?'
    r'(1|2|3|4|5|one|two|three|four|five|first|second|third|fourth|fifth|1st|2nd|3rd|4th|5th)'
    r'(?:\s+option|\s+choice)?$',
    re.IGNORECASE,
)


@dataclass(frozen=True)
class WalkieCommand:
    kind: str
    target: str = ''
    destructive: bool = False


def normalize_utterance(text: str) -> str:
    """Strip wake words, politeness wrappers, and trailing punctuation."""
    s = ' '.join((text or '').strip().split())
    if not s:
        return ''
    s = _POLITE_PREFIX_RE.sub('', s).strip()
    s = _POLITE_SUFFIX_RE.sub('', s).strip()
    return s


def parse_confirmation(text: str) -> Optional[str]:
    """Return 'confirm' | 'deny' | None for a reply to a pending confirmation."""
    norm = normalize_utterance(text).lower()
    if norm in _CONFIRM_WORDS:
        return 'confirm'
    if norm in _DENY_WORDS:
        return 'deny'
    return None


def parse_instant_command(text: str) -> Optional[WalkieCommand]:
    """Match a deterministic zero-LLM Walkie-Talkie command, or return None.

    Returns None for any multi-clause or unrecognized phrasing so normal
    conversational prompts fall straight through to the Hypervisor LLM.
    """
    norm = normalize_utterance(text)
    if not norm or len(norm) > 96:
        return None
    if _TASKY_RE.search(norm):
        return None

    if _STATUS_RE.match(norm):
        return WalkieCommand(kind='status')

    if _REPEAT_RE.match(norm):
        return WalkieCommand(kind='repeat')

    if _KILL_ALL_RE.match(norm):
        return WalkieCommand(kind='kill_all_builds', destructive=True)

    m = _KILL_BUILD_RE.match(norm)
    if m:
        return WalkieCommand(
            kind='kill_build', target=(m.group(1) or '').strip(), destructive=True)

    if _DELETE_CHAT_RE.match(norm):
        return WalkieCommand(kind='delete_chat', destructive=True)

    m = _CONTINUE_RE.match(norm)
    if m:
        return WalkieCommand(kind='continue_build', target=(m.group(1) or '').strip())

    m = _SWITCH_ASSISTANT_RE.match(norm)
    if m:
        return WalkieCommand(kind='switch_assistant', target=m.group(1).strip())

    m = _SWITCH_PROJECT_RE.match(norm)
    if m:
        return WalkieCommand(kind='switch_project', target=m.group(1).strip())

    m = _SWITCH_TO_RE.match(norm)
    if m:
        target = m.group(1).strip()
        if target.lower() in ASSISTANT_ALIASES:
            return WalkieCommand(kind='switch_assistant', target=target)
        return WalkieCommand(kind='switch_target', target=target)

    m = _PICK_OPTION_RE.match(norm)
    if m:
        # Only treat bare "option N" / "pick option N" / "choose 1" as a choice
        # pick — a bare single word like "one" alone is too ambiguous unless the
        # phrase explicitly includes option/choice/pick/choose/select.
        low = norm.lower()
        if any(w in low for w in ('option', 'choice', 'pick', 'choose', 'select')):
            idx = _ORDINAL_MAP.get(m.group(1).lower())
            if idx is not None:
                return WalkieCommand(kind='pick_option', target=str(idx))

    return None


@dataclass
class PendingConfirmation:
    kind: str
    summary: str
    expires_at: float
    execute: Callable[[], str]


@dataclass
class InstantOutcome:
    """Result of executing or staging an instant command."""
    text: str
    command: str
    quick_replies: List[str]
    confirm_pending: bool = False
    forward_text: Optional[str] = None


def _match_by_name(items: List[Dict[str, Any]], query: str, *keys: str) -> Optional[Dict[str, Any]]:
    q = (query or '').strip().lower()
    if not q:
        return None
    for item in items:
        for k in keys:
            if str(item.get(k) or '').strip().lower() == q:
                return item
    for item in items:
        for k in keys:
            val = str(item.get(k) or '').strip().lower()
            if val and q in val:
                return item
    return None


class WalkieCommandRouter:
    """Executes zero-LLM instant voice commands and manages per-sender
    two-step confirmations for destructive actions (#1066)."""

    def __init__(
        self,
        *,
        list_tasks: Optional[Callable[[], List[Dict[str, Any]]]] = None,
        kill_task: Optional[Callable[[str], Any]] = None,
        continue_task: Optional[Callable[[str], Tuple[bool, str]]] = None,
        list_assistants: Optional[Callable[[], List[Dict[str, Any]]]] = None,
        set_default_assistant: Optional[Callable[[str], Tuple[bool, Optional[str]]]] = None,
        list_projects: Optional[Callable[[], List[Dict[str, Any]]]] = None,
        last_reply_getter: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
        clear_chat: Optional[Callable[[str], str]] = None,
        readonly_mode: bool = False,
        confirm_ttl: float = DEFAULT_CONFIRM_TTL,
        clock: Callable[[], float] = time.time,
    ):
        self._list_tasks = list_tasks
        self._kill_task = kill_task
        self._continue_task = continue_task
        self._list_assistants = list_assistants
        self._set_default_assistant = set_default_assistant
        self._list_projects = list_projects
        self._last_reply_getter = last_reply_getter
        self._clear_chat = clear_chat
        self.readonly_mode = readonly_mode
        self.confirm_ttl = confirm_ttl
        self._clock = clock
        self._lock = threading.Lock()
        self._pending: Dict[str, PendingConfirmation] = {}

    def has_pending_confirmation(self, identity: str) -> bool:
        """True when `identity` has a pending (even just-expired) confirmation."""
        with self._lock:
            return identity in self._pending

    def clear_pending(self, identity: str) -> None:
        with self._lock:
            self._pending.pop(identity, None)

    def handle_pending_only(self, identity: str, text: str) -> Optional[InstantOutcome]:
        """Resolve an active confirmation before gateway keyword routing.

        Returns an InstantOutcome if the user confirmed, cancelled, or replied
        to an expired confirmation; returns None (and clears the stale pending
        confirmation) if they moved on to a different request.
        """
        with self._lock:
            pending = self._pending.get(identity)
        if pending is None:
            return None

        reply = parse_confirmation(text)
        now = self._clock()
        if reply is None:
            # User moved on to a different command or prompt — drop the staged
            # confirmation so they are never stuck inside it.
            self.clear_pending(identity)
            return None

        self.clear_pending(identity)
        if reply == 'deny':
            return InstantOutcome(
                text='Cancelled.',
                command='cancel_confirm',
                quick_replies=[],
            )
        if now > pending.expires_at:
            return InstantOutcome(
                text='That confirmation expired. Repeat the command if you still want to run it.',
                command='confirm_expired',
                quick_replies=[],
            )
        try:
            outcome_text = pending.execute()
        except Exception as exc:
            outcome_text = f'Could not complete {pending.summary}: {exc}'
        return InstantOutcome(
            text=outcome_text,
            command=pending.kind,
            quick_replies=[],
        )

    def handle(self, identity: str, text: str) -> Optional[InstantOutcome]:
        """Parse and execute an instant command, or return None for LLM routing."""
        pending_res = self.handle_pending_only(identity, text)
        if pending_res is not None:
            return pending_res

        cmd = parse_instant_command(text)
        if cmd is None:
            return None

        if cmd.kind == 'status':
            return self._exec_status()
        if cmd.kind == 'repeat':
            return self._exec_repeat(identity)
        if cmd.kind == 'continue_build':
            return self._exec_continue(cmd.target)
        if cmd.kind == 'switch_assistant':
            return self._exec_switch_assistant(cmd.target)
        if cmd.kind == 'switch_project':
            return self._exec_switch_project(cmd.target)
        if cmd.kind == 'switch_target':
            return self._exec_switch_target(cmd.target)
        if cmd.kind == 'pick_option':
            return self._exec_pick_option(identity, int(cmd.target))
        if cmd.kind == 'kill_build':
            return self._stage_kill_build(identity, cmd.target)
        if cmd.kind == 'kill_all_builds':
            return self._stage_kill_all(identity)
        if cmd.kind == 'delete_chat':
            return self._stage_delete_chat(identity)
        return None

    # ── safe commands ────────────────────────────────────────────────────────

    def _exec_status(self) -> InstantOutcome:
        if self._list_tasks is None:
            return InstantOutcome(
                text='Build status is unavailable right now.',
                command='status',
                quick_replies=[],
            )
        tasks = self._list_tasks() or []
        running = [t for t in tasks if t.get('status') == 'running']
        waiting = [t for t in tasks if t.get('status') in ('waiting', 'waiting_input')]
        stopped = [t for t in tasks if t.get('status') in ('stopped', 'parked')]
        parts = []
        if running:
            names = ', '.join(t.get('name') or t.get('task_id', '?') for t in running[:3])
            suffix = f' and {len(running) - 3} more' if len(running) > 3 else ''
            parts.append(f'{len(running)} running ({names}{suffix})')
        if waiting:
            names = ', '.join(t.get('name') or t.get('task_id', '?') for t in waiting[:3])
            parts.append(f'{len(waiting)} waiting for input ({names})')
        if not parts:
            if stopped:
                text = f'No builds are running right now. {len(stopped)} stopped.'
            else:
                text = 'No builds are running right now.'
        else:
            text = 'Builds: ' + '; '.join(parts) + '.'
        replies = []
        if running:
            replies.append('Kill build')
        elif stopped:
            replies.append('Continue build')
        return InstantOutcome(text=text, command='status', quick_replies=replies)

    def _exec_repeat(self, identity: str) -> InstantOutcome:
        if self._last_reply_getter is None:
            return InstantOutcome(
                text='Nothing recent to repeat.',
                command='repeat',
                quick_replies=[],
            )
        last = self._last_reply_getter(identity)
        if not last or not (last.get('text') or '').strip():
            return InstantOutcome(
                text='Nothing recent to repeat.',
                command='repeat',
                quick_replies=[],
            )
        return InstantOutcome(
            text=str(last['text']).strip(),
            command='repeat',
            quick_replies=list(last.get('quick_replies') or []),
        )

    def _exec_continue(self, target: str) -> InstantOutcome:
        if self.readonly_mode:
            return InstantOutcome(
                text='This workspace is read-only.',
                command='continue_build',
                quick_replies=[],
            )
        if self._list_tasks is None or self._continue_task is None:
            return InstantOutcome(
                text='Resuming builds is unavailable right now.',
                command='continue_build',
                quick_replies=[],
            )
        tasks = self._list_tasks() or []
        resumable = [
            t for t in tasks
            if t.get('status') in ('stopped', 'parked', 'terminated', 'killed')
        ]
        if target:
            picked = _match_by_name(resumable, target, 'name', 'task_id')
            if not picked:
                return InstantOutcome(
                    text=f'No stopped build matching "{target}".',
                    command='continue_build',
                    quick_replies=[],
                )
        else:
            if not resumable:
                return InstantOutcome(
                    text='No stopped builds to continue.',
                    command='continue_build',
                    quick_replies=[],
                )
            picked = resumable[0]
        tid = picked.get('task_id') or picked.get('id', '')
        label = picked.get('name') or tid
        ok, detail = self._continue_task(tid)
        if not ok:
            return InstantOutcome(
                text=f'Could not continue {label}: {detail or "unknown error"}.',
                command='continue_build',
                quick_replies=[],
            )
        return InstantOutcome(
            text=f'Resumed build {label}.',
            command='continue_build',
            quick_replies=['Status'],
        )

    def _resolve_assistant_id(self, target: str) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
        q = (target or '').strip().lower()
        canonical = ASSISTANT_ALIASES.get(q, q)
        if self._list_assistants is None:
            return canonical, None
        avail = self._list_assistants() or []
        for a in avail:
            if (a.get('id') or '').lower() == canonical:
                return a['id'], a
        for a in avail:
            if (a.get('label') or '').lower() == q:
                return a['id'], a
        return canonical, None

    def _exec_switch_assistant(self, target: str) -> InstantOutcome:
        if self.readonly_mode:
            return InstantOutcome(
                text='This workspace is read-only.',
                command='switch_assistant',
                quick_replies=[],
            )
        if self._set_default_assistant is None:
            return InstantOutcome(
                text='Switching agents is unavailable right now.',
                command='switch_assistant',
                quick_replies=[],
            )
        aid, info = self._resolve_assistant_id(target)
        if info is not None and info.get('ready') is False:
            needs = info.get('needs') or 'an API key'
            return InstantOutcome(
                text=f'{info.get("label", aid)} needs {needs}. Add it in Settings first.',
                command='switch_assistant',
                quick_replies=[],
            )
        ok, err = self._set_default_assistant(aid or target)
        if not ok:
            return InstantOutcome(
                text=f'Could not switch to {target}: {err or "agent not available"}.',
                command='switch_assistant',
                quick_replies=[],
            )
        label = (info or {}).get('label') or aid
        return InstantOutcome(
            text=f'Switched default agent to {label}.',
            command='switch_assistant',
            quick_replies=[],
        )

    def _exec_switch_project(self, target: str) -> InstantOutcome:
        if self._list_projects is None:
            return InstantOutcome(
                text='Project list is unavailable right now.',
                command='switch_project',
                quick_replies=[],
            )
        projects = self._list_projects() or []
        picked = _match_by_name(projects, target, 'name', 'id')
        if not picked:
            names = ', '.join(p.get('name') or p.get('id', '?') for p in projects[:5])
            hint = f' Available projects: {names}.' if names else ''
            return InstantOutcome(
                text=f'No project matching "{target}".{hint}',
                command='switch_project',
                quick_replies=[],
            )
        name = picked.get('name') or picked.get('id')
        workdir = picked.get('workdir') or ''
        where = f' ({workdir})' if workdir else ''
        return InstantOutcome(
            text=f'Project {name}{where} is active — send your next request for it.',
            command='switch_project',
            quick_replies=['Status'],
        )

    def _exec_switch_target(self, target: str) -> InstantOutcome:
        # Try matching a ready assistant first, else fall back to project match.
        _, info = self._resolve_assistant_id(target)
        if info is not None:
            return self._exec_switch_assistant(target)
        if self._list_projects is not None:
            picked = _match_by_name(self._list_projects() or [], target, 'name', 'id')
            if picked is not None:
                return self._exec_switch_project(target)
        return self._exec_switch_assistant(target)

    def _exec_pick_option(self, identity: str, index: int) -> InstantOutcome:
        if self._last_reply_getter is None:
            return InstantOutcome(
                text='No recent options to pick from.',
                command='pick_option',
                quick_replies=[],
            )
        last = self._last_reply_getter(identity)
        options = list((last or {}).get('quick_replies') or [])
        if not options:
            return InstantOutcome(
                text='The last reply has no options to choose from.',
                command='pick_option',
                quick_replies=[],
            )
        if index < 1 or index > len(options):
            return InstantOutcome(
                text=f'There are only {len(options)} options available.',
                command='pick_option',
                quick_replies=options,
            )
        chosen = options[index - 1]
        return InstantOutcome(
            text=f'Selected option {index}: {chosen}.',
            command='pick_option',
            quick_replies=[],
            forward_text=chosen,
        )

    # ── destructive commands (two-step confirmation gate) ────────────────────

    def _stage(self, identity: str, kind: str, summary: str,
               prompt: str, execute: Callable[[], str]) -> InstantOutcome:
        if self.readonly_mode:
            return InstantOutcome(
                text='This workspace is read-only.',
                command=kind,
                quick_replies=[],
            )
        with self._lock:
            self._pending[identity] = PendingConfirmation(
                kind=kind,
                summary=summary,
                expires_at=self._clock() + self.confirm_ttl,
                execute=execute,
            )
        ttl_s = int(round(self.confirm_ttl))
        return InstantOutcome(
            text=f'{prompt} Say confirm or tap Confirm within {ttl_s} seconds.',
            command=kind,
            quick_replies=['Confirm', 'Cancel'],
            confirm_pending=True,
        )

    def _stage_kill_build(self, identity: str, target: str) -> InstantOutcome:
        if self._list_tasks is None or self._kill_task is None:
            return InstantOutcome(
                text='Stopping builds is unavailable right now.',
                command='kill_build',
                quick_replies=[],
            )
        tasks = self._list_tasks() or []
        running = [t for t in tasks if t.get('status') in ('running', 'waiting', 'waiting_input')]
        if not running:
            return InstantOutcome(
                text='No running builds to kill.',
                command='kill_build',
                quick_replies=[],
            )
        if target:
            picked = _match_by_name(running, target, 'name', 'task_id')
            if not picked:
                names = ', '.join(t.get('name') or t.get('task_id', '?') for t in running[:3])
                return InstantOutcome(
                    text=f'No running build matching "{target}". Running: {names}.',
                    command='kill_build',
                    quick_replies=[],
                )
        elif len(running) == 1:
            picked = running[0]
        else:
            names = ', '.join(t.get('name') or t.get('task_id', '?') for t in running[:4])
            return InstantOutcome(
                text=f'{len(running)} builds are running ({names}). Say "kill build <name>" or "kill all builds".',
                command='kill_build',
                quick_replies=['Kill all builds'],
            )
        tid = picked.get('task_id') or picked.get('id', '')
        label = picked.get('name') or tid

        def _do() -> str:
            self._kill_task(tid)
            return f'Killed build {label}.'

        return self._stage(
            identity, 'kill_build', f'killing build {label}',
            f'Confirm killing build {label}?', _do,
        )

    def _stage_kill_all(self, identity: str) -> InstantOutcome:
        if self._list_tasks is None or self._kill_task is None:
            return InstantOutcome(
                text='Stopping builds is unavailable right now.',
                command='kill_all_builds',
                quick_replies=[],
            )
        tasks = self._list_tasks() or []
        running = [t for t in tasks if t.get('status') in ('running', 'waiting', 'waiting_input')]
        if not running:
            return InstantOutcome(
                text='No running builds to kill.',
                command='kill_all_builds',
                quick_replies=[],
            )
        ids = [(t.get('task_id') or t.get('id', ''), t.get('name') or t.get('task_id', '?')) for t in running]

        def _do() -> str:
            for tid, _ in ids:
                self._kill_task(tid)
            return f'Killed {len(ids)} build{"s" if len(ids) != 1 else ""}.'

        return self._stage(
            identity, 'kill_all_builds', f'killing {len(ids)} running builds',
            f'Confirm killing all {len(ids)} running builds?', _do,
        )

    def _stage_delete_chat(self, identity: str) -> InstantOutcome:
        if self._clear_chat is None:
            return InstantOutcome(
                text='Clearing chat is unavailable right now.',
                command='delete_chat',
                quick_replies=[],
            )

        def _do() -> str:
            return self._clear_chat(identity)

        return self._stage(
            identity, 'delete_chat', 'clearing this chat',
            'Confirm clearing the current Walkie-Talkie chat?', _do,
        )
