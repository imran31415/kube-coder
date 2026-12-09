"""Continue a Build a pod restart stopped (#957).

Three layers, read in this order:
- the pure rules in task_continue (eligibility, placement, the prompt, the
  user-facing error text);
- `ClaudeTaskManager.continue_task` against real git with only tmux stubbed:
  the new Build runs in the SAME worktree, the two Builds are linked, and a
  refusal never marks the old one;
- the HTTP route: status codes and the one-sentence `error`.

Run:  python3 -m unittest tests.task_continue_test   (from charts/workspace/)
"""

import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from tests import git_fixtures as gf  # noqa: E402  (installs the fcntl shim)
from tests.git_fixtures import commit, git, make_repo, write  # noqa: E402
from tests.task_worktree_test import _IsolatedBase, env_of  # noqa: E402
import server  # noqa: E402
import task_continue as tc  # noqa: E402
import task_interventions as ti  # noqa: E402
import task_manager  # noqa: E402
import worktrees  # noqa: E402

CTM = server.ClaudeTaskManager
WM = server.WorktreeManager


def terminated(**extra):
    meta = {'task_id': 'old-1', 'status': 'terminated', 'prompt': 'Fix the login bug',
            'workdir': '/home/dev', 'termination_reason': 'pod_restart'}
    meta.update(extra)
    return meta


# ── the pure rules ─────────────────────────────────────────────────────────

class RefusalTests(unittest.TestCase):

    def test_a_terminated_build_can_be_continued(self):
        self.assertIsNone(tc.refusal(terminated()))

    def test_every_refusal(self):
        cases = [
            (None, 'not_found'),
            (terminated(status='completed'), 'not_terminated'),
            (terminated(status='running'), 'not_terminated'),
            (terminated(status='parked'), 'not_terminated'),
            (terminated(continued_by='new-1'), 'already_continued'),
            (terminated(board_id='b1'), 'not_supported'),
            (terminated(kind='terminal'), 'not_supported'),
            (terminated(depth=1), 'not_supported'),
            (terminated(mode='headless'), 'not_supported'),
        ]
        for meta, code in cases:
            self.assertEqual(tc.refusal(meta), code, meta)


class ErrorTextTests(unittest.TestCase):

    def test_every_message_is_one_short_plain_sentence(self):
        for code, (status, text) in tc.ERRORS.items():
            self.assertIn(status, (404, 409, 422, 429, 500), code)
            self.assertTrue(text.endswith('.'), code)
            self.assertLessEqual(len(text), 80, code)
            for bad in ('\n', '--', '—', '–'):
                self.assertNotIn(bad, text, code)

    def test_error_response(self):
        self.assertEqual(tc.error_response('at_capacity'),
                         (429, {'error': tc.ERRORS['at_capacity'][1], 'code': 'at_capacity'}))
        status, body = tc.error_response('already_continued', task_id='new-1')
        self.assertEqual((status, body['task_id']), (409, 'new-1'))
        # Empty extras are dropped; an unknown code never reaches a user raw.
        status, body = tc.error_response('something_new', task_id=None)
        self.assertEqual((status, body), (500, {'error': tc.ERRORS['launch_failed'][1],
                                                'code': 'launch_failed'}))


class PlacementTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='kc-continue-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_an_isolated_build_continues_in_its_worktree_by_slug(self):
        wt = {'slug': 't-old', 'source_workdir': self.tmp, 'base_sha': 'abc',
              'base_ref': 'main', 'path': '/gone'}
        self.assertEqual(tc.placement(terminated(worktree=wt)), (
            {'isolate': True, 'workdir': self.tmp, 'worktree_slug': 't-old',
             'base_sha': 'abc', 'base_ref': 'main'}, None))

    def test_a_ref_without_its_commit_is_not_passed(self):
        wt = {'slug': 't-old', 'source_workdir': self.tmp, 'base_ref': 'main'}
        where, _ = tc.placement(terminated(worktree=wt))
        self.assertNotIn('base_ref', where)
        self.assertNotIn('base_sha', where)

    def test_a_plain_build_continues_in_its_folder(self):
        self.assertEqual(tc.placement(terminated(workdir=self.tmp)),
                         ({'workdir': self.tmp}, None))

    def test_a_missing_folder_is_refused(self):
        gone = os.path.join(self.tmp, 'gone')
        self.assertEqual(tc.placement(terminated(workdir=gone)), (None, 'folder_missing'))
        wt = {'slug': 't-old', 'source_workdir': gone}
        self.assertEqual(tc.placement(terminated(worktree=wt)), (None, 'folder_missing'))


