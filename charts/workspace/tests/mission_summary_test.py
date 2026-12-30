"""GET /api/missioncontrol/summary: the waiting counts alone (PR #1161 review).

The Factory page's left list badges the workspace overview with how many
agents wait on you. On the source view it used to poll the whole overview
queue for that one number, and the queue runs tmux per waiting task. These
pin that the summary agrees with the queue's pulse, runs no subprocess at
all, survives a missing tasks directory, and is auth-gated like the queue.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import server  # noqa: E402
import mission_summary  # noqa: E402


def _no_subprocess(*args, **kwargs):
    raise AssertionError(f'the summary ran a subprocess: {args!r}')


class MissionSummaryTests(unittest.TestCase):

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix='kctest-mcsum-')
        self.tasks = os.path.join(self.tmpdir, 'tasks')
        os.makedirs(self.tasks)
        orig = server.ClaudeTaskManager.TASKS_DIR
        server.ClaudeTaskManager.TASKS_DIR = self.tasks
        self.addCleanup(setattr, server.ClaudeTaskManager, 'TASKS_DIR', orig)
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        # Each test starts with nothing cached.
        mission_summary._CACHE.invalidate()
        mission_summary._FILES.clear()
        self.addCleanup(mission_summary._CACHE.invalidate)

    def _task(self, task_id, **meta):
        task_dir = os.path.join(self.tasks, task_id)
        os.makedirs(task_dir, exist_ok=True)
        with open(os.path.join(task_dir, 'task.json'), 'w') as f:
            json.dump({'task_id': task_id, **meta}, f)

    def _seed(self):
        self._task('q', status='waiting-for-input', waiting_reason='question')
        self._task('p', status='waiting-for-input', waiting_reason='permission')
        self._task('i', status='waiting-for-input', waiting_reason='idle')
        self._task('u', status='waiting-for-input')  # no reason: needs you
        self._task('r', status='running')
        self._task('c', status='completed')

    def test_counts_waiting_and_what_needs_you(self):
        self._seed()
        self.assertEqual(mission_summary.compute(self.tasks),
                         {'waiting': 4, 'needs_you': 3})

    def test_agrees_with_the_queue_pulse(self):
        self._seed()
        with mock.patch.object(server.ClaudeTaskManager, '_reconcile_status',
                               side_effect=lambda meta, task_dir: None), \
             mock.patch.object(server, '_HYPERVISOR_AVAILABLE', False), \
             mock.patch.object(server.subprocess, 'run',
                               return_value=mock.Mock(returncode=1, stdout='')):
            pulse = server.missioncontrol_queue()['pulse']
        got = mission_summary.compute(self.tasks)
        self.assertEqual(got['waiting'], pulse['waiting'])
        self.assertEqual(got['needs_you'], pulse['needs_you'])

    def test_runs_no_subprocess_and_lists_no_chats(self):
        self._seed()
        with mock.patch('subprocess.run', side_effect=_no_subprocess), \
             mock.patch.object(server, 'HypervisorSession') as hv:
            mission_summary.summary()
        hv.list.assert_not_called()

    def test_a_missing_tasks_directory_is_no_tasks(self):
        # The CI runner has no /home/dev.
        server.ClaudeTaskManager.TASKS_DIR = os.path.join(self.tmpdir, 'absent')
        self.assertEqual(mission_summary.summary(),
                         {'waiting': 0, 'needs_you': 0})
        self.assertFalse(os.path.exists(server.ClaudeTaskManager.TASKS_DIR))

    def test_unreadable_task_files_are_skipped(self):
        self._task('q', status='waiting-for-input', waiting_reason='question')
        os.makedirs(os.path.join(self.tasks, 'torn'))
        with open(os.path.join(self.tasks, 'torn', 'task.json'), 'w') as f:
            f.write('{not json')
        os.makedirs(os.path.join(self.tasks, 'empty-dir'))
        self.assertEqual(mission_summary.compute(self.tasks),
                         {'waiting': 1, 'needs_you': 1})

    def test_tabs_polling_together_share_one_read(self):
        self._seed()
        with mock.patch.dict(os.environ, {'KC_MISSION_SUMMARY_TTL': '60'}), \
             mock.patch.object(mission_summary, 'compute',
                               wraps=mission_summary.compute) as compute:
            first = mission_summary.summary()
            self._task('late', status='waiting-for-input', waiting_reason='question')
            second = mission_summary.summary()
        self.assertEqual(compute.call_count, 1)
        self.assertEqual(first, second)

    def test_a_status_change_shows_once_the_cache_expires(self):
        self._task('q', status='running')
        with mock.patch.dict(os.environ, {'KC_MISSION_SUMMARY_TTL': '0'}):
            self.assertEqual(mission_summary.summary()['needs_you'], 0)
            self._task('q', status='waiting-for-input', waiting_reason='question')
            self.assertEqual(mission_summary.summary()['needs_you'], 1)

    # ── HTTP handler contract ────────────────────────────────────────────

    def _handler(self, authed=True):
        h = mock.Mock(spec=server.BrowserHandler)
        h.check_claude_auth.return_value = authed
        h.path = '/api/missioncontrol/summary'
        self.responses = []
        h.send_json.side_effect = \
            lambda obj, status=200: self.responses.append((obj, status))
        return h

    def test_handler_requires_auth(self):
        server.BrowserHandler.handle_missioncontrol_summary(self._handler(False))
        self.assertEqual(self.responses, [({'error': 'Unauthorized'}, 401)])

    def test_handler_returns_the_counts(self):
        self._seed()
        server.BrowserHandler.handle_missioncontrol_summary(self._handler())
        self.assertEqual(self.responses,
                         [({'waiting': 4, 'needs_you': 3}, 200)])


if __name__ == '__main__':
    unittest.main()
