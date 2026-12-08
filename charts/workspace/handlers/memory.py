"""Memory API: the dashboard's Memory tab, mirroring the MCP tools (#100).

Sixteen routes across three verbs — the largest domain migrated so far, and
the one #733's inventory flagged for its `{ns}/{key}` sub-resource family.

## About that ordering hazard

It is **presentational, not load-bearing**, and the tests below say so rather
than implying otherwise. A namespace or key is `[a-zA-Z0-9._-]+`, which
excludes `/`, and every pattern is `$`-anchored — so `{ns}/{key}` cannot
swallow `{ns}/{key}/history` no matter where it sits, and `stats` / `export`
are one segment where `{ns}/{key}` needs two. Registration still follows the
chain's order, because the day someone widens a charset to include `/` the
order is what saves them.

## Two adapters, and why they exist rather than edits

The moved bodies are byte-identical apart from the `handlers.server.` prefix,
which leaves two dispatch-site conversions with nowhere to live. Rather than
change a handler's signature or its first line, each gets a one-line adapter
named by the route — the conversion stays visible, and the handler a reviewer
diffs against the old file is untouched:

  * `route_memory_unlink` — the table passes capture groups as strings and
    `unlink_by_id` matches an INTEGER primary key.
  * `route_memory_neighbors` — `query=True` hands the parsed query string to
    the handler first, and this is the one handler that takes it last.

## The last of `memory_query`

`do_GET` parsed the query string inline for exactly two handlers in this
domain (`handle_memory_list`, `handle_memory_neighbors`); PR 2 turned that
into the table's `query=` column, and with this domain gone the two locals
leave `do_GET` with it.
"""
from observability_logging import legacy_log

import json
import re
import sys

import approval_auth
import handlers
from handlers.routing import RouteTable

#: A Build or chat id, the only shape a context header or a stored ref may
#: carry before it is used to look anything up on disk (#955).
_REF_ID_RE = re.compile(r'[A-Za-z0-9_-]{1,64}')


def _thread_meta(thread_id):
    """A chat's meta, or None when chats are unavailable or it doesn't exist.
    The caller has already checked `thread_id` against _REF_ID_RE."""
    server = handlers.server
    if not getattr(server, '_HYPERVISOR_AVAILABLE', False):
        return None
    session = server.HypervisorSession.get(thread_id)
    return session.read_meta() if session is not None else None


def _clip(text, limit):
    flat = ' '.join(str(text or '').split())
    return flat if len(flat) <= limit else flat[:limit - 1].rstrip() + '…'


