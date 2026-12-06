"""Tests for AppsManager and the /api/apps + /api/app-proxy endpoints.

Three suites:

- AppsManagerUnit covers /proc/net/tcp[6] parsing, the pin file CRUD,
  and the merged list_apps view, all without touching the HTTP server.
- AppsApiTests boots a ThreadingHTTPServer with check_claude_auth
  bypassed and exercises the JSON endpoints.
- AppsProxyTests stands up a tiny stub upstream on a random loopback
  port and proves the reverse proxy forwards paths + headers + body and
  rewrites Location headers correctly.

Run with:
    cd charts/workspace && python3 -m unittest tests.apps_test
"""

import contextlib
import http.server
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import server  # noqa: E402
import app_probe  # noqa: E402

_ps_patch = None


def setUpModule():
    """No test here asks this machine's container runtime what is running:
    a developer's own containers would leak into the expected names. The
    container suite below drives `_ps_containers` itself."""
    global _ps_patch
    _ps_patch = mock.patch.object(server.AppsManager, '_ps_containers',
                                  classmethod(lambda cls: ''))
    _ps_patch.start()


def tearDownModule():
    _ps_patch.stop()
    server.AppsManager._container_names.clear()


def _free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


# A /proc/net/tcp file with one listen on 127.0.0.1:8000 (port 0x1F40)
# and one established TCP connection that must be ignored. The state
# column is the 4th whitespace-separated field; 0A = LISTEN, 01 = ESTAB.
TCP_FIXTURE = """  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 0100007F:1F40 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 12345 1 0000000000000000 100 0 0 10 0
   1: 0100007F:9C40 0100007F:E8BE 01 00000000:00000000 00:00000000 00000000  1000        0 12346 1 0000000000000000 100 0 0 10 0
"""

# /proc/net/tcp6 with ::1:5000 (0x1388) listen and a non-loopback listen
# (2606:... port 80) that must be filtered out.
TCP6_FIXTURE = """  sl  local_address                         remote_address                        st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 00000000000000000000000001000000:1388 00000000000000000000000000000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 22222 1 0000000000000000 100 0 0 10 0
   1: 06260100000000000000000000000000:0050 00000000000000000000000000000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 22223 1 0000000000000000 100 0 0 10 0
"""


