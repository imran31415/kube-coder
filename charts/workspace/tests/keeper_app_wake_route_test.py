"""The app's wake route, end to end through the rendered chart (#926).

The native app wakes a sleeping workspace with a bearer `POST /api/keeper/wake`
(mobile/src/api/client.ts `wakeViaKeeper`). Nothing in it is checked by any one
file: the request has to leave ingress-nginx on the right location, keep its
path and its Authorization header, land on the Service and port the keeper
serves its app listener on, and then be verified against a hash the workspace
pushed. helm-unittest pins each template's strings on their own
(keeper_test.yaml); this renders the whole chart and follows the request across
the objects, so a renamed port, a moved listener or a widened regex on either
Ingress fails here rather than on someone's phone.

The keeper half — the pushed hash verifying the app's request — is
keeper/bearer_test.go `TestAppWakeEndToEnd`. The two share one test vector
(`TOKEN_SHA256` below) so a change to how either side hashes fails a test.

How ingress-nginx picks a location, as modelled here. Several Ingresses on
this host use rewrite-target, so ingress-nginx renders every location on the
host as a case-insensitive regex anchored at the start (`location ~* "^<path>"`),
including `Exact` and `Prefix` paths, and nginx takes the first regex that
matches. The catch-all `/` is always emitted last. The emission order of the
others is not documented, so the test does not rely on it: for each probe it
requires exactly one non-catch-all location to match, which is what makes the
order irrelevant (see the comments in keeper-ingress-api.yaml and
ingress-claude-api.yaml).

Needs helm and PyYAML; skipped without them. CI runs it in the helm-lint job.

Run with:
    cd charts/workspace && python3 -m unittest tests.keeper_app_wake_route_test
"""

import os
import re
import shutil
import subprocess
import sys
import unittest

try:
    import yaml
except ImportError:  # the python-tests job has no PyYAML; the helm-lint job installs it
    yaml = None

HERE = os.path.dirname(os.path.abspath(__file__))
CHART = os.path.dirname(HERE)
REPO = os.path.dirname(os.path.dirname(CHART))
sys.path.insert(0, CHART)
import keeper_push  # noqa: E402

USER = 'testuser'  # tests/test-values.yaml
HOST = 'test.example.com'

# sha256 of keeper/bearer_test.go's testAPIToken, lowercase hex. Pinned there
# too: the keeper verifies the app's bearer against exactly this string.
TOKEN = 'tok-the-workspaces-own-api-token'
TOKEN_SHA256 = '4c238a837ba06fe28f5db71c714793bf8ecf3fc3da1edc29160ac3d7599cbc3a'

KEEPER = ['--set', 'keeper.enabled=true', '--set', 'keeper.sleep.enabled=true',
          '--set', 'keeper.image=ghcr.io/imran31415/kube-coder/keeper:ci']
OAUTH2 = ['--set', 'ingress.auth.type=oauth2',
          '--set', 'oauth2.cookieSecret=AAAAAAAAAAAAAAAAAAAAAA==',
          '--set', 'oauth2.clientId=ci', '--set', 'oauth2.clientSecret=ci']

AUTH_ANNOTATIONS = ('auth-url', 'auth-signin', 'auth-type', 'auth-secret')


def render(*args):
    out = subprocess.run(
        ['helm', 'template', 'test-ws', CHART, '-f', os.path.join(HERE, 'test-values.yaml'), *args],
        check=True, capture_output=True, text=True).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def annotations(obj):
    return {k.rsplit('/', 1)[-1]: v for k, v in (obj['metadata'].get('annotations') or {}).items()}


class Rendered:
    """One render, indexed the way the request travels through it."""

    def __init__(self, docs):
        self.docs = docs
        self.ingresses = [d for d in docs if d['kind'] == 'Ingress']
        # (ingress, path, backend) for every path on the host.
        self.locations = []
        for ing in self.ingresses:
            for rule in ing['spec']['rules']:
                if rule.get('host') != HOST:
                    continue
                for p in rule['http']['paths']:
                    self.locations.append((ing, p['path'], p['backend']['service']))

    def get(self, kind, name):
        for d in self.docs:
            if d['kind'] == kind and d['metadata']['name'] == name:
                return d
        raise AssertionError(f'no {kind} {name} rendered')

    def has(self, kind, name):
        return any(d['kind'] == kind and d['metadata']['name'] == name for d in self.docs)

    def route(self, uri):
        """The location nginx serves `uri` from: the one non-catch-all regex
        that matches, or the catch-all when none does. More than one match is
        itself a failure, because then only emission order decides."""
        hits = [(ing, path, svc) for ing, path, svc in self.locations
                if path != '/' and re.match(path, uri, re.IGNORECASE)]
        if len(hits) > 1:
            raise AssertionError(f'{uri} matches {len(hits)} locations, so emission order decides: '
                                 + ', '.join(f"{i['metadata']['name']} {p!r}" for i, p, _ in hits))
        if hits:
            return hits[0]
        root = [(ing, path, svc) for ing, path, svc in self.locations if path == '/']
        if not root:
            raise AssertionError(f'{uri} matches no location')
        return root[0]

    def container_port(self, service_name, port_name):
        """Follow a Service port to the container port number it reaches."""
        svc = self.get('Service', service_name)
        port = next(p for p in svc['spec']['ports'] if p.get('name') == port_name)
        target = port.get('targetPort', port['port'])
        selector = svc['spec']['selector']
        for d in self.docs:
            if d['kind'] != 'Deployment':
                continue
            labels = d['spec']['template']['metadata'].get('labels') or {}
            if any(labels.get(k) != v for k, v in selector.items()):
                continue
            for c in d['spec']['template']['spec']['containers']:
                for cp in c.get('ports') or []:
                    if target in (cp.get('name'), cp['containerPort']):
                        return d['metadata']['name'], cp['containerPort']
        raise AssertionError(f'Service {service_name}:{port_name} reaches no container port')


