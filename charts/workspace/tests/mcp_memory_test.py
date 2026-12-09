"""Unit tests for mcp_memory.py — the MCP server wrapping MemoryManager.

Covers identity/provenance, TTL helper, every tool handler (happy path +
not-found/validation errors), the content/JSON-RPC framing, and the
dispatch/serve loop (notifications, unknown method, bad params, batch,
invalid JSON).

DB-touching tests use the isolated-SQLite-store pattern from memory_test.py.
_send is patched to capture JSON-RPC frames without touching stdout.

Run with:    python3 -m unittest tests.mcp_memory_test
(from charts/workspace/)
"""

import contextlib
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import memory.store as _store_mod  # noqa: E402
import mcp_memory as mcp  # noqa: E402
from memory.manager import MemoryManager  # noqa: E402
from memory.store import MemoryStore  # noqa: E402


# ───────────────────────────────────────────────────────────────────────────
# Pure helpers (no DB)
# ───────────────────────────────────────────────────────────────────────────

@contextlib.contextmanager
def _env(**values):
    """Exactly these Build/chat ids in the environment: the suite itself may
    run inside a Build or a chat, which sets the real ones. patch.dict
    restores everything, popped names included, on exit."""
    with mock.patch.dict(os.environ, values, clear=False):
        for name in ('KC_TASK_ID', 'KC_HYPERVISOR_THREAD_ID'):
            if name not in values:
                os.environ.pop(name, None)
        yield


class ActorTests(unittest.TestCase):
    def test_default_actor(self):
        with _env():
            self.assertEqual(mcp._actor(), 'mcp:unknown')
            self.assertEqual(mcp._context(), ('api', 'unknown'))

    def test_task_actor(self):
        with _env(KC_TASK_ID='abc'):
            self.assertEqual(mcp._actor(), 'task:abc')

    def test_chat_actor(self):
        # #955: a chat turn has no KC_TASK_ID, only its thread id.
        with _env(KC_HYPERVISOR_THREAD_ID='th-1'):
            self.assertEqual(mcp._actor(), 'thread:th-1')
            self.assertEqual(mcp._context(), ('thread', 'th-1'))

    def test_a_build_wins_over_a_chat(self):
        with _env(KC_TASK_ID='abc', KC_HYPERVISOR_THREAD_ID='th-1'):
            self.assertEqual(mcp._context(), ('task', 'abc'))


class ExpiresAtTests(unittest.TestCase):
    def test_none_passthrough(self):
        self.assertIsNone(mcp._expires_at_from_days(None))

    def test_valid_days_future(self):
        out = mcp._expires_at_from_days(1)
        self.assertIsNotNone(out)
        self.assertGreater(out, time.time())

    def test_invalid_days(self):
        # A non-numeric string raises ValueError inside the helper → None.
        self.assertIsNone(mcp._expires_at_from_days('not-a-number'))


class ContentTextTests(unittest.TestCase):
    def test_wraps_json_text(self):
        out = mcp._content_text({'a': 1})
        self.assertEqual(out[0]['type'], 'text')
        self.assertEqual(json.loads(out[0]['text']), {'a': 1})

    def test_non_serializable_falls_back_to_str(self):
        out = mcp._content_text({'t': object()})
        self.assertIn('text', out[0])  # default=str prevents a raise


# ───────────────────────────────────────────────────────────────────────────
# Tool handlers (DB-touching)
# ───────────────────────────────────────────────────────────────────────────

