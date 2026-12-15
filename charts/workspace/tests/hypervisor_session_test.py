"""Unit tests for charts/workspace/hypervisor_session.py.

Covers the canonical-event normalization that the whole Hypervisor redesign
rests on — the Claude stream-json adapter and the fallback adapter — plus the
session's event append/read and turn bookkeeping. No live CLI is spawned.

Run with:    python3 -m unittest tests.hypervisor_session_test
(from charts/workspace/)
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import hypervisor_session as hs  # noqa: E402
import hypervisor_ports  # noqa: E402
import wait_guard  # noqa: E402
from envassert import assert_env_lacks  # noqa: E402


class ClaudeAdapterParseTest(unittest.TestCase):
    def setUp(self):
        self.a = hs.ClaudeAdapter()
        self.ctx = {'workdir': '/home/dev', 'preamble': 'PRE'}

    def test_init_captures_session_id_and_emits_nothing(self):
        line = json.dumps({'type': 'system', 'subtype': 'init',
                           'session_id': 'sess-123'})
        out = self.a.parse(self.ctx, line)
        self.assertEqual(out, [])
        self.assertEqual(self.ctx['claude_session_id'], 'sess-123')

    def test_assistant_text_becomes_message(self):
        line = json.dumps({'type': 'assistant', 'message': {'content': [
            {'type': 'text', 'text': 'Everything is healthy.'}]}})
        out = self.a.parse(self.ctx, line)
        self.assertEqual(out, [{'role': 'assistant', 'type': 'message',
                                'text': 'Everything is healthy.'}])

    def test_tool_use_becomes_tool_call(self):
        line = json.dumps({'type': 'assistant', 'message': {'content': [
            {'type': 'tool_use', 'id': 't1', 'name': 'Bash',
             'input': {'command': 'ps aux'}}]}})
        out = self.a.parse(self.ctx, line)
        self.assertEqual(out[0]['type'], 'tool_call')
        self.assertEqual(out[0]['tool']['name'], 'Bash')
        self.assertEqual(out[0]['tool_id'], 't1')

    def test_tool_result_becomes_tool_result(self):
        line = json.dumps({'type': 'user', 'message': {'content': [
            {'type': 'tool_result', 'tool_use_id': 't1',
             'content': [{'type': 'text', 'text': 'ok'}], 'is_error': False}]}})
        out = self.a.parse(self.ctx, line)
        self.assertEqual(out[0]['type'], 'tool_result')
        self.assertEqual(out[0]['tool_use_id'], 't1')
        self.assertIn('ok', out[0]['text'])

    def test_result_error_subtype_emits_error(self):
        line = json.dumps({'type': 'result', 'subtype': 'error_max_turns',
                           'session_id': 'sess-9'})
        out = self.a.parse(self.ctx, line)
        self.assertEqual(out[0]['type'], 'error')
        self.assertEqual(self.ctx['claude_session_id'], 'sess-9')

    def test_auth_failure_result_swaps_in_connect_message(self):
        # A credential failure surfaces the friendly connect prompt, not the raw
        # provider error (#494).
        line = json.dumps({'type': 'result', 'subtype': 'error',
                           'result': 'API Error: 401 {"error":{"type":"authentication_error"}}'})
        out = self.a.parse(self.ctx, line)
        self.assertEqual(out[0]['type'], 'error')
        self.assertEqual(out[0]['text'], hs.CLAUDE_AUTH_NEEDED_MSG)

    def test_invalid_api_key_result_swaps_in_connect_message(self):
        line = json.dumps({'type': 'result', 'subtype': 'error',
                           'result': 'Invalid API key · Please run /login'})
        out = self.a.parse(self.ctx, line)
        self.assertEqual(out[0]['text'], hs.CLAUDE_AUTH_NEEDED_MSG)

    def test_non_auth_result_error_passes_through(self):
        # Unrelated failures must NOT be swallowed by the auth remap.
        line = json.dumps({'type': 'result', 'subtype': 'error',
                           'result': 'Tool execution failed: file not found'})
        out = self.a.parse(self.ctx, line)
        self.assertEqual(out[0]['text'], 'Tool execution failed: file not found')

    def test_garbage_line_is_ignored(self):
        self.assertEqual(self.a.parse(self.ctx, 'not json at all'), [])

    def test_build_resumes_when_session_id_present(self):
        self.ctx['claude_session_id'] = 'sess-abc'
        spec = self.a.build(self.ctx, 'hello', first=False)
        self.assertIn('--resume', spec['argv'])
        self.assertIn('sess-abc', spec['argv'])
        # No preamble injection once resuming.
        self.assertNotIn('--append-system-prompt', spec['argv'])

    def test_build_first_turn_appends_preamble(self):
        spec = self.a.build(self.ctx, 'hello', first=True)
        self.assertIn('--append-system-prompt', spec['argv'])
        self.assertIn('--permission-mode', spec['argv'])
        self.assertIn('bypassPermissions', spec['argv'])

    def test_build_uses_minimal_strict_mcp_config(self):
        spec = self.a.build(self.ctx, 'hello', first=True)
        self.assertIn('--mcp-config', spec['argv'])
        self.assertIn('--strict-mcp-config', spec['argv'])
        cfg = json.loads(spec['argv'][spec['argv'].index('--mcp-config') + 1])
        self.assertEqual(set(cfg['mcpServers']), {'dashboard', 'memory'})

    def test_build_forces_home_and_drops_api_key(self):
        spec = self.a.build(self.ctx, 'hello', first=True)
        self.assertEqual(spec['env']['HOME'], hs.WORKSPACE_HOME)
        assert_env_lacks(self, spec['env'], 'ANTHROPIC_API_KEY')

    def test_build_passes_selected_model(self):
        self.ctx['model'] = 'opus'
        spec = self.a.build(self.ctx, 'hello', first=True)
        self.assertIn('--model', spec['argv'])
        self.assertEqual(spec['argv'][spec['argv'].index('--model') + 1], 'opus')

    def test_build_omits_model_flag_for_default_and_empty(self):
        for m in ('default', '', '   '):
            self.ctx['model'] = m
            spec = self.a.build(self.ctx, 'hello', first=True)
            self.assertNotIn('--model', spec['argv'], m)

    def test_build_model_carries_across_resume(self):
        self.ctx['claude_session_id'] = 'sess-abc'
        self.ctx['model'] = 'sonnet'
        spec = self.a.build(self.ctx, 'hello', first=False)
        self.assertIn('--resume', spec['argv'])
        self.assertIn('--model', spec['argv'])
        self.assertIn('sonnet', spec['argv'])


class BgWatcherNoticeTest(unittest.TestCase):
    """Background watchers die at the per-turn CLI process boundary (#378):
    arms are tracked during the turn, promoted to lost_bg_watchers at turn
    end, and surfaced as a truthful system-prompt notice on the next turn."""

    def setUp(self):
        self.a = hs.ClaudeAdapter()
        self.ctx = {'workdir': '/home/dev', 'preamble': 'PRE'}

    @staticmethod
    def _tool_line(name, tool_input):
        return json.dumps({'type': 'assistant', 'message': {'content': [
            {'type': 'tool_use', 'id': 't1', 'name': name,
             'input': tool_input}]}})

    def test_background_bash_is_tracked(self):
        self.a.parse(self.ctx, self._tool_line(
            'Bash', {'command': 'until done; do sleep 30; done',
                     'run_in_background': True,
                     'description': 'poll for PR'}))
        self.assertEqual(self.ctx['_turn_bg_watchers'],
                         ['Bash background command: poll for PR'])

    def test_monitor_is_tracked(self):
        self.a.parse(self.ctx, self._tool_line('Monitor', {}))
        self.assertEqual(self.ctx['_turn_bg_watchers'], ['Monitor'])

    def test_background_agent_is_tracked(self):
        # The Agent tool backgrounds BY DEFAULT (#780) — a call that omits
        # run_in_background entirely is exactly the shape that died in the
        # wild, so the absent key must count as background.
        self.a.parse(self.ctx, self._tool_line(
            'Agent', {'description': 'Fix bot AI stage awareness',
                      'subagent_type': 'general-purpose',
                      'isolation': 'worktree'}))
        self.assertEqual(self.ctx['_turn_bg_watchers'],
                         ['Background subagent: Fix bot AI stage awareness'])

    def test_legacy_task_tool_name_is_tracked_too(self):
        self.a.parse(self.ctx, self._tool_line(
            'Task', {'description': 'review diff', 'run_in_background': True}))
        self.assertEqual(self.ctx['_turn_bg_watchers'],
                         ['Background subagent: review diff'])

    def test_foreground_agent_is_not_tracked(self):
        # Explicit run_in_background:false means the turn waits for the
        # subagent — nothing crosses the boundary, nothing to mourn.
        self.a.parse(self.ctx, self._tool_line(
            'Agent', {'description': 'quick search',
                      'run_in_background': False}))
        self.assertNotIn('_turn_bg_watchers', self.ctx)

    def test_foreground_bash_is_not_tracked(self):
        self.a.parse(self.ctx, self._tool_line('Bash', {'command': 'ls'}))
        self.a.parse(self.ctx, self._tool_line(
            'Bash', {'command': 'ls', 'run_in_background': False}))
        self.assertNotIn('_turn_bg_watchers', self.ctx)

    def test_finalize_promotes_armed_watchers_to_lost(self):
        self.ctx['_turn_bg_watchers'] = ['Bash background command: poll']
        out = self.a.finalize(self.ctx, 0)
        self.assertEqual(out, [])  # no transcript noise
        self.assertNotIn('_turn_bg_watchers', self.ctx)
        self.assertEqual(self.ctx['lost_bg_watchers'],
                         ['Bash background command: poll'])

    def test_finalize_accumulates_across_unnoticed_turns(self):
        self.ctx['lost_bg_watchers'] = ['Monitor']
        self.ctx['_turn_bg_watchers'] = ['Bash background command: poll']
        self.a.finalize(self.ctx, 0)
        self.assertEqual(self.ctx['lost_bg_watchers'],
                         ['Monitor', 'Bash background command: poll'])

    def test_build_resume_injects_notice_once(self):
        self.ctx['claude_session_id'] = 'sess-abc'
        self.ctx['lost_bg_watchers'] = ['Bash background command: poll for PR']
        spec = self.a.build(self.ctx, 'any update?', first=False)
        self.assertIn('--append-system-prompt', spec['argv'])
        note = spec['argv'][spec['argv'].index('--append-system-prompt') + 1]
        self.assertIn('did NOT survive', note)
        self.assertIn('poll for PR', note)
        self.assertIn('create_task', note)
        # Consumed: the next build carries no notice.
        self.assertNotIn('lost_bg_watchers', self.ctx)
        spec2 = self.a.build(self.ctx, 'thanks', first=False)
        self.assertNotIn('--append-system-prompt', spec2['argv'])

    def test_build_clears_stale_same_turn_tracking(self):
        # A user-stopped turn skips finalize; its arms were genuinely killed
        # and must not leak into the next turn's tracking.
        self.ctx['claude_session_id'] = 'sess-abc'
        self.ctx['_turn_bg_watchers'] = ['Monitor']
        spec = self.a.build(self.ctx, 'hello', first=False)
        self.assertNotIn('_turn_bg_watchers', self.ctx)
        self.assertNotIn('--append-system-prompt', spec['argv'])

    def test_first_turn_notice_joins_preamble(self):
        # Degenerate but safe: no session id yet + lost watchers → one
        # --append-system-prompt carrying preamble AND notice.
        self.ctx['lost_bg_watchers'] = ['Monitor']
        spec = self.a.build(self.ctx, 'hello', first=True)
        note = spec['argv'][spec['argv'].index('--append-system-prompt') + 1]
        self.assertIn('PRE', note)
        self.assertIn('did NOT survive', note)

    def test_notice_caps_listing(self):
        lost = [f'Bash background command: watch {i}' for i in range(8)]
        note = hs._lost_watcher_note(lost)
        self.assertIn('watch 4', note)
        self.assertNotIn('watch 5', note)
        self.assertIn('+3 more', note)

    def test_describe_truncates_long_commands(self):
        desc = hs._describe_bg_watcher('Bash', {'command': 'x' * 300})
        self.assertLessEqual(len(desc), 160)
        self.assertIn('...', desc)


class ForegroundWaitNoticeTest(unittest.TestCase):
    """Blocking inside the turn is the third door (#747): nothing dies, so the
    #378 tracker never sees it, while the chat stays frozen and the turn
    timeout burns down. Detect the shape and correct it on the next turn."""

    def setUp(self):
        self.a = hs.ClaudeAdapter()
        self.ctx = {'workdir': '/home/dev', 'preamble': 'PRE'}

    @staticmethod
    def _tool_line(name, tool_input):
        return json.dumps({'type': 'assistant', 'message': {'content': [
            {'type': 'tool_use', 'id': 't1', 'name': name,
             'input': tool_input}]}})

    # ── what counts as a blocking wait ──────────────────────────────────

    def test_the_shapes_that_count(self):
        for cmd, expected in (
                ('gh run watch 123', 'gh run watch'),
                ('gh pr checks 744 --watch --interval 30', 'gh --watch'),
                ('kubectl wait --for=condition=ready pod/x', 'kubectl wait'),
                ('docker wait abc123', 'docker wait'),
                ('helm upgrade app ./chart --wait', '--wait flag'),
                ('for i in $(seq 1 18); do sleep 30; done', 'poll loop with sleep'),
                ('sleep 120', 'sleep 120s'),
        ):
            self.assertEqual(hs._foreground_wait_reason({'command': cmd}),
                             expected, cmd)

    def test_ordinary_commands_stay_quiet(self):
        # The detector is only useful if it is silent on normal work — a noisy
        # notice trains the agent to ignore it.
        for cmd in ('ls -la', 'git log --follow -- some/file.py',
                    'sleep 2', 'npm run build', 'pytest -q',
                    'gh pr view 744 --json state',
                    'grep -rn "wait" charts/'):
            self.assertEqual(hs._foreground_wait_reason({'command': cmd}), '',
                             cmd)

    def test_long_work_is_not_a_wait(self):
        # A generous timeout on a genuinely long COMMAND is not a blocking
        # wait. #747 proposed treating it as one; measured against a real
        # session it caught nothing the shapes above missed and fired on the
        # test suite itself, so it is deliberately not a signal.
        self.assertEqual(
            hs._foreground_wait_reason({'command': 'make python-tests',
                                        'timeout': 540000}), '')

    def test_background_calls_belong_to_the_other_tracker(self):
        # Same command shape, but run_in_background is #378's business; double
        # -reporting it would give the agent two contradictory notices.
        self.assertEqual(
            hs._foreground_wait_reason({'command': 'sleep 300',
                                        'run_in_background': True}), '')

    # ── tracking / promotion / delivery ─────────────────────────────────

    def test_a_blocking_wait_is_tracked(self):
        self.a.parse(self.ctx, self._tool_line(
            'Bash', {'command': 'gh pr checks 744 --watch',
                     'description': 'wait for CI'}))
        self.assertEqual(self.ctx['_turn_fg_waits'],
                         ['gh --watch: wait for CI'])

    def test_a_normal_bash_call_is_not_tracked(self):
        self.a.parse(self.ctx, self._tool_line('Bash', {'command': 'ls'}))
        self.assertNotIn('_turn_fg_waits', self.ctx)

    def test_finalize_promotes_waits(self):
        self.ctx['_turn_fg_waits'] = ['gh --watch: wait for CI']
        out = self.a.finalize(self.ctx, 0)
        self.assertEqual(out, [])  # no transcript noise
        self.assertNotIn('_turn_fg_waits', self.ctx)
        self.assertEqual(self.ctx['fg_waits'], ['gh --watch: wait for CI'])

    def test_an_interrupted_wait_is_promoted_not_dropped(self):
        # A stopped turn skips finalize. For a killed background watcher that
        # means no notice is owed — but a foreground wait the user had to
        # interrupt is the single most corrective case there is, so build()
        # must promote it rather than clear it as stale tracking.
        self.ctx['claude_session_id'] = 'sess-abc'
        self.ctx['_turn_fg_waits'] = ['poll loop with sleep: waiting on CI']
        spec = self.a.build(self.ctx, 'stop doing that', first=False)
        self.assertNotIn('_turn_fg_waits', self.ctx)
        note = spec['argv'][spec['argv'].index('--append-system-prompt') + 1]
        self.assertIn('BLOCKING', note)
        self.assertIn('waiting on CI', note)

    def test_build_injects_notice_once(self):
        self.ctx['claude_session_id'] = 'sess-abc'
        self.ctx['fg_waits'] = ['gh --watch: wait for CI']
        spec = self.a.build(self.ctx, 'any update?', first=False)
        note = spec['argv'][spec['argv'].index('--append-system-prompt') + 1]
        self.assertIn('BLOCKING', note)
        self.assertIn('wait for CI', note)
        self.assertIn('`watch`', note)
        # Consumed: the next build carries no notice.
        self.assertNotIn('fg_waits', self.ctx)
        spec2 = self.a.build(self.ctx, 'thanks', first=False)
        self.assertNotIn('--append-system-prompt', spec2['argv'])

    def test_notice_caps_listing(self):
        note = hs._fg_wait_note([f'sleep {i}s: w{i}' for i in range(8)])
        self.assertIn('w4', note)
        self.assertNotIn('w5', note)
        self.assertIn('+3 more', note)

    def test_both_notices_can_ride_the_same_turn(self):
        self.ctx['claude_session_id'] = 'sess-abc'
        self.ctx['lost_bg_watchers'] = ['Monitor']
        self.ctx['fg_waits'] = ['gh --watch: wait for CI']
        spec = self.a.build(self.ctx, 'hi', first=False)
        note = spec['argv'][spec['argv'].index('--append-system-prompt') + 1]
        self.assertIn('did NOT survive', note)
        self.assertIn('BLOCKING', note)


class WaitGuardHookTest(unittest.TestCase):
    """The PreToolUse hook is the part that actually PREVENTS #747 — the
    notice only reports after the chat has already been frozen. Exercised as a
    real subprocess over the documented stdin/stdout contract, because that is
    how the CLI invokes it; importing the function would not prove the hook
    wiring works."""

    GUARD = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), 'wait_guard.py')

    def _run(self, payload):
        p = subprocess.run([sys.executable, self.GUARD],
                           input=json.dumps(payload), capture_output=True,
                           text=True, timeout=30)
        return p.returncode, p.stdout.strip()

    def test_a_blocking_wait_is_denied(self):
        rc, out = self._run({'tool_name': 'Bash', 'tool_input': {
            'command': 'gh pr checks 744 --watch'}})
        self.assertEqual(rc, 0)
        d = json.loads(out)['hookSpecificOutput']
        self.assertEqual(d['hookEventName'], 'PreToolUse')
        self.assertEqual(d['permissionDecision'], 'deny')
        # The refusal must name the alternative, or the agent just finds the
        # next workaround — which is exactly how #747 happened.
        self.assertIn('`watch`', d['permissionDecisionReason'])
        self.assertIn('one-shot', d['permissionDecisionReason'])

    def test_a_poll_loop_is_denied(self):
        rc, out = self._run({'tool_name': 'Bash', 'tool_input': {
            'command': 'for i in $(seq 1 18); do sleep 30; gh pr view 1; done'}})
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)['hookSpecificOutput'][
            'permissionDecision'], 'deny')

    def test_ordinary_commands_are_allowed_silently(self):
        for cmd in ('git status', 'make python-tests', 'sleep 2',
                    'git log --follow -- x.py', 'gh pr checks 744'):
            rc, out = self._run({'tool_name': 'Bash',
                                 'tool_input': {'command': cmd}})
            self.assertEqual((rc, out), (0, ''), cmd)

    def test_a_background_subagent_is_denied(self):
        # The exact shape that died in the wild (#780): run_in_background
        # omitted (the tool's default is background), worktree fan-out.
        rc, out = self._run({'tool_name': 'Agent', 'tool_input': {
            'description': 'Fix bot AI stage awareness',
            'prompt': 'Work issue #15 …', 'subagent_type': 'general-purpose',
            'isolation': 'worktree'}})
        self.assertEqual(rc, 0)
        d = json.loads(out)['hookSpecificOutput']
        self.assertEqual(d['permissionDecision'], 'deny')
        # The refusal must name BOTH alternatives — the same-turn foreground
        # form and the cross-turn create_task+watch form — or the agent just
        # finds the next way to lose the work.
        self.assertIn('run_in_background: false', d['permissionDecisionReason'])
        self.assertIn('create_task', d['permissionDecisionReason'])
        self.assertIn('`watch`', d['permissionDecisionReason'])

    def test_legacy_task_tool_name_is_denied_too(self):
        rc, out = self._run({'tool_name': 'Task', 'tool_input': {
            'description': 'review diff', 'run_in_background': True}})
        self.assertEqual(json.loads(out)['hookSpecificOutput'][
            'permissionDecision'], 'deny')

    def test_a_foreground_subagent_is_allowed(self):
        rc, out = self._run({'tool_name': 'Agent', 'tool_input': {
            'description': 'quick search', 'prompt': 'find X',
            'run_in_background': False}})
        self.assertEqual((rc, out), (0, ''))

    def test_monitor_is_denied(self):
        rc, out = self._run({'tool_name': 'Monitor', 'tool_input': {
            'condition': 'CI goes green'}})
        d = json.loads(out)['hookSpecificOutput']
        self.assertEqual(d['permissionDecision'], 'deny')
        self.assertIn('`watch`', d['permissionDecisionReason'])

    def test_other_tools_are_not_inspected(self):
        rc, out = self._run({'tool_name': 'Read',
                             'tool_input': {'file_path': '/etc/hosts'}})
        self.assertEqual((rc, out), (0, ''))

    def test_the_guard_fails_open(self):
        # A guard that crashes CLOSED would take down every chat command —
        # far worse than the wait it prevents. Every bad input allows.
        for bad in ('not json', '', '[]', 'null', '{"tool_name": 42}'):
            p = subprocess.run([sys.executable, self.GUARD], input=bad,
                               capture_output=True, text=True, timeout=30)
            self.assertEqual((p.returncode, p.stdout.strip()), (0, ''),
                             repr(bad))

    def test_the_hook_is_registered_on_hypervisor_turns_only(self):
        settings = json.loads(hs._HYPERVISOR_SETTINGS)
        entry = settings['hooks']['PreToolUse'][0]
        self.assertEqual(entry['matcher'], 'Bash|Agent|Task|Monitor')
        self.assertIn('wait_guard.py', entry['hooks'][0]['command'])
        # Delivered on the chat adapter's argv, not written to the shared
        # ~/.claude/settings.json — a Build task runs in tmux and survives
        # turns, so blocking its waits would be wrong.
        ctx = {'workdir': '/home/dev', 'preamble': 'PRE',
               'claude_session_id': 'sess-abc'}
        argv = hs.ClaudeAdapter().build(ctx, 'hi', first=False)['argv']
        self.assertIn('--settings', argv)
        self.assertEqual(argv[argv.index('--settings') + 1],
                         hs._HYPERVISOR_SETTINGS)

    def test_the_guard_ships_where_the_hook_looks_for_it(self):
        # The hook command is an absolute /tmp/browser path, which start.sh
        # seeds from /opt/browser-src, which the Dockerfile fills with
        # charts/workspace/*.py. So the guard must be a TOP-LEVEL module here
        # (a package subdir would not be copied) and keep this basename.
        entry = json.loads(hs._HYPERVISOR_SETTINGS)['hooks']['PreToolUse'][0]
        cmd = entry['hooks'][0]['command']
        self.assertEqual(cmd, 'python3 /tmp/browser/wait_guard.py')
        self.assertTrue(os.path.isfile(self.GUARD), self.GUARD)
        self.assertEqual(os.path.basename(cmd.split()[-1]),
                         os.path.basename(self.GUARD))

    def test_detection_has_one_definition(self):
        # The guard and the notice must never disagree about what counts.
        self.assertIs(hs._foreground_wait_reason,
                      wait_guard.foreground_wait_reason)
        self.assertIs(hs._background_agent_reason,
                      wait_guard.background_agent_reason)


class ForegroundWaitPreambleTest(unittest.TestCase):
    """The prohibition has to exist in the prompt, not just in the detector:
    the notice only fires after the damage, the preamble is what prevents it."""

    def test_both_preambles_forbid_in_turn_blocking(self):
        import server
        for name, text in (('HYPERVISOR_PREAMBLE', server.HYPERVISOR_PREAMBLE),
                           ('CTO_PREAMBLE', server.CTO_PREAMBLE)):
            self.assertIn('NEVER wait by blocking inside your turn', text, name)
            self.assertIn('--watch', text, name)
            self.assertIn('sleep', text, name)

    def test_both_preambles_name_the_agent_tool_default(self):
        # #780: the preambles warned only about Bash/Monitor, so the agent
        # correctly concluded the Agent tool was a different thing and lost
        # four subagents to the boundary. The warning must name the tool AND
        # its background-by-default behaviour.
        import server
        for name, text in (('HYPERVISOR_PREAMBLE', server.HYPERVISOR_PREAMBLE),
                           ('CTO_PREAMBLE', server.CTO_PREAMBLE)):
            self.assertIn('Agent-tool subagents', text, name)
            self.assertIn('BY DEFAULT', text, name)
            self.assertIn('run_in_background:false', text, name)

    def test_run_in_background_is_not_a_licence_to_wait(self):
        # The old wording ("Only use run_in_background for work you will
        # collect within the same turn") read as permission for exactly the
        # foreground wait this issue is about.
        import server
        self.assertNotIn(
            'Only use run_in_background for work you will collect within the '
            'same turn', server.HYPERVISOR_PREAMBLE)
        self.assertIn('never as a way to wait', server.HYPERVISOR_PREAMBLE)


def _wf_result_text(run_dir, run_id='wf_ab12cd34-e56'):
    return (f'Workflow launched in background. Task ID: w1a2b3c4d\n'
            f'Summary: Deep research harness.\n'
            f'Transcript dir: {run_dir}\n'
            f'Script file: {run_dir}/script.js\n'
            f'Run ID: {run_id}\n'
            f'You will be notified when it completes.')


def _write_journal(run_dir, started, results):
    os.makedirs(run_dir, exist_ok=True)
    with open(os.path.join(run_dir, 'journal.jsonl'), 'w') as f:
        for i in range(started):
            f.write(json.dumps({'type': 'started', 'agentId': f'a{i}'}) + '\n')
        for i in range(results):
            f.write(json.dumps({'type': 'result', 'agentId': f'a{i}',
                                'result': {}}) + '\n')


class WorkflowLossTest(unittest.TestCase):
    """Background Workflow runs die when the turn's CLI process does (#462):
    launches are tracked from the turn's own event stream, an interrupted run
    (journal shows agents started > results) is reported to the user in the
    chat at finalize, and the next turn's system prompt tells the agent how to
    resume the run instead of silently re-running it."""

    def setUp(self):
        self.a = hs.ClaudeAdapter()
        self.ctx = {'workdir': '/home/dev', 'preamble': 'PRE',
                    'claude_session_id': 'sess-abc'}
        self.tmp = tempfile.mkdtemp()
        self.run_dir = os.path.join(self.tmp, 'wf_ab12cd34-e56')

    def _launch(self, run_id='wf_ab12cd34-e56'):
        self.a.parse(self.ctx, json.dumps(
            {'type': 'assistant', 'message': {'content': [
                {'type': 'tool_use', 'id': 'tw1', 'name': 'Workflow',
                 'input': {'name': 'deep-research', 'args': 'q'}}]}}))
        self.a.parse(self.ctx, json.dumps(
            {'type': 'user', 'message': {'content': [
                {'type': 'tool_result', 'tool_use_id': 'tw1',
                 'content': [{'type': 'text',
                              'text': _wf_result_text(self.run_dir, run_id)}],
                 'is_error': False}]}}))

    def test_launch_is_tracked_with_run_details(self):
        self._launch()
        runs = self.ctx['_turn_workflows']
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]['run_id'], 'wf_ab12cd34-e56')
        self.assertEqual(runs[0]['name'], 'deep-research')
        self.assertEqual(runs[0]['transcript_dir'], self.run_dir)
        self.assertEqual(runs[0]['script_path'], self.run_dir + '/script.js')

    def test_failed_launch_is_not_tracked(self):
        self.a.parse(self.ctx, json.dumps(
            {'type': 'assistant', 'message': {'content': [
                {'type': 'tool_use', 'id': 'tw1', 'name': 'Workflow',
                 'input': {'script': 'export const meta = {}'}}]}}))
        self.a.parse(self.ctx, json.dumps(
            {'type': 'user', 'message': {'content': [
                {'type': 'tool_result', 'tool_use_id': 'tw1',
                 'content': [{'type': 'text', 'text': 'syntax error'}],
                 'is_error': True}]}}))
        self.assertNotIn('_turn_workflows', self.ctx)

    def test_non_workflow_tools_are_not_tracked(self):
        self.a.parse(self.ctx, json.dumps(
            {'type': 'assistant', 'message': {'content': [
                {'type': 'tool_use', 'id': 't1', 'name': 'Bash',
                 'input': {'command': 'ls'}}]}}))
        self.assertNotIn('_turn_wf_calls', self.ctx)

    def test_finalize_flags_interrupted_run(self):
        self._launch()
        _write_journal(self.run_dir, started=22, results=20)
        out = self.a.finalize(self.ctx, 0)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]['role'], 'system')
        self.assertIn('wf_ab12cd34-e56', out[0]['text'])
        self.assertIn('20 of 22', out[0]['text'])
        self.assertIn('journal.jsonl', out[0]['text'])
        lost = self.ctx['lost_workflows']
        self.assertEqual(lost[0]['agents_started'], 22)
        self.assertEqual(lost[0]['agents_done'], 20)
        self.assertNotIn('_turn_workflows', self.ctx)
        self.assertNotIn('_turn_wf_calls', self.ctx)

    def test_finalize_ignores_completed_run(self):
        self._launch()
        _write_journal(self.run_dir, started=8, results=8)
        out = self.a.finalize(self.ctx, 0)
        self.assertEqual(out, [])
        self.assertNotIn('lost_workflows', self.ctx)

    def test_finalize_ignores_run_without_journal(self):
        self._launch()  # run dir never created — nothing assertable from disk
        self.assertEqual(self.a.finalize(self.ctx, 0), [])
        self.assertNotIn('lost_workflows', self.ctx)

    def test_finalize_keeps_rc_error_after_workflow_notice(self):
        self._launch()
        _write_journal(self.run_dir, started=3, results=1)
        out = self.a.finalize(self.ctx, -9)
        self.assertEqual([e['type'] for e in out], ['message', 'error'])

    def test_build_resume_injects_resume_note_once(self):
        self.ctx['lost_workflows'] = [
            {'name': 'deep-research', 'run_id': 'wf_ab12cd34-e56',
             'transcript_dir': self.run_dir,
             'script_path': self.run_dir + '/script.js',
             'agents_started': 22, 'agents_done': 20}]
        spec = self.a.build(self.ctx, 'is that still going?', first=False)
        note = spec['argv'][spec['argv'].index('--append-system-prompt') + 1]
        self.assertIn('wf_ab12cd34-e56', note)
        self.assertIn('resumeFromRunId', note)
        self.assertIn(self.run_dir + '/script.js', note)
        self.assertNotIn('lost_workflows', self.ctx)
        spec2 = self.a.build(self.ctx, 'thanks', first=False)
        self.assertNotIn('--append-system-prompt', spec2['argv'])

    def test_build_clears_stale_same_turn_tracking(self):
        # A user-stopped turn skips finalize; its runs were deliberately
        # killed and must not leak into the next turn's tracking.
        self.ctx['_turn_wf_calls'] = {'tw1': 'deep-research'}
        self.ctx['_turn_workflows'] = [{'run_id': 'wf_x'}]
        spec = self.a.build(self.ctx, 'hello', first=False)
        self.assertNotIn('_turn_wf_calls', self.ctx)
        self.assertNotIn('_turn_workflows', self.ctx)
        self.assertNotIn('--append-system-prompt', spec['argv'])

    def test_journal_counts_reader(self):
        _write_journal(self.run_dir, started=5, results=3)
        self.assertEqual(hs._workflow_journal_counts(self.run_dir), (5, 3))
        self.assertIsNone(hs._workflow_journal_counts(self.tmp + '/missing'))
        self.assertIsNone(hs._workflow_journal_counts(None))


class ReconcileStaleRunningTest(unittest.TestCase):
    """A server death mid-turn leaves thread.json stuck at status 'running'
    (the runner's finally never ran) — the chat shows the waiting spinner
    forever (#462). Startup repair flips it to idle, posts an interruption
    notice, and arms the agent-facing resume note for in-flight workflows."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig = hs.HYPERVISOR_DIR
        hs.HYPERVISOR_DIR = self.tmp

    def tearDown(self):
        hs.HYPERVISOR_DIR = self._orig

    def _stuck_thread(self, with_workflow=False, started=22, results=20):
        s = hs.HypervisorSession.create(
            assistant='claude', workdir='/home/dev', cli_cmd='claude',
            preamble='PRE', title='research chat')
        s._append([{'role': 'user', 'type': 'message', 'text': 'research X'}])
        if with_workflow:
            run_dir = os.path.join(self.tmp, 'runs', 'wf_ab12cd34-e56')
            _write_journal(run_dir, started=started, results=results)
            s._append([
                {'role': 'assistant', 'type': 'tool_call', 'tool_id': 'tw1',
                 'tool': {'name': 'Workflow', 'input': {'name': 'deep-research'}}},
                {'role': 'system', 'type': 'tool_result', 'tool_use_id': 'tw1',
                 'is_error': False, 'text': _wf_result_text(run_dir)},
                {'role': 'assistant', 'type': 'message',
                 'text': 'Running in the background — I will report back.'},
            ])
        meta = s.read_meta()
        meta['status'] = 'running'
        s._write_meta(meta)
        return s

    def test_repairs_stuck_thread_and_posts_notice(self):
        s = self._stuck_thread()
        repaired = hs.reconcile_stale_running_threads()
        self.assertEqual(repaired, [s.id])
        self.assertEqual(s.read_meta()['status'], 'idle')
        last = s.read_events()[-1]
        self.assertEqual(last['role'], 'system')
        self.assertIn('interrupted', last['text'])

    def test_flags_in_flight_workflow_with_resume_state(self):
        s = self._stuck_thread(with_workflow=True)
        hs.reconcile_stale_running_threads()
        texts = [e['text'] for e in s.read_events()
                 if e.get('role') == 'system' and e.get('type') == 'message']
        self.assertTrue(any('wf_ab12cd34-e56' in t and '20 of 22' in t
                            for t in texts))
        meta = s.read_meta()
        lost = meta['adapter']['lost_workflows']
        self.assertEqual(lost[0]['run_id'], 'wf_ab12cd34-e56')
        # No leaked turn-tracking keys in the persisted ctx.
        self.assertNotIn('_turn_wf_calls', meta['adapter'])
        self.assertNotIn('_turn_workflows', meta['adapter'])
        # The next turn's build surfaces the resume note.
        ctx = meta['adapter']
        ctx['claude_session_id'] = 'sess-abc'
        spec = hs.ClaudeAdapter().build(ctx, 'still going?', first=False)
        note = spec['argv'][spec['argv'].index('--append-system-prompt') + 1]
        self.assertIn('resumeFromRunId', note)

    def test_completed_workflow_is_not_flagged(self):
        s = self._stuck_thread(with_workflow=True, started=8, results=8)
        hs.reconcile_stale_running_threads()
        meta = s.read_meta()
        self.assertEqual(meta['status'], 'idle')
        self.assertNotIn('lost_workflows', meta['adapter'])

    def test_idle_threads_untouched(self):
        s = hs.HypervisorSession.create(
            assistant='claude', workdir='/home/dev', cli_cmd='claude',
            preamble='', title='idle chat')
        before = s.read_meta()
        self.assertEqual(hs.reconcile_stale_running_threads(), [])
        self.assertEqual(s.read_meta(), before)
        self.assertEqual(s.read_events(), [])

    def test_live_turn_is_not_repaired(self):
        s = self._stuck_thread()
        with hs._RUNLOCK:
            hs._RUNNING[s.id] = True
        try:
            self.assertEqual(hs.reconcile_stale_running_threads(), [])
            self.assertEqual(s.read_meta()['status'], 'running')
        finally:
            with hs._RUNLOCK:
                hs._RUNNING.pop(s.id, None)

    def test_repair_preserves_updated_at_ordering(self):
        s = self._stuck_thread()
        before = s.read_meta()['updated_at']
        hs.reconcile_stale_running_threads()
        self.assertEqual(s.read_meta()['updated_at'], before)


class IsTurnLiveTest(unittest.TestCase):
    """is_turn_live() must key busy-ness off the live in-process _RUNNING
    registry, never meta['status'] — the same stale-'running' state #462
    leaves behind forever, and which would otherwise pin any consumer
    (e.g. the Walkie-Talkie preview's busy flag, #474) on THINKING…
    indefinitely."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig = hs.HYPERVISOR_DIR
        hs.HYPERVISOR_DIR = self.tmp

    def tearDown(self):
        hs.HYPERVISOR_DIR = self._orig

    def test_false_when_status_stuck_running_but_not_actually_running(self):
        s = hs.HypervisorSession.create(
            assistant='claude', workdir='/home/dev', cli_cmd='claude')
        meta = s.read_meta()
        meta['status'] = 'running'
        s._write_meta(meta)
        # The OLD/naive signal really would say "running" — confirms this is
        # exercising the exact bug being guarded against.
        self.assertEqual(s.status(), 'running')
        self.assertFalse(hs.HypervisorSession.is_turn_live(s.id))

    def test_true_when_actually_running(self):
        s = hs.HypervisorSession.create(
            assistant='claude', workdir='/home/dev', cli_cmd='claude')
        with hs._RUNLOCK:
            hs._RUNNING[s.id] = True
        try:
            self.assertTrue(hs.HypervisorSession.is_turn_live(s.id))
        finally:
            with hs._RUNLOCK:
                hs._RUNNING.pop(s.id, None)

    def test_false_when_thread_does_not_exist(self):
        self.assertFalse(hs.HypervisorSession.is_turn_live('no-such-thread'))

    def test_false_when_idle(self):
        s = hs.HypervisorSession.create(
            assistant='claude', workdir='/home/dev', cli_cmd='claude')
        self.assertFalse(hs.HypervisorSession.is_turn_live(s.id))


class FallbackAdapterTest(unittest.TestCase):
    def test_strips_ansi_and_emits_message(self):
        a = hs.FallbackAdapter()
        out = a.finalize_buffered({}, 0, '\x1b[32mhello\x1b[0m world')
        self.assertEqual(out, [{'role': 'assistant', 'type': 'message',
                                'text': 'hello world'}])

    def test_nonzero_exit_no_output_is_error(self):
        a = hs.FallbackAdapter()
        out = a.finalize_buffered({'assistant': 'ante'}, 1, '')
        self.assertEqual(out[0]['type'], 'error')


class ProviderKeyOverlayTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig = hs._PROVIDER_KEYS_FILE
        hs._PROVIDER_KEYS_FILE = os.path.join(self.tmp, 'provider-keys.json')

    def tearDown(self):
        hs._PROVIDER_KEYS_FILE = self._orig

    def test_missing_file_is_empty_overlay(self):
        self.assertEqual(hs._provider_key_overlay(), {})

    def test_only_allowed_nonempty_keys_surface(self):
        with open(hs._PROVIDER_KEYS_FILE, 'w') as f:
            json.dump({'OPENROUTER_API_KEY': 'k1', 'DEEPSEEK_API_KEY': '  ',
                       'EVIL': 'nope'}, f)
        self.assertEqual(hs._provider_key_overlay(), {'OPENROUTER_API_KEY': 'k1'})

    def test_garbage_file_is_empty_overlay(self):
        with open(hs._PROVIDER_KEYS_FILE, 'w') as f:
            f.write('not json')
        self.assertEqual(hs._provider_key_overlay(), {})


class SessionEventsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig = hs.HYPERVISOR_DIR
        hs.HYPERVISOR_DIR = self.tmp

    def tearDown(self):
        hs.HYPERVISOR_DIR = self._orig

    def test_create_append_read_roundtrip(self):
        s = hs.HypervisorSession.create(
            assistant='claude', workdir='/home/dev', cli_cmd='claude',
            preamble='PRE', title='hi there')
        self.assertEqual(s.read_meta()['adapter_kind'], 'claude')
        s._append([{'role': 'user', 'type': 'message', 'text': 'one'}])
        s._append([{'role': 'assistant', 'type': 'message', 'text': 'two'}])
        evs = s.read_events()
        self.assertEqual([e['seq'] for e in evs], [1, 2])
        self.assertEqual(evs[1]['text'], 'two')
        # since-cursor returns only newer events.
        self.assertEqual(len(s.read_events(since_seq=1)), 1)

    def test_assistant_adapter_routing(self):
        cases = {'claude': 'claude', 'ante': 'ante', 'codex': 'codex',
                 'opencode-openrouter': 'opencode', 'opencode-deepseek': 'opencode',
                 'librefang': 'fallback', 'kc-harness': 'fallback'}
        for assistant, kind in cases.items():
            s = hs.HypervisorSession.create(
                assistant=assistant, workdir='/home/dev', cli_cmd=assistant,
                preamble='', title='x')
            self.assertEqual(s.read_meta()['adapter_kind'], kind, assistant)


class SetTitleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig = hs.HYPERVISOR_DIR
        hs.HYPERVISOR_DIR = self.tmp

    def tearDown(self):
        hs.HYPERVISOR_DIR = self._orig

    def _new(self, title='New chat'):
        return hs.HypervisorSession.create(
            assistant='claude', workdir='/home/dev', cli_cmd='claude',
            preamble='', title=title)

    def test_set_title_renames_and_marks_custom(self):
        s = self._new()
        summary = s.set_title('  My deploy chat  ')
        self.assertEqual(summary['title'], 'My deploy chat')  # trimmed
        m = s.read_meta()
        self.assertEqual(m['title'], 'My deploy chat')
        self.assertTrue(m['title_custom'])

    def test_set_title_caps_at_80_chars(self):
        s = self._new()
        s.set_title('x' * 200)
        self.assertEqual(len(s.read_meta()['title']), 80)

    def test_blank_title_falls_back_to_new_chat(self):
        s = self._new()
        self.assertEqual(s.set_title('   ')['title'], 'New chat')

    def test_set_title_on_missing_thread_returns_none(self):
        s = hs.HypervisorSession('nope-does-not-exist')
        self.assertIsNone(s.set_title('whatever'))

    def test_custom_title_survives_first_message_autotitle(self):
        # A manual rename before the first message must not be clobbered by the
        # first-user-message auto-title in send().
        s = self._new()
        s.set_title('Pinned name')
        # Simulate what send() does on the first turn without spawning a CLI.
        meta = s.read_meta()
        first = not s._has_assistant_turn()
        if (first and not meta.get('title_custom')
                and meta.get('title', 'New chat') in ('New chat', '')):
            meta['title'] = 'auto title from message'
        self.assertEqual(meta['title'], 'Pinned name')


class SetModelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig = hs.HYPERVISOR_DIR
        hs.HYPERVISOR_DIR = self.tmp

    def tearDown(self):
        hs.HYPERVISOR_DIR = self._orig

    def _new(self, model=''):
        return hs.HypervisorSession.create(
            assistant='claude', workdir='/home/dev', cli_cmd='claude',
            preamble='', title='hi', model=model)

    def test_create_stores_model_in_ctx_and_summary(self):
        s = self._new(model='opus')
        self.assertEqual(s.read_meta()['adapter']['model'], 'opus')
        self.assertEqual(s.summary()['model'], 'opus')

    def test_create_defaults_model_to_empty(self):
        s = self._new()
        self.assertEqual(s.read_meta()['adapter']['model'], '')
        self.assertEqual(s.summary()['model'], '')

    def test_set_model_updates_ctx_and_summary(self):
        s = self._new()
        summary = s.set_model('  sonnet  ')
        self.assertEqual(summary['model'], 'sonnet')  # trimmed
        self.assertEqual(s.read_meta()['adapter']['model'], 'sonnet')

    def test_set_model_does_not_bump_updated_at(self):
        s = self._new()
        before = s.read_meta()['updated_at']
        s.set_model('haiku')
        self.assertEqual(s.read_meta()['updated_at'], before)

    def test_set_model_on_missing_thread_returns_none(self):
        s = hs.HypervisorSession('nope-does-not-exist')
        self.assertIsNone(s.set_model('opus'))


class AnteAdapterTest(unittest.TestCase):
    def setUp(self):
        self.a = hs.AnteAdapter()

    def test_agentmessage_becomes_assistant_text(self):
        ctx = {'workdir': '/home/dev'}
        self.a._reset_turn(ctx)
        # SessionStart captures the resumable id, emits nothing.
        self.assertEqual(self.a.parse(ctx, json.dumps(
            {'event': {'SessionStart': {'session_id': 'ses_1'}}})), [])
        self.assertEqual(ctx['ante_session_id'], 'ses_1')
        # AgentMessage inner is the bare text string.
        out = self.a.parse(ctx, json.dumps({'event': {'AgentMessage': 'PONG'}}))
        self.assertEqual(out, [{'role': 'assistant', 'type': 'message', 'text': 'PONG'}])

    def test_noise_ignored_and_resume_flag(self):
        ctx = {'ante_session_id': 'ses_9', 'workdir': '/home/dev'}
        for noise in ('TurnStart', 'UsageUpdate', 'ExtensionRefreshed'):
            self.assertEqual(self.a.parse(ctx, json.dumps({'event': {noise: {}}})), [])
        spec = self.a.build(ctx, 'hi', first=False)
        self.assertIn('-r', spec['argv'])
        self.assertIn('ses_9', spec['argv'])
        self.assertIn('--output-format', spec['argv'])

    def test_raw_fallback_when_no_structured_events(self):
        ctx = {}
        self.a.build(ctx, 'hi', first=True)       # resets per-turn state
        self.a.parse(ctx, 'plain non-json line')  # accumulates raw
        out = self.a.finalize(ctx, 0)
        self.assertEqual(out, [{'role': 'assistant', 'type': 'message',
                                'text': 'plain non-json line'}])


class OpencodeAdapterTest(unittest.TestCase):
    def setUp(self):
        self.a = hs.OpencodeAdapter()

    def test_text_event_part(self):
        ctx = {}
        self.a._reset_turn(ctx)
        out = self.a.parse(ctx, json.dumps(
            {'type': 'text', 'sessionID': 'ses_x', 'part': {'text': 'PONG'}}))
        self.assertEqual(out, [{'role': 'assistant', 'type': 'message', 'text': 'PONG'}])
        self.assertEqual(ctx['opencode_session_id'], 'ses_x')

    def test_step_events_are_noise(self):
        ctx = {}
        self.a._reset_turn(ctx)
        self.assertEqual(self.a.parse(ctx, json.dumps({'type': 'step_start', 'part': {}})), [])
        self.assertEqual(self.a.parse(ctx, json.dumps({'type': 'step_finish', 'part': {}})), [])

    def test_error_event_surfaces_provider_message(self):
        ctx = {}
        self.a._reset_turn(ctx)
        out = self.a.parse(ctx, json.dumps(
            {'type': 'error', 'error': {'name': 'APIError',
                                        'data': {'message': 'Key limit exceeded'}}}))
        self.assertEqual(out, [{'role': 'system', 'type': 'error', 'text': 'Key limit exceeded'}])

    def test_build_model_from_cli_cmd_and_resume(self):
        ctx = {'cli_cmd': "opencode --model 'openrouter/anthropic/claude-sonnet-4'"}
        spec = self.a.build(ctx, 'hi', first=True)
        self.assertEqual(spec['argv'][:6], ['opencode', 'run', 'hi', '--format', 'json', '--auto'])
        self.assertIn('openrouter/anthropic/claude-sonnet-4', spec['argv'])
        ctx['opencode_session_id'] = 'ses_x'
        self.assertIn('-s', self.a.build(ctx, 'again', first=False)['argv'])

    def test_build_selected_model_keeps_openrouter_prefix(self):
        # A per-thread switch (#308) stores the OpenRouter model id; the adapter
        # keeps the opencode `openrouter/` provider prefix from cli_cmd.
        ctx = {'cli_cmd': "opencode --model 'openrouter/anthropic/claude-sonnet-4'",
               'model': 'deepseek/deepseek-chat-v3-0324:free'}
        spec = self.a.build(ctx, 'hi', first=True)
        i = spec['argv'].index('--model')
        self.assertEqual(spec['argv'][i + 1],
                         'openrouter/deepseek/deepseek-chat-v3-0324:free')

    def test_build_selected_model_keeps_deepseek_prefix(self):
        ctx = {'cli_cmd': "opencode --model 'deepseek/deepseek-chat'",
               'model': 'deepseek-reasoner'}
        spec = self.a.build(ctx, 'hi', first=True)
        i = spec['argv'].index('--model')
        self.assertEqual(spec['argv'][i + 1], 'deepseek/deepseek-reasoner')


class CodexAdapterTest(unittest.TestCase):
    def setUp(self):
        self.a = hs.CodexAdapter()

    def test_thread_started_captures_session_id(self):
        ctx = {}
        self.a._reset_turn(ctx)
        out = self.a.parse(ctx, json.dumps(
            {'type': 'thread.started', 'thread_id': 'tid-123'}))
        self.assertEqual(out, [])
        self.assertEqual(ctx['codex_session_id'], 'tid-123')

    def test_item_completed_agent_message_becomes_text(self):
        ctx = {}
        self.a._reset_turn(ctx)
        out = self.a.parse(ctx, json.dumps(
            {'type': 'item.completed',
             'item': {'id': 'item_1', 'type': 'agent_message', 'text': 'PONG'}}))
        self.assertEqual(out, [{'role': 'assistant', 'type': 'message', 'text': 'PONG'}])

    def test_item_completed_error_surfaces(self):
        ctx = {}
        self.a._reset_turn(ctx)
        out = self.a.parse(ctx, json.dumps(
            {'type': 'item.completed',
             'item': {'id': 'item_0', 'type': 'error', 'message': 'boom'}}))
        self.assertEqual(out, [{'role': 'system', 'type': 'error', 'text': 'boom'}])

    def test_turn_failed_is_terminal_error(self):
        ctx = {}
        self.a._reset_turn(ctx)
        out = self.a.parse(ctx, json.dumps(
            {'type': 'turn.failed', 'error': {'message': '401 Unauthorized'}}))
        self.assertEqual(out, [{'role': 'system', 'type': 'error', 'text': '401 Unauthorized'}])

    def test_transient_error_and_step_events_are_noise(self):
        ctx = {}
        self.a._reset_turn(ctx)
        # top-level reconnect chatter is NOT a turn outcome — dropped.
        self.assertEqual(self.a.parse(ctx, json.dumps(
            {'type': 'error', 'message': 'Reconnecting... 2/5'}), ), [])
        for noise in ('turn.started', 'turn.completed'):
            self.assertEqual(self.a.parse(ctx, json.dumps({'type': noise})), [])
        self.assertEqual(self.a.parse(ctx, json.dumps(
            {'type': 'item.started', 'item': {'type': 'reasoning'}})), [])
        # reasoning item.completed carries no message marker → skipped.
        self.assertEqual(self.a.parse(ctx, json.dumps(
            {'type': 'item.completed', 'item': {'type': 'reasoning', 'text': 'hmm'}})), [])

    def test_build_first_turn_and_resume(self):
        ctx = {'workdir': '/home/dev', 'preamble': 'ROLE'}
        spec = self.a.build(ctx, 'hi', first=True)
        self.assertEqual(spec['argv'][:3], ['codex', 'exec', '--json'])
        self.assertIn('--dangerously-bypass-approvals-and-sandbox', spec['argv'])
        self.assertIn('--skip-git-repo-check', spec['argv'])
        self.assertEqual(spec['argv'][-1], 'ROLE\n\nhi')  # preamble prepended, turn 1
        # resume uses the captured session id via the `exec resume <id>` form.
        ctx['codex_session_id'] = 'tid-9'
        spec2 = self.a.build(ctx, 'again', first=False)
        self.assertEqual(spec2['argv'][:3], ['codex', 'exec', 'resume'])
        self.assertIn('tid-9', spec2['argv'])
        self.assertEqual(spec2['argv'][-1], 'again')
        self.assertNotIn('-C', spec2['argv'])
        self.assertEqual(spec2['cwd'], ctx['workdir'])
        self.assertIn('-C', spec['argv'])

    def test_build_model_default_sentinel_omits_flag_and_explicit_passes_it(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('KC_CODEX_MODEL', None)
            spec_default = self.a.build({'workdir': '/home/dev', 'model': 'default'}, 'hi', first=True)
            self.assertNotIn('--model', spec_default['argv'])
            spec_explicit = self.a.build({'workdir': '/home/dev', 'model': 'gpt-6.2-sol'}, 'hi', first=True)
            idx = spec_explicit['argv'].index('--model')
            self.assertEqual(spec_explicit['argv'][idx + 1], 'gpt-6.2-sol')

    def test_build_prefers_ctx_model_over_env(self):
        # A per-thread model (#308) beats KC_CODEX_MODEL.
        ctx = {'workdir': '/home/dev', 'model': 'gpt-5-codex'}
        with mock.patch.dict(hs.os.environ, {'KC_CODEX_MODEL': 'o4-mini'}):
            spec = self.a.build(ctx, 'hi', first=True)
        i = spec['argv'].index('--model')
        self.assertEqual(spec['argv'][i + 1], 'gpt-5-codex')

    def test_raw_fallback_when_no_structured_events(self):
        ctx = {}
        self.a.build(ctx, 'hi', first=True)
        self.a.parse(ctx, 'plain non-json line')
        out = self.a.finalize(ctx, 0)
        self.assertEqual(out, [{'role': 'assistant', 'type': 'message',
                                'text': 'plain non-json line'}])


class SoftDeleteTest(unittest.TestCase):
    """Soft-delete / revive / purge lifecycle (issue #260)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig = hs.HYPERVISOR_DIR
        hs.HYPERVISOR_DIR = self.tmp

    def tearDown(self):
        hs.HYPERVISOR_DIR = self._orig

    def _mk(self, title='x'):
        return hs.HypervisorSession.create(
            assistant='claude', workdir='/home/dev', cli_cmd='claude',
            preamble='', title=title)

    def test_delete_is_soft_and_hides_from_default_list(self):
        s = self._mk('keep-me')
        s.delete()
        # Files survive — a hard rmtree would have removed the dir.
        self.assertTrue(os.path.isfile(s.meta_path))
        self.assertIsNotNone(s.read_meta().get('deleted_at'))
        # Excluded from the default listing, present in the trash view.
        self.assertEqual(hs.HypervisorSession.list(), [])
        deleted = hs.HypervisorSession.list(only_deleted=True)
        self.assertEqual([t['id'] for t in deleted], [s.id])
        self.assertIsNotNone(deleted[0]['deleted_at'])
        # include_deleted returns both live + tombstoned.
        self.assertEqual(len(hs.HypervisorSession.list(include_deleted=True)), 1)

    def test_delete_preserves_updated_at_ordering(self):
        s = self._mk()
        before = s.read_meta()['updated_at']
        s.delete()
        self.assertEqual(s.read_meta()['updated_at'], before)

    def test_revive_clears_tombstone(self):
        s = self._mk('oops')
        s.delete()
        self.assertTrue(s.revive())
        self.assertIsNone(s.read_meta().get('deleted_at'))
        self.assertEqual([t['id'] for t in hs.HypervisorSession.list()], [s.id])
        self.assertEqual(hs.HypervisorSession.list(only_deleted=True), [])

    def test_revive_on_live_thread_is_false(self):
        s = self._mk()
        self.assertFalse(s.revive())

    def test_revive_preserves_full_event_history(self):
        s = self._mk('with history')
        s._append([{'role': 'user', 'type': 'message', 'text': 'one'}])
        s._append([{'role': 'assistant', 'type': 'message', 'text': 'two'}])
        s._append([{'role': 'user', 'type': 'message', 'text': 'three'}])
        before = s.read_events()

        s.delete()
        # Soft-delete must not touch events.jsonl at all.
        self.assertEqual(s.read_events(), before)

        self.assertTrue(s.revive())
        after = s.read_events()
        self.assertEqual(after, before)
        self.assertEqual([e['seq'] for e in after], [1, 2, 3])
        self.assertEqual([e['text'] for e in after], ['one', 'two', 'three'])

    def test_purge_removes_only_old_tombstones(self):
        live = self._mk('live')
        recent = self._mk('recent')
        old = self._mk('old')
        recent.delete()
        old.delete()
        # Backdate the "old" tombstone well past the cutoff.
        m = old.read_meta()
        m['deleted_at'] = int(hs._now()) - 40 * 86400
        old._write_meta(m, touch=False)

        res = hs.HypervisorSession.purge_deleted(older_than_days=30)
        self.assertEqual(res['purged'], 1)
        self.assertFalse(os.path.isdir(old.dir))        # hard-removed
        self.assertTrue(os.path.isfile(recent.meta_path))  # recent tombstone kept
        self.assertTrue(os.path.isfile(live.meta_path))    # live untouched

    def test_purge_all_tombstones_when_no_cutoff(self):
        s = self._mk()
        s.delete()
        res = hs.HypervisorSession.purge_deleted()
        self.assertEqual(res['purged'], 1)
        self.assertFalse(os.path.isdir(s.dir))


class StopTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig = hs.HYPERVISOR_DIR
        hs.HYPERVISOR_DIR = self.tmp
        self.s = hs.HypervisorSession.create(
            assistant='claude', workdir='/home/dev', cli_cmd='claude',
            preamble='', title='x')

    def tearDown(self):
        hs.HYPERVISOR_DIR = self._orig
        with hs._RUNLOCK:
            hs._RUNNING.pop(self.s.id, None)
            hs._PROCS.pop(self.s.id, None)
            hs._STOPPING.discard(self.s.id)

    def test_stop_on_idle_thread_is_noop(self):
        self.assertFalse(self.s.stop())
        self.assertFalse(self.s._stop_requested())

    def test_stop_kills_running_process_group(self):
        import subprocess
        proc = subprocess.Popen(['sleep', '30'], start_new_session=True)
        with hs._RUNLOCK:
            hs._RUNNING[self.s.id] = True
            hs._PROCS[self.s.id] = proc
        try:
            self.assertTrue(self.s.stop())
            self.assertTrue(self.s._stop_requested())
            self.assertIsNotNone(proc.poll())  # actually terminated
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_stop_flag_set_before_process_registered(self):
        # Turn is marked running but its Popen hasn't landed yet — stop() should
        # still flag it so the runner skips finalize once the process appears.
        with hs._RUNLOCK:
            hs._RUNNING[self.s.id] = True
        self.assertTrue(self.s.stop())
        self.assertTrue(self.s._stop_requested())

    def test_stop_landing_after_cli_exited_does_not_flag(self):
        # The sliver between the CLI exiting on its own and the runner's finally
        # clearing the registry: there is nothing left to kill, so the turn is
        # completing normally and must NOT be marked "stopped by user" (#532).
        import subprocess
        proc = subprocess.Popen(['true'])
        proc.wait()
        with hs._RUNLOCK:
            hs._RUNNING[self.s.id] = True
            hs._PROCS[self.s.id] = proc
        self.assertFalse(self.s.stop())
        self.assertFalse(self.s._stop_requested())


class TurnStopNoticeTest(unittest.TestCase):
    """The "⏹ Stopped by user." notice must ride a real mid-flight stop only —
    a normally-completing turn never gets one (#532). Drives _run_turn end to
    end through the fallback adapter (a plain shell command, no CLI needed)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig_dir = hs.HYPERVISOR_DIR
        self._orig_home = hs.WORKSPACE_HOME
        hs.HYPERVISOR_DIR = os.path.join(self.tmp, 'threads')
        hs.WORKSPACE_HOME = self.tmp
        os.makedirs(hs.HYPERVISOR_DIR, exist_ok=True)

    def tearDown(self):
        hs.HYPERVISOR_DIR = self._orig_dir
        hs.WORKSPACE_HOME = self._orig_home

    def _mk(self, cli_cmd):
        # assistant='shell' routes to the FallbackAdapter, which just runs
        # cli_cmd with the user's text on stdin.
        return hs.HypervisorSession.create(
            assistant='shell', workdir=self.tmp, cli_cmd=cli_cmd,
            preamble='', title='x')

    def _wait_idle(self, s, timeout=20.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            with hs._RUNLOCK:
                if not hs._RUNNING.get(s.id):
                    return True
            time.sleep(0.05)
        return False

    def _wait_proc(self, s, timeout=20.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            with hs._RUNLOCK:
                proc = hs._PROCS.get(s.id)
            if proc is not None:
                return proc
            time.sleep(0.05)
        return None

    @staticmethod
    def _notices(s):
        return [e for e in s.read_events()
                if 'Stopped by user' in (e.get('text') or '')]

    def test_normal_completion_emits_no_stop_notice(self):
        s = self._mk('cat')  # echoes the turn's stdin back, then exits 0
        s.send('hello')
        self.assertTrue(self._wait_idle(s), 'turn never finished')
        self.assertEqual(self._notices(s), [])
        self.assertEqual(s.read_meta()['status'], 'idle')
        # …and the assistant's real answer survived.
        self.assertTrue(any(e.get('role') == 'assistant' and 'hello' in e.get('text', '')
                            for e in s.read_events()))

    def test_stderr_auth_failure_has_actionable_event(self):
        s = self._mk('echo "401 Unauthorized: Missing bearer authentication" >&2; exit 1')
        s.send('hello')
        self.assertTrue(self._wait_idle(s))
        errors = [e for e in s.read_events() if e['type'] == 'error']
        self.assertTrue(any(e.get('auth_required') for e in errors))

    def test_plain_exit_is_not_reported_as_missing_credentials(self):
        s = self._mk('echo "unsupported option -C" >&2; exit 2')
        s.send('hello')
        self.assertTrue(self._wait_idle(s))
        errors = [e for e in s.read_events() if e['type'] == 'error']
        self.assertTrue(errors)
        self.assertFalse(any(e.get('auth_required') for e in errors))

    def test_midflight_stop_emits_the_notice_exactly_once(self):
        s = self._mk('sleep 30')
        s.send('hello')
        proc = self._wait_proc(s)
        self.assertIsNotNone(proc, 'runner never spawned a process')
        try:
            self.assertTrue(s.stop())
            self.assertTrue(self._wait_idle(s), 'stopped turn never finished')
            self.assertEqual(len(self._notices(s)), 1)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


class StopWatcherScopeTest(unittest.TestCase):
    """A stop disarms the watchers ITS OWN turn armed, and no others (#669).

    #402 made stop() sweep every active watcher on the thread. That is right
    for a watcher the stopped turn set up, and wrong for one armed three turns
    earlier against a CI run — which is how this was found: a watcher polled
    happily for 11 minutes, then died 3 seconds after an unrelated interrupt,
    silently, having been the sanctioned way to wait across turns.

    Drives real turns through the FallbackAdapter, same as TurnStopNoticeTest.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig_dir = hs.HYPERVISOR_DIR
        self._orig_home = hs.WORKSPACE_HOME
        hs.HYPERVISOR_DIR = os.path.join(self.tmp, 'threads')
        hs.WORKSPACE_HOME = self.tmp
        os.makedirs(hs.HYPERVISOR_DIR, exist_ok=True)

    def tearDown(self):
        hs.HYPERVISOR_DIR = self._orig_dir
        hs.WORKSPACE_HOME = self._orig_home

    def _mk(self, cli_cmd):
        return hs.HypervisorSession.create(
            assistant='shell', workdir=self.tmp, cli_cmd=cli_cmd,
            preamble='', title='x')

    def _wait_idle(self, s, timeout=20.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            with hs._RUNLOCK:
                if not hs._RUNNING.get(s.id):
                    return True
            time.sleep(0.05)
        return False

    def _wait_proc(self, s, timeout=20.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            with hs._RUNLOCK:
                proc = hs._PROCS.get(s.id)
            if proc is not None:
                return proc
            time.sleep(0.05)
        return None

    @staticmethod
    def _state(s, wid):
        return {w['id']: w['state'] for w in hs.WATCHERS.list(s.id)}[wid]

    def test_stop_spares_watchers_armed_by_an_earlier_turn(self):
        """The reported bug: an interrupt must not kill an older watcher."""
        # One command, two behaviours: turn one echoes and exits, turn two
        # blocks long enough to be stopped mid-flight. Keeps both turns real
        # on a single thread, which is what the scoping is about.
        s = self._mk('read -r x; case "$x" in *two*) sleep 30;; *) echo "$x";; esac')
        s.send('turn one')
        self.assertTrue(self._wait_idle(s), 'first turn never finished')
        # Armed with turn 1's stamp — the counter is not reset when a turn
        # ends, so this is the same stamp the agent gets arming mid-turn.
        old = hs.WATCHERS.arm(s.id, kind='command', target='true',
                              note='CI for PR #670')
        self.assertEqual(old['turn_seq'], 1)

        s.send('turn two')
        proc = self._wait_proc(s)
        self.assertIsNotNone(proc, 'runner never spawned a process')
        try:
            self.assertTrue(s.stop())
            self.assertTrue(self._wait_idle(s), 'stopped turn never finished')
            self.assertEqual(self._state(s, old['id']), 'armed')
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_stop_disarms_the_watchers_of_the_turn_it_stops(self):
        """#402's behaviour, preserved for the case it was written for."""
        s = self._mk('sleep 30')
        s.send('hello')
        proc = self._wait_proc(s)
        self.assertIsNotNone(proc, 'runner never spawned a process')
        try:
            mine = hs.WATCHERS.arm(s.id, kind='command', target='true',
                                   note='this turn\'s build')
            self.assertTrue(s.stop())
            self.assertTrue(self._wait_idle(s), 'stopped turn never finished')
            self.assertEqual(self._state(s, mine['id']), 'cancelled')
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_the_stop_notice_names_what_it_disarmed(self):
        """A silent disarm is unrecoverable; the marker has to say so."""
        s = self._mk('sleep 30')
        s.send('hello')
        proc = self._wait_proc(s)
        self.assertIsNotNone(proc, 'runner never spawned a process')
        try:
            hs.WATCHERS.arm(s.id, kind='command', target='true',
                            note='CI for PR #670')
            self.assertTrue(s.stop())
            self.assertTrue(self._wait_idle(s), 'stopped turn never finished')
            notice = [e.get('text') or '' for e in s.read_events()
                      if 'Stopped by user' in (e.get('text') or '')]
            self.assertEqual(len(notice), 1)
            self.assertIn('disarmed 1 cross-turn watcher', notice[0])
            self.assertIn('CI for PR #670', notice[0])
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_idle_stop_still_disarms_the_last_turn_only(self):
        """#402 made stop() disarm even when idle (the kill is a no-op then).
        That is kept — what changes is that it reaches only the newest turn's
        watchers, not every one the thread ever armed."""
        s = self._mk('cat')
        s.send('turn one')
        self.assertTrue(self._wait_idle(s), 'first turn never finished')
        old = hs.WATCHERS.arm(s.id, kind='command', target='true', note='old')
        s.send('turn two')
        self.assertTrue(self._wait_idle(s), 'second turn never finished')
        # A different command: the same (kind, target) collapses onto the
        # still-armed one (#929).
        recent = hs.WATCHERS.arm(s.id, kind='command', target='true # 2',
                                 note='recent')
        self.assertEqual((old['turn_seq'], recent['turn_seq']), (1, 2))
        self.assertFalse(s.stop())  # nothing live to kill
        self.assertEqual(self._state(s, recent['id']), 'cancelled')
        self.assertEqual(self._state(s, old['id']), 'armed')


class CancelThreadScopeTest(unittest.TestCase):
    """WatcherManager.cancel_thread's turn scoping, without running turns."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig_dir = hs.HYPERVISOR_DIR
        hs.HYPERVISOR_DIR = os.path.join(self.tmp, 'threads')
        os.makedirs(hs.HYPERVISOR_DIR, exist_ok=True)
        self.s = hs.HypervisorSession.create(
            assistant='shell', workdir=self.tmp, cli_cmd='cat',
            preamble='', title='x')

    def tearDown(self):
        hs.HYPERVISOR_DIR = self._orig_dir
        with hs._RUNLOCK:
            hs._TURN_SEQ.pop(self.s.id, None)

    def _arm_at(self, seq, note=''):
        with hs._RUNLOCK:
            hs._TURN_SEQ[self.s.id] = seq
        # One target per turn: arming the same (kind, target) again while it
        # is live returns the first watcher (#929).
        return hs.WATCHERS.arm(self.s.id, kind='command', target=f'true # {seq}',
                               note=note)

    def _states(self):
        return {w['id']: w['state'] for w in hs.WATCHERS.list(self.s.id)}

    def test_none_takes_them_all(self):
        """The delete path: a deleted thread must not keep polling at all."""
        a, b = self._arm_at(1), self._arm_at(2)
        self.assertEqual(len(hs.WATCHERS.cancel_thread(self.s.id)), 2)
        st = self._states()
        self.assertEqual([st[a['id']], st[b['id']]], ['cancelled'] * 2)

    def test_a_turn_takes_only_its_own(self):
        a, b = self._arm_at(1), self._arm_at(2)
        got = hs.WATCHERS.cancel_thread(self.s.id, turn_seq=2)
        self.assertEqual([w['id'] for w in got], [b['id']])
        st = self._states()
        self.assertEqual([st[a['id']], st[b['id']]], ['armed', 'cancelled'])

    def test_returns_the_watchers_so_the_notice_can_name_them(self):
        self._arm_at(3, note='the deploy')
        got = hs.WATCHERS.cancel_thread(self.s.id, turn_seq=3)
        self.assertIn('the deploy', hs._disarmed_note(got))

    def test_already_cancelled_watchers_are_not_swept_twice(self):
        w = self._arm_at(1)
        self.assertEqual(len(hs.WATCHERS.cancel_thread(self.s.id, turn_seq=1)), 1)
        self.assertEqual(hs.WATCHERS.cancel_thread(self.s.id, turn_seq=1), [])
        self.assertEqual(self._states()[w['id']], 'cancelled')

    def _arm_board_run(self, seq):
        with hs._RUNLOCK:
            hs._TURN_SEQ[self.s.id] = seq
        return hs.WATCHERS.arm(self.s.id, kind='board_run', target=f'run-{seq}')

    def test_a_stop_leaves_an_earlier_turns_board_run_watcher_alone(self):
        """Board runs follow the #669 rule like every other watcher (#838)."""
        earlier, current = self._arm_board_run(1), self._arm_board_run(2)
        self.s.stop()
        st = self._states()
        self.assertEqual([st[earlier['id']], st[current['id']]], ['armed', 'cancelled'])

    def test_a_board_run_watcher_can_belong_to_the_turn_that_requested_it(self):
        with hs._RUNLOCK:
            hs._TURN_SEQ[self.s.id] = 5
        w = hs.WATCHERS.arm(self.s.id, kind='board_run', target='run-1', turn_seq=2)
        self.assertEqual(w['turn_seq'], 2)
        self.s.stop()
        self.assertEqual(self._states()[w['id']], 'armed')

    def test_a_stop_marks_only_its_own_turn(self):
        with hs._RUNLOCK:
            hs._TURN_SEQ[self.s.id] = 2
        self.s.stop()
        self.assertTrue(self.s.turn_was_stopped(2))
        self.assertFalse(self.s.turn_was_stopped(1))
        self.assertFalse(self.s.turn_was_stopped(None))

    def test_an_idle_stop_does_not_write_thread_meta(self):
        """The runner rewrites thread.json unlocked, so a stop that also wrote
        it could restore a stale status, and would reorder the chat list."""
        with open(self.s.meta_path) as f:
            before = f.read()
        mtime = os.stat(self.s.meta_path).st_mtime_ns
        self.s.stop()
        with open(self.s.meta_path) as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(os.stat(self.s.meta_path).st_mtime_ns, mtime)

    def test_note_is_empty_when_nothing_was_disarmed(self):
        self.assertEqual(hs._disarmed_note([]), '')


class ChoiceExpansionTest(unittest.TestCase):
    """The ```choice fence → canonical `choice` event split (harness-agnostic)."""

    def test_parse_body_with_question_and_options(self):
        ev = hs._parse_choice_body('Which database?\n- Postgres\n- MySQL\n')
        self.assertEqual(ev, {'role': 'assistant', 'type': 'choice',
                              'options': ['Postgres', 'MySQL'],
                              'question': 'Which database?'})

    def test_parse_body_numbered_and_no_question(self):
        ev = hs._parse_choice_body('1) A\n2. B\n')
        self.assertEqual(ev['options'], ['A', 'B'])
        self.assertNotIn('question', ev)

    def test_parse_body_no_options_is_none(self):
        self.assertIsNone(hs._parse_choice_body('just prose, no bullets'))

    def test_expand_splits_message_into_prose_plus_choice(self):
        msg = {'role': 'assistant', 'type': 'message',
               'text': 'Here are the options.\n```choice\nPick one\n- A\n- B\n```'}
        out = hs._expand_choices(msg)
        self.assertEqual(out[0], {'role': 'assistant', 'type': 'message',
                                  'text': 'Here are the options.'})
        self.assertEqual(out[1], {'role': 'assistant', 'type': 'choice',
                                  'options': ['A', 'B'], 'question': 'Pick one'})

    def test_expand_passthrough_for_plain_message(self):
        msg = {'role': 'assistant', 'type': 'message', 'text': 'no fence here'}
        self.assertEqual(hs._expand_choices(msg), [msg])

    def test_expand_passthrough_for_non_assistant(self):
        msg = {'role': 'user', 'type': 'message', 'text': '```choice\n- A\n```'}
        self.assertEqual(hs._expand_choices(msg), [msg])

    def test_unparseable_fence_kept_as_raw_text(self):
        msg = {'role': 'assistant', 'type': 'message',
               'text': '```choice\nno options at all\n```'}
        out = hs._expand_choices(msg)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]['type'], 'message')

    def test_append_persists_split_events(self):
        tmp = tempfile.mkdtemp()
        orig = hs.HYPERVISOR_DIR
        hs.HYPERVISOR_DIR = tmp
        try:
            s = hs.HypervisorSession.create(
                assistant='claude', workdir='/home/dev', cli_cmd='claude',
                preamble='', title='x')
            s._append([{'role': 'assistant', 'type': 'message',
                        'text': 'Choose:\n```choice\n- A\n- B\n```'}])
            evs = s.read_events()
            self.assertEqual([e['type'] for e in evs], ['message', 'choice'])
            self.assertEqual(evs[1]['options'], ['A', 'B'])
            self.assertEqual([e['seq'] for e in evs], [1, 2])
        finally:
            hs.HYPERVISOR_DIR = orig


FIXTURE_LOG = os.path.join(HERE, 'fixtures', 'claude_session_log_sample.jsonl')


class ClaudeSessionLogParseTest(unittest.TestCase):
    """Parsing Claude Code's own JSONL session log into canonical events
    (issue #208) — sourced from a sample log under tests/fixtures/."""

    def setUp(self):
        self.events = hs.parse_claude_session_log(FIXTURE_LOG)

    def test_user_string_prompt_becomes_message(self):
        first = self.events[0]
        self.assertEqual(first, {'role': 'user', 'type': 'message',
                                 'text': 'Check the git status and pick a fix'})

    def test_assistant_text_becomes_message(self):
        msgs = [e for e in self.events
                if e['role'] == 'assistant' and e['type'] == 'message']
        self.assertIn('On it — let me look at the tree.',
                      [m['text'] for m in msgs])

    def test_tool_use_and_result_are_paired_and_distinct(self):
        calls = [e for e in self.events if e['type'] == 'tool_call']
        results = [e for e in self.events if e['type'] == 'tool_result']
        self.assertEqual([c['tool']['name'] for c in calls], ['Bash', 'Read'])
        self.assertEqual(calls[0]['tool_id'], 'toolu_1')
        # tool_result carries the matching id, error flag, and stringified body.
        by_id = {r['tool_use_id']: r for r in results}
        self.assertFalse(by_id['toolu_1']['is_error'])
        self.assertIn('server.py', by_id['toolu_1']['text'])
        self.assertTrue(by_id['toolu_2']['is_error'])
        self.assertEqual(by_id['toolu_2']['text'], 'File not found')
        # A tool_call/result is a different event type than plain prose.
        self.assertNotIn('tool_call',
                         [e['type'] for e in self.events if e['role'] == 'user'])

    def test_thinking_blocks_are_dropped(self):
        self.assertNotIn('internal reasoning that must be dropped',
                         [e.get('text') for e in self.events])

    def test_choice_fence_is_expanded(self):
        choices = [e for e in self.events if e['type'] == 'choice']
        self.assertEqual(len(choices), 1)
        self.assertEqual(choices[0]['options'], ['Revert the change', 'Patch forward'])
        self.assertEqual(choices[0]['question'], 'Pick an approach')
        # The prose before the fence survives as its own message.
        self.assertIn('Which fix do you want?',
                      [e.get('text') for e in self.events])

    def test_noise_records_are_skipped(self):
        texts = [e.get('text') or '' for e in self.events]
        self.assertFalse(any('synthetic reminder' in t for t in texts))    # isMeta
        self.assertFalse(any('sub-agent chatter' in t for t in texts))     # sidechain
        # summary / system / file-history-snapshot lines contribute nothing.
        roles = {(e['role'], e['type']) for e in self.events}
        self.assertNotIn(('system', 'message'), roles)

    def test_missing_file_returns_empty(self):
        self.assertEqual(hs.parse_claude_session_log('/no/such/file.jsonl'), [])


class ClaudeContentHelperTest(unittest.TestCase):
    def test_user_string_vs_blocklist(self):
        self.assertEqual(hs._claude_user_events('hello'),
                         [{'role': 'user', 'type': 'message', 'text': 'hello'}])
        self.assertEqual(hs._claude_user_events('   '), [])
        out = hs._claude_user_events(
            [{'type': 'tool_result', 'tool_use_id': 't9', 'content': 'ok'}])
        self.assertEqual(out[0]['type'], 'tool_result')
        self.assertEqual(out[0]['tool_use_id'], 't9')

    def test_assistant_text_and_tool_use(self):
        out = hs._claude_assistant_events([
            {'type': 'text', 'text': 'hi'},
            {'type': 'thinking', 'thinking': 'secret'},
            {'type': 'tool_use', 'id': 't1', 'name': 'Bash', 'input': {'command': 'ls'}},
        ])
        self.assertEqual([e['type'] for e in out], ['message', 'tool_call'])
        self.assertEqual(out[1]['tool']['name'], 'Bash')


class LocateSessionLogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig = hs.WORKSPACE_HOME
        hs.WORKSPACE_HOME = self.tmp
        # /home/dev/.worktrees/kc → escaped-cwd dir under <tmp>/.claude/projects.
        self.workdir = '/home/dev/.worktrees/kc'
        self.projdir = hs.claude_project_dir(self.workdir)
        os.makedirs(self.projdir, exist_ok=True)

    def tearDown(self):
        hs.WORKSPACE_HOME = self._orig

    def test_escaped_cwd_slug(self):
        self.assertTrue(self.projdir.endswith('-home-dev--worktrees-kc'))

    def test_exact_session_id_match(self):
        p = os.path.join(self.projdir, 'sess-abc.jsonl')
        open(p, 'w').close()
        self.assertEqual(
            hs.locate_claude_session_log(self.workdir, 'sess-abc'), p)

    def test_missing_session_id_file_is_none(self):
        self.assertIsNone(
            hs.locate_claude_session_log(self.workdir, 'nope'))

    def test_newest_jsonl_when_no_id(self):
        old = os.path.join(self.projdir, 'old.jsonl')
        new = os.path.join(self.projdir, 'new.jsonl')
        open(old, 'w').close()
        open(new, 'w').close()
        os.utime(old, (1000, 1000))
        os.utime(new, (2000, 2000))
        self.assertEqual(hs.locate_claude_session_log(self.workdir), new)

    def test_no_project_dir_is_none(self):
        self.assertIsNone(
            hs.locate_claude_session_log('/some/other/dir', 'x'))


class TranscriptSourceTest(unittest.TestCase):
    """HypervisorSession.transcript() source selection + fallback (issue #208)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig_dir = hs.HYPERVISOR_DIR
        self._orig_home = hs.WORKSPACE_HOME
        hs.HYPERVISOR_DIR = os.path.join(self.tmp, 'threads')
        hs.WORKSPACE_HOME = os.path.join(self.tmp, 'home')
        os.makedirs(hs.HYPERVISOR_DIR, exist_ok=True)

    def tearDown(self):
        hs.HYPERVISOR_DIR = self._orig_dir
        hs.WORKSPACE_HOME = self._orig_home

    def _mk(self, assistant='claude', workdir='/w'):
        return hs.HypervisorSession.create(
            assistant=assistant, workdir=workdir, cli_cmd=assistant,
            preamble='', title='x')

    def _write_log(self, workdir, sid, lines):
        proj = hs.claude_project_dir(workdir)
        os.makedirs(proj, exist_ok=True)
        with open(os.path.join(proj, f'{sid}.jsonl'), 'w') as f:
            for o in lines:
                f.write(json.dumps(o) + '\n')

    def test_falls_back_to_capture_for_non_claude(self):
        s = self._mk(assistant='ante')
        s._append([{'role': 'user', 'type': 'message', 'text': 'hi'}])
        tx = s.transcript()
        self.assertEqual(tx['source'], 'capture')
        self.assertEqual([e['text'] for e in tx['events']], ['hi'])

    def test_falls_back_to_capture_when_no_session_id(self):
        s = self._mk()  # claude, but no claude_session_id captured yet
        s._append([{'role': 'user', 'type': 'message', 'text': 'hi'}])
        self.assertEqual(s.transcript()['source'], 'capture')

    def test_sources_from_session_log_when_available(self):
        s = self._mk(workdir='/w')
        # Record the captured Claude session id, as an idle finished turn would.
        m = s.read_meta()
        m['adapter']['claude_session_id'] = 'sid-1'
        s._write_meta(m)
        self._write_log('/w', 'sid-1', [
            {'type': 'user', 'message': {'role': 'user', 'content': 'do it'}},
            {'type': 'assistant', 'message': {'role': 'assistant',
                'content': [{'type': 'text', 'text': 'done'}]}},
        ])
        tx = s.transcript()
        self.assertEqual(tx['source'], 'session_log')
        self.assertEqual([(e['role'], e['text']) for e in tx['events']],
                         [('user', 'do it'), ('assistant', 'done')])
        # Re-stamped with contiguous seq for the frontend cursor.
        self.assertEqual([e['seq'] for e in tx['events']], [1, 2])

    def test_running_turn_prefers_live_capture(self):
        s = self._mk(workdir='/w')
        m = s.read_meta()
        m['adapter']['claude_session_id'] = 'sid-2'
        m['status'] = 'running'
        s._write_meta(m)
        self._write_log('/w', 'sid-2', [
            {'type': 'assistant', 'message': {'role': 'assistant',
                'content': [{'type': 'text', 'text': 'from log'}]}}])
        s._append([{'role': 'user', 'type': 'message', 'text': 'live'}])
        with hs._RUNLOCK:
            hs._RUNNING[s.id] = True
        try:
            tx = s.transcript()
        finally:
            with hs._RUNLOCK:
                hs._RUNNING.pop(s.id, None)
        self.assertEqual(tx['source'], 'capture')
        self.assertEqual([e['text'] for e in tx['events']], ['live'])

    def test_carries_over_error_marker_from_capture(self):
        s = self._mk(workdir='/w')
        m = s.read_meta()
        m['adapter']['claude_session_id'] = 'sid-3'
        s._write_meta(m)
        self._write_log('/w', 'sid-3', [
            {'type': 'assistant', 'message': {'role': 'assistant',
                'content': [{'type': 'text', 'text': 'ok'}]}}])
        s._append([{'role': 'system', 'type': 'error', 'text': 'claude exited 1'}])
        tx = s.transcript()
        self.assertEqual(tx['source'], 'session_log')
        self.assertEqual(tx['events'][-1],
                         {'role': 'system', 'type': 'error',
                          'text': 'claude exited 1',
                          'seq': tx['events'][-1]['seq'],
                          'ts': tx['events'][-1]['ts']})

    def test_stale_stop_marker_from_an_earlier_turn_is_not_replayed(self):
        # A genuine stop in turn 1 must not be re-appended to the tail of every
        # later log-sourced transcript — that made healthy turns look aborted
        # (#532). The later turn's own events come from the log.
        s = self._mk(workdir='/w')
        m = s.read_meta()
        m['adapter']['claude_session_id'] = 'sid-4'
        s._write_meta(m)
        s._append([{'role': 'user', 'type': 'message', 'text': 'turn 1'}])
        s._append([{'role': 'system', 'type': 'message',
                    'text': '⏹ Stopped by user.'}])
        s._append([{'role': 'user', 'type': 'message', 'text': 'turn 2'}])
        self._write_log('/w', 'sid-4', [
            {'type': 'user', 'message': {'role': 'user', 'content': 'turn 1'}},
            {'type': 'user', 'message': {'role': 'user', 'content': 'turn 2'}},
            {'type': 'assistant', 'message': {'role': 'assistant',
                'content': [{'type': 'text', 'text': 'all good'}]}},
        ])
        tx = s.transcript()
        self.assertEqual(tx['source'], 'session_log')
        self.assertEqual([e['text'] for e in tx['events']],
                         ['turn 1', 'turn 2', 'all good'])

    def test_stop_marker_of_the_latest_turn_is_carried_over(self):
        # The flip side: the notice for the turn that just ended is still shown,
        # since Claude's log has no record of it.
        s = self._mk(workdir='/w')
        m = s.read_meta()
        m['adapter']['claude_session_id'] = 'sid-5'
        s._write_meta(m)
        s._append([{'role': 'user', 'type': 'message', 'text': 'do it'}])
        s._append([{'role': 'system', 'type': 'message',
                    'text': '⏹ Stopped by user.'}])
        self._write_log('/w', 'sid-5', [
            {'type': 'user', 'message': {'role': 'user', 'content': 'do it'}}])
        tx = s.transcript()
        self.assertEqual([e['text'] for e in tx['events']],
                         ['do it', '⏹ Stopped by user.'])


class WatcherTestBase(unittest.TestCase):
    """Shared temp-dir plumbing for the cross-turn watcher tests (issue #402).

    Uses a FRESH WatcherManager per test (not the module singleton) so state
    never leaks between tests, a fake clock driven through tick(now), and a
    recording deliver seam in place of the real send() (which would spawn a
    CLI subprocess)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig_dir = hs.HYPERVISOR_DIR
        hs.HYPERVISOR_DIR = self.tmp
        self.mgr = hs.WatcherManager()
        self.delivered = []  # (thread_id, text) accepted by the fake deliver
        self.mgr._deliver = self._record_deliver
        self.session = hs.HypervisorSession.create(
            assistant='claude', workdir='/home/dev', cli_cmd='claude',
            preamble='', title='watched')
        self.now = 1_000_000.0

    def tearDown(self):
        hs.HYPERVISOR_DIR = self._orig_dir

    def _record_deliver(self, thread_id, text):
        self.delivered.append((thread_id, text))
        return True

    def _arm(self, **kw):
        kw.setdefault('kind', 'task')
        kw.setdefault('target', 'task-abc')
        return self.mgr.arm(self.session.id, **kw)

    def _states(self):
        return [w['state'] for w in self.mgr.list(self.session.id)]


class WatcherArmTest(WatcherTestBase):
    def test_arm_persists_to_watchers_json(self):
        w = self._arm(note='waiting for the build')
        path = os.path.join(self.tmp, self.session.id, 'watchers.json')
        self.assertTrue(os.path.isfile(path))
        with open(path) as f:
            on_disk = json.load(f)
        self.assertEqual(on_disk[0]['id'], w['id'])
        self.assertEqual(on_disk[0]['state'], 'armed')
        self.assertEqual(on_disk[0]['note'], 'waiting for the build')

    def test_arm_clamps_interval_and_timeout(self):
        w = self._arm(interval=1, timeout=10 ** 9)
        self.assertEqual(w['interval'], hs.WATCH_MIN_INTERVAL)
        self.assertEqual(w['timeout'], hs.WATCH_MAX_TIMEOUT)
        # Garbage falls back to the defaults rather than erroring.
        w2 = self._arm(target='task-def', interval='soon', timeout=None)
        self.assertEqual(w2['interval'], hs.WATCH_DEFAULT_INTERVAL)
        self.assertEqual(w2['timeout'], hs.WATCH_DEFAULT_TIMEOUT)

    def test_arm_rejects_bad_kind_and_empty_target(self):
        with self.assertRaises(ValueError):
            self._arm(kind='webhook')
        with self.assertRaises(ValueError):
            self._arm(target='  ')

    def test_arm_rejects_missing_and_deleted_thread(self):
        with self.assertRaises(ValueError):
            self.mgr.arm('no-such-thread', kind='task', target='t')
        self.session.delete()
        with self.assertRaises(ValueError):
            self._arm()

    def test_arm_enforces_per_thread_cap(self):
        for i in range(hs.WATCH_MAX_PER_THREAD):
            self._arm(target=f'task-{i}')
        with self.assertRaises(ValueError):
            self._arm(target='task-one-too-many')
        # Cancelling frees a slot.
        first = self.mgr.list(self.session.id)[0]
        self.assertTrue(self.mgr.cancel(self.session.id, first['id']))
        self._arm(target='task-one-too-many')

    def test_rearming_the_same_kind_and_target_is_a_no_op(self):
        # create_task auto-arms a `task` watcher (#929); the agent arming its
        # own on the same build must not get a second delivery.
        first = self._arm(note='')
        again = self._arm(note='the docs build')
        self.assertEqual(again['id'], first['id'])
        self.assertEqual(len(self.mgr.list(self.session.id)), 1)
        # The caller's note is the better description, so it is kept.
        self.assertEqual(self.mgr.list(self.session.id)[0]['note'], 'the docs build')
        # Other kinds on the same target are separate watchers.
        self._arm(kind='port')
        self.assertEqual(len(self.mgr.list(self.session.id)), 2)

    def test_rearming_after_delivery_arms_a_new_watcher(self):
        self.mgr.set_task_status_provider(lambda tid: 'completed')
        first = self._arm()
        self.mgr.tick(now=self.now)
        again = self._arm()
        self.assertNotEqual(again['id'], first['id'])
        self.assertEqual(self._states(), ['delivered', 'armed'])


class WatcherFireTest(WatcherTestBase):
    """The headline path: arm → turn ends → condition fires → a genuine
    follow-up event is injected into the thread."""

    def test_task_watcher_fires_on_terminal_status(self):
        statuses = {'task-abc': 'running'}
        self.mgr.set_task_status_provider(lambda tid: statuses.get(tid))
        w = self._arm(note='the docs build')
        self.mgr.tick(now=self.now)
        self.assertEqual(self._states(), ['armed'])
        self.assertEqual(self.delivered, [])
        statuses['task-abc'] = 'completed'
        self.mgr.tick(now=self.now + w['interval'])
        self.assertEqual(self._states(), ['delivered'])
        tid, text = self.delivered[0]
        self.assertEqual(tid, self.session.id)
        self.assertIn('[Hypervisor watcher fired]', text)
        self.assertIn('task-abc', text)
        self.assertIn('"completed"', text)
        self.assertIn('the docs build', text)

    def test_task_watcher_fires_on_waiting_for_input(self):
        # Interactive (Build-tab) tasks never reach 'completed' while their
        # REPL is open — waiting-for-input IS their done/needs-you signal.
        self.mgr.set_task_status_provider(lambda tid: 'waiting-for-input')
        self._arm()
        self.mgr.tick(now=self.now)
        self.assertEqual(self._states(), ['delivered'])

    def test_task_watcher_fires_when_task_vanishes(self):
        self.mgr.set_task_status_provider(lambda tid: None)
        self._arm()
        self.mgr.tick(now=self.now)
        self.assertEqual(self._states(), ['delivered'])
        self.assertIn('no longer exists', self.delivered[0][1])

    def test_provider_error_skips_the_pass_without_misfiring(self):
        def boom(tid):
            raise RuntimeError('transient')
        self.mgr.set_task_status_provider(boom)
        self._arm()
        self.mgr.tick(now=self.now)  # must not raise
        self.assertEqual(self._states(), ['armed'])

    def test_interval_gates_reevaluation(self):
        calls = []
        self.mgr.set_task_status_provider(lambda tid: calls.append(tid) or 'running')
        w = self._arm()
        self.mgr.tick(now=self.now)
        self.mgr.tick(now=self.now + 1)  # within the interval — no re-check
        self.assertEqual(len(calls), 1)
        self.mgr.tick(now=self.now + w['interval'])
        self.assertEqual(len(calls), 2)

    def test_command_watcher_fires_on_exit_zero(self):
        marker = os.path.join(self.tmp, 'done-marker')
        w = self._arm(kind='command', target=f'test -f {marker}')
        self.mgr.tick(now=self.now)
        self.assertEqual(self._states(), ['armed'])
        open(marker, 'w').close()
        self.mgr.tick(now=self.now + w['interval'])
        self.assertEqual(self._states(), ['delivered'])
        self.assertIn('command exited 0', self.delivered[0][1])

    def test_file_watcher_fires_on_creation_and_mtime_change(self):
        target = os.path.join(self.tmp, 'result.txt')
        w = self._arm(kind='file', target=target)
        self.mgr.tick(now=self.now)
        self.assertEqual(self._states(), ['armed'])
        open(target, 'w').close()
        self.mgr.tick(now=self.now + w['interval'])
        self.assertEqual(self._states(), ['delivered'])
        self.assertIn('now exists', self.delivered[0][1])
        # A pre-existing file watches for change instead.
        w2 = self._arm(kind='file', target=target)
        self.mgr.tick(now=self.now + 100)
        self.assertIn('armed', self._states())
        os.utime(target, (1, 1))
        self.mgr.tick(now=self.now + 100 + w2['interval'])
        self.assertNotIn('armed', self._states())
        self.assertIn('was modified', self.delivered[-1][1])


class WatcherTimeoutTest(WatcherTestBase):
    def test_timeout_is_an_explicit_distinguishable_event(self):
        self.mgr.set_task_status_provider(lambda tid: 'running')
        w = self._arm(timeout=60)
        self.mgr.tick(now=self.now)
        self.assertEqual(self._states(), ['armed'])
        self.mgr.tick(now=w['deadline'] + 1)
        self.assertEqual(self._states(), ['delivered'])
        text = self.delivered[0][1]
        self.assertIn('[Hypervisor watcher timeout]', text)
        self.assertNotIn('[Hypervisor watcher fired]', text)
        self.assertIn('timed out after 60s', text)


class WatcherDeliveryTest(WatcherTestBase):
    def test_delivery_defers_while_thread_running_then_lands(self):
        self.mgr.set_task_status_provider(lambda tid: 'completed')
        self._arm()
        busy = {'busy': True}
        self.mgr._deliver = lambda tid, text: (
            False if busy['busy'] else self._record_deliver(tid, text))
        self.mgr.tick(now=self.now)
        self.assertEqual(self._states(), ['fired'])  # held, not lost
        busy['busy'] = False
        self.mgr.tick(now=self.now + 1)
        self.assertEqual(self._states(), ['delivered'])
        self.assertEqual(len(self.delivered), 1)

    def test_delivery_drop_cancels_when_thread_gone(self):
        self.mgr.set_task_status_provider(lambda tid: 'completed')
        self._arm()
        self.mgr._deliver = lambda tid, text: None
        self.mgr.tick(now=self.now)
        self.assertEqual(self._states(), ['cancelled'])

    def test_default_deliver_injects_user_event_when_idle(self):
        # End-to-end injection minus the CLI spawn: send() is stubbed to the
        # append it would perform before spawning the runner.
        self.mgr.set_task_status_provider(lambda tid: 'completed')
        self.mgr._deliver = hs.WatcherManager._default_deliver
        self._arm()
        with mock.patch.object(
                hs.HypervisorSession, 'send',
                lambda s, text: s._append(
                    [{'role': 'user', 'type': 'message', 'text': text}])):
            self.mgr.tick(now=self.now)
        self.assertEqual(self._states(), ['delivered'])
        events = self.session.read_events()
        self.assertEqual(events[-1]['role'], 'user')
        self.assertIn('[Hypervisor watcher fired]', events[-1]['text'])

    def test_default_deliver_defers_on_live_turn_and_ignores_stale_meta(self):
        self.mgr.set_task_status_provider(lambda tid: 'completed')
        self.mgr._deliver = hs.WatcherManager._default_deliver
        self._arm()
        sent = []
        with mock.patch.object(hs.HypervisorSession, 'send',
                               lambda s, text: sent.append(text)):
            # A live in-process turn defers delivery…
            with hs._RUNLOCK:
                hs._RUNNING[self.session.id] = True
            try:
                self.mgr.tick(now=self.now)
                self.assertEqual(self._states(), ['fired'])
            finally:
                with hs._RUNLOCK:
                    hs._RUNNING.pop(self.session.id, None)
            # …but a stale meta status 'running' (crashed turn) does NOT:
            # busy-ness keys off the live registry, not thread.json.
            m = self.session.read_meta()
            m['status'] = 'running'
            self.session._write_meta(m)
            self.mgr.tick(now=self.now + 1)
        self.assertEqual(self._states(), ['delivered'])
        self.assertEqual(len(sent), 1)

    def test_default_deliver_drops_for_deleted_thread(self):
        self.assertIsNone(
            hs.WatcherManager._default_deliver('no-such-thread', 'x'))


class WatcherPortTest(WatcherTestBase):
    """The first-win auto-preview (#484): a `port` watcher baselines the
    listening ports at arm time, fires when a NEW one appears, and delivers a
    deterministic `show_app_preview` embed (not a text turn). A timeout expires
    silently — a build that never opened a port has nothing to show."""

    def test_arm_snapshots_baseline_ports(self):
        self.mgr.set_ports_provider(lambda: [5900, 5173])
        w = self._arm(kind='port', target='task-abc')
        self.assertEqual(w['baseline_ports'], [5173, 5900])  # sorted

    def test_does_not_fire_on_preexisting_port(self):
        self.mgr.set_ports_provider(lambda: [5173])
        self.mgr._deliver_embed = lambda tid, w: self.fail('should not fire')
        w = self._arm(kind='port', target='task-abc')
        self.mgr.tick(now=self.now)
        self.mgr.tick(now=self.now + w['interval'])
        self.assertEqual(self._states(), ['armed'])

    def test_fires_on_new_port_and_delivers_embed_not_text(self):
        ports = {5900}
        self.mgr.set_ports_provider(lambda: sorted(ports))
        embeds = []
        self.mgr._deliver_embed = lambda tid, w: (
            embeds.append((tid, w.get('detected_port'))) or True)
        w = self._arm(kind='port', target='task-abc')
        self.mgr.tick(now=self.now)
        self.assertEqual(self._states(), ['armed'])  # nothing new yet
        ports.add(5173)  # dev server comes up
        self.mgr.tick(now=self.now + w['interval'])
        self.assertEqual(self._states(), ['delivered'])
        self.assertEqual(embeds, [(self.session.id, 5173)])
        self.assertEqual(self.delivered, [])  # embed path, never the text seam

    def test_picks_smallest_new_port(self):
        ports = set()
        self.mgr.set_ports_provider(lambda: sorted(ports))
        got = []
        self.mgr._deliver_embed = lambda tid, w: (
            got.append(w.get('detected_port')) or True)
        w = self._arm(kind='port', target='task-abc')
        ports.update({8000, 3000, 46215})  # dev port + ephemeral helper
        self.mgr.tick(now=self.now + w['interval'])
        self.assertEqual(got, [3000])

    def test_timeout_expires_silently(self):
        self.mgr.set_ports_provider(lambda: [])
        self.mgr._deliver_embed = lambda tid, w: self.fail('nothing to embed')
        w = self._arm(kind='port', target='task-abc')
        self.mgr.tick(now=w['deadline'] + 1)
        self.assertEqual(self._states(), ['delivered'])  # marked done…
        self.assertEqual(self.delivered, [])  # …with no chat notification

    def test_default_embed_appends_show_app_preview_event(self):
        # End-to-end through the real _default_deliver_embed: the transcript
        # gains an assistant show_app_preview tool_call the SPA renders inline.
        ports = set()
        self.mgr.set_ports_provider(lambda: sorted(ports))
        w = self._arm(kind='port', target='task-abc')
        ports.add(8000)
        self.mgr.tick(now=self.now + w['interval'])
        self.assertEqual(self._states(), ['delivered'])
        events = self.session.read_events()
        calls = [e for e in events if e.get('type') == 'tool_call']
        self.assertTrue(any(
            e['tool']['name'] == 'mcp__dashboard__show_app_preview'
            and e['tool']['input']['port'] == 8000 for e in calls))

    def test_waits_for_the_new_port_to_serve_a_page(self):
        # #997: a dev server listening before it serves HTML (Vite/Next
        # warm-up) fires once it answers with a page, on that port.
        ports = set()
        kinds = {5173: 'tcp'}
        self.mgr.set_ports_provider(lambda: sorted(ports), kind=kinds.get)
        got = []
        self.mgr._deliver_embed = lambda tid, w: (
            got.append(w.get('detected_port')) or True)
        w = self._arm(kind='port', target='task-abc')
        ports.add(5173)
        self.mgr.tick(now=self.now + w['interval'])
        self.assertEqual(self._states(), ['armed'])  # not a page yet
        kinds[5173] = 'web'
        self.mgr.tick(now=self.now + 2 * w['interval'])
        self.assertEqual(self._states(), ['delivered'])
        self.assertEqual(got, [5173])

    def test_prefers_a_larger_new_port_that_serves_a_page(self):
        ports = set()
        kinds = {3000: 'http', 5173: 'web'}
        self.mgr.set_ports_provider(lambda: sorted(ports), kind=kinds.get)
        got = []
        self.mgr._deliver_embed = lambda tid, w: (
            got.append(w.get('detected_port')) or True)
        w = self._arm(kind='port', target='task-abc')
        ports.update({3000, 5173})
        self.mgr.tick(now=self.now + w['interval'])
        self.assertEqual(got, [5173])

    def test_falls_back_to_smallest_new_port_after_the_settle_window(self):
        # An API-only Build never serves a page: it still gets its preview,
        # WATCH_PORT_SETTLE after the port first appeared.
        ports = set()
        self.mgr.set_ports_provider(lambda: sorted(ports), kind=lambda p: 'http')
        got = []
        self.mgr._deliver_embed = lambda tid, w: (
            got.append(w.get('detected_port')) or True)
        w = self._arm(kind='port', target='task-abc')
        ports.update({8000, 9000})
        first = self.now + w['interval']
        self.mgr.tick(now=first)
        self.mgr.tick(now=first + hypervisor_ports.WATCH_PORT_SETTLE - 1)
        self.assertEqual(self._states(), ['armed'])
        self.mgr.tick(now=first + hypervisor_ports.WATCH_PORT_SETTLE + w['interval'])
        self.assertEqual(self._states(), ['delivered'])
        self.assertEqual(got, [8000])

    def test_a_failing_page_check_still_fires_after_the_settle_window(self):
        ports = set()
        self.mgr.set_ports_provider(lambda: sorted(ports), kind=mock.Mock(side_effect=OSError('boom')))
        got = []
        self.mgr._deliver_embed = lambda tid, w: (
            got.append(w.get('detected_port')) or True)
        w = self._arm(kind='port', target='task-abc')
        ports.add(4000)
        self.mgr.tick(now=self.now + w['interval'])
        self.assertEqual(self._states(), ['armed'])
        self.mgr.tick(now=self.now + w['interval'] + hypervisor_ports.WATCH_PORT_SETTLE)
        self.assertEqual(got, [4000])

    def test_missing_provider_never_fires(self):
        # Provider unwired → empty snapshot, no false fire.
        self.mgr._deliver_embed = lambda tid, w: self.fail('should not fire')
        w = self._arm(kind='port', target='task-abc')
        self.assertEqual(w['baseline_ports'], [])
        self.mgr.tick(now=self.now + w['interval'])
        self.assertEqual(self._states(), ['armed'])


class WatcherCancelTest(WatcherTestBase):
    def test_thread_stop_cancels_watchers(self):
        # stop() must disarm even when idle (its running-turn kill is a no-op).
        with mock.patch.object(hs, 'WATCHERS', self.mgr):
            self._arm()
            self.session.stop()
        self.assertEqual(self._states(), ['cancelled'])
        self.mgr.tick(now=self.now + 10 ** 6)
        self.assertEqual(self.delivered, [])  # cancelled never delivers

    def test_thread_delete_cancels_watchers(self):
        with mock.patch.object(hs, 'WATCHERS', self.mgr):
            self._arm()
            self.session.delete()
        self.assertEqual(self._states(), ['cancelled'])

    def test_cancel_unknown_id_is_false(self):
        self.assertFalse(self.mgr.cancel(self.session.id, 'w-nope'))


class WatcherRestartTest(WatcherTestBase):
    def test_watchers_survive_a_manager_restart(self):
        # Armed with one manager, fired by a brand-new one — state lives in
        # watchers.json, so a server restart resumes the poll by construction.
        self.mgr.set_task_status_provider(lambda tid: 'running')
        self._arm()
        fresh = hs.WatcherManager()
        fresh.set_task_status_provider(lambda tid: 'completed')
        delivered = []
        fresh._deliver = lambda tid, text: delivered.append((tid, text)) or True
        fresh.tick(now=self.now + 60)
        self.assertEqual([w['state'] for w in fresh.list(self.session.id)],
                         ['delivered'])
        self.assertIn('[Hypervisor watcher fired]', delivered[0][1])


class ChatOwnedBuildTest(WatcherTestBase):
    """A chat-dispatched Build notifies through its chat (#929).

    `owns_task` is the suppression test server.py runs on every Build status
    change; the reply settling decides, once the turn a `task` watcher started
    is over, between the chat-level Feed row (`on_reply`) and handing the
    Build its own rows back (`on_release`). Turns are simulated: the deliver
    seam does what send() does before it spawns the CLI."""

    def setUp(self):
        super().setUp()
        self.replies, self.releases = [], []
        self.mgr.set_task_notifier(
            on_reply=lambda th, task, text: self.replies.append((th, task, text)),
            on_release=lambda th, task: self.releases.append((th, task)))
        self.mgr._deliver = self._start_turn
        self.statuses = {'task-abc': 'running'}
        self.mgr.set_task_status_provider(lambda tid: self.statuses.get(tid))
        self.addCleanup(self._clear_turns)

    def _clear_turns(self):
        with hs._RUNLOCK:
            hs._RUNNING.pop(self.session.id, None)
            hs._TURN_SEQ.pop(self.session.id, None)
            hs._STOPPED_TURNS.pop(self.session.id, None)

    def _start_turn(self, thread_id, text):
        """send() minus the CLI: the user event, a new turn number, running.
        Defers on a busy thread, as _default_deliver does."""
        with hs._RUNLOCK:
            if hs._RUNNING.get(thread_id):
                return False
        hs.HypervisorSession.get(thread_id)._append(
            [{'role': 'user', 'type': 'message', 'text': text}])
        with hs._RUNLOCK:
            hs._RUNNING[thread_id] = True
            hs._TURN_SEQ[thread_id] = hs._TURN_SEQ.get(thread_id, 0) + 1
        self.delivered.append((thread_id, text))
        return True

    def _end_turn(self, *events):
        self.session._append(list(events))
        with hs._RUNLOCK:
            hs._RUNNING.pop(self.session.id, None)

    @staticmethod
    def _say(text):
        return {'role': 'assistant', 'type': 'message', 'text': text}

    def _fire(self):
        """The Build parks; the watcher fires and starts the reply turn."""
        self.statuses['task-abc'] = 'waiting-for-input'
        self.mgr.tick(now=self.now)
        self.assertEqual(self._states(), ['delivered'])

    # ── owns_task ──────────────────────────────────────────────────────────

    def test_an_armed_task_watcher_owns_its_build(self):
        self._arm()
        self.assertTrue(self.mgr.owns_task(self.session.id, 'task-abc'))
        self.assertFalse(self.mgr.owns_task(self.session.id, 'task-other'))

    def test_fired_but_undelivered_still_owns(self):
        self._arm()
        self.mgr._deliver = lambda tid, text: False  # thread busy
        self.statuses['task-abc'] = 'completed'
        self.mgr.tick(now=self.now)
        self.assertEqual(self._states(), ['fired'])
        self.assertTrue(self.mgr.owns_task(self.session.id, 'task-abc'))

    def test_no_owner_once_delivered_cancelled_or_timed_out(self):
        w = self._arm()
        self.mgr.cancel(self.session.id, w['id'])
        self.assertFalse(self.mgr.owns_task(self.session.id, 'task-abc'))
        w2 = self._arm(timeout=60)
        self.mgr.tick(now=w2['deadline'] + 1)
        self.assertFalse(self.mgr.owns_task(self.session.id, 'task-abc'))

    def test_other_kinds_do_not_own_a_build(self):
        self._arm(kind='port')
        self.assertFalse(self.mgr.owns_task(self.session.id, 'task-abc'))

    def test_a_deleted_or_unknown_thread_owns_nothing(self):
        self._arm()
        for bad in ('no-such-thread', '', '../escape', None):
            self.assertFalse(self.mgr.owns_task(bad, 'task-abc'), bad)
        self.session.delete()
        self.assertFalse(self.mgr.owns_task(self.session.id, 'task-abc'))

    def test_owns_task_takes_no_lock(self):
        # A tick holds the lock while it reads a task's status, and that read
        # can reach owns_task through server.py's transition side effects.
        self._arm()
        seen = []

        def status(tid):
            seen.append(self.mgr.owns_task(self.session.id, tid))
            return 'running'
        self.mgr.set_task_status_provider(status)
        self.mgr.tick(now=self.now)  # would deadlock on a lock
        self.assertEqual(seen, [True])

    # ── the chat-level reply ───────────────────────────────────────────────

    def test_a_finished_reply_turn_posts_one_chat_level_row(self):
        self._arm()
        self._fire()
        self.mgr.tick(now=self.now + 1)  # still answering: nothing yet
        self.assertEqual(self.replies, [])
        self._end_turn(self._say('Build done: 12 tests pass, PR ready.'))
        self.mgr.tick(now=self.now + 2)
        self.assertEqual(self.replies, [(self.session.id, 'task-abc',
                                         'Build done: 12 tests pass, PR ready.')])
        self.assertEqual(self.releases, [])
        # Settled once: later ticks do not post it again.
        self.mgr.tick(now=self.now + 3)
        self.assertEqual(len(self.replies), 1)
        self.assertEqual(self.mgr.list(self.session.id)[0]['reply']['state'], 'notified')

    def test_a_parked_build_fires_the_watcher_and_is_reported(self):
        # #928's `parked` is quiescent: the chat still owns the Build until the
        # watcher delivers, and the reply turn reports it like any other.
        self._arm()
        self.statuses['task-abc'] = 'parked'
        self.assertTrue(self.mgr.owns_task(self.session.id, 'task-abc'))
        self.mgr.tick(now=self.now)
        self.assertEqual(self._states(), ['delivered'])
        self.assertIn('"parked"', self.delivered[0][1])
        self._end_turn(self._say('It is parked on a question: which DB?'))
        self.mgr.tick(now=self.now + 1)
        self.assertEqual([x for _, _, x in self.replies],
                         ['It is parked on a question: which DB?'])

    def test_two_builds_parking_together_report_one_turn_each(self):
        self._arm()
        self._arm(target='task-def')
        self.statuses.update({'task-abc': 'completed', 'task-def': 'completed'})
        self.mgr.tick(now=self.now)
        self.assertEqual(self._states(), ['delivered', 'fired'])  # one turn at a time
        self._end_turn(self._say('abc done'))
        self.mgr._tick_thread_safe(self.session.id)
        self.assertEqual(self._states(), ['delivered', 'delivered'])
        self._end_turn(self._say('def done'))
        self.mgr._tick_thread_safe(self.session.id)
        self.assertEqual([(t, x) for _, t, x in self.replies],
                         [('task-abc', 'abc done'), ('task-def', 'def done')])
        self.assertEqual(self.releases, [])

    def test_the_reply_is_capped_and_stops_at_the_next_user_turn(self):
        self._arm()
        self._fire()
        self._end_turn(self._say('x' * 1000))
        # The user answers before the tick that settles it: a later turn's
        # words are not part of this reply.
        self._start_turn(self.session.id, 'thanks, now deploy')
        self._end_turn(self._say('deploying'))
        self.mgr.tick(now=self.now + 1)
        [(_, _, text)] = self.replies
        self.assertEqual(text, 'x' * hs.WATCH_REPLY_MAX_CHARS)

    def test_turn_complete_hook_settles_without_waiting_for_a_tick(self):
        self._arm()
        self._fire()
        self._end_turn(self._say('done'))
        self.mgr._tick_thread_safe(self.session.id)  # what _on_turn_complete runs
        self.assertEqual(len(self.replies), 1)

    def test_a_failed_reply_turn_falls_back_to_the_build(self):
        self._arm()
        self._fire()
        self._end_turn(self._say('partial'),
                       {'role': 'system', 'type': 'error', 'text': 'assistant timed out'})
        self.mgr.tick(now=self.now + 1)
        self.assertEqual(self.replies, [])
        self.assertEqual(self.releases, [(self.session.id, 'task-abc')])
        self.assertEqual(self.mgr.list(self.session.id)[0]['reply']['state'], 'fallback')

    def test_a_silent_reply_turn_falls_back(self):
        self._arm()
        self._fire()
        self._end_turn({'role': 'assistant', 'type': 'tool_call',
                        'tool': {'name': 'Bash', 'input': {}}})
        self.mgr.tick(now=self.now + 1)
        self.assertEqual(self.releases, [(self.session.id, 'task-abc')])

    def test_a_stopped_reply_turn_falls_back(self):
        self._arm()
        self._fire()
        with hs._RUNLOCK:
            hs._STOPPED_TURNS.setdefault(self.session.id, set()).add(
                hs._TURN_SEQ[self.session.id])
        self._end_turn(self._say('half a summary'))
        self.mgr.tick(now=self.now + 1)
        self.assertEqual((self.replies, len(self.releases)), ([], 1))

    def test_a_reply_turn_lost_to_a_restart_falls_back(self):
        self._arm()
        self._fire()
        # The server restarts: the in-process turn counter starts again at 0,
        # and the turn the watcher started never reports.
        self._clear_turns()
        self.mgr.tick(now=self.now + 1)
        self.assertEqual(self.releases, [(self.session.id, 'task-abc')])

    def test_the_thread_deleted_mid_reply_falls_back(self):
        self._arm()
        self._fire()
        self._end_turn(self._say('done'))
        self.session.delete()
        self.mgr.tick(now=self.now + 1)
        self.assertEqual((self.replies, len(self.releases)), ([], 1))

    def test_a_timeout_notification_is_not_a_report(self):
        # The watcher expiring hands the Build back at once; the turn the
        # timeout notice starts is not the chat reporting the result.
        w = self._arm(timeout=60)
        self.mgr.tick(now=w['deadline'] + 1)
        self.assertEqual(self.releases, [(self.session.id, 'task-abc')])
        self._end_turn(self._say('the build is still running'))
        self.mgr.tick(now=w['deadline'] + 2)
        self.assertEqual(self.replies, [])
        self.assertEqual(len(self.releases), 1)

    # ── the other ways ownership ends ──────────────────────────────────────

    def test_cancel_hands_the_build_back(self):
        w = self._arm()
        self.mgr.cancel(self.session.id, w['id'])
        self.assertEqual(self.releases, [(self.session.id, 'task-abc')])

    def test_stop_and_delete_hand_the_build_back(self):
        self._arm()
        self.mgr.cancel_thread(self.session.id)
        self.assertEqual(self.releases, [(self.session.id, 'task-abc')])

    def test_delivery_to_a_gone_thread_hands_the_build_back(self):
        self._arm()
        self.mgr._deliver = lambda tid, text: None
        self.statuses['task-abc'] = 'completed'
        self.mgr.tick(now=self.now)
        self.assertEqual(self.releases, [(self.session.id, 'task-abc')])

    def test_other_kinds_never_release(self):
        w = self._arm(kind='command', target='false')
        self.mgr.cancel(self.session.id, w['id'])
        self.assertEqual(self.releases, [])

    def test_a_raising_notifier_does_not_break_the_tick(self):
        def boom(*a):
            raise RuntimeError('feed down')
        self.mgr.set_task_notifier(on_reply=boom, on_release=boom)
        self._arm()
        self._fire()
        self._end_turn(self._say('done'))
        self.mgr.tick(now=self.now + 1)  # must not raise
        self.assertEqual(self.mgr.list(self.session.id)[0]['reply']['state'], 'notified')


class SlashCommandNameTest(unittest.TestCase):
    """Product metrics (#363): only a leading `/name` (with a word boundary)
    counts as a skill invocation — never a bare filesystem path."""

    def test_detects_command(self):
        self.assertEqual(hs._slash_command_name('/deploy the app'), 'deploy')
        self.assertEqual(hs._slash_command_name('/kc-preflight'), 'kc-preflight')
        self.assertEqual(hs._slash_command_name('  /graphify  '), 'graphify')

    def test_rejects_non_commands(self):
        for t in ('/home/dev/x', 'hello /deploy', '/', '', 'no slash', '/ leading space'):
            self.assertIsNone(hs._slash_command_name(t), t)


class ClaudeAdapterUsageCaptureTest(unittest.TestCase):
    """The terminal `result` event's usage is stashed on ctx for the runner to
    fold into the thread's token total (#363), with the four billing classes kept
    apart and the serving model recorded (#574)."""

    def test_result_usage_captured_on_ctx_split_by_class(self):
        a = hs.ClaudeAdapter()
        ctx = {}
        line = json.dumps({'type': 'result', 'subtype': 'success',
                           'usage': {'input_tokens': 10, 'output_tokens': 7,
                                     'cache_read_input_tokens': 5,
                                     'cache_creation_input_tokens': 2}})
        a.parse(ctx, line)
        u = ctx['_turn_usage']
        self.assertEqual([u['input'], u['cache_read'], u['cache_write'], u['output']],
                         [10, 5, 2, 7])
        self.assertEqual(u['schema'], 2)
        self.assertEqual(u['source'], 'claude_stream')
        # All four still add up to the pre-#574 collapsed figure, so no count moves.
        self.assertEqual(u['input'] + u['cache_read'] + u['cache_write'], 17)

    def test_model_usage_is_preferred_over_top_level_usage(self):
        """`modelUsage` is per-model AND more complete — the top-level `usage`
        covers only the primary model (verified against a live run)."""
        a = hs.ClaudeAdapter()
        ctx = {}
        a.parse(ctx, json.dumps({'type': 'result', 'subtype': 'success',
                                 'usage': {'input_tokens': 2, 'output_tokens': 4},
                                 'modelUsage': {
                                     'claude-opus-5[1m]': {'inputTokens': 2,
                                                           'outputTokens': 4},
                                     'claude-haiku-4-5': {'inputTokens': 521,
                                                          'outputTokens': 12}}}))
        u = ctx['_turn_usage']
        self.assertEqual(u['input'], 523)
        self.assertEqual(u['output'], 16)
        self.assertEqual(set(u['by_model']),
                         {'claude-opus-5[1m]', 'claude-haiku-4-5'})

    def test_turn_model_from_assistant_event_attributes_the_fallback(self):
        a = hs.ClaudeAdapter()
        ctx = {}
        a.parse(ctx, json.dumps({'type': 'assistant', 'message': {
            'model': 'claude-fable-5',
            'content': [{'type': 'text', 'text': 'hi'}]}}))
        self.assertEqual(ctx['_turn_model'], 'claude-fable-5')
        a.parse(ctx, json.dumps({'type': 'result', 'subtype': 'success',
                                 'usage': {'input_tokens': 3, 'output_tokens': 1}}))
        self.assertEqual(list(ctx['_turn_usage']['by_model']), ['claude-fable-5'])

    def test_build_clears_a_stale_turn_model(self):
        a = hs.ClaudeAdapter()
        ctx = {'_turn_model': 'claude-opus-4-8'}
        a.build(ctx, 'hello', first=True)
        self.assertNotIn('_turn_model', ctx)

    def test_result_without_usage_sets_nothing(self):
        a = hs.ClaudeAdapter()
        ctx = {}
        a.parse(ctx, json.dumps({'type': 'result', 'subtype': 'success'}))
        self.assertNotIn('_turn_usage', ctx)


class ProductTotalsTest(unittest.TestCase):
    """Aggregation over thread.json metas (#363)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig_dir = hs.HYPERVISOR_DIR
        hs.HYPERVISOR_DIR = self.tmp
        # No live turns by default.
        self._running_patch = mock.patch.object(
            hs.HypervisorSession, 'is_turn_live', staticmethod(lambda tid: False))
        self._running_patch.start()

    def tearDown(self):
        self._running_patch.stop()
        hs.HYPERVISOR_DIR = self._orig_dir

    def _thread(self, tid, meta):
        os.makedirs(os.path.join(self.tmp, tid))
        with open(os.path.join(self.tmp, tid, 'thread.json'), 'w') as f:
            json.dump(meta, f)

    def test_empty_dir_is_all_zero(self):
        t = hs.HypervisorSession.product_totals()
        self.assertEqual(t['chats'], {'total': 0, 'active': 0})
        self.assertEqual(t['tokens']['total'], 0)
        self.assertEqual(t['tokens']['per_session_avg'], 0)
        self.assertEqual(t['skills']['invocations_by_name'], {})

    def test_aggregates_tokens_skills_and_excludes_deleted(self):
        self._thread('t1', {'id': 't1', 'product': {
            'tokens': {'input': 100, 'output': 50}, 'turns': 2,
            'skills': {'deploy': 3, 'graphify': 1}}})
        self._thread('t2', {'id': 't2', 'product': {
            'tokens': {'input': 20, 'output': 30}, 'turns': 1,
            'skills': {'deploy': 2}}})
        self._thread('t3', {'id': 't3'})  # no product data
        self._thread('t4', {'id': 't4', 'deleted_at': 123,
                            'product': {'tokens': {'input': 999, 'output': 999}}})
        t = hs.HypervisorSession.product_totals()
        self.assertEqual(t['chats']['total'], 3)          # t4 excluded
        self.assertEqual(t['tokens']['total'], 200)       # 150 + 50
        # avg over the 2 threads that reported usage, not all 3.
        self.assertEqual(t['tokens']['per_session_avg'], 100)
        self.assertEqual(t['skills']['invocations_by_name'],
                         {'deploy': 5, 'graphify': 1})

    def test_active_counts_only_live_turns(self):
        self._thread('t1', {'id': 't1'})
        self._thread('t2', {'id': 't2'})
        # The live registry itself (read once per scan), not meta['status'].
        with mock.patch.dict(hs._RUNNING, {'t2': True, 'gone': True}):
            t = hs.HypervisorSession.product_totals()
        self.assertEqual(t['chats'], {'total': 2, 'active': 1})

    def test_scan_takes_the_run_lock_once_not_per_thread(self):
        for i in range(5):
            self._thread(f't{i}', {'id': f't{i}'})
        real = hs._RUNLOCK
        counting = mock.MagicMock(wraps=real)
        counting.__enter__ = mock.Mock(side_effect=lambda *a: real.__enter__())
        counting.__exit__ = mock.Mock(side_effect=lambda *a: real.__exit__(*a))
        with mock.patch.object(hs, '_RUNLOCK', counting):
            hs.HypervisorSession.product_totals()
            hs.HypervisorSession.list()
        self.assertEqual(counting.__enter__.call_count, 2)

    def test_unchanged_thread_json_is_not_reparsed(self):
        self._thread('t1', {'id': 't1', 'product': {
            'tokens': {'input': 10, 'output': 5}, 'skills': {'deploy': 1}}})
        hs.HypervisorSession.product_totals()
        with mock.patch.object(hs.hypervisor_product.poll_cache.json, 'load',
                               side_effect=AssertionError('re-parsed')):
            t = hs.HypervisorSession.product_totals()
        self.assertEqual(t['tokens']['total'], 15)
        # A rewrite (new inode via os.replace, as _write_meta does) is seen.
        path = os.path.join(self.tmp, 't1', 'thread.json')
        with open(path + '.tmp', 'w') as f:
            json.dump({'id': 't1', 'deleted_at': 1}, f)
        os.replace(path + '.tmp', path)
        self.assertEqual(hs.HypervisorSession.product_totals()['chats']['total'], 0)

    # ── #574: per-class figures alongside the unchanged legacy contract ──

    def test_legacy_v1_metas_are_migrated_on_read_without_rewriting(self):
        """A pre-#574 thread.json holds one collapsed `input`. It must keep
        counting toward the total, but never be presented as fresh input — the
        class split can't be recovered, and guessing it would misprice by ~10x."""
        self._thread('t1', {'id': 't1', 'assistant': 'claude',
                            'product': {'tokens': {'input': 150, 'output': 50}}})
        t = hs.HypervisorSession.product_totals()
        th = t['tokens']['threads']
        self.assertEqual(t['tokens']['total'], 200)      # unchanged figure
        self.assertEqual(t['tokens']['input'], 150)      # unchanged meaning
        self.assertEqual(t['tokens']['output'], 50)
        self.assertEqual(th['legacy_input_combined'], 150)
        self.assertEqual([th['input'], th['cache_read'], th['cache_write']], [0, 0, 0])
        self.assertEqual(th['priceable_total'], 50)
        # Read-only: the on-disk meta is untouched until the next turn writes it.
        with open(os.path.join(self.tmp, 't1', 'thread.json')) as f:
            self.assertEqual(json.load(f)['product']['tokens'],
                             {'input': 150, 'output': 50})

    def test_v2_metas_aggregate_per_class_and_per_model(self):
        self._thread('t1', {'id': 't1', 'assistant': 'claude', 'product': {
            'tokens': {'schema': 2, 'input': 1, 'cache_read': 10,
                       'cache_write': 100, 'output': 1000, 'records': 2,
                       'by_model': {'claude-opus-5': {
                           'input': 1, 'cache_read': 10, 'cache_write': 100,
                           'output': 1000, 'records': 2}}}}})
        self._thread('t2', {'id': 't2', 'assistant': 'claude', 'product': {
            'tokens': {'schema': 2, 'input': 2, 'cache_read': 0,
                       'cache_write': 0, 'output': 3, 'records': 1,
                       'by_model': {'claude-fable-5': {
                           'input': 2, 'output': 3, 'records': 1}}}}})
        th = hs.HypervisorSession.product_totals()['tokens']['threads']
        self.assertEqual([th['input'], th['cache_read'], th['cache_write'],
                          th['output']], [3, 10, 100, 1003])
        self.assertEqual(th['total'], 1116)
        self.assertEqual(th['sessions'], 2)
        self.assertEqual(set(th['by_model']), {'claude-opus-5', 'claude-fable-5'})
        self.assertEqual(th['by_model']['claude-opus-5']['cache_write'], 100)

    def test_mixed_v1_and_v2_totals_are_consistent(self):
        self._thread('t1', {'id': 't1', 'assistant': 'claude',
                            'product': {'tokens': {'input': 100, 'output': 10}}})
        self._thread('t2', {'id': 't2', 'assistant': 'claude', 'product': {
            'tokens': {'schema': 2, 'input': 1, 'cache_read': 2,
                       'cache_write': 3, 'output': 4}}})
        tok = hs.HypervisorSession.product_totals()['tokens']
        self.assertEqual(tok['total'], 120)
        self.assertEqual(tok['output'], 14)
        self.assertEqual(tok['input'], 106)   # 100 legacy + 1 + 2 + 3
        # Priceable = t1's output (10) + all four of t2's classes (10); t1's
        # collapsed input is counted but not priceable.
        self.assertEqual(tok['threads']['priceable_total'], 20)
        self.assertEqual(tok['threads']['legacy_input_combined'], 100)

    def test_coverage_distinguishes_uninstrumented_threads_from_zero(self):
        self._thread('t1', {'id': 't1', 'assistant': 'claude'})
        self._thread('t2', {'id': 't2', 'assistant': 'codex'})
        self._thread('t3', {'id': 't3', 'assistant': 'ante'})
        cov = hs.HypervisorSession.product_totals()['tokens']['coverage']
        self.assertEqual(cov['measured'], 1)
        self.assertEqual(cov['not_instrumented'], 2)
        self.assertEqual(cov['measured_assistants'], ['claude'])

    def test_corrupt_token_dict_degrades_to_zero(self):
        self._thread('t1', {'id': 't1', 'assistant': 'claude',
                            'product': {'tokens': 'not a dict'}})
        self._thread('t2', {'id': 't2', 'assistant': 'claude',
                            'product': {'tokens': {'input': None,
                                                   'output': 'lots'}}})
        tok = hs.HypervisorSession.product_totals()['tokens']
        self.assertEqual(tok['total'], 0)
        self.assertEqual(tok['per_session_avg'], 0)


if __name__ == '__main__':
    unittest.main()