def keeper_listener(port):
    """The handler keeper/main.go serves on :port, read from the source."""
    with open(os.path.join(REPO, 'keeper', 'main.go')) as f:
        src = f.read()
    m = re.search(r'newHTTPServer\(":%d",\s*s\.(\w+)\(\)\)' % port, src)
    return m.group(1) if m else None


@unittest.skipUnless(shutil.which('helm') and yaml, 'needs helm and PyYAML')
class AppWakeRouteOAuth2KeeperTest(unittest.TestCase):
    """oauth2 mode with the keeper on: the only mode with a bearer API, and the
    one the app wakes through."""

    @classmethod
    def setUpClass(cls):
        cls.r = Rendered(render(*KEEPER, *OAUTH2))

    def test_app_wake_and_status_reach_the_keeper_app_listener(self):
        for uri in ('/api/keeper/wake', '/api/keeper/status'):
            with self.subTest(uri=uri):
                ing, _, svc = self.r.route(uri)
                self.assertEqual(ing['metadata']['name'], f'keeper-{USER}-api')
                self.assertEqual(svc['name'], f'keeper-{USER}-api')
                deploy, port = self.r.container_port(svc['name'], svc['port']['name'])
                self.assertEqual(deploy, f'keeper-{USER}')
                # ProxyHandler hands the app's two paths to AppHandler, whose
                # authApp is what checks the bearer.
                self.assertEqual(keeper_listener(port), 'ProxyHandler',
                                 f':{port} must serve the handler that runs authApp')

    def test_app_ingress_passes_the_path_and_the_bearer_through(self):
        a = annotations(self.r.get('Ingress', f'keeper-{USER}-api'))
        # AppHandler matches the exact bare path, so a rewrite (like the
        # /bearer-api/ one on the API ingress) would turn every wake into a 404.
        self.assertNotIn('rewrite-target', a)
        # oauth2-proxy would answer the app with a 302 to a sign-in page, and
        # the app refuses redirects on authenticated calls.
        for key in AUTH_ANNOTATIONS:
            self.assertNotIn(key, a)

    def test_neighbouring_paths_stay_with_the_workspace(self):
        for uri in ('/api/keeper/idle', '/api/keeper/wake/', '/api/keeper/wakeup',
                    '/api/keeper/status/x', '/api/claude/tasks', '/health', '/metrics'):
            with self.subTest(uri=uri):
                ing, _, svc = self.r.route(uri)
                self.assertEqual(ing['metadata']['name'], f'ws-{USER}-claude-api')
                self.assertEqual((svc['name'], svc['port'].get('number')), (f'ws-{USER}', 6080))

    def test_the_browser_wake_is_a_different_listener(self):
        # The holding page's wake is cookie-authenticated, under /oauth, and
        # reaches :8081. Keeping the two apart is why the app's route exists.
        for ing, path, svc in self.r.locations:
            if path == '/oauth/api/keeper/wake':
                self.assertEqual(svc['name'], f'keeper-{USER}-wake')
                self.assertTrue(set(AUTH_ANNOTATIONS) & set(annotations(ing)))
                _, port = self.r.container_port(svc['name'], svc['port']['name'])
                self.assertEqual(keeper_listener(port), 'WakeHandler')
                return
        self.fail('no browser wake route rendered')

    def test_a_sleeping_workspace_answers_the_app_from_the_keeper_page(self):
        # How the app learns it is asleep at all, and so offers Wake: its API
        # calls fall through to the keeper's page listener, which answers JSON
        # workspace_sleeping to an Accept: application/json caller.
        a = annotations(self.r.get('Ingress', f'ws-{USER}-claude-api'))
        self.assertIn('503', a.get('custom-http-errors', '').split(','))
        self.assertEqual(a.get('default-backend'), f'keeper-{USER}')
        deploy, port = self.r.container_port(f'keeper-{USER}', 'http')
        self.assertEqual((deploy, keeper_listener(port)), (f'keeper-{USER}', 'PageHandler'))

    def test_the_pushed_hash_is_what_the_keeper_checks(self):
        self.assertEqual(keeper_push.token_hash(TOKEN), TOKEN_SHA256)


@unittest.skipUnless(shutil.which('helm') and yaml, 'needs helm and PyYAML')
class AppWakeRouteWithoutKeeperTest(unittest.TestCase):
    """Without a keeper the app must still get an answer it reads as "no keeper
    here" (404/405 from server.py, or the ingress's own 503), so it falls back
    to the controller or says why it can't wake — never a hang."""

    def test_oauth2_without_keeper_sends_the_wake_to_the_workspace(self):
        r = Rendered(render(*OAUTH2))
        self.assertFalse(r.has('Ingress', f'keeper-{USER}-api'))
        ing, _, svc = r.route('/api/keeper/wake')
        self.assertEqual(ing['metadata']['name'], f'ws-{USER}-claude-api')
        self.assertEqual(svc['name'], f'ws-{USER}')

    def test_basic_mode_has_no_bearer_route(self):
        # Basic auth covers the whole host, so a bearer-only client has no API
        # here at all; the keeper's app ingress would have nothing to sit
        # beside. Pinned so the gap is a decision, not an accident.
        for extra in ([], KEEPER):
            with self.subTest(keeper=bool(extra)):
                r = Rendered(render(*extra))
                self.assertFalse(r.has('Ingress', f'keeper-{USER}-api'))
                self.assertFalse(r.has('Ingress', f'ws-{USER}-claude-api'))


if __name__ == '__main__':
    unittest.main()
