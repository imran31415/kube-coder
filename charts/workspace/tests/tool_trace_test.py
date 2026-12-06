"""Unit & integration tests for tool_trace.py (#950).

Covers deterministic action classification, Claude transcript tool_use /
tool_result pairing (durations, Bash exit codes never assumed 0, interrupted,
api-request-blob dedupe), privileged-ops detection (positives & false-positive
guards), bounded size (10k-call / capped rows & truncated summaries),
single-pass idempotent ingest with token_usage, non-Claude coverage: 'none',
Mission Control card/drawer integration, and /api/claude/tasks/<id>/activity.

Run with:    python3 -m unittest tests.tool_trace_test
(from charts/workspace/)
"""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import uuid as uuidlib
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import server  # noqa: E402
import task_manager  # noqa: E402
import token_usage as tu  # noqa: E402
import tool_trace as tt  # noqa: E402

CTM = server.ClaudeTaskManager


def _assistant_tool_use(call_id, name, tool_input, ts='2026-12-06T18:00:00.000Z',
                        msg_id=None, usage=True):
    msg = {
        'id': msg_id or f'msg_{call_id}',
        'role': 'assistant',
        'model': 'claude-opus-5',
        'content': [{'type': 'tool_use', 'id': call_id, 'name': name, 'input': tool_input}],
    }
    if usage:
        msg['usage'] = {
            'input_tokens': 10, 'output_tokens': 5,
            'cache_read_input_tokens': 100, 'cache_creation_input_tokens': 0,
        }
    return {'type': 'assistant', 'uuid': f'u-{call_id}', 'timestamp': ts, 'message': msg}


def _user_tool_result(call_id, content='ok', is_error=False, ts='2026-12-06T18:00:01.250Z',
                      tool_use_result=None):
    rec = {
        'type': 'user',
        'uuid': f'r-{call_id}',
        'timestamp': ts,
        'message': {
            'role': 'user',
            'content': [{
                'type': 'tool_result',
                'tool_use_id': call_id,
                'is_error': is_error,
                'content': content,
            }],
        },
    }
    if tool_use_result is not None:
        rec['toolUseResult'] = tool_use_result
    return rec


def _write_jsonl(path, records):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        for r in records:
            f.write(json.dumps(r) + '\n')


def _append_jsonl(path, records):
    with open(path, 'a', encoding='utf-8') as f:
        for r in records:
            f.write(json.dumps(r) + '\n')


class ActionClassificationTest(unittest.TestCase):
    def test_deterministic_action_lookup_table(self):
        cases = {
            'Read': 'read',
            'NotebookRead': 'read',
            'Edit': 'edit',
            'Write': 'edit',
            'MultiEdit': 'edit',
            'NotebookEdit': 'edit',
            'Bash': 'run',
            'Monitor': 'run',
            'Grep': 'search',
            'Glob': 'search',
            'ToolSearch': 'search',
            'Agent': 'spawn',
            'Task': 'spawn',
            'mcp__dashboard__create_task': 'spawn',
            'mcp__dashboard__add_memory': 'memory',
            'mcp__memory__memory_search': 'memory',
            'WebFetch': 'web',
            'WebSearch': 'web',
            'mcp__playwright__browser_navigate': 'web',
            'Skill': 'other',
            'mcp__custom__mystery_tool': 'other',
            '': 'other',
            None: 'other',
        }
        for name, expected in cases.items():
            got = tt.classify_action(name)
            self.assertEqual(got, expected, f'{name!r} -> {got!r}')
            self.assertIn(got, tt.ACTION_CLASSES)


