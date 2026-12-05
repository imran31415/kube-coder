"""Regression tests for the durable state and external-effect boundaries."""
import copy
import datetime
import os
import sys
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from provision_store import KubeStore, Conflict
from provision_backend import Backend
from dex_client import DexClient
from signup_errors import SignupError


class StoreTest(unittest.TestCase):
    def test_release_preserves_cas_and_expires_positive_lease(self):
        store = KubeStore('state')
        held = {'metadata': {'resourceVersion': '7'}, 'spec': {}}
        store.request = Mock(side_effect=[None, held, {}])
        with store.leader() as acquired:
            self.assertTrue(acquired)
        released = store.request.call_args.args[2]
        self.assertEqual(released['metadata']['resourceVersion'], '7')
        self.assertGreater(released['spec']['leaseDurationSeconds'], 0)
        self.assertEqual(released['spec']['renewTime'], '1970-01-01T00:00:00.000000Z')

    def test_acquire_sends_microtime_even_on_whole_second(self):
        # The API server rejects MicroTime without six fractional digits (400),
        # which left the lease held for its full 600s after every step.
        import provision_store
        store = KubeStore('state')
        store.request = Mock(side_effect=[None, {'metadata': {}, 'spec': {}}, {}])
        whole = datetime.datetime(2026, 11, 21, 3, 53, 25, 0, tzinfo=datetime.timezone.utc)
        with patch.object(provision_store.datetime, 'datetime', wraps=datetime.datetime) as dt:
            dt.now.return_value = whole
            with store.leader():
                pass
        acquired = store.request.call_args_list[1].args[2]
        self.assertEqual(acquired['spec']['renewTime'], '2026-11-21T03:53:25.000000Z')

    def test_live_lease_prevents_second_worker(self):
        store = KubeStore('state')
        store.request = Mock(return_value={'spec': {'renewTime': datetime.datetime.now(datetime.timezone.utc).isoformat(), 'leaseDurationSeconds': 600}})
        with store.leader() as acquired:
            self.assertFalse(acquired)
        store.request.assert_called_once()

    def test_creation_race_uses_winning_credentials(self):
        import base64
        store = KubeStore('state')
        store.request = Mock(side_effect=[None, Conflict(), {'data': {'secret': base64.b64encode(b'winner').decode()}}])
        self.assertEqual(store.credentials('123', lambda: {'secret': 'loser'}), {'secret': 'winner'})


class DexTest(unittest.TestCase):
    def client(self):
        client = DexClient.__new__(DexClient)
        client.messages = types.SimpleNamespace(Client=lambda **kw: types.SimpleNamespace(**kw),
            CreateClientReq=lambda **kw: kw, GetClientReq=lambda **kw: kw)
        return client

    def test_existing_client_must_match_secret_redirect_and_trust(self):
        valid = dict(secret='secret', redirect_uris=['https://owner.test/oauth2/callback'], public=False, trusted_peers=[])
        for change in ({}, {'secret': 'different'}, {'redirect_uris': ['https://attacker.test']}, {'public': True}, {'trusted_peers': ['other']}):
            with self.subTest(change=change):
                client = self.client()
                client.call = Mock(side_effect=[types.SimpleNamespace(already_exists=True), types.SimpleNamespace(client=types.SimpleNamespace(**(valid | change)))])
                if change:
                    with self.assertRaises(SignupError) as caught:
                        client.ensure('workspace-123', 'secret', valid['redirect_uris'][0])
                    self.assertEqual(caught.exception.code, 'identity_conflict')
                else:
                    client.ensure('workspace-123', 'secret', valid['redirect_uris'][0])

    def test_rpc_failure_is_safe_and_bounded(self):
        client = self.client()
        class RpcFailure(RuntimeError):
            def code(self):
                return types.SimpleNamespace(name='UNAVAILABLE')
        client.grpc = types.SimpleNamespace(RpcError=RpcFailure)
        client.api = Mock()
        client.api.DeleteClient.side_effect = RpcFailure('private upstream message')
        with self.assertRaises(SignupError) as caught:
            client.call('DeleteClient', {})
        self.assertEqual(caught.exception.code, 'dex_unavailable')
        client.api.DeleteClient.assert_called_once_with({}, timeout=10)


