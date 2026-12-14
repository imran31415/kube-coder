"""Server-side registry for the DeepSeek Harness assistant (issue #639).

The acceptance criteria that matter here are the gating ones. Since #702 they
split in two: the entry is LISTED on binary presence alone (an older image
without `dsh` still doesn't offer it), but it is only LAUNCHABLE once the key
exists. A keyless workspace therefore sees the entry marked ready=False with
the key it needs, and every launch path refuses it — discoverable, never
broken.

Run with:   python3 -m unittest tests.dsh_assistant_test   (from charts/workspace/)
"""

import contextlib
import os
import shlex
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import hypervisor_session as hv  # noqa: E402
import server  # noqa: E402

CTM = server.ClaudeTaskManager
DSH = 'deepseek-harness'


def _ids(assistants):
    return [a['id'] for a in assistants]


def _entry(assistants, aid):
    return next((a for a in assistants if a['id'] == aid), None)


class _GateBase(unittest.TestCase):
    """available_assistants() reads PATH, os.environ and the stored provider
    keys; pin all three. `stored` is what the user set in Settings, which
    ProviderKeysManager persists on the PVC — it must be stubbed rather than
    left to the real file, or a run inside a workspace pod would read that
    pod's keys and stop testing anything."""

    # A workspace with nothing else configured, so the assertions are about
    # `dsh` alone rather than about whatever this machine happens to have set.
    BASE_ENV = {}

    def listed(self, env, which, stored=None):
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(server.ProviderKeysManager, 'env_overlay',
                                  return_value=dict(stored or {})), \
                mock.patch.object(server.shutil, 'which',
                                  side_effect=lambda n: '/usr/local/bin/' + n
                                  if n in which else None):
            return CTM.available_assistants()


