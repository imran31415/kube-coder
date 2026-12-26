"""The shared trigger-token Secret: how tokens are written, and its contract
with the chart's Role.

The workspace Role can `get`/`patch` exactly one Secret by name and `create`
Secrets (templates/serviceaccount.yaml). It cannot read or touch any other
Secret in its namespace, including the GitHub App private key (#558). So:

  * the name trigger_token_secret.py writes must be the name the Role grants,
    or every cron and page-watch save fails with Forbidden;
  * every write is a merge patch of one key (create only on first use), never
    an apply/replace of the whole object, so two triggers saved together cannot
    drop each other's tokens;
  * the token travels on stdin, never in argv.

kubectl is stubbed. What kubectl actually sends for these commands (a GET then
a PATCH for `patch`, a lone POST for `create -f -`) was checked against a fake
API server when this was written; that is why the Role grants `get` too.

Run:  python3 -m unittest tests.trigger_token_secret_test   (from charts/workspace/)
"""

import json
import os
import re
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
CHART = os.path.dirname(HERE)
sys.path.insert(0, CHART)

import trigger_token_secret as tts  # noqa: E402

TOKEN = 'tok-3vN_secret'
TOKEN_B64 = 'dG9rLTN2Tl9zZWNyZXQ='


class _R:
    def __init__(self, returncode=0, stderr=''):
        self.returncode = returncode
        self.stdout = ''
        self.stderr = stderr


class _Kubectl:
    """Replays scripted results per verb and records every call."""

    def __init__(self, patch=(), create=()):
        self.script = {'patch': list(patch), 'create': list(create)}
        self.calls = []

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw.get('input')))
        queue = self.script.get(argv[1])
        if queue is None:
            raise AssertionError(f'unexpected command: {argv}')
        return queue.pop(0) if queue else _R()

    def verbs(self):
        return [argv[1] for argv, _ in self.calls]


NOT_FOUND = _R(1, 'Error from server (NotFound): secrets "ws-alice-trigger-tokens" not found')
EXISTS = _R(1, 'Error from server (AlreadyExists): error when creating "STDIN": '
               'secrets "ws-alice-trigger-tokens" already exists')
FORBIDDEN = _R(1, 'Error from server (Forbidden): secrets "ws-alice-trigger-tokens" is forbidden')


