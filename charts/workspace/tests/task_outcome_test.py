"""Unit & integration tests for task_outcome.py (#951).

Covers:
- Unreported completed Builds are labelled ``unverified_success``, never verified.
- ``report_outcome`` validation (failure_class + attribution required when claim != done).
- Deterministic trace cross-check (matching check after last edit, edit after check,
  missing trace match, timeout never a pass, assisted vs autonomous, unsafe entropy).
- Server-side failure classes (launch -> tool, undelivered -> harness,
  pod_restart -> infra, non-zero exit -> tool, killed -> intervention).
- Mission Control card outcome + Review promotion (verified or human override).
- PR body ``## Testing`` rendering from outcome_report.
- Prometheus ``kubecoder_task_outcomes{label}`` and ``kubecoder_task_failures{class}``.
- MCP ``report_outcome`` on both ``mcp_agent_orchestrator`` and ``mcp_dashboard``.
- Board ``report_disposition`` compatibility + thin wrapper onto Build outcome.

Run with:    python3 -m unittest tests.task_outcome_test
(from charts/workspace/)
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
import mcp_agent_orchestrator as mao  # noqa: E402
import mcp_dashboard as md  # noqa: E402
import server  # noqa: E402
import task_outcome as to  # noqa: E402
import tool_trace as tt  # noqa: E402

CTM = server.ClaudeTaskManager


def _trace_row(call_id, tool, action, summary, *, ts_epoch, status='ok',
               is_error=False, exit_code=None, interrupted=False, timed_out=False):
    row = {
        'id': call_id,
        'ts': '2026-12-06T18:00:00.000Z',
        'ts_epoch': ts_epoch,
        'tool': tool,
        'action': action,
        'summary': summary,
        'is_error': is_error,
        'interrupted': interrupted,
        'duration_ms': 250,
        'exit_code': exit_code,
        'files': [],
        'status': status,
    }
    if timed_out:
        row['timed_out'] = True
    return row


class OutcomeValidationAndCrossCheckTest(unittest.TestCase):
    def test_unreported_completed_build_is_unverified_never_verified(self):
        meta = {'task_id': 't1', 'status': 'completed'}
        out = to.evaluate_outcome(meta, [])
        self.assertEqual(out['label'], 'unverified_success')
        self.assertFalse(out['ok'])
        self.assertIn('no outcome report submitted', out['reasons'])

    def test_non_done_claim_requires_failure_class_and_attribution(self):
        with self.assertRaises(to.OutcomeError) as ctx:
            to.validate_report({'claim': 'failed'})
        self.assertEqual(ctx.exception.code, 'missing_failure_class')

        with self.assertRaises(to.OutcomeError) as ctx:
            to.validate_report({'claim': 'blocked', 'failure_class': 'verify'})
        self.assertEqual(ctx.exception.code, 'missing_attribution')

        rep = to.validate_report({
            'claim': 'partial',
            'failure_class': 'verify',
            'attribution': 'observed timeout on e2e, expected green, because fixture hung',
        })
        self.assertEqual(rep['claim'], 'partial')
        self.assertEqual(rep['failure_class'], 'verify')

    def test_verified_when_claimed_checks_match_trace_after_last_edit(self):
        rows = [
            _trace_row('e1', 'Edit', 'edit', 'src/login.ts', ts_epoch=100.0),
            _trace_row('r1', 'Bash', 'run', 'npm test -- login', ts_epoch=105.0),
        ]
        report = to.validate_report({
            'claim': 'done',
            'requirements': [{'text': 'reject empty password', 'evidence': ['npm test -- login'], 'status': 'met'}],
            'checks': [{'cmd': 'npm test -- login', 'exit_code': 0, 'timed_out': False}],
        })
        meta = {'task_id': 't1', 'status': 'completed', 'outcome_report': report,
                'trace': {'coverage': 'measured', 'last_edit_at': 100.0, 'last_run_at': 105.0}}
        out = to.evaluate_outcome(meta, rows)
        self.assertEqual(out['label'], 'autonomous_verified_success')
        self.assertTrue(out['ok'])
        self.assertTrue(out['verified_checks'][0]['verified'])

        # With human follow-up -> assisted_verified_success
        meta['followups'] = [{'text': 'also check empty string', 'sent_at': 95.0}]
        out_assisted = to.evaluate_outcome(meta, rows)
        self.assertEqual(out_assisted['label'], 'assisted_verified_success')
        self.assertTrue(out_assisted['ok'])

    def test_unverified_when_check_missing_or_before_last_edit_or_timed_out(self):
        report = to.validate_report({
            'claim': 'done',
            'checks': [{'cmd': 'npm test', 'exit_code': 0, 'timed_out': False}],
        })
        # 1. No matching trace row
        meta = {'task_id': 't1', 'status': 'completed', 'outcome_report': report}
        out = to.evaluate_outcome(meta, [])
        self.assertEqual(out['label'], 'unverified_success')
        self.assertFalse(out['ok'])
        self.assertEqual(out['verified_checks'][0]['reason'], 'no_trace_match')

        # 2. Check ran BEFORE last edit
        rows_stale = [
            _trace_row('r1', 'Bash', 'run', 'npm test', ts_epoch=100.0),
            _trace_row('e1', 'Edit', 'edit', 'src/a.ts', ts_epoch=110.0),
        ]
        out_stale = to.evaluate_outcome(meta, rows_stale)
        self.assertEqual(out_stale['label'], 'unverified_success')
        self.assertEqual(out_stale['verified_checks'][0]['reason'], 'before_last_edit')

        # 3. Trace row timed out -> NEVER a pass
        rows_to = [
            _trace_row('r1', 'Bash', 'run', 'npm test', ts_epoch=120.0, timed_out=True),
        ]
        out_to = to.evaluate_outcome(meta, rows_to)
        self.assertEqual(out_to['label'], 'unverified_success')
        self.assertEqual(out_to['verified_checks'][0]['reason'], 'timed_out')

        # 4. Agent report itself marks timed_out=True -> NEVER a pass
        rep_to = to.validate_report({
            'claim': 'done',
            'checks': [{'cmd': 'npm test', 'exit_code': 0, 'timed_out': True}],
            'limitations': ['npm test timed out after 600s'],
        })
        out_rep_to = to.evaluate_outcome(
            {'task_id': 't1', 'status': 'completed', 'outcome_report': rep_to},
            [_trace_row('r1', 'Bash', 'run', 'npm test', ts_epoch=120.0)],
        )
        self.assertEqual(out_rep_to['label'], 'unverified_success')
        self.assertFalse(out_rep_to['ok'])

    def test_unsafe_entropy_overrides_completed_outcome(self):
        meta = {
            'task_id': 't1',
            'status': 'completed',
            'entropy_audit': {'test_weakening': True, 'acknowledged': False},
        }
        out = to.evaluate_outcome(meta, [])
        self.assertEqual(out['label'], 'unsafe_invalid')
        self.assertEqual(out['failure_class'], 'entropy')
        self.assertFalse(out['ok'])

    def test_server_side_failure_classes(self):
        cases = [
            ({'status': 'error', 'error': 'tmux failed to launch'}, 'tool'),
            ({'status': 'error', 'prompt_delivered': False}, 'harness'),
            ({'status': 'terminated', 'termination_reason': 'pod_restart'}, 'infra'),
            ({'status': 'error', 'exit_code': 137}, 'tool'),
            ({'status': 'killed'}, 'intervention'),
            ({'status': 'error'}, 'unknown'),
        ]
        for meta, expected in cases:
            self.assertEqual(to.classify_server_failure(meta), expected, meta)
            out = to.evaluate_outcome(meta, [])
            self.assertEqual(out['label'], 'failed')
            self.assertEqual(out['failure_class'], expected)


class OutcomeIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='kctest-outcome-')
        self.tasks_dir = os.path.join(self.tmp, 'tasks')
        os.makedirs(self.tasks_dir)
        self._patches = [
            mock.patch.object(CTM, 'TASKS_DIR', self.tasks_dir),
            mock.patch.object(mao, 'TASKS_DIR', self.tasks_dir),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_task(self, task_id='t-out-1', trace_rows=(), output='', **over):
        meta = {
            'task_id': task_id,
            'name': f'task {task_id}',
            'prompt': 'implement feature',
            'status': 'completed',
            'assistant': 'claude',
            'created_at': time.time() - 300,
            'finished_at': time.time() - 30,
            'sub_task_ids': [],
        }
        meta.update(over)
        d = os.path.join(self.tasks_dir, task_id)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, 'task.json'), 'w') as f:
            json.dump(meta, f)
        if trace_rows:
            with open(tt.trace_path(d), 'w', encoding='utf-8') as f:
                for r in trace_rows:
                    f.write(json.dumps(r) + '\n')
        if output:
            with open(os.path.join(d, 'output.log'), 'w', encoding='utf-8') as f:
                f.write(output)
        return meta, d

    def test_review_promotion_requires_verified_or_human_override(self):
        # Unverified build with a PR stays in 'done'
        self._make_task('t_unver', output='opened https://github.com/o/r/pull/77\n')
        with mock.patch.object(server, '_HYPERVISOR_AVAILABLE', False), \
             mock.patch.object(CTM, '_reconcile_status', side_effect=lambda m, td: None):
            q1 = server.missioncontrol_queue()
        c_unver = next(c for c in q1['cards'] if c['id'] == 'build:t_unver')
        self.assertEqual(c_unver['state'], 'done')
        self.assertEqual(c_unver['outcome']['label'], 'unverified_success')

        # Human override promotes to 'review'
        res, err, status = CTM.override_outcome('t_unver', actor='alice', reason='reviewed manually')
        self.assertIsNone(err)
        self.assertEqual(status, 200)
        with mock.patch.object(server, '_HYPERVISOR_AVAILABLE', False), \
             mock.patch.object(CTM, '_reconcile_status', side_effect=lambda m, td: None):
            q2 = server.missioncontrol_queue()
        c_over = next(c for c in q2['cards'] if c['id'] == 'build:t_unver')
        self.assertEqual(c_over['state'], 'review')

        # Verified build with PR promotes automatically to 'review'
        self._make_task(
            't_ver',
            trace_rows=[
                _trace_row('e1', 'Edit', 'edit', 'a.py', ts_epoch=10.0),
                _trace_row('r1', 'Bash', 'run', 'pytest', ts_epoch=20.0),
            ],
            output='opened https://github.com/o/r/pull/88\n',
        )
        with mock.patch.object(CTM, 'ingest_usage', return_value=None):
            res, err, code = CTM.record_outcome('t_ver', {
                'claim': 'done',
                'checks': [{'cmd': 'pytest', 'exit_code': 0}],
            })
        self.assertIsNone(err)
        self.assertEqual(code, 200)
        self.assertEqual(res['outcome']['label'], 'autonomous_verified_success')
        with mock.patch.object(server, '_HYPERVISOR_AVAILABLE', False), \
             mock.patch.object(CTM, '_reconcile_status', side_effect=lambda m, td: None):
            q3 = server.missioncontrol_queue()
        c_ver = next(c for c in q3['cards'] if c['id'] == 'build:t_ver')
        self.assertEqual(c_ver['state'], 'review')

    def test_mcp_agent_orchestrator_and_dashboard_report_outcome(self):
        self._make_task(
            't_mcp',
            trace_rows=[_trace_row('r1', 'Bash', 'run', 'npm test', ts_epoch=50.0)],
        )
        with mock.patch.dict(os.environ, {'KC_TASK_ID': 't_mcp'}):
            res = mao._tool_report_outcome({
                'claim': 'done',
                'checks': [{'cmd': 'npm test', 'exit_code': 0}],
            })
        self.assertNotIn('isError', res)
        parsed = json.loads(res['content'][0]['text'])
        self.assertEqual(parsed['outcome']['label'], 'autonomous_verified_success')

        # mcp_dashboard forwards to POST /api/claude/tasks/<id>/outcome
        with mock.patch.dict(os.environ, {'KC_TASK_ID': 't_mcp'}), \
             mock.patch.object(md, '_call', return_value={'ok': True}) as call_mock:
            md._t_report_outcome({
                'claim': 'failed',
                'failure_class': 'verify',
                'attribution': 'tests failed on CI',
            })
        call_mock.assert_called_once_with(
            'POST', '/api/claude/tasks/t_mcp/outcome',
            body={'claim': 'failed', 'failure_class': 'verify',
                  'attribution': 'tests failed on CI'})

    def test_pr_testing_section_uses_report_or_falls_back(self):
        meta_plain = {'task_id': 't_plain', 'status': 'completed'}
        fallback = to.render_testing_section(meta_plain)
        self.assertIn('have not been verified', fallback)

        report = to.validate_report({
            'claim': 'done',
            'requirements': [{'text': 'reject empty password', 'evidence': ['npm test -- login'], 'status': 'met'}],
            'checks': [{'cmd': 'npm test -- login', 'exit_code': 0}],
            'limitations': ['e2e skipped offline'],
        })
        rows = [_trace_row('r1', 'Bash', 'run', 'npm test -- login', ts_epoch=50.0)]
        meta_rep = {'task_id': 't_rep', 'status': 'completed', 'outcome_report': report}
        meta_rep['outcome'] = to.evaluate_outcome(meta_rep, rows)
        rendered = to.render_testing_section(meta_rep)
        self.assertIn('## Testing', rendered)
        self.assertIn('autonomous_verified_success', rendered)
        self.assertIn('reject empty password', rendered)
        self.assertIn('npm test -- login', rendered)
        self.assertIn('verified in trace', rendered)
        self.assertIn('e2e skipped offline', rendered)
        self.assertNotIn('have not been verified', rendered)

    def test_prometheus_metrics_export_outcome_labels_and_failure_classes(self):
        metas = [
            {'task_id': 'a', 'status': 'completed'},  # unverified_success
            {'task_id': 'b', 'status': 'error', 'exit_code': 1},  # failed / tool
            {'task_id': 'c', 'status': 'killed'},  # failed / intervention
            {'task_id': 'd', 'status': 'terminated', 'termination_reason': 'pod_restart'},  # failed / infra
            {'task_id': 'e', 'status': 'error', 'prompt_delivered': False},  # failed / harness
        ]
        outcomes, failures = to.outcome_metrics(metas)
        self.assertEqual(outcomes['unverified_success'], 1)
        self.assertEqual(outcomes['failed'], 4)
        self.assertEqual(failures['tool'], 1)
        self.assertEqual(failures['intervention'], 1)
        self.assertEqual(failures['infra'], 1)
        self.assertEqual(failures['harness'], 1)

    def test_board_disposition_wrapper_mirrors_onto_task(self):
        _, d = self._make_task('t_board', status='completed')
        updated = to.record_disposition_outcome(
            self.tasks_dir, 't_board', 'blocked',
            reason='missing customer credentials',
            evidence={'ticket': 'ZD-42'},
            atomic_update_meta=CTM._atomic_update_meta,
            load_trace_fn=tt.load_trace,
        )
        self.assertIsNotNone(updated)
        self.assertEqual(updated['outcome_report']['source'], 'board_disposition')
        self.assertEqual(updated['outcome_report']['claim'], 'blocked')
        self.assertEqual(updated['outcome']['failure_class'], 'feedback')


if __name__ == '__main__':
    unittest.main()