class GatingTest(_GateBase):
    def test_listed_and_ready_with_binary_and_key(self):
        out = self.listed({'DEEPSEEK_API_KEY': 'sk-x'}, {'dsh'})
        self.assertIn(DSH, _ids(out))
        self.assertTrue(_entry(out, DSH)['ready'])
        self.assertNotIn('needs', _entry(out, DSH))

    def test_listed_but_not_ready_with_binary_and_no_key(self):
        # #702: the entry stays visible so the user can discover it, and
        # carries the key it is waiting for. Hiding it made a correct install
        # look like a failed one.
        out = self.listed({}, {'dsh'})
        self.assertIn(DSH, _ids(out))
        self.assertIs(_entry(out, DSH)['ready'], False)
        self.assertEqual(_entry(out, DSH)['needs'], 'DEEPSEEK_API_KEY')

    def test_every_other_entry_is_ready(self):
        # The uniform wire shape: a client tests `ready`, never "field absent
        # means ready".
        for a in self.listed({}, {'dsh', 'codex', 'agy'}):
            with self.subTest(assistant=a['id']):
                self.assertIn('ready', a)
                if a['id'] not in (DSH, 'opencode-deepseek'):
                    self.assertTrue(a['ready'])

    def test_absent_with_key_but_no_binary(self):
        # An older image that predates the install: the entry is simply not
        # listed, and nothing else changes.
        out = self.listed({'DEEPSEEK_API_KEY': 'sk-x'}, {'ante'})
        self.assertNotIn(DSH, _ids(out))
        self.assertIn('claude', _ids(out))
        self.assertIn('ante', _ids(out))

    def test_core_image_lists_claude_alone(self):
        # #1038: the lean `core` image ships Claude Code and no other agent
        # CLI. Keys for the others must not conjure entries that cannot run.
        out = self.listed({'DEEPSEEK_API_KEY': 'sk-x', 'OPENROUTER_API_KEY': 'sk-or',
                           'OPENCODE_API_KEY': 'sk-oc'}, {'claude'})
        self.assertEqual(_ids(out), ['claude'])
        self.assertTrue(out[0]['default'])

    def test_absent_with_neither(self):
        # No binary => nothing to offer, not even a not-ready entry.
        self.assertNotIn(DSH, _ids(self.listed({}, set())))

    def test_a_not_ready_entry_is_never_the_default(self):
        # Flagging it default would seed every picker with an agent that
        # cannot run a turn.
        out = self.listed({}, {'dsh'})
        self.assertIs(_entry(out, DSH)['default'], False)
        self.assertTrue(_entry(out, 'claude')['default'])

    def test_an_older_image_leaves_the_other_assistants_alone(self):
        with_dsh = self.listed({'DEEPSEEK_API_KEY': 'sk-x'}, {'dsh', 'codex'})
        without = self.listed({'DEEPSEEK_API_KEY': 'sk-x'}, {'codex'})
        self.assertEqual([i for i in _ids(with_dsh) if i != DSH],
                         _ids(without))

    def test_coexists_with_the_opencode_deepseek_entry(self):
        # Explicit non-goal of #639: the existing OpenCode→DeepSeek path must
        # keep working. One key enables both, and they are different entries.
        out = _ids(self.listed({'DEEPSEEK_API_KEY': 'sk-x'}, {'dsh', 'opencode'}))
        self.assertIn('opencode-deepseek', out)
        self.assertIn(DSH, out)

    def test_the_opencode_entry_is_listed_not_ready_too(self):
        # Both DeepSeek entries disappeared together; both come back together.
        out = self.listed({}, {'opencode'})
        self.assertIn('opencode-deepseek', _ids(out))
        self.assertIs(_entry(out, 'opencode-deepseek')['ready'], False)

    def test_the_opencode_entry_needs_its_binary_to_appear_keyless(self):
        self.assertNotIn('opencode-deepseek', _ids(self.listed({}, set())))

    def test_a_key_lists_the_opencode_entry_ready_when_the_binary_is_there(self):
        out = self.listed({'DEEPSEEK_API_KEY': 'sk-x'}, {'opencode'})
        self.assertIn('opencode-deepseek', _ids(out))
        self.assertTrue(_entry(out, 'opencode-deepseek')['ready'])

    def test_a_key_alone_does_not_list_the_opencode_entry(self):
        # #1038: the lean `core` image ships no `opencode`, so a DeepSeek key
        # there must not offer an entry that cannot launch. (Before #1038 a key
        # alone listed it; every image then shipped `opencode`, so on the full
        # image nothing changes.)
        out = self.listed({'DEEPSEEK_API_KEY': 'sk-x'}, set())
        self.assertNotIn('opencode-deepseek', _ids(out))

    def test_carries_a_model_and_a_switcher_list(self):
        out = self.listed({'DEEPSEEK_API_KEY': 'sk-x'}, {'dsh'})
        entry = next(a for a in out if a['id'] == DSH)
        self.assertEqual(entry['label'], 'DeepSeek Harness')
        self.assertEqual(entry['model'], 'deepseek-v4-flash')
        self.assertEqual(entry['models'],
                         ['deepseek-v4-flash', 'deepseek-v4-pro'])
        self.assertEqual(entry['effort'], 'high')
        self.assertEqual(entry['effortCap'], 'max')

    def test_configured_model_leads_the_switcher(self):
        out = self.listed({'DEEPSEEK_API_KEY': 'sk-x',
                           'KC_DSH_MODEL': 'deepseek-v4-pro'}, {'dsh'})
        entry = next(a for a in out if a['id'] == DSH)
        self.assertEqual(entry['model'], 'deepseek-v4-pro')
        self.assertEqual(entry['models'][0], 'deepseek-v4-pro')
        # …and is not duplicated further down the list.
        self.assertEqual(entry['models'].count('deepseek-v4-pro'), 1)


