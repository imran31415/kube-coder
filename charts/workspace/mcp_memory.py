#!/usr/bin/env python3
"""Stdio MCP server exposing the workspace's persistent memory to Claude Code.

Invoked per-Claude-session via the `mcpServers.memory` entry seeded into
~/.claude.json. Talks JSON-RPC 2.0 over stdin/stdout (newline-delimited, the
LSP-style Content-Length framing is not used by Claude Code's stdio
transport).

Design choices:
  - Stdlib-only. Memory access is via the `memory` package, which is copied
    next to this file at pod start so a single sqlite-vec-aware code path
    serves both the HTTP API (server.py) and this MCP process.
  - Each request runs synchronously; SQLite WAL plus BEGIN IMMEDIATE retries
    in memory.store handle concurrency with server.py.
  - Who is calling comes from the environment the CLI passes down: a Build
    has $KC_TASK_ID (exported by ClaudeTaskManager), a chat turn has
    $KC_HYPERVISOR_THREAD_ID (exported by HypervisorSession). Every access is
    recorded against that Build or chat with how it was used (#955): recall,
    search_hit (top 5, with rank), write or feedback. Neither set:
    'mcp:unknown'.
  - Read results carry `stale_refs` when a memory names files that no longer
    exist (#956, memory/stale_refs.py). Repo-relative paths are checked
    against this process's working folder, which the CLI sets to its own.

Lifecycle: read a line → dispatch → write a response line. EOF on stdin
exits cleanly. Errors are returned as JSON-RPC error responses or
tool-isError content, never as stdout noise outside the framing.
"""

from __future__ import annotations

import json
import os
import sys
import traceback
from typing import Any, Dict, List, Optional, Tuple

# Make the colocated `memory` package importable when this script is run
# from /home/dev/.claude-memory/mcp_memory.py.
_SELF_DIR = os.path.dirname(os.path.abspath(__file__))
if _SELF_DIR not in sys.path:
    sys.path.insert(0, _SELF_DIR)

from memory.manager import (  # noqa: E402
    MemoryManager,
    MemoryError as MemErr,
    NotFound,
    ValidationError,
    Conflict,
)
from memory import stale_refs  # noqa: E402

# ───────────────────────────────────────────────────────────────────────────
# Identity / provenance
# ───────────────────────────────────────────────────────────────────────────

def _context() -> Tuple[str, str]:
    """(ref_kind, ref_id) of the Build or chat this process serves.

    If both are ever set, the Build wins: the work belongs to the Build.
    """
    task_id = (os.environ.get('KC_TASK_ID') or '').strip()
    if task_id:
        return 'task', task_id
    thread_id = (os.environ.get('KC_HYPERVISOR_THREAD_ID') or '').strip()
    if thread_id:
        return 'thread', thread_id
    return 'api', 'unknown'


def _actor() -> str:
    """The `source` / `updated_by` string for writes."""
    kind, ident = _context()
    return 'mcp:unknown' if kind == 'api' else f'{kind}:{ident}'


def _log_use(via: str, keys: List[Tuple[str, str]], q: Optional[str] = None) -> None:
    """Record this Build's or chat's use of `keys`. Never raises."""
    kind, ident = _context()
    MemoryManager.log_refs(ref_kind=kind, ref_id=ident, via=via, keys=keys, query=q)


def _work_dir() -> Optional[str]:
    """The agent's working folder, for repo-relative paths in memories
    (#956), or None. Only trusted inside the workspace home: anywhere else
    it is not a repo the memories could be about."""
    try:
        cwd = os.getcwd()
    except OSError:
        return None
    root = stale_refs.WORKSPACE_ROOT
    return cwd if cwd == root or cwd.startswith(root + '/') else None