class BackendTest(unittest.TestCase):
    def test_lookup_tells_an_unknown_user_from_a_github_outage(self):
        import controller as real
        controller = Mock(GithubError=real.GithubError, _GH_LOGIN_RE=real._GH_LOGIN_RE, GITOPS_TOKEN='t')
        backend = Backend(controller, 'https://auth.test', True)
        for status, code in ((404, 'github_user_not_found'), (401, 'github_unavailable'),
                             (500, 'github_unavailable'), (0, 'github_unavailable')):
            controller._github_api.side_effect = real.GithubError('failed', status)
            with self.subTest(status=status), self.assertRaises(SignupError) as raised:
                backend.lookup('octocat')
            self.assertEqual(raised.exception.code, code)
        with self.assertRaises(SignupError) as raised:
            backend.lookup('not a login')
        self.assertEqual(raised.exception.code, 'invalid_request')

    def test_migration_rejects_shared_namespace_and_custom_hosts(self):
        controller = Mock()
        controller.WORKSPACE_DOMAIN = 'example.test'
        controller.ns_for_user.return_value = 'ws-octocat'
        backend = Backend(controller, 'https://auth.test', True)
        for namespace, url in [('coder', 'https://octocat.example.test'), ('ws-octocat', 'https://custom.test')]:
            controller.find_workspace.return_value = {'namespace': namespace, 'url': url}
            with self.assertRaises(SignupError):
                backend.validate_migration('octocat')
        controller.find_workspace.return_value = {'namespace': 'ws-octocat', 'url': 'https://octocat.example.test/'}
        backend.validate_migration('octocat')

    def test_missing_namespace_does_not_query_tenant_resources(self):
        controller = Mock(NAMESPACE='coder', WORKSPACE_PREFIX='ws-')
        controller.ns_for_user.return_value = 'ws-octocat'
        backend = Backend(controller, 'https://auth.test', True)
        backend.resource = Mock(return_value=None)
        self.assertTrue(backend.absent('octocat'))
        self.assertEqual([call.args[0] for call in backend.resource.call_args_list], ['namespace', 'namespace'])

    def test_job_is_pinned_to_published_commit_and_keeps_recovery_evidence(self):
        manifest = {'metadata': {'labels': {}}, 'spec': {'ttlSecondsAfterFinished': 3600,
            'template': {'spec': {'containers': [{'env': []}]}}}}
        controller = Mock()
        controller.build_job_manifest.return_value = copy.deepcopy(manifest)
        backend = Backend(controller, 'https://auth.test', True)
        backend.job = Mock(return_value=None)
        backend.deploy({'slug': 'octocat', 'operationId': 'abc', 'attempt': 1, 'gitCommit': 'a' * 40})
        created = controller._kubectl_apply.call_args.args[0]
        self.assertNotIn('ttlSecondsAfterFinished', created['spec'])
        self.assertEqual(created['spec']['template']['spec']['containers'][0]['env'], [{'name': 'GITOPS_COMMIT', 'value': 'a' * 40}])

    def test_a_refused_job_logs_why_without_the_token(self):
        manifest = {'metadata': {'labels': {}}, 'spec': {'template': {'spec': {'containers': [{'env': []}]}}}}
        controller = Mock()
        controller.KubectlError = type('KubectlError', (RuntimeError,), {})
        controller.build_job_manifest.return_value = manifest
        refusal = controller.KubectlError('kubectl apply failed')
        refusal.stderr = "denied: image must be pinned by digest; env GITOPS_TOKEN value 'tok-123'"
        controller._kubectl_apply.side_effect = refusal
        controller._redact.side_effect = lambda text: text.replace('tok-123', '***')
        backend = Backend(controller, 'https://auth.test', True)
        backend.job = Mock(return_value=None)
        with self.assertLogs('controller', 'INFO') as logs, self.assertRaises(SignupError) as raised:
            backend.deploy({'slug': 'octocat', 'operationId': 'abc', 'attempt': 1, 'gitCommit': 'a' * 40})
        self.assertEqual(raised.exception.code, 'deploy_failed')
        record = next(r for r in logs.records if getattr(r, 'event', '') == 'signup_job_apply_failed')
        self.assertIn('pinned by digest', record.fields['reason'])
        self.assertNotIn('tok-123', record.fields['reason'])

    def test_publish_passes_the_signup_workspace_options(self):
        controller = Mock(WORKSPACE_DOMAIN='example.test')
        options = {'buildMode': 'kaniko', 'runtimeClassName': '', 'keeperImage': ''}
        record = {'login': 'Octo', 'slug': 'octo', 'owner': '5', 'operationId': 'op'}
        Backend(controller, 'https://auth.test', True, options).publish(record, 'c', {'client-secret': 's', 'cookie-secret': 'k'})
        self.assertEqual(controller.gitops_publish.call_args.args[0]['workspace'], options)
        self.assertNotIn('pvcSize', controller.gitops_publish.call_args.args[0])
        sized = dict(options, pvcSize='10Gi', resources={'requests': {'cpu': '1', 'memory': '1Gi'},
                                                        'limits': {'cpu': '1', 'memory': '1Gi'}})
        Backend(controller, 'https://auth.test', True, sized).publish(record, 'c', {'client-secret': 's', 'cookie-secret': 'k'})
        published = controller.gitops_publish.call_args.args[0]
        self.assertEqual((published['pvcSize'], published['resources']), ('10Gi', sized['resources']))
        Backend(controller, 'https://auth.test', True).publish(record, 'c', {'client-secret': 's', 'cookie-secret': 'k'})
        self.assertNotIn('workspace', controller.gitops_publish.call_args.args[0])