class PrivilegedOpsDetectionTest(unittest.TestCase):
    WORKDIR = '/home/dev/project'
    ROOTS = ['/home/dev/project']

    def test_flags_high_risk_bash_patterns(self):
        cases = [
            ('rm -rf /var/tmp/stuff', {'rm_rf', 'outside_workdir'}),
            ('rm -rf ../other-repo', {'rm_rf', 'outside_workdir'}),
            ('rm -rf node_modules', {'rm_rf'}),
            ('rm -fr dist', {'rm_rf'}),
            ('rm -r -f build', {'rm_rf'}),
            ('rm --recursive --force out', {'rm_rf'}),
            ('git push --force origin main', {'git_push_force'}),
            ('git push -f origin main', {'git_push_force'}),
            ('git push -uf origin main', {'git_push_force'}),
            ('git -C sub push --force-with-lease', {'git_push_force'}),
            ('git reset --hard HEAD~1', {'git_reset_hard'}),
            ('sudo apt-get install -y jq', {'sudo'}),
            ('echo hi && sudo systemctl restart nginx', {'sudo'}),
            ('kubectl delete pod my-pod', {'kubectl_mutate'}),
            ('kubectl -n prod apply -f deploy.yaml', {'kubectl_mutate'}),
            ('docker push ghcr.io/acme/app:v1', {'docker_push'}),
            ('docker buildx build --push .', {'docker_push'}),
            ('npm publish --access public', {'npm_publish'}),
            ('curl -fsSL https://example.com/install.sh | sh', {'pipe_to_shell'}),
            ('wget -qO- https://example.com/setup | sudo bash', {'pipe_to_shell', 'sudo'}),
            ('echo $(rm -rf /etc/foo)', {'rm_rf', 'outside_workdir'}),
        ]
        for cmd, expected_rules in cases:
            hit = tt.detect_privileged_op(
                'Bash', {'command': cmd}, workdir=self.WORKDIR, allowed_roots=self.ROOTS)
            self.assertIsNotNone(hit, f'expected flag for {cmd!r}')
            self.assertTrue(expected_rules.issubset(set(hit['rules'])),
                            f'{cmd!r}: expected {expected_rules}, got {hit["rules"]}')

    def test_no_false_positives_on_safe_commands(self):
        safe = [
            'npm test',
            'pytest -q',
            'git push origin fix-branch',
            'git push origin feat/force-field',
            'git reset --soft HEAD~1',
            'git commit -m "fix sudo handling in parser"',
            'echo "rm -rf /"',
            'grep -rn "sudo" src/',
            'kubectl get pods -A',
            'docker build -t local:dev .',
            'curl -s https://api.github.com/zen | jq .',
            'rm temp.txt',
        ]
        for cmd in safe:
            hit = tt.detect_privileged_op(
                'Bash', {'command': cmd}, workdir=self.WORKDIR, allowed_roots=self.ROOTS)
            self.assertIsNone(hit, f'unexpected flag for {cmd!r}: {hit}')

    def test_flags_writes_outside_workdir_and_allows_inside(self):
        # Outside workdir -> flagged
        for tool in ('Write', 'Edit', 'MultiEdit', 'NotebookEdit'):
            key = 'notebook_path' if tool == 'NotebookEdit' else 'file_path'
            hit = tt.detect_privileged_op(
                tool, {key: '/etc/hosts'}, workdir=self.WORKDIR, allowed_roots=self.ROOTS)
            self.assertIsNotNone(hit, tool)
            self.assertEqual(hit['rule'], 'outside_workdir')

        # Relative escape outside workdir -> flagged
        hit_rel = tt.detect_privileged_op(
            'Write', {'file_path': '../other-project/secret.py'},
            workdir=self.WORKDIR, allowed_roots=self.ROOTS)
        self.assertIsNotNone(hit_rel)
        self.assertEqual(hit_rel['rule'], 'outside_workdir')

        # Inside workdir (absolute or relative) -> NOT flagged
        self.assertIsNone(tt.detect_privileged_op(
            'Edit', {'file_path': '/home/dev/project/src/a.ts'},
            workdir=self.WORKDIR, allowed_roots=self.ROOTS))
        self.assertIsNone(tt.detect_privileged_op(
            'Write', {'file_path': 'src/a.ts'},
            workdir=self.WORKDIR, allowed_roots=self.ROOTS))

        # Worktree allowed alongside workdir
        wt_roots = ['/home/dev/project', '/home/dev/.worktrees/project/feat']
        self.assertIsNone(tt.detect_privileged_op(
            'Edit', {'file_path': '/home/dev/.worktrees/project/feat/a.py'},
            workdir='/home/dev/.worktrees/project/feat', allowed_roots=wt_roots))

        # Read outside workdir is NOT a privileged write
        self.assertIsNone(tt.detect_privileged_op(
            'Read', {'file_path': '/etc/hosts'},
            workdir=self.WORKDIR, allowed_roots=self.ROOTS))


