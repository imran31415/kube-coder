"""/health on a lean `core` image (#1038).

The core image target ships without code-server and the Xvfb/noVNC desktop.
start.sh notices the missing binaries and exports CODE_SERVER_ENABLED=false /
BROWSER_ENABLED=false before it starts server.py. /health must then report
those services as 'disabled' rather than 'down', and the workspace as
'healthy' while the terminal is up, instead of being 'degraded' forever.

Run with:
    cd charts/workspace && python3 -m unittest tests.health_image_profile_test
"""

import io
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import server  # noqa: E402,F401  (wires handlers.server)
from handlers import system  # noqa: E402


class _FakeHandler(system.SystemRoutes):
    """Only what send_health_check touches: the port probe and the response."""

    def __init__(self, up_ports):
        self.up_ports = set(up_ports)
        self.wfile = io.BytesIO()

    def check_service_health(self, host, port):
        return port in self.up_ports

    def send_response(self, code):
        self.code = code

    def send_header(self, *_):
        pass

    def end_headers(self):
        pass


def _health(env, up_ports):
    h = _FakeHandler(up_ports)
    with mock.patch.dict(os.environ, env), \
         mock.patch.object(system.handlers.server, 'T3_ENABLED', False):
        h.send_health_check()
    return json.loads(h.wfile.getvalue())


class HealthImageProfileTests(unittest.TestCase):

    def test_full_image_all_up_is_healthy(self):
        data = _health({'CODE_SERVER_ENABLED': 'true', 'BROWSER_ENABLED': 'true'},
                       {8080, 7681, 6081})
        self.assertEqual(data['status'], 'healthy')
        self.assertEqual({k: v['status'] for k, v in data['services'].items()},
                         {'vscode': 'up', 'terminal': 'up', 'browser': 'up'})

    def test_full_image_browser_down_is_still_degraded(self):
        data = _health({'CODE_SERVER_ENABLED': 'true', 'BROWSER_ENABLED': 'true'},
                       {8080, 7681})
        self.assertEqual(data['status'], 'degraded')
        self.assertEqual(data['services']['browser']['status'], 'down')

    def test_core_image_reports_disabled_and_healthy(self):
        data = _health({'CODE_SERVER_ENABLED': 'false', 'BROWSER_ENABLED': 'false'},
                       {7681})
        self.assertEqual(data['status'], 'healthy')
        self.assertEqual(data['services']['vscode']['status'], 'disabled')
        self.assertEqual(data['services']['browser']['status'], 'disabled')
        self.assertEqual(data['services']['terminal']['status'], 'up')

    def test_core_image_without_terminal_is_degraded(self):
        data = _health({'CODE_SERVER_ENABLED': 'false', 'BROWSER_ENABLED': 'false'},
                       set())
        self.assertEqual(data['status'], 'degraded')

    def test_unset_flags_keep_the_old_behaviour(self):
        env = {k: v for k, v in os.environ.items()
               if k not in ('CODE_SERVER_ENABLED', 'BROWSER_ENABLED')}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertTrue(system.service_enabled('CODE_SERVER_ENABLED'))
            self.assertTrue(system.service_enabled('BROWSER_ENABLED'))


if __name__ == '__main__':
    unittest.main()