class ProgressNoteTests(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='kc-continue-')
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def test_no_note_reads_as_empty(self):
        self.assertEqual(tc.read_progress(self.dir), '')

    def test_the_note_is_read_and_a_long_one_keeps_its_end(self):
        write(tc.progress_path(self.dir), '  Plan: fix it\nDone: repro\n  ')
        self.assertEqual(tc.read_progress(self.dir), 'Plan: fix it\nDone: repro')
        write(tc.progress_path(self.dir), 'old\n' * 5000 + 'NEXT: ship it')
        text = tc.read_progress(self.dir)
        self.assertTrue(text.startswith('(earlier lines cut)\n'))
        self.assertTrue(text.endswith('NEXT: ship it'))
        self.assertLessEqual(len(text), tc.PROGRESS_MAX_CHARS + 30)

    def test_an_unreadable_note_is_logged_and_left_out(self):
        os.makedirs(tc.progress_path(self.dir))      # a folder where the file goes
        with mock.patch.object(tc, 'legacy_log') as log:
            self.assertEqual(tc.read_progress(self.dir), '')
        self.assertIn('failed', log.call_args.args[1])


class PromptTests(unittest.TestCase):

    def test_sections_are_left_out_when_empty(self):
        text = tc.build_prompt(terminated())
        self.assertIn('continues "Fix the login bug"', text)
        self.assertIn('$KC_PROGRESS_FILE', text)
        self.assertIn('## Original task\nFix the login bug', text)
        for section in ('## Messages', '## Its progress note', '## Git state'):
            self.assertNotIn(section, text)

    def test_every_section(self):
        meta = terminated(followups=[{'prompt': f'msg {i}'} for i in range(7)] + [
            {'prompt': '   '}, 'junk', {'prompt': 'x' * 3000}])
        text = tc.build_prompt(meta, 'Plan: a\nNext: b', 'Branch: main')
        self.assertIn('## Its progress note\nPlan: a\nNext: b', text)
        self.assertIn('## Git state of this folder\nBranch: main', text)
        messages = text.split('## Messages sent to it\n')[1].split('\n\n')[0].splitlines()
        self.assertEqual(len(messages), tc.FOLLOWUPS_MAX)
        self.assertEqual(messages[0], '- msg 3')
        self.assertLessEqual(len(messages[-1]), tc.FOLLOWUP_MAX_CHARS + 2)

    def test_a_chain_of_continues_never_nests_prompts(self):
        meta = terminated(prompt='[This build continues ...]\n## Original task\nFix it',
                          original_prompt='Fix the login bug', name='Login (continued)')
        text = tc.build_prompt(meta)
        self.assertEqual(text.count('## Original task'), 1)
        self.assertIn('## Original task\nFix the login bug', text)
        self.assertEqual(tc.continued_name(meta), 'Login (continued)')

    def test_names(self):
        self.assertEqual(tc.continued_name(terminated(name='Login fix')), 'Login fix (continued)')
        long = tc.continued_name(terminated(prompt='word ' * 100))
        self.assertTrue(long.endswith(' (continued)'))
        self.assertLessEqual(len(long), tc.NAME_MAX_CHARS)
        self.assertEqual(tc.continued_name(terminated(prompt='', name='')), 'old-1 (continued)')