def _with_stale_refs(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Mark rows that name missing files. Never raises."""
    return stale_refs.annotate(rows, base_dir=_work_dir())


def _not_found(namespace: str, key: str) -> NotFound:
    """A NotFound that points at the replacement when one superseded it."""
    msg = f'no memory at {namespace}/{key}'
    new = MemoryManager.replaced_by(namespace=namespace, key=key)
    if new:
        msg += f" (replaced by {new['namespace']}/{new['key']}; recall that instead)"
    return NotFound(msg)


# ───────────────────────────────────────────────────────────────────────────
# JSON-RPC framing (newline-delimited)
# ───────────────────────────────────────────────────────────────────────────

# Buffered writer so we control flushes precisely.
_OUT = sys.stdout
_LOG = sys.stderr


def _log(msg: str) -> None:
    try:
        _LOG.write(f'[mcp_memory] {msg}\n')
        _LOG.flush()
    except Exception:
        pass


def _send(msg: Dict[str, Any]) -> None:
    line = json.dumps(msg, ensure_ascii=False, separators=(',', ':'))
    _OUT.write(line)
    _OUT.write('\n')
    _OUT.flush()


def _reply(id_: Any, result: Any) -> None:
    _send({'jsonrpc': '2.0', 'id': id_, 'result': result})


def _error(id_: Any, code: int, message: str, data: Any = None) -> None:
    err: Dict[str, Any] = {'code': code, 'message': message}
    if data is not None:
        err['data'] = data
    _send({'jsonrpc': '2.0', 'id': id_, 'error': err})


# JSON-RPC error codes
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603


# ───────────────────────────────────────────────────────────────────────────
# Tool definitions (what Claude sees)
# ───────────────────────────────────────────────────────────────────────────

# Descriptions are deliberately phrased to trigger the right tool on common
# user phrases ("remember…", "what did I tell you…", "forget…").

TOOLS: List[Dict[str, Any]] = [
    {
        'name': 'memory_remember',
        'description': (
            'Persist a fact in the workspace memory so it survives across '
            'tasks, browser tabs, and pod restarts. Call this whenever the '
            'user says "remember", "note that", "save this", or shares a '
            'stable preference. Pick a stable namespace.key '
            '(e.g. "user.preferences.editor"). Returns the stored row '
            'including its new version. When this replaces an older memory '
            'that is wrong or out of date, pass `supersedes` so the old one '
            'is retired in the same step.'
        ),
        'inputSchema': {
            'type': 'object',
            'required': ['namespace', 'key', 'value'],
            'properties': {
                'namespace': {'type': 'string', 'description':
                    'Dotted scope, e.g. "user.preferences" or "project.kube-coder".'},
                'key': {'type': 'string', 'description':
                    'Stable identifier within the namespace.'},
                'value': {'type': 'string', 'description':
                    'The fact to remember. Keep concise; one fact per entry.'},
                'kind': {'type': 'string',
                    'enum': ['semantic', 'episodic', 'procedural', 'preference'],
                    'description': (
                        'semantic=fact, episodic=event, procedural=how-to, '
                        'preference=stable user preference. Default semantic.')},
                'tags': {'type': 'string', 'description':
                    'Optional comma-separated tags. Use "secret" to opt out '
                    'of auto-injection.'},
                'importance': {'type': 'number',
                    'description': '0..1; default 0.5. Raise for things you '
                    'want surfaced more often.'},
                'expires_in_days': {'type': 'number',
                    'description': 'Optional TTL for ephemeral notes.'},
                'supersedes': {
                    'type': 'object',
                    'required': ['namespace', 'key'],
                    'properties': {'namespace': {'type': 'string'},
                                   'key': {'type': 'string'}},
                    'description': (
                        'Optional: the memory this one replaces. It is '
                        'deleted and linked to the new one, all at once.')},
            },
        },
    },
    {
        'name': 'memory_feedback',
        'description': (
            'Rate a memory you used. Say "wrong" or "stale" (with a short '
            'note on what is wrong) when it misled you or is out of date: it '
            'then ranks lower and a person is asked to review it. Say '
            '"helpful" when it saved you work. To also fix it, use '
            'memory_update, or memory_remember with `supersedes`.'
        ),
        'inputSchema': {
            'type': 'object',
            'required': ['namespace', 'key', 'verdict'],
            'properties': {
                'namespace': {'type': 'string'},
                'key': {'type': 'string'},
                'verdict': {'type': 'string',
                            'enum': ['helpful', 'stale', 'wrong']},
                'note': {'type': 'string', 'description':
                    'What is wrong or out of date, in one sentence '
                    '(at most 500 characters).'},
            },
        },
    },
    {
        'name': 'memory_update',
        'description': (
            'Update an existing memory in place by (namespace, key). Bumps '
            'version and writes a history entry. Use when correcting a fact.'
        ),
        'inputSchema': {
            'type': 'object',
            'required': ['namespace', 'key'],
            'properties': {
                'namespace': {'type': 'string'},
                'key': {'type': 'string'},
                'value': {'type': 'string'},
                'tags': {'type': 'string'},
                'kind': {'type': 'string',
                    'enum': ['semantic', 'episodic', 'procedural', 'preference']},
                'importance': {'type': 'number'},
            },
        },
    },
    {
        'name': 'memory_recall',
        'description': (
            'Read a specific memory by exact (namespace, key). Use when you '
            'know the key — otherwise prefer memory_search.'
        ),
        'inputSchema': {
            'type': 'object',
            'required': ['namespace', 'key'],
            'properties': {
                'namespace': {'type': 'string'},
                'key': {'type': 'string'},
            },
        },
    },
    {
        'name': 'memory_search',
        'description': (
            'Search the workspace memory by free-form text. Use this '
            'whenever the user asks "what did I tell you about…", '
            '"do you remember…", or wants to retrieve something they may '
            'have remembered earlier. Returns ranked entries.'
        ),
        'inputSchema': {
            'type': 'object',
            'required': ['q'],
            'properties': {
                'q': {'type': 'string', 'description': 'Topic words.'},
                'namespaces': {'type': 'array', 'items': {'type': 'string'},
                    'description': 'Optional filter to specific namespaces.'},
                'kinds': {'type': 'array', 'items': {'type': 'string'},
                    'description': 'Optional filter: semantic|episodic|procedural|preference.'},
                'limit': {'type': 'integer', 'description': 'Default 10, max 100.'},
            },
        },
    },
    {
        'name': 'memory_list',
        'description': (
            'Enumerate memories, optionally filtered by namespace or kind. '
            'Use to discover what is in memory when you don\'t know the key.'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'namespace': {'type': 'string'},
                'kind': {'type': 'string',
                    'enum': ['semantic', 'episodic', 'procedural', 'preference']},
                'limit': {'type': 'integer'},
            },
        },
    },
    {
        'name': 'memory_link',
        'description': (
            'Create a graph relation between two existing memories '
            '(e.g. "caused-by", "part-of", "related-to"). Useful for building '
            'a structured map of facts.'
        ),
        'inputSchema': {
            'type': 'object',
            'required': ['src_namespace', 'src_key',
                         'dst_namespace', 'dst_key'],
            'properties': {
                'src_namespace': {'type': 'string'},
                'src_key': {'type': 'string'},
                'dst_namespace': {'type': 'string'},
                'dst_key': {'type': 'string'},
                'kind': {'type': 'string', 'description':
                    'Relation kind, e.g. related-to (default), caused-by, part-of.'},
                'weight': {'type': 'number', 'description': '0..1, default 1.0.'},
            },
        },
    },
    {
        'name': 'memory_neighbors',
        'description': (
            'Walk the relation graph outward from a memory and return the '
            'reachable entries up to a given depth (max 4).'
        ),
        'inputSchema': {
            'type': 'object',
            'required': ['namespace', 'key'],
            'properties': {
                'namespace': {'type': 'string'},
                'key': {'type': 'string'},
                'depth': {'type': 'integer', 'description': '1..4, default 1.'},
                'kinds': {'type': 'array', 'items': {'type': 'string'}},
            },
        },
    },
    {
        'name': 'memory_unlink',
        'description': (
            'Remove a graph relation between two memories (the inverse of '
            'memory_link). Omit `kind` to remove every edge from src→dst, or '
            'pass it to remove just that one. Returns how many edges were '
            'removed (0 if none matched).'
        ),
        'inputSchema': {
            'type': 'object',
            'required': ['src_namespace', 'src_key',
                         'dst_namespace', 'dst_key'],
            'properties': {
                'src_namespace': {'type': 'string'},
                'src_key': {'type': 'string'},
                'dst_namespace': {'type': 'string'},
                'dst_key': {'type': 'string'},
                'kind': {'type': 'string', 'description':
                    'Optional: only remove this relation kind.'},
            },
        },
    },
    {
        'name': 'memory_forget',
        'description': (
            'Soft-delete a memory. The row stays in history (auditable) but '
            'no longer surfaces in search/list/auto-inject. Confirm with the '
            'user before calling.'
        ),
        'inputSchema': {
            'type': 'object',
            'required': ['namespace', 'key'],
            'properties': {
                'namespace': {'type': 'string'},
                'key': {'type': 'string'},
            },
        },
    },
    {
        'name': 'memory_stats',
        'description': (
            'Return counts by kind/namespace and store health information.'
        ),
        'inputSchema': {'type': 'object', 'properties': {}},
    },
]


# ───────────────────────────────────────────────────────────────────────────
# Tool implementations
# ───────────────────────────────────────────────────────────────────────────

def _expires_at_from_days(days: Optional[float]) -> Optional[float]:
    if days is None:
        return None
    try:
        import time
        return time.time() + float(days) * 86400.0
    except (TypeError, ValueError):
        return None


def _tool_remember(args: Dict[str, Any]) -> Dict[str, Any]:
    old = MemoryManager.parse_supersedes(args.get('supersedes'))
    fields = dict(
        namespace=args['namespace'],
        key=args['key'],
        value=args['value'],
        kind=args.get('kind', 'semantic'),
        tags=args.get('tags', ''),
        importance=float(args.get('importance', 0.5)),
        source=_actor(),
        expires_at=_expires_at_from_days(args.get('expires_in_days')),
    )
    if old is None:
        row = MemoryManager.upsert(**fields)
        _log_use('write', [(row['namespace'], row['key'])])
        return row
    row = MemoryManager.supersede(old_namespace=old[0], old_key=old[1], **fields)
    # Both were written by this Build or chat: the new one, and the old one
    # it retired.
    _log_use('write', [(row['namespace'], row['key']), old])
    return row


def _tool_update(args: Dict[str, Any]) -> Dict[str, Any]:
    row = MemoryManager.update_partial(
        namespace=args['namespace'],
        key=args['key'],
        value=args.get('value'),
        tags=args.get('tags'),
        kind=args.get('kind'),
        importance=args.get('importance'),
        source=_actor(),
    )
    _log_use('write', [(row['namespace'], row['key'])])
    return row


def _tool_feedback(args: Dict[str, Any]) -> Dict[str, Any]:
    kind, ident = _context()
    row = MemoryManager.feedback(
        namespace=args.get('namespace'),
        key=args.get('key'),
        verdict=args.get('verdict'),
        note=args.get('note'),
        ref_kind=kind,
        ref_id=ident,
    )
    return {
        'namespace': row['namespace'],
        'key': row['key'],
        'verdict': args.get('verdict'),
        'confidence': row['confidence'],
        'needs_review': row.get('review_verdict') is not None,
    }


def _tool_recall(args: Dict[str, Any]) -> Dict[str, Any]:
    row = MemoryManager.get(namespace=args['namespace'], key=args['key'])
    if row is None:
        raise _not_found(args['namespace'], args['key'])
    _log_use('recall', [(row['namespace'], row['key'])])
    _with_stale_refs([row])
    if row.get('stale_refs'):
        row['warning'] = stale_refs.warning_line(row['stale_refs'])
    return row


def _tool_search(args: Dict[str, Any]) -> Dict[str, Any]:
    q = args.get('q', '')
    rows = MemoryManager.search(
        q=q,
        namespaces=args.get('namespaces'),
        kinds=args.get('kinds'),
        limit=int(args.get('limit', 10)),
    )
    # Only the top few, with their rank: a hit is not a use (#955), so these
    # never move ranking, and logging every result would churn the table.
    _log_use('search_hit', [(r['namespace'], r['key']) for r in rows[:5]], q=q)
    return {'results': _with_stale_refs(rows), 'query': q, 'count': len(rows)}


def _tool_list(args: Dict[str, Any]) -> Dict[str, Any]:
    rows = MemoryManager.list(
        namespace=args.get('namespace'),
        kind=args.get('kind'),
        limit=int(args.get('limit', 100)),
    )
    return {'memories': _with_stale_refs(rows), 'count': len(rows)}


def _tool_link(args: Dict[str, Any]) -> Dict[str, Any]:
    return MemoryManager.link(
        src_namespace=args['src_namespace'], src_key=args['src_key'],
        dst_namespace=args['dst_namespace'], dst_key=args['dst_key'],
        kind=args.get('kind', 'related-to'),
        weight=float(args.get('weight', 1.0)),
        created_by=_actor(),
    )


def _tool_neighbors(args: Dict[str, Any]) -> Dict[str, Any]:
    rows = MemoryManager.neighbors(
        namespace=args['namespace'], key=args['key'],
        depth=int(args.get('depth', 1)),
        kinds=args.get('kinds'),
    )
    return {'neighbors': rows, 'count': len(rows)}


def _tool_unlink(args: Dict[str, Any]) -> Dict[str, Any]:
    removed = MemoryManager.unlink(
        src_namespace=args['src_namespace'], src_key=args['src_key'],
        dst_namespace=args['dst_namespace'], dst_key=args['dst_key'],
        kind=args.get('kind'),
    )
    return {'removed': removed}


def _tool_forget(args: Dict[str, Any]) -> Dict[str, Any]:
    row = MemoryManager.soft_delete(
        namespace=args['namespace'], key=args['key'],
        source=_actor(),
    )
    return row


def _tool_stats(_args: Dict[str, Any]) -> Dict[str, Any]:
    return MemoryManager.stats()


_TOOL_IMPLS = {
    'memory_remember':  _tool_remember,
    'memory_feedback':  _tool_feedback,
    'memory_update':    _tool_update,
    'memory_recall':    _tool_recall,
    'memory_search':    _tool_search,
    'memory_list':      _tool_list,
    'memory_link':      _tool_link,
    'memory_neighbors': _tool_neighbors,
    'memory_unlink':    _tool_unlink,
    'memory_forget':    _tool_forget,
    'memory_stats':     _tool_stats,
}


def _tool_call(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    fn = _TOOL_IMPLS.get(name)
    if fn is None:
        raise ValueError(f'unknown tool: {name}')
    return fn(args or {})


# ───────────────────────────────────────────────────────────────────────────
# MCP method dispatch
# ───────────────────────────────────────────────────────────────────────────

SERVER_INFO = {
    'name': 'kube-coder-memory',
    'version': '1.0.0',
}
PROTOCOL_VERSION = '2024-11-05'
SUPPORTED_PROTOCOL_VERSIONS = ['2024-11-05', '2026-07-28']


def _content_text(payload: Any) -> List[Dict[str, Any]]:
    text = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    return [{'type': 'text', 'text': text}]


def _negotiate_protocol_version(params: Dict[str, Any]) -> str:
    """Echo back the protocol version the client asked for, when we speak it.

    The 2026-07-28 revision dropped the initialize handshake and moves the
    version onto `_meta`, so read both spellings. Anything we don't speak —
    or nothing at all — falls back to the version every shipping client
    (Claude Code, Codex, OpenCode, Ante) negotiates today.
    """
    want = None
    if isinstance(params, dict):
        want = params.get('protocolVersion')
        if not isinstance(want, str):
            meta = params.get('_meta')
            if isinstance(meta, dict):
                want = meta.get('io.modelcontextprotocol/protocolVersion')
    if isinstance(want, str) and want in SUPPORTED_PROTOCOL_VERSIONS:
        return want
    return PROTOCOL_VERSION


def _handle_initialize(params: Dict[str, Any]) -> Dict[str, Any]:
    return {
        'protocolVersion': _negotiate_protocol_version(params),
        'capabilities': {'tools': {'listChanged': False}},
        'serverInfo': SERVER_INFO,
    }


def _handle_discover(params: Dict[str, Any]) -> Dict[str, Any]:
    """`server/discover` (2026-07-28) — initialize's payload, no handshake.

    The stateless protocol has no handshake to carry the version, so the
    result also lists every version this server speaks.
    """
    result = _handle_initialize(params)
    result['supportedProtocolVersions'] = list(SUPPORTED_PROTOCOL_VERSIONS)
    return result


def _handle_tools_list(_params: Dict[str, Any]) -> Dict[str, Any]:
    return {'tools': TOOLS}


def _handle_tools_call(params: Dict[str, Any]) -> Dict[str, Any]:
    name = params.get('name')
    args = params.get('arguments') or {}
    if not isinstance(name, str):
        raise ValueError('tools/call requires string "name"')
    try:
        result = _tool_call(name, args)
        return {'content': _content_text(result), 'isError': False}
    except (ValidationError, NotFound, Conflict, MemErr) as e:
        return {
            'content': _content_text({'error': str(e), 'code': e.code}),
            'isError': True,
        }
    except Exception as e:  # surface failures to the model, not the transport
        _log(f'tool {name} failed: {e!r}\n{traceback.format_exc()}')
        return {
            'content': _content_text({'error': str(e), 'code': 'internal'}),
            'isError': True,
        }


_METHODS = {
    'initialize': _handle_initialize,
    'server/discover': _handle_discover,
    'tools/list': _handle_tools_list,
    'tools/call': _handle_tools_call,
}


def _serve() -> None:
    """Read newline-delimited JSON-RPC messages until EOF."""
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            req = json.loads(raw)
        except json.JSONDecodeError:
            _error(None, INVALID_REQUEST, 'invalid JSON')
            continue

        if isinstance(req, list):
            # We don't support batch requests; reply per-element so callers
            # that send a batch by accident at least see something.
            for r in req:
                _dispatch(r)
            continue
        _dispatch(req)


def _dispatch(req: Dict[str, Any]) -> None:
    if not isinstance(req, dict):
        _error(None, INVALID_REQUEST, 'request must be an object')
        return
    id_ = req.get('id')
    method = req.get('method')
    params = req.get('params') or {}

    # Notifications (no id) get no response per JSON-RPC spec. Specifically
    # `notifications/initialized` arrives after initialize and must be silently
    # swallowed.
    if id_ is None:
        return

    handler = _METHODS.get(method)
    if handler is None:
        _error(id_, METHOD_NOT_FOUND, f'unknown method: {method}')
        return
    try:
        result = handler(params)
    except ValueError as e:
        _error(id_, INVALID_PARAMS, str(e))
        return
    except Exception as e:
        _log(f'method {method} crashed: {e!r}\n{traceback.format_exc()}')
        _error(id_, INTERNAL_ERROR, str(e))
        return
    _reply(id_, result)


def main() -> int:
    try:
        _serve()
    except KeyboardInterrupt:
        pass
    except BrokenPipeError:
        pass
    except Exception as e:
        _log(f'fatal: {e!r}\n{traceback.format_exc()}')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
