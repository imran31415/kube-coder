"""Tests for T3 Code workspace integration (proxy, auth bootstrap, health, Dockerfile pins)."""
import http.client
import http.server
import json
import os
import re
import shutil
import socketserver
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

WORKSPACE_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = WORKSPACE_DIR.parent.parent
if str(WORKSPACE_DIR) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_DIR))

import server as srv  # noqa: E402


class _FakeT3Upstream(http.server.BaseHTTPRequestHandler):
    """Minimal loopback HTTP server mimicking T3 Code's web server."""

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        if self.path.startswith('/ws'):
            # Like real T3 0.1.14 (checked in a pod): a socket whose Origin
            # doesn't match the Host it was sent gets 401 invalid_credential.
            origin_ok = self.headers.get('Origin') in (
                None, 'http://' + (self.headers.get('Host') or ''))
            self.send_response(101 if origin_ok else 401)
            if origin_ok:
                self.send_header('Upgrade', 'websocket')
                self.send_header('Connection', 'Upgrade')
            self.send_header('Content-Length', '0')
            self.end_headers()
            self.close_connection = True
        elif self.path == '/' or self.path.startswith('/?') or self.path.startswith('/threads/'):
            body = (
                b'<!doctype html><html><head>'
                b'<script type="module" src="/assets/main-abc.js"></script>'
                b'</head><body><div id="root"></div></body></html>'
            )
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('X-Frame-Options', 'DENY')
            self.send_header('Content-Security-Policy', "frame-ancestors 'none'")
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == '/assets/main-abc.js':
            body = b'function mk(e){return Yx({routeTree:y4,history:tO(e)})}'
            self.send_response(200)
            self.send_header('Content-Type', 'application/javascript; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == '/api/auth/session':
            cookie = self.headers.get('Cookie', '')
            body = json.dumps({
                'authenticated': 't3_session_test=tok123' in cookie,
                'origin': self.headers.get('Origin'),
                'host': self.headers.get('Host'),
            }).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if self.path == '/api/auth/browser-session':
            length = int(self.headers.get('Content-Length') or 0)
            payload = json.loads(self.rfile.read(length) or b'{}')
            if payload.get('credential') == 'TESTCRED1234':
                body = b'{"authenticated":true}'
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header(
                    'Set-Cookie',
                    't3_session_test=tok123; Path=/; HttpOnly; SameSite=Lax',
                )
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
        self.send_response(401)
        self.end_headers()


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class T3IntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.upstream = _ThreadedHTTPServer(('127.0.0.1', 0), _FakeT3Upstream)
        cls.upstream_port = cls.upstream.server_address[1]
        threading.Thread(target=cls.upstream.serve_forever, daemon=True).start()

        cls.server = _ThreadedHTTPServer(('127.0.0.1', 0), srv.BrowserHandler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.upstream.shutdown()
        cls.upstream.server_close()

    def _req(self, method, path, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            conn.request(method, path, headers=headers or {})
            resp = conn.getresponse()
            body = resp.read()
            return resp.status, resp.getheaders(), body
        finally:
            conn.close()

    def test_mode_and_health_when_disabled(self):
        with mock.patch.object(srv, 'T3_ENABLED', False), \
             mock.patch.object(srv, 'READONLY_MODE', False):
            status, _, body = self._req('GET', '/api/mode')
            self.assertEqual(status, 200)
            self.assertFalse(json.loads(body)['t3Enabled'])

            status, _, body = self._req('GET', '/health/t3')
            self.assertEqual(status, 200)
            data = json.loads(body)
            self.assertEqual(data['status'], 'disabled')
            self.assertFalse(data['enabled'])

            status, _, _ = self._req('GET', '/api/t3-proxy/')
            self.assertEqual(status, 404)

    def test_mode_and_proxy_disabled_in_readonly_mode(self):
        with mock.patch.object(srv, 'T3_ENABLED', True), \
             mock.patch.object(srv, 'READONLY_MODE', True):
            status, _, body = self._req('GET', '/api/mode')
            self.assertEqual(status, 200)
            self.assertFalse(json.loads(body)['t3Enabled'])

            status, _, _ = self._req('GET', '/api/t3-proxy/')
            self.assertEqual(status, 404)

    def test_proxy_html_js_rewrite_and_session_bootstrap(self):
        fake_proc = mock.Mock(
            returncode=0,
            stdout=json.dumps({'credential': 'TESTCRED1234'}),
        )
        with mock.patch.object(srv, 'T3_ENABLED', True), \
             mock.patch.object(srv, 'T3_PORT', self.upstream_port), \
             mock.patch.object(srv, 'READONLY_MODE', False), \
             mock.patch.object(srv.BrowserHandler, 'check_app_proxy_auth', return_value=True), \
             mock.patch.object(srv.subprocess, 'run', return_value=fake_proc) as run_mock:
            # 1. Trailing-slash normalization
            status, hdrs, _ = self._req('GET', '/api/t3-proxy')
            self.assertEqual(status, 301)
            self.assertEqual(dict(hdrs).get('Location'), './t3-proxy/')

            # 2. First visit mints & attaches t3_session cookie, rewrites HTML
            status, hdrs, body = self._req('GET', '/api/t3-proxy/')
            self.assertEqual(status, 200)
            self.assertEqual(run_mock.call_count, 1)
            set_cookies = [v for k, v in hdrs if k.lower() == 'set-cookie']
            self.assertTrue(any('t3_session_test=tok123' in c for c in set_cookies))
            self.assertIn(b'src="assets/main-abc.js"', body)
            self.assertIn(b'window.__KC_T3_BASE__=P', body)
            self.assertNotIn('x-frame-options', {k.lower() for k, _ in hdrs})

            # 3. Second visit with t3_session_ cookie skips bootstrap
            status, _, _ = self._req(
                'GET', '/api/t3-proxy/',
                headers={'Cookie': 't3_session_test=tok123'},
            )
            self.assertEqual(status, 200)
            self.assertEqual(run_mock.call_count, 1)

            # 4. JS bundle gets TanStack Router basepath injected
            status, _, js_body = self._req('GET', '/api/t3-proxy/assets/main-abc.js')
            self.assertEqual(status, 200)
            self.assertIn(
                b'{basepath:window.__KC_T3_BASE__||"/",routeTree:y4',
                js_body,
            )

            # 5. /health/t3 reports up
            status, _, body = self._req('GET', '/health/t3')
            self.assertEqual(status, 200)
            data = json.loads(body)
            self.assertEqual(data['status'], 'up')
            self.assertEqual(data['port'], self.upstream_port)

    def test_stale_t3_cookie_rebootstraps_and_sets_secure_over_https(self):
        """A mobile WebView retains old t3_session_* cookies across pod restarts.
        When T3 reports authenticated=false for that cookie, server.py must mint
        a fresh session instead of landing the phone on T3's pairing prompt."""
        fake_proc = mock.Mock(
            returncode=0,
            stdout=json.dumps({'credential': 'TESTCRED1234'}),
        )
        with mock.patch.object(srv, 'T3_ENABLED', True), \
             mock.patch.object(srv, 'T3_PORT', self.upstream_port), \
             mock.patch.object(srv, 'READONLY_MODE', False), \
             mock.patch.object(srv.BrowserHandler, 'check_app_proxy_auth', return_value=True), \
             mock.patch.object(srv.subprocess, 'run', return_value=fake_proc) as run_mock:
            status, hdrs, _ = self._req(
                'GET', '/api/t3-proxy/',
                headers={
                    'Cookie': 't3_session_test=expired_old_tok',
                    'X-Forwarded-Proto': 'https',
                },
            )
            self.assertEqual(status, 200)
            self.assertEqual(run_mock.call_count, 1)
            set_cookies = [v for k, v in hdrs if k.lower() == 'set-cookie']
            self.assertTrue(
                any('t3_session_test=tok123' in c and '; Secure' in c for c in set_cookies),
                set_cookies,
            )

            # Deep-link/reload on a SPA subpath with Accept: text/html also
            # bootstraps when no valid T3 session cookie is present.
            status, hdrs, _ = self._req(
                'GET', '/api/t3-proxy/threads/abc',
                headers={'Accept': 'text/html,application/xhtml+xml'},
            )
            self.assertEqual(status, 200)
            self.assertEqual(run_mock.call_count, 2)
            set_cookies = [v for k, v in hdrs if k.lower() == 'set-cookie']
            self.assertTrue(any('t3_session_test=tok123' in c for c in set_cookies))

    def test_http_origin_matches_the_host_t3_is_sent(self):
        with mock.patch.object(srv, 'T3_ENABLED', True), \
             mock.patch.object(srv, 'T3_PORT', self.upstream_port), \
             mock.patch.object(srv, 'READONLY_MODE', False), \
             mock.patch.object(srv.BrowserHandler, 'check_app_proxy_auth', return_value=True):
            status, _, body = self._req(
                'GET', '/api/t3-proxy/api/auth/session',
                headers={'Origin': 'https://ws.example.com'},
            )
            self.assertEqual(status, 200)
            data = json.loads(body)
            self.assertEqual(data['origin'], f'http://127.0.0.1:{self.upstream_port}')
            self.assertEqual(data['host'], f'127.0.0.1:{self.upstream_port}')

    def test_websocket_origin_matches_the_host_t3_is_sent(self):
        """The browser's Origin (the public host) must not reach T3, and
        neither may `localhost` against a 127.0.0.1 Host: T3 401s both."""
        import socket
        with mock.patch.object(srv, 'T3_ENABLED', True), \
             mock.patch.object(srv, 'T3_PORT', self.upstream_port), \
             mock.patch.object(srv, 'READONLY_MODE', False), \
             mock.patch.object(srv.BrowserHandler, 'check_app_proxy_auth',
                               return_value=True):
            s = socket.create_connection(('127.0.0.1', self.port), timeout=5)
            try:
                s.sendall((
                    'GET /api/t3-proxy/ws?orchestrationProtocol=2 HTTP/1.1\r\n'
                    'Host: ws.example.com\r\n'
                    'Origin: https://ws.example.com\r\n'
                    'Upgrade: websocket\r\nConnection: Upgrade\r\n'
                    'Sec-WebSocket-Version: 13\r\n'
                    'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n'
                    'Cookie: t3_session_test=tok123\r\n\r\n').encode())
                status_line = s.recv(200).split(b'\r\n', 1)[0]
            finally:
                s.close()
            self.assertIn(b' 101 ', status_line)

    def test_referer_escape_redirects_back_to_t3_proxy(self):
        with mock.patch.object(srv, 'T3_ENABLED', True), \
             mock.patch.object(srv, 'READONLY_MODE', False):
            status, hdrs, _ = self._req(
                'GET', '/assets/lazy-chunk.js',
                headers={'Referer': 'https://ws.example.com/oauth/api/t3-proxy/'},
            )
            self.assertEqual(status, 302)
            self.assertEqual(
                dict(hdrs).get('Location'),
                '/oauth/api/t3-proxy/assets/lazy-chunk.js',
            )

    def test_dockerfile_pins_t3_with_sha256_and_renovate(self):
        df = (REPO_ROOT / 'devlaptop' / 'Dockerfile').read_text(encoding='utf-8')
        self.assertIn('# renovate: datasource=github-releases depName=pingdotgg/t3code', df)
        self.assertRegex(df, r'ARG T3_VERSION=\d+\.\d+\.\d+')
        self.assertRegex(df, r'ARG T3_SHA256_AMD64=[0-9a-f]{64}')
        self.assertRegex(df, r'ARG T3_SHA256_ARM64=[0-9a-f]{64}')


_SHIM_HARNESS = r"""
const vm = require('vm');
const code = require('fs').readFileSync(0, 'utf8');
function run(pathname, calls) {
  const out = [];
  class WS { constructor(u) { out.push(u); } }
  const ctx = {
    location: {pathname, host: 'ws.example.test', protocol: 'https:',
               origin: 'https://ws.example.test'},
    navigator: {sendBeacon: (u) => { out.push('beacon:' + u); return true; }},
    fetch: (u) => { out.push('fetch:' + u); },
    XMLHttpRequest: function () {}, WebSocket: WS, EventSource: null,
    Request: function (u) { this.url = u; },
    document: {createElement: () => ({})}, Node: function () {},
  };
  ctx.XMLHttpRequest.prototype.open = function () {};
  ctx.Node.prototype.appendChild = function () {};
  ctx.Node.prototype.insertBefore = function () {};
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(code, ctx);
  calls(ctx);
  return out;
}
console.log(JSON.stringify({
  t3: run('/oauth/api/t3-proxy/', (w) => {
    new w.WebSocket('wss://ws.example.test/ws?clientSurface=web');
    new w.WebSocket('/ws');
    new w.WebSocket('wss://ws.example.test/oauth/api/t3-proxy/ws');
    new w.WebSocket('wss://elsewhere.test/ws');
    w.navigator.sendBeacon('https://ws.example.test/api/observability/v1/traces');
  }),
  app: run('/oauth/api/app-proxy/3000/', (w) => {
    new w.WebSocket('wss://ws.example.test/_next/webpack-hmr');
    new w.WebSocket('wss://ws.example.test/oauth/api/app-proxy/3000/ws');
    new w.WebSocket('ws://localhost:8086/sock');
  }),
}));
"""


@unittest.skipUnless(shutil.which('node'), 'node is not installed')
class ProxyShimWebSocketTest(unittest.TestCase):
    """Runs the injected shim in node. T3 Code opens wss://<host>/ws from
    location.host -- a same-origin ABSOLUTE URL the shim used to pass through,
    so the socket hit the site root and T3 sat at "Still connecting"."""

    def test_same_origin_absolute_websocket_urls_are_proxied(self):
        js = srv.BrowserHandler._APP_PROXY_SHIM.decode()
        js = js.replace('<script>', '').replace('</script>', '')
        proc = subprocess.run(['node', '-e', _SHIM_HARNESS], input=js,
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        got = json.loads(proc.stdout)
        base = 'wss://ws.example.test/oauth/api/t3-proxy'
        self.assertEqual(got['t3'], [
            base + '/ws?clientSurface=web',
            base + '/ws',
            base + '/ws',                       # already proxied: untouched
            'wss://elsewhere.test/ws',          # other origin: untouched
            'beacon:/oauth/api/t3-proxy/api/observability/v1/traces',
        ])
        app = 'wss://ws.example.test/oauth/api/app-proxy'
        self.assertEqual(got['app'], [
            app + '/3000/_next/webpack-hmr',
            app + '/3000/ws',
            app + '/8086/sock',
        ])


if __name__ == '__main__':
    unittest.main()
