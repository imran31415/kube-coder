"""Tests for controller HTTP listen backlog and per-connection timeout (#1050)."""
import os
import pathlib
import socket
import sys
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CTRL_DIR = os.path.dirname(HERE)
if CTRL_DIR not in sys.path:
    sys.path.insert(0, CTRL_DIR)

import controller  # noqa: E402
import observability_http  # noqa: E402
import signup  # noqa: E402


class ControllerBacklogAndTimeoutTests(unittest.TestCase):
    def test_controller_server_class_raises_listen_backlog(self):
        self.assertEqual(controller.BacklogThreadingHTTPServer.request_queue_size, 128)
        self.assertEqual(observability_http.BacklogThreadingHTTPServer.request_queue_size, 128)

    def test_controller_handlers_set_request_timeout(self):
        self.assertEqual(controller.Handler.timeout, 60)
        self.assertEqual(controller.MetricsHandler.timeout, 60)
        sh = signup.handler(None, 'https://example.test', 'x' * 32, b'<html></html>')
        self.assertEqual(sh.timeout, 60)

    def test_no_stock_threading_http_server_in_controller(self):
        src = (pathlib.Path(CTRL_DIR) / 'controller.py').read_text(encoding='utf-8')
        self.assertNotIn('http.server.ThreadingHTTPServer(', src)

    def test_silent_client_dropped_after_timeout_on_controller_handler(self):
        class ShortTimeoutHandler(controller.Handler):
            timeout = 0.25

        httpd = controller.BacklogThreadingHTTPServer(('127.0.0.1', 0), ShortTimeoutHandler)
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


if __name__ == '__main__':
    unittest.main()
