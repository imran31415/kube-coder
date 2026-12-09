"""Unit and integration tests for Build intervention log, actor attribution, labels, and M-HIR (#954)."""

import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

WORKSPACE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if WORKSPACE_DIR not in sys.path:
    sys.path.insert(0, WORKSPACE_DIR)

import approval_auth
import mcp_agent_orchestrator as orch
import prometheus_exposition as prom
import server
import task_interventions as ti
import task_outcome as to
import tool_trace as tt


def _write_meta(tasks_dir, task_id, **fields):
    tdir = os.path.join(tasks_dir, task_id)
    os.makedirs(tdir, exist_ok=True)
    meta = {
        'task_id': task_id,
        'status': 'running',
        'assistant': 'claude',
        'prompt': 'Build feature',
        'created_at': time.time() - 60,
        **fields,
    }
    with open(os.path.join(tdir, 'task.json'), 'w', encoding='utf-8') as f:
        json.dump(meta, f)
    return tdir, meta


class TaskInterventionsUnitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='kc-interventions-')
        self.tasks_dir = os.path.join(self.tmp.name, 'tasks')
        os.makedirs(self.tasks_dir, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_actor_resolution_distinguishes_hypervisor_vs_user_vs_orchestrator(self):
        # Human OAuth session -> user
        self.assertEqual(
            ti.resolve_http_actor({'X-Auth-Request-Email': 'dev@example.com'}),
            'user',
        )
        # Signed Hypervisor runner context -> hypervisor
        ctx = approval_auth.issue_context('thr-123')
        self.assertEqual(
            ti.resolve_http_actor({'Authorization': 'Bearer tok', 'X-KC-Runner-Context': ctx}),
            'hypervisor',
        )
        # Bearer + Hypervisor thread header -> hypervisor
        self.assertEqual(
            ti.resolve_http_actor({'Authorization': 'Bearer tok', 'X-KC-Hypervisor-Thread': 'thr-123'}),
            'hypervisor',
        )
        # Board worker header -> board
        self.assertEqual(
            ti.resolve_http_actor({'Authorization': 'Bearer tok', 'X-KC-Board-Worker': 'run-1'}),
            'board',
        )
        # Bearer + explicit internal actor -> orchestrator / webhook / cron
        self.assertEqual(
            ti.resolve_http_actor({'Authorization': 'Bearer tok', 'X-KC-Actor': 'orchestrator'}),
            'orchestrator',
        )
        # Unauthenticated / non-Bearer X-KC-Actor cannot spoof
        self.assertEqual(
            ti.resolve_http_actor({'X-KC-Actor': 'orchestrator'}),
            'user',
        )

    def test_classify_followup_detects_permission_approval_and_answers_prompt(self):
        waiting_meta = {
            'status': 'waiting-for-input',
            'waiting_reason': 'question',
            'pending_prompt': {
                'kind': 'choice',
                'question': 'Allow edit to foo.ts?',
                'options': [{'index': 1, 'label': 'Yes'}, {'index': 2, 'label': 'No'}],
            },
        }
        kind, ans = ti.classify_followup(waiting_meta, '1', submit=True)
        self.assertEqual(kind, 'approval')
        self.assertEqual(ans, 'Allow edit to foo.ts?')

        # Regular steering message while waiting is a followup still linked to the question.
        kind2, ans2 = ti.classify_followup(waiting_meta, 'Use a helper instead of editing foo.ts', submit=True)
        self.assertEqual(kind2, 'followup')
        self.assertEqual(ans2, 'Allow edit to foo.ts?')

        # Trust dialog approval
        trust_meta = {'status': 'waiting-for-input', 'waiting_reason': 'trust_dialog'}
        kind3, ans3 = ti.classify_followup(trust_meta, 'y', submit=True)
        self.assertEqual(kind3, 'approval')
        self.assertIn('trust', ans3.lower())

        # Keys: Escape/Ctrl-C -> interrupt; Shift-Tab -> key
        self.assertEqual(ti.classify_key('escape'), 'interrupt')
        self.assertEqual(ti.classify_key('ctrl-c'), 'interrupt')
        self.assertEqual(ti.classify_key('shift-tab'), 'key')

    def test_append_only_events_labels_mhir_and_prometheus_metrics(self):
        now = time.time()
        # Build 1: finished, 2 interventions, both labelled (1 avoidable, 1 not)
        d1, _ = _write_meta(self.tasks_dir, 'b1', status='completed', finished_at=now - 100)
        e1 = ti.record_event(d1, 'approval', actor='user', detail={'prompt': '1'}, answers_prompt='Allow bash?', now=now - 200)
        e2 = ti.record_event(d1, 'followup', actor='hypervisor', detail={'prompt': 'check tests'}, now=now - 150)
        ev1_upd, sum1, err1, code1 = ti.label_event(d1, e1['id'], avoidable='yes', harness_gap='missing tool/permission')
        self.assertIsNone(err1)
        self.assertEqual(code1, 200)
        self.assertEqual(ev1_upd['avoidable'], 'yes')
        self.assertEqual(ev1_upd['harness_gap'], 'missing tool/permission')
        _, _, err2, _ = ti.label_event(d1, e2['id'], avoidable='no', harness_gap='preference')
        self.assertIsNone(err2)
        self.assertEqual(sum1['avoidable_count'], 1)

        # Invalid label rejected with 400
        _, _, bad_err, bad_code = ti.label_event(d1, e1['id'], avoidable='maybe')
        self.assertEqual(bad_code, 400)
        self.assertIn('avoidable', bad_err)

        # Build 2: finished, 1 intervention, UNLABELLED -> must NOT enter M-HIR denominator!
        d2, _ = _write_meta(self.tasks_dir, 'b2', status='completed', finished_at=now - 50)
        ti.record_event(d2, 'interrupt', actor='user', detail={'key': 'escape'}, now=now - 80)

        # Build 3: finished, 1 intervention, labelled avoidable='yes'
        d3, _ = _write_meta(self.tasks_dir, 'b3', status='completed', finished_at=now - 30)
        e3 = ti.record_event(d3, 'kill', actor='orchestrator', detail={'reason': 'timeout'}, now=now - 40)
        ti.label_event(d3, e3['id'], avoidable='yes', harness_gap='missing context')

        metas = []
        for tid in ('b1', 'b2', 'b3'):
            with open(os.path.join(self.tasks_dir, tid, 'task.json'), encoding='utf-8') as f:
                metas.append(json.load(f))

        m = ti.compute_metrics(metas, tasks_dir=self.tasks_dir, now=now)
        # 2 labelled finished Builds (b1 + b3), 2 avoidable interventions -> M-HIR = 1.0 (NOT 2/3!)
        self.assertEqual(m['mhir']['all']['labelled_builds'], 2)
        self.assertEqual(m['mhir']['all']['avoidable'], 2)
        self.assertEqual(m['mhir']['all']['rate'], 1.0)
        self.assertEqual(m['mhir']['all']['basis'], 'labelled_finished_builds_only')
        self.assertEqual(m['per_build']['count'], 3)
        self.assertEqual(m['per_build']['sum'], 4.0)

        # Prometheus exposition renders all expected #954 families cleanly.
        exp = prom.Exposition()
        ti.add_prometheus_metrics(exp, metas, tasks_dir=self.tasks_dir)
        text = exp.render()
        self.assertIn('kubecoder_task_interventions{actor="user",kind="approval"} 1', text)
        self.assertIn('kubecoder_task_interventions{actor="hypervisor",kind="followup"} 1', text)
        self.assertIn('kubecoder_task_interventions{actor="orchestrator",kind="kill"} 1', text)
        self.assertIn('# TYPE kubecoder_task_interventions_per_build summary', text)
        self.assertIn('kubecoder_task_interventions_per_build_count 3', text)
        self.assertIn('kubecoder_task_mhir{window="all"} 1', text)
        self.assertIn('kubecoder_task_mhir_labelled_builds{window="all"} 2', text)
        self.assertIn('kubecoder_task_interventions_avoidable{gap="missing context"} 1', text)

    def test_hypervisor_followup_stays_autonomous_while_user_followup_turns_assisted(self):
        base_report = {
            'claim': 'done',
            'requirements': [{'text': 'works', 'status': 'met', 'evidence': ['pytest']}],
            'checks': [{'cmd': 'pytest', 'exit_code': 0, 'timed_out': False}],
            'limitations': [],
        }
        trace_rows = [
            {'action': 'edit', 'ts_epoch': 100.0},
            {'action': 'run', 'ts_epoch': 110.0, 'summary': 'pytest', 'exit_code': 0, 'is_error': False, 'status': 'ok'},
        ]

        # Build with ONLY a hypervisor follow-up -> still autonomous_verified_success!
        d_hv, _ = _write_meta(self.tasks_dir, 'b-hv', status='completed', outcome_report=base_report)
        ti.record_event(d_hv, 'followup', actor='hypervisor', detail={'prompt': 'run pytest'})
        with open(os.path.join(d_hv, 'task.json'), encoding='utf-8') as f:
            m_hv = json.load(f)
        self.assertEqual(to.evaluate_outcome(m_hv, trace_rows)['label'], 'autonomous_verified_success')

        # Build with a user follow-up -> assisted_verified_success!
        d_usr, _ = _write_meta(self.tasks_dir, 'b-usr', status='completed', outcome_report=base_report)
        ti.record_event(d_usr, 'followup', actor='user', detail={'prompt': 'switch to sqlite'})
        with open(os.path.join(d_usr, 'task.json'), encoding='utf-8') as f:
            m_usr = json.load(f)
        self.assertEqual(to.evaluate_outcome(m_usr, trace_rows)['label'], 'assisted_verified_success')

    def test_a_continue_reads_differently_from_a_resume(self):
        # #957: Continue starts a NEW Build; Resume reopens the same one.
        cont = {'kind': 'resume', 'actor': 'user',
                'detail': {'from_status': 'terminated', 'continued_in': 't2'}}
        self.assertEqual(ti._describe_event(cont), ('Continued (user)', 'in a new build'))
        parked = {'kind': 'resume', 'actor': 'user',
                  'detail': {'from_status': 'parked', 'parked_reason': 'idle'}}
        self.assertEqual(ti._describe_event(parked), ('Resumed (user) from parked', 'idle'))

    def test_timeline_and_orchestrator_kill_record_interventions(self):
        d1, meta = _write_meta(self.tasks_dir, 'b-tl', status='running')
        ti.record_event(d1, 'approval', actor='user', detail={'prompt': '1'}, answers_prompt='Allow edit?', now=time.time() - 30)

        with mock.patch.object(orch, 'TASKS_DIR', self.tasks_dir), \
             mock.patch.object(orch.subprocess, 'run', return_value=mock.Mock(returncode=0, stdout='')):
            orch._tool_kill_agent({'task_id': 'b-tl'})

        events = ti.load_events(d1)
        self.assertEqual([(e['kind'], e['actor']) for e in events], [('approval', 'user'), ('kill', 'orchestrator')])

        card = {'state': 'done', 'outcome': None, 'finished_at': None}
        tl = tt.task_timeline(meta, card, [], d1, server._mc_entry, server._mc_primary_arg)
        int_entries = [e for e in tl if e.get('kind') == 'intervention']
        self.assertEqual(len(int_entries), 2)
        self.assertEqual(int_entries[0]['actor'], 'user')
        self.assertEqual(int_entries[1]['actor'], 'orchestrator')


if __name__ == '__main__':
    unittest.main()