class AppsManagerUnit(unittest.TestCase):
    """Pure-Python coverage: parsing, pin file CRUD, merge order."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix='kc-apps-')
        self._tcp_path = os.path.join(self.tmpdir, 'tcp')
        self._tcp6_path = os.path.join(self.tmpdir, 'tcp6')
        with open(self._tcp_path, 'w') as f:
            f.write(TCP_FIXTURE)
        with open(self._tcp6_path, 'w') as f:
            f.write(TCP6_FIXTURE)

        self._pins_save = server.AppsManager.PINS_PATH
        server.AppsManager.PINS_PATH = os.path.join(self.tmpdir, 'apps.json')

    def tearDown(self):
        server.AppsManager.PINS_PATH = self._pins_save
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_parse_listen_ports_picks_loopback_only(self):
        entries = server.AppsManager.parse_listen_ports(
            tcp_path=self._tcp_path, tcp6_path=self._tcp6_path,
        )
        ports = sorted(e['port'] for e in entries)
        # 8000 (v4 lo), 5000 (v6 ::1). Established v4 socket excluded;
        # public-IPv6 listen excluded.
        self.assertEqual(ports, [5000, 8000])

    def test_parse_listen_ports_missing_files_is_silent(self):
        entries = server.AppsManager.parse_listen_ports(
            tcp_path='/no/such/path', tcp6_path='/no/such/path6',
        )
        self.assertEqual(entries, [])

    def test_decode_helpers(self):
        # 0100007F is little-endian 127.0.0.1
        self.assertEqual(server.AppsManager._decode_ipv4_hex('0100007F'), '127.0.0.1')
        # All zeros = "::"
        ipv6_any = '0' * 32
        self.assertEqual(server.AppsManager._decode_ipv6_hex(ipv6_any), '::')
        # Trailing word 0100007F = ::1
        ipv6_lo = '0' * 24 + '01000000'
        self.assertEqual(server.AppsManager._decode_ipv6_hex(ipv6_lo), '::1')

    def test_is_loopback(self):
        for addr in ('127.0.0.1', '::1', '0.0.0.0', '::',
                     '::ffff:127.0.0.1', '::ffff:127.0.0.5'):
            self.assertTrue(server.AppsManager._is_loopback(addr), addr)
        for addr in ('8.8.8.8', '2606:4700::1111'):
            self.assertFalse(server.AppsManager._is_loopback(addr), addr)

    def test_pin_crud_roundtrip(self):
        pin = server.AppsManager.add_pin(port=3000, name='My App')
        self.assertEqual(pin['name'], 'My App')
        self.assertFalse(pin['strip_prefix'])
        self.assertGreater(pin['created_at'], 0)

        self.assertEqual(server.AppsManager.get_pin(3000)['name'], 'My App')

        # Overwrite (same port) keeps it as a single entry.
        server.AppsManager.add_pin(port=3000, name='Renamed', strip_prefix=True)
        self.assertEqual(server.AppsManager.get_pin(3000)['name'], 'Renamed')
        self.assertTrue(server.AppsManager.get_pin(3000)['strip_prefix'])

        self.assertTrue(server.AppsManager.remove_pin(3000))
        self.assertIsNone(server.AppsManager.get_pin(3000))
        self.assertFalse(server.AppsManager.remove_pin(3000))  # idempotent

    def test_pin_validation_rejects_bad_input(self):
        with self.assertRaises(ValueError):
            server.AppsManager.add_pin(port=0, name='ok')
        with self.assertRaises(ValueError):
            server.AppsManager.add_pin(port=70000, name='ok')
        with self.assertRaises(ValueError):
            server.AppsManager.add_pin(port='not-a-port', name='ok')
        with self.assertRaises(ValueError):
            server.AppsManager.add_pin(port=3000, name='')
        with self.assertRaises(ValueError):
            server.AppsManager.add_pin(port=3000, name='bad<chars>')

    def test_list_apps_orders_pinned_then_discovered(self):
        # Pin one port that is currently listening (3000 not in fixture
        # so won't be listening — exercise the "stopped" branch) and one
        # that is (5000 is in tcp6 fixture). Then patch parse_listen_ports
        # to read from our fixture paths.
        server.AppsManager.add_pin(port=5000, name='B Running')
        server.AppsManager.add_pin(port=3000, name='A Stopped')

        orig = server.AppsManager.parse_listen_ports
        server.AppsManager.parse_listen_ports = staticmethod(
            lambda: orig(tcp_path=self._tcp_path, tcp6_path=self._tcp6_path)
        )
        try:
            rows = server.AppsManager.list_apps()
        finally:
            server.AppsManager.parse_listen_ports = staticmethod(orig)

        # Pinned first, sorted by name. Then the unpinned discovered (8000).
        ports = [r['port'] for r in rows]
        self.assertEqual(ports[:2], [3000, 5000])
        self.assertIn(8000, ports[2:])

        by_port = {r['port']: r for r in rows}
        self.assertEqual(by_port[3000]['status'], 'stopped')
        self.assertEqual(by_port[5000]['status'], 'running')
        self.assertEqual(by_port[8000]['status'], 'running')
        self.assertFalse(by_port[8000]['pinned'])

    def test_list_apps_hides_internal_ports(self):
        # Inject a fake fixture containing port 8080 (in INTERNAL_PORTS).
        fake_tcp = os.path.join(self.tmpdir, 'tcp_internal')
        with open(fake_tcp, 'w') as f:
            f.write(
                "  sl  local_address rem_address st\n"
                "   0: 0100007F:1F90 00000000:0000 0A 0 0 0 0 0 1000 0 99999 1\n"
            )
        orig = server.AppsManager.parse_listen_ports
        server.AppsManager.parse_listen_ports = staticmethod(
            lambda: orig(tcp_path=fake_tcp, tcp6_path='/no/such')
        )
        try:
            rows = server.AppsManager.list_apps()
        finally:
            server.AppsManager.parse_listen_ports = staticmethod(orig)
        # 0x1F90 = 8080 (workspace's VS Code port). Auto-discovery hides it.
        self.assertNotIn(8080, [r['port'] for r in rows])

    def test_is_proxyable_blocks_internal_and_not_listening(self):
        # Listener fixture has 8000 and 5000.
        orig = server.AppsManager.parse_listen_ports
        server.AppsManager.parse_listen_ports = staticmethod(
            lambda: orig(tcp_path=self._tcp_path, tcp6_path=self._tcp6_path)
        )
        try:
            ok, _ = server.AppsManager.is_proxyable(8000)
            self.assertTrue(ok)
            ok, reason = server.AppsManager.is_proxyable(8080)  # internal
            self.assertFalse(ok)
            self.assertIn('reserved', reason)
            ok, reason = server.AppsManager.is_proxyable(9999)  # not listening
            self.assertFalse(ok)
            self.assertIn('not currently listening', reason)
            ok, reason = server.AppsManager.is_proxyable('bogus')
            self.assertFalse(ok)
        finally:
            server.AppsManager.parse_listen_ports = staticmethod(orig)


class AppNamingTests(unittest.TestCase):
    """An unpinned app is named after its project, not "port 3000".

    /proc is faked with real symlinks — `fd/N -> socket:[inode]` and
    `cwd -> <project dir>` are exactly what the kernel shows — so the lookup
    runs unmodified against a tree the test controls.
    """

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix='kc-appname-')
        self.proc = os.path.join(self.tmpdir, 'proc')
        self.home = os.path.join(self.tmpdir, 'home', 'dev')
        os.makedirs(self.proc)
        os.makedirs(self.home)
        server.AppsManager._detected_names.clear()

    def tearDown(self):
        server.AppsManager._detected_names.clear()
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _process(self, pid, inode, cwd):
        fd_dir = os.path.join(self.proc, str(pid), 'fd')
        os.makedirs(fd_dir)
        os.symlink('/dev/null', os.path.join(fd_dir, '0'))
        os.symlink(f'socket:[{inode}]', os.path.join(fd_dir, '7'))
        os.symlink(cwd, os.path.join(self.proc, str(pid), 'cwd'))

    def _project(self, *parts, files=None):
        path = os.path.join(self.home, *parts)
        os.makedirs(path, exist_ok=True)
        for name, body in (files or {}).items():
            with open(os.path.join(path, name), 'w') as f:
                f.write(body)
        return path

    def _detect(self, inode):
        return server.AppsManager.detected_name(
            inode, proc_root=self.proc, stop_at=self.home)

    def test_names_the_app_from_its_package_json(self):
        app = self._project('juice-shop', files={
            'package.json': json.dumps({'name': 'juice-shop', 'version': '1'})})
        self._process(4242, 777, app)
        self.assertEqual(self._detect(777), 'juice-shop')

    def test_a_dev_server_started_in_a_subfolder_belongs_to_the_project(self):
        self._project('shop', files={
            'package.json': json.dumps({'name': '@acme/shop'})})
        web = self._project('shop', 'web', 'src')
        self._process(4243, 778, web)
        self.assertEqual(self._detect(778), '@acme/shop')

    def test_reads_a_python_project_name(self):
        app = self._project('api', files={
            'pyproject.toml': '[project]\nname = "orders-api"\nversion = "0.1"\n'})
        self._process(4244, 779, app)
        self.assertEqual(self._detect(779), 'orders-api')

    def test_falls_back_to_the_folder_name(self):
        app = self._project('my-blog')
        self._process(4245, 780, app)
        self.assertEqual(self._detect(780), 'my-blog')

    def test_a_folder_that_names_nothing_is_not_a_name(self):
        # `python3 -m http.server` run from the home directory, or from a
        # bare `src/`, must stay "port N" rather than become "dev" or "src".
        self._process(4246, 781, self.home)
        self._process(4247, 782, self._project('src'))
        self.assertEqual(self._detect(781), '')
        self.assertEqual(self._detect(782), '')

    def test_never_reads_a_project_file_above_home(self):
        with open(os.path.join(os.path.dirname(self.home), 'package.json'), 'w') as f:
            f.write(json.dumps({'name': 'not-this-one'}))
        self._process(4248, 783, self._project('src'))
        self.assertEqual(self._detect(783), '')

    def test_unknown_socket_and_unreadable_proc_give_no_name(self):
        self.assertEqual(self._detect(999999), '')
        self.assertEqual(server.AppsManager.detected_name(
            1, proc_root=os.path.join(self.tmpdir, 'missing')), '')
        self.assertEqual(self._detect(0), '')

    def test_a_malformed_package_json_falls_through(self):
        app = self._project('tool', files={'package.json': '{not json'})
        self._process(4249, 784, app)
        self.assertEqual(self._detect(784), 'tool')

    def test_one_pass_over_proc_names_every_port(self):
        # The Apps page refreshes on a timer, so a workspace running several
        # services must not re-read every process's descriptors per port.
        self._process(5001, 900, self._project('alpha', files={
            'package.json': json.dumps({'name': 'alpha'})}))
        self._process(5002, 901, self._project('beta'))
        real = server.AppsManager.socket_owner_pids
        calls = []

        def counted(inodes, proc_root='/proc'):
            calls.append(sorted(inodes))
            return real(inodes, proc_root=proc_root)

        with mock.patch.object(server.AppsManager, 'socket_owner_pids',
                               staticmethod(counted)):
            names = server.AppsManager.detected_names(
                [900, 901, 0], proc_root=self.proc, stop_at=self.home)
        self.assertEqual(names, {900: 'alpha', 901: 'beta', 0: ''})
        self.assertEqual(calls, [[900, 901]])

    def test_a_second_refresh_walks_proc_again_for_nothing(self):
        self._process(5003, 902, self._project('gamma'))
        kwargs = {'proc_root': self.proc, 'stop_at': self.home}
        self.assertEqual(
            server.AppsManager.detected_names([902], **kwargs), {902: 'gamma'})
        with mock.patch.object(server.AppsManager, 'socket_owner_pids',
                               staticmethod(lambda *a, **k: self.fail(
                                   'cached inodes must not re-walk /proc'))):
            self.assertEqual(
                server.AppsManager.detected_names([902], **kwargs),
                {902: 'gamma'})

    def test_the_answer_is_cached_per_socket(self):
        app = self._project('cached', files={
            'package.json': json.dumps({'name': 'cached'})})
        self._process(4250, 785, app)
        self.assertEqual(self._detect(785), 'cached')
        import shutil
        shutil.rmtree(os.path.join(self.proc, '4250'))
        self.assertEqual(self._detect(785), 'cached')

    def test_list_apps_names_discovered_apps_and_keeps_pin_names(self):
        listeners = staticmethod(lambda: [
            {'port': 3000, 'addr': '0.0.0.0', 'inode': 11},
            {'port': 5000, 'addr': '0.0.0.0', 'inode': 12},
        ])
        names = classmethod(
            lambda cls, inodes: {i: {11: 'juice-shop'}.get(i, '') for i in inodes})
        with mock.patch.object(server.AppsManager, 'PINS_PATH',
                               os.path.join(self.tmpdir, 'apps.json')), \
                mock.patch.object(server.AppsManager, 'parse_listen_ports', listeners), \
                mock.patch.object(server.AppsManager, 'detected_names', names):
            server.AppsManager.add_pin(port=5000, name='My API')
            by_port = {r['port']: r for r in server.AppsManager.list_apps()}
        self.assertEqual(by_port[3000]['name'], 'juice-shop')
        self.assertFalse(by_port[3000]['pinned'])
        self.assertEqual(by_port[5000]['name'], 'My API')



class _ProbeTarget(http.server.BaseHTTPRequestHandler):
    """`/` answers with whatever the server's class says — a page, a 404
    in plain text, or a redirect — so one handler covers every HTTP kind."""

    status = 200
    content_type = 'text/html; charset=utf-8'
    location = None

    def do_GET(self):
        body = b'<!doctype html><title>x</title>' \
            if 'html' in (self.content_type or '') else b'Not Found'
        self.send_response(self.status)
        if self.content_type:
            self.send_header('Content-Type', self.content_type)
        if self.location:
            self.send_header('Location', self.location)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class AppProbeTests(unittest.TestCase):
    """Each listener is classified as a web page, other HTTP, raw TCP, or an
    agent's own port (#988) — by an HTTP probe and /proc, nothing else."""

    def setUp(self):
        app_probe.reset_cache()
        self.addCleanup(app_probe.reset_cache)
        self.tmpdir = tempfile.mkdtemp(prefix='kc-probe-')
        self.proc = os.path.join(self.tmpdir, 'proc')
        os.makedirs(self.proc)
        import shutil
        self.addCleanup(shutil.rmtree, self.tmpdir, True)

    def _serve(self, **attrs):
        handler = type('Handler', (_ProbeTarget,), attrs)
        httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return httpd.server_address[1]

    def _silent_socket(self):
        """Accepts connections and never says a word."""
        s = socket.socket()
        s.bind(('127.0.0.1', 0))
        s.listen(8)
        self.addCleanup(s.close)
        return s.getsockname()[1]

    def _process(self, pid, comm, argv=None):
        base = os.path.join(self.proc, str(pid))
        os.makedirs(base)
        with open(os.path.join(base, 'comm'), 'w') as f:
            f.write(comm + '\n')
        with open(os.path.join(base, 'cmdline'), 'wb') as f:
            f.write(b'\0'.join(a.encode() for a in (argv or [comm])) + b'\0')

    def test_an_html_page_is_a_web_app(self):
        self.assertEqual(app_probe.probe(self._serve()), 'web')

    def test_an_html_404_is_still_a_web_app(self):
        self.assertEqual(app_probe.probe(self._serve(status=404)), 'web')

    def test_a_plain_text_404_speaks_http_but_is_no_page(self):
        port = self._serve(status=404, content_type='text/plain')
        self.assertEqual(app_probe.probe(port), 'http')

    def test_json_speaks_http_but_is_no_page(self):
        port = self._serve(content_type='application/json')
        self.assertEqual(app_probe.probe(port), 'http')

    def test_a_redirect_counts_as_a_page_and_is_not_followed(self):
        port = self._serve(status=302, content_type=None, location='/login')
        self.assertEqual(app_probe.probe(port), 'web')

    def test_a_silent_socket_is_tcp_inside_the_timeout(self):
        port = self._silent_socket()
        started = time.monotonic()
        self.assertEqual(app_probe.probe(port, timeout=0.3), 'tcp')
        self.assertLess(time.monotonic() - started, 0.9)

    def test_nothing_listening_is_tcp_not_an_error(self):
        self.assertEqual(app_probe.probe(_free_port()), 'tcp')

    def test_response_head_parsing(self):
        parse = app_probe.parse_response_head
        self.assertEqual(parse(b'HTTP/1.1 200 OK\r\nContent-Type: TEXT/HTML\r\n\r\n'), 'web')
        self.assertEqual(parse(b'HTTP/1.0 301 Moved\r\nLocation: /x\r\n\r\n'), 'web')
        self.assertEqual(parse(b'HTTP/1.1 404 Not Found\r\ncontent-type: text/plain\r\n\r\n'), 'http')
        self.assertEqual(parse(b'HTTP/1.1 200 OK\r\n\r\n'), 'http')
        self.assertEqual(parse(b'-ERR unknown command\r\n'), 'tcp')
        self.assertEqual(parse(b'HTTP/1.1 garbage'), 'tcp')

    def test_an_agent_cli_port_is_agent_and_never_probed(self):
        self._process(4100, 'claude')
        prober = mock.Mock(return_value='http')
        out = app_probe.classify(
            [{'port': 34143, 'addr': '127.0.0.1', 'inode': 77}],
            lambda inodes: {77: 4100}, proc_root=self.proc, prober=prober)
        self.assertEqual(out[34143], {'kind': 'agent',
                                      'owner': {'pid': 4100, 'comm': 'claude'}})
        prober.assert_not_called()

    def test_an_agent_run_by_node_is_recognised_by_its_script(self):
        self._process(4101, 'node', ['node', '/usr/lib/node_modules/.bin/gemini'])
        out = app_probe.classify(
            [{'port': 4000, 'addr': '127.0.0.1', 'inode': 78}],
            lambda inodes: {78: 4101}, proc_root=self.proc,
            prober=lambda *a: 'http')
        self.assertEqual(out[4000]['kind'], 'agent')

    def test_a_dev_server_keeps_its_owner_and_probed_kind(self):
        self._process(4102, 'node', ['node', '/w/node_modules/.bin/vite'])
        out = app_probe.classify(
            [{'port': 5173, 'addr': '127.0.0.1', 'inode': 79}],
            lambda inodes: {79: 4102}, proc_root=self.proc,
            prober=lambda *a: 'web')
        self.assertEqual(out[5173], {'kind': 'web',
                                     'owner': {'pid': 4102, 'comm': 'node'}})

    def test_an_unchanged_socket_is_probed_once(self):
        prober = mock.Mock(return_value='web')
        owner_pids = mock.Mock(return_value={})
        listener = [{'port': 3000, 'addr': '127.0.0.1', 'inode': 91}]
        for _ in range(3):
            out = app_probe.classify(listener, owner_pids, proc_root=self.proc,
                                     prober=prober)
            self.assertEqual(out[3000]['kind'], 'web')
        self.assertEqual(prober.call_count, 1)
        self.assertEqual(owner_pids.call_count, 1)
        # A restarted server listens on a new socket: asked again.
        app_probe.classify([{'port': 3000, 'addr': '127.0.0.1', 'inode': 92}],
                           owner_pids, proc_root=self.proc, prober=prober)
        self.assertEqual(prober.call_count, 2)

    def test_a_silent_answer_is_rechecked_later(self):
        """A Next.js dev server compiling its first page looks silent for a
        few seconds; that must not pin it as `tcp` for its whole life."""
        prober = mock.Mock(side_effect=['tcp', 'web'])
        listener = [{'port': 3000, 'addr': '127.0.0.1', 'inode': 93}]
        classify = lambda: app_probe.classify(  # noqa: E731
            listener, lambda i: {}, proc_root=self.proc, prober=prober)
        self.assertEqual(classify()[3000]['kind'], 'tcp')
        self.assertEqual(classify()[3000]['kind'], 'tcp')  # cached
        self.assertEqual(prober.call_count, 1)
        later = time.monotonic() + app_probe.TCP_RECHECK_AFTER + 1
        with mock.patch.object(app_probe.time, 'monotonic', return_value=later):
            self.assertEqual(classify()[3000]['kind'], 'web')
        self.assertEqual(prober.call_count, 2)

    def test_the_overall_budget_bounds_a_refresh(self):
        def slow(port, addr, timeout):
            time.sleep(0.5)
            return 'web'
        listeners = [{'port': 4000 + i, 'addr': '127.0.0.1', 'inode': 200 + i}
                     for i in range(40)]
        started = time.monotonic()
        out = app_probe.classify(listeners, lambda i: {}, proc_root=self.proc,
                                 prober=slow, budget=0.1)
        self.assertLess(time.monotonic() - started, 0.4)
        self.assertEqual({v['kind'] for v in out.values()}, {'tcp'})
        # Unfinished probes are not cached as an answer.
        self.assertFalse(app_probe._kinds)

    def test_real_listeners_end_to_end(self):
        page, plain, silent = (self._serve(),
                               self._serve(status=404, content_type='text/plain'),
                               self._silent_socket())
        listeners = [{'port': p, 'addr': '127.0.0.1', 'inode': 300 + i}
                     for i, p in enumerate((page, plain, silent))]
        started = time.monotonic()
        out = app_probe.classify(listeners, lambda i: {}, proc_root=self.proc)
        self.assertLess(time.monotonic() - started, app_probe.PROBE_BUDGET + 0.2)
        self.assertEqual([out[p]['kind'] for p in (page, plain, silent)],
                         ['web', 'http', 'tcp'])

    def test_list_apps_adds_kind_and_owner_and_pins_keep_theirs(self):
        listeners = staticmethod(lambda: [
            {'port': 3000, 'addr': '0.0.0.0', 'inode': 11},
            {'port': 5432, 'addr': '127.0.0.1', 'inode': 12},
            {'port': 34143, 'addr': '127.0.0.1', 'inode': 13},
        ])
        kinds = {3000: 'web', 5432: 'tcp', 34143: 'http'}
        real_info = app_probe.process_info
        self._process(4200, 'claude')
        with mock.patch.object(server.AppsManager, 'PINS_PATH',
                               os.path.join(self.tmpdir, 'apps.json')), \
                mock.patch.object(server.AppsManager, 'parse_listen_ports', listeners), \
                mock.patch.object(server.AppsManager, 'detected_names',
                                  classmethod(lambda cls, inodes: {})), \
                mock.patch.object(server.AppsManager, 'socket_owner_pids',
                                  staticmethod(lambda inodes: {13: 4200})), \
                mock.patch.object(app_probe, 'probe',
                                  lambda port, addr, timeout: kinds[port]), \
                mock.patch.object(app_probe, 'process_info',
                                  lambda pid, proc_root='/proc':
                                  real_info(pid, self.proc)):
            server.AppsManager.add_pin(port=5432, name='My DB')
            server.AppsManager.add_pin(port=9999, name='Stopped')
            by_port = {r['port']: r for r in server.AppsManager.list_apps()}
        self.assertEqual(by_port[3000]['kind'], 'web')
        self.assertIsNone(by_port[3000]['owner'])
        # A pin keeps the detected kind as a hint; the row is still pinned.
        self.assertEqual(by_port[5432]['kind'], 'tcp')
        self.assertTrue(by_port[5432]['pinned'])
        self.assertEqual(by_port[5432]['status'], 'running')
        self.assertEqual(by_port[34143]['kind'], 'agent')
        self.assertEqual(by_port[34143]['owner'], {'pid': 4200, 'comm': 'claude'})
        # Not listening: nothing to classify. Existing fields untouched.
        self.assertIsNone(by_port[9999]['kind'])
        self.assertIsNone(by_port[9999]['owner'])
        self.assertEqual(by_port[9999]['status'], 'stopped')
        for row in by_port.values():
            self.assertTrue({'port', 'name', 'pinned', 'status', 'strip_prefix',
                             'addr', 'kind', 'owner'} <= set(row))

    # --- port watcher source (#997) ---

    def _watch_ports(self, listeners, owner_pids):
        real_info = app_probe.process_info
        probe = mock.Mock(side_effect=AssertionError('watch_ports must not probe'))
        with mock.patch.object(server.AppsManager, 'parse_listen_ports',
                               staticmethod(lambda: listeners)), \
                mock.patch.object(server.AppsManager, 'socket_owner_pids',
                                  staticmethod(owner_pids)), \
                mock.patch.object(app_probe, 'probe', probe), \
                mock.patch.object(app_probe, 'process_info',
                                  lambda pid, proc_root='/proc':
                                  real_info(pid, self.proc)):
            ports = server.AppsManager.watch_ports()
        probe.assert_not_called()
        return ports

    def test_watch_ports_drop_an_agent_cli_port_without_probing(self):
        """A Claude Code agent's own loopback port (404 text/plain) must not
        look like a new dev server to a `port` watcher."""
        self._process(4300, 'claude')
        self._process(4301, 'node', ['node', '/w/node_modules/.bin/vite'])
        ports = self._watch_ports(
            [{'port': 34143, 'addr': '127.0.0.1', 'inode': 21},
             {'port': 5173, 'addr': '127.0.0.1', 'inode': 22},
             {'port': 6080, 'addr': '127.0.0.1', 'inode': 23}],
            lambda inodes: {21: 4300, 22: 4301})
        self.assertEqual(ports, [5173])  # agent and infrastructure ports gone

    def test_watch_ports_keep_non_agent_and_unowned_ports(self):
        self._process(4302, 'python3', ['python3', '-m', 'http.server'])
        ports = self._watch_ports(
            [{'port': 8000, 'addr': '127.0.0.1', 'inode': 31},
             {'port': 3000, 'addr': '::1', 'inode': 32},
             {'port': 9000, 'addr': '127.0.0.1', 'inode': 0}],
            lambda inodes: {31: 4302})
        self.assertEqual(ports, [3000, 8000, 9000])

    def test_watch_ports_survive_a_failing_owner_lookup(self):
        def boom(inodes):
            raise OSError('proc unreadable')
        ports = self._watch_ports(
            [{'port': 5173, 'addr': '127.0.0.1', 'inode': 41}], boom)
        self.assertEqual(ports, [5173])

    def test_page_kind_probes_the_listening_address_uncached(self):
        listeners = staticmethod(lambda: [
            {'port': 5173, 'addr': '::1', 'inode': 51}])
        probe = mock.Mock(side_effect=['tcp', 'web'])
        with mock.patch.object(server.AppsManager, 'parse_listen_ports', listeners), \
                mock.patch.object(app_probe, 'probe', probe):
            self.assertEqual(server.AppsManager.page_kind(5173), 'tcp')
            self.assertEqual(server.AppsManager.page_kind(5173), 'web')
            self.assertIsNone(server.AppsManager.page_kind(3000))
        probe.assert_called_with(5173, '::1')
        self.assertEqual(probe.call_count, 2)