class SelfServiceKeyTest(_GateBase):
    """A key set in Settings must enable the entry exactly like a pod-env one.

    ProviderKeysManager persists self-service keys on the PVC and applies them
    at CLI spawn, but never copies them into the server's own environ. The
    dropdown gated on os.environ alone, so a user could set a DeepSeek key,
    have it work the moment a turn ran, and still never be offered the
    assistant — which is how it presented on a workspace running v1.60.0.
    """

    def test_stored_key_lists_the_harness(self):
        out = self.listed({}, {'dsh'}, stored={'DEEPSEEK_API_KEY': 'sk-x'})
        self.assertIn(DSH, _ids(out))

    def test_stored_key_lists_the_opencode_deepseek_entry(self):
        out = self.listed({}, {'opencode'}, stored={'DEEPSEEK_API_KEY': 'sk-x'})
        self.assertIn('opencode-deepseek', _ids(out))
        self.assertTrue(_entry(out, 'opencode-deepseek')['ready'])

    def test_stored_key_still_needs_the_binary(self):
        out = self.listed({}, set(), stored={'DEEPSEEK_API_KEY': 'sk-x'})
        self.assertNotIn(DSH, _ids(out))

    def test_a_stored_key_flips_a_listed_entry_to_ready(self):
        # Acceptance: saving the key in Settings makes it usable on the next
        # picker load, with no redeploy — ProviderKeysManager persists it and
        # _provider_keys() merges it, so nothing has to restart.
        self.assertIs(_entry(self.listed({}, {'dsh'}, stored={}), DSH)['ready'],
                      False)
        self.assertTrue(_entry(
            self.listed({}, {'dsh'}, stored={'DEEPSEEK_API_KEY': 'sk-x'}),
            DSH)['ready'])

    def test_stored_openrouter_and_zen_keys_list_their_entries(self):
        out = _ids(self.listed({}, {'opencode'}, stored={
            'OPENROUTER_API_KEY': 'sk-or', 'OPENCODE_API_KEY': 'sk-oc'}))
        self.assertIn('opencode-openrouter', out)
        self.assertIn('opencode-zen', out)

    def test_openrouter_and_zen_keys_need_the_opencode_binary(self):
        # #1038: on the core image (no `opencode`) the keys alone list nothing.
        out = _ids(self.listed({}, set(), stored={
            'OPENROUTER_API_KEY': 'sk-or', 'OPENCODE_API_KEY': 'sk-oc'}))
        self.assertNotIn('opencode-openrouter', out)
        self.assertNotIn('opencode-zen', out)

    def test_stored_key_overrides_the_pod_env(self):
        out = self.listed({'DEEPSEEK_API_KEY': 'sk-pod'}, {'dsh'},
                          stored={'DEEPSEEK_API_KEY': 'sk-user'})
        self.assertIn(DSH, _ids(out))

    def test_no_key_anywhere_lists_it_as_not_ready(self):
        out = self.listed({}, {'dsh'}, stored={})
        self.assertIs(_entry(out, DSH)['ready'], False)