class McpDBTestCase(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self._db = os.path.join(self._tmpdir.name, 'memory.db')
        self._orig_store = MemoryManager._store
        self._orig_init = _store_mod._INITIALIZED
        _store_mod._INITIALIZED = False
        MemoryManager._store = MemoryStore(self._db)
        self.addCleanup(self._restore)

    def _restore(self):
        MemoryManager._store = self._orig_store
        _store_mod._INITIALIZED = self._orig_init

    def remember(self, ns='user.t', key='k', value='v', **extra):
        return mcp._tool_remember({'namespace': ns, 'key': key, 'value': value, **extra})


class ToolHandlerTests(McpDBTestCase):
    def test_remember_then_recall(self):
        row = self.remember(value='hello')
        self.assertEqual(row['namespace'], 'user.t')
        self.assertEqual(row['value'], 'hello')
        recalled = mcp._tool_recall({'namespace': 'user.t', 'key': 'k'})
        self.assertEqual(recalled['value'], 'hello')

    def test_recall_missing_raises_notfound(self):
        from memory.manager import NotFound
        with self.assertRaises(NotFound):
            mcp._tool_recall({'namespace': 'no', 'key': 'where'})

    def test_remember_with_importance_and_ttl(self):
        row = self.remember(importance=0.9, expires_in_days=2, kind='preference')
        self.assertEqual(row['kind'], 'preference')

    def test_update_changes_value(self):
        self.remember(value='old')
        row = mcp._tool_update({'namespace': 'user.t', 'key': 'k', 'value': 'new'})
        self.assertEqual(row['value'], 'new')
        self.assertGreaterEqual(row['version'], 2)

    def test_search_returns_envelope(self):
        self.remember(key='a', value='alpha apple')
        out = mcp._tool_search({'q': 'alpha'})
        self.assertIn('results', out)
        self.assertEqual(out['query'], 'alpha')
        self.assertEqual(out['count'], len(out['results']))

    def test_a_chat_recall_is_attributed_to_its_thread(self):
        # #955 acceptance: not `mcp:unknown`, and it counts as a use.
        with _env(KC_HYPERVISOR_THREAD_ID='1796-abc'):
            self.remember(value='hello')
            mcp._tool_recall({'namespace': 'user.t', 'key': 'k'})
        refs = MemoryManager.refs(namespace='user.t', key='k')
        self.assertEqual({(r['ref_kind'], r['ref_id'], r['via']) for r in refs},
                         {('thread', '1796-abc', 'write'), ('thread', '1796-abc', 'recall')})
        row = MemoryManager.get(namespace='user.t', key='k')
        self.assertEqual((row['access_count'], row['source']), (1, 'thread:1796-abc'))

    def test_search_hits_keep_their_rank_and_never_count_as_use(self):
        with _env(KC_TASK_ID='t-1'):
            for key in ('a', 'b'):
                self.remember(key=key, value='alpha apple')
            mcp._tool_search({'q': 'alpha'})
        hits = [r for key in ('a', 'b')
                for r in MemoryManager.refs(namespace='user.t', key=key)
                if r['via'] == 'search_hit']
        self.assertEqual(sorted(r['hit_rank'] for r in hits), [1, 2])
        self.assertTrue(all(r['ref_kind'] == 'task' and r['query_hash'] for r in hits))
        for key in ('a', 'b'):
            self.assertEqual(MemoryManager.get(namespace='user.t', key=key)['access_count'], 0)

    def test_list_returns_envelope(self):
        self.remember(key='a')
        self.remember(key='b')
        out = mcp._tool_list({'namespace': 'user.t'})
        self.assertEqual(out['count'], 2)
        self.assertEqual(len(out['memories']), 2)

    def test_link_and_neighbors(self):
        self.remember(key='a')
        self.remember(key='b')
        mcp._tool_link({'src_namespace': 'user.t', 'src_key': 'a',
                        'dst_namespace': 'user.t', 'dst_key': 'b'})
        out = mcp._tool_neighbors({'namespace': 'user.t', 'key': 'a'})
        self.assertGreaterEqual(out['count'], 1)
        keys = {n['key'] for n in out['neighbors']}
        self.assertIn('b', keys)

    def test_forget_soft_deletes(self):
        self.remember(key='gone')
        mcp._tool_forget({'namespace': 'user.t', 'key': 'gone'})
        self.assertIsNone(MemoryManager.get(namespace='user.t', key='gone'))

    def test_stats_returns_dict(self):
        self.remember()
        out = mcp._tool_stats({})
        self.assertIsInstance(out, dict)

    def test_tool_call_dispatch_and_unknown(self):
        self.remember()
        self.assertIn('memories', mcp._tool_call('memory_list', {'namespace': 'user.t'}))
        with self.assertRaises(ValueError):
            mcp._tool_call('memory_bogus', {})


class FeedbackAndSupersedeToolTests(McpDBTestCase):
    """#956: rating a memory, replacing one, and the stale-file warning."""

    def call(self, name, args):
        res = mcp._handle_tools_call({'name': name, 'arguments': args})
        return res['isError'], json.loads(res['content'][0]['text'])

    def test_feedback_rates_flags_and_names_the_build(self):
        with _env(KC_TASK_ID='t-1'):
            self.remember(value='deploy with kubectl')
            out = mcp._tool_feedback({'namespace': 'user.t', 'key': 'k',
                                      'verdict': 'wrong', 'note': 'we use helm now'})
        self.assertEqual(out, {'namespace': 'user.t', 'key': 'k', 'verdict': 'wrong',
                               'confidence': 0.5, 'needs_review': True})
        row = MemoryManager.get(namespace='user.t', key='k')
        self.assertEqual((row['review_by'], row['review_note']),
                         ('task:t-1', 'we use helm now'))

    def test_feedback_errors_are_validation_errors(self):
        self.remember()
        for args in ({'namespace': 'user.t', 'key': 'k', 'verdict': 'meh'},
                     {'key': 'k', 'verdict': 'wrong'}):
            with self.subTest(args=args):
                is_error, body = self.call('memory_feedback', args)
                self.assertTrue(is_error)
                self.assertEqual(body['code'], 'validation')
        is_error, body = self.call('memory_feedback', {
            'namespace': 'user.t', 'key': 'ghost', 'verdict': 'wrong'})
        self.assertEqual((is_error, body['code']), (True, 'not_found'))

    def test_remember_with_supersedes_replaces_and_traces_both(self):
        with _env(KC_TASK_ID='t-1'):
            self.remember(key='old', value='deploy with kubectl')
            row = self.remember(key='new', value='deploy with helm',
                                supersedes={'namespace': 'user.t', 'key': 'old'})
        self.assertEqual(row['superseded'], {'namespace': 'user.t', 'key': 'old'})
        self.assertIsNone(MemoryManager.get(namespace='user.t', key='old'))
        old_refs = MemoryManager.refs(namespace='user.t', key='old')
        self.assertEqual([(r['ref_id'], r['via']) for r in old_refs],
                         [('t-1', 'write'), ('t-1', 'write')])

    def test_supersedes_must_be_an_object(self):
        self.remember(key='old')
        is_error, body = self.call('memory_remember', {
            'namespace': 'user.t', 'key': 'new', 'value': 'v',
            'supersedes': 'user.t.old'})
        self.assertEqual((is_error, body['code']), (True, 'validation'))
        self.assertIsNotNone(MemoryManager.get(namespace='user.t', key='old'))

    def test_recalling_a_replaced_memory_points_at_the_replacement(self):
        self.remember(key='old')
        self.remember(key='new', supersedes={'namespace': 'user.t', 'key': 'old'})
        is_error, body = self.call('memory_recall', {'namespace': 'user.t', 'key': 'old'})
        self.assertTrue(is_error)
        self.assertIn('replaced by user.t/new', body['error'])

    def test_recall_warns_about_files_that_are_gone(self):
        os.makedirs(os.path.join(self._tmpdir.name, 'src'))
        self.remember(value='entry point is src/gone.py')
        with mock.patch.object(mcp, '_work_dir', return_value=self._tmpdir.name):
            row = mcp._tool_recall({'namespace': 'user.t', 'key': 'k'})
            hits = mcp._tool_search({'q': 'entry point'})['results']
        self.assertEqual(row['stale_refs'], ['src/gone.py'])
        self.assertIn('no longer exist: src/gone.py', row['warning'])
        self.assertEqual(hits[0]['stale_refs'], ['src/gone.py'])

    def test_work_dir_is_trusted_only_inside_the_workspace_home(self):
        for cwd, expected in (('/home/dev', '/home/dev'),
                              ('/home/dev/kube-coder', '/home/dev/kube-coder'),
                              ('/home/devil', None), ('/tmp/x', None)):
            with self.subTest(cwd=cwd), mock.patch.object(mcp.os, 'getcwd',
                                                          return_value=cwd):
                self.assertEqual(mcp._work_dir(), expected)
        with mock.patch.object(mcp.os, 'getcwd', side_effect=OSError('gone')):
            self.assertIsNone(mcp._work_dir())


# ───────────────────────────────────────────────────────────────────────────
# MCP method dispatch / framing
# ───────────────────────────────────────────────────────────────────────────

class HandleToolsCallTests(McpDBTestCase):
    def test_success_is_not_error(self):
        self.remember()
        res = mcp._handle_tools_call({'name': 'memory_list', 'arguments': {'namespace': 'user.t'}})
        self.assertFalse(res['isError'])
        body = json.loads(res['content'][0]['text'])
        self.assertEqual(body['count'], 1)

    def test_notfound_is_error_with_code(self):
        res = mcp._handle_tools_call({'name': 'memory_recall',
                                      'arguments': {'namespace': 'x', 'key': 'y'}})
        self.assertTrue(res['isError'])
        body = json.loads(res['content'][0]['text'])
        self.assertIn('error', body)

    def test_non_string_name_raises_valueerror(self):
        with self.assertRaises(ValueError):
            mcp._handle_tools_call({'name': 123})

    def test_unknown_tool_is_error(self):
        res = mcp._handle_tools_call({'name': 'memory_nope', 'arguments': {}})
        self.assertTrue(res['isError'])


class StaticHandlerTests(unittest.TestCase):
    def test_initialize(self):
        out = mcp._handle_initialize({})
        self.assertEqual(out['protocolVersion'], mcp.PROTOCOL_VERSION)
        self.assertEqual(out['serverInfo']['name'], 'kube-coder-memory')

    def test_tools_list(self):
        out = mcp._handle_tools_list({})
        names = {t['name'] for t in out['tools']}
        self.assertIn('memory_remember', names)
        self.assertIn('memory_forget', names)
        # #956: the rating tool, and replacing a memory on write.
        self.assertIn('memory_feedback', names)
        remember = next(t for t in out['tools'] if t['name'] == 'memory_remember')
        self.assertIn('supersedes', remember['inputSchema']['properties'])
        self.assertEqual(set(mcp._TOOL_IMPLS), names)


class ProtocolVersionTests(unittest.TestCase):
    """The version we answer with must follow the client, not a hardcode."""

    def test_supported_version_is_echoed(self):
        out = mcp._handle_initialize({'protocolVersion': '2026-07-28'})
        self.assertEqual(out['protocolVersion'], '2026-07-28')

    def test_version_read_from_meta_when_params_lack_it(self):
        out = mcp._handle_initialize(
            {'_meta': {'io.modelcontextprotocol/protocolVersion': '2026-07-28'}})
        self.assertEqual(out['protocolVersion'], '2026-07-28')

    def test_unsupported_version_falls_back(self):
        out = mcp._handle_initialize({'protocolVersion': '1999-01-01'})
        self.assertEqual(out['protocolVersion'], mcp.PROTOCOL_VERSION)

    def test_absent_or_malformed_params_fall_back(self):
        for params in ({}, None, 'not-a-dict', {'protocolVersion': 7}):
            self.assertEqual(mcp._handle_initialize(params)['protocolVersion'],
                             mcp.PROTOCOL_VERSION)


class ServerDiscoverTests(unittest.TestCase):
    """`server/discover` (2026-07-28): initialize's payload, no handshake."""

    def test_registered_as_a_method(self):
        self.assertIs(mcp._METHODS['server/discover'], mcp._handle_discover)

    def test_returns_server_identity_and_supported_versions(self):
        out = mcp._handle_discover({})
        self.assertEqual(out['serverInfo'], mcp.SERVER_INFO)
        self.assertIn('tools', out['capabilities'])
        self.assertEqual(out['supportedProtocolVersions'],
                         ['2024-11-05', '2026-07-28'])

    def test_negotiates_like_initialize(self):
        out = mcp._handle_discover({'protocolVersion': '2026-07-28'})
        self.assertEqual(out['protocolVersion'], '2026-07-28')

    def test_does_not_mutate_the_shared_version_list(self):
        mcp._handle_discover({})['supportedProtocolVersions'].append('nope')
        self.assertEqual(mcp.SUPPORTED_PROTOCOL_VERSIONS,
                         ['2024-11-05', '2026-07-28'])


class DispatchTests(unittest.TestCase):
    def _capture(self, req):
        with mock.patch.object(mcp, '_send') as send:
            mcp._dispatch(req)
        return send

    def test_non_dict_request_errors(self):
        send = self._capture(['not', 'a', 'dict'])
        self.assertEqual(send.call_args[0][0]['error']['code'], mcp.INVALID_REQUEST)

    def test_notification_no_id_is_swallowed(self):
        send = self._capture({'method': 'notifications/initialized'})
        send.assert_not_called()

    def test_unknown_method(self):
        send = self._capture({'id': 1, 'method': 'bogus'})
        self.assertEqual(send.call_args[0][0]['error']['code'], mcp.METHOD_NOT_FOUND)

    def test_value_error_maps_to_invalid_params(self):
        with mock.patch.dict(mcp._METHODS, {'boom': mock.Mock(side_effect=ValueError('bad'))}):
            send = self._capture({'id': 2, 'method': 'boom'})
        self.assertEqual(send.call_args[0][0]['error']['code'], mcp.INVALID_PARAMS)

    def test_internal_error_on_generic_exception(self):
        with mock.patch.dict(mcp._METHODS, {'boom': mock.Mock(side_effect=RuntimeError('x'))}):
            send = self._capture({'id': 3, 'method': 'boom'})
        self.assertEqual(send.call_args[0][0]['error']['code'], mcp.INTERNAL_ERROR)

    def test_success_replies_with_result(self):
        send = self._capture({'id': 4, 'method': 'initialize'})
        self.assertIn('result', send.call_args[0][0])


class ServeTests(unittest.TestCase):
    def _serve(self, text):
        import io
        with mock.patch.object(sys, 'stdin', io.StringIO(text)), \
             mock.patch.object(mcp, '_dispatch') as disp, \
             mock.patch.object(mcp, '_error') as err:
            mcp._serve()
        return disp, err

    def test_skips_blank_lines(self):
        disp, err = self._serve('\n   \n')
        disp.assert_not_called()
        err.assert_not_called()

    def test_invalid_json_errors(self):
        disp, err = self._serve('{bad json\n')
        err.assert_called_once()
        self.assertEqual(err.call_args[0][1], mcp.INVALID_REQUEST)

    def test_batch_dispatches_each_element(self):
        line = json.dumps([{'id': 1, 'method': 'initialize'},
                           {'id': 2, 'method': 'initialize'}])
        disp, _ = self._serve(line + '\n')
        self.assertEqual(disp.call_count, 2)

    def test_single_request_dispatched(self):
        disp, _ = self._serve(json.dumps({'id': 1, 'method': 'initialize'}) + '\n')
        disp.assert_called_once()


class MainTests(unittest.TestCase):
    def test_main_returns_zero_on_clean_serve(self):
        with mock.patch.object(mcp, '_serve'):
            self.assertEqual(mcp.main(), 0)

    def test_main_returns_one_on_fatal(self):
        with mock.patch.object(mcp, '_serve', side_effect=RuntimeError('boom')):
            self.assertEqual(mcp.main(), 1)

    def test_main_swallows_keyboard_interrupt(self):
        with mock.patch.object(mcp, '_serve', side_effect=KeyboardInterrupt):
            self.assertEqual(mcp.main(), 0)


if __name__ == '__main__':
    unittest.main()
