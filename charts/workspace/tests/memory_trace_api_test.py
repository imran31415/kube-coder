"""The memory access trace over HTTP (#955), against a real server and a
throwaway memory database.

- Opening a memory in the dashboard is logged as a view and never changes
  its ranking or its "used N times" count (acceptance).
- An agent's search (the dashboard MCP's `search_memory`) is logged as hits
  against its Build or chat, but only when the bearer token is valid and the
  Build or chat exists; a person's request logs no hits.
- GET /api/claude/tasks/{id}/memory and /api/hypervisor/threads/{id}/memory
  list what a Build or chat used (acceptance: a Build's recalls show up).
- /refs gains `by_ref`, one labelled entry per Build, chat or client.

Run with:    python3 -m unittest tests.memory_trace_api_test
(from charts/workspace/)
"""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import memory.store as _store_mod  # noqa: E402
import server  # noqa: E402
from handlers import memory as memory_handlers  # noqa: E402
from memory.manager import MemoryManager  # noqa: E402
from memory.store import MemoryStore  # noqa: E402
from tests.http_harness import EndpointTestCase  # noqa: E402

CTM = server.ClaudeTaskManager
TOKEN = 'good-token'
AGENT = {'Authorization': f'Bearer {TOKEN}', 'X-KC-Task-Id': 'b-1'}