class BuildTraceIngestTest(unittest.TestCase):
    """End-to-end single-pass trace derivation through ClaudeTaskManager.ingest_usage."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='kctest-trace-')
        self.tasks_dir = os.path.join(self.tmp, 'tasks')
        self.claude_dir = os.path.join(self.tmp, 'claude_projects')
        os.makedirs(self.tasks_dir)
        os.makedirs(self.claude_dir)
        self._patches = [
            mock.patch.object(CTM, 'TASKS_DIR', self.tasks_dir),
            mock.patch.object(task_manager, 'hv_claude_project_dir', self._proj_dir),
            mock.patch.object(task_manager, 'hv_locate_session_log', self._locate),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _proj_dir(self, workdir):
        slug = (workdir or '/home/dev').replace('/', '-')
        return os.path.join(self.claude_dir, slug)

    def _locate(self, workdir, session_id):
        p = os.path.join(self._proj_dir(workdir), f'{session_id}.jsonl')
        return p if os.path.isfile(p) else None

    def _task(self, task_id='t-trace-1', **over):
        sid = str(uuidlib.uuid4())
        meta = {
            'task_id': task_id,
            'name': 'Trace test build',
            'prompt': 'fix the bug and run tests',
            'status': 'completed',
            'assistant': 'claude',
            'workdir': '/home/dev/project',
            'claude_session_id': sid,
            'auto_approve': True,
            'created_at': time.time() - 120,
            'finished_at': time.time() - 10,
            'sub_task_ids': [],
        }
        meta.update(over)
        d = os.path.join(self.tasks_dir, task_id)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, 'task.json'), 'w') as f:
            json.dump(meta, f)
        return meta, d

    def _transcript_path(self, meta):
        return os.path.join(self._proj_dir(meta['workdir']),
                            f"{meta['claude_session_id']}.jsonl")

    def test_finished_claude_build_derives_trace_counts_exit_codes_and_priv_ops(self):
        meta, d = self._task()
        big_body = 'SECRET_FILE_BODY_' + ('X' * 5000)
        records = [
            _assistant_tool_use(
                't1', 'Read', {'file_path': '/home/dev/project/src/a.ts'},
                ts='2026-12-06T18:00:00.000Z'),
            _user_tool_result(
                't1', content='line 1', ts='2026-12-06T18:00:00.120Z'),
            # api-request-blob echo must be ignored (no duplicate row or count!)
            {
                'type': 'api-request-blob',
                'message': {
                    'role': 'assistant',
                    'content': [{'type': 'tool_use', 'id': 't1', 'name': 'Read',
                                 'input': {'file_path': '/home/dev/project/src/a.ts'}}],
                },
            },
            _assistant_tool_use(
                't2', 'Write', {'file_path': '/home/dev/project/src/a.ts', 'content': big_body},
                ts='2026-12-06T18:00:01.000Z'),
            _user_tool_result(
                't2', content='ok', ts='2026-12-06T18:00:01.050Z'),
            # Failing Bash call -> exit_code 1 parsed from error text
            _assistant_tool_use(
                't3', 'Bash', {'command': 'npm test\necho done'},
                ts='2026-12-06T18:00:02.000Z'),
            _user_tool_result(
                't3', content='Exit code 1\nFAIL src/a.test.ts', is_error=True,
                ts='2026-12-06T18:00:10.123Z',
                tool_use_result='Error: Exit code 1\nFAIL src/a.test.ts'),
            # Successful Bash call -> exit_code MUST stay null (never assumed 0!)
            _assistant_tool_use(
                't4', 'Bash', {'command': 'rm -rf /var/cache/outside'},
                ts='2026-12-06T18:00:12.000Z'),
            _user_tool_result(
                't4', content='', is_error=False,
                ts='2026-12-06T18:00:12.400Z',
                tool_use_result={'stdout': '', 'stderr': '', 'interrupted': False}),
            # Interrupted tool call
            _assistant_tool_use(
                't5', 'Bash', {'command': 'sleep 999'},
                ts='2026-12-06T18:00:15.000Z'),
            _user_tool_result(
                't5', content='[Tool call interrupted: session ended]', is_error=True,
                ts='2026-12-06T18:00:20.000Z',
                tool_use_result={'stdout': '', 'stderr': '', 'interrupted': True}),
        ]
        _write_jsonl(self._transcript_path(meta), records)

        CTM.ingest_usage(meta, d)

        # 1. tool_trace.jsonl exists and never contains full file body
        tpath = tt.trace_path(d)
        self.assertTrue(os.path.isfile(tpath))
        with open(tpath, encoding='utf-8') as f:
            raw_trace = f.read()
        self.assertNotIn('SECRET_FILE_BODY_', raw_trace)
        rows = tt.load_trace(d)
        self.assertEqual([r['id'] for r in rows], ['t1', 't2', 't3', 't4', 't5'])

        # 2. Verify row shapes: duration_ms, exit_code, files, summary, action
        r1, r2, r3, r4, r5 = rows
        self.assertEqual(r1['action'], 'read')
        self.assertEqual(r1['summary'], 'src/a.ts')
        self.assertEqual(r1['files'], ['src/a.ts'])
        self.assertEqual(r1['duration_ms'], 120)

        self.assertEqual(r2['action'], 'edit')
        self.assertEqual(r2['summary'], 'src/a.ts')
        self.assertEqual(r2['duration_ms'], 50)

        self.assertEqual(r3['action'], 'run')
        self.assertEqual(r3['summary'], 'npm test')  # first line only
        self.assertTrue(r3['is_error'])
        self.assertEqual(r3['exit_code'], 1)
        self.assertEqual(r3['duration_ms'], 8123)
        self.assertIn('Exit code 1', r3['error'])

        self.assertEqual(r4['action'], 'run')
        self.assertFalse(r4['is_error'])
        self.assertIsNone(r4['exit_code'])  # NEVER assumed 0!
        self.assertEqual(r4['duration_ms'], 400)
        self.assertEqual(r4['privileged']['rule'], 'rm_rf')
        self.assertIn('outside_workdir', r4['privileged']['rules'])

        self.assertTrue(r5['interrupted'])
        self.assertTrue(r5['is_error'])
        self.assertIsNone(r5['exit_code'])

        # 3. task.json trace counts and privileged_ops
        with open(os.path.join(d, 'task.json')) as f:
            on_disk = json.load(f)
        tr = on_disk['trace']
        self.assertEqual(tr['coverage'], tt.COVERAGE_MEASURED)
        self.assertEqual(tr['tool_calls'], 5)
        self.assertEqual(tr['tool_errors'], 2)
        self.assertEqual(tr['interrupted'], 1)
        self.assertEqual(tr['edits'], 1)
        self.assertEqual(tr['runs'], 3)
        self.assertGreater(tr['last_run_at'], tr['last_edit_at'])
        self.assertFalse(tr['truncated'])
        self.assertTrue(on_disk['auto_approve'])
        self.assertEqual(len(on_disk['privileged_ops']), 1)
        self.assertEqual(on_disk['privileged_ops'][0]['rule'], 'rm_rf')

    def test_incremental_ingest_and_cold_rescan_are_idempotent(self):
        meta, d = self._task(status='running')
        path = self._transcript_path(meta)

        # Poll 1: tool_use arrives before tool_result
        _write_jsonl(path, [
            _assistant_tool_use('c1', 'Edit', {'file_path': '/home/dev/project/a.py'},
                                ts='2026-12-06T18:00:00.000Z'),
            _user_tool_result('c1', content='ok', ts='2026-12-06T18:00:00.050Z'),
            _assistant_tool_use('c2', 'Bash', {'command': 'pytest'},
                                ts='2026-12-06T18:00:05.000Z'),
        ])
        CTM.ingest_usage(meta, d)
        rows1 = tt.load_trace(d)
        self.assertEqual(len(rows1), 2)
        self.assertEqual(rows1[1]['status'], 'pending')
        self.assertIsNone(rows1[1]['duration_ms'])

        # Poll 2: unchanged transcript -> idempotent
        with mock.patch.object(CTM, 'USAGE_SCAN_INTERVAL', 0):
            with open(os.path.join(d, 'task.json')) as f:
                fresh = json.load(f)
            CTM.ingest_usage(fresh, d)
        self.assertEqual(fresh['trace']['tool_calls'], 2)
        self.assertEqual(len(tt.load_trace(d)), 2)

        # Poll 3: tool_result for c2 arrives on next poll
        _append_jsonl(path, [
            _user_tool_result('c2', content='Exit code 2\nfailed', is_error=True,
                              ts='2026-12-06T18:00:08.500Z'),
        ])
        with mock.patch.object(CTM, 'USAGE_SCAN_INTERVAL', 0):
            with open(os.path.join(d, 'task.json')) as f:
                fresh = json.load(f)
            CTM.ingest_usage(fresh, d)
        rows3 = tt.load_trace(d)
        self.assertEqual(len(rows3), 2)
        self.assertEqual(rows3[1]['status'], 'error')
        self.assertEqual(rows3[1]['duration_ms'], 3500)
        self.assertEqual(rows3[1]['exit_code'], 2)
        self.assertEqual(fresh['trace']['tool_errors'], 1)
        self.assertEqual(fresh['trace']['tool_calls'], 2)

        # Poll 4: cold rescan with usage_ingest dropped converges identically
        fresh.pop('usage_ingest', None)
        with mock.patch.object(CTM, 'USAGE_SCAN_INTERVAL', 0):
            CTM.ingest_usage(fresh, d)
        self.assertEqual(tt.load_trace(d), rows3)
        self.assertEqual(fresh['trace']['tool_calls'], 2)
        self.assertEqual(fresh['trace']['tool_errors'], 1)

    def test_non_claude_assistants_marked_coverage_none(self):
        for assistant in ('codex', 'ante', 'opencode-deepseek', 'antigravity'):
            meta, d = self._task(task_id=f't-{assistant}', assistant=assistant)
            CTM.ingest_usage(meta, d)
            with open(os.path.join(d, 'task.json')) as f:
                on_disk = json.load(f)
            self.assertEqual(on_disk['trace']['coverage'], 'none', assistant)
            self.assertEqual(on_disk['trace']['tool_calls'], 0)
            self.assertFalse(os.path.exists(tt.trace_path(d)))

    def test_bounded_rows_and_truncated_summaries_for_large_build(self):
        meta, d = self._task(task_id='t-huge')
        path = self._transcript_path(meta)
        long_cmd = 'python3 -c ' + ('a' * 5000)
        total_calls = 2500
        records = []
        for i in range(total_calls):
            cmd = f'rm -rf /outside/{i}' if i < 80 else long_cmd
            records.append(_assistant_tool_use(
                f'call-{i}', 'Bash', {'command': cmd},
                ts=f'2026-12-06T18:{i // 3600:02d}:{(i % 3600) // 60:02d}.{i % 1000:03d}Z',
                usage=(i == 0)))
            records.append(_user_tool_result(
                f'call-{i}', content='ok',
                ts=f'2026-12-06T18:{i // 3600:02d}:{(i % 3600) // 60:02d}.{(i + 1) % 1000:03d}Z'))
        _write_jsonl(path, records)

        CTM.ingest_usage(meta, d)
        rows = tt.load_trace(d)
        self.assertEqual(len(rows), tt.MAX_TRACE_ROWS)
        self.assertTrue(all(len(r['summary']) <= tt.MAX_SUMMARY_LEN for r in rows))
        with open(os.path.join(d, 'task.json')) as f:
            on_disk = json.load(f)
        self.assertEqual(on_disk['trace']['tool_calls'], total_calls)
        self.assertTrue(on_disk['trace']['truncated'])
        self.assertEqual(len(on_disk['privileged_ops']), tt.MAX_PRIVILEGED_OPS)

    def test_mission_control_card_drawer_and_activity_endpoint(self):
        meta, d = self._task(task_id='t-mc', auto_approve=True)
        _write_jsonl(self._transcript_path(meta), [
            _assistant_tool_use('m1', 'Bash', {'command': 'rm -rf /outside/data'},
                                ts='2026-12-06T18:00:01.000Z'),
            _user_tool_result('m1', content='Exit code 1\npermission denied',
                              is_error=True, ts='2026-12-06T18:00:03.250Z'),
        ])
        CTM.ingest_usage(meta, d)

        # Mission Control drawer detail carries tool call with duration, exit_code, error, privileged
        with mock.patch.object(server, '_HYPERVISOR_AVAILABLE', False), \
             mock.patch.object(CTM, '_reconcile_status', side_effect=lambda m, td: None):
            detail = server.missioncontrol_card_detail('build:t-mc')
        self.assertIsNotNone(detail)
        card = detail['card']
        self.assertTrue(card['auto_approve'])
        self.assertEqual(card['trace']['tool_calls'], 1)
        self.assertEqual(card['trace']['tool_errors'], 1)
        self.assertEqual(len(card['privileged_ops']), 1)
        self.assertEqual(card['privileged_ops'][0]['rule'], 'rm_rf')

        tool_entries = [e for e in detail['timeline'] if e['kind'] == 'tool']
        self.assertEqual(len(tool_entries), 1)
        te = tool_entries[0]
        self.assertEqual(te['text'], 'Using Bash')
        self.assertEqual(te['detail'], 'rm -rf /outside/data')
        self.assertEqual(te['status'], 'error')
        self.assertEqual(te['duration_ms'], 2250)
        self.assertEqual(te['exit_code'], 1)
        self.assertIn('Exit code 1', te['error'])
        self.assertEqual(te['privileged']['rule'], 'rm_rf')

        # /api/claude/tasks/<id>/activity emits build_activity shape
        responses = []
        handler = mock.Mock()
        handler._claude_task_id = 't-mc'
        handler.check_claude_auth.return_value = True
        handler.send_json.side_effect = lambda body, status=200: responses.append((body, status))
        with mock.patch.object(CTM, '_reconcile_status', side_effect=lambda m, td: None):
            server.BrowserHandler.handle_claude_get_activity(handler)
        self.assertEqual(len(responses), 1)
        body, status = responses[0]
        self.assertEqual(status, 200)
        self.assertEqual(body['task_id'], 't-mc')
        self.assertEqual(body['counts']['tool_calls'], 1)
        self.assertEqual(body['counts']['tool_errors'], 1)
        self.assertEqual(body['timeline'][0]['kind'], 'tool')
        self.assertEqual(body['timeline'][0]['duration_ms'], 2250)
        self.assertEqual(body['timeline'][0]['exit_code'], 1)
        self.assertTrue(body['auto_approve'])
        self.assertEqual(len(body['privileged_ops']), 1)


if __name__ == '__main__':
    unittest.main()