DEPLOYED = {'metadata': {'generation': 1}, 'spec': {'replicas': 1},
            'status': {'observedGeneration': 1, 'availableReplicas': 1, 'updatedReplicas': 1}}


class ReadinessTest(unittest.TestCase):
    """`pending` names the first thing a new workspace still waits for."""

    def backend(self, shared_tls=False, **resources):
        controller = Mock(NAMESPACE='coder', WORKSPACE_PREFIX='ws-')
        controller.ns_for_user.return_value = 'ws-octo'
        controller.workspace_tls_secret.return_value = 'octo-example-test-tls'
        backend = Backend(controller, 'https://auth.test', shared_tls)
        backend.job = Mock(return_value=resources.pop('job', {'status': {'succeeded': 1}}))
        backend.job_failed = Mock(return_value=False)
        found = {'ws-octo': DEPLOYED, 'oauth2-proxy-octo': DEPLOYED,
                 'octo-example-test-tls': {'status': {'conditions': [{'type': 'Ready', 'status': 'True'}]}}}
        found.update(resources)
        backend.resource = Mock(side_effect=lambda kind, name, ns: found.get(name))
        return backend

    def test_each_missing_piece_in_order(self):
        record = {'slug': 'octo', 'operationId': 'op', 'attempt': 1}
        cases = (({'job': {'status': {}}}, 'job'), ({'ws-octo': None}, 'workspace'),
                 ({'oauth2-proxy-octo': dict(DEPLOYED, status={'availableReplicas': 0})}, 'oauth2-proxy'),
                 ({'octo-example-test-tls': None}, 'certificate'),
                 ({'octo-example-test-tls': {'status': {'conditions': [
                     {'type': 'Ready', 'status': 'False', 'reason': 'Issuing'}]}}}, 'certificate'),
                 ({}, None))
        for resources, waiting in cases:
            with self.subTest(waiting=waiting):
                self.assertEqual(self.backend(**resources).pending(record), waiting)

    def test_the_certificate_is_read_by_its_cert_manager_name_in_the_tenant_namespace(self):
        backend = self.backend()
        backend.pending({'slug': 'octo'})
        backend.resource.assert_any_call('certificates.cert-manager.io', 'octo-example-test-tls', 'ws-octo')

    def test_the_shared_certificate_is_never_waited_for(self):
        backend = self.backend(shared_tls=True, **{'octo-example-test-tls': None})
        self.assertIsNone(backend.pending({'slug': 'octo'}))
        self.assertNotIn('certificates.cert-manager.io', [c.args[0] for c in backend.resource.call_args_list])

    def test_a_gone_or_failed_job_and_an_unreadable_cluster_still_raise(self):
        backend = self.backend(job=None)
        with self.assertRaises(SignupError) as raised:
            backend.pending({'slug': 'octo'})
        self.assertEqual(raised.exception.code, 'deploy_failed')
        backend = self.backend()
        backend.resource.side_effect = SignupError('state_unavailable')
        with self.assertRaises(SignupError) as raised:
            backend.pending({'slug': 'octo'})
        self.assertEqual(raised.exception.code, 'state_unavailable')

    def test_waiting_for_a_certificate_is_logged_once_a_minute_with_the_reason(self):
        backend = self.backend(**{'octo-example-test-tls': {'status': {'conditions': [
            {'type': 'Ready', 'status': 'False', 'reason': 'RateLimited'}]}}})
        with patch('provision_backend.event') as logged:
            for _ in range(5):
                backend.pending({'slug': 'octo'})
        self.assertEqual(logged.call_count, 1)
        self.assertEqual(logged.call_args.kwargs['reason'], 'RateLimited')


