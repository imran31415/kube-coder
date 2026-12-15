"""Tests for HTTP listen backlog and per-connection timeout (#1050)."""
import http.server
import os
import pathlib
import socket
import subprocess
import sys
import threading
import time
import unittest
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
WORKSPACE_DIR = os.path.dirname(HERE)
REPO_ROOT = pathlib.Path(WORKSPACE_DIR).parents[1]
if WORKSPACE_DIR not in sys.path:
    sys.path.insert(0, WORKSPACE_DIR)

import metrics_listener  # noqa: E402
import observability_http  # noqa: E402
import server  # noqa: E402


class WorkspaceBacklogAndTimeoutTests(unittest.TestCase):
    def test_workspace_listeners_raise_request_queue_size(self):
        self.assertEqual(server.WorkspaceHTTPServer.request_queue_size, 128)
        self.assertEqual(observability_http.BacklogThreadingHTTPServer.request_queue_size, 128)

        httpd = metrics_listener.start(lambda: '# ok\n', 0, host='127.0.0.1')
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.assertEqual(httpd.request_queue_size, 128)
        self.assertEqual(httpd.RequestHandlerClass.timeout, 60)

    def test_workspace_handlers_set_request_timeout(self):
        self.assertEqual(server.BrowserHandler.timeout, 60)
        self.assertEqual(observability_http.ObservedHTTP.timeout, 60)
        self.assertEqual(observability_http.MetricsHandler.timeout, 60)
        self.assertEqual(metrics_listener.handler_for(lambda: '').timeout, 60)

    def test_no_stock_threading_http_server_in_workspace_production_listeners(self):
        for rel in (
            'charts/workspace/server.py',
            'charts/workspace/metrics_listener.py',
            'charts/workspace/web/dev_server.py',
        ):
            src = (REPO_ROOT / rel).read_text(encoding='utf-8')
            self.assertNotIn('http.server.ThreadingHTTPServer(', src, rel)

    def test_observability_http_in_sync_between_workspace_and_controller(self):
        ws_src = (REPO_ROOT / 'charts/workspace/observability_http.py').read_text(encoding='utf-8')
        ctrl_src = (REPO_ROOT / 'charts/workspace-controller/observability_http.py').read_text(encoding='utf-8')
        self.assertEqual(ws_src, ctrl_src)

    def test_burst_connections_complete_without_backlog_stalls(self):
        # Run WorkspaceHTTPServer in a separate process (matching issue #1050's
        # repro) so client threads and the server's accept loop do not contend
        # on the same GIL.
        child_code = (
            'import http.server, sys, time\n'
            f'sys.path.insert(0, {WORKSPACE_DIR!r})\n'
            'import observability_http\n'
            'class H(http.server.BaseHTTPRequestHandler):\n'
            '    def do_GET(self):\n'
            '        time.sleep(0.02)\n'
            '        self.send_response(200)\n'
            '        self.send_header("Content-Length", "2")\n'
            '        self.end_headers()\n'
            '        self.wfile.write(b"ok")\n'
            '    def log_message(self, *a):\n'
            '        pass\n'
            'with observability_http.BacklogThreadingHTTPServer(("127.0.0.1", 0), H) as srv:\n'
            '    print(srv.server_address[1], flush=True)\n'
            '    srv.serve_forever()\n'
        )
        proc = subprocess.Popen(
            [sys.executable, '-c', child_code],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

        def cleanup_proc():
            proc.kill()
            proc.wait(timeout=5)
            proc.stdout.close()
            proc.stderr.close()

        self.addCleanup(cleanup_proc)
        port_line = proc.stdout.readline().strip()
        if not port_line.isdigit():
            proc.kill()
            self.fail(f'server failed to start: {proc.stderr.read()}')
        port = int(port_line)

        n = 120
        gate = threading.Barrier(n)
        times = []
        lock = threading.Lock()

        def worker():
            gate.wait()
            t0 = time.monotonic()
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=15) as sock:
                    sock.sendall(b'GET / HTTP/1.0\r\nHost: localhost\r\n\r\n')
                    chunks = []
                    while True:
                        part = sock.recv(4096)
                        if not part:
                            break
                        chunks.append(part)
                body = b''.join(chunks)
                dt = time.monotonic() - t0 if body.endswith(b'\r\n\r\nok') else None
            except OSError:
                dt = None
            with lock:
                times.append(dt)

        threads = [threading.Thread(target=worker) for _ in range(n)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=20)

        self.assertEqual(len(times), n)
        self.assertEqual(times.count(None), 0)
        over_1s = sum(1 for dt in times if dt is not None and dt > 1.0)
        self.assertEqual(over_1s, 0, f'over_1s={over_1s} max={max(times):.3f}s')

    def test_silent_client_is_dropped_after_timeout(self):
        class ShortTimeoutHandler(server.BrowserHandler):
            timeout = 0.25

        httpd = server.WorkspaceHTTPServer(('127.0.0.1', 0), ShortTimeoutHandler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

        sock = socket.create_connection(('127.0.0.1', port), timeout=2.0)
        self.addCleanup(sock.close)
        t0 = time.monotonic()
        sock.settimeout(3.0)
        data = sock.recv(1024)
        elapsed = time.monotonic() - t0
        self.assertEqual(data, b'')
        self.assertGreaterEqual(elapsed, 0.2)
        self.assertLess(elapsed, 2.5)

    def test_sse_stream_and_chunked_upload_survive_past_socket_timeout(self):
        received = bytearray()

        class StreamAndUploadHandler(observability_http.ObservedHTTP, http.server.BaseHTTPRequestHandler):
            timeout = 0.25

            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                for idx in range(4):
                    self.wfile.write(f'data: tick-{idx}\n\n'.encode())
                    self.wfile.flush()
                    time.sleep(0.12)

            def do_POST(self):
                remaining = int(self.headers.get('Content-Length') or 0)
                while remaining > 0:
                    chunk = self.rfile.read(min(64, remaining))
                    if not chunk:
                        break
                    received.extend(chunk)
                    remaining -= len(chunk)
                self.send_response(200)
                self.send_header('Content-Length', '2')
                self.end_headers()
                self.wfile.write(b'ok')

        httpd = server.WorkspaceHTTPServer(('127.0.0.1', 0), StreamAndUploadHandler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

        # SSE runs ~0.48s > 0.25s socket timeout without dropping.
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/events', timeout=5) as resp:
            stream_body = resp.read()
        self.assertIn(b'data: tick-3', stream_body)

        # Slow chunked upload spans ~0.40s > 0.25s socket timeout while staying active.
        sock = socket.create_connection(('127.0.0.1', port), timeout=5)
        self.addCleanup(sock.close)
        chunks = [b'a' * 64, b'b' * 64, b'c' * 64, b'd' * 64]
        total = sum(len(c) for c in chunks)
        sock.sendall(
            f'POST /upload HTTP/1.0\r\nContent-Length: {total}\r\n\r\n'.encode('ascii')
        )
        for ch in chunks:
            time.sleep(0.10)
            sock.sendall(ch)
        resp_bytes = b''
        while True:
            part = sock.recv(4096)
            if not part:
                break
            resp_bytes += part
        self.assertIn(b'200 OK', resp_bytes)
        self.assertEqual(bytes(received), b''.join(chunks))


if __name__ == '__main__':
    unittest.main()