@gf.requires_git
class GitStateTests(gf.GitTestCase):

    def test_branch_commits_and_uncommitted_files(self):
        repo = make_repo(self.home)
        commit(repo, 'a.txt', 'a\n', 'add the login check')
        write(os.path.join(repo, 'new.txt'), 'x\n')
        text = tc.git_state({'workdir': repo})
        self.assertIn('Branch: main', text)
        self.assertIn('add the login check', text)
        self.assertIn('?? new.txt', text)

    def test_a_clean_tree_says_so(self):
        repo = make_repo(self.home)
        self.assertIn('Uncommitted changes: none', tc.git_state({'workdir': repo}))

    def test_a_long_status_is_cut(self):
        repo = make_repo(self.home)
        for i in range(tc.GIT_STATUS_MAX_LINES + 5):
            write(os.path.join(repo, f'n{i:03}.txt'), 'x\n')
        self.assertIn('... and 5 more', tc.git_state({'workdir': repo}))

    def test_not_git_or_gone_or_git_failing_reads_as_empty(self):
        plain = os.path.join(self.home, 'plain')
        os.makedirs(plain)
        self.assertEqual(tc.git_state({'workdir': plain}), '')
        self.assertEqual(tc.git_state({'workdir': os.path.join(self.home, 'gone')}), '')
        repo = make_repo(self.home, 'r2')
        boom = worktrees.WorktreeError('git_timeout', 'git took too long')
        with mock.patch.object(worktrees, '_git', side_effect=boom), \
                mock.patch.object(tc, 'legacy_log') as log:
            self.assertEqual(tc.git_state({'workdir': repo}), '')
        self.assertIn('failed', log.call_args.args[1])

    def test_a_swept_worktree_still_lists_its_branch_commits(self):
        repo = make_repo(self.home)
        git(repo, 'checkout', '-q', '-b', 'kc/t-old')
        commit(repo, 'w.txt', 'w\n', 'half the fix')
        git(repo, 'checkout', '-q', 'main')
        meta = {'workdir': os.path.join(self.home, 'gone'),
                'worktree': {'branch': 'kc/t-old', 'source_workdir': repo}}
        text = tc.git_state(meta)
        self.assertIn('Branch: kc/t-old', text)
        self.assertIn('half the fix', text)
        self.assertNotIn('Uncommitted', text)


# ── continue_task against real git ─────────────────────────────────────────

class _ContinueBase(_IsolatedBase):

    def terminate(self, meta, **extra):
        """What the reconciler leaves after a restart wiped the session."""
        fields = dict(status='terminated', termination_reason='pod_restart',
                      finished_at=time.time(), **extra)
        CTM._atomic_update_meta(self.dir_of(meta), lambda m: m.update(fields))

    def dir_of(self, meta_or_id):
        tid = meta_or_id if isinstance(meta_or_id, str) else meta_or_id['task_id']
        return os.path.join(self.tasks_dir, tid)

    def prompt_of(self, task_id):
        with open(os.path.join(self.dir_of(task_id), 'prompt.txt'), encoding='utf-8') as f:
            return f.read()