class WorkspaceOptionsTest(unittest.TestCase):
    def test_defaults_to_the_safe_build_mode(self):
        from provision_backend import workspace_options
        self.assertEqual(workspace_options({}), {'buildMode': 'kaniko', 'runtimeClassName': '', 'keeperImage': ''})
        self.assertEqual(workspace_options({'SIGNUP_WORKSPACE_BUILD_MODE': 'buildkit',
                                            'SIGNUP_WORKSPACE_RUNTIME_CLASS': 'kata',
                                            'SIGNUP_WORKSPACE_KEEPER_IMAGE': 'ghcr.io/x/keeper:1.0.0'}),
                         {'buildMode': 'buildkit', 'runtimeClassName': 'kata', 'keeperImage': 'ghcr.io/x/keeper:1.0.0'})

    def test_bad_settings_stop_the_controller(self):
        from provision_backend import workspace_options
        for env in ({'SIGNUP_WORKSPACE_BUILD_MODE': 'docker'}, {'SIGNUP_WORKSPACE_BUILD_MODE': 'buildkit'},
                    {'SIGNUP_WORKSPACE_RUNTIME_CLASS': 'Kata Containers'},
                    {'SIGNUP_WORKSPACE_KEEPER_IMAGE': 'ghcr.io/x/keeper:1 "evil"'}):
            with self.subTest(env=env), self.assertRaises(ValueError):
                workspace_options(env)

    SIZE = {'SIGNUP_WORKSPACE_PVC_SIZE': '10Gi', 'SIGNUP_WORKSPACE_CPU_REQUEST': '100m',
            'SIGNUP_WORKSPACE_MEMORY_REQUEST': '512Mi', 'SIGNUP_WORKSPACE_CPU_LIMIT': '1',
            'SIGNUP_WORKSPACE_MEMORY_LIMIT': '2Gi'}

    def test_workspace_size_comes_from_settings(self):
        from provision_backend import workspace_options
        options = workspace_options(self.SIZE)
        self.assertEqual((options['pvcSize'], options['resources']),
                         ('10Gi', {'requests': {'cpu': '100m', 'memory': '512Mi'},
                                   'limits': {'cpu': '1', 'memory': '2Gi'}}))

    def test_a_size_that_could_never_schedule_stops_the_controller(self):
        from provision_backend import workspace_options
        for name, value, message in (('SIGNUP_WORKSPACE_PVC_SIZE', '10GB', 'Kubernetes quantity'),
                                     ('SIGNUP_WORKSPACE_MEMORY_LIMIT', '', 'Kubernetes quantity'),
                                     ('SIGNUP_WORKSPACE_CPU_REQUEST', '1500m', 'may not exceed'),
                                     ('SIGNUP_WORKSPACE_MEMORY_REQUEST', '3Gi', 'may not exceed')):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, message):
                workspace_options(dict(self.SIZE, **{name: value}))


class MigrationFilesTest(unittest.TestCase):
    def test_migration_preserves_values_and_original_credentials(self):
        import json
        import pathlib
        import tempfile
        import controller
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            user = root / 'users-private/octocat'
            (user / 'secrets').mkdir(parents=True)
            (user / 'values.yaml').write_text('custom: keep-me\n', encoding='utf-8')
            (user / 'secrets/oauth2.yaml').write_text('legacy: keep-me\n', encoding='utf-8')
            opts = {'slug': 'octocat', 'migrate': True, 'oidcIssuer': 'https://auth.test', 'ownerGithubId': '123'}
            with patch.object(controller.tempfile, 'mkdtemp', return_value=tmp), patch.object(controller.shutil, 'rmtree'), patch.object(controller, '_git', return_value='a' * 40), patch.object(controller, 'render_values_yaml', return_value='unused'):
                self.assertEqual(controller.gitops_publish(opts, 'workspace-123', 'new-secret', 'new-cookie'), 'a' * 40)
                self.assertEqual((user / 'values.yaml').read_text(), 'custom: keep-me\n')
                self.assertEqual((user / 'secrets/oauth2.yaml').read_text(), 'legacy: keep-me\n')
                overlay = json.loads((user / 'secrets/zz-dex.yaml').read_text())
                self.assertEqual(set(overlay), {'oauth2'})
                self.assertEqual(overlay['oauth2']['ownerGithubId'], '123')
                (user / 'secrets/zzz.yaml').write_text('oauth2: {}')
                with self.assertRaises(controller.ProvisionError):
                    controller.gitops_publish(opts, 'workspace-123', 'secret', 'cookie')
