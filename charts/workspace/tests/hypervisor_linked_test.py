"""Linked work: GET /api/hypervisor/threads/{id}/linked (#1157).

Two layers:

- `hypervisor_linked.collect()` against real files in temp dirs: task.json
  records, a Factory run record, a publish state.json and the thread's
  watchers.json.
- The route handler on `server.BrowserHandler`, called directly with a
  mocked request (the style of hypervisor_routes_test.py): auth, 404, a
  path-traversal id, and every store pointed at a temp dir, including the CI
  runner's case of a store that cannot be created.

Run:  python3 -m unittest tests.hypervisor_linked_test
"""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import hypervisor_linked as hl  # noqa: E402
import hypervisor_session as hs  # noqa: E402
import server  # noqa: E402


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        json.dump(data, f)


class Stores(unittest.TestCase):
    """Temp Hypervisor, tasks, runs and publish dirs, and helpers to fill them."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.hv_dir = os.path.join(self.tmp, 'hypervisor')
        self.tasks_dir = os.path.join(self.tmp, 'tasks')
        self.runs_dir = os.path.join(self.tmp, 'runs')
        self.publish = os.path.join(self.tmp, 'publishing')
        for d in (self.hv_dir, self.tasks_dir, self.runs_dir, self.publish):
            os.makedirs(d)
        self._orig_hv = hs.HYPERVISOR_DIR
        hs.HYPERVISOR_DIR = self.hv_dir
        self.now = time.time()

    def tearDown(self):
        hs.HYPERVISOR_DIR = self._orig_hv
        shutil.rmtree(self.tmp, ignore_errors=True)

    def thread(self, title='chat'):
        return hs.HypervisorSession.create(
            assistant='claude', workdir='/home/dev', cli_cmd='claude',
            preamble='', title=title).id

    def task(self, task_id, thread_id=None, status='running', age=0, **extra):
        meta = {'task_id': task_id, 'prompt': f'prompt of {task_id}',
                'status': status, 'created_at': self.now - age,
                'assistant': 'claude'}
        if thread_id:
            meta['origin_thread_id'] = thread_id
        if status not in ('running', 'waiting-for-input'):
            meta['finished_at'] = self.now - age + 60
        meta.update(extra)
        write_json(os.path.join(self.tasks_dir, task_id, 'task.json'), meta)

    def watchers(self, thread_id, items):
        write_json(os.path.join(self.hv_dir, thread_id, 'watchers.json'), items)

    def watcher(self, wid, kind, target, state='armed', **extra):
        w = {'id': wid, 'kind': kind, 'target': target, 'note': '',
             'state': state, 'created_at': self.now - 5,
             'deadline': self.now + 3600, 'outcome': ''}
        w.update(extra)
        return w

    def collect(self, thread_id, **kw):
        stores = dict(hypervisor_dir=self.hv_dir, tasks_dir=self.tasks_dir,
                      runs_dir=self.runs_dir, publish_root=self.publish)
        stores.update(kw)
        return hl.collect(thread_id, **stores)


class CollectTest(Stores):
    def test_a_thread_with_no_links_is_an_empty_list(self):
        t = self.thread()
        self.task('t-other', thread_id=None)
        self.assertEqual(self.collect(t), [])
        self.assertEqual(hl.response(t, hypervisor_dir=self.hv_dir,
                                     tasks_dir=self.tasks_dir)['counts'],
                         {'waiting': 0, 'running': 0, 'done': 0})

    def test_builds_from_two_threads_stay_with_their_own_thread(self):
        a, b = self.thread('a'), self.thread('b')
        self.task('t-a1', a, age=30)
        self.task('t-a2', a, status='completed', age=20)
        self.task('t-b1', b)
        self.assertEqual(sorted(r['task_id'] for r in self.collect(a)),
                         ['t-a1', 't-a2'])
        self.assertEqual([r['task_id'] for r in self.collect(b)], ['t-b1'])

    def test_a_build_row_carries_its_state(self):
        t = self.thread()
        self.task('t1', t, status='completed', name='Ship it',
                  model='opus', worktree={'branch': 'kc/x', 'path': '/w/x'})
        [row] = self.collect(t)
        self.assertEqual(row['kind'], 'build')
        self.assertEqual(row['title'], 'Ship it')
        self.assertEqual(row['phase'], 'done')
        self.assertEqual(row['branch'], 'kc/x')
        self.assertEqual(row['model'], 'opus')
        self.assertIsNotNone(row['ended_at'])
        self.assertFalse(row['failed'])
        self.assertIsNone(row['pr'])

    def test_a_parked_build_ends_when_it_was_parked(self):
        """Parking writes parked_at, never finished_at (#928). Without it the
        row stays live-looking forever and never folds under the 24h line."""
        t = self.thread()
        self.task('t-park', t, status='parked', age=3 * 86400)
        meta_path = os.path.join(self.tasks_dir, 't-park', 'task.json')
        with open(meta_path) as f:
            meta = json.load(f)
        meta.pop('finished_at', None)
        meta['parked_at'] = self.now - 2 * 86400
        write_json(meta_path, meta)
        [row] = self.collect(t)
        self.assertEqual(row['status'], 'parked')
        self.assertEqual(row['phase'], 'done')
        self.assertEqual(row['ended_at'], self.now - 2 * 86400)

    def test_a_task_watcher_folds_into_its_build_row(self):
        t = self.thread()
        self.task('t1', t)
        self.watchers(t, [self.watcher('w1', 'task', 't1'),
                          self.watcher('w2', 'command', 'test -f /tmp/x')])
        rows = self.collect(t)
        self.assertEqual(sorted(r['kind'] for r in rows), ['build', 'watcher'])
        build = next(r for r in rows if r['kind'] == 'build')
        self.assertTrue(build['watched'])
        self.assertEqual(build['linked_by'], 'origin')

    def test_a_watched_build_from_elsewhere_is_linked_once(self):
        t = self.thread()
        self.task('t-elsewhere', None)
        self.watchers(t, [self.watcher('w1', 'task', 't-elsewhere'),
                          self.watcher('w0', 'task', 't-elsewhere',
                                       state='delivered', created_at=self.now - 99)])
        [row] = self.collect(t)
        self.assertEqual(row['task_id'], 't-elsewhere')
        self.assertEqual(row['linked_by'], 'watcher')
        self.assertTrue(row['watched'])   # the newest watcher speaks for it

    def test_a_delivered_task_watcher_leaves_the_build_unwatched(self):
        t = self.thread()
        self.task('t1', t, status='completed')
        self.watchers(t, [self.watcher('w1', 'task', 't1', state='delivered')])
        [row] = self.collect(t)
        self.assertFalse(row['watched'])

    def test_expired_and_cancelled_watchers_are_done_rows(self):
        t = self.thread()
        self.watchers(t, [
            self.watcher('w-to', 'file', '/tmp/flag', state='timeout',
                         fired_at=self.now - 10, outcome='timed out after 60s'),
            self.watcher('w-x', 'port', '3000', state='cancelled',
                         cancelled_at=self.now - 20),
            self.watcher('w-ok', 'command', 'true', state='delivered',
                         delivered_at=self.now - 30),
        ])
        rows = {r['watcher_id']: r for r in self.collect(t)}
        self.assertEqual({k: r['phase'] for k, r in rows.items()},
                         {'w-to': 'done', 'w-x': 'done', 'w-ok': 'done'})
        self.assertTrue(rows['w-to']['failed'])
        self.assertEqual(rows['w-to']['ended_at'], self.now - 10)
        self.assertEqual(rows['w-x']['state'], 'cancelled')
        self.assertTrue(rows['w-ok']['delivered_turn'])
        self.assertFalse(rows['w-x']['delivered_turn'])

    def test_a_delivered_timeout_stays_a_timeout(self):
        """_tick_thread saves `timeout` only until the notice goes out, then
        `delivered` with fired_at at or past the deadline. That is the state a
        timed-out watcher lives in, port watchers included."""
        t = self.thread()
        deadline = self.now - 100
        self.watchers(t, [
            self.watcher('w-late', 'command', 'false', state='delivered',
                         deadline=deadline, fired_at=deadline + 3,
                         delivered_at=deadline + 4, outcome='timed out after 60s'),
            self.watcher('w-port', 'port', 'new port', state='delivered',
                         deadline=deadline, fired_at=deadline, delivered_at=deadline),
            self.watcher('w-real', 'command', 'true', state='delivered',
                         deadline=self.now + 100, fired_at=self.now - 50,
                         delivered_at=self.now - 49),
        ])
        rows = {r['watcher_id']: r for r in self.collect(t)}
        self.assertTrue(rows['w-late']['timed_out'])
        self.assertTrue(rows['w-late']['failed'])
        self.assertTrue(rows['w-port']['timed_out'])
        self.assertFalse(rows['w-real']['timed_out'])
        self.assertFalse(rows['w-real']['failed'])

    def test_a_watcher_on_a_deleted_task_does_not_crash_and_is_dropped(self):
        t = self.thread()
        self.watchers(t, [self.watcher('w1', 'task', 't-gone'),
                          self.watcher('w2', 'task', '../../etc')])
        self.assertEqual(self.collect(t), [])

    def test_a_torn_task_json_is_skipped(self):
        t = self.thread()
        self.task('t1', t)
        os.makedirs(os.path.join(self.tasks_dir, 't-bad'))
        with open(os.path.join(self.tasks_dir, 't-bad', 'task.json'), 'w') as f:
            f.write('{not json')
        self.assertEqual([r['task_id'] for r in self.collect(t)], ['t1'])

    def test_a_status_change_is_seen_on_the_next_poll(self):
        t = self.thread()
        self.task('t1', t)
        self.assertEqual(self.collect(t)[0]['phase'], 'running')
        time.sleep(0.01)
        self.task('t1', t, status='waiting-for-input', note='x' * 3)
        self.assertEqual(self.collect(t)[0]['phase'], 'waiting')

    def test_waiting_builds_sort_first_then_newest(self):
        t = self.thread()
        self.task('t-old-wait', t, status='waiting-for-input', age=500)
        self.task('t-new', t, age=10)
        self.task('t-mid', t, status='completed', age=100)
        self.assertEqual([r['task_id'] for r in self.collect(t)],
                         ['t-old-wait', 't-new', 't-mid'])

    def test_a_published_build_carries_its_pr(self):
        t = self.thread()
        self.task('t1', t, status='completed')
        write_json(os.path.join(self.publish, 't1', 'state.json'), {
            'version': 1, 'pr': {'number': 42, 'repo': 'o/r',
                                 'url': 'https://github.com/o/r/pull/42'}})
        [row] = self.collect(t)
        self.assertEqual(row['pr'], {'number': 42, 'repo': 'o/r',
                                     'url': 'https://github.com/o/r/pull/42'})

    def test_a_pr_url_that_is_not_https_is_not_linked(self):
        t = self.thread()
        self.task('t1', t, status='completed')
        write_json(os.path.join(self.publish, 't1', 'state.json'), {
            'version': 1, 'pr': {'number': 7, 'url': 'javascript:alert(1)'}})
        self.assertEqual(self.collect(t)[0]['pr']['url'], '')

    def test_factory_runs_link_by_origin_and_by_watcher(self):
        a, b = self.thread('a'), self.thread('b')
        write_json(os.path.join(self.runs_dir, 'run-1-aa.json'), {
            'id': 'run-1-aa', 'board_id': 'jira', 'origin_thread_id': a,
            'status': 'running', 'created_at': self.now - 10,
            'items': {'812': {'id': '812', 'key': 'KC-812', 'title': 'Fix login',
                              'state': 'working', 'task_id': 't9',
                              'pr': {'number': 5, 'url': 'https://github.com/o/r/pull/5',
                                     'repo': 'o/r'}}}})
        write_json(os.path.join(self.runs_dir, 'run-2-bb.json'), {
            'id': 'run-2-bb', 'board_id': 'gh', 'origin_thread_id': b,
            'status': 'done', 'created_at': self.now - 50,
            'finished_at': self.now - 5, 'items': {}})
        self.watchers(a, [self.watcher('w1', 'board_run', 'run-2-bb')])
        rows = self.collect(a, board_name=lambda bid: {'jira': 'Jira'}.get(bid))
        self.assertEqual([r['run_id'] for r in rows], ['run-1-aa', 'run-2-bb'])
        first, second = rows
        self.assertEqual(first['title'], 'Fix login')
        self.assertEqual(first['board_name'], 'Jira')
        self.assertEqual(first['phase'], 'running')
        self.assertEqual(first['pr']['number'], 5)
        self.assertEqual(first['linked_by'], 'origin')
        self.assertEqual(second['linked_by'], 'watcher')
        self.assertEqual(second['board_name'], 'gh')
        self.assertTrue(second['watched'])
        self.assertEqual(second['phase'], 'done')
        # And thread b sees only its own run.
        self.assertEqual([r['run_id'] for r in self.collect(b)], ['run-2-bb'])

    def test_missing_stores_are_empty_not_errors(self):
        t = self.thread()
        self.assertEqual(self.collect(t, tasks_dir='/proc/kc-no-such/tasks',
                                      runs_dir='/proc/kc-no-such/runs',
                                      publish_root='/proc/kc-no-such/pub'), [])
        self.assertEqual(self.collect(t, runs_dir=None, publish_root=None), [])

    def test_a_traversal_thread_id_is_refused(self):
        for bad in ('..', '../x', 'a/b', '', 'x' * 65, '.hidden', None):
            with self.assertRaises(hl.InvalidThreadId, msg=repr(bad)):
                self.collect(bad)

    def test_a_symlinked_thread_dir_cannot_point_outside(self):
        outside = os.path.join(self.tmp, 'outside')
        os.makedirs(outside)
        os.symlink(outside, os.path.join(self.hv_dir, 'evil'))
        with self.assertRaises(hl.InvalidThreadId):
            self.collect('evil')


class LinkedRouteTest(Stores):
    def setUp(self):
        super().setUp()
        patches = [
            mock.patch.object(server.ClaudeTaskManager, 'TASKS_DIR', self.tasks_dir),
            mock.patch.object(server, '_BOARDS_AVAILABLE', True),
            mock.patch.object(server.BoardRunsManager, 'runs_dir',
                              classmethod(lambda cls: self.runs_dir)),
            mock.patch.object(server.BoardsManager, 'get',
                              classmethod(lambda cls, b: {'display_name': 'Board ' + b})),
            mock.patch.object(server, 'build_publisher',
                              lambda: mock.Mock(root=self.publish)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def handler(self, authed=True):
        h = mock.Mock(spec=server.BrowserHandler)
        h.check_claude_auth.return_value = authed
        self.responses = []
        h.send_json.side_effect = lambda obj, status=200: self.responses.append((obj, status))
        h._hv_session_or_404.side_effect = (
            lambda tid: server.BrowserHandler._hv_session_or_404(h, tid))
        return h

    def get(self, thread_id, authed=True):
        server.BrowserHandler.handle_hypervisor_linked(self.handler(authed), thread_id)
        self.assertEqual(len(self.responses), 1)
        return self.responses[0]

    def test_returns_this_threads_items_and_counts(self):
        a, b = self.thread('a'), self.thread('b')
        self.task('t-a', a, status='waiting-for-input')
        self.task('t-b', b)
        write_json(os.path.join(self.runs_dir, 'run-1-aa.json'), {
            'id': 'run-1-aa', 'board_id': 'jira', 'origin_thread_id': a,
            'status': 'done', 'created_at': self.now, 'items': {}})
        self.watchers(a, [self.watcher('w1', 'port', '3000')])
        obj, status = self.get(a)
        self.assertEqual(status, 200)
        self.assertEqual(obj['thread_id'], a)
        self.assertEqual([i['id'] for i in obj['items']],
                         ['build:t-a', 'factory_run:run-1-aa', 'watcher:w1'])
        self.assertEqual(obj['counts'], {'waiting': 1, 'running': 1, 'done': 1})
        self.assertEqual(obj['items'][1]['board_name'], 'Board jira')

    def test_unauthorized_is_401(self):
        t = self.thread()
        obj, status = self.get(t, authed=False)
        self.assertEqual(status, 401)
        self.assertNotIn('items', obj)

    def test_unknown_thread_is_404(self):
        self.assertEqual(self.get('no-such-thread')[1], 404)

    def test_path_traversal_id_is_404(self):
        for bad in ('..', '../tasks', '%2e%2e', 'a/b'):
            self.assertEqual(self.get(bad)[1], 404, bad)
            self.responses.clear()

    def test_stores_ci_cannot_create_do_not_500(self):
        """The CI runner has no /home/dev (#1156): an unreadable store is an
        empty one, never a 500."""
        t = self.thread()
        with mock.patch.object(server.ClaudeTaskManager, 'TASKS_DIR', '/proc/kc-no-such/tasks'), \
                mock.patch.object(server.BoardRunsManager, 'runs_dir',
                                  classmethod(lambda cls: '/proc/kc-no-such/runs')), \
                mock.patch.object(server, 'build_publisher',
                                  mock.Mock(side_effect=PermissionError('no /home/dev'))):
            obj, status = self.get(t)
        self.assertEqual(status, 200)
        self.assertEqual(obj['items'], [])

    def test_boards_off_still_lists_builds(self):
        t = self.thread()
        self.task('t1', t)
        with mock.patch.object(server, '_BOARDS_AVAILABLE', False):
            obj, status = self.get(t)
        self.assertEqual(status, 200)
        self.assertEqual([i['kind'] for i in obj['items']], ['build'])


if __name__ == '__main__':
    unittest.main()
