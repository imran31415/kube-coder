"""Claude Code 2.1.353's "Trust this repository?" dialog (issue #1130).

Two isolated Builds sat on the dialog below and lost their initial prompt:

  * its wording was new, so `_pane_shows_trust_dialog` missed it and nothing
    answered it;
  * the CLI asks about the REPOSITORY ROOT, not the worktree it was opened
    in, so seeding `projects[<worktree>]` did not stop the dialog;
  * a paste into the modal was taken as delivered.

Covered here: detection of all three dialog generations, the keystrokes that
answer each one, trust seeding for a git worktree, and prompt delivery
through a simulated Claude session whose dialog swallows pastes.

Run with:    python3 -m unittest tests.trust_repository_dialog_test
(from charts/workspace/)
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import server  # noqa: E402

CTM = server.ClaudeTaskManager


# Claude Code 2.1.353, verbatim from the stalled Build's pane (#1130).
TRUST_REPO_2_1_353 = (
    " Trust this repository?\n"
    "\n"
    " /home/dev/kube-coder\n"
    " Opened from /home/dev/.worktrees/kube-coder/issue-1113\n"
    "\n"
    " Files here can run code without asking. Learn more\n"
    "\n"
    " ❯ No, exit\n"
    "   Yes, I trust this repository\n"
    "\n"
    " enter to confirm · esc to cancel\n"
)

TRUST_REPO_2_1_353_YES_SELECTED = TRUST_REPO_2_1_353.replace(
    " ❯ No, exit\n   Yes, I trust this repository\n",
    "   No, exit\n ❯ Yes, I trust this repository\n")

# Claude Code 2.1.310: "No, exit" first, no numbering (#810).
TRUST_FOLDER_2_1_310 = (
    " Quick safety check: Is this a project you created or one you trust?\n"
    " Claude Code'll be able to read, edit, and execute files here.\n"
    " ❯ No, exit\n"
    "   Yes, I trust this folder\n"
    " Enter to confirm · Esc to cancel\n"
)

# Older numbered layout, selector on "Yes".
TRUST_FOLDER_NUMBERED = (
    "│ Quick safety check: Is this a project you created or one you trust? │\n"
    "│ ❯ 1. Yes, I trust this folder                                     │\n"
    "│   2. No, exit                                                     │\n"
)

# A future rename: neither the question nor the folder/repository noun is one
# we know, but the shape — a live "No, exit" / "Yes, I trust …" select at
# the foot of the screen — is the same dialog.
TRUST_RENAMED = (
    " Allow this workspace?\n"
    " /home/dev/project\n"
    " ❯ No, exit\n"
    "   Yes, I trust this workspace\n"
    " enter to confirm · esc to cancel\n"
)

COMPOSER_READY = (
    "╭──────────────────────────────────────────────╮\n"
    "│ >                                            │\n"
    "╰──────────────────────────────────────────────╯\n"
    "  ? for shortcuts\n"
)

# An agent reading this very issue: the dialog's text is in the TRANSCRIPT,
# and the live composer sits below it. Not a dialog — answering it would send
# Down/Enter into a working session.
TRANSCRIPT_QUOTING_THE_DIALOG = (
    "● Read the issue:\n"
    "   Trust this repository?\n"
    "   Files here can run code without asking. Learn more\n"
    "   ❯ No, exit\n"
    "     Yes, I trust this repository\n"
    "\n" + COMPOSER_READY
)

API_KEY_DIALOG = (
    " Detected a custom API key in your environment\n"
    " Do you want to use this API key?\n"
    " ❯ 1. Yes\n"
    "   2. No (recommended)\n"
    " Enter to confirm · Esc to cancel\n"
)


class DetectionTests(unittest.TestCase):
    def test_every_dialog_generation_is_detected(self):
        for name, pane in [('2.1.353', TRUST_REPO_2_1_353),
                           ('2.1.353 yes', TRUST_REPO_2_1_353_YES_SELECTED),
                           ('2.1.310', TRUST_FOLDER_2_1_310),
                           ('numbered', TRUST_FOLDER_NUMBERED),
                           ('renamed', TRUST_RENAMED)]:
            with self.subTest(name):
                self.assertTrue(CTM._pane_shows_trust_dialog(pane))
                self.assertTrue(CTM._pane_shows_blocking_modal(pane))

    def test_composer_and_quoted_transcript_are_not_a_dialog(self):
        for pane in (COMPOSER_READY, TRANSCRIPT_QUOTING_THE_DIALOG, None, ''):
            with self.subTest(pane=pane):
                self.assertFalse(CTM._pane_shows_trust_dialog(pane))
                self.assertFalse(CTM._pane_shows_blocking_modal(pane))

    def test_option_prose_without_a_selector_is_not_the_generic_dialog(self):
        pane = ("No, exit\nYes, I trust this workspace\n")
        self.assertFalse(CTM._pane_shows_trust_dialog(pane))

    def test_api_key_dialog_is_a_blocking_modal_but_not_the_trust_dialog(self):
        self.assertFalse(CTM._pane_shows_trust_dialog(API_KEY_DIALOG))
        self.assertTrue(CTM._pane_shows_blocking_modal(API_KEY_DIALOG))


class AnswerKeysTests(unittest.TestCase):
    """Down to "Yes", then Enter — and never Enter on "No, exit"."""

    def test_2_1_353_moves_down_then_confirms(self):
        self.assertEqual(('Down',),
                         CTM._trust_dialog_answer_keys(TRUST_REPO_2_1_353))
        self.assertEqual(
            ('Enter',),
            CTM._trust_dialog_answer_keys(TRUST_REPO_2_1_353_YES_SELECTED))

    def test_2_1_310_moves_down(self):
        self.assertEqual(('Down',),
                         CTM._trust_dialog_answer_keys(TRUST_FOLDER_2_1_310))

    def test_numbered_layout_confirms_the_selected_yes(self):
        self.assertEqual(('Enter',),
                         CTM._trust_dialog_answer_keys(TRUST_FOLDER_NUMBERED))

    def test_renamed_dialog_moves_down(self):
        self.assertEqual(('Down',),
                         CTM._trust_dialog_answer_keys(TRUST_RENAMED))

    def test_clear_trust_dialog_answers_2_1_353_without_exiting(self):
        panes = iter([TRUST_REPO_2_1_353, TRUST_REPO_2_1_353_YES_SELECTED,
                      COMPOSER_READY])
        with mock.patch.object(CTM, '_capture_pane',
                               side_effect=lambda s: next(panes)), \
             mock.patch.object(server.subprocess, 'run',
                               return_value=mock.Mock(returncode=0)) as run, \
             mock.patch.object(server.time, 'sleep'):
            self.assertEqual(CTM._clear_trust_dialog('sess'), (True, True))
        self.assertEqual([c.args[0][4:] for c in run.call_args_list],
                         [['Down'], ['Enter']])


def _git(*args, cwd):
    subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True,
                   text=True)


class WorktreeTrustSeedTests(unittest.TestCase):
    """2.1.353 asks about the repository root for a worktree, so the seed must
    cover the root as well as the folder the CLI is opened in."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = os.path.join(self.tmp, '.claude.json')
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(self.repo)
        _git('init', '-q', cwd=self.repo)
        _git('-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
             'commit', '-q', '--allow-empty', '-m', 'init', cwd=self.repo)
        self.wt = os.path.join(self.tmp, 'worktrees', 'issue-1')
        _git('worktree', 'add', '-q', '-b', 'kc/issue-1', self.wt,
             cwd=self.repo)

    def _projects(self):
        with open(self.cfg) as f:
            return json.load(f)['projects']

    def test_worktree_and_main_repo_root_are_both_trusted(self):
        self.assertTrue(CTM._ensure_claude_trust(self.wt, config_path=self.cfg))
        projects = self._projects()
        self.assertIs(projects[self.wt]['hasTrustDialogAccepted'], True)
        self.assertIs(projects[self.repo]['hasTrustDialogAccepted'], True)

    def test_subfolder_of_a_worktree_also_trusts_its_toplevel(self):
        sub = os.path.join(self.wt, 'charts')
        os.makedirs(sub)
        self.assertTrue(CTM._ensure_claude_trust(sub, config_path=self.cfg))
        projects = self._projects()
        for path in (sub, self.wt, self.repo):
            self.assertIs(projects[path]['hasTrustDialogAccepted'], True, path)

    def test_a_clobbered_root_entry_is_reseeded(self):
        real = CTM._write_claude_trust
        calls = {'n': 0}

        def drop_root(paths, **kw):
            wrote = real(paths, **kw)
            calls['n'] += 1
            if calls['n'] == 1:       # a concurrent CLI drops the root entry
                with open(self.cfg) as f:
                    cfg = json.load(f)
                del cfg['projects'][self.repo]
                with open(self.cfg, 'w') as f:
                    json.dump(cfg, f)
            return wrote

        with mock.patch.object(CTM, '_write_claude_trust', drop_root), \
             mock.patch.object(server.time, 'sleep'):
            self.assertTrue(CTM._ensure_claude_trust(self.wt,
                                                     config_path=self.cfg))
        self.assertEqual(calls['n'], 2)
        self.assertIs(self._projects()[self.repo]['hasTrustDialogAccepted'],
                      True)

    def test_trust_paths_outside_git_is_just_the_workdir(self):
        plain = os.path.join(self.tmp, 'plain')
        os.makedirs(plain)
        self.assertEqual(CTM._claude_trust_paths(plain), [plain])
        self.assertEqual(CTM._claude_trust_paths('/no/such/dir'),
                         ['/no/such/dir'])


