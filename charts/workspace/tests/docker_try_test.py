"""Static checks for "Try in Docker" (#1040): docker-compose.yml + deployments/docker.

The compose stack boots the chart's own start.sh outside Kubernetes. These
tests pin the pieces that must not drift from the chart:

- render.sh turns the chart's ConfigMaps into the files a pod mounts (needs
  helm; skipped without it — CI runs it in the helm-lint job), honours the
  KC_* feature flags and rejects bad ones.
- nginx.conf routes every path the chart's ingress routes, to the same port.
- docker-compose.yml runs the Deployment's command as its runAsUser, and
  publishes the edge on loopback only.
- bind-guard.sh refuses a non-loopback bind unless explicitly acknowledged.

The end-to-end check (docker compose up, health, terminal, tmux, restart) is
scripts/try-smoke.sh, run by the docker-build CI job.
"""

import os
import re
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CHART = os.path.dirname(HERE)
REPO = os.path.dirname(os.path.dirname(CHART))
DOCKER_DIR = os.path.join(REPO, 'deployments', 'docker')
RENDER = os.path.join(DOCKER_DIR, 'render.sh')
GUARD = os.path.join(DOCKER_DIR, 'bind-guard.sh')
VALUES = os.path.join(DOCKER_DIR, 'values.yaml')
COMPOSE = os.path.join(REPO, 'docker-compose.yml')
NGINX = os.path.join(DOCKER_DIR, 'nginx.conf')


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


@unittest.skipUnless(shutil.which('helm'), 'needs helm')
class RenderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def render(self, **flags):
        env = dict(os.environ, TMPDIR=self.tmp, **flags)
        out = os.path.join(self.tmp, 'out')
        proc = subprocess.run(['sh', RENDER, CHART, VALUES, out],
                              capture_output=True, text=True, timeout=180, env=env)
        return proc, out

    def test_renders_every_pod_mount(self):
        proc, out = self.render()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for rel in ('workspace-entrypoint/start.sh',
                    'terminal-scripts/terminal-entry.sh',
                    'terminal-scripts/simulated-claude.sh',
                    'browser-html/index.html',
                    'claude-config/CLAUDE.md'):
            path = os.path.join(out, rel)
            self.assertTrue(os.path.getsize(path) > 0, rel)
        for rel in ('workspace-entrypoint/start.sh', 'terminal-scripts/terminal-entry.sh'):
            path = os.path.join(out, rel)
            self.assertTrue(os.access(path, os.X_OK), f'{rel} not executable')
            syntax = subprocess.run(['bash', '-n', path], capture_output=True, text=True)
            self.assertEqual(syntax.returncode, 0, f'{rel}: {syntax.stderr}')
        start = read(os.path.join(out, 'workspace-entrypoint/start.sh'))
        self.assertNotIn('{{', start, 'start.sh still has template directives')
        # Untemplated files come through byte-for-byte.
        self.assertEqual(read(os.path.join(out, 'browser-html/index.html')),
                         read(os.path.join(CHART, 'index.html')))
        self.assertEqual(read(os.path.join(out, 'claude-config/CLAUDE.md')),
                         read(os.path.join(CHART, 'claude-md.txt')))

    def test_feature_flags_reach_the_rendered_start_sh(self):
        proc, out = self.render()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        on = read(os.path.join(out, 'workspace-entrypoint/start.sh'))
        proc, out = self.render(KC_CODE_SERVER='false', KC_BROWSER='false', KC_T3='false')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        off = read(os.path.join(out, 'workspace-entrypoint/start.sh'))
        self.assertNotIn('code-server disabled (codeServer.enabled=false)', on)
        self.assertIn('code-server disabled (codeServer.enabled=false)', off)
        self.assertIn('T3 Code disabled (t3.enabled=false)', off)
        self.assertIn('browser/VNC stack disabled', off)

    def test_rerender_replaces_previous_output(self):
        proc, out = self.render()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        stale = os.path.join(out, 'terminal-scripts', 'stale.sh')
        with open(stale, 'w') as f:
            f.write('#!/bin/sh\n')
        proc, out = self.render()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(os.path.exists(stale))

    def test_trailing_blank_lines_from_helm_are_clipped(self):
        # Newer helm versions (e.g. Helm 4 on ubuntu-latest) append trailing
        # blank lines to `helm template` output; YAML `|` clip chomping must
        # keep internal blank lines and drop trailing ones.
        real_helm = shutil.which('helm')
        shim_dir = os.path.join(self.tmp, 'bin')
        os.makedirs(shim_dir, exist_ok=True)
        shim = os.path.join(shim_dir, 'helm')
        with open(shim, 'w', encoding='utf-8') as f:
            f.write(f'#!/bin/sh\n"{real_helm}" "$@"\nrc=$?\nprintf "\\n\\n\\n"\nexit $rc\n')
        os.chmod(shim, 0o755)
        proc, out = self.render(PATH=f'{shim_dir}:{os.environ.get("PATH", "")}')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(read(os.path.join(out, 'browser-html/index.html')),
                         read(os.path.join(CHART, 'index.html')))
        self.assertEqual(read(os.path.join(out, 'claude-config/CLAUDE.md')),
                         read(os.path.join(CHART, 'claude-md.txt')))

    def test_rejects_bad_flag(self):
        proc, _ = self.render(KC_BROWSER='yes')
        self.assertEqual(proc.returncode, 2)
        self.assertIn('must be true or false', proc.stderr)