#: `docker ps --format '{{.Names}}\t{{.Image}}\t{{.Ports}}'`, in the shapes
#: the runtime prints: published on v4 and v6, a published range, a port
#: that is only exposed, a container with nothing published, one that docker
#: named itself.
DOCKER_PS = '\t'.join(['juice-shop', 'bkimminich/juice-shop',
                       '0.0.0.0:3000->3000/tcp, :::3000->3000/tcp']) + '\n' + \
    '\t'.join(['nostalgic_turing', 'registry.local:5000/acme/orders-api:1.4',
               '0.0.0.0:8000-8001->8000-8001/tcp']) + '\n' + \
    '\t'.join(['cache', 'redis:7', '6379/tcp']) + '\n' + \
    '\t'.join(['quiet_hopper', 'sha256:' + 'ab' * 32, '[::]:9000->9000/tcp']) + '\n'


class ContainerNamingTests(unittest.TestCase):
    """An app published from a container is named after the container.

    Its port is held by the container runtime's proxy, in the runtime's own
    container, where this server's /proc walk cannot see it — so on the live
    workspace `docker run -p 3000:3000 bkimminich/juice-shop` read "Port
    3000" on the Apps list, the scan form and the scan's own page.
    """

    def setUp(self):
        server.AppsManager._container_names.clear()
        server.AppsManager._detected_names.clear()
        self.addCleanup(server.AppsManager._container_names.clear)
        self.addCleanup(server.AppsManager._detected_names.clear)
        self.calls = 0

    def ps(self, output):
        def fake(cls):
            self.calls += 1
            return output
        return mock.patch.object(server.AppsManager, '_ps_containers',
                                 classmethod(fake))

    def test_published_ports_map_to_the_containers_that_publish_them(self):
        ports = server.AppsManager.parse_container_ports(DOCKER_PS)
        self.assertEqual(ports[3000], 'juice-shop')
        # Docker's own made-up name says nothing; the image does.
        self.assertEqual(ports[8000], 'orders-api')
        self.assertEqual(ports[8001], 'orders-api')
        # Only exposed, not published: nothing outside can reach it.
        self.assertNotIn(6379, ports)
        # Named by an image id: nothing worth showing.
        self.assertNotIn(9000, ports)

    def test_a_chosen_name_wins_over_the_image(self):
        self.assertEqual(server.AppsManager.container_label(
            'my-shop', 'bkimminich/juice-shop:latest'), 'my-shop')
        self.assertEqual(server.AppsManager.container_label(
            'eager_lovelace', 'bkimminich/juice-shop:latest@sha256:' + 'c' * 64),
            'juice-shop')
        self.assertEqual(server.AppsManager.container_label('', ''), '')

    def test_a_runtime_port_pool_is_not_an_app(self):
        line = 'pool\tsome/pool\t0.0.0.0:20000-29999->20000-29999/tcp\n'
        ports = server.AppsManager.parse_container_ports(line)
        self.assertEqual(list(ports), [20000])

    def test_garbage_lines_are_skipped(self):
        self.assertEqual(server.AppsManager.parse_container_ports(
            'not\ta docker line\nWARNING: something\n\n'), {})
        self.assertEqual(server.AppsManager.parse_container_ports(None), {})

    def test_list_apps_names_a_containerised_app(self):
        listeners = staticmethod(lambda: [
            {'port': 3000, 'addr': '0.0.0.0', 'inode': 41},
            {'port': 5173, 'addr': '0.0.0.0', 'inode': 42},
        ])
        proc_names = classmethod(
            lambda cls, inodes: {i: {42: 'my-vite-app'}.get(i, '') for i in inodes})
        with tempfile.TemporaryDirectory() as tmp, self.ps(DOCKER_PS), \
                mock.patch.object(server.AppsManager, 'PINS_PATH',
                                  os.path.join(tmp, 'apps.json')), \
                mock.patch.object(server.AppsManager, 'parse_listen_ports',
                                  listeners), \
                mock.patch.object(server.AppsManager, 'detected_names',
                                  proc_names):
            by_port = {r['port']: r for r in server.AppsManager.list_apps()}
        self.assertEqual(by_port[3000]['name'], 'juice-shop')
        # /proc named it, so the runtime was never needed for it.
        self.assertEqual(by_port[5173]['name'], 'my-vite-app')

    def test_one_lookup_per_new_socket_not_one_per_refresh(self):
        with self.ps(DOCKER_PS):
            first = server.AppsManager.container_names({3000: 41, 4000: 43})
            again = server.AppsManager.container_names({3000: 41, 4000: 43})
        self.assertEqual(first, {3000: 'juice-shop', 4000: ''})
        self.assertEqual(again, first)
        self.assertEqual(self.calls, 1, 'a miss is cached like a hit')

    def test_a_runtime_that_timed_out_is_asked_again(self):
        """A slow answer is not "no containers": caching it would leave the
        app unnamed for as long as its socket lives."""
        with self.ps(None):
            self.assertEqual(server.AppsManager.container_names({3000: 41}),
                             {3000: ''})
        with self.ps(DOCKER_PS):
            self.assertEqual(server.AppsManager.container_names({3000: 41}),
                             {3000: 'juice-shop'})

    def test_no_runtime_means_no_names_and_no_error(self):
        with self.ps(''):
            self.assertEqual(server.AppsManager.container_names({3000: 41}),
                             {3000: ''})
        self.assertEqual(server.AppsManager.container_names({}), {})