class FakeClaude:
    """A tmux session running a Claude Code whose trust dialog eats pastes.

    Enough of the 2.1.353 TUI to drive the real delivery code: the dialog
    starts on "No, exit"; Down/Up move the selector; Enter confirms it (on
    "No, exit" the CLI exits, which a test must never see); a paste into the
    dialog is swallowed; a paste into the composer sits there until Enter
    sends it.
    """

    def __init__(self, dialog_at_start=True, dialog_on_paste=0,
                 dialog_after_submit=0, shows_busy=True):
        self.dialog = dialog_at_start
        self.selected = 'no'
        self.dialog_on_paste = dialog_on_paste   # pastes that pop the dialog
        # Submits after which a dialog pops up over the composer, AFTER the
        # Enter already sent the prompt (#1131 review, finding 4).
        self.dialog_after_submit = dialog_after_submit
        # False: the busy footer has not rendered yet after a submit.
        self.shows_busy = shows_busy
        self.keys = []
        self.box = ''
        self.busy = False
        self.exited = False
        self.sent = []
        self.swallowed = 0
        self.buffers = {}
        self.now = 1000.0

    def pane(self, _session=None):
        if self.exited:
            return None
        if self.dialog:
            pane = TRUST_REPO_2_1_353
            return (pane if self.selected == 'no'
                    else TRUST_REPO_2_1_353_YES_SELECTED)
        footer = ('  esc to interrupt\n' if self.busy and self.shows_busy
                  else '  ? for shortcuts\n')
        return ('╭──────────────────────────────────────────────╮\n'
                f'│ > {self.box:<43}│\n'
                '╰──────────────────────────────────────────────╯\n'
                + footer)

    def run(self, cmd, *a, **k):
        ok = mock.Mock(returncode=0, stdout='', stderr='')
        if cmd[:1] != ['tmux']:
            return mock.Mock(returncode=1, stdout='', stderr='')
        op = cmd[1]
        if op == 'load-buffer':
            with open(cmd[-1]) as f:
                self.buffers[cmd[3]] = f.read()
        elif op == 'paste-buffer':
            text = self.buffers[cmd[cmd.index('-b') + 1]]
            if not self.dialog and self.dialog_on_paste:
                self.dialog_on_paste -= 1
                self.dialog, self.selected = True, 'no'
            if self.dialog:
                self.swallowed += 1
            else:
                self.box += text
        elif op == 'send-keys':
            keys = cmd[4:]
            if keys[:1] == ['-l']:
                return ok
            self.keys.extend(keys)
            for key in keys:
                self._key(key)
        return ok

    def _key(self, key):
        if self.dialog:
            if key == 'Down':
                self.selected = 'yes'
            elif key == 'Up':
                self.selected = 'no'
            elif key in ('Enter', 'Escape'):
                if key == 'Enter' and self.selected == 'yes':
                    self.dialog = False
                else:
                    self.exited = True
            return
        if key == 'Enter' and self.box:
            self.sent.append(self.box)
            self.box, self.busy = '', True
            if self.dialog_after_submit:
                self.dialog_after_submit -= 1
                self.dialog, self.selected = True, 'no'
        elif key in ('1', '2'):
            self.box += key            # a stray digit is typed, not obeyed
        elif key in ('C-u', 'Escape'):
            self.box = ''

    def sleep(self, s):
        self.now += s

    def time(self):
        return self.now


