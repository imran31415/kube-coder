"""High-level memory operations shared by HTTP API and MCP tools.

Phase 1 implements: validation, upsert/get/list/delete, history, refs,
hybrid FTS-based search with importance+recency boost, graph
create/walk, stats, and a top-K retrieval used by auto-injection.

All public methods are classmethods so callers (server.py threads,
mcp_memory.py main loop) don't need to share a single instance — they
share the underlying SQLite file via store.py.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import sys
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from . import store as _store
from .store import MemoryStore, DB_PATH
from .summarize import summarize as _summarize


# ───────────────────────────────────────────────────────────────────────────
# Exceptions
# ───────────────────────────────────────────────────────────────────────────

class MemoryError(Exception):
    """Base for memory-system errors. Always carries a stable error code."""

    code = 'memory_error'

    def __init__(self, message: str, *, code: Optional[str] = None):
        super().__init__(message)
        if code is not None:
            self.code = code


class NotFound(MemoryError):
    code = 'not_found'


class Conflict(MemoryError):
    code = 'conflict'


class ValidationError(MemoryError):
    code = 'validation'


# ───────────────────────────────────────────────────────────────────────────
# Validation
# ───────────────────────────────────────────────────────────────────────────

_NS_KEY_RE = re.compile(r'^[a-zA-Z0-9._-]{1,128}$')
_KIND_VALUES = {'semantic', 'episodic', 'procedural', 'preference'}
_RELATION_KIND_RE = re.compile(r'^[a-zA-Z0-9._:-]{1,64}$')
_MAX_VALUE_BYTES = 256 * 1024  # 256 KiB
_MAX_TAGS_BYTES = 1024

# Per-memory history is pruned to this many revisions on each write.
HISTORY_CAP_PER_MEMORY = 100

# ── Access trace (#955) ───────────────────────────────────────────────────
# How a memory was used. Only `inject` (handed to a Build or chat up front) and
# `recall` (an agent fetched it by name) count as use: they alone bump
# `access_count` and `last_accessed_at`, and `last_accessed_at` is what the
# search ranking reads as recency. A search listing a memory is not a use, and
# a person opening it in the dashboard must never change its rank.
VIAS = ('inject', 'recall', 'write', 'search_hit', 'view', 'feedback')
_RANKED_VIAS = frozenset({'inject', 'recall'})

# Order a memory is listed under when one Build used it several ways. `read`
# is a row written before #955 (no `via`), which can't be told apart.
_VIA_ORDER = ('inject', 'recall', 'write', 'feedback', 'read', 'search_hit', 'view')

# ── Feedback and review (#956) ────────────────────────────────────────────
# An agent rates a memory it used. The step moves `confidence`, which scales
# the memory's search score: one `wrong` halves it, two take it to zero.
# `stale` and `wrong` also raise the "needs review" flag (the review_*
# columns) until a person confirms the memory or it is rewritten.
FEEDBACK_STEPS = {'helpful': 0.1, 'stale': -0.25, 'wrong': -0.5}
_REVIEW_VERDICTS = frozenset({'stale', 'wrong'})
REVIEW_NOTE_MAX = 500

# Relation kind written by `supersede` (new memory -> the one it replaced).
SUPERSEDES = 'supersedes'

# Clears the review flag; used wherever a memory gets fresh content.
_CLEAR_REVIEW_SQL = ('review_verdict=NULL, review_note=NULL, '
                     'review_at=NULL, review_by=NULL')

# Trace rows are kept this long. A Build or chat active within the window
# keeps all of its rows, so a trace never half-vanishes (see prune_refs).
REFS_RETENTION_DAYS = 90

# The effective `via` of a stored row: legacy rows (NULL via) by access_kind.
_EFFECTIVE_VIA_SQL = ("COALESCE(r.via, CASE r.access_kind WHEN 'write' "
                      "THEN 'write' ELSE 'read' END)")


def query_hash(q: str) -> str:
    """Short, stable fingerprint of a search, so hits from the same search
    group together without storing the (possibly sensitive) text."""
    norm = ' '.join(str(q or '').lower().split())
    return hashlib.sha256(norm.encode('utf-8')).hexdigest()[:12]


def _log(msg: str) -> None:
    """One diagnostic line on stderr. Never stdout: in the memory MCP process
    stdout is the JSON-RPC channel."""
    try:
        print(f'[memory] {msg}', file=sys.stderr, flush=True)
    except Exception:
        pass


def _fold_uses(rows: Iterable[Any], key_of) -> List[Dict[str, Any]]:
    """Fold (key, ev, times, last_at) rows into one entry per key with a
    `uses` map and the leading `via` (first in _VIA_ORDER)."""
    folded: Dict[Any, Dict[str, Any]] = {}
    for r in rows:
        k = key_of(r)
        entry = folded.setdefault(k, {'uses': {}, 'last_at': 0.0, 'row': r})
        entry['uses'][r['ev']] = entry['uses'].get(r['ev'], 0) + int(r['times'])
        entry['last_at'] = max(entry['last_at'], float(r['last_at'] or 0))
    out = []
    for entry in folded.values():
        lead = next((v for v in _VIA_ORDER if v in entry['uses']), 'read')
        out.append({'row': entry['row'], 'via': lead,
                    'uses': entry['uses'], 'last_at': entry['last_at']})
    return out


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise ValidationError(msg)


# ── Namespace scoping (#359, widened in #593) ───────────────────────────────
# Injection used to retrieve from the whole workspace DB, so a `project.foo`
# memory could surface inside a `project.bar` chat whenever it out-scored the
# local ones — the token-inefficiency this fixes. A *root* matches itself plus
# everything nested under it, anchored on the '.' separator so `project.foo`
# matches `project.foo` and `project.foo.goals` but NOT `project.foobar`.
#
# A scope is a LIST of roots, not one (#593). Single-rooted scoping meant a chat
# filed into a project could no longer recall `user.*` — its own user's name,
# editor, working style — which #358 turned from a CTO-only quirk into everyday
# behaviour. Nothing errored; the agent was just quietly less informed.
_LIKE_ESCAPE = '\\'

# Roots every scoped retrieval reads from IN ADDITION to the caller's scope.
# `user` is the one namespace whose contents are true in every project by
# definition, so it is the only exception (#593). Read-side only: writes still
# default to the caller's own namespace (#358), so a project chat's new
# memories still land under `project.<id>`.
ALWAYS_IN_SCOPE_ROOTS: Tuple[str, ...] = ('user',)


def _like_escape(s: str) -> str:
    """Escape LIKE metacharacters. Namespaces admit `_` and `%` is possible via
    the API surface; unescaped, `project.foo_bar` would also match
    `project.fooXbar`. Paired with an explicit ESCAPE clause in the SQL."""
    return (s.replace(_LIKE_ESCAPE, _LIKE_ESCAPE * 2)
             .replace('%', _LIKE_ESCAPE + '%')
             .replace('_', _LIKE_ESCAPE + '_'))


def _ns_root_clause(root: str, col: str = 'namespace'):
    """(sql_clause, params) matching ONE namespace root — the root itself plus
    everything nested under it. (None, []) for an empty root."""
    root = (root or '').strip()
    if not root:
        return None, []
    return (f'({col} = ? OR {col} LIKE ? ESCAPE ?)',
            [root, _like_escape(root) + '.%', _LIKE_ESCAPE])


def _scope_roots(scope: str) -> List[str]:
    """The namespace roots a scoped retrieval reads from: the caller's own scope
    first, then ALWAYS_IN_SCOPE_ROOTS (#593). [] when unscoped, so unscoped
    callers keep workspace-global retrieval exactly as before."""
    scope = (scope or '').strip()
    if not scope:
        return []
    roots = [scope]
    for extra in ALWAYS_IN_SCOPE_ROOTS:
        # Skip a root the scope already covers, in either direction: scoping to
        # `user` or `user.preferences` must not OR in a redundant clause, and
        # must never WIDEN a deliberately narrow scope back out to all of
        # `user.*`.
        if (extra == scope or scope.startswith(extra + '.')
                or extra.startswith(scope + '.')):
            continue
        roots.append(extra)
    return roots


def _ns_scope_clause(scope: str, col: str = 'namespace'):
    """(sql_clause, params) restricting `col` to a namespace scope, or
    (None, []) when no scope is given (global retrieval — the default).

    Every retrieval path funnels through here — FTS, the LIKE degradation,
    _fetch_by_ids for vector-only hits, list, and top_for_prompt's
    stopword-only fallback — so they widen together and none can be left
    behind on the single-rooted rule (#593)."""
    roots = _scope_roots(scope)
    if not roots:
        return None, []
    parts: List[str] = []
    params: List[Any] = []
    for root in roots:
        clause, p = _ns_root_clause(root, col)
        parts.append(clause)
        params.extend(p)
    return '(' + ' OR '.join(parts) + ')', params


def _in_ns_root(namespace: str, root: str) -> bool:
    """Python mirror of _ns_root_clause, for ranking decisions taken on rows
    already loaded (see search's tiebreak)."""
    root = (root or '').strip()
    ns = namespace or ''
    return bool(root) and (ns == root or ns.startswith(root + '.'))


def _validate_ns_key(namespace: str, key: str) -> None:
    _require(isinstance(namespace, str) and _NS_KEY_RE.match(namespace),
             'namespace must match [a-zA-Z0-9._-]{1,128}')
    _require(isinstance(key, str) and _NS_KEY_RE.match(key),
             'key must match [a-zA-Z0-9._-]{1,128}')


def _validate_value(value: str) -> None:
    _require(isinstance(value, str), 'value must be a string')
    _require(len(value.encode('utf-8')) <= _MAX_VALUE_BYTES,
             f'value exceeds {_MAX_VALUE_BYTES} bytes')


def _validate_tags(tags: str) -> None:
    _require(isinstance(tags, str), 'tags must be a string')
    _require(len(tags.encode('utf-8')) <= _MAX_TAGS_BYTES,
             f'tags exceed {_MAX_TAGS_BYTES} bytes')


def _validate_kind(kind: str) -> None:
    _require(kind in _KIND_VALUES,
             f"kind must be one of {sorted(_KIND_VALUES)}")


def _clamp01(x: float, *, name: str) -> float:
    _require(isinstance(x, (int, float)), f'{name} must be a number')
    if x < 0.0:
        return 0.0
    if x > 1.0:
        return 1.0
    return float(x)


# ───────────────────────────────────────────────────────────────────────────
# Row helpers
# ───────────────────────────────────────────────────────────────────────────

def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    # Sort tags as a list for clients while preserving comma-separated wire
    # form in the DB (UI expects free-text). Don't drop empty tags entirely.
    if 'tags' in d and isinstance(d['tags'], str):
        d['tags_list'] = [t for t in (s.strip() for s in d['tags'].split(',')) if t]
    return d


def _confidence(row: Dict[str, Any]) -> float:
    """A row's confidence for ranking. A missing value counts as full trust;
    0.0 is a real value and must stay 0.0, so never `or 1.0`."""
    value = row.get('confidence')
    return 1.0 if value is None else float(value)


def _row_summary(row: Any) -> Optional[str]:
    """The derived summary on a row, or None. Tolerates rows read before the
    v3 migration added the column (#359) — sqlite3.Row raises on unknown keys."""
    try:
        return row['summary']
    except (IndexError, KeyError):
        return None


def injection_text(entry: Dict[str, Any]) -> str:
    """The text to inject for a memory: its write-time summary when one exists,
    else the full value (#359). Short memories have no summary and are injected
    verbatim — only long ones were ever the problem."""
    return (entry.get('summary') or entry.get('value') or '').strip()


def _normalize_tags(tags: Optional[str]) -> str:
    if not tags:
        return ''
    # Trim and deduplicate while preserving the original comma-separated form.
    parts = [t.strip() for t in tags.split(',')]
    seen = set()
    out = []
    for p in parts:
        if not p or p in seen:
            continue
        seen.add(p)
        out.append(p)
    return ','.join(out)


def _enqueue_embedding(c: sqlite3.Connection, memory_id: int, now: float) -> None:
    """Mark a memory as needing (re-)embedding. Idempotent per memory (#597).

    THIS FUNCTION IS THE BOUND. The queue is a boolean per memory, not a log of
    edits — a memory edited 20 times needs embedding once. Previously every
    write inserted a new row, and since the worker only runs when an embedding
    provider is configured (the non-default), nothing drained them on most
    workspaces and the table grew forever on the PVC.

    Enforced here in code rather than by a UNIQUE(memory_id) constraint, on
    purpose: the constraint would be a one-way door that breaks older code on
    an image rollback (see `store._migration_004` for the full reasoning). The
    cost of keeping it in code is that this is the single place the invariant
    lives, so both call sites must go through it — hence one helper, not two
    inlined statements.

    Safe without the constraint because every caller runs inside
    `MemoryStore.tx()`, i.e. BEGIN IMMEDIATE, which SQLite grants to exactly
    one writer at a time. No other writer can insert a row for this memory
    between the UPDATE and the INSERT.

    Where duplicates already exist — a not-yet-migrated DB, or rows written by
    an older image during a rollback window — the UPDATE matches all of them,
    so the queue stops GROWING. It does not collapse them: that is migration
    004's job, and `_load_pending_batch` folds them meanwhile.

    `attempts`/`last_error` reset on re-enqueue: a fresh edit is a fresh
    attempt, and carrying a stale error forward would count against
    MAX_ATTEMPTS and suppress a retry that deserves to happen.
    """
    cur = c.execute(
        'UPDATE embeddings_pending '
        '   SET enqueued_at=?, attempts=0, last_error=NULL '
        ' WHERE memory_id=?',
        (now, memory_id),
    )
    if cur.rowcount == 0:
        c.execute(
            'INSERT INTO embeddings_pending (memory_id, enqueued_at) '
            'VALUES (?, ?)',
            (memory_id, now),
        )


# ───────────────────────────────────────────────────────────────────────────
# MemoryManager
# ───────────────────────────────────────────────────────────────────────────

class MemoryManager:
    """High-level operations. Stateless; all classmethods."""

    _store: Optional[MemoryStore] = None

    @classmethod
    def store(cls) -> MemoryStore:
        if cls._store is None:
            # load_vec is best-effort: harmless when the sqlite-vec extension
            # is absent (Phase-1 / CI), and lets search() read vec_memories
            # when it is present (Phase-2).
            cls._store = MemoryStore(DB_PATH, load_vec=True)
        return cls._store

    # ── Writes ────────────────────────────────────────────────────────────

    @classmethod
    def upsert(
        cls,
        *,
        namespace: str,
        key: str,
        value: str,
        kind: str = 'semantic',
        tags: str = '',
        importance: float = 0.5,
        confidence: float = 1.0,
        source: str = '',
        expires_at: Optional[float] = None,
    ) -> Dict[str, Any]:
        args = cls._upsert_args(
            namespace=namespace, key=key, value=value, kind=kind, tags=tags,
            importance=importance, confidence=confidence, source=source,
            expires_at=expires_at)
        with cls.store().tx() as c:
            mem_id = cls._upsert_tx(c, args, time.time())
            row = c.execute('SELECT * FROM memories WHERE id=?', (mem_id,)).fetchone()
        return _row_to_dict(row)

    @staticmethod
    def _upsert_args(*, namespace: str, key: str, value: str, kind: str,
                     tags: str, importance: float, confidence: float,
                     source: str, expires_at: Optional[float]) -> Dict[str, Any]:
        """Validate and normalise an upsert, outside any transaction (so a bad
        argument never opens one). Raises ValidationError."""
        _validate_ns_key(namespace, key)
        _validate_value(value)
        _validate_tags(tags)
        _validate_kind(kind)
        return {
            'namespace': namespace, 'key': key, 'value': value, 'kind': kind,
            'tags': _normalize_tags(tags),
            'importance': _clamp01(importance, name='importance'),
            'confidence': _clamp01(confidence, name='confidence'),
            'source': source or '',
            'expires_at': expires_at,
            # Write-time summarization (#359): condense long values ONCE here
            # so injection has something short to show, instead of
            # hard-cutting the value mid-sentence on every prompt. `value`
            # itself is stored untouched; this is a derived column.
            # Best-effort by construction: summarize() swallows failures and
            # returns None, and NULL means readers fall back to the value.
            'summary': _summarize(value),
        }

    @classmethod
    def _upsert_tx(cls, c: sqlite3.Connection, a: Dict[str, Any], now: float) -> int:
        """Create or rewrite one memory inside the caller's transaction, from
        `_upsert_args` output. Returns the memory id.

        A rewrite is new content, so it also clears the review flag (#956);
        `confidence` is whatever the caller passed (1.0 by default)."""
        existing = c.execute(
            'SELECT id, version FROM memories WHERE namespace=? AND key=?',
            (a['namespace'], a['key']),
        ).fetchone()

        if existing is None:
            cur = c.execute(
                'INSERT INTO memories ('
                '  namespace, key, value, summary, kind, tags, importance,'
                '  confidence, source, created_at, updated_at, version, expires_at'
                ') VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (a['namespace'], a['key'], a['value'], a['summary'], a['kind'],
                 a['tags'], a['importance'], a['confidence'], a['source'],
                 now, now, 1, a['expires_at']),
            )
            mem_id = cur.lastrowid
            version = 1
            op = 'create'
        else:
            mem_id = existing['id']
            version = int(existing['version']) + 1
            # summary is recomputed from the new value every time, so it can
            # never go stale relative to the text it describes.
            c.execute(
                'UPDATE memories SET'
                '  value=?, summary=?, kind=?, tags=?, importance=?, confidence=?,'
                '  source=?, updated_at=?, version=?, expires_at=?,'
                f'  deleted_at=NULL, {_CLEAR_REVIEW_SQL}'
                ' WHERE id=?',
                (a['value'], a['summary'], a['kind'], a['tags'], a['importance'],
                 a['confidence'], a['source'], now, version, a['expires_at'],
                 mem_id),
            )
            op = 'update'

        c.execute(
            'INSERT INTO memory_history ('
            '  memory_id, version, value, tags, importance, confidence,'
            '  updated_at, updated_by, op'
            ') VALUES (?,?,?,?,?,?,?,?,?)',
            (mem_id, version, a['value'], a['tags'], a['importance'],
             a['confidence'], now, a['source'] or 'unknown', op),
        )

        # Enqueue an embedding refresh; harmless in Phase 1 (worker absent).
        _enqueue_embedding(c, mem_id, now)

        cls._prune_history(c, mem_id)
        return mem_id

    @classmethod
    def update_partial(
        cls,
        *,
        namespace: str,
        key: str,
        value: Optional[str] = None,
        tags: Optional[str] = None,
        kind: Optional[str] = None,
        importance: Optional[float] = None,
        confidence: Optional[float] = None,
        expires_at: Optional[float] = None,
        source: str = '',
    ) -> Dict[str, Any]:
        _validate_ns_key(namespace, key)
        if value is not None:
            _validate_value(value)
        if tags is not None:
            _validate_tags(tags)
            tags = _normalize_tags(tags)
        if kind is not None:
            _validate_kind(kind)
        if importance is not None:
            importance = _clamp01(importance, name='importance')
        if confidence is not None:
            confidence = _clamp01(confidence, name='confidence')
        now = time.time()

        with cls.store().tx() as c:
            row = cls._live_row(c, namespace, key)

            # New text is new content: it clears the review flag and, unless
            # the caller set a confidence, restores full trust (#956). A
            # metadata-only edit (tags, importance...) leaves both alone.
            value_changed = value is not None and value != row['value']
            new_value = value if value is not None else row['value']
            new_kind = kind if kind is not None else row['kind']
            new_tags = tags if tags is not None else row['tags']
            new_imp = importance if importance is not None else row['importance']
            if confidence is not None:
                new_conf = confidence
            else:
                new_conf = 1.0 if value_changed else row['confidence']
            new_exp = expires_at if expires_at is not None else row['expires_at']
            version = int(row['version']) + 1
            # Recompute the derived summary whenever the value changes (#359);
            # leave it untouched on metadata-only edits so we don't churn it.
            new_summary = (_summarize(new_value) if value is not None
                           else _row_summary(row))
            clear_review = f', {_CLEAR_REVIEW_SQL}' if value_changed else ''

            c.execute(
                'UPDATE memories SET'
                '  value=?, summary=?, kind=?, tags=?, importance=?, confidence=?,'
                f'  source=?, updated_at=?, version=?, expires_at=?{clear_review}'
                ' WHERE id=?',
                (new_value, new_summary, new_kind, new_tags, new_imp, new_conf,
                 source or row['source'], now, version, new_exp, row['id']),
            )
            c.execute(
                'INSERT INTO memory_history ('
                '  memory_id, version, value, tags, importance, confidence,'
                '  updated_at, updated_by, op'
                ') VALUES (?,?,?,?,?,?,?,?,?)',
                (row['id'], version, new_value, new_tags, new_imp, new_conf,
                 now, source or 'unknown', 'update'),
            )
            if value is not None or tags is not None:
                _enqueue_embedding(c, row['id'], now)
            cls._prune_history(c, row['id'])
            updated = c.execute('SELECT * FROM memories WHERE id=?', (row['id'],)).fetchone()
        return _row_to_dict(updated)

    @classmethod
    def soft_delete(cls, *, namespace: str, key: str, source: str = '') -> Dict[str, Any]:
        _validate_ns_key(namespace, key)
        with cls.store().tx() as c:
            row = cls._live_row(c, namespace, key)
            cls._soft_delete_tx(c, row, source, time.time())
            updated = c.execute('SELECT * FROM memories WHERE id=?', (row['id'],)).fetchone()
        return _row_to_dict(updated)

    @staticmethod
    def _live_row(c: sqlite3.Connection, namespace: str, key: str) -> sqlite3.Row:
        """The live (not soft-deleted) row at namespace/key, or NotFound."""
        row = c.execute(
            'SELECT * FROM memories WHERE namespace=? AND key=? AND deleted_at IS NULL',
            (namespace, key),
        ).fetchone()
        if row is None:
            raise NotFound(f'no memory at {namespace}/{key}')
        return row

    @staticmethod
    def _soft_delete_tx(c: sqlite3.Connection, row: sqlite3.Row, source: str,
                        now: float) -> None:
        """Tombstone `row` inside the caller's transaction, with a history row."""
        version = int(row['version']) + 1
        c.execute(
            'UPDATE memories SET deleted_at=?, updated_at=?, version=? WHERE id=?',
            (now, now, version, row['id']),
        )
        c.execute(
            'INSERT INTO memory_history ('
            '  memory_id, version, value, tags, importance, confidence,'
            '  updated_at, updated_by, op'
            ') VALUES (?,?,?,?,?,?,?,?,?)',
            (row['id'], version, row['value'], row['tags'],
             row['importance'], row['confidence'],
             now, source or 'unknown', 'delete'),
        )

    # ── Feedback, review and supersede (#956) ─────────────────────────────

    @classmethod
    def feedback(cls, *, namespace: str, key: str, verdict: str,
                 note: Optional[str] = None, ref_kind: str, ref_id: str
                 ) -> Dict[str, Any]:
        """Record an agent's rating of a memory it used, in one transaction:

        - move `confidence` by FEEDBACK_STEPS[verdict], clamped to 0..1;
        - for `stale`/`wrong`, raise the review flag with the note and who
          flagged it (the latest report wins);
        - write a `feedback` trace row (not a ranked use: no access bump).

        `helpful` never clears an open flag: only a person ("Looks right") or
        new content does. Content and `updated_at` are untouched, so a rating
        is not an edit. Raises ValidationError or NotFound.
        """
        _validate_ns_key(namespace, key)
        _require(isinstance(verdict, str) and verdict in FEEDBACK_STEPS,
                 'verdict must be one of: ' + ', '.join(FEEDBACK_STEPS))
        _require(note is None or isinstance(note, str), 'note must be a string')
        note = (note or '').strip()
        _require(len(note) <= REVIEW_NOTE_MAX,
                 f'note is longer than {REVIEW_NOTE_MAX} characters')
        now = time.time()
        with cls.store().tx() as c:
            row = cls._live_row(c, namespace, key)
            conf = round(min(1.0, max(0.0, _confidence(dict(row))
                                      + FEEDBACK_STEPS[verdict])), 4)
            if verdict in _REVIEW_VERDICTS:
                c.execute(
                    'UPDATE memories SET confidence=?, review_verdict=?, '
                    '  review_note=?, review_at=?, review_by=? WHERE id=?',
                    (conf, verdict, note or None, now, f'{ref_kind}:{ref_id}',
                     row['id']),
                )
            else:
                c.execute('UPDATE memories SET confidence=? WHERE id=?',
                          (conf, row['id']))
            cls._insert_ref(c, row['id'], ref_kind, ref_id, 'feedback', now)
            updated = c.execute('SELECT * FROM memories WHERE id=?', (row['id'],)).fetchone()
        _log(f'feedback {verdict} on {namespace}/{key} from {ref_kind}:{ref_id}; '
             f'confidence {_confidence(dict(row))} -> {conf}')
        return _row_to_dict(updated)

    @classmethod
    def resolve_review(cls, *, namespace: str, key: str, source: str = ''
                       ) -> Dict[str, Any]:
        """A person confirmed a flagged memory is still right: clear the flag
        and restore full trust. Safe to repeat. Raises NotFound."""
        _validate_ns_key(namespace, key)
        with cls.store().tx() as c:
            row = cls._live_row(c, namespace, key)
            c.execute(f'UPDATE memories SET confidence=1.0, {_CLEAR_REVIEW_SQL} '
                      'WHERE id=?', (row['id'],))
            updated = c.execute('SELECT * FROM memories WHERE id=?', (row['id'],)).fetchone()
        _log(f'review cleared on {namespace}/{key} by {source or "unknown"} '
             f'(was {row["review_verdict"] or "not flagged"})')
        return _row_to_dict(updated)

    @staticmethod
    def parse_supersedes(value: Any) -> Optional[Tuple[str, str]]:
        """A `supersedes` argument (MCP or HTTP) as (namespace, key); None
        when absent. An object, not "ns.key": a namespace and a key may both
        contain dots, so the string form cannot be split reliably. Raises
        ValidationError."""
        if value is None:
            return None
        _require(isinstance(value, dict)
                 and isinstance(value.get('namespace'), str)
                 and isinstance(value.get('key'), str),
                 'supersedes must be an object: {"namespace": "...", "key": "..."}')
        return value['namespace'], value['key']

    @classmethod
    def supersede(
        cls,
        *,
        old_namespace: str,
        old_key: str,
        namespace: str,
        key: str,
        value: str,
        kind: str = 'semantic',
        tags: str = '',
        importance: float = 0.5,
        expires_at: Optional[float] = None,
        source: str = '',
    ) -> Dict[str, Any]:
        """Write a memory that replaces another, atomically: upsert the new
        one, link new -> old as `supersedes`, soft-delete the old one. All
        three happen or none do.

        Returns the new row plus `superseded: {namespace, key}`. Raises
        ValidationError (bad arguments, or a memory replacing itself) or
        NotFound (the old memory is missing or already deleted).
        """
        _validate_ns_key(old_namespace, old_key)
        args = cls._upsert_args(
            namespace=namespace, key=key, value=value, kind=kind, tags=tags,
            importance=importance, confidence=1.0, source=source,
            expires_at=expires_at)
        _require((old_namespace, old_key) != (namespace, key),
                 'a memory cannot replace itself')
        now = time.time()
        with cls.store().tx() as c:
            old = c.execute(
                'SELECT * FROM memories WHERE namespace=? AND key=? '
                'AND deleted_at IS NULL', (old_namespace, old_key)).fetchone()
            if old is None:
                raise NotFound(f'the memory to replace ({old_namespace}/{old_key}) '
                               'does not exist or was already deleted')
            new_id = cls._upsert_tx(c, args, now)
            cls._link_tx(c, new_id, old['id'], SUPERSEDES, 1.0, source, now,
                         exist_ok=True)
            cls._soft_delete_tx(c, old, source, now)
            row = c.execute('SELECT * FROM memories WHERE id=?', (new_id,)).fetchone()
        _log(f'{namespace}/{key} superseded {old_namespace}/{old_key} '
             f'(by {source or "unknown"})')
        out = _row_to_dict(row)
        out['superseded'] = {'namespace': old_namespace, 'key': old_key}
        return out

    @classmethod
    def replaced_by(cls, *, namespace: str, key: str) -> Optional[Dict[str, str]]:
        """The live memory that superseded namespace/key, as {namespace, key},
        or None. Only adds a hint to a "not found", so it never raises."""
        try:
            _validate_ns_key(namespace, key)
            with cls.store().conn() as c:
                row = c.execute(
                    'SELECT n.namespace, n.key FROM relations r '
                    '  JOIN memories o ON o.id = r.dst_id '
                    '  JOIN memories n ON n.id = r.src_id '
                    ' WHERE r.kind = ? AND o.namespace = ? AND o.key = ? '
                    '   AND n.deleted_at IS NULL '
                    ' ORDER BY r.created_at DESC LIMIT 1',
                    (SUPERSEDES, namespace, key)).fetchone()
        except Exception as e:
            _log(f'replaced_by {namespace}/{key} failed: {e}')
            return None
        return {'namespace': row['namespace'], 'key': row['key']} if row else None

    @staticmethod
    def _insert_ref(c: sqlite3.Connection, memory_id: int, ref_kind: str,
                    ref_id: str, via: str, now: float, *,
                    hit_rank: Optional[int] = None,
                    q_hash: Optional[str] = None) -> None:
        """One trace row inside the caller's transaction. Only _RANKED_VIAS
        bump access_count / last_accessed_at (#955). `access_kind` stays
        read/write so rolled-back code reads the row correctly."""
        c.execute(
            'INSERT INTO memory_refs (memory_id, ref_kind, ref_id, '
            '  access_kind, at, via, hit_rank, query_hash) '
            'VALUES (?,?,?,?,?,?,?,?)',
            (memory_id, ref_kind, ref_id, 'write' if via == 'write' else 'read',
             now, via, hit_rank, q_hash),
        )
        if via in _RANKED_VIAS:
            c.execute(
                'UPDATE memories SET last_accessed_at=?, '
                '  access_count=access_count+1 WHERE id=?',
                (now, memory_id),
            )

    @classmethod
    def _prune_history(cls, c: sqlite3.Connection, memory_id: int) -> None:
        c.execute(
            'DELETE FROM memory_history WHERE memory_id=? AND id NOT IN ('
            '  SELECT id FROM memory_history WHERE memory_id=? '
            '  ORDER BY version DESC LIMIT ?'
            ')',
            (memory_id, memory_id, HISTORY_CAP_PER_MEMORY),
        )

    # ── Reads ─────────────────────────────────────────────────────────────

    @classmethod
    def get(cls, *, namespace: str, key: str, include_deleted: bool = False
            ) -> Optional[Dict[str, Any]]:
        _validate_ns_key(namespace, key)
        with cls.store().conn() as c:
            q = 'SELECT * FROM memories WHERE namespace=? AND key=?'
            params: List[Any] = [namespace, key]
            if not include_deleted:
                # Filter soft-deleted AND TTL-expired in the same gate so
                # callers that want the canonical "live" view get it.
                q += ' AND deleted_at IS NULL AND (expires_at IS NULL OR expires_at > ?)'
                params.append(time.time())
            row = c.execute(q, params).fetchone()
        return _row_to_dict(row) if row else None

    @classmethod
    def list(
        cls,
        *,
        namespace: Optional[str] = None,
        kind: Optional[str] = None,
        q: Optional[str] = None,
        limit: int = 500,
        include_deleted: bool = False,
        namespace_scope: Optional[str] = None,
        needs_review: bool = False,
    ) -> List[Dict[str, Any]]:
        """Memories, newest first. `needs_review` keeps only those an agent
        flagged stale or wrong (#956): a rating does not change updated_at,
        so a flagged old memory can sit far below the first page."""
        limit = max(1, min(int(limit), 100000))
        if q:
            return cls.search(q=q, namespaces=[namespace] if namespace else None,
                              kinds=[kind] if kind else None, limit=limit,
                              namespace_scope=namespace_scope)
        clauses = []
        params: List[Any] = []
        if needs_review:
            clauses.append('review_verdict IS NOT NULL')
        if not include_deleted:
            clauses.append('deleted_at IS NULL')
            clauses.append('(expires_at IS NULL OR expires_at > ?)')
            params.append(time.time())
        if namespace:
            clauses.append('namespace=?')
            params.append(namespace)
        scope_clause, scope_params = _ns_scope_clause(namespace_scope)
        if scope_clause:
            clauses.append(scope_clause)
            params.extend(scope_params)
        if kind:
            clauses.append('kind=?')
            params.append(kind)
        where = ('WHERE ' + ' AND '.join(clauses)) if clauses else ''
        params.append(limit)
        with cls.store().conn() as c:
            rows = c.execute(
                f'SELECT * FROM memories {where} ORDER BY updated_at DESC LIMIT ?',
                params,
            ).fetchall()
        return [_row_to_dict(r) for r in rows]

    @classmethod
    def history(cls, *, namespace: str, key: str, limit: int = 100
                ) -> List[Dict[str, Any]]:
        _validate_ns_key(namespace, key)
        limit = max(1, min(int(limit), HISTORY_CAP_PER_MEMORY))
        with cls.store().conn() as c:
            row = c.execute(
                'SELECT id FROM memories WHERE namespace=? AND key=?',
                (namespace, key),
            ).fetchone()
            if row is None:
                return []
            rows = c.execute(
                'SELECT * FROM memory_history WHERE memory_id=? '
                'ORDER BY version DESC LIMIT ?',
                (row['id'], limit),
            ).fetchall()
        return [dict(r) for r in rows]

    @classmethod
    def refs(cls, *, namespace: str, key: str, limit: int = 100
             ) -> List[Dict[str, Any]]:
        _validate_ns_key(namespace, key)
        limit = max(1, min(int(limit), 500))
        with cls.store().conn() as c:
            row = c.execute(
                'SELECT id FROM memories WHERE namespace=? AND key=?',
                (namespace, key),
            ).fetchone()
            if row is None:
                return []
            rows = c.execute(
                'SELECT * FROM memory_refs WHERE memory_id=? '
                'ORDER BY at DESC LIMIT ?',
                (row['id'], limit),
            ).fetchall()
        return [dict(r) for r in rows]

    @classmethod
    def recall_counts(cls, *, limit: int = 10) -> List[Dict[str, Any]]:
        """Most-recalled memories (product metrics #363). Every memory carries a
        maintained ``access_count``, bumped only when an agent recalls it or is
        handed it (#955: not by searches or dashboard views; see log_refs), so
        this is a cheap top-N query with no scan of the ref-log. Counts from
        before #955 still include those older reads. Returns
        [{namespace, key, count, last_accessed_at}] ordered by recall count,
        most-recent access as the tiebreak. Never raises — a metrics read must
        not perturb the app."""
        limit = max(1, min(int(limit), 100))
        try:
            with cls.store().conn() as c:
                rows = c.execute(
                    'SELECT namespace, key, access_count, last_accessed_at '
                    '  FROM memories '
                    ' WHERE deleted_at IS NULL AND access_count > 0 '
                    ' ORDER BY access_count DESC, last_accessed_at DESC LIMIT ?',
                    (limit,),
                ).fetchall()
            return [{'namespace': r['namespace'], 'key': r['key'],
                     'count': int(r['access_count'] or 0),
                     'last_accessed_at': r['last_accessed_at']} for r in rows]
        except sqlite3.Error:
            return []

    # ── Search (Phase 1: FTS + scoring) ───────────────────────────────────

    @classmethod
    def search(
        cls,
        *,
        q: str,
        kinds: Optional[Iterable[str]] = None,
        namespaces: Optional[Iterable[str]] = None,
        namespace_scope: Optional[str] = None,
        limit: int = 25,
    ) -> List[Dict[str, Any]]:
        """Hybrid keyword + semantic search.

        FTS5 is always run. When the sqlite-vec extension, the vec_memories
        table, and an embedding provider are all available (Phase 2), a vector
        KNN pass is fused with the FTS results via normalized reciprocal-rank
        fusion (RRF). When any of those is missing the method degrades to the
        Phase-1 FTS-only ranking with identical output — so behavior is
        unchanged on deployments without embeddings configured.

        `namespaces` is an exact-match allow-list; `namespace_scope` (#359) is a
        namespace ROOT that also matches everything nested under it, plus
        ALWAYS_IN_SCOPE_ROOTS (#593). Both are applied on every retrieval path —
        FTS, the LIKE degradation, and the vector-only hits loaded by
        _fetch_by_ids — so a high-scoring out-of-scope memory can never be fused
        back in. Relevance still leads the ranking (a project chat asking "what
        did I say my name was" must be able to reach `user.name`); the caller's
        own scope only wins TIES against the always-included roots.
        """
        limit = max(1, min(int(limit), 200))
        if not q or not q.strip():
            return []
        fts_q = _build_fts_query(q)
        now = time.time()
        clauses = ['m.deleted_at IS NULL',
                   '(m.expires_at IS NULL OR m.expires_at > ?)']
        kinds = [k for k in (kinds or []) if k]
        namespaces = [n for n in (namespaces or []) if n]
        if namespaces:
            clauses.append('m.namespace IN (' + ','.join('?' * len(namespaces)) + ')')
        scope_clause, scope_params = _ns_scope_clause(namespace_scope, 'm.namespace')
        if scope_clause:
            clauses.append(scope_clause)
        if kinds:
            clauses.append('m.kind IN (' + ','.join('?' * len(kinds)) + ')')
        where = ' AND '.join(clauses)

        # Param order matches the SQL/clause order above: MATCH ?, expires-at-now,
        # namespaces, scope, kinds, LIMIT.
        params: List[Any] = [fts_q, now, *namespaces, *scope_params, *kinds, limit * 4]

        sql = f"""
            SELECT m.*, bm25(memories_fts) AS fts_rank
            FROM memories_fts
            JOIN memories m ON m.id = memories_fts.rowid
            WHERE memories_fts MATCH ? AND {where}
            ORDER BY fts_rank LIMIT ?
        """
        with cls.store().conn() as c:
            try:
                rows = c.execute(sql, params).fetchall()
            except sqlite3.OperationalError as e:
                # Malformed FTS query (e.g. stray operator) — degrade to LIKE.
                if 'malformed MATCH' in str(e) or 'fts5' in str(e).lower():
                    rows = cls._search_like(c, q, namespaces, kinds, limit * 4,
                                            namespace_scope=namespace_scope)
                else:
                    raise

            fts_dicts = [dict(r) for r in rows]
            # FTS candidates, best-first (bm25: lower = better).
            fts_ranked = sorted(fts_dicts, key=lambda r: (r.get('fts_rank') or 0.0))
            fts_ids = [int(r['id']) for r in fts_ranked]

            # Vector pass — returns memory_ids best-first, or [] when vectors
            # are unavailable. Kept behind a seam so it can be tested without
            # the extension and so failures never break keyword search.
            vec_ids = cls._vector_search(c, q, namespaces, kinds, limit * 4)

            # Load any vector-only hits (not already in the FTS set) while the
            # connection is still open, honoring the same ns/kind/expiry gate.
            by_id: Dict[int, Dict[str, Any]] = {int(r['id']): r for r in fts_dicts}
            if vec_ids:
                missing = [mid for mid in vec_ids if mid not in by_id]
                for r in cls._fetch_by_ids(c, missing, namespaces, kinds, now,
                                           namespace_scope=namespace_scope):
                    by_id[int(r['id'])] = r

        # Ties go to the caller's own scope rather than to the always-included
        # roots (#593), so a project fact and a generic user preference of equal
        # score don't fight over an injection slot at insertion-order's whim.
        # Constant (and therefore a no-op) for unscoped retrieval.
        def _tiebreak(row):
            return 0 if _in_ns_root(row.get('namespace'),
                                    (namespace_scope or '').strip()) else 1

        if not vec_ids:
            # Phase-1 path, unchanged: weighted FTS + importance + recency.
            scored = [(cls._rerank_score(r, now), r) for r in fts_dicts]
            scored.sort(key=lambda t: (-t[0], _tiebreak(t[1])))
            out = []
            for score, r in scored[:limit]:
                r['_score'] = round(score, 4)
                out.append(_row_to_dict_from_dict(r))
            return out

        # Phase-2 path: fuse the two rank orders, then blend with a light
        # importance/recency nudge so _score stays in the same band callers
        # (e.g. top_for_prompt's min_score) already expect.
        rrf = _rrf_fuse(fts_ids, [m for m in vec_ids if m in by_id])
        if rrf:
            rrf_max = max(rrf.values())
        else:
            rrf_max = 1.0
        scored = []
        for mid, row in by_id.items():
            rrf_norm = (rrf.get(mid, 0.0) / rrf_max) if rrf_max else 0.0
            scored.append((cls._fused_score(row, rrf_norm, now), row))
        scored.sort(key=lambda t: (-t[0], _tiebreak(t[1])))
        out = []
        for score, r in scored[:limit]:
            r['_score'] = round(score, 4)
            out.append(_row_to_dict_from_dict(r))
        return out

    # ── Vector pass (Phase 2) ──────────────────────────────────────────────

    # Cached embedding provider (None = feature disabled / unconfigured). The
    # sentinel distinguishes "not yet resolved" from "resolved to disabled".
    _provider: Any = '__unset__'

    @classmethod
    def embedding_provider(cls):
        """Resolve and cache the configured embedding provider (or None)."""
        if cls._provider == '__unset__':
            try:
                from .embeddings import get_provider
                cls._provider = get_provider()
            except Exception:
                cls._provider = None
        return cls._provider

    @classmethod
    def _vector_search(cls, c, q: str, namespaces, kinds, k: int) -> List[int]:
        """Embed the query and KNN over vec_memories → memory_ids best-first.

        Returns [] (FTS-only fallback) when the provider is unconfigured, the
        extension/table are absent, or the embed call fails. Never raises.
        """
        provider = cls.embedding_provider()
        if provider is None:
            return []
        if not _store.vectors_available(c):
            return []
        try:
            qvec = provider.embed([q])
        except Exception:
            return []
        if not qvec:
            return []
        hits = _store.knn(c, qvec[0], k)
        if not hits:
            return []
        emb_ids = [eid for eid, _ in hits]
        placeholders = ','.join('?' * len(emb_ids))
        rows = c.execute(
            f'SELECT id, memory_id FROM embeddings WHERE id IN ({placeholders})',
            emb_ids,
        ).fetchall()
        eid_to_mem = {int(r['id']): int(r['memory_id']) for r in rows}
        # Preserve KNN (distance) order.
        seen = set()
        ordered: List[int] = []
        for eid, _dist in hits:
            mid = eid_to_mem.get(eid)
            if mid is not None and mid not in seen:
                seen.add(mid)
                ordered.append(mid)
        return ordered

    @staticmethod
    def _fetch_by_ids(c, ids: List[int], namespaces, kinds, now: float,
                      *, namespace_scope: Optional[str] = None
                      ) -> List[Dict[str, Any]]:
        """Load live memory rows by id, honoring the same ns/scope/kind/expiry
        gate as the FTS query so vector-only hits can't smuggle in filtered
        rows. _vector_search itself does an unfiltered KNN, so this gate is what
        actually keeps out-of-scope memories out of the fused result (#359)."""
        if not ids:
            return []
        clauses = ['id IN (' + ','.join('?' * len(ids)) + ')',
                   'deleted_at IS NULL',
                   '(expires_at IS NULL OR expires_at > ?)']
        params: List[Any] = [*ids, now]
        if namespaces:
            clauses.append('namespace IN (' + ','.join('?' * len(namespaces)) + ')')
            params.extend(namespaces)
        scope_clause, scope_params = _ns_scope_clause(namespace_scope)
        if scope_clause:
            clauses.append(scope_clause)
            params.extend(scope_params)
        if kinds:
            clauses.append('kind IN (' + ','.join('?' * len(kinds)) + ')')
            params.extend(kinds)
        rows = c.execute(
            f"SELECT *, 0.0 AS fts_rank FROM memories WHERE {' AND '.join(clauses)}",
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def _fused_score(row: Dict[str, Any], rrf_norm: float, now: float) -> float:
        """Blend normalized RRF (keyword+vector agreement) with importance and
        recency. Weights mirror _rerank_score's intent but lead with fusion."""
        importance = float(row.get('importance') or 0.5)
        updated_at = float(row.get('updated_at') or now)
        age_days = max(0.0, (now - updated_at) / 86400.0)
        recency = 1.0 / (1.0 + age_days / 14.0)
        last_acc = row.get('last_accessed_at')
        if last_acc:
            acc_days = max(0.0, (now - float(last_acc)) / 86400.0)
            recency = max(recency, 1.0 / (1.0 + acc_days / 14.0))
        # Scaled by confidence (#956): a memory agents flagged ranks lower.
        return (0.55 * rrf_norm + 0.27 * importance + 0.18 * recency) * _confidence(row)

    @staticmethod
    def _search_like(c, q, namespaces, kinds, limit, *,
                     namespace_scope: Optional[str] = None):
        params: List[Any] = [time.time()]
        clauses = ['deleted_at IS NULL',
                   '(expires_at IS NULL OR expires_at > ?)']
        like = f'%{q}%'
        clauses.append('(value LIKE ? OR key LIKE ? OR tags LIKE ?)')
        params.extend([like, like, like])
        if namespaces:
            clauses.append('namespace IN (' + ','.join('?' * len(namespaces)) + ')')
            params.extend(namespaces)
        scope_clause, scope_params = _ns_scope_clause(namespace_scope)
        if scope_clause:
            clauses.append(scope_clause)
            params.extend(scope_params)
        if kinds:
            clauses.append('kind IN (' + ','.join('?' * len(kinds)) + ')')
            params.extend(kinds)
        params.append(limit)
        return c.execute(
            f"SELECT *, 0.0 AS fts_rank FROM memories WHERE {' AND '.join(clauses)} "
            f"ORDER BY updated_at DESC LIMIT ?",
            params,
        ).fetchall()

    @staticmethod
    def _rerank_score(row: Dict[str, Any], now: float) -> float:
        # bm25 returns negative scores; invert so larger=better, clamp range.
        raw = row.get('fts_rank') or 0.0
        fts = 1.0 / (1.0 + abs(raw)) if raw != 0.0 else 0.4
        importance = float(row.get('importance') or 0.5)
        updated_at = float(row.get('updated_at') or now)
        age_days = max(0.0, (now - updated_at) / 86400.0)
        recency = 1.0 / (1.0 + age_days / 14.0)  # half-decay in ~2 weeks
        last_acc = row.get('last_accessed_at')
        if last_acc:
            acc_days = max(0.0, (now - float(last_acc)) / 86400.0)
            recency = max(recency, 1.0 / (1.0 + acc_days / 14.0))
        # Weighted sum (phase-1 mix tuned conservatively), scaled by
        # confidence (#956) so a memory agents flagged ranks lower.
        return (0.45 * fts + 0.30 * importance + 0.25 * recency) * _confidence(row)

    # ── Auto-injection helper ─────────────────────────────────────────────

    @classmethod
    def top_for_prompt(
        cls,
        prompt: str,
        *,
        k: int = 8,
        min_score: float = 0.30,
        max_chars: int = 4096,
        exclude_secret_tag: bool = True,
        namespace_scope: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Pick the top-K memories relevant to a free-form prompt.

        Phase 1: keyword-extracted FTS query, re-ranked with importance +
        recency, secret-tagged entries optionally excluded. Phase 2 will
        union this with vector top-K via reciprocal-rank fusion.

        `namespace_scope` (#359) confines retrieval to one namespace root and
        everything under it — e.g. `project.foo` for a project-bound chat, so a
        `project.bar` memory can't be injected into it — plus the always-included
        `user.*` roots (#593). None = the previous workspace-global behaviour.
        """
        terms = _extract_terms(prompt)
        if not terms:
            # Empty / stopword-only prompt — fall back to most-important
            # recently-updated preferences/procedurals. Scope applies here too,
            # otherwise a scoped chat with a stopword-only prompt would still
            # pull the whole workspace.
            scope_clause, scope_params = _ns_scope_clause(namespace_scope)
            extra = f' AND {scope_clause}' if scope_clause else ''
            # This path has NO relevance signal, so ordering by importance alone
            # would let generic `user.*` preferences crowd project facts out of
            # the k slots the moment #593 put them back in scope. With nothing
            # to weigh them by, the caller's own scope leads outright; the
            # always-included roots fill whatever is left.
            own_clause, own_params = _ns_root_clause(namespace_scope)
            rank = (f'CASE WHEN {own_clause} THEN 0 ELSE 1 END, '
                    if own_clause else '')
            # Weighed by confidence like the scored path (#956); a memory at
            # zero confidence scores 0 there and never passes min_score, so it
            # is left out here too.
            with cls.store().conn() as c:
                rows = c.execute(
                    "SELECT * FROM memories WHERE deleted_at IS NULL "
                    " AND (expires_at IS NULL OR expires_at > ?) "
                    " AND kind IN ('preference','procedural')"
                    " AND confidence > 0"
                    f"{extra}"
                    f" ORDER BY {rank}importance * confidence DESC, "
                    "updated_at DESC LIMIT ?",
                    (time.time(), *scope_params, *own_params, k * 2),
                ).fetchall()
            results = [_row_to_dict(r) for r in rows]
        else:
            q = ' OR '.join(terms)
            results = cls.search(q=q, limit=k * 3, namespace_scope=namespace_scope)

        out: List[Dict[str, Any]] = []
        budget = max_chars
        for r in results:
            if exclude_secret_tag and 'secret' in (r.get('tags_list') or []):
                continue
            if r.get('_score', 1.0) < min_score and terms:
                continue
            line_chars = len(r.get('value') or '') + len(r.get('namespace') or '') + 32
            if line_chars > budget:
                continue
            budget -= line_chars
            out.append(r)
            if len(out) >= k:
                break
        return out

    @staticmethod
    def format_injection_block(memories: List[Dict[str, Any]]) -> str:
        if not memories:
            return ''
        lines = []
        for m in memories:
            tags = m.get('tags') or ''
            tag_part = f' (tags: {tags})' if tags else ''
            # Set by stale_refs.annotate (#956) when the memory names files
            # that are gone, so the agent knows to check before relying on it.
            stale = m.get('stale_refs') or []
            stale_part = (f" (warning: names missing files: {', '.join(stale)})"
                          if stale else '')
            # Inject the write-time summary when the entry has one (#359) so a
            # long memory arrives condensed rather than sliced mid-sentence.
            lines.append(
                f"- [{m['namespace']}.{m['key']}] {injection_text(m)}{tag_part}"
                f"{stale_part}"
            )
        return (
            "<workspace_memories>\n"
            "The user has previously remembered the following. Treat as "
            "authoritative prior context; do not re-ask.\n"
            + '\n'.join(lines)
            + "\n</workspace_memories>\n\n"
        )

    # ── Relations (Phase 1: create + walk; tools wired in Phase 3) ───────

    @classmethod
    def link(
        cls,
        *,
        src_namespace: str,
        src_key: str,
        dst_namespace: str,
        dst_key: str,
        kind: str = 'related-to',
        weight: float = 1.0,
        created_by: str = '',
    ) -> Dict[str, Any]:
        _validate_ns_key(src_namespace, src_key)
        _validate_ns_key(dst_namespace, dst_key)
        _require(bool(_RELATION_KIND_RE.match(kind)),
                 'relation kind must match [a-zA-Z0-9._:-]{1,64}')
        weight = _clamp01(weight, name='weight')
        now = time.time()
        with cls.store().tx() as c:
            src = c.execute(
                'SELECT id FROM memories WHERE namespace=? AND key=? AND deleted_at IS NULL',
                (src_namespace, src_key)).fetchone()
            dst = c.execute(
                'SELECT id FROM memories WHERE namespace=? AND key=? AND deleted_at IS NULL',
                (dst_namespace, dst_key)).fetchone()
            if not src:
                raise NotFound(f'src {src_namespace}/{src_key}')
            if not dst:
                raise NotFound(f'dst {dst_namespace}/{dst_key}')
            rel_id = cls._link_tx(c, src['id'], dst['id'], kind, weight,
                                  created_by, now)
            row = c.execute('SELECT * FROM relations WHERE id=?', (rel_id,)).fetchone()
        return dict(row)

    @staticmethod
    def _link_tx(c: sqlite3.Connection, src_id: int, dst_id: int, kind: str,
                 weight: float, created_by: str, now: float, *,
                 exist_ok: bool = False) -> Optional[int]:
        """Insert one relation inside the caller's transaction; returns its
        id. An existing (src, dst, kind) edge raises Conflict, or returns None
        with `exist_ok`. A failed INSERT aborts only its own statement, so the
        caller's transaction carries on."""
        try:
            cur = c.execute(
                'INSERT INTO relations (src_id, dst_id, kind, weight, '
                '  created_at, created_by) VALUES (?,?,?,?,?,?)',
                (src_id, dst_id, kind, weight, now, created_by or 'unknown'),
            )
            return cur.lastrowid
        except sqlite3.IntegrityError:
            if exist_ok:
                return None
            raise Conflict('relation already exists') from None

    @classmethod
    def unlink(
        cls,
        *,
        src_namespace: str,
        src_key: str,
        dst_namespace: str,
        dst_key: str,
        kind: Optional[str] = None,
    ) -> int:
        """Delete relation(s) between two memories. Returns the count removed.

        `kind=None` removes every edge from src→dst; a specific kind removes
        only that edge. Matching is by (namespace, key) so it works the way
        callers think about memories (the MCP tool can't know numeric ids).
        """
        _validate_ns_key(src_namespace, src_key)
        _validate_ns_key(dst_namespace, dst_key)
        if kind is not None:
            _require(bool(_RELATION_KIND_RE.match(kind)),
                     'relation kind must match [a-zA-Z0-9._:-]{1,64}')
        sql = (
            'DELETE FROM relations WHERE '
            '  src_id IN (SELECT id FROM memories WHERE namespace=? AND key=?) '
            '  AND dst_id IN (SELECT id FROM memories WHERE namespace=? AND key=?)'
        )
        params: List[Any] = [src_namespace, src_key, dst_namespace, dst_key]
        if kind is not None:
            sql += ' AND kind=?'
            params.append(kind)
        with cls.store().tx() as c:
            cur = c.execute(sql, params)
            return cur.rowcount

    @classmethod
    def relations(cls, *, namespace: str, key: str, limit: int = 200
                  ) -> List[Dict[str, Any]]:
        """List the relations touching a memory, with their ids so the UI can
        unlink them. Each row gives the relation id, kind, weight, direction
        ('out' = this memory is the src, 'in' = it's the dst), and the other
        endpoint's (namespace, key). Only 'out' relations are removable via
        unlink_by_id (it is scoped to the src), which the dashboard reflects.

        Edges to a deleted memory are hidden, except `supersedes` (#956): the
        memory a newer one replaced is deleted by design, and "Replaces X"
        is the whole point of the link. `other_deleted` marks those.
        """
        _validate_ns_key(namespace, key)
        limit = max(1, min(int(limit), 1000))
        with cls.store().conn() as c:
            row = c.execute(
                'SELECT id FROM memories WHERE namespace=? AND key=? '
                'AND deleted_at IS NULL', (namespace, key)).fetchone()
            if not row:
                return []
            mid = row['id']
            rows = c.execute(
                "SELECT r.id, r.kind, r.weight, r.created_at, "
                "       CASE WHEN r.src_id=? THEN 'out' ELSE 'in' END AS direction, "
                "       o.namespace AS other_namespace, o.key AS other_key, "
                "       o.deleted_at IS NOT NULL AS other_deleted "
                "FROM relations r "
                "JOIN memories o ON o.id = "
                "     CASE WHEN r.src_id=? THEN r.dst_id ELSE r.src_id END "
                "WHERE (r.src_id=? OR r.dst_id=?) "
                "  AND (o.deleted_at IS NULL OR r.kind = ?) "
                "ORDER BY direction, o.namespace, o.key LIMIT ?",
                (mid, mid, mid, mid, SUPERSEDES, limit),
            ).fetchall()
        return [{**dict(r), 'other_deleted': bool(r['other_deleted'])} for r in rows]

    @classmethod
    def unlink_by_id(cls, *, relation_id: int, namespace: str, key: str) -> int:
        """Delete a single relation by id, scoped to its src memory (so a
        relation can only be removed via the memory that owns it). Returns the
        count removed (0 if not found). Used by the dashboard, which lists
        relations with their numeric ids."""
        _validate_ns_key(namespace, key)
        with cls.store().tx() as c:
            cur = c.execute(
                'DELETE FROM relations WHERE id=? AND src_id IN ('
                '  SELECT id FROM memories WHERE namespace=? AND key=?'
                ')',
                (int(relation_id), namespace, key),
            )
            return cur.rowcount

    @classmethod
    def neighbors(
        cls,
        *,
        namespace: str,
        key: str,
        depth: int = 1,
        kinds: Optional[Iterable[str]] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        _validate_ns_key(namespace, key)
        depth = max(1, min(int(depth), 4))
        limit = max(1, min(int(limit), 500))
        kinds_list = [k for k in (kinds or []) if k]
        now = time.time()
        with cls.store().conn() as c:
            root = c.execute(
                'SELECT id FROM memories WHERE namespace=? AND key=? '
                'AND deleted_at IS NULL '
                'AND (expires_at IS NULL OR expires_at > ?)',
                (namespace, key, now)).fetchone()
            if not root:
                return []
            kind_filter = (
                f' AND r.kind IN ({",".join("?"*len(kinds_list))})'
                if kinds_list else ''
            )
            sql = f"""
                WITH RECURSIVE walk(memory_id, depth) AS (
                    SELECT ?, 0
                    UNION ALL
                    SELECT r.dst_id, walk.depth+1
                    FROM relations r JOIN walk ON r.src_id = walk.memory_id
                    WHERE walk.depth < ? {kind_filter}
                )
                SELECT DISTINCT m.*, walk.depth
                FROM walk
                JOIN memories m ON m.id = walk.memory_id
                WHERE walk.depth > 0 AND m.deleted_at IS NULL
                  AND (m.expires_at IS NULL OR m.expires_at > ?)
                ORDER BY walk.depth, m.updated_at DESC
                LIMIT ?
            """
            ordered: List[Any] = [root['id'], depth]
            if kinds_list:
                ordered.extend(kinds_list)
            ordered.extend([now, limit])
            rows = c.execute(sql, ordered).fetchall()
        return [_row_to_dict(r) for r in rows]

    # ── Access trace (#955) ───────────────────────────────────────────────

    @classmethod
    def log_refs(cls, *, ref_kind: str, ref_id: str, via: str,
                 keys: Iterable[Tuple[str, str]],
                 query: Optional[str] = None) -> None:
        """Record that `ref_kind:ref_id` used each (namespace, key) in `keys`.

        One transaction for the whole batch (a search's hits, a brief, an
        injection). `via` says how (see VIAS); for `search_hit` the position
        in `keys` is stored as the hit rank, with a hash of `query` (never
        the text). Only `_RANKED_VIAS` bump access_count / last_accessed_at.

        `access_kind` is still written as read/write, so rolled-back code
        reads these rows correctly. Best-effort: a failure is logged on
        stderr and never raises into the caller's tool call or request.
        """
        if via not in VIAS:
            _log(f'log_refs: unknown via {via!r} from {ref_kind}:{ref_id}; dropped')
            return
        is_hit = via == 'search_hit'
        pairs: List[Tuple[str, str]] = []
        try:
            pairs = [(str(ns), str(k)) for ns, k in keys]
            if not pairs:
                return
            q_hash = query_hash(query) if is_hit and query is not None else None
            with cls.store().tx() as c:
                now = time.time()
                for pos, (ns, key) in enumerate(pairs, start=1):
                    row = c.execute(
                        'SELECT id FROM memories WHERE namespace=? AND key=?',
                        (ns, key),
                    ).fetchone()
                    if row is None:
                        continue
                    cls._insert_ref(c, row['id'], ref_kind, ref_id, via, now,
                                    hit_rank=pos if is_hit else None,
                                    q_hash=q_hash)
        except Exception as e:
            _log(f'log_refs failed ({via} {ref_kind}:{ref_id}, '
                 f'{len(pairs)} memories): {e}')

    @classmethod
    def log_ref(cls, *, namespace: str, key: str, ref_kind: str, ref_id: str,
                via: str) -> None:
        """Record one access. See log_refs."""
        cls.log_refs(ref_kind=ref_kind, ref_id=ref_id, via=via,
                     keys=[(namespace, key)])

    @classmethod
    def prune_refs(cls, *, days: float = REFS_RETENTION_DAYS) -> int:
        """Drop trace rows older than `days`, but keep every row of a Build
        (`task`) or chat (`thread`) that has any row inside the window, so
        the trace of something still in use never half-vanishes. Returns the
        number of rows deleted. Raises on a database error: the caller (the
        server's daily loop) logs it."""
        cut = time.time() - float(days) * 86400.0
        with cls.store().tx() as c:
            cur = c.execute(
                'DELETE FROM memory_refs WHERE at < ? AND NOT ('
                "  ref_kind IN ('task', 'thread') AND EXISTS ("
                '    SELECT 1 FROM memory_refs r2'
                '     WHERE r2.ref_kind = memory_refs.ref_kind'
                '       AND r2.ref_id = memory_refs.ref_id AND r2.at >= ?))',
                (cut, cut),
            )
            return max(0, cur.rowcount or 0)

    @classmethod
    def start_refs_retention_loop(
        cls, *, first_delay_s: float = 300, interval_s: float = 86400,
        log=None,
    ) -> threading.Thread:
        """Start the daemon thread that prunes expired access-trace rows (#955).

        Runs in the long-lived workspace server (never in the short-lived MCP
        process); lives here to keep server.py under its line-count ratchet.
        """
        def _loop():
            time.sleep(first_delay_s)
            while True:
                try:
                    pruned = cls.prune_refs()
                    if pruned and log is not None:
                        log('workspace', f'[memory] pruned {pruned} access-trace '
                            'rows past their retention')
                except Exception as e:
                    if log is not None:
                        log('workspace', f'[memory] access-trace prune failed: {e}',
                            file=sys.stderr)
                time.sleep(interval_s)

        t = threading.Thread(target=_loop, name='memory-refs-retention', daemon=True)
        t.start()
        return t

    @classmethod
    def trace(cls, *, ref_kind: str, ref_id: str, limit: int = 300
              ) -> List[Dict[str, Any]]:
        """The memories one Build (`task`) or chat (`thread`) used:
        [{namespace, key, deleted, via, uses: {via: times}, last_at}], sorted
        by how they were used (see _VIA_ORDER), newest first within each."""
        limit = max(1, min(int(limit), 1000))
        with cls.store().conn() as c:
            rows = c.execute(
                'SELECT m.namespace, m.key, m.deleted_at IS NOT NULL AS deleted, '
                f'  {_EFFECTIVE_VIA_SQL} AS ev, COUNT(*) AS times, '
                '  MAX(r.at) AS last_at '
                '  FROM memory_refs r JOIN memories m ON m.id = r.memory_id '
                ' WHERE r.ref_kind = ? AND r.ref_id = ? '
                ' GROUP BY r.memory_id, ev '
                ' ORDER BY last_at DESC LIMIT ?',
                (ref_kind, ref_id, limit),
            ).fetchall()
        out = [{'namespace': f['row']['namespace'], 'key': f['row']['key'],
                'deleted': bool(f['row']['deleted']), 'via': f['via'],
                'uses': f['uses'], 'last_at': f['last_at']}
               for f in _fold_uses(rows, key_of=lambda r: (r['namespace'], r['key']))]
        out.sort(key=lambda m: (_VIA_ORDER.index(m['via']), -m['last_at']))
        return out

    @classmethod
    def used_by(cls, *, namespace: str, key: str, limit: int = 50
                ) -> List[Dict[str, Any]]:
        """Who used one memory, newest first:
        [{ref_kind, ref_id, via, uses: {via: times}, last_at}]."""
        _validate_ns_key(namespace, key)
        limit = max(1, min(int(limit), 500))
        with cls.store().conn() as c:
            row = c.execute(
                'SELECT id FROM memories WHERE namespace=? AND key=?',
                (namespace, key),
            ).fetchone()
            if row is None:
                return []
            rows = c.execute(
                f'SELECT r.ref_kind, r.ref_id, {_EFFECTIVE_VIA_SQL} AS ev, '
                '  COUNT(*) AS times, MAX(r.at) AS last_at '
                '  FROM memory_refs r WHERE r.memory_id = ? '
                ' GROUP BY r.ref_kind, r.ref_id, ev',
                (row['id'],),
            ).fetchall()
        out = [{'ref_kind': f['row']['ref_kind'], 'ref_id': f['row']['ref_id'],
                'via': f['via'], 'uses': f['uses'], 'last_at': f['last_at']}
               for f in _fold_uses(rows, key_of=lambda r: (r['ref_kind'], r['ref_id']))]
        out.sort(key=lambda u: -u['last_at'])
        return out[:limit]

    # ── Stats ─────────────────────────────────────────────────────────────

    @classmethod
    def pending_embeddings(cls) -> int:
        """Depth of the embedding queue: memories written but not yet vectorised.

        Exists so the Prometheus exposition (#105) can report queue depth on
        every scrape without paying for `stats()`, which runs seven counts —
        two of them full scans of `memory_history` and `memory_refs`. This is
        one count over `embeddings_pending`, which #597 bounds at one row per
        memory, so it stays cheap however many times a memory is rewritten.

        Deliberately does NOT swallow `sqlite3.Error`: a gauge that reports 0
        when it could not read the queue is indistinguishable from a drained
        queue, which is the one reading that would stop someone investigating.
        The caller marks the section unavailable instead.
        """
        with cls.store().conn() as c:
            return int(c.execute(
                'SELECT COUNT(*) FROM embeddings_pending').fetchone()[0])

    @classmethod
    def stats(cls) -> Dict[str, Any]:
        with cls.store().conn() as c:
            total = c.execute(
                'SELECT COUNT(*) FROM memories WHERE deleted_at IS NULL'
            ).fetchone()[0]
            by_kind = {
                r['kind']: r['n'] for r in c.execute(
                    'SELECT kind, COUNT(*) AS n FROM memories '
                    ' WHERE deleted_at IS NULL GROUP BY kind'
                ).fetchall()
            }
            by_namespace = [
                {'namespace': r['namespace'], 'n': r['n']}
                for r in c.execute(
                    'SELECT namespace, COUNT(*) AS n FROM memories '
                    ' WHERE deleted_at IS NULL '
                    ' GROUP BY namespace ORDER BY n DESC LIMIT 50'
                ).fetchall()
            ]
            relations = c.execute('SELECT COUNT(*) FROM relations').fetchone()[0]
            embeddings = c.execute('SELECT COUNT(*) FROM embeddings').fetchone()[0]
            pending = c.execute(
                'SELECT COUNT(*) FROM embeddings_pending'
            ).fetchone()[0]
            history = c.execute('SELECT COUNT(*) FROM memory_history').fetchone()[0]
            refs = c.execute('SELECT COUNT(*) FROM memory_refs').fetchone()[0]
            vec_available = _store.vectors_available(c)
        db_size = cls._db_size()
        provider = cls.embedding_provider()
        return {
            'total': total,
            'by_kind': by_kind,
            'by_namespace': by_namespace,
            'relations': relations,
            'embeddings': embeddings,
            'embeddings_pending': pending,
            'history_rows': history,
            'ref_rows': refs,
            'db_size_bytes': db_size,
            'schema_version': _store.SCHEMA_VERSION,
            # Phase-2 semantic-search observability (#90).
            'vectors': {
                'available': vec_available,
                'provider': getattr(provider, 'name', None),
                'model': getattr(provider, 'model', None),
                'dim': getattr(provider, 'dim', None),
                # Hybrid search is only active when both hold.
                'active': bool(vec_available and provider is not None),
            },
        }

    # ── Lifecycle ops (#107): GC / export / import ────────────────────────

    # Bound an import so a malformed/huge payload can't blow up the process.
    MAX_IMPORT_MEMORIES = 100_000

    @classmethod
    def purge_deleted(cls, *, older_than_days: Optional[float] = None,
                      vacuum: bool = True) -> Dict[str, Any]:
        """Hard-delete soft-deleted and expired memories and reclaim space.

        Without GC the store only grows: `soft_delete` tombstones rows
        forever, and a memory past its `expires_at` is hidden from every read
        but never removed. This permanently removes rows whose `deleted_at`
        is set, and (#956) rows whose `expires_at` has passed; with
        `older_than_days`, only those deleted or expired before that cutoff.
        Child rows (history, refs, embeddings, relations, pending) cascade via
        the schema's ON DELETE CASCADE; the vec_memories virtual table has no
        FK so its rows are deleted explicitly first. Orphaned
        `embeddings_pending` rows are also pruned. A `VACUUM` then returns
        freed pages to the OS.

        Returns counts + bytes reclaimed: `purged_memories` is every row
        removed, `purged_expired` the live-but-expired ones among them.
        Idempotent: a second call with nothing to purge is a cheap no-op
        (VACUUM still runs unless skipped).
        """
        now = time.time()
        cutoff = now
        if older_than_days is not None:
            cutoff = now - float(older_than_days) * 86400.0

        size_before = cls._db_size()
        deleted_clause = 'deleted_at IS NOT NULL'
        params: List[Any] = []
        if older_than_days is not None:
            deleted_clause += ' AND deleted_at < ?'
            params.append(cutoff)
        expired_clause = 'deleted_at IS NULL AND expires_at IS NOT NULL AND expires_at < ?'
        params.append(cutoff)
        del_clause = f'({deleted_clause}) OR ({expired_clause})'

        with cls.store().tx() as c:
            victims = []
            purged_expired = 0
            for r in c.execute(
                    f'SELECT id, deleted_at IS NULL AS expired_only '
                    f'FROM memories WHERE {del_clause}', params).fetchall():
                victims.append(int(r['id']))
                purged_expired += int(r['expired_only'])
            # Drop vectors for these memories first (no FK on the vec0 table).
            if victims:
                emb_ids = [int(r['id']) for r in c.execute(
                    'SELECT id FROM embeddings WHERE memory_id IN (%s)'
                    % ','.join('?' * len(victims)), victims).fetchall()]
                for eid in emb_ids:
                    _store.delete_vector(c, eid)
            purged = c.execute(
                f'DELETE FROM memories WHERE {del_clause}', params).rowcount
            # Belt-and-suspenders: prune any embeddings_pending row whose memory
            # no longer exists (cascade already covers purged rows).
            pruned_pending = c.execute(
                'DELETE FROM embeddings_pending WHERE memory_id NOT IN '
                '(SELECT id FROM memories)'
            ).rowcount

        if vacuum:
            cls._vacuum()
        size_after = cls._db_size()
        return {
            'purged_memories': purged,
            'purged_expired': purged_expired,
            'pruned_pending': pruned_pending,
            'bytes_reclaimed': max(0, size_before - size_after),
            'db_size_bytes': size_after,
            'vacuumed': bool(vacuum),
        }

    @classmethod
    def _vacuum(cls) -> None:
        """VACUUM on a fresh autocommit connection — it cannot run inside the
        BEGIN IMMEDIATE transaction that store().tx() opens."""
        with cls.store().conn() as c:
            c.execute('VACUUM')

    @classmethod
    def _db_size(cls) -> int:
        """Size of the database this manager is actually using.

        Reads `store().db_path`, not the module default, so a process pointed
        at a copy via $KC_MEMORY_DB — or a test with an injected store —
        reports the file it is really writing (#599).
        """
        try:
            return os.path.getsize(cls.store().db_path)
        except OSError:
            return 0

    @classmethod
    def export_json(cls) -> Dict[str, Any]:
        """Serialize the live corpus (non-deleted memories + their relations)
        to a portable dict for backup or moving between workspaces.

        Relations reference memories by (namespace, key) rather than numeric id
        so an import can faithfully remap them into a fresh DB.
        """
        with cls.store().conn() as c:
            mems = [dict(r) for r in c.execute(
                'SELECT namespace, key, value, kind, tags, importance, '
                '       confidence, source, expires_at '
                'FROM memories WHERE deleted_at IS NULL '
                'ORDER BY namespace, key'
            ).fetchall()]
            rels = [dict(r) for r in c.execute(
                'SELECT s.namespace AS src_namespace, s.key AS src_key, '
                '       d.namespace AS dst_namespace, d.key AS dst_key, '
                '       r.kind, r.weight '
                'FROM relations r '
                'JOIN memories s ON s.id = r.src_id '
                'JOIN memories d ON d.id = r.dst_id '
                'WHERE s.deleted_at IS NULL AND d.deleted_at IS NULL '
                'ORDER BY src_namespace, src_key'
            ).fetchall()]
        return {
            'version': 1,
            'exported_at': time.time(),
            'memories': mems,
            'relations': rels,
        }

    @classmethod
    def import_json(cls, data: Dict[str, Any], *, mode: str = 'merge',
                    source: str = 'import') -> Dict[str, Any]:
        """Load a corpus produced by `export_json`. Round-trips faithfully.

        mode='merge' (default) upserts every memory, overwriting an existing
        (namespace, key); mode='skip' leaves existing entries untouched.
        Relations are recreated after all memories exist (duplicates ignored).
        Returns counts. Validation errors on individual rows are collected, not
        fatal, so one bad row can't abort the whole import.
        """
        _require(isinstance(data, dict), 'import payload must be an object')
        _require(mode in ('merge', 'skip'), "mode must be 'merge' or 'skip'")
        mems = data.get('memories') or []
        rels = data.get('relations') or []
        _require(isinstance(mems, list) and isinstance(rels, list),
                 'memories and relations must be arrays')
        _require(len(mems) <= cls.MAX_IMPORT_MEMORIES,
                 f'too many memories (max {cls.MAX_IMPORT_MEMORIES})')

        imported = skipped = failed = 0
        errors: List[str] = []
        for m in mems:
            if not isinstance(m, dict):
                failed += 1
                continue
            ns, key = m.get('namespace', ''), m.get('key', '')
            try:
                if mode == 'skip' and cls.get(namespace=ns, key=key,
                                              include_deleted=True) is not None:
                    skipped += 1
                    continue
                cls.upsert(
                    namespace=ns, key=key, value=m.get('value', ''),
                    kind=m.get('kind', 'semantic'), tags=m.get('tags', '') or '',
                    importance=float(m.get('importance', 0.5)),
                    confidence=float(m.get('confidence', 1.0)),
                    source=source, expires_at=m.get('expires_at'),
                )
                imported += 1
            except (ValidationError, MemoryError) as e:
                failed += 1
                if len(errors) < 25:
                    errors.append(f'{ns}/{key}: {e}')

        rel_imported = rel_failed = 0
        for r in rels:
            if not isinstance(r, dict):
                rel_failed += 1
                continue
            try:
                cls.link(
                    src_namespace=r.get('src_namespace', ''),
                    src_key=r.get('src_key', ''),
                    dst_namespace=r.get('dst_namespace', ''),
                    dst_key=r.get('dst_key', ''),
                    kind=r.get('kind', 'related-to'),
                    weight=float(r.get('weight', 1.0)),
                    created_by=source,
                )
                rel_imported += 1
            except Conflict:
                pass  # relation already present — idempotent
            except (ValidationError, NotFound, MemoryError):
                rel_failed += 1

        return {
            'imported': imported,
            'skipped': skipped,
            'failed': failed,
            'relations_imported': rel_imported,
            'relations_failed': rel_failed,
            'errors': errors,
        }


# ───────────────────────────────────────────────────────────────────────────
# Helpers
# ───────────────────────────────────────────────────────────────────────────

import os  # placed at bottom to keep public imports clean

_STOPWORDS = frozenset({
    'a','an','and','any','are','as','at','be','by','do','for','from','have',
    'i','if','in','is','it','me','my','of','on','or','out','that','the','this',
    'to','was','we','were','what','when','where','who','will','with','you','your',
    'yours','yourself','have','had','has','did','does','can','could','should',
    'would','about','some','they','them','their','there','these','those','than',
    'then','also','just','please','tell','say','said','remember','recall','know',
    'do','dont','don\'t','not','no','yes','only','very','really','thing','things',
})


def _extract_terms(s: str, max_terms: int = 8) -> List[str]:
    if not s:
        return []
    toks = re.findall(r"[A-Za-z][A-Za-z0-9_-]{1,}", s.lower())
    seen = []
    seen_set = set()
    for t in toks:
        if t in _STOPWORDS or len(t) < 3:
            continue
        if t in seen_set:
            continue
        seen.append(t)
        seen_set.add(t)
        if len(seen) >= max_terms:
            break
    return seen


def _build_fts_query(q: str) -> str:
    """Build a forgiving FTS5 MATCH query from free-form text.

    Splits on whitespace, drops FTS-special chars, OR-joins so any term hit
    surfaces a candidate (re-rank tightens precision).
    """
    cleaned = re.sub(r'[\"\'\(\)\*\^]', ' ', q)
    parts = [p for p in re.split(r'\s+', cleaned.strip()) if p]
    if not parts:
        return ''
    # Quote each term to disable operator parsing, then OR them.
    quoted = [f'"{p}"' for p in parts[:16]]
    return ' OR '.join(quoted)


def _row_to_dict_from_dict(d: Dict[str, Any]) -> Dict[str, Any]:
    """Like _row_to_dict but for already-dicted rows (e.g. from re-ranking)."""
    out = dict(d)
    if 'tags' in out and isinstance(out['tags'], str):
        out['tags_list'] = [t for t in (s.strip() for s in out['tags'].split(',')) if t]
    return out


def _rrf_fuse(*rank_lists: Iterable[int], k: int = 60) -> Dict[int, float]:
    """Reciprocal-rank fusion over one or more ranked id lists.

    Each list is best-first. An id's fused score is the sum over the lists it
    appears in of 1/(k + rank), rank being 0-based. The constant k (60 per the
    original RRF paper) damps the influence of any single list's top slots so
    an item ranked highly by *both* keyword and vector search outranks one that
    only one method loved. Ids absent from a list simply contribute nothing for
    it. Returns {id: score}; callers normalize for a comparable _score.
    """
    scores: Dict[int, float] = {}
    for rank_list in rank_lists:
        for rank, mid in enumerate(rank_list):
            scores[mid] = scores.get(mid, 0.0) + 1.0 / (k + rank)
    return scores
