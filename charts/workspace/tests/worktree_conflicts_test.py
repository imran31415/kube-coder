"""Unit and integration tests for parallel isolated Build overlap & merge-conflict prediction (#945)."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

WORKSPACE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if WORKSPACE_DIR not in sys.path:
    sys.path.insert(0, WORKSPACE_DIR)

import worktree_conflicts as wc
import mcp_agent_orchestrator as orch
import server


def _git(cwd, *args):
    res = subprocess.run(
        ['git', *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def _read_lines(path):
    with open(path, 'r', encoding='utf-8') as f:
        return f.read().splitlines()


def _write_text(path, content):
    with open(path, 'w', encoding='utf-8') as f:
        f.write(content)


def _init_repo(path):
    os.makedirs(path, exist_ok=True)
    _git(path, 'init', '-b', 'main')
    _git(path, 'config', 'user.email', 'test@example.com')
    _git(path, 'config', 'user.name', 'Test User')
    _write_text(
        os.path.join(path, 'server.py'),
        '\n'.join(f'line_{i} = {i}' for i in range(1, 21)) + '\n',
    )
    _write_text(os.path.join(path, 'other.py'), 'x = 1\n')
    _git(path, 'add', '.')
    _git(path, 'commit', '-m', 'initial')
    return _git(path, 'rev-parse', 'HEAD')


def _add_worktree(repo, wt_path, branch, base_sha):
    _git(repo, 'worktree', 'add', '-b', branch, wt_path, base_sha)
    return wt_path


def _write_task_meta(tasks_dir, task_id, *, repo, wt_path, branch, base_sha,
                     name='', status='running', parent_task_id=None, created_at=None):
    tdir = os.path.join(tasks_dir, task_id)
    os.makedirs(tdir, exist_ok=True)
    ts = created_at if created_at is not None else time.time()
    meta = {
        'task_id': task_id,
        'name': name or task_id,
        'prompt': f'Work on {name or task_id}',
        'status': status,
        'assistant': 'claude',
        'created_at': ts,
        'finished_at': time.time() if status == 'completed' else None,
        'workdir': wt_path,
        'worktree': {
            'path': wt_path,
            'slug': branch.replace('/', '-'),
            'branch': branch,
            'port': 3100,
            'repo_root': repo,
            'repo_key': os.path.realpath(repo),
            'source_workdir': repo,
            'subdir': '',
            'base_ref': 'main',
            'base_sha': base_sha,
            'created_at': ts,
            'removed_at': None,
        },
    }
    if parent_task_id:
        meta['parent_task_id'] = parent_task_id
    with open(os.path.join(tdir, 'task.json'), 'w', encoding='utf-8') as f:
        json.dump(meta, f)
    return meta


class WorktreeConflictsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='kc-wt-conflicts-')
        self.repo = os.path.join(self.tmp.name, 'repo')
        self.base_sha = _init_repo(self.repo)
        self.tasks_dir = os.path.join(self.tmp.name, 'tasks')
        os.makedirs(self.tasks_dir, exist_ok=True)
        wc.clear_cache()

    def tearDown(self):
        wc.clear_cache()
        self.tmp.cleanup()

    def test_disjoint_files_have_no_overlap(self):
        wt_a = _add_worktree(self.repo, os.path.join(self.tmp.name, 'wt-a'), 'kc/a', self.base_sha)
        wt_b = _add_worktree(self.repo, os.path.join(self.tmp.name, 'wt-b'), 'kc/b', self.base_sha)

        with open(os.path.join(wt_a, 'server.py'), 'a', encoding='utf-8') as f:
            f.write('a = 1\n')
        _git(wt_a, 'commit', '-am', 'edit server.py')

        with open(os.path.join(wt_b, 'other.py'), 'a', encoding='utf-8') as f:
            f.write('b = 2\n')
        _git(wt_b, 'commit', '-am', 'edit other.py')

        m_a = _write_task_meta(self.tasks_dir, 't-a', repo=self.repo, wt_path=wt_a, branch='kc/a', base_sha=self.base_sha)
        m_b = _write_task_meta(self.tasks_dir, 't-b', repo=self.repo, wt_path=wt_b, branch='kc/b', base_sha=self.base_sha)

        self.assertEqual(wc.for_tasks([m_a, m_b]), {})
        ov_a = wc.for_task('t-a', self.tasks_dir)
        self.assertIsNotNone(ov_a)
        self.assertEqual(ov_a['peers'], [])
        self.assertFalse(ov_a['has_conflict'])

    def test_clean_committed_overlap_is_not_flagged_as_conflict(self):
        wt_a = _add_worktree(self.repo, os.path.join(self.tmp.name, 'wt-a'), 'kc/a', self.base_sha)
        wt_b = _add_worktree(self.repo, os.path.join(self.tmp.name, 'wt-b'), 'kc/b', self.base_sha)

        # Edit line 1 in wt_a and line 20 in wt_b — same file, clean 3-way merge.
        p_a = os.path.join(wt_a, 'server.py')
        lines_a = _read_lines(p_a)
        lines_a[0] = 'line_1 = "from_a"'
        _write_text(p_a, '\n'.join(lines_a) + '\n')
        _git(wt_a, 'commit', '-am', 'edit top')

        p_b = os.path.join(wt_b, 'server.py')
        lines_b = _read_lines(p_b)
        lines_b[-1] = 'line_20 = "from_b"'
        _write_text(p_b, '\n'.join(lines_b) + '\n')
        _git(wt_b, 'commit', '-am', 'edit bottom')

        m_a = _write_task_meta(self.tasks_dir, 't-a', name='Build A', repo=self.repo, wt_path=wt_a, branch='kc/a', base_sha=self.base_sha)
        m_b = _write_task_meta(self.tasks_dir, 't-b', name='Build B', repo=self.repo, wt_path=wt_b, branch='kc/b', base_sha=self.base_sha)

        res = wc.for_tasks([m_a, m_b])
        self.assertIn('t-a', res)
        self.assertIn('t-b', res)
        self.assertFalse(res['t-a']['has_conflict'])
        self.assertEqual(res['t-a']['overlap_count'], 1)
        peer = res['t-a']['peers'][0]
        self.assertEqual(peer['task_id'], 't-b')
        self.assertEqual(peer['files'], ['server.py'])
        self.assertEqual(peer['conflicting_files'], [])
        self.assertFalse(peer['conflict'])
        self.assertEqual(peer['severity'], 'overlap')

    def test_real_merge_conflict_detected_via_merge_tree(self):
        wt_a = _add_worktree(self.repo, os.path.join(self.tmp.name, 'wt-a'), 'kc/a', self.base_sha)
        wt_b = _add_worktree(self.repo, os.path.join(self.tmp.name, 'wt-b'), 'kc/b', self.base_sha)

        # Both edit line 1 differently -> real textual conflict.
        for wt, val in ((wt_a, 'from_a'), (wt_b, 'from_b')):
            p = os.path.join(wt, 'server.py')
            lines = _read_lines(p)
            lines[0] = f'line_1 = "{val}"'
            _write_text(p, '\n'.join(lines) + '\n')
            _git(wt, 'commit', '-am', f'edit {val}')

        m_a = _write_task_meta(self.tasks_dir, 't-a', name='Build A', repo=self.repo, wt_path=wt_a, branch='kc/a', base_sha=self.base_sha)
        m_b = _write_task_meta(self.tasks_dir, 't-b', name='Build B', repo=self.repo, wt_path=wt_b, branch='kc/b', base_sha=self.base_sha)

        res = wc.for_tasks([m_a, m_b])
        self.assertTrue(res['t-a']['has_conflict'])
        self.assertTrue(res['t-b']['has_conflict'])
        peer = res['t-a']['peers'][0]
        self.assertTrue(peer['conflict'])
        self.assertEqual(peer['severity'], 'conflict')
        self.assertEqual(peer['conflicting_files'], ['server.py'])

    def test_uncommitted_edits_distinguish_overlap_vs_conflict(self):
        wt_a = _add_worktree(self.repo, os.path.join(self.tmp.name, 'wt-a'), 'kc/a', self.base_sha)
        wt_b = _add_worktree(self.repo, os.path.join(self.tmp.name, 'wt-b'), 'kc/b', self.base_sha)

        # Uncommitted non-overlapping lines first -> overlap only.
        p_a = os.path.join(wt_a, 'server.py')
        lines_a = _read_lines(p_a)
        lines_a[0] = 'line_1 = "wip_a"'
        _write_text(p_a, '\n'.join(lines_a) + '\n')

        p_b = os.path.join(wt_b, 'server.py')
        lines_b = _read_lines(p_b)
        lines_b[-1] = 'line_20 = "wip_b"'
        _write_text(p_b, '\n'.join(lines_b) + '\n')

        m_a = _write_task_meta(self.tasks_dir, 't-a', name='Build A', repo=self.repo, wt_path=wt_a, branch='kc/a', base_sha=self.base_sha)
        m_b = _write_task_meta(self.tasks_dir, 't-b', name='Build B', repo=self.repo, wt_path=wt_b, branch='kc/b', base_sha=self.base_sha)

        res_clean = wc.for_tasks([m_a, m_b], fresh=True)
        self.assertFalse(res_clean['t-a']['has_conflict'])
        self.assertEqual(res_clean['t-a']['peers'][0]['severity'], 'overlap')

        # Now edit line 1 in wt_b too (uncommitted) -> escalates to conflict.
        lines_b[0] = 'line_1 = "wip_b_conflict"'
        _write_text(p_b, '\n'.join(lines_b) + '\n')

        res_conf = wc.for_tasks([m_a, m_b], fresh=True)
        self.assertTrue(res_conf['t-a']['has_conflict'])
        self.assertEqual(res_conf['t-a']['peers'][0]['severity'], 'conflict')
        self.assertEqual(res_conf['t-a']['peers'][0]['conflicting_files'], ['server.py'])

    def test_own_files_are_ignored(self):
        wt_a = _add_worktree(self.repo, os.path.join(self.tmp.name, 'wt-a'), 'kc/a', self.base_sha)
        wt_b = _add_worktree(self.repo, os.path.join(self.tmp.name, 'wt-b'), 'kc/b', self.base_sha)
        for wt in (wt_a, wt_b):
            for own in wc.OWN_FILES:
                _write_text(os.path.join(wt, own), 'marker\n')
        m_a = _write_task_meta(self.tasks_dir, 't-a', repo=self.repo, wt_path=wt_a, branch='kc/a', base_sha=self.base_sha)
        m_b = _write_task_meta(self.tasks_dir, 't-b', repo=self.repo, wt_path=wt_b, branch='kc/b', base_sha=self.base_sha)
        self.assertEqual(wc.for_tasks([m_a, m_b]), {})

    def test_cache_reuses_results_and_invalidates_on_head_change(self):
        wt_a = _add_worktree(self.repo, os.path.join(self.tmp.name, 'wt-a'), 'kc/a', self.base_sha)
        wt_b = _add_worktree(self.repo, os.path.join(self.tmp.name, 'wt-b'), 'kc/b', self.base_sha)
        _write_text(os.path.join(wt_a, 'other.py'), 'x = 2\n')
        _git(wt_a, 'commit', '-am', 'a1')
        _write_text(os.path.join(wt_b, 'other.py'), 'x = 3\n')
        _git(wt_b, 'commit', '-am', 'b1')

        m_a = _write_task_meta(self.tasks_dir, 't-a', repo=self.repo, wt_path=wt_a, branch='kc/a', base_sha=self.base_sha)
        m_b = _write_task_meta(self.tasks_dir, 't-b', repo=self.repo, wt_path=wt_b, branch='kc/b', base_sha=self.base_sha)

        first = wc.for_tasks([m_a, m_b])
        self.assertTrue(first['t-a']['has_conflict'])

        # Second call within TTL hits the merge-tree cache (no new merge-tree call).
        orig_git = wc._git
        calls = []

        def spy_git(args, cwd, **kw):
            calls.append(args[0])
            return orig_git(args, cwd, **kw)

        with mock.patch.object(wc, '_git', side_effect=spy_git):
            second = wc.for_tasks([m_a, m_b])
        self.assertTrue(second['t-a']['has_conflict'])
        self.assertNotIn('merge-tree', calls)
        self.assertNotIn('status', calls)

        # Committing a new change in wt_b changes HEAD -> invalidates cache automatically.
        _write_text(os.path.join(wt_b, 'other.py'), 'x = 2\n')
        _git(wt_b, 'commit', '-am', 'align with a')
        third = wc.for_tasks([m_a, m_b])
        self.assertFalse(third['t-a']['has_conflict'])

    def test_merge_order_puts_clean_branch_before_conflicting_branches(self):
        wt_clean = _add_worktree(self.repo, os.path.join(self.tmp.name, 'wt-clean'), 'kc/clean', self.base_sha)
        wt_c1 = _add_worktree(self.repo, os.path.join(self.tmp.name, 'wt-c1'), 'kc/c1', self.base_sha)
        wt_c2 = _add_worktree(self.repo, os.path.join(self.tmp.name, 'wt-c2'), 'kc/c2', self.base_sha)

        with open(os.path.join(wt_clean, 'other.py'), 'a', encoding='utf-8') as f:
            f.write('clean = 1\n')
        _git(wt_clean, 'commit', '-am', 'clean change')

        for wt, val in ((wt_c1, 'c1'), (wt_c2, 'c2')):
            p = os.path.join(wt, 'server.py')
            lines = _read_lines(p)
            lines[0] = f'line_1 = "{val}"'
            _write_text(p, '\n'.join(lines) + '\n')
        _git(wt_c1, 'commit', '-am', 'c1')
        _write_text(os.path.join(wt_c2, 'extra.py'), 'e = 1\n')
        _git(wt_c2, 'add', '.')
        _git(wt_c2, 'commit', '-am', 'c2')

        m_clean = _write_task_meta(self.tasks_dir, 't-clean', name='Clean', repo=self.repo, wt_path=wt_clean, branch='kc/clean', base_sha=self.base_sha, status='completed', created_at=100)
        m_c1 = _write_task_meta(self.tasks_dir, 't-c1', name='Small conflict', repo=self.repo, wt_path=wt_c1, branch='kc/c1', base_sha=self.base_sha, status='completed', created_at=101)
        m_c2 = _write_task_meta(self.tasks_dir, 't-c2', name='Large conflict', repo=self.repo, wt_path=wt_c2, branch='kc/c2', base_sha=self.base_sha, status='completed', created_at=102)

        res = wc.for_tasks([m_clean, m_c1, m_c2])
        order = [step['task_id'] for step in res['t-c1']['merge_order']]
        self.assertEqual(order[0], 't-clean')
        self.assertEqual(order[1:], ['t-c1', 't-c2'])

    def test_orchestrator_list_subagents_and_get_task_include_overlaps(self):
        wt_a = _add_worktree(self.repo, os.path.join(self.tmp.name, 'wt-a'), 'kc/sub-a', self.base_sha)
        wt_b = _add_worktree(self.repo, os.path.join(self.tmp.name, 'wt-b'), 'kc/sub-b', self.base_sha)

        for wt, val in ((wt_a, 'sub_a'), (wt_b, 'sub_b')):
            p = os.path.join(wt, 'server.py')
            lines = _read_lines(p)
            lines[0] = f'line_1 = "{val}"'
            _write_text(p, '\n'.join(lines) + '\n')
            _git(wt, 'commit', '-am', f'edit {val}')

        _write_task_meta(
            self.tasks_dir, 'sub-a', name='Sub A', repo=self.repo, wt_path=wt_a,
            branch='kc/sub-a', base_sha=self.base_sha, status='completed', parent_task_id='parent-1',
        )
        _write_task_meta(
            self.tasks_dir, 'sub-b', name='Sub B', repo=self.repo, wt_path=wt_b,
            branch='kc/sub-b', base_sha=self.base_sha, status='completed', parent_task_id='parent-1',
        )

        # 1. Orchestrator list_subagents includes overlaps + merge_order.
        with mock.patch.object(orch, 'TASKS_DIR', self.tasks_dir), \
             mock.patch.object(orch, '_reconcile_status', lambda m, d: None):
            resp = orch._tool_list_subagents({'parent_task_id': 'parent-1'})
            data = json.loads(resp['content'][0]['text'])
            self.assertEqual(data['count'], 2)
            by_id = {s['task_id']: s for s in data['sub_tasks']}
            self.assertTrue(by_id['sub-a']['overlaps']['has_conflict'])
            self.assertEqual(by_id['sub-a']['overlaps']['peers'][0]['task_id'], 'sub-b')
            self.assertEqual(by_id['sub-a']['overlaps']['peers'][0]['conflicting_files'], ['server.py'])
            self.assertEqual(len(data.get('merge_order', [])), 2)

            # 2. Orchestrator get_agent_status includes overlaps too.
            st_resp = orch._tool_get_agent_status({'task_id': 'sub-a'})
            st_data = json.loads(st_resp['content'][0]['text'])
            self.assertTrue(st_data['overlaps']['has_conflict'])

        # 3. ClaudeTaskManager.get_task (backing GET /api/claude/tasks/{id} & mcp_dashboard get_task).
        fake_tmux = mock.Mock(returncode=1, stdout='')
        with mock.patch.object(server.ClaudeTaskManager, 'TASKS_DIR', self.tasks_dir), \
             mock.patch.object(server.ClaudeTaskManager, '_reconcile_status', lambda m, d: None), \
             mock.patch.object(server.task_manager.subprocess, 'run', return_value=fake_tmux):
            task_view = server.ClaudeTaskManager.get_task('sub-a')
            self.assertIsNotNone(task_view)
            self.assertIn('overlaps', task_view)
            self.assertTrue(task_view['overlaps']['has_conflict'])
            self.assertEqual(task_view['overlaps']['peers'][0]['task_id'], 'sub-b')

            # 4. WorktreeManager.status_for_task (backing Changes tab).
            with mock.patch.object(server.WorktreeManager, 'live_sessions', return_value=set()):
                wt_body, wt_code = server.WorktreeManager.status_for_task('sub-a', fresh=True)
                self.assertEqual(wt_code, 200)
                self.assertTrue(wt_body['overlaps']['has_conflict'])
                self.assertEqual(wt_body['overlaps']['peers'][0]['conflicting_files'], ['server.py'])

            # 5. missioncontrol_queue attaches overlaps to Build cards.
            with mock.patch.object(server, '_HYPERVISOR_AVAILABLE', False):
                queue = server.missioncontrol_queue()
                cards = {c['ref_id']: c for c in queue['cards']}
                self.assertIn('sub-a', cards)
                self.assertTrue(cards['sub-a']['overlaps']['has_conflict'])


if __name__ == '__main__':
    unittest.main()