class ContainerLookupTests(unittest.TestCase):
    """The real `docker ps` call, with the process itself faked: a runtime
    that hangs or refuses must not slow pages down or flood the log."""

    def setUp(self):
        # The module swaps `_ps_containers` out; this suite is about it.
        _ps_patch.stop()
        self.addCleanup(_ps_patch.start)
        for name, value in (('_container_lookup_paused_until', 0.0),
                            ('_container_lookup_error', '')):
            setattr(server.AppsManager, name, value)
            self.addCleanup(setattr, server.AppsManager, name, value)
        self.runs = 0
        which = mock.patch.object(server.shutil, 'which',
                                  lambda name: '/usr/bin/docker')
        which.start()
        self.addCleanup(which.stop)

    def run_as(self, outcome):
        def fake(*a, **kw):
            self.runs += 1
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        return mock.patch.object(server.subprocess, 'run', fake)

    def test_a_hung_runtime_is_left_alone_for_a_while(self):
        hang = subprocess.TimeoutExpired(['docker', 'ps'], 3)
        err = io.StringIO()
        with self.run_as(hang), contextlib.redirect_stderr(err):
            self.assertIsNone(server.AppsManager._ps_containers())
            self.assertIsNone(server.AppsManager._ps_containers())
        self.assertEqual(self.runs, 1, 'the second page load did not wait')
        self.assertIn('[apps] docker ps gave no answer', err.getvalue())

    def test_it_is_asked_again_once_the_pause_is_over(self):
        ok = subprocess.CompletedProcess([], 0, stdout=DOCKER_PS, stderr='')
        server.AppsManager._container_lookup_paused_until = time.monotonic() - 1
        with self.run_as(ok):
            self.assertEqual(server.AppsManager._ps_containers(), DOCKER_PS)

    def test_a_refusal_is_logged_once_not_on_every_load(self):
        down = subprocess.CompletedProcess(
            [], 1, stdout='', stderr='Cannot connect to the Docker daemon')
        err = io.StringIO()
        with self.run_as(down), contextlib.redirect_stderr(err):
            self.assertEqual(server.AppsManager._ps_containers(), '')
            self.assertEqual(server.AppsManager._ps_containers(), '')
        self.assertEqual(err.getvalue().count('Cannot connect'), 1)

    def test_recovery_is_logged(self):
        server.AppsManager._container_lookup_error = 'docker ps failed: x'
        ok = subprocess.CompletedProcess([], 0, stdout='', stderr='')
        err = io.StringIO()
        with self.run_as(ok), contextlib.redirect_stderr(err):
            server.AppsManager._ps_containers()
        self.assertIn('answering again', err.getvalue())