class ModelListTest(unittest.TestCase):
    def test_builtin_list(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(CTM.available_models(DSH),
                             ['deepseek-v4-flash', 'deepseek-v4-pro'])

    def test_env_override_replaces_the_list(self):
        # The experimental vision model is not offered by default; an operator
        # who wants it curates the list.
        with mock.patch.dict(os.environ, {
                'KC_DSH_MODELS': 'deepseek-v4-pro, deepseek-v4-flash-vision-exp'},
                clear=True):
            self.assertEqual(CTM.available_models(DSH),
                             ['deepseek-v4-pro', 'deepseek-v4-flash-vision-exp'])

    def test_resolve_model_rejects_anything_off_the_list(self):
        # Webhooks and CLI callers are free-form, so the boundary is defended.
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(CTM.resolve_model(DSH, 'gpt-9'), 'deepseek-v4-flash')
            self.assertEqual(CTM.resolve_model(DSH, 'deepseek-v4-pro'),
                             'deepseek-v4-pro')


class EffortTest(unittest.TestCase):
    def test_cap_table_mirrors_the_adapter_module(self):
        # Same lockstep discipline the existing cap table has: the two live in
        # separate modules because server imports hypervisor_session, not the
        # other way round.
        self.assertEqual(CTM._EFFORT_CAP, hv.EFFORT_CAP)
        self.assertEqual(CTM._EFFORT_CAP[DSH], 'max')

    def test_vocab_mirrors_the_adapter(self):
        self.assertEqual(CTM._DSH_EFFORT_VOCAB,
                         hv.DeepseekHarnessAdapter._EFFORT_NATIVE)

    def test_delivery_and_cap_tables_stay_in_lockstep(self):
        self.assertEqual(set(CTM._EFFORT_DELIVERY), set(CTM._EFFORT_CAP))

    def test_nothing_clamps_because_max_is_real(self):
        for level in CTM._EFFORT_LEVELS:
            with self.subTest(level=level):
                self.assertEqual(CTM.resolve_native_effort(DSH, level), level)

    def test_cli_args_translate_into_the_harness_vocabulary(self):
        for canonical, native in (('low', 'low'), ('medium', 'high'),
                                  ('high', 'high'), ('xhigh', 'max'),
                                  ('max', 'max')):
            with self.subTest(effort=canonical):
                self.assertEqual(CTM.effort_cli_args(DSH, canonical),
                                 ['--effort', native])

    def test_no_flag_when_effort_is_unset_or_unknown(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            # Unset falls back to the built-in default rather than nothing…
            self.assertEqual(CTM.effort_cli_args(DSH, ''), ['--effort', 'high'])
        self.assertEqual(CTM.effort_cli_args(DSH, 'turbo'), ['--effort', 'high'])

    def test_it_takes_a_flag_not_an_env_var(self):
        self.assertEqual(CTM.effort_env(DSH, 'max'), {})

    def test_the_flag_delivery_shape_does_not_disturb_the_others(self):
        self.assertEqual(CTM.effort_cli_args('codex', 'high'),
                         ['-c', 'model_reasoning_effort=high'])
        self.assertEqual(CTM.effort_cli_args('claude', 'high'), [])
        self.assertEqual(CTM.effort_env('claude', 'high'),
                         {'CLAUDE_CODE_EFFORT_LEVEL': 'high'})


class AssistantCommandTest(unittest.TestCase):
    def cmd(self, **kw):
        with mock.patch.dict(os.environ, kw.pop('env', {}), clear=True):
            return CTM.assistant_command(DSH, **kw)

    def test_builds_run_the_bridge_in_serve_mode(self):
        # `dsh` ships no usable REPL: the `tui` profile is not among the
        # bundles the npm package installs, and `--profile headless` is
        # one-shot prose with no tool output.
        cmd = self.cmd()
        self.assertTrue(cmd.startswith(
            'python3 /tmp/browser/acp_bridge.py --serve '
            '--format pretty --cwd "$PWD"'))
        self.assertNotIn('dsh ', cmd)

    def test_the_pane_gets_prose_not_a_machine_format(self):
        """#639: the pane is read by a person on both surfaces — ttyd on web,
        TerminalView on mobile — and parsed by neither, so stream-json printed
        every event twice."""
        cmd = self.cmd()
        self.assertIn('--format pretty', cmd)
        self.assertNotIn('stream-json', cmd)

    def test_cwd_is_the_tasks_workdir(self):
        # create_task wraps this in `cd <workdir> && …` under `bash -lc`.
        self.assertIn('--cwd "$PWD"', self.cmd())

    @staticmethod
    def _flag(cmd, flag):
        """The value the shell would actually pass for `flag`."""
        argv = shlex.split(cmd)
        return argv[argv.index(flag) + 1]

    def test_model_is_passed(self):
        self.assertEqual(
            self._flag(self.cmd(model='deepseek-v4-pro'), '--model'),
            'deepseek-v4-pro')
        self.assertEqual(
            self._flag(self.cmd(env={'KC_DSH_MODEL': 'deepseek-v4-flash'}),
                       '--model'),
            'deepseek-v4-flash')

    def test_a_hostile_env_var_cannot_break_out_of_the_shell_command(self):
        # It must survive as exactly ONE argument, metacharacters and all —
        # not as a model name plus an injected command.
        hostile = "x'; touch /tmp/pwned; #"
        cmd = self.cmd(env={'KC_DSH_MODEL': hostile})
        self.assertEqual(self._flag(cmd, '--model'), hostile)
        argv = shlex.split(cmd)
        self.assertNotIn('touch', argv)
        self.assertNotIn(';', argv)

    def test_effort_rides_the_flag(self):
        self.assertEqual(self._flag(self.cmd(effort='xhigh'), '--effort'), 'max')

    def test_auto_approve_is_a_no_op(self):
        # A real difference from the other assistants: ACP permission requests
        # are JSON-RPC calls that must be answered inside the turn, and a tmux
        # pane cannot put that question to a user. The bridge always approves,
        # so the Build tab does not keep prompting the way it does for
        # claude/ante. Documented in docs/llm-setup.md.
        self.assertEqual(self.cmd(auto_approve=True), self.cmd(auto_approve=False))

    def test_other_assistants_are_untouched(self):
        self.assertEqual(CTM.assistant_command('ante'), 'ante')
        self.assertEqual(CTM.assistant_command('ante', auto_approve=True),
                         'ante --yolo')
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(CTM.assistant_command('opencode-deepseek'),
                             'opencode --model deepseek/deepseek-chat')


class ResolveAssistantTest(unittest.TestCase):
    """Listing is for discovery; LAUNCHING still requires the key (#702)."""

    @staticmethod
    def _pod(env, which):
        return (mock.patch.dict(os.environ, env, clear=True),
                mock.patch.object(server.ProviderKeysManager, 'env_overlay',
                                  return_value={}),
                mock.patch.object(server.shutil, 'which',
                                  side_effect=lambda n: '/x/' + n
                                  if n in which else None))

    def test_a_listed_but_keyless_harness_is_not_launchable(self):
        # The regression this pair guards: making the entry visible must not
        # make a webhook/cron able to spawn a doomed run.
        with contextlib.ExitStack() as st:
            for cm in self._pod({}, {'dsh'}):
                st.enter_context(cm)
            self.assertNotEqual(CTM.resolve_assistant(DSH), DSH)
            self.assertEqual(CTM.assistant_needs(DSH), 'DEEPSEEK_API_KEY')
            msg = CTM.assistant_not_ready_error(DSH)
            self.assertIn('DeepSeek Harness', msg)
            self.assertIn('DEEPSEEK_API_KEY', msg)
            self.assertIn('Settings', msg)

    def test_a_ready_harness_reports_no_missing_key(self):
        with contextlib.ExitStack() as st:
            for cm in self._pod({'DEEPSEEK_API_KEY': 'sk-x'}, {'dsh'}):
                st.enter_context(cm)
            self.assertEqual(CTM.assistant_needs(DSH), '')
            self.assertIsNone(CTM.assistant_not_ready_error(DSH))

    def test_an_unlisted_assistant_is_not_a_missing_key(self):
        # No binary: that is "this workspace cannot run it", which falls back
        # rather than telling the user to go buy a key.
        with contextlib.ExitStack() as st:
            for cm in self._pod({}, set()):
                st.enter_context(cm)
            self.assertEqual(CTM.assistant_needs(DSH), '')
            self.assertIsNone(CTM.assistant_not_ready_error(DSH))

    def test_selectable_when_enabled(self):
        with mock.patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'sk-x'},
                             clear=True), \
                mock.patch.object(server.shutil, 'which',
                                  side_effect=lambda n: '/x/' + n
                                  if n == 'dsh' else None):
            self.assertEqual(CTM.resolve_assistant(DSH), DSH)

    def test_rejected_when_not_enabled(self):
        # A webhook or cron asking for an assistant this workspace cannot run
        # must fall back loudly, not launch a broken task.
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(server.ProviderKeysManager, 'env_overlay',
                                  return_value={}), \
                mock.patch.object(server.shutil, 'which', return_value=None):
            self.assertNotEqual(CTM.resolve_assistant(DSH), DSH)