class DeliveryThroughTheDialogTests(unittest.TestCase):
    PROMPT = 'Fix issue 1130 end to end'

    def setUp(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        self.prompt_file = os.path.join(tmp, 'prompt.txt')
        with open(self.prompt_file, 'w') as f:
            f.write(self.PROMPT)

    def _drive(self, fake, fn, *args, **kw):
        with mock.patch.object(CTM, '_capture_pane', side_effect=fake.pane), \
             mock.patch.object(server.subprocess, 'run', side_effect=fake.run), \
             mock.patch.object(server.time, 'sleep', side_effect=fake.sleep), \
             mock.patch.object(server.time, 'time', side_effect=fake.time):
            return fn(*args, **kw)

    def test_launch_answers_the_2_1_353_dialog_then_delivers(self):
        fake = FakeClaude(dialog_at_start=True)
        delivered, saw = self._drive(
            fake, CTM._deliver_launch_prompt, 'sess', self.prompt_file, 'buf')
        self.assertFalse(fake.exited, 'confirmed "No, exit"')
        self.assertEqual((delivered, saw), (True, True))
        self.assertEqual(fake.sent, [self.PROMPT])

    def test_a_paste_the_dialog_swallowed_is_not_delivered(self):
        # The dialog pops up as the prompt is pasted; nothing ever reached
        # the composer, so this is NOT a delivery.
        fake = FakeClaude(dialog_at_start=False, dialog_on_paste=10)
        outcome = self._drive(
            fake, CTM._deliver_prompt_outcome, 'sess', self.prompt_file, 'buf',
            appear_timeout=5)
        self.assertNotEqual(outcome['state'], CTM.DELIVERED)
        self.assertEqual(fake.sent, [])
        self.assertFalse(fake.exited)

    def test_a_swallowed_paste_is_re_sent_once_the_dialog_clears(self):
        fake = FakeClaude(dialog_at_start=False, dialog_on_paste=1)
        delivered, saw = self._drive(
            fake, CTM._deliver_launch_prompt, 'sess', self.prompt_file, 'buf')
        self.assertFalse(fake.exited, 'confirmed "No, exit"')
        self.assertTrue(delivered)
        self.assertGreaterEqual(fake.swallowed, 1)
        self.assertEqual(fake.sent, [self.PROMPT])   # once, not stacked

    def test_a_modal_it_cannot_answer_stops_delivery_without_a_paste(self):
        # The API-key question is pre-answered in the config, never guessed
        # at on screen: report it, don't type into it.
        with mock.patch.object(CTM, '_capture_pane',
                               return_value=API_KEY_DIALOG), \
             mock.patch.object(server.subprocess, 'run',
                               return_value=mock.Mock(returncode=0)) as run, \
             mock.patch.object(server.time, 'sleep'):
            outcome = CTM._deliver_prompt_outcome(
                'sess', self.prompt_file, 'buf', appear_timeout=5,
                dialogs=CTM.DIALOGS_ANSWER)
        self.assertNotEqual(outcome['state'], CTM.DELIVERED)
        self.assertIn('dialog', outcome['reason'])
        run.assert_not_called()

    def test_wait_for_paste_never_lands_on_a_modal(self):
        # No fingerprint (tiny prompt) used to fall back to "the screen
        # changed", which the dialog satisfies.
        with mock.patch.object(CTM, '_capture_pane',
                               return_value=TRUST_REPO_2_1_353), \
             mock.patch.object(server.time, 'sleep'):
            landed, _ = CTM._wait_for_paste('sess', None, COMPOSER_READY,
                                            timeout=0)
        self.assertFalse(landed)

    def test_submit_is_not_confirmed_by_a_modal(self):
        # Enter "emptied the box" only because a dialog replaced it.
        with mock.patch.object(CTM, '_capture_pane',
                               return_value=TRUST_REPO_2_1_353), \
             mock.patch.object(server.subprocess, 'run',
                               return_value=mock.Mock(returncode=0)), \
             mock.patch.object(server.time, 'sleep'):
            sent = CTM._submit_and_confirm('sess', 'needle', COMPOSER_READY,
                                           tries=1, timeout=0)
        self.assertIsNot(sent, True)



# ── Review of PR #1131 ─────────────────────────────────────────────────────
# A dialog QUOTED on screen (in the transcript, or in the prompt sitting in
# the input box) must never be read as the live dialog: answering it types
# Down / `1` / Enter into a working session.

_QUOTE = (
    "● Reading issue #1130:\n"
    "   Trust this repository?\n"
    "   Files here can run code without asking. Learn more\n"
    "   ❯ No, exit\n"
    "     Yes, I trust this repository\n"
    "   Do you want to use this API key?\n"
    "\n"
)

# Busy: the spinner sits ABOVE the input box; bypass-mode footer below it.
QUOTE_ABOVE_BUSY_BOX = _QUOTE + (
    "✻ Thinking… (12s · esc to interrupt)\n"
    "\n"
    "╭──────────────────────────────────────────────╮\n"
    "│ >                                            │\n"
    "╰──────────────────────────────────────────────╯\n"
    "  ⏵⏵ bypass permissions on (shift+tab to cycle)\n"
)

# 2.1.353's rule-delimited composer, idle, bypass-mode footer.
QUOTE_ABOVE_RULE_COMPOSER = _QUOTE + (
    "────────────────────────────────────────────────\n"
    "❯ \n"
    "────────────────────────────────────────────────\n"
    "  ⏵⏵ bypass permissions on (shift+tab to cycle)\n"
)

# The quote is the PROMPT itself, sitting in the input box.
QUOTE_INSIDE_THE_BOX = (
    "╭──────────────────────────────────────────────╮\n"
    "│ > Please handle this dialog:                 │\n"
    "│ Trust this repository?                       │\n"
    "│ ❯ No, exit                                   │\n"
    "│   Yes, I trust this repository               │\n"
    "╰──────────────────────────────────────────────╯\n"
    "  ? for shortcuts\n"
)

QUOTE_INSIDE_THE_RULE_COMPOSER = (
    "────────────────────────────────────────────────\n"
    "❯ Please handle this dialog:\n"
    "  Trust this repository?\n"
    "  ❯ No, exit\n"
    "    Yes, I trust this repository\n"
    "────────────────────────────────────────────────\n"
    "  ⏵⏵ auto mode on (shift+tab to cycle)\n"
)


class QuotedDialogIsNotLiveTests(unittest.TestCase):
    PANES = {
        'quote above a busy box': QUOTE_ABOVE_BUSY_BOX,
        'quote above the 2.1.353 composer': QUOTE_ABOVE_RULE_COMPOSER,
        'quote inside the box': QUOTE_INSIDE_THE_BOX,
        'quote inside the 2.1.353 composer': QUOTE_INSIDE_THE_RULE_COMPOSER,
    }

    def test_not_a_trust_dialog_nor_a_modal(self):
        for name, pane in self.PANES.items():
            with self.subTest(name):
                self.assertFalse(CTM._pane_shows_trust_dialog(pane))
                self.assertFalse(CTM._pane_shows_blocking_modal(pane))

    def test_no_keys_for_a_quoted_dialog(self):
        for name, pane in self.PANES.items():
            with self.subTest(name):
                self.assertEqual((), CTM._trust_dialog_answer_keys(pane))

    def test_no_keys_without_an_option_line(self):
        # The historical `1` + Enter fallback would SUBMIT a composer.
        self.assertEqual((), CTM._trust_dialog_answer_keys(COMPOSER_READY))
        self.assertEqual((), CTM._trust_dialog_answer_keys(
            "  Do you trust the files in this folder?\n"))

    def test_a_trust_stall_is_not_recorded_for_a_quote(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with open(os.path.join(tmp, 'meta.json'), 'w') as f:
            json.dump({'task_id': 't'}, f)
        for name, pane in self.PANES.items():
            with self.subTest(name):
                meta = {}
                CTM._note_trust_stall(meta, tmp, pane)
                self.assertNotIn('stalled_at_trust_dialog', meta)


class ReviewDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _prompt(self, text):
        path = os.path.join(self.tmp, 'prompt.txt')
        with open(path, 'w') as f:
            f.write(text)
        return path

    def _drive(self, fake, fn, *args, **kw):
        with mock.patch.object(CTM, '_capture_pane', side_effect=fake.pane), \
             mock.patch.object(server.subprocess, 'run', side_effect=fake.run), \
             mock.patch.object(server.time, 'sleep', side_effect=fake.sleep), \
             mock.patch.object(server.time, 'time', side_effect=fake.time):
            return fn(*args, **kw)

    def test_a_prompt_quoting_the_dialog_is_sent_once(self):
        # Finding 1: the prompt in the box matched the markers, so the
        # "dialog" was answered with `1` + Enter, sending the box twice.
        text = "Handle 'Trust this repository?'"
        for dialogs in ('answer', 'detect'):
            with self.subTest(dialogs=dialogs):
                fake = FakeClaude(dialog_at_start=False)
                outcome = self._drive(
                    fake, CTM._deliver_prompt_outcome, 'sess',
                    self._prompt(text), 'buf', dialogs=dialogs)
                self.assertEqual(outcome['state'], CTM.DELIVERED)
                self.assertEqual(fake.sent, [text])
                self.assertNotIn('1', fake.keys)
                self.assertEqual(fake.box, '')

    def test_non_claude_launch_never_answers_a_dialog(self):
        # Finding 3: no dialog keys and no wait for Claude's composer.
        fake = FakeClaude(dialog_at_start=True)
        with mock.patch.object(CTM, '_wait_for_pane_ready',
                               return_value=False) as ready:
            self._drive(fake, CTM._deliver_launch_prompt, 'sess',
                        self._prompt('run the thing'), 'buf',
                        expect_composer=False)
        for key in ('Down', 'Up', '1'):
            self.assertNotIn(key, fake.keys)
        self.assertFalse(fake.exited)
        self.assertFalse(any(c.kwargs.get('expect_composer')
                             for c in ready.call_args_list))

    def test_follow_up_into_a_dialog_types_nothing_into_it(self):
        # Finding 3: a follow-up reports the dialog instead of answering it.
        fake = FakeClaude(dialog_at_start=True)
        start = fake.now
        outcome = self._drive(fake, CTM._deliver_prompt_outcome, 'sess',
                              self._prompt('next step'), 'buf')
        self.assertNotEqual(outcome['state'], CTM.DELIVERED)
        self.assertIn('dialog', outcome['reason'])
        for key in ('Down', 'Up', '1', 'Enter', 'Escape'):
            self.assertNotIn(key, fake.keys)
        self.assertFalse(fake.exited)
        self.assertLess(fake.now - start, 10)

    def test_follow_up_mode_follows_the_assistant(self):
        self.assertEqual(CTM._dialog_mode('claude'), 'detect')
        self.assertEqual(CTM._dialog_mode(None), 'detect')
        for other in ('opencode-openrouter', 'codex', 'ante'):
            self.assertIsNone(CTM._dialog_mode(other))

    def test_a_dialog_after_a_real_submit_does_not_re_send(self):
        # Finding 4: the Enter sent the prompt, THEN a dialog popped up, and
        # the busy footer had not drawn yet. One message, not two.
        fake = FakeClaude(dialog_at_start=False, dialog_after_submit=1,
                          shows_busy=False)
        text = 'ship the fix'
        outcome = self._drive(fake, CTM._deliver_prompt_outcome, 'sess',
                              self._prompt(text), 'buf', dialogs='answer')
        self.assertEqual(outcome['state'], CTM.DELIVERED)
        self.assertEqual(fake.sent, [text])
        self.assertFalse(fake.exited)


from tests import followup_delivery_test as _fd  # noqa: E402  (module only)


class FollowupDialogModeWiringTests(_fd._Base):
    """A follow-up hands delivery the mode for ITS assistant (finding 3)."""

    def setUp(self):
        super().setUp()
        p = mock.patch.object(server.subprocess, 'run',
                              side_effect=_fd._alive_tmux)
        p.start()
        self.addCleanup(p.stop)

    def _mode_for(self, assistant):
        self._task(assistant=assistant)
        fake = self._deliverer()
        with mock.patch.object(CTM, '_deliver_prompt_outcome',
                               wraps=fake) as spy:
            self.assertEqual(CTM.followup('t1', 'and then?')['kind'], 'sent')
        return spy.call_args.kwargs.get('dialogs', 'missing')

    def test_claude_detects_without_answering(self):
        self.assertEqual(self._mode_for('claude'), CTM.DIALOGS_DETECT)

    def test_other_assistants_get_no_modal_logic(self):
        self.assertIsNone(self._mode_for('opencode-openrouter'))

    def test_codex_too(self):
        self.assertIsNone(self._mode_for('codex'))

class TrustPathScopeTests(unittest.TestCase):
    """Finding 5: never widen trust to a home directory or `/`, and add the
    main root only for a LINKED worktree."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, 'dotfiles')
        os.makedirs(os.path.join(self.repo, 'proj'))
        _git('init', '-q', cwd=self.repo)
        self.sub = os.path.join(self.repo, 'proj')

    def test_plain_repo_subfolder_adds_only_its_toplevel(self):
        self.assertEqual(CTM._claude_trust_paths(self.sub),
                         [self.sub, self.repo])

    def test_a_home_directory_toplevel_is_never_added(self):
        with mock.patch.dict(os.environ, {'HOME': self.repo}):
            self.assertEqual(CTM._claude_trust_paths(self.sub), [self.sub])

    def test_listed_never_trust_paths_are_not_added(self):
        with mock.patch.object(CTM, 'TRUST_NEVER_WIDEN_TO',
                               ('/', self.repo)):
            self.assertEqual(CTM._claude_trust_paths(self.sub), [self.sub])

    def test_default_never_trust_list(self):
        for p in ('/', '/home/dev', '/home/ubuntu'):
            self.assertIn(p, CTM.TRUST_NEVER_WIDEN_TO)


# ── Review of PR #1131, round 2 ────────────────────────────────────────────

# Finding 1: a trust dialog quoted high up, and a LIVE permission prompt
# (which replaces the input box) below it.
QUOTE_ABOVE_A_PERMISSION_PROMPT = (
    "● From issue #1130:\n"
    "   Trust this repository?\n"
    "   ❯ No, exit\n"
    "     Yes, I trust this repository\n"
    "\n"
    "● Bash(git push -u origin HEAD)\n"
    "\n"
    " Do you want to proceed?\n"
    " ❯ 1. Yes\n"
    "   2. No, and tell Claude what to do differently (esc)\n"
)

# Finding 4: the prompt in the 2.1.353 input box contains a rule of ─.
RULE_INSIDE_THE_RULE_COMPOSER = (
    "────\n"
    "❯ compare these:\n"
    "────\n"
    "  Trust this repository?\n"
    "  ❯ No, exit\n"
    "    Yes, I trust this repository\n"
    "────\n"
    "  ⏵⏵ bypass permissions on (shift+tab to cycle)\n"
)

# The same quote in the input box with the default-mode footer.
QUOTE_IN_RULE_COMPOSER_SHORTCUTS_FOOTER = (
    "────────────────────────────────────────────────\n"
    "❯ compare:\n"
    "  ❯ No, exit\n"
    "    Yes, I trust this repository\n"
    "────────────────────────────────────────────────\n"
    "  ? for shortcuts\n"
)

# Finding 5: a setup modal whose body and options run well past ten lines
# below its heading.
LONG_AUTO_MODE_MODAL = (
    " Teach auto mode about your environment?\n"
    + "".join(f" Auto mode can learn about tool number {i} in your setup.\n"
              for i in range(12))
    + " ❯ 1. Yes, set it up\n"
    "   2. Not now\n"
    "   3. Don't show again\n"
    " Enter to confirm · Esc to cancel\n"
)


class Round2DetectionTests(unittest.TestCase):
    def test_a_quote_above_a_live_permission_prompt_is_not_live(self):
        pane = QUOTE_ABOVE_A_PERMISSION_PROMPT
        self.assertFalse(CTM._pane_shows_trust_dialog(pane))
        self.assertFalse(CTM._pane_shows_blocking_modal(pane))
        self.assertEqual((), CTM._trust_dialog_answer_keys(pane))

    def test_no_downs_are_sent_into_a_permission_prompt(self):
        with mock.patch.object(CTM, '_capture_pane',
                               return_value=QUOTE_ABOVE_A_PERMISSION_PROMPT), \
             mock.patch.object(server.subprocess, 'run') as run, \
             mock.patch.object(server.time, 'sleep'):
            self.assertEqual(CTM._clear_trust_dialog('sess'), (False, True))
        run.assert_not_called()

    def test_permission_prompt_is_not_flagged_as_a_trust_stall(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with open(os.path.join(tmp, 'meta.json'), 'w') as f:
            json.dump({'task_id': 't'}, f)
        meta = {}
        CTM._note_trust_stall(meta, tmp, QUOTE_ABOVE_A_PERMISSION_PROMPT)
        self.assertNotIn('stalled_at_trust_dialog', meta)

    def test_a_rule_inside_the_prompt_does_not_expose_it(self):
        for pane in (RULE_INSIDE_THE_RULE_COMPOSER,
                     QUOTE_IN_RULE_COMPOSER_SHORTCUTS_FOOTER):
            with self.subTest(pane=pane):
                self.assertFalse(CTM._pane_shows_trust_dialog(pane))
                self.assertFalse(CTM._pane_shows_blocking_modal(pane))
                self.assertEqual((), CTM._trust_dialog_answer_keys(pane))

    def test_a_long_setup_modal_is_still_a_modal(self):
        self.assertTrue(CTM._pane_shows_blocking_modal(LONG_AUTO_MODE_MODAL))
        self.assertFalse(CTM._pane_shows_trust_dialog(LONG_AUTO_MODE_MODAL))

    def test_a_permission_prompt_alone_is_not_a_blocking_modal(self):
        # A follow-up "1" answers it; refusing it as "covered" breaks approvals.
        pane = (" Do you want to proceed?\n ❯ 1. Yes\n"
                "   2. No, and tell Claude what to do differently (esc)\n")
        self.assertFalse(CTM._pane_shows_blocking_modal(pane))

    def test_yes_proceed_alone_is_not_the_trust_dialog(self):
        # 'Yes, proceed' is only the legacy trust answer next to 'No, exit';
        # in any other menu, answering it with Enter would approve something.
        pane = (" Do you want to run this?\n ❯ 1. Yes, proceed\n"
                "   2. No, cancel\n")
        self.assertFalse(CTM._pane_shows_trust_dialog(pane))
        self.assertEqual((), CTM._trust_dialog_answer_keys(pane))


class Round2DeliveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        self.prompt_file = os.path.join(tmp, 'prompt.txt')
        with open(self.prompt_file, 'w') as f:
            f.write('do the next step')

    def test_a_modal_that_appears_on_the_second_look_is_not_re_pasted(self):
        # Finding 2: the first wait sees an empty box, the second (after the
        # paste END marker) sees a modal. That is "covered", not "dropped".
        waits = iter([(False, COMPOSER_READY), (False, API_KEY_DIALOG)])
        with mock.patch.object(CTM, '_wait_for_paste',
                               side_effect=lambda *a, **k: next(
                                   waits, (False, API_KEY_DIALOG))), \
             mock.patch.object(CTM, '_capture_pane',
                               return_value=API_KEY_DIALOG), \
             mock.patch.object(server.subprocess, 'run',
                               return_value=mock.Mock(returncode=0)) as run, \
             mock.patch.object(server.time, 'sleep'):
            outcome = CTM._deliver_prompt_outcome(
                'sess', self.prompt_file, 'buf', appear_timeout=5)
        pastes = [c for c in run.call_args_list
                  if 'paste-buffer' in c.args[0]]
        self.assertEqual(len(pastes), 1)
        self.assertNotEqual(outcome['state'], CTM.DELIVERED)
        self.assertIn('dialog', outcome['reason'])

    def test_an_unreadable_box_after_a_blocked_submit_is_unknown(self):
        # Finding 3: after the dialog is answered the box cannot be read, so
        # the delivery is unknown, not delivered.
        unreadable = 'drawing…\n'
        with mock.patch.object(CTM, '_wait_for_paste',
                               return_value=(True, unreadable)), \
             mock.patch.object(CTM, '_submit_and_confirm',
                               return_value=CTM.SUBMIT_BLOCKED), \
             mock.patch.object(CTM, '_clear_blocking_modal',
                               return_value=(True, True)), \
             mock.patch.object(CTM, '_capture_pane', return_value=unreadable), \
             mock.patch.object(server.subprocess, 'run',
                               return_value=mock.Mock(returncode=0)), \
             mock.patch.object(server.time, 'sleep'):
            outcome = CTM._deliver_prompt_outcome(
                'sess', self.prompt_file, 'buf', dialogs=CTM.DIALOGS_ANSWER)
        self.assertEqual(outcome['state'], CTM.UNKNOWN)



# ── Final review of #1134 ──────────────────────────────────────────────────

class MaybeSentIsNeverRedeliveredTests(unittest.TestCase):
    """MUST 1: after a dialog interrupted a submit and was answered, a box
    that cannot be read means the prompt MAY have been sent. Re-pasting it
    later would run the whole task twice."""

    def setUp(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        self.tmp = tmp
        self.prompt_file = os.path.join(tmp, 'prompt.txt')
        with open(self.prompt_file, 'w') as f:
            f.write('run the whole task')

    def _blocked_submit(self, panes):
        """`panes` are what the screen shows once the dialog is answered."""
        panes = iter(panes)
        state = {'answered': False, 'p': None}

        def capture(_s):
            if not state['answered']:
                return COMPOSER_READY
            state['p'] = next(panes, state['p'])
            return state['p']

        def blocked(*a, **k):
            state['answered'] = True    # the dialog is answered after this
            return CTM.SUBMIT_BLOCKED

        with mock.patch.object(CTM, '_wait_for_paste',
                               return_value=(True, COMPOSER_READY)), \
             mock.patch.object(CTM, '_submit_and_confirm',
                               side_effect=blocked), \
             mock.patch.object(CTM, '_clear_blocking_modal',
                               return_value=(True, True)), \
             mock.patch.object(CTM, '_capture_pane', side_effect=capture), \
             mock.patch.object(server.subprocess, 'run',
                               return_value=mock.Mock(returncode=0)), \
             mock.patch.object(server.time, 'sleep'):
            return CTM._deliver_prompt_outcome(
                'sess', self.prompt_file, 'buf', dialogs=CTM.DIALOGS_ANSWER)

    def test_one_failed_capture_is_re_read_before_deciding(self):
        outcome = self._blocked_submit([None, COMPOSER_READY])
        self.assertEqual(outcome['state'], CTM.DELIVERED)

    def test_a_working_cli_is_proof_it_was_sent(self):
        busy = 'drawing…\n  esc to interrupt\n'
        outcome = self._blocked_submit([None, busy])
        self.assertEqual(outcome['state'], CTM.DELIVERED)

    def test_still_unreadable_is_unknown_and_maybe_sent(self):
        outcome = self._blocked_submit([None])
        self.assertEqual(outcome['state'], CTM.UNKNOWN)
        self.assertIs(outcome.get('maybe_sent'), True)

    def test_launch_reports_maybe_sent_as_none_and_does_not_retry(self):
        with mock.patch.object(CTM, '_wait_for_pane_ready', return_value=True), \
             mock.patch.object(CTM, '_capture_pane',
                               return_value=COMPOSER_READY), \
             mock.patch.object(CTM, '_deliver_prompt_outcome',
                               return_value={'state': CTM.UNKNOWN,
                                             'reason': 'x',
                                             'maybe_sent': True}) as dp:
            delivered, _ = CTM._deliver_launch_prompt('sess', '/f', 'buf')
        self.assertIsNone(delivered)
        self.assertEqual(dp.call_count, 1)

    def test_launch_record_marks_delivery_unknown(self):
        fields = CTM._launch_delivery_fields(None, saw_dialog=True)
        self.assertIsNone(fields['prompt_delivered'])
        self.assertIs(fields['prompt_delivery_unknown'], True)
        self.assertNotIn('stalled_at_trust_dialog', fields)
        self.assertEqual(CTM._launch_delivery_fields(False, True),
                         {'prompt_delivered': False,
                          'trust_dialog_answered': True,
                          'stalled_at_trust_dialog': True})
        self.assertEqual(CTM._launch_delivery_fields(True, False),
                         {'prompt_delivered': True})

    def test_the_reaper_never_re_pastes_a_maybe_sent_prompt(self):
        tasks = os.path.join(self.tmp, 'tasks')
        os.makedirs(os.path.join(tasks, 't1'))
        with open(os.path.join(tasks, 't1', 'prompt.txt'), 'w') as f:
            f.write('run the whole task')
        for delivered in (None, False):
            with self.subTest(prompt_delivered=delivered):
                with open(os.path.join(tasks, 't1', 'task.json'), 'w') as f:
                    json.dump({'task_id': 't1', 'status': 'waiting-for-input',
                               'prompt_delivered': delivered,
                               'prompt_delivery_unknown': True,
                               'last_activity_at': 0}, f)
                with mock.patch.object(CTM, 'TASKS_DIR', tasks), \
                     mock.patch.object(server.subprocess, 'run',
                                       return_value=mock.Mock(returncode=0)), \
                     mock.patch.object(CTM, '_redeliver_prompt') as redeliver, \
                     mock.patch.object(CTM, '_fail_undelivered') as fail:
                    out = CTM.reap_undelivered(now=10_000)
                self.assertEqual(out, {'retried': 0, 'errored': 0})
                redeliver.assert_not_called()
                fail.assert_not_called()


class FinalDetectionTests(unittest.TestCase):
    def test_a_quoted_input_box_above_a_live_modal_does_not_hide_it(self):
        # MUST 2: the agent printed the COMPOSER_READY fixture, then the
        # auto-mode modal came up.
        pane = ("● The fixture looks like this:\n" + COMPOSER_READY +
                "\n" + LONG_AUTO_MODE_MODAL)
        self.assertTrue(CTM._pane_shows_blocking_modal(pane))
        rule_quote = ("────\n❯ \n────\n  ? for shortcuts\n\n"
                      + TRUST_REPO_2_1_353)
        self.assertTrue(CTM._pane_shows_trust_dialog(rule_quote))
        self.assertEqual(('Down',), CTM._trust_dialog_answer_keys(rule_quote))

    def test_a_box_holding_the_quote_still_hides_it(self):
        for pane in (QUOTE_INSIDE_THE_BOX, QUOTE_INSIDE_THE_RULE_COMPOSER,
                     RULE_INSIDE_THE_RULE_COMPOSER,
                     QUOTE_IN_RULE_COMPOSER_SHORTCUTS_FOOTER):
            with self.subTest(pane=pane):
                self.assertFalse(CTM._pane_shows_trust_dialog(pane))

    def test_a_numbered_dialog_with_a_gt_selector_is_answered(self):
        # MUST 3: the old `>` selector.
        pane = ("  Do you trust the files in this folder?\n"
                "  > 1. Yes, I trust this folder\n"
                "    2. No, exit\n")
        self.assertTrue(CTM._pane_shows_trust_dialog(pane))
        self.assertEqual(('Enter',), CTM._trust_dialog_answer_keys(pane))
        moved = ("  Do you trust the files in this folder?\n"
                 "    1. Yes, proceed\n"
                 "  > 2. No, exit\n")
        self.assertEqual(('Up',), CTM._trust_dialog_answer_keys(moved))

    def test_a_reworded_yes_still_blocks_but_is_never_answered(self):
        # OPTIONAL 4: never confirm a preselected "No, exit".
        pane = TRUST_REPO_2_1_353.replace('Yes, I trust this repository',
                                          'Yes, continue')
        self.assertTrue(CTM._pane_shows_blocking_modal(pane))
        self.assertFalse(CTM._pane_shows_trust_dialog(pane))
        self.assertEqual((), CTM._trust_dialog_answer_keys(pane))

    def test_a_learn_more_line_under_the_options_is_allowed(self):
        # OPTIONAL 5.
        pane = TRUST_REPO_2_1_353.replace(
            ' enter to confirm', ' Learn more: https://example.invalid/trust\n'
            ' enter to confirm')
        self.assertTrue(CTM._pane_shows_trust_dialog(pane))

    def test_numbered_prose_in_a_modal_body_does_not_hide_its_heading(self):
        # OPTIONAL 6.
        pane = (" Teach auto mode about your environment?\n"
                " It will:\n"
                " 1. Detect your tools\n"
                " 2. Learn your build commands\n"
                " Then it asks before anything risky.\n"
                " ❯ Yes, set it up\n"
                "   Not now\n"
                " Enter to confirm · Esc to cancel\n")
        self.assertTrue(CTM._pane_shows_blocking_modal(pane))


if __name__ == '__main__':
    unittest.main()
