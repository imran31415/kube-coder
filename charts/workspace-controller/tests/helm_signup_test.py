"""Render security boundaries with the real Helm binary; no cluster required."""
import json
import pathlib
import shutil
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]


@unittest.skipUnless(shutil.which('helm'), 'Helm not installed')
class HelmSignupTest(unittest.TestCase):
    def render(self, chart, *args, success=True):
        result = subprocess.run(['helm', 'template', 'test', str(ROOT / chart), *args],
                                capture_output=True, text=True, encoding='utf-8', timeout=60)
        if success:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
        return result.stdout + result.stderr

    def workspace(self, *extra, success=True):
        args = ['--set', 'user.name=octocat,user.host=octocat.example.test,ingress.auth.type=oauth2',
                '--set', 'oauth2.clientId=test,oauth2.clientSecret=test,oauth2.cookieSecret=AAAAAAAAAAAAAAAAAAAAAA==']
        return self.render('charts/workspace', *args, *extra, success=success)

    def test_legacy_provider_unchanged(self):
        text = self.workspace('--set', 'oauth2.githubUsers=octocat')
        self.assertIn('--provider=github', text)
        self.assertIn('--github-user=octocat', text)
        self.assertNotIn('--provider=oidc', text)

    def test_oidc_requires_numeric_owner(self):
        text = self.workspace('--set', 'oauth2.provider=oidc,oauth2.oidcIssuerUrl=https://auth.example.test', success=False)
        self.assertIn('ownerGithubId', text)
        self.workspace('--set', 'oauth2.provider=oidc,oauth2.ownerGithubId=octocat,oauth2.oidcIssuerUrl=https://auth.example.test', success=False)

    def test_oidc_owner_gate_and_shared_tls(self):
        text = self.workspace('--set', 'oauth2.provider=oidc,oauth2.ownerGithubId=123,oauth2.oidcIssuerUrl=https://auth.example.test,ingress.tls.sharedCertificate=true')
        for expected in ('--allowed-group=123', '--oidc-groups-claim=federated_claims.user_id', '--insecure-oidc-skip-nonce=false', '--code-challenge-method=S256'):
            self.assertIn(expected, text)
        self.assertNotIn('--github-user=', text)
        self.assertNotIn('cert-manager.io/cluster-issuer:', text)

    def test_signup_chart_is_opt_in(self):
        base = ['-f', str(ROOT / 'charts/workspace-controller/tests/test-values.yaml')]
        text = self.render('charts/workspace-controller', *base)
        self.assertNotIn('name: workspace-signup-oauth2', text)
        self.render('charts/workspace-controller', *base, '--set', 'signup.enabled=true', success=False)

    def test_signup_listener_and_csrf_secret(self):
        text = self.render('charts/workspace-controller', '-f', str(ROOT / 'charts/workspace-controller/tests/test-values.yaml'),
                           '-f', str(ROOT / 'charts/workspace-controller/tests/signup-values.yaml'))
        self.assertIn('--upstream=http://workspace-controller:8082/', text)
        self.assertIn('key: csrf-secret', text)
        self.assertIn('namespace: kube-coder-signup', text)
        self.assertIn('--cookie-name=__Host-kc_signup', text)
        self.assertIn('--api-route=^/api/.*', text)

    def test_signup_cluster_issuer_only_without_shared_certificate(self):
        args = ['-f', str(ROOT / 'charts/workspace-controller/tests/test-values.yaml'),
                '-f', str(ROOT / 'charts/workspace-controller/tests/signup-values.yaml')]
        self.assertNotIn('cert-manager.io/cluster-issuer: "le-test"', self.render('charts/workspace-controller', *args))
        text = self.render('charts/workspace-controller', *args, '--set', 'signup.clusterIssuer=le-test')
        self.assertIn('cert-manager.io/cluster-issuer: "le-test"', text)
        shared = self.render('charts/workspace-controller', *args, '--set', 'signup.clusterIssuer=le-test',
                             '--set', 'signup.sharedCertificate=true')
        self.assertNotIn('cert-manager.io/cluster-issuer: "le-test"', shared)

    def test_signup_allowlist_cap_is_configurable_and_validated(self):
        args = ['-f', str(ROOT / 'charts/workspace-controller/tests/test-values.yaml'),
                '-f', str(ROOT / 'charts/workspace-controller/tests/signup-values.yaml')]
        env = 'name: SIGNUP_ALLOWLIST_MAX_ENTRIES\n          value: "{}"'
        self.assertIn(env.format(1000), self.render('charts/workspace-controller', *args))
        self.assertIn(env.format(2500), self.render('charts/workspace-controller', *args,
                                                    '--set', 'signup.allowlist.maxEntries=2500'))
        for bad in ('0', '1.5', 'many'):
            with self.subTest(bad=bad):
                text = self.render('charts/workspace-controller', *args,
                                   '--set', f'signup.allowlist.maxEntries={bad}', success=False)
                self.assertIn('signup.allowlist.maxEntries must be a whole number', text)

    SIGNUP = ['-f', str(ROOT / 'charts/workspace-controller/tests/test-values.yaml'),
              '-f', str(ROOT / 'charts/workspace-controller/tests/signup-values.yaml')]

    def test_automatic_approval_is_off_by_default_and_wired_under_dex(self):
        text = self.render('charts/workspace-controller', *self.SIGNUP)
        env = 'name: {}\n          value: "{}"'
        for name, value in (('SIGNUP_AUTO_APPROVE', 'false'), ('SIGNUP_SEATS', '0'), ('SIGNUP_WAITLIST', 'false'),
                            ('SIGNUP_MIN_ACCOUNT_AGE_DAYS', '30'), ('SIGNUP_WAITLIST_MAX_ENTRIES', '2000'),
                            ('SIGNUP_SUPPORT_URL', ''), ('SIGNUP_WORKSPACE_BUILD_MODE', 'kaniko'),
                            ('SIGNUP_WORKSPACE_RUNTIME_CLASS', ''), ('SIGNUP_WORKSPACE_KEEPER_IMAGE', '')):
            with self.subTest(name=name):
                self.assertIn(env.format(name, value), text)
        on = self.render('charts/workspace-controller', *self.SIGNUP, '--set',
                         'signup.autoApprove.enabled=true,signup.autoApprove.seats=50,signup.sharedCertificate=true,'
                         'signup.waitlist.enabled=true,signup.supportUrl=https://help.example.test')
        for name, value in (('SIGNUP_AUTO_APPROVE', 'true'), ('SIGNUP_SEATS', '50'), ('SIGNUP_WAITLIST', 'true'),
                            ('SIGNUP_SUPPORT_URL', 'https://help.example.test')):
            with self.subTest(name=name):
                self.assertIn(env.format(name, value), on)
        # Dex admin creation renders workspaces too, so the build settings
        # reach the controller with public signup off.
        dex_only = self.render('charts/workspace-controller', *self.SIGNUP, '--set', 'signup.enabled=false')
        self.assertIn(env.format('SIGNUP_WORKSPACE_BUILD_MODE', 'kaniko'), dex_only)

    def test_each_bad_signup_setting_fails_with_its_reason(self):
        cases = (
            ('signup.autoApprove.enabled=true,signup.autoApprove.seats=0,signup.sharedCertificate=true',
             'seats must be at least 1'),
            ('signup.autoApprove.enabled=true,signup.autoApprove.seats=5', 'requires signup.sharedCertificate'),
            ('signup.enabled=false,signup.waitlist.enabled=true', 'require signup.enabled'),
            ('signup.autoApprove.seats=100001', 'seats must be a whole number'),
            ('signup.autoApprove.minAccountAgeDays=3651', 'minAccountAgeDays must be a whole number'),
            ('signup.autoApprove.minAccountAgeDays=-1', 'minAccountAgeDays must be a whole number'),
            ('signup.waitlist.maxEntries=0', 'waitlist.maxEntries must be a whole number'),
            ('signup.waitlist.maxEntries=5001', 'waitlist.maxEntries must be a whole number'),
            ('signup.supportUrl=http://help.example.test', 'supportUrl must start with https://'),
            ('signup.workspace.buildMode=docker', 'buildMode must be kaniko or buildkit'),
            ('signup.workspace.buildMode=buildkit', 'needs signup.workspace.runtimeClassName'),
            ('signup.workspace.runtimeClassName=Kata_Containers', 'runtimeClassName must be a RuntimeClass name'),
        )
        for setting, message in cases:
            with self.subTest(setting=setting):
                self.assertIn(message, self.render('charts/workspace-controller', *self.SIGNUP,
                                                   '--set', setting, success=False))
        self.render('charts/workspace-controller', *self.SIGNUP, '--set',
                    'signup.workspace.buildMode=buildkit,signup.workspace.runtimeClassName=kata')

    def test_production_settings_reach_the_controller_with_todays_defaults(self):
        text = self.render('charts/workspace-controller', *self.SIGNUP)
        env = 'name: {}\n          value: "{}"'
        for name, value in (('WORKSPACE_IMAGE_REPO', 'registry.digitalocean.com/resourceloop/coder'),
                            ('WORKSPACE_CLUSTER_ISSUER', 'letsencrypt-production'),
                            ('SIGNUP_WORKSPACE_PVC_SIZE', '20Gi'), ('SIGNUP_WORKSPACE_CPU_REQUEST', '250m'),
                            ('SIGNUP_WORKSPACE_MEMORY_REQUEST', '1Gi'), ('SIGNUP_WORKSPACE_CPU_LIMIT', '2'),
                            ('SIGNUP_WORKSPACE_MEMORY_LIMIT', '4Gi')):
            with self.subTest(name=name):
                self.assertIn(env.format(name, value), text)
        self.assertEqual(text.count('  replicas: 2\n'), 3)   # controller, signup proxy, admin proxy
        scaled = self.render('charts/workspace-controller', *self.SIGNUP, '--set',
                             'controller.replicas=4,signup.proxy.replicas=6,signup.proxy.resources.limits.cpu=1')
        self.assertIn('  replicas: 4\n', scaled)
        self.assertIn('  replicas: 6\n', scaled)
        self.assertIn('cpu: 1\n', scaled)

    def test_bad_capacity_settings_fail_with_their_reason(self):
        for setting, message in (('controller.replicas=1', 'controller.replicas must be'),
                                 ('signup.proxy.replicas=1', 'signup.proxy.replicas must be'),
                                 ('signup.workspace.pvcSize=20GB', 'signup.workspace.pvcSize must be a Kubernetes quantity'),
                                 ('signup.workspace.resources.requests.memory=lots',
                                  'signup.workspace.resources.requests.memory must be')):
            with self.subTest(setting=setting):
                self.assertIn(message, self.render('charts/workspace-controller', *self.SIGNUP,
                                                   '--set', setting, success=False))

    def test_parallel_sign_ins_keep_their_own_verifier(self):
        signup = self.render('charts/workspace-controller', *self.SIGNUP)
        self.assertIn('--cookie-csrf-per-request=true', signup)
        oidc = self.workspace('--set', 'oauth2.provider=oidc,oauth2.ownerGithubId=123,oauth2.oidcIssuerUrl=https://auth.example.test')
        self.assertIn('--cookie-csrf-per-request=true', oidc)
        self.assertNotIn('--cookie-csrf-per-request', self.workspace('--set', 'oauth2.githubUsers=octocat'))

    def test_controller_reads_certificates_and_ships_the_access_module(self):
        text = self.render('charts/workspace-controller', *self.SIGNUP)
        self.assertIn('- apiGroups: ["cert-manager.io"]\n  resources: ["certificates"]\n  verbs: ["get"]', text)
        self.assertIn('  signup_access.py: |\n', text)

    def test_provisioner_holds_everything_it_binds_for_the_controller(self):
        # The workspace chart binds the controller's ClusterRole in every
        # tenant namespace, and Kubernetes refuses a binding that grants more
        # than its creator holds. A rule added to the controller role but not
        # to the provisioner's fails every workspace deploy at runtime.
        # CI's Helm Lint job installs PyYAML and runs this file; other jobs
        # that have Helm but not PyYAML skip it.
        try:
            import yaml
        except ImportError:
            self.skipTest('PyYAML not installed')
        text = self.render('charts/workspace-controller', *self.SIGNUP)
        roles = {d['metadata']['name']: d['rules'] for d in yaml.safe_load_all(text)
                 if d and d.get('kind') == 'ClusterRole'}

        def grants(rules):
            return {(group, resource, verb) for rule in rules for group in rule.get('apiGroups', [])
                    for resource in rule.get('resources', []) for verb in rule.get('verbs', [])}

        held = grants(roles['workspace-provisioner'])
        missing = {g for g in grants(roles['workspace-controller'])
                   if g not in held and (g[0], g[1], '*') not in held}
        self.assertEqual(missing, set())

    def test_dex_private_admin_api_and_shared_storage(self):
        text = self.render('charts/dex', '-f', str(ROOT / 'charts/dex/tests/test-values.yaml'))
        for expected in ('replicas: 2', 'type: kubernetes', 'tlsClientCA: /grpc/ca.crt', 'useLoginAsID: false', 'app: workspace-controller'):
            self.assertIn(expected, text)
        self.assertNotIn('kind: ClusterRole', text)
        self.assertIn('service: {name: dex, port: {number: 5556}}', text)


if __name__ == '__main__':
    unittest.main()