class MemoryRoutes:
    """BrowserHandler methods backing `ROUTES`."""

    # --- Memory API handlers ---------------------------------------------
    # The dashboard's Memory tab consumes these endpoints. They mirror the
    # MCP tool surface (mcp_memory.py) so the dashboard and Claude share a
    # single SQLite store with consistent semantics.

    def _memory_unavailable(self):
        if handlers.server._MEMORY_AVAILABLE:
            return False
        self.send_json({
            'error': 'memory subsystem unavailable',
            'detail': 'memory.manager failed to import; check server logs',
        }, 503)
        return True

    def _memory_error(self, e):
        if isinstance(e, handlers.server.MemNotFound):
            self.send_json({'error': str(e), 'code': 'not_found'}, 404)
            return
        if isinstance(e, handlers.server.MemConflict):
            self.send_json({'error': str(e), 'code': 'conflict'}, 409)
            return
        if isinstance(e, handlers.server.MemValidationError):
            self.send_json({'error': str(e), 'code': 'validation'}, 400)
            return
        if isinstance(e, handlers.server.MemError):
            self.send_json({'error': str(e), 'code': e.code}, 400)
            return
        legacy_log('workspace', f'[memory] internal error: {e}', file=sys.stderr)
        self.send_json({'error': str(e), 'code': 'internal'}, 500)

    # --- Access trace (#955) ---------------------------------------------
    # Who used a memory, and how. Agents reach this API from a Build or a
    # chat; a person reaches it from the dashboard. Only an agent's lookups
    # and what it was handed count as use (memory/manager.py, log_refs).

    def _memory_caller(self):
        """('task', id) or ('thread', id) for an agent calling from a Build or
        chat, else None (a person, or a client with no context).

        A chat's runner context is verified server-side. The task and thread
        headers count only with a valid bearer token (its holder already has
        the whole API, so this labels the trace and grants nothing) and only
        when they name a Build or chat that exists. Never raises.
        """
        try:
            thread_id = approval_auth.runner_thread(self.headers)
            if thread_id:
                return 'thread', thread_id
            auth = self.headers.get('Authorization', '')
            if not (auth.startswith('Bearer ') and
                    handlers.server.ClaudeTaskManager.verify_token(auth[7:].strip())):
                return None
            task_id = (self.headers.get('X-KC-Task-Id') or '').strip()
            if (_REF_ID_RE.fullmatch(task_id)
                    and handlers.server.ClaudeTaskManager.read_meta(task_id) is not None):
                return 'task', task_id
            thread_id = (self.headers.get('X-KC-Hypervisor-Thread') or '').strip()
            if _REF_ID_RE.fullmatch(thread_id) and _thread_meta(thread_id) is not None:
                return 'thread', thread_id
        except Exception as e:
            legacy_log('workspace', f'[memory] resolving the caller failed: {e}',
                       file=sys.stderr)
        return None

    def _person_ref(self):
        """(ref_kind, ref_id) for a person or client with no Build/chat."""
        kind, _, ident = self._memory_actor().partition(':')
        if kind == 'api':
            return 'api', ident or 'unknown'
        return 'dashboard', ident or 'browser'

    @staticmethod
    def _ref_label(ref_kind, ref_id):
        """(label, linkable) for who used a memory: `linkable` when it is a
        Build or chat that still exists, so the page can link to it.
        Never raises."""
        try:
            if ref_kind == 'task' and _REF_ID_RE.fullmatch(ref_id):
                meta = handlers.server.ClaudeTaskManager.read_meta(ref_id)
                if meta is None:
                    return 'Deleted build', False
                return ((meta.get('name') or '').strip()
                        or _clip(meta.get('prompt'), 60) or 'Build'), True
            if ref_kind == 'thread' and _REF_ID_RE.fullmatch(ref_id):
                meta = _thread_meta(ref_id)
                if meta is None or meta.get('deleted_at'):
                    return 'Deleted chat', False
                return (meta.get('title') or '').strip() or 'Chat', True
            if ref_kind == 'dashboard':
                return 'Dashboard', False
            if ref_kind == 'api':
                return ('Unknown session' if ref_id == 'unknown' else 'API client'), False
        except Exception as e:
            legacy_log('workspace', f'[memory] label for {ref_kind}:{ref_id} failed: {e}',
                       file=sys.stderr)
        return 'Unknown session', False

    @staticmethod
    def _with_stale_refs(rows):
        """Mark rows whose value names files that are gone (#956). Absolute
        workspace paths only: the dashboard has no working folder to resolve
        a repo-relative path against. Never raises."""
        checker = getattr(handlers.server, 'memory_stale_refs', None)
        return checker.annotate(rows) if checker is not None else rows

    def send_memory_trace(self, ref_kind, ref_id):
        """Body of GET …/{id}/memory for a Build or chat the caller has
        already found: the memories it used, grouped by the client."""
        if self._memory_unavailable():
            return
        try:
            rows = handlers.server.MemoryManager.trace(ref_kind=ref_kind, ref_id=ref_id)
        except Exception as e:
            legacy_log('workspace', f'[memory] trace {ref_kind}:{ref_id} failed: {e}',
                       file=sys.stderr)
            self.send_json({'error': "Couldn't load memories.", 'code': 'internal'}, 500)
            return
        self.send_json({'memories': rows, 'total': len(rows)})

    def handle_memory_list(self, query):
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if self._memory_unavailable():
            return
        q = (query.get('q') or [None])[0]
        try:
            rows = handlers.server.MemoryManager.list(
                namespace=(query.get('namespace') or [None])[0],
                kind=(query.get('kind') or [None])[0],
                q=q,
                limit=int((query.get('limit') or ['500'])[0]),
                # Namespace-scoped retrieval (#359): confines results to one
                # namespace root and everything nested under it, so a
                # project-bound caller (the inject hook) never sees a sibling
                # project's memories — plus `user.*`, which a scoped read always
                # includes (#593). Absent => workspace-global, as before.
                namespace_scope=(query.get('namespace_scope') or [None])[0],
                # Only memories an agent flagged stale or wrong (#956).
                needs_review=(query.get('needs_review') or [''])[0] in ('1', 'true'),
            )
        except Exception as e:
            self._memory_error(e); return
        # An agent's search (the dashboard MCP's search_memory) is recorded as
        # hits against its Build or chat (#955). A hit is not a use, so this
        # never moves ranking. The SPA filters client-side and never sends q.
        caller = self._memory_caller() if q else None
        if caller:
            handlers.server.MemoryManager.log_refs(
                ref_kind=caller[0], ref_id=caller[1], via='search_hit',
                keys=[(r['namespace'], r['key']) for r in rows[:5]], query=q)
        self.send_json({'memories': self._with_stale_refs(rows), 'count': len(rows)})

    def handle_memory_get(self, namespace, key):
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if self._memory_unavailable():
            return
        try:
            row = handlers.server.MemoryManager.get(namespace=namespace, key=key)
        except Exception as e:
            self._memory_error(e); return
        if row is None:
            self.send_json({'error': 'not found', 'code': 'not_found'}, 404)
            return
        # Someone opened it (#955): logged as a view, which never changes its
        # ranking or its "used N times" count.
        ref_kind, ref_id = self._person_ref()
        handlers.server.MemoryManager.log_ref(
            namespace=namespace, key=key, ref_kind=ref_kind, ref_id=ref_id,
            via='view')
        self.send_json({'memory': self._with_stale_refs([row])[0]})

    def handle_memory_history(self, namespace, key):
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if self._memory_unavailable():
            return
        try:
            rows = handlers.server.MemoryManager.history(namespace=namespace, key=key)
        except Exception as e:
            self._memory_error(e); return
        self.send_json({'revisions': rows, 'count': len(rows)})

    def handle_memory_refs(self, namespace, key):
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if self._memory_unavailable():
            return
        try:
            rows = handlers.server.MemoryManager.refs(namespace=namespace, key=key)
            used_by = handlers.server.MemoryManager.used_by(namespace=namespace, key=key)
        except Exception as e:
            self._memory_error(e); return
        # `by_ref` (#955): one entry per Build, chat or client, with a label,
        # for the memory's "Used by" tab. `refs` keeps its raw shape.
        for entry in used_by:
            entry['label'], entry['linkable'] = self._ref_label(
                entry['ref_kind'], entry['ref_id'])
        self.send_json({'refs': rows, 'count': len(rows), 'by_ref': used_by})

    def handle_memory_relations(self, namespace, key):
        """GET /api/memory/{ns}/{key}/relations — the memory's graph edges with
        ids, so the dashboard can render + unlink them (#134)."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if self._memory_unavailable():
            return
        try:
            rows = handlers.server.MemoryManager.relations(namespace=namespace, key=key)
        except Exception as e:
            self._memory_error(e); return
        self.send_json({'relations': rows, 'count': len(rows)})

    def handle_memory_neighbors(self, namespace, key, query):
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if self._memory_unavailable():
            return
        depth = int((query.get('depth') or ['1'])[0])
        kinds = query.get('kind') or query.get('kinds') or None
        try:
            rows = handlers.server.MemoryManager.neighbors(
                namespace=namespace, key=key, depth=depth,
                kinds=kinds,
            )
        except Exception as e:
            self._memory_error(e); return
        self.send_json({'neighbors': rows, 'count': len(rows)})

    def handle_memory_stats(self):
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if self._memory_unavailable():
            return
        try:
            stats = handlers.server.MemoryManager.stats()
            # Surface syncer status so the dashboard can show "last
            # imported N from Claude's auto-memory · X minutes ago".
            try:
                stats['claude_sync'] = handlers.server.ClaudeMemorySyncer.status()
            except Exception:
                pass
            # Surface embedding-worker status so the Memory tab can show the
            # semantic-search backlog draining (or that it's disabled).
            try:
                stats['embedding_worker'] = handlers.server.EmbeddingWorker.status()
            except Exception:
                pass
            self.send_json(stats)
        except Exception as e:
            self._memory_error(e)

    def handle_memory_sync_claude(self):
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if self._memory_unavailable():
            return
        try:
            res = handlers.server.ClaudeMemorySyncer.trigger_sync()
        except Exception as e:
            self._memory_error(e); return
        self.send_json({'status': 'ok', 'result': res})

    def handle_memory_upsert(self):
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if self._memory_unavailable():
            return
        try:
            data = self.read_json_body()
        except (json.JSONDecodeError, ValueError):
            self.send_json({'error': 'Invalid JSON body'}, 400)
            return
        if not isinstance(data, dict):
            self.send_json({'error': 'body must be an object'}, 400)
            return
        manager = handlers.server.MemoryManager
        try:
            # `supersedes` (#956): this save replaces an older memory, which is
            # retired and linked in the same transaction.
            old = manager.parse_supersedes(data.get('supersedes'))
            fields = dict(
                namespace=data.get('namespace', ''),
                key=data.get('key', ''),
                value=data.get('value', ''),
                kind=data.get('kind', 'semantic'),
                tags=data.get('tags', '') or '',
                importance=float(data.get('importance', 0.5)),
                source=self._memory_actor(),
                expires_at=data.get('expires_at'),
            )
            if old is None:
                row = manager.upsert(
                    confidence=float(data.get('confidence', 1.0)), **fields)
            else:
                row = manager.supersede(old_namespace=old[0], old_key=old[1], **fields)
        except Exception as e:
            self._memory_error(e); return
        # A save: attributed to the agent's Build or chat when there is one.
        # A replacing save also wrote the memory it retired.
        ref_kind, ref_id = self._memory_caller() or self._person_ref()
        manager.log_refs(
            ref_kind=ref_kind, ref_id=ref_id, via='write',
            keys=[(row['namespace'], row['key'])] + ([old] if old else []))
        handlers.server.EventBroker.publish('memory.changed', {
            'op': 'supersede' if old else 'upsert',
            'namespace': row['namespace'], 'key': row['key'],
        })
        # Feed (#469): a recorded decision is feed-worthy. tags_list is on the
        # row; fall back to splitting the raw tags string.
        tags = row.get('tags_list')
        if tags is None:
            tags = [t.strip() for t in (row.get('tags') or '').split(',') if t.strip()]
        if 'decision' in tags:
            handlers.server.FeedManager.emit_decision(row['namespace'], row['key'], row.get('value') or '')
        self.send_json({'memory': row}, 200)

    def handle_memory_review(self, namespace, key):
        """POST /api/memory/{ns}/{key}/review — a person settles an agent's
        "needs review" flag (#956). Body {action: 'resolve'}: the memory is
        still right, so the flag clears and full trust is restored. (To fix
        it instead, the person edits it, which clears the flag too.)
        Mutating; readonly-gated by the do_POST chokepoint."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if self._memory_unavailable():
            return
        try:
            data = self.read_json_body()
        except (json.JSONDecodeError, ValueError):
            self.send_json({'error': 'Invalid JSON body'}, 400)
            return
        if not isinstance(data, dict) or data.get('action') != 'resolve':
            self.send_json({'error': 'Unknown action.', 'code': 'validation'}, 400)
            return
        try:
            row = handlers.server.MemoryManager.resolve_review(
                namespace=namespace, key=key, source=self._memory_actor())
        except handlers.server.MemNotFound:
            self.send_json({'error': 'This memory no longer exists.',
                            'code': 'not_found'}, 404)
            return
        except Exception as e:
            self._memory_error(e); return
        handlers.server.EventBroker.publish('memory.changed', {
            'op': 'review', 'namespace': namespace, 'key': key,
        })
        self.send_json({'memory': self._with_stale_refs([row])[0]})

    def handle_memory_delete(self, namespace, key):
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if self._memory_unavailable():
            return
        try:
            row = handlers.server.MemoryManager.soft_delete(
                namespace=namespace, key=key,
                source=self._memory_actor(),
            )
        except Exception as e:
            self._memory_error(e); return
        handlers.server.EventBroker.publish('memory.changed', {
            'op': 'delete', 'namespace': namespace, 'key': key,
        })
        self.send_json({'memory': row, 'deleted': True})

    def handle_memory_link(self, namespace, key):
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if self._memory_unavailable():
            return
        try:
            data = self.read_json_body()
        except (json.JSONDecodeError, ValueError):
            self.send_json({'error': 'Invalid JSON body'}, 400)
            return
        if not isinstance(data, dict):
            self.send_json({'error': 'body must be an object'}, 400)
            return
        try:
            rel = handlers.server.MemoryManager.link(
                src_namespace=namespace, src_key=key,
                dst_namespace=data.get('dst_namespace', ''),
                dst_key=data.get('dst_key', ''),
                kind=data.get('kind', 'related-to'),
                weight=float(data.get('weight', 1.0)),
                created_by=self._memory_actor(),
            )
        except Exception as e:
            self._memory_error(e); return
        handlers.server.EventBroker.publish('memory.changed', {
            'op': 'link', 'namespace': namespace, 'key': key,
        })
        self.send_json({'relation': rel}, 201)

    def handle_memory_unlink(self, namespace, key, relation_id):
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if self._memory_unavailable():
            return
        try:
            deleted = handlers.server.MemoryManager.unlink_by_id(
                relation_id=relation_id, namespace=namespace, key=key)
        except Exception as e:
            self._memory_error(e); return
        if deleted:
            handlers.server.EventBroker.publish('memory.changed', {
                'op': 'unlink', 'namespace': namespace, 'key': key,
            })
        self.send_json({'deleted': deleted}, 200 if deleted else 404)

    def handle_memory_consolidate(self):
        """Phase 1 stub. Returns 202 with a no-op so the dashboard button can
        be wired ahead of Phase 3 landing the real worker."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if self._memory_unavailable():
            return
        self.send_json({
            'status': 'queued',
            'detail': 'consolidation worker activates in Phase 3',
        }, 202)

    def handle_memory_export(self):
        """GET /api/memory/export — JSON dump of live memories + relations,
        suitable for backup or moving a corpus between workspaces (#107)."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if self._memory_unavailable():
            return
        try:
            payload = handlers.server.MemoryManager.export_json()
        except Exception as e:
            self._memory_error(e); return
        self.send_json(payload)

    def handle_memory_import(self):
        """POST /api/memory/_import — load a corpus produced by export. Body:
        {memories:[...], relations:[...], mode?:'merge'|'skip'}. Mutating, so
        the do_POST readonly chokepoint already gates it (#107)."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if self._memory_unavailable():
            return
        try:
            data = self.read_json_body()
        except (json.JSONDecodeError, ValueError):
            self.send_json({'error': 'Invalid JSON body'}, 400)
            return
        if not isinstance(data, dict):
            self.send_json({'error': 'body must be an object'}, 400)
            return
        try:
            res = handlers.server.MemoryManager.import_json(
                data, mode=data.get('mode', 'merge'),
                source=self._memory_actor())
        except Exception as e:
            self._memory_error(e); return
        handlers.server.EventBroker.publish('memory.changed', {'op': 'import'})
        self.send_json({'status': 'ok', 'result': res})

    def handle_memory_purge(self):
        """POST /api/memory/_purge — hard-delete soft-deleted and (#956)
        expired memories and VACUUM. Body: {older_than_days?: number}.
        Mutating; readonly-gated by the do_POST chokepoint (#107)."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if self._memory_unavailable():
            return
        older = None
        try:
            data = self.read_json_body()  # {} when body is empty
            if isinstance(data, dict) and data.get('older_than_days') is not None:
                older = float(data['older_than_days'])
        except (json.JSONDecodeError, ValueError):
            self.send_json({'error': 'Invalid JSON body'}, 400)
            return
        try:
            res = handlers.server.MemoryManager.purge_deleted(older_than_days=older)
        except Exception as e:
            self._memory_error(e); return
        handlers.server.EventBroker.publish('memory.changed', {'op': 'purge'})
        self.send_json({'status': 'ok', 'result': res})

    # --- Adapters: the two dispatch-site conversions (see module docstring) --

    def route_memory_neighbors(self, query, namespace, key):
        """`query=True` puts the parsed query string first; this handler
        takes it last."""
        self.handle_memory_neighbors(namespace, key, query)

    def route_memory_unlink(self, namespace, key, relation_id):
        """Capture groups arrive as strings; `unlink_by_id` matches an
        INTEGER primary key, so a string would never match a row."""
        self.handle_memory_unlink(namespace, key, int(relation_id))


#: Consulted by do_GET, do_POST and do_DELETE where each verb's branches used
#: to sit. Registration order is the chain's order.
ROUTES = RouteTable()

#: A namespace or a key. No '/', which is what makes the sub-resource routes
#: below unable to collide with the bare `{ns}/{key}` one.
_SEG = r'([a-zA-Z0-9._-]+)'

ROUTES.add('GET', '/api/memory', 'handle_memory_list', query=True)
ROUTES.add('GET', '/api/memory/stats', 'handle_memory_stats')
ROUTES.add('GET', '/api/memory/export', 'handle_memory_export')
# The sub-resource family, ahead of the bare `{ns}/{key}` read. Anchored and
# slash-free, so today this order is documentation rather than dispatch.
ROUTES.add('GET', re.compile(rf'^/api/memory/{_SEG}/{_SEG}/history$'),
           'handle_memory_history')
ROUTES.add('GET', re.compile(rf'^/api/memory/{_SEG}/{_SEG}/refs$'),
           'handle_memory_refs')
ROUTES.add('GET', re.compile(rf'^/api/memory/{_SEG}/{_SEG}/relations$'),
           'handle_memory_relations')
ROUTES.add('GET', re.compile(rf'^/api/memory/{_SEG}/{_SEG}/neighbors$'),
           'route_memory_neighbors', query=True)
ROUTES.add('GET', re.compile(rf'^/api/memory/{_SEG}/{_SEG}$'),
           'handle_memory_get')

ROUTES.add('POST', '/api/memory', 'handle_memory_upsert')
ROUTES.add('POST', '/api/memory/_consolidate', 'handle_memory_consolidate')
ROUTES.add('POST', '/api/memory/_sync_claude', 'handle_memory_sync_claude')
ROUTES.add('POST', '/api/memory/_import', 'handle_memory_import')
ROUTES.add('POST', '/api/memory/_purge', 'handle_memory_purge')
# Was in do_POST's regex block, ~160 lines below the five exact routes above.
ROUTES.add('POST', re.compile(rf'^/api/memory/{_SEG}/{_SEG}/relations$'),
           'handle_memory_link')
ROUTES.add('POST', re.compile(rf'^/api/memory/{_SEG}/{_SEG}/review$'),
           'handle_memory_review')

ROUTES.add('DELETE', re.compile(rf'^/api/memory/{_SEG}/{_SEG}/relations/(\d+)$'),
           'route_memory_unlink')
ROUTES.add('DELETE', re.compile(rf'^/api/memory/{_SEG}/{_SEG}$'),
           'handle_memory_delete')