@gf.requires_git
class ContinueTests(_ContinueBase):

    def test_an_isolated_build_continues_in_the_same_worktree(self):
        old = self.create('Fix the login bug', isolate=True, auto_approve=True)
        wt = old['worktree']
        commit(wt['path'], 'login.py', 'fixed = 1\n', 'half the login fix')
        write(os.path.join(wt['path'], 'notes.txt'), 'wip\n')
        write(tc.progress_path(self.dir_of(old)), 'Plan: 3 steps\nDone: step 1')
        self.terminate(old)

        new, code = CTM.continue_task(old['task_id'], actor='user')

        self.assertIsNone(code)
        self.assertNotEqual(new['task_id'], old['task_id'])
        self.assertEqual(new['status'], 'running')
        self.assertEqual(new['worktree']['path'], wt['path'])
        self.assertEqual(new['worktree']['branch'], wt['branch'])
        self.assertTrue(new['worktree']['reused'])
        self.assertEqual(new['workdir'], wt['path'])
        self.assertTrue(new['auto_approve'])
        # The work survived, and the agent is told about all of it.
        self.assertTrue(os.path.isfile(os.path.join(wt['path'], 'notes.txt')))
        prompt = self.prompt_of(new['task_id'])
        self.assertIn('## Original task\nFix the login bug', prompt)
        self.assertIn('Plan: 3 steps\nDone: step 1', prompt)
        self.assertIn(f'Branch: {wt["branch"]}', prompt)
        self.assertIn('half the login fix', prompt)
        self.assertIn('?? notes.txt', prompt)
        # Its own progress note, its own id.
        env = env_of(self.tmux.launches()[-1])
        self.assertEqual(env['KC_TASK_ID'], new['task_id'])
        self.assertEqual(env['KC_PROGRESS_FILE'],
                         tc.progress_path(self.dir_of(new['task_id'])))
        # Linked both ways, titled, and the old prompt kept flat.
        self.assertEqual(new['continued_from'], old['task_id'])
        self.assertEqual(new['original_prompt'], 'Fix the login bug')
        self.assertEqual(new['name'], 'Fix the login bug (continued)')
        # Lists show the task as asked, not the generated prompt.
        rows = {r['task_id']: r for r in CTM.list_tasks()}
        self.assertEqual(rows[new['task_id']]['prompt'], 'Fix the login bug')
        stored_old = CTM.read_meta(old['task_id'])
        self.assertEqual(stored_old['continued_by'], new['task_id'])
        self.assertEqual(stored_old['status'], 'terminated')
        # The click is an intervention on the old Build (M-HIR, timeline).
        events = ti.load_events(self.dir_of(old))
        self.assertEqual([(e['kind'], e['actor']) for e in events], [('resume', 'user')])
        self.assertEqual(events[0]['detail']['continued_in'], new['task_id'])
        self.assertEqual(ti._describe_event(events[0]), ('Continued (user)', 'in a new build'))

    def test_a_second_continue_names_the_first_continuation(self):
        old = self.create(isolate=True)
        self.terminate(old)
        new, _ = CTM.continue_task(old['task_id'])
        again, code = CTM.continue_task(old['task_id'])
        self.assertEqual(code, 'already_continued')
        self.assertEqual(again, {'task_id': new['task_id']})
        self.assertEqual(len(self.task_dirs()), 2)

    def test_the_detail_payload_says_whether_continue_is_offered(self):
        old = self.create(isolate=True)
        self.assertFalse(CTM.get_task(old['task_id'])['can_continue'])
        self.terminate(old)
        self.assertTrue(CTM.get_task(old['task_id'])['can_continue'])
        new, _ = CTM.continue_task(old['task_id'])
        self.assertFalse(CTM.get_task(old['task_id'])['can_continue'])
        self.assertFalse(CTM.get_task(new['task_id'])['can_continue'])

    def test_a_removed_worktree_is_re_added_from_its_branch(self):
        old = self.create(isolate=True)
        path = old['worktree']['path']
        commit(path, 'w.txt', 'w\n', 'committed before the restart')
        self.terminate(old)
        WM.remove_for_task(old['task_id'], force=True)
        self.assertFalse(os.path.exists(path))

        new, code = CTM.continue_task(old['task_id'])

        self.assertIsNone(code)
        self.assertEqual(new['worktree']['path'], path)
        self.assertTrue(os.path.isfile(os.path.join(path, 'w.txt')))
        self.assertIn('committed before the restart', self.prompt_of(new['task_id']))

    def test_a_plain_build_continues_in_its_folder(self):
        old = self.create('tidy up')
        self.terminate(old)
        new, code = CTM.continue_task(old['task_id'])
        self.assertIsNone(code)
        self.assertEqual(new['workdir'], self.repo)
        self.assertNotIn('worktree', new)
        self.assertIn('Branch: main', self.prompt_of(new['task_id']))

    def test_a_build_not_yet_reconciled_after_the_restart_is_reconciled_first(self):
        old = self.create('tidy up')
        CTM._atomic_update_meta(self.dir_of(old), lambda m: m.update(boot_id='boot-before'))

        def tmux_after_restart(argv, *a, **kw):
            if argv[:2] == ['tmux', 'has-session']:
                return mock.Mock(returncode=1, stdout='', stderr='no session')
            return self.tmux(argv, *a, **kw)

        with mock.patch.object(CTM, '_boot_id', 'boot-after'), \
                mock.patch('server.subprocess.run', side_effect=tmux_after_restart):
            new, code = CTM.continue_task(old['task_id'])
        self.assertIsNone(code)
        stored = CTM.read_meta(old['task_id'])
        self.assertEqual((stored['status'], stored['continued_by']),
                         ('terminated', new['task_id']))

    def test_refusals_never_mark_the_old_build(self):
        running = self.create('still going')
        self.assertEqual(CTM.continue_task(running['task_id']), (None, 'not_terminated'))
        self.assertEqual(CTM.continue_task('no-such-build'), (None, 'not_found'))
        self.assertEqual(CTM.continue_task('../etc'), (None, 'not_found'))

        board = self.create('board item')
        self.terminate(board, board_id='b1')
        self.assertEqual(CTM.continue_task(board['task_id']), (None, 'not_supported'))

        gone = os.path.join(self.home, 'scratch')
        os.makedirs(gone)
        plain = self.create('scratch work', workdir=gone)
        self.terminate(plain)
        os.rmdir(gone)
        self.assertEqual(CTM.continue_task(plain['task_id']), (None, 'folder_missing'))

        agent = self.create('codex work')
        self.terminate(agent)
        with mock.patch.object(CTM, 'assistant_not_ready_error', return_value='needs a key'):
            self.assertEqual(CTM.continue_task(agent['task_id']), (None, 'agent_not_ready'))

        for meta in (running, board, plain, agent):
            self.assertNotIn('continued_by', CTM.read_meta(meta['task_id']))
        self.assertEqual(len(self.task_dirs()), 4)

    def test_a_second_click_while_starting_is_busy(self):
        old = self.create()
        self.terminate(old)
        CTM._continuing.add(old['task_id'])
        try:
            self.assertEqual(CTM.continue_task(old['task_id']), (None, 'busy'))
        finally:
            CTM._continuing.discard(old['task_id'])
        self.assertNotIn(old['task_id'], CTM._continuing)

    def test_a_full_workspace_says_so(self):
        old = self.create()
        self.terminate(old)
        with mock.patch.object(CTM, 'at_capacity', return_value=(True, 4, 4)):
            self.assertEqual(CTM.continue_task(old['task_id']), (None, 'at_capacity'))
        self.assertEqual(len(self.task_dirs()), 1)
        self.assertNotIn('continued_by', CTM.read_meta(old['task_id']))

    def test_create_refusals_map_to_short_codes(self):
        old = self.create()
        self.terminate(old)
        for refused, code in (('worktree_cap', 'worktree_cap'),
                              ('busy', 'folder_in_use'),
                              ('bad_base', 'launch_failed')):
            out = {'status': 'conflict', 'task_id': None, 'code': refused, 'error': 'no'}
            with mock.patch.object(CTM, 'create_task', return_value=out), \
                    mock.patch.object(task_manager, 'legacy_log') as log:
                self.assertEqual(CTM.continue_task(old['task_id']), (None, code), refused)
            # The log keeps the real reason; the user sees the short code's text.
            self.assertIn(f'failed: create refused (conflict/{refused})', log.call_args.args[1])
        self.assertNotIn('continued_by', CTM.read_meta(old['task_id']))

    def test_a_failed_launch_names_the_failed_build_and_leaves_the_old_one(self):
        old = self.create(isolate=True)
        self.terminate(old)
        self.tmux.fail_new_session = True
        failed, code = CTM.continue_task(old['task_id'])
        self.assertEqual(code, 'launch_failed')
        self.assertEqual(failed['status'], 'error')
        self.assertNotIn('continued_by', CTM.read_meta(old['task_id']))
        # The reused worktree, and the work in it, are kept for a retry.
        self.assertTrue(os.path.isdir(old['worktree']['path']))
        self.tmux.fail_new_session = False
        new, code = CTM.continue_task(old['task_id'])
        self.assertIsNone(code)
        self.assertEqual(new['worktree']['path'], old['worktree']['path'])

    def test_bookkeeping_failures_never_fail_the_click(self):
        old = self.create()
        self.terminate(old)
        with mock.patch.object(ti, 'record_event', side_effect=OSError('disk full')), \
                mock.patch.object(task_manager, 'legacy_log') as log:
            new, code = CTM.continue_task(old['task_id'])
        self.assertIsNone(code)
        self.assertEqual(new['continued_from'], old['task_id'])
        self.assertEqual(CTM.read_meta(old['task_id'])['continued_by'], new['task_id'])
        logged = [c.args[1] for c in log.call_args_list]
        self.assertTrue(any('recording the intervention failed' in m for m in logged), logged)