class PutTests(unittest.TestCase):
    def put(self, kube):
        with mock.patch.object(tts.subprocess, 'run', kube):
            tts.put('alice', 'ws-alice', 'cron-alice-nightly', TOKEN)

    def test_an_existing_secret_gets_a_one_key_merge_patch(self):
        kube = _Kubectl()
        self.put(kube)
        self.assertEqual(kube.verbs(), ['patch'])
        argv, stdin = kube.calls[0]
        self.assertEqual(argv, ['kubectl', 'patch', 'secret', 'ws-alice-trigger-tokens',
                                '-n', 'ws-alice', '--type=merge',
                                '--patch-file=/dev/stdin'])
        self.assertEqual(json.loads(stdin), {'data': {'cron-alice-nightly': TOKEN_B64}})

    def test_the_first_save_creates_the_secret(self):
        kube = _Kubectl(patch=[NOT_FOUND])
        self.put(kube)
        self.assertEqual(kube.verbs(), ['patch', 'create'])
        argv, stdin = kube.calls[1]
        self.assertEqual(argv, ['kubectl', 'create', '-f', '-'])
        obj = json.loads(stdin)
        self.assertEqual(obj['kind'], 'Secret')
        self.assertEqual(obj['metadata']['name'], 'ws-alice-trigger-tokens')
        self.assertEqual(obj['metadata']['namespace'], 'ws-alice')
        self.assertEqual(obj['data'], {'cron-alice-nightly': TOKEN_B64})

    def test_the_new_secret_does_not_carry_the_legacy_cleanup_labels(self):
        """Operators delete the old per-trigger Secrets by these labels once
        a workspace has migrated; that must not take the shared one with them."""
        kube = _Kubectl(patch=[NOT_FOUND])
        self.put(kube)
        labels = json.loads(kube.calls[1][1])['metadata']['labels']
        self.assertNotIn(labels.get('app'), ('kube-coder-cron', 'kube-coder-page-watch'))
        self.assertEqual(labels['app'], tts.APP_LABEL)

    def test_losing_the_create_race_falls_back_to_a_patch(self):
        """A cron and a page watch saved together on a fresh workspace: both
        see NotFound, one create wins. The loser's token must still land."""
        kube = _Kubectl(patch=[NOT_FOUND, _R()], create=[EXISTS])
        self.put(kube)
        self.assertEqual(kube.verbs(), ['patch', 'create', 'patch'])
        self.assertEqual(json.loads(kube.calls[2][1]),
                         {'data': {'cron-alice-nightly': TOKEN_B64}})

    def test_any_other_failure_raises_with_kubectls_reason(self):
        """_apply_k8s callers turn the exception into 'config saved but kubectl
        apply failed: …' and rotate_token rolls back on it; swallowing it would
        leave the CronJob holding a token the receiver no longer accepts."""
        for kube in (_Kubectl(patch=[FORBIDDEN]),
                     _Kubectl(patch=[NOT_FOUND], create=[FORBIDDEN]),
                     _Kubectl(patch=[NOT_FOUND, FORBIDDEN], create=[EXISTS])):
            with self.subTest(script=kube.script):
                with self.assertRaisesRegex(RuntimeError, 'Forbidden'):
                    self.put(kube)

    def test_the_token_never_appears_on_a_command_line(self):
        for kube in (_Kubectl(), _Kubectl(patch=[NOT_FOUND, _R()], create=[EXISTS])):
            self.put(kube)
            for argv, _ in kube.calls:
                joined = ' '.join(argv)
                self.assertNotIn(TOKEN, joined)
                self.assertNotIn(TOKEN_B64, joined)


class DropTests(unittest.TestCase):
    def test_drop_nulls_only_its_own_key(self):
        kube = _Kubectl()
        with mock.patch.object(tts.subprocess, 'run', kube):
            tts.drop('alice', 'ws-alice', 'pw-alice-docs')
        self.assertEqual(kube.verbs(), ['patch'])
        self.assertEqual(kube.calls[0][0][3], 'ws-alice-trigger-tokens')
        self.assertEqual(json.loads(kube.calls[0][1]), {'data': {'pw-alice-docs': None}})

    def test_drop_is_best_effort(self):
        """Deleting a trigger must not fail because its token is already gone."""
        kube = _Kubectl(patch=[NOT_FOUND])
        with mock.patch.object(tts.subprocess, 'run', kube):
            tts.drop('alice', 'ws-alice', 'pw-alice-docs')
        self.assertEqual(kube.verbs(), ['patch'])


class ChartContractTests(unittest.TestCase):
    """The Role and this module must agree on the one Secret name."""

    def setUp(self):
        with open(os.path.join(CHART, 'templates', 'serviceaccount.yaml')) as f:
            self.role = f.read()

    def test_role_scopes_get_and_patch_to_the_name_this_module_writes(self):
        m = re.search(r'\$tokenSecret := printf "([^"]+)" \.Values\.user\.name', self.role)
        self.assertIsNotNone(m, 'serviceaccount.yaml no longer defines $tokenSecret')
        self.assertEqual(m.group(1) % 'alice', tts.secret_name('alice'))
        self.assertIn('resourceNames: [{{ $tokenSecret | quote }}]\n'
                      '  verbs: ["get", "patch"]', self.role)

    def test_the_verbs_this_module_uses_are_all_granted(self):
        """patch needs get+patch on the name (kubectl GETs first); create is
        unscoped. Nothing here deletes, updates or lists a Secret."""
        src = open(tts.__file__).read()
        verbs = set(re.findall(r"\['kubectl', '(\w+)'", src))
        self.assertEqual(verbs, {'patch', 'create'})


if __name__ == '__main__':
    unittest.main()