class EdgeMatchesIngressTest(unittest.TestCase):
    def test_every_ingress_path_is_routed_to_the_same_port(self):
        ingress = read(os.path.join(CHART, 'templates', 'ingress.yaml'))
        routes = re.findall(r'- path: (\S+)\n(?:.*\n){1,6}?\s+number: (\d+)', ingress)
        self.assertGreaterEqual(len(routes), 5, routes)
        # Prefix locations only (not `location = …` exact redirects), resolved
        # the way nginx does: the longest matching prefix wins.
        locations = dict(re.findall(r'location (/\S*) \{(.*?)\n  \}', read(NGINX), re.S))
        for path, port in routes:
            # A request under the ingress path, e.g. /vnc-direct/(.*) -> /vnc-direct/x
            probe = path.split('(')[0].rstrip('/') + '/x'
            matches = [p for p in locations if probe.startswith(p)]
            self.assertTrue(matches, f'nginx.conf routes nothing for ingress path {path}')
            body = locations[max(matches, key=len)]
            self.assertIn(f':{port}', body, f'{path} should proxy to port {port}')


class ComposeMatchesDeploymentTest(unittest.TestCase):
    def setUp(self):
        self.compose = read(COMPOSE)
        self.deployment = read(os.path.join(CHART, 'templates', 'deployment.yaml'))

    def test_runs_the_deployment_command(self):
        cmd = re.search(r'command: (\[.*start\.sh"\])', self.deployment).group(1)
        self.assertIn(f'command: {cmd}', self.compose)

    def test_runs_as_the_pod_user(self):
        uid = re.search(r'runAsUser: (\d+)', self.deployment).group(1)
        gid = re.search(r'runAsGroup: (\d+)', self.deployment).group(1)
        self.assertIn(f'user: "{uid}:{gid}"', self.compose)

    def test_edge_publishes_on_loopback_by_default(self):
        self.assertIn('"${KC_BIND_ADDR:-127.0.0.1}:${KC_PORT:-6080}:8080"', self.compose)
        self.assertIn('KC_BIND_ADDR: ${KC_BIND_ADDR:-127.0.0.1}', self.compose)
        # Exactly one published port: the edge. The workspace only `expose`s.
        self.assertEqual(self.compose.count('ports:'), 1)


class BindGuardTest(unittest.TestCase):
    def guard(self, **env):
        base = {k: v for k, v in os.environ.items()
                if k not in ('KC_BIND_ADDR', 'KC_ALLOW_REMOTE')}
        return subprocess.run(['sh', GUARD], capture_output=True, text=True,
                              env=dict(base, **env), timeout=10)

    def test_loopback_allowed(self):
        for addr in ('127.0.0.1', '127.0.0.2', 'localhost', '::1'):
            self.assertEqual(self.guard(KC_BIND_ADDR=addr).returncode, 0, addr)
        self.assertEqual(self.guard().returncode, 0)

    def test_non_loopback_refused(self):
        for addr in ('0.0.0.0', '192.168.1.5', '::'):
            proc = self.guard(KC_BIND_ADDR=addr)
            self.assertEqual(proc.returncode, 1, addr)
            self.assertIn('refusing to start', proc.stderr)

    def test_non_loopback_with_explicit_ack(self):
        proc = self.guard(KC_BIND_ADDR='0.0.0.0',
                          KC_ALLOW_REMOTE='yes-i-understand-there-is-no-auth')
        self.assertEqual(proc.returncode, 0)
        self.assertIn('UNAUTHENTICATED', proc.stderr)
        self.assertEqual(self.guard(KC_BIND_ADDR='0.0.0.0', KC_ALLOW_REMOTE='1').returncode, 1)


if __name__ == '__main__':
    unittest.main()
