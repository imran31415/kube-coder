"""port_relay: the temporary relay that lets a scan reach a loopback-only app
(#1008).

Real sockets on 127.0.0.1 throughout: a relay is bytes moving between two
addresses, and a stubbed socket would prove nothing about that. Each test
binds port 0 and asks for the port it got, so nothing collides.
"""

import contextlib
import io
import json
import os
import socket
import sys
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import observability_logging  # noqa: E402
import port_relay  # noqa: E402

TIMEOUT = 5


def free_port():
    """A port nothing listens on: bound once, then let go."""
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


class Upstream:
    """A tiny app on loopback. `mode` says how it answers each connection:

    * `echo`  — sends back whatever arrives, until the client hangs up.
    * `reply` — reads until the client half-closes, then answers once with
      how many bytes it got. Only works if the relay passes the half-close on.
    * `hold`  — accepts and keeps the connection open without answering.
    """

    def __init__(self, mode='echo'):
        self.mode = mode
        self.sock = socket.socket()
        self.sock.bind(('127.0.0.1', 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.accepted = 0
        self.held = []
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.accepted += 1
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn):
        if self.mode == 'hold':
            self.held.append(conn)
            return
        with conn:
            got = b''
            while True:
                data = conn.recv(65536)
                if not data:
                    break
                if self.mode == 'echo':
                    conn.sendall(data)
                else:
                    got += data
            if self.mode == 'reply':
                conn.sendall(f'got {len(got)} bytes'.encode())

    def close(self):
        self.sock.close()
        for conn in self.held:
            conn.close()


def connect(port):
    s = socket.create_connection(('127.0.0.1', port), timeout=TIMEOUT)
    s.settimeout(TIMEOUT)
    return s


def read_to_end(sock):
    out = b''
    while True:
        data = sock.recv(65536)
        if not data:
            return out
        out += data


def logged(buffer, name):
    """Every JSON log line with this event name."""
    lines = [json.loads(ln) for ln in buffer.getvalue().splitlines()
             if ln.startswith('{')]
    return [ln for ln in lines if ln.get('event') == name]


class RelayTestCase(unittest.TestCase):

    def setUp(self):
        # event_every remembers what it last wrote, across tests.
        observability_logging._limits.clear()
        self.log = io.StringIO()
        stack = contextlib.ExitStack()
        stack.enter_context(contextlib.redirect_stderr(self.log))
        self.addCleanup(stack.close)

    def relay_to(self, upstream_port, **kw):
        relay = port_relay.PortRelay(('127.0.0.1', 0),
                                     ('127.0.0.1', upstream_port), **kw).open()
        self.addCleanup(relay.close)
        return relay, relay.address[1]


class PortRelayTests(RelayTestCase):

    def test_bytes_go_through_both_ways(self):
        app = Upstream('echo')
        self.addCleanup(app.close)
        _, port = self.relay_to(app.port)
        with connect(port) as client:
            client.sendall(b'GET / HTTP/1.1\r\n\r\n')
            self.assertEqual(client.recv(1024), b'GET / HTTP/1.1\r\n\r\n')

    def test_a_large_body_arrives_whole(self):
        app = Upstream('reply')
        self.addCleanup(app.close)
        _, port = self.relay_to(app.port)
        body = b'x' * (1024 * 1024)
        with connect(port) as client:
            client.sendall(body)
            client.shutdown(socket.SHUT_WR)
            self.assertEqual(read_to_end(client), b'got 1048576 bytes')

    def test_a_half_close_is_passed_on_so_the_app_can_answer(self):
        """A client that finishes sending and waits for the answer — the app
        only answers once it sees the end of the request."""
        app = Upstream('reply')
        self.addCleanup(app.close)
        _, port = self.relay_to(app.port)
        with connect(port) as client:
            client.sendall(b'hello')
            client.shutdown(socket.SHUT_WR)
            self.assertEqual(read_to_end(client), b'got 5 bytes')

    def test_close_ends_live_connections_and_stops_accepting(self):
        app = Upstream('hold')
        self.addCleanup(app.close)
        relay, port = self.relay_to(app.port)
        client = connect(port)
        self.addCleanup(client.close)
        deadline = time.time() + TIMEOUT
        while app.accepted < 1 and time.time() < deadline:
            time.sleep(0.02)
        relay.close()
        self.assertEqual(client.recv(1024), b'')
        with self.assertRaises(OSError):
            connect(port).close()

    def test_close_twice_is_harmless(self):
        app = Upstream('echo')
        self.addCleanup(app.close)
        relay, _ = self.relay_to(app.port)
        relay.close()
        relay.close()

    def test_an_app_that_stopped_closes_the_connection_and_says_so_once(self):
        _, port = self.relay_to(free_port())
        for _ in range(3):
            with connect(port) as client:
                self.assertEqual(client.recv(1024), b'')
        events = logged(self.log, 'scan_relay_upstream_failed')
        self.assertEqual(len(events), 1, 'rate-limited to one line')
        self.assertEqual(events[0]['level'], 'WARNING')
        self.assertEqual(events[0]['upstream_host'], '127.0.0.1')

    def test_connections_past_the_ceiling_are_turned_away(self):
        app = Upstream('hold')
        self.addCleanup(app.close)
        _, port = self.relay_to(app.port, max_connections=1)
        first = connect(port)
        self.addCleanup(first.close)
        deadline = time.time() + TIMEOUT
        while app.accepted < 1 and time.time() < deadline:
            time.sleep(0.02)
        with connect(port) as second:
            self.assertEqual(second.recv(1024), b'')
        self.assertEqual(len(logged(self.log, 'scan_relay_full')), 1)

    def test_an_address_in_use_raises_and_leaves_nothing_open(self):
        with socket.socket() as taken:
            taken.bind(('127.0.0.1', 0))
            taken.listen(1)
            relay = port_relay.PortRelay(taken.getsockname(), ('127.0.0.1', 1))
            with self.assertRaises(OSError):
                relay.open()
        self.assertIsNone(relay._server)

    def test_it_never_logs_what_it_carries(self):
        app = Upstream('echo')
        self.addCleanup(app.close)
        relay, port = self.relay_to(app.port)
        with connect(port) as client:
            client.sendall(b'password=hunter2')
            client.recv(1024)
        relay.close()
        self.assertNotIn('hunter2', self.log.getvalue())


class FakeRelay:
    """Stands in for PortRelay inside the pool tests."""

    instances = []

    def __init__(self, listen, upstream):
        self.listen, self.upstream = listen, upstream
        self.opened = self.closed = 0
        self.connections = 0
        FakeRelay.instances.append(self)

    def open(self):
        self.opened += 1
        return self

    def close(self):
        self.closed += 1

    def seconds_open(self):
        return 1.0


class BrokenRelay(FakeRelay):
    def open(self):
        raise OSError(98, 'Address already in use')


class RelayPoolTests(RelayTestCase):

    LISTEN = ('10.0.0.1', 5173)
    UPSTREAM = ('127.0.0.1', 5173)

    def setUp(self):
        super().setUp()
        FakeRelay.instances = []
        self.pool = port_relay.RelayPool(factory=FakeRelay)

    def test_the_first_owner_opens_it(self):
        relay = self.pool.acquire('scan-a', self.LISTEN, self.UPSTREAM)
        self.assertEqual(relay.opened, 1)
        self.assertTrue(self.pool.holds(self.LISTEN))
        self.assertTrue(self.pool.owns('scan-a'))
        self.assertEqual(self.pool.upstream_for(self.LISTEN), self.UPSTREAM)
        opened = logged(self.log, 'scan_relay_opened')
        self.assertEqual(opened[0]['listen_port'], 5173)
        self.assertEqual(opened[0]['owner'], 'scan-a')

    def test_two_scans_of_one_app_share_one_relay(self):
        a = self.pool.acquire('scan-a', self.LISTEN, self.UPSTREAM)
        b = self.pool.acquire('scan-b', self.LISTEN, self.UPSTREAM)
        self.assertIs(a, b)
        self.assertEqual(len(FakeRelay.instances), 1)
        self.assertEqual(logged(self.log, 'scan_relay_shared')[0]['owners'], 2)

    def test_the_first_scan_to_end_does_not_cut_the_other_off(self):
        relay = self.pool.acquire('scan-a', self.LISTEN, self.UPSTREAM)
        self.pool.acquire('scan-b', self.LISTEN, self.UPSTREAM)
        self.assertTrue(self.pool.release('scan-a'))
        self.assertEqual(relay.closed, 0)
        self.assertTrue(self.pool.holds(self.LISTEN))
        self.assertTrue(self.pool.release('scan-b'))
        self.assertEqual(relay.closed, 1)
        self.assertFalse(self.pool.holds(self.LISTEN))
        self.assertIsNone(self.pool.upstream_for(self.LISTEN))
        self.assertEqual(len(logged(self.log, 'scan_relay_closed')), 1)

    def test_asking_twice_for_one_owner_counts_once(self):
        relay = self.pool.acquire('scan-a', self.LISTEN, self.UPSTREAM)
        self.pool.acquire('scan-a', self.LISTEN, self.UPSTREAM)
        self.pool.release('scan-a')
        self.assertEqual(relay.closed, 1)

    def test_releasing_what_was_never_held_is_harmless(self):
        self.assertFalse(self.pool.release('nobody'))
        self.pool.acquire('scan-a', self.LISTEN, self.UPSTREAM)
        self.pool.release('scan-a')
        self.assertFalse(self.pool.release('scan-a'))

    def test_a_relay_that_cannot_open_leaves_nothing_held(self):
        pool = port_relay.RelayPool(factory=BrokenRelay)
        with self.assertRaises(OSError):
            pool.acquire('scan-a', self.LISTEN, self.UPSTREAM)
        self.assertFalse(pool.holds(self.LISTEN))
        self.assertFalse(pool.owns('scan-a'))
        failed = logged(self.log, 'scan_relay_open_failed')
        self.assertEqual(failed[0]['errno'], 98)
        self.assertEqual(failed[0]['level'], 'WARNING')

    def test_with_real_relays_end_to_end(self):
        app = Upstream('echo')
        self.addCleanup(app.close)
        pool = port_relay.RelayPool()
        relay = pool.acquire('scan-a', ('127.0.0.1', 0), ('127.0.0.1', app.port))
        self.addCleanup(relay.close)
        with connect(relay.address[1]) as client:
            client.sendall(b'ping')
            self.assertEqual(client.recv(16), b'ping')
        pool.release('scan-a')
        with self.assertRaises(OSError):
            connect(relay.address[1]).close()


if __name__ == '__main__':
    unittest.main()