# --- HTTP endpoint tests (auth bypassed) -------------------------------

class AppsApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.mkdtemp(prefix='kc-apps-api-')
        cls._pins_save = server.AppsManager.PINS_PATH
        server.AppsManager.PINS_PATH = os.path.join(cls.tmpdir, 'apps.json')
        cls._auth_save = server.BrowserHandler.check_claude_auth
        server.BrowserHandler.check_claude_auth = lambda self: True
        cls._readonly_save = server.READONLY_MODE
        server.READONLY_MODE = False

        cls.port = _free_port()
        cls.httpd = http.server.ThreadingHTTPServer(
            ('127.0.0.1', cls.port), server.BrowserHandler,
        )
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        server.AppsManager.PINS_PATH = cls._pins_save
        server.BrowserHandler.check_claude_auth = cls._auth_save
        server.READONLY_MODE = cls._readonly_save
        import shutil
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    def _req(self, method, path, body=None):
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode()
            headers['Content-Type'] = 'application/json'
        req = urllib.request.Request(
            f'http://127.0.0.1:{self.port}{path}',
            data=data, headers=headers, method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                raw = r.read()
                return r.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, raw

    def test_apps_list_endpoint_returns_envelope(self):
        status, body = self._req('GET', '/api/apps')
        self.assertEqual(status, 200)
        self.assertIn('apps', body)
        self.assertIn('unavailable_reason', body)
        self.assertIn('auth_mode', body)
        self.assertIsInstance(body['apps'], list)

    def test_pin_create_and_delete_roundtrip(self):
        # Add a pin via the HTTP API and confirm it appears in the list.
        status, body = self._req('POST', '/api/apps/pins',
                                 {'port': 4321, 'name': 'API Test App'})
        self.assertEqual(status, 201)
        self.assertTrue(body.get('ok'))

        status, body = self._req('GET', '/api/apps')
        self.assertEqual(status, 200)
        ports = [a['port'] for a in body['apps']]
        self.assertIn(4321, ports)

        status, body = self._req('DELETE', '/api/apps/pins/4321')
        self.assertEqual(status, 200)
        self.assertTrue(body['removed'])

        status, body = self._req('GET', '/api/apps')
        self.assertNotIn(4321, [a['port'] for a in body['apps']])

    def test_pin_create_rejects_invalid_name(self):
        status, body = self._req('POST', '/api/apps/pins',
                                 {'port': 4321, 'name': 'has\nnewline'})
        self.assertEqual(status, 400)
        self.assertIn('error', body)

    def test_pin_create_rejects_invalid_port(self):
        status, body = self._req('POST', '/api/apps/pins',
                                 {'port': 0, 'name': 'ok'})
        self.assertEqual(status, 400)


# --- Proxy tests -------------------------------------------------------

class _StubUpstreamHandler(http.server.BaseHTTPRequestHandler):
    """Records every request and echoes path/method/body back as JSON."""

    received = []  # class-level so the test can inspect after the request

    def _send(self, status, payload, extra_headers=None):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        # Send something the proxy should strip: X-Frame-Options.
        self.send_header('X-Frame-Options', 'DENY')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        type(self).received.append(('GET', self.path, dict(self.headers), b''))
        # Special path: a font, to exercise the referer-based fallback for
        # sub-resources that escaped the proxy prefix to the dashboard root.
        if self.path == '/assets/icon.ttf':
            self.send_response(200)
            self.send_header('Content-Type', 'font/ttf')
            self.send_header('Content-Length', '4')
            self.end_headers()
            self.wfile.write(b'TTF!')
            return
        # Root-absolute Location from a nested path (an app's auth redirect).
        if self.path == '/nested/deep/redirect':
            self.send_response(302)
            self.send_header('Location', '/login?next=%2Fnested')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        # Special path: emit a Location header so we can verify rewriting.
        if self.path == '/redirect':
            self.send_response(302)
            self.send_header('Location', f'http://127.0.0.1:{self.server.server_port}/elsewhere')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        # Special path: a stock Vite-style index.html with absolute asset URLs
        # so we can verify the proxy rewrites them under the prefix.
        if self.path == '/html':
            html = (
                b'<!doctype html><html><head>'
                b'<script type="module" crossorigin src="/assets/index-DMwNl9rx.js"></script>'
                b'<link rel="stylesheet" href="/assets/index-DeubTYm-.css">'
                b'<script src="/_next/static/chunks/main-abc123.js" defer></script>'
                b'<link rel="stylesheet" href="/_next/static/chunks/style-def456.css">'
                b'<link rel="preconnect" href="https://fonts.googleapis.com">'
                b'<img data-src="/lazy.png">'
                b'</head><body><a href="docs/page">rel</a></body></html>'
            )
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return
        self._send(200, {'method': 'GET', 'path': self.path})

    def do_POST(self):
        n = int(self.headers.get('Content-Length') or 0)
        body = self.rfile.read(n) if n else b''
        type(self).received.append(('POST', self.path, dict(self.headers), body))
        self._send(200, {'method': 'POST', 'path': self.path, 'body': body.decode()})

    def log_message(self, fmt, *args):  # silence stderr
        return


class RelativeLocationTests(unittest.TestCase):
    """server._relative_location: proxy-path Locations made request-relative."""

    def check(self, target, request_path, want):
        got = server._relative_location(target, request_path)
        self.assertEqual(got, want)
        # Resolving it under an unseen external prefix lands on prefix+target.
        resolved = urllib.parse.urljoin('https://h/oauth' + request_path, got)
        self.assertEqual(resolved, 'https://h/oauth' + target)

    def test_cases(self):
        p = '/api/app-proxy/8080'
        self.check(p + '/login', p + '/', './login')
        self.check(p + '/login', p + '/x', './login')
        self.check(p + '/login', p + '/a/b/c', '../../login')
        self.check(p + '/', p + '/a/b', '../')
        self.check(p + '/', p + '/', './')
        self.check(p + '/', p, './8080/')
        self.check(p + '/a/', p + '/', './a/')
        self.check(p + '/login?next=%2Fa#f', p + '/a/b', '../login?next=%2Fa#f')
        self.check(p + '/x#frag', p + '/', './x#frag')
        self.check(p + '/a:b', p + '/', './a:b')


class AppsProxyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.mkdtemp(prefix='kc-apps-proxy-')
        cls._pins_save = server.AppsManager.PINS_PATH
        server.AppsManager.PINS_PATH = os.path.join(cls.tmpdir, 'apps.json')
        cls._auth_save = server.BrowserHandler.check_claude_auth
        server.BrowserHandler.check_claude_auth = lambda self: True
        cls._readonly_save = server.READONLY_MODE
        server.READONLY_MODE = False

        # Spin up the stub upstream.
        cls.upstream_port = _free_port()
        cls.upstream = http.server.ThreadingHTTPServer(
            ('127.0.0.1', cls.upstream_port), _StubUpstreamHandler,
        )
        cls.upstream_thread = threading.Thread(target=cls.upstream.serve_forever, daemon=True)
        cls.upstream_thread.start()

        # Make is_proxyable report the upstream as listening without
        # touching /proc/net/tcp on the test host.
        cls._parse_save = server.AppsManager.parse_listen_ports
        server.AppsManager.parse_listen_ports = staticmethod(
            lambda: [{'port': cls.upstream_port, 'addr': '127.0.0.1', 'inode': 0}]
        )

        # Boot the dashboard server pointing at the same upstream.
        cls.port = _free_port()
        cls.httpd = http.server.ThreadingHTTPServer(
            ('127.0.0.1', cls.port), server.BrowserHandler,
        )
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        # Give both servers a moment to start accepting.
        time.sleep(0.05)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown(); cls.httpd.server_close()
        cls.upstream.shutdown(); cls.upstream.server_close()
        server.AppsManager.PINS_PATH = cls._pins_save
        server.AppsManager.parse_listen_ports = cls._parse_save
        server.BrowserHandler.check_claude_auth = cls._auth_save
        server.READONLY_MODE = cls._readonly_save
        import shutil
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    def setUp(self):
        _StubUpstreamHandler.received.clear()

    def _proxy_url(self, suffix=''):
        return f'http://127.0.0.1:{self.port}/api/app-proxy/{self.upstream_port}{suffix}'

    def test_get_forwards_path_and_strips_prefix(self):
        # Default behaviour: prefix stripped, upstream sees /hello/world?x=1
        with urllib.request.urlopen(self._proxy_url('/hello/world?x=1'), timeout=5) as r:
            self.assertEqual(r.status, 200)
            body = json.loads(r.read())
            # Frame-blocking header must be filtered by the proxy.
            self.assertNotIn('x-frame-options', {k.lower() for k in r.headers.keys()})
        self.assertEqual(body['method'], 'GET')
        self.assertEqual(body['path'], '/hello/world?x=1')
        # Upstream saw the forwarded path AND a proxy-prefix header.
        m, p, hdrs, _ = _StubUpstreamHandler.received[-1]
        self.assertEqual(m, 'GET')
        self.assertEqual(p, '/hello/world?x=1')
        self.assertEqual(hdrs.get('X-Forwarded-Prefix'), f'/api/app-proxy/{self.upstream_port}')

    def test_get_keeps_oauth_and_browser_segments_in_the_app_path(self):
        # do_GET used to delete /oauth and /browser anywhere in the URL, so a
        # previewed app's OAuth callback reached it as /callback on GET (POST
        # was already prefix-only). Only the dashboard's own leading route
        # prefixes may be stripped.
        with urllib.request.urlopen(self._proxy_url('/oauth/callback?code=1'), timeout=5) as r:
            self.assertEqual(json.loads(r.read())['path'], '/oauth/callback?code=1')
        url = f'http://127.0.0.1:{self.port}/oauth/api/app-proxy/{self.upstream_port}/browser/x'
        with urllib.request.urlopen(url, timeout=5) as r:
            self.assertEqual(json.loads(r.read())['path'], '/browser/x')

    def test_post_body_round_trips(self):
        req = urllib.request.Request(
            self._proxy_url('/echo'), data=b'{"hi":"there"}',
            headers={'Content-Type': 'application/json'}, method='POST',
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            body = json.loads(r.read())
        self.assertEqual(body['method'], 'POST')
        self.assertEqual(body['path'], '/echo')
        self.assertEqual(body['body'], '{"hi":"there"}')

    def test_strip_prefix_pin_keeps_proxy_prefix(self):
        # With strip_prefix=True the upstream sees the full /api/app-proxy/<port>
        # prefix preserved (Vite-style apps configured with that as --base).
        server.AppsManager.add_pin(port=self.upstream_port, name='Vite', strip_prefix=True)
        try:
            with urllib.request.urlopen(self._proxy_url('/main.js'), timeout=5) as r:
                body = json.loads(r.read())
            self.assertEqual(body['path'], f'/api/app-proxy/{self.upstream_port}/main.js')
        finally:
            server.AppsManager.remove_pin(self.upstream_port)

    def test_root_path_redirects_to_trailing_slash(self):
        # Use a no-redirect opener so urllib doesn't auto-follow the 301.
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        opener = urllib.request.build_opener(NoRedirect)
        try:
            opener.open(self._proxy_url(''), timeout=5)
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 301)
            self.assertEqual(self._resolved(self._proxy_url(''), e),
                             f'/api/app-proxy/{self.upstream_port}/')
        else:
            self.fail('Expected 301 redirect for /api/app-proxy/<port>')

    def test_absolute_location_header_is_rewritten(self):
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        opener = urllib.request.build_opener(NoRedirect)
        try:
            opener.open(self._proxy_url('/redirect'), timeout=5)
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 302)
            self.assertEqual(self._resolved(self._proxy_url('/redirect'), e),
                             f'/api/app-proxy/{self.upstream_port}/elsewhere')
        else:
            self.fail('Expected 302 from stub upstream')

    def _no_redirect_open(self, url):
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        try:
            urllib.request.build_opener(NoRedirect).open(url, timeout=5)
        except urllib.error.HTTPError as e:
            return e
        self.fail(f'Expected a redirect from {url}')

    @staticmethod
    def _resolved(request_url, err):
        # Resolve the Location the way the browser does, against the URL it
        # actually requested.
        u = urllib.parse.urlsplit(urllib.parse.urljoin(request_url, err.headers.get('Location')))
        return u.path + ('?' + u.query if u.query else '')

    def _oauth_url(self, suffix=''):
        return f'http://127.0.0.1:{self.port}/oauth/api/app-proxy/{self.upstream_port}{suffix}'

    def test_location_keeps_external_oauth_prefix(self):
        # oauth2 ingress strips /oauth before the request reaches the server,
        # and externally a bare /api/* path is the Bearer-only ingress. An
        # absolute /api/app-proxy/... Location therefore 401s in the browser
        # (blank iframe); the relative Location must keep /oauth.
        e = self._no_redirect_open(self._oauth_url('/redirect'))
        self.assertEqual(e.code, 302)
        self.assertEqual(self._resolved(self._oauth_url('/redirect'), e),
                         f'/oauth/api/app-proxy/{self.upstream_port}/elsewhere')

    def test_root_absolute_location_from_nested_path_keeps_prefix(self):
        url = self._oauth_url('/nested/deep/redirect')
        e = self._no_redirect_open(url)
        self.assertEqual(e.code, 302)
        self.assertEqual(self._resolved(url, e),
                         f'/oauth/api/app-proxy/{self.upstream_port}/login?next=%2Fnested')

    def test_trailing_slash_redirect_keeps_oauth_prefix(self):
        e = self._no_redirect_open(self._oauth_url(''))
        self.assertEqual(e.code, 301)
        self.assertEqual(self._resolved(self._oauth_url(''), e),
                         f'/oauth/api/app-proxy/{self.upstream_port}/')

    def test_html_absolute_asset_urls_are_made_relative(self):
        # A stock build serving <script src="/assets/x"> must come back with
        # those root-absolute URLs made relative, so the browser resolves them
        # against the iframe document (…/api/app-proxy/<port>/) — preserving
        # the external /oauth auth prefix the server never sees — instead of
        # 404ing/401ing against the dashboard origin root.
        with urllib.request.urlopen(self._proxy_url('/html'), timeout=5) as r:
            self.assertEqual(r.status, 200)
            html = r.read()
            # Content-Length must reflect the rewritten (shorter) body.
            self.assertEqual(int(r.headers['Content-Length']), len(html))
        # Absolute asset URLs are now relative (leading slash dropped)...
        self.assertIn(b'src="assets/index-DMwNl9rx.js"', html)
        self.assertIn(b'href="assets/index-DeubTYm-.css"', html)
        # ...while external, data-src and already-relative URLs are untouched.
        self.assertIn(b'href="https://fonts.googleapis.com"', html)
        self.assertIn(b'data-src="/lazy.png"', html)
        self.assertIn(b'href="docs/page"', html)
        self.assertNotIn(b'src="/assets/index-DMwNl9rx.js"', html)

    def test_next_build_assets_are_not_relativized(self):
        # Next.js/Turbopack keys each chunk by the literal <script src>
        # attribute (getAttribute("src") minus a fixed base) to find + run the
        # page entry. Relativizing /_next/* would change the derived id, so the
        # entry never runs and the app hangs un-hydrated. /_next/* must stay
        # root-absolute; the escaped requests are recovered by the Referer 302.
        with urllib.request.urlopen(self._proxy_url('/html'), timeout=5) as r:
            html = r.read()
        self.assertIn(b'src="/_next/static/chunks/main-abc123.js"', html)
        self.assertIn(b'href="/_next/static/chunks/style-def456.css"', html)
        # And it must NOT have been relativized (leading slash preserved).
        self.assertNotIn(b'src="_next/static/chunks/main-abc123.js"', html)
        self.assertNotIn(b'href="_next/static/chunks/style-def456.css"', html)

    def test_html_gets_runtime_base_path_shim_in_head(self):
        # The shim that re-prefixes runtime fetch/XHR/WebSocket calls must be
        # injected right after <head>, before the app's own scripts.
        with urllib.request.urlopen(self._proxy_url('/html'), timeout=5) as r:
            html = r.read()
        self.assertIn(b'window.fetch=function', html)
        self.assertIn(b'XMLHttpRequest.prototype.open', html)
        # The shim also routes loopback backends (e.g. an API on :8086) through
        # the proxy, so it must carry the localhost rewrite logic + WS handling.
        self.assertIn(b'localhost', html)
        self.assertIn(b'WebSocket', html)
        # Injected inside <head>, ahead of the app's module script.
        head_at = html.find(b'<head')
        shim_at = html.find(b'window.fetch=function')
        script_at = html.find(b'src="assets/index-DMwNl9rx.js"')
        self.assertNotEqual(head_at, -1)
        self.assertLess(head_at, shim_at)
        self.assertLess(shim_at, script_at)

    def test_non_html_body_is_not_rewritten(self):
        # JSON (and other non-HTML) bodies must pass through byte-for-byte even
        # if they happen to contain something that looks like src="/x".
        with urllib.request.urlopen(self._proxy_url('/api/data'), timeout=5) as r:
            body = json.loads(r.read())
        self.assertEqual(body['path'], '/api/data')

    def test_referer_fallback_redirects_escaped_subresource(self):
        # A font/chunk request that escaped the prefix to the dashboard root
        # (path /assets/icon.ttf, no proxy prefix) but carries an app-proxy
        # Referer must be 302-redirected onto the proxy path (reusing the
        # Referer's prefix, incl. /oauth) so it re-enters through auth.
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        opener = urllib.request.build_opener(NoRedirect)
        req = urllib.request.Request(
            f'http://127.0.0.1:{self.port}/assets/icon.ttf',
            headers={'Referer': f'http://127.0.0.1:{self.port}/oauth/api/app-proxy/{self.upstream_port}/profile'},
        )
        try:
            opener.open(req, timeout=5)
            self.fail('expected a 302 redirect to the proxy path')
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 302)
            self.assertEqual(
                e.headers.get('Location'),
                f'/oauth/api/app-proxy/{self.upstream_port}/assets/icon.ttf',
            )
        # Following the redirect actually reaches the upstream font.
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(r.status, 200)
            self.assertEqual(r.read(), b'TTF!')

    def test_origin_header_rewritten_to_localhost(self):
        # @font-face fonts and fetch() are CORS requests carrying Origin; dev
        # servers often 500 a foreign Origin. The proxy must rewrite it to the
        # upstream's localhost form before forwarding.
        req = urllib.request.Request(
            self._proxy_url('/echo'),
            headers={'Origin': 'https://imran.dev.scalebase.io'},
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            r.read()
        _m, _p, hdrs, _b = _StubUpstreamHandler.received[-1]
        self.assertEqual(hdrs.get('Origin'), f'http://localhost:{self.upstream_port}')

    def test_no_referer_does_not_proxy_to_app(self):
        # Same path WITHOUT an app-proxy Referer must NOT be touched — it falls
        # through to the dashboard's normal handling (404 here).
        try:
            urllib.request.urlopen(f'http://127.0.0.1:{self.port}/assets/icon.ttf', timeout=5)
            self.fail('expected the dashboard to 404 without an app-proxy referer')
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 404)

    def test_proxy_rejects_internal_port(self):
        # 8080 is in INTERNAL_PORTS. Returns 403 with a reason.
        try:
            urllib.request.urlopen(
                f'http://127.0.0.1:{self.port}/api/app-proxy/8080/', timeout=5,
            )
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 403)
            self.assertIn(b'reserved', e.read())
        else:
            self.fail('Expected 403 for internal port')


if __name__ == '__main__':
    unittest.main()