class TraceApiTestCase(EndpointTestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tasks = os.path.join(tmp.name, 'tasks')
        os.makedirs(os.path.join(tasks, 'b-1'))
        with open(os.path.join(tasks, 'b-1', 'task.json'), 'w') as f:
            json.dump({'task_id': 'b-1', 'name': 'Fix login', 'prompt': 'p'}, f)

        orig = (MemoryManager._store, _store_mod._INITIALIZED)
        _store_mod._INITIALIZED = False
        MemoryManager._store = MemoryStore(os.path.join(tmp.name, 'memory.db'))
        self.addCleanup(lambda: (setattr(MemoryManager, '_store', orig[0]),
                                 setattr(_store_mod, '_INITIALIZED', orig[1])))

        chat = mock.Mock(read_meta=lambda: {'title': 'Release chat'})
        for p in (
            mock.patch.object(CTM, 'TASKS_DIR', tasks),
            mock.patch.object(CTM, 'verify_token', lambda t: t == TOKEN),
            mock.patch.object(server.BrowserHandler, 'check_claude_auth',
                              lambda h, allow_none_mode=True: True),
            mock.patch.object(server, 'READONLY_MODE', False),
            mock.patch.object(server, '_HYPERVISOR_AVAILABLE', True),
            mock.patch.object(server, 'HypervisorSession',
                              mock.Mock(get=lambda tid: chat if tid == 'c-1' else None)),
        ):
            p.start()
            self.addCleanup(p.stop)
        for key in ('alpha', 'beta'):
            MemoryManager.upsert(namespace='user.t', key=key, value=f'{key} apple')

    def call(self, path, method='GET', body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        hdrs = {'Content-Type': 'application/json', **(headers or {})}
        status, raw = self.request(path, method=method, body=data, headers=hdrs)
        return status, json.loads(raw or b'{}')

    def refs(self, key='alpha'):
        return MemoryManager.refs(namespace='user.t', key=key)


class ViewTests(TraceApiTestCase):

    def test_opening_a_memory_never_changes_its_rank(self):
        for _ in range(2):
            self.assertEqual(self.call('/api/memory/user.t/alpha')[0], 200)
        row = MemoryManager.get(namespace='user.t', key='alpha')
        self.assertEqual((row['access_count'], row['last_accessed_at']), (0, None))
        self.assertEqual([(r['ref_kind'], r['via']) for r in self.refs()],
                         [('dashboard', 'view')] * 2)


class SearchHitTests(TraceApiTestCase):

    def test_an_agents_search_is_logged_against_its_build(self):
        status, body = self.call('/api/memory?q=apple', headers=AGENT)
        self.assertEqual((status, body['count']), (200, 2))
        hits = self.refs('alpha') + self.refs('beta')
        self.assertEqual({(r['ref_kind'], r['ref_id'], r['via']) for r in hits},
                         {('task', 'b-1', 'search_hit')})
        self.assertEqual(sorted(r['hit_rank'] for r in hits), [1, 2])
        self.assertEqual(MemoryManager.get(namespace='user.t', key='alpha')['access_count'], 0)

    def test_a_chat_search_is_logged_against_its_thread(self):
        with mock.patch.object(memory_handlers.approval_auth, 'runner_thread',
                               lambda headers: 'c-1'):
            self.call('/api/memory?q=apple')
        self.assertEqual({(r['ref_kind'], r['ref_id']) for r in self.refs()},
                         {('thread', 'c-1')})
        self.call('/api/memory?q=apple', headers={
            'Authorization': f'Bearer {TOKEN}', 'X-KC-Hypervisor-Thread': 'c-1'})
        self.assertEqual(len(self.refs()), 2)

    def test_no_build_or_chat_means_no_hits(self):
        for headers in (
                {},                                                  # a person
                {'X-KC-Task-Id': 'b-1'},                             # no token
                {'Authorization': 'Bearer nope', 'X-KC-Task-Id': 'b-1'},
                {'Authorization': f'Bearer {TOKEN}', 'X-KC-Task-Id': '../b-1'},
                {'Authorization': f'Bearer {TOKEN}', 'X-KC-Task-Id': 'b-404'},
                {'Authorization': f'Bearer {TOKEN}', 'X-KC-Hypervisor-Thread': 'c-404'}):
            with self.subTest(headers=headers):
                self.assertEqual(self.call('/api/memory?q=apple', headers=headers)[0], 200)
        self.call('/api/memory', headers=AGENT)              # a listing, not a search
        self.assertEqual(self.refs('alpha') + self.refs('beta'), [])


class WriteTests(TraceApiTestCase):

    def test_an_agents_save_is_attributed_to_its_build(self):
        status, _ = self.call('/api/memory', 'POST', headers=AGENT,
                              body={'namespace': 'user.t', 'key': 'gamma', 'value': 'g'})
        self.assertEqual(status, 200)
        self.assertEqual([(r['ref_kind'], r['ref_id'], r['via'])
                          for r in self.refs('gamma')], [('task', 'b-1', 'write')])


class TraceEndpointTests(TraceApiTestCase):

    def test_a_build_lists_what_it_recalled_during_the_run(self):
        MemoryManager.log_ref(namespace='user.t', key='alpha', ref_kind='task',
                              ref_id='b-1', via='recall')
        status, body = self.call('/api/claude/tasks/b-1/memory')
        self.assertEqual(status, 200)
        self.assertEqual(body['total'], 1)
        self.assertEqual((body['memories'][0]['key'], body['memories'][0]['via']),
                         ('alpha', 'recall'))
        self.assertEqual(self.call('/api/claude/tasks/b-404/memory'), (404, {
            'error': 'This build no longer exists.', 'code': 'not_found'}))

    def test_a_chat_lists_what_it_used(self):
        MemoryManager.log_ref(namespace='user.t', key='beta', ref_kind='thread',
                              ref_id='c-1', via='inject')
        status, body = self.call('/api/hypervisor/threads/c-1/memory')
        self.assertEqual((status, [m['via'] for m in body['memories']]), (200, ['inject']))
        self.assertEqual(self.call('/api/hypervisor/threads/c-404/memory')[0], 404)

    def test_a_failure_is_one_short_sentence_and_a_log_line(self):
        with mock.patch.object(MemoryManager, 'trace', side_effect=RuntimeError('disk')), \
                mock.patch.object(memory_handlers, 'legacy_log') as log:
            self.assertEqual(self.call('/api/claude/tasks/b-1/memory'), (500, {
                'error': "Couldn't load memories.", 'code': 'internal'}))
        self.assertIn('[memory] trace task:b-1 failed: disk', log.call_args.args[1])


class ReviewApiTests(TraceApiTestCase):
    """#956: the "needs review" flag over HTTP, and replacing on save."""

    def flag(self, key='alpha'):
        MemoryManager.feedback(namespace='user.t', key=key, verdict='wrong',
                               note='moved', ref_kind='task', ref_id='b-1')

    def review(self, key='alpha', body=None):
        return self.call(f'/api/memory/user.t/{key}/review', 'POST',
                         body={'action': 'resolve'} if body is None else body)

    def test_list_and_get_carry_the_flag(self):
        self.flag()
        alpha = next(m for m in self.call('/api/memory')[1]['memories']
                     if m['key'] == 'alpha')
        self.assertEqual((alpha['review_verdict'], alpha['review_note'],
                          alpha['review_by'], alpha['confidence']),
                         ('wrong', 'moved', 'task:b-1', 0.5))
        self.assertEqual(self.call('/api/memory/user.t/alpha')[1]['memory']['review_verdict'],
                         'wrong')
        flagged = self.call('/api/memory?needs_review=1')[1]['memories']
        self.assertEqual([m['key'] for m in flagged], ['alpha'])

    def test_rows_naming_missing_files_carry_stale_refs(self):
        MemoryManager.upsert(namespace='user.t', key='gamma', value='see /x/gone.txt')

        def fake(text, base_dir=None):     # the real check needs /home/dev
            return ['/x/gone.txt'] if 'gone' in (text or '') else []
        with mock.patch('memory.stale_refs.find_stale_refs', side_effect=fake):
            rows = {m['key']: m for m in self.call('/api/memory')[1]['memories']}
            one = self.call('/api/memory/user.t/gamma')[1]['memory']
        self.assertEqual(rows['gamma']['stale_refs'], ['/x/gone.txt'])
        self.assertNotIn('stale_refs', rows['alpha'])
        self.assertEqual(one['stale_refs'], ['/x/gone.txt'])

    def test_looks_right_clears_the_flag(self):
        self.flag()
        status, body = self.review()
        self.assertEqual(status, 200)
        self.assertIsNone(body['memory']['review_verdict'])
        self.assertEqual(body['memory']['confidence'], 1.0)

    def test_review_refusals_are_one_short_sentence(self):
        self.assertEqual(self.review('ghost'), (404, {
            'error': 'This memory no longer exists.', 'code': 'not_found'}))
        self.assertEqual(self.review(body={'action': 'flag'}), (400, {
            'error': 'Unknown action.', 'code': 'validation'}))
        with mock.patch.object(server.BrowserHandler, 'check_claude_auth',
                               lambda h, allow_none_mode=True: False):
            self.assertEqual(self.review()[0], 401)
        with mock.patch.object(server, 'READONLY_MODE', True):
            self.assertEqual(self.review()[0], 403)

    def test_a_save_with_supersedes_replaces_and_traces_both(self):
        status, body = self.call('/api/memory', 'POST', headers=AGENT, body={
            'namespace': 'user.t', 'key': 'gamma', 'value': 'beta, but newer',
            'supersedes': {'namespace': 'user.t', 'key': 'beta'}})
        self.assertEqual(status, 200)
        self.assertEqual(body['memory']['superseded'], {'namespace': 'user.t', 'key': 'beta'})
        self.assertIsNone(MemoryManager.get(namespace='user.t', key='beta'))
        self.assertEqual([(r['ref_id'], r['via']) for r in self.refs('beta')],
                         [('b-1', 'write')])
        status, body = self.call('/api/memory/user.t/gamma/relations')
        self.assertEqual([(r['kind'], r['other_key'], r['other_deleted'])
                          for r in body['relations']], [('supersedes', 'beta', True)])

    def test_a_bad_supersedes_is_refused(self):
        status, body = self.call('/api/memory', 'POST', body={
            'namespace': 'user.t', 'key': 'gamma', 'value': 'v', 'supersedes': 'user.t.beta'})
        self.assertEqual((status, body['code']), (400, 'validation'))
        status, body = self.call('/api/memory', 'POST', body={
            'namespace': 'user.t', 'key': 'gamma', 'value': 'v',
            'supersedes': {'namespace': 'user.t', 'key': 'ghost'}})
        self.assertEqual((status, body['code']), (404, 'not_found'))
        self.assertIsNone(MemoryManager.get(namespace='user.t', key='gamma'))


class UsedByTests(TraceApiTestCase):

    def test_refs_carry_one_labelled_entry_per_user(self):
        for ref_kind, ref_id, via in (('task', 'b-1', 'recall'), ('task', 'b-1', 'recall'),
                                      ('thread', 'c-1', 'write'), ('task', 'gone', 'recall'),
                                      ('api', 'unknown', 'recall')):
            MemoryManager.log_ref(namespace='user.t', key='alpha', ref_kind=ref_kind,
                                  ref_id=ref_id, via=via)
        self.call('/api/memory/user.t/alpha')                 # a view
        status, body = self.call('/api/memory/user.t/alpha/refs')
        self.assertEqual(status, 200)
        self.assertEqual(body['count'], 6)                     # raw rows, as before
        labels = {(u['ref_kind'], u['ref_id']): (u['label'], u['linkable'], u['uses'])
                  for u in body['by_ref']}
        self.assertEqual(labels[('task', 'b-1')], ('Fix login', True, {'recall': 2}))
        self.assertEqual(labels[('thread', 'c-1')][:2], ('Release chat', True))
        self.assertEqual(labels[('task', 'gone')][:2], ('Deleted build', False))
        self.assertEqual(labels[('api', 'unknown')][:2], ('Unknown session', False))
        self.assertEqual(labels[('dashboard', 'browser')], ('Dashboard', False, {'view': 1}))


if __name__ == '__main__':
    unittest.main()