class LaunchPathRejectionTest(unittest.TestCase):
    """The launch paths refuse a listed-but-keyless assistant (#702).

    Making the entry visible is only half the fix; the other half is that
    choosing it cannot produce a build or a chat whose first turn dies with
    "Authentication Fails". Both create handlers answer 400 naming the key
    instead of silently substituting a different agent — a substitution would
    be worse than the error, because the user would watch some other agent do
    the work and never learn why.
    """

    def _handler(self, body):
        h = mock.Mock(spec=server.BrowserHandler)
        h.check_claude_auth.return_value = True
        h.read_json_body.return_value = body
        h._readonly_block.return_value = False
        self.responses = []
        h.send_json.side_effect = lambda o, s=200: self.responses.append((o, s))
        return h

    @staticmethod
    def _keyless_pod():
        """A pod with `dsh` installed and no DeepSeek key anywhere."""
        return (mock.patch.dict(os.environ, {}, clear=True),
                mock.patch.object(server.ProviderKeysManager, 'env_overlay',
                                  return_value={}),
                mock.patch.object(server.shutil, 'which',
                                  side_effect=lambda n: '/x/' + n
                                  if n == 'dsh' else None))

    def test_build_create_rejects_it_and_names_the_key(self):
        with contextlib.ExitStack() as st:
            for cm in self._keyless_pod():
                st.enter_context(cm)
            create = st.enter_context(mock.patch.object(
                server.ClaudeTaskManager, 'create_task'))
            h = self._handler({'prompt': 'hi', 'assistant': DSH})
            server.BrowserHandler.handle_claude_create_task(h)
        body, status = self.responses[-1]
        self.assertEqual(status, 400)
        self.assertIn('DEEPSEEK_API_KEY', body['error'])
        # The decisive assertion: no build was started at all.
        create.assert_not_called()

    def test_build_create_still_starts_a_ready_assistant(self):
        with contextlib.ExitStack() as st:
            for cm in (mock.patch.dict(os.environ,
                                       {'DEEPSEEK_API_KEY': 'sk-x'}, clear=True),
                       mock.patch.object(server.ProviderKeysManager,
                                         'env_overlay', return_value={}),
                       mock.patch.object(server.shutil, 'which',
                                         side_effect=lambda n: '/x/' + n
                                         if n == 'dsh' else None)):
                st.enter_context(cm)
            create = st.enter_context(mock.patch.object(
                server.ClaudeTaskManager, 'create_task',
                return_value={'task_id': 't1'}))
            h = self._handler({'prompt': 'hi', 'assistant': DSH})
            server.BrowserHandler.handle_claude_create_task(h)
        self.assertEqual(self.responses[-1][1], 201)
        self.assertEqual(create.call_args.kwargs['assistant'], DSH)

    def test_build_create_leaves_other_assistants_alone(self):
        # An unrelated request must not pay for this gate.
        with contextlib.ExitStack() as st:
            for cm in self._keyless_pod():
                st.enter_context(cm)
            create = st.enter_context(mock.patch.object(
                server.ClaudeTaskManager, 'create_task',
                return_value={'task_id': 't1'}))
            h = self._handler({'prompt': 'hi', 'assistant': 'claude'})
            server.BrowserHandler.handle_claude_create_task(h)
        self.assertEqual(self.responses[-1][1], 201)
        create.assert_called_once()

    def test_chat_create_rejects_it_and_opens_no_thread(self):
        with contextlib.ExitStack() as st:
            for cm in self._keyless_pod():
                st.enter_context(cm)
            for cm in (mock.patch.object(server, 'HYPERVISOR_ENABLED', True),
                       mock.patch.object(server, '_HYPERVISOR_AVAILABLE', True),
                       mock.patch.object(server, 'cto_available',
                                         return_value=True),
                       mock.patch.object(server.ProjectsManager, 'get_project',
                                         return_value=None)):
                st.enter_context(cm)
            create = st.enter_context(mock.patch.object(
                server.HypervisorSession, 'create'))
            h = self._handler({'message': 'hi', 'assistant': DSH})
            server.BrowserHandler.handle_hypervisor_create_thread(h)
        body, status = self.responses[-1]
        self.assertEqual(status, 400)
        self.assertIn('DEEPSEEK_API_KEY', body['error'])
        create.assert_not_called()


class RegistryEntryTest(unittest.TestCase):
    def test_entry_shape(self):
        self.assertEqual(CTM.ASSISTANTS[DSH],
                         {'id': DSH, 'label': 'DeepSeek Harness'})

    def test_the_id_matches_the_adapter_route(self):
        self.assertIsInstance(hv._adapter_for(DSH), hv.DeepseekHarnessAdapter)


if __name__ == '__main__':
    unittest.main()