# ── the route ──────────────────────────────────────────────────────────────

@gf.requires_git
class ContinueRouteTests(_ContinueBase):

    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), server.BrowserHandler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        super().setUp()
        self.authed = True
        self.readonly = mock.patch.object(server, 'READONLY_MODE', False)
        for p in (mock.patch.object(server.BrowserHandler, 'check_claude_auth',
                                    lambda h, allow_none_mode=True: self.authed),
                  self.readonly):
            p.start()
            self.addCleanup(p.stop)

    def post(self, task_id):
        req = urllib.request.Request(
            f'http://127.0.0.1:{self.port}/api/claude/tasks/{task_id}/continue',
            data=b'{}', method='POST', headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read() or b'{}')
        except urllib.error.HTTPError as e:
            raw = e.read()
            e.close()
            return e.code, json.loads(raw or b'{}')

    def test_continue_then_already_continued(self):
        old = self.create(isolate=True)
        self.terminate(old)
        status, body = self.post(old['task_id'])
        self.assertEqual(status, 201)
        self.assertEqual(body['continued_from'], old['task_id'])
        status, again = self.post(old['task_id'])
        self.assertEqual(status, 409)
        self.assertEqual(again, {'error': tc.ERRORS['already_continued'][1],
                                 'code': 'already_continued', 'task_id': body['task_id']})

    def test_refusals_carry_one_sentence_and_a_code(self):
        running = self.create()
        self.assertEqual(self.post(running['task_id']), (409, {
            'error': tc.ERRORS['not_terminated'][1], 'code': 'not_terminated'}))
        self.assertEqual(self.post('no-such-build'), (404, {
            'error': tc.ERRORS['not_found'][1], 'code': 'not_found'}))

    def test_a_crash_reads_as_a_failed_launch(self):
        with mock.patch.object(CTM, 'continue_task', side_effect=RuntimeError('boom')), \
                mock.patch('handlers.tasks.legacy_log') as log:
            self.assertEqual(self.post('t1'), (500, {
                'error': tc.ERRORS['launch_failed'][1], 'code': 'launch_failed'}))
        self.assertIn('failed', log.call_args.args[1])

    def test_auth_and_readonly(self):
        old = self.create()
        self.terminate(old)
        self.authed = False
        self.assertEqual(self.post(old['task_id'])[0], 401)
        self.authed = True
        with mock.patch.object(server, 'READONLY_MODE', True):
            self.assertEqual(self.post(old['task_id'])[0], 403)
        self.assertNotIn('continued_by', CTM.read_meta(old['task_id']))


if __name__ == '__main__':
    unittest.main()
