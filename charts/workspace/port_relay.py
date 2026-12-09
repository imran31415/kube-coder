"""A temporary TCP relay, so a scan can reach an app that listens only on
loopback (#1008).

## Why it exists

The scanner runs in a container and reaches this workspace through the
container network's gateway address. Many dev servers (Vite, Flask, Django,
Rails) listen only on 127.0.0.1 by default, which that address never reaches,
so the user used to be told to restart their app "listening on 0.0.0.0" —
something a person who is not a developer cannot be expected to do. Instead,
for the length of a scan, a relay listens on the gateway address at the app's
own port and passes every connection through to the app on loopback.

## Mechanism here, policy in the caller

This module copies bytes between one listening address and one upstream
address, and knows nothing about scans. Which address to listen on, where to
forward to, and when to open and close are decided by
`scan_backends.LocalStrixBackend`, its only caller. That keeps it below the
ScanBackend seam, and it keeps this file testable with plain sockets.

It never reads, parses or logs the bytes it carries.
"""

import logging
import selectors
import socket
import threading
import time

from observability_logging import event, event_every

SERVICE = 'workspace'

#: Connections in flight at once. A scanner opens a few dozen; this is a
#: ceiling against a runaway, not a limit anyone should meet.
MAX_CONNECTIONS = 256
#: A connection with no traffic either way for this long is closed.
IDLE_TIMEOUT_SECONDS = 600
#: How long reaching the app may take before a connection is given up.
CONNECT_TIMEOUT_SECONDS = 5
#: How often the accept loop wakes to notice that the relay was closed.
ACCEPT_POLL_SECONDS = 0.5
#: Rate limit for the warnings a busy scan could otherwise repeat per request.
LOG_EVERY_SECONDS = 60

_BACKLOG = 128
_CHUNK = 64 * 1024


def _family(host):
    return socket.AF_INET6 if ':' in host else socket.AF_INET


class PortRelay:
    """Listens on `listen` and passes each connection through to `upstream`.

    Both are `(host, port)`. `open()` binds and returns at once; connections
    are served on daemon threads, one per connection. `close()` stops
    accepting and ends every connection still in flight.
    """

    def __init__(self, listen, upstream, *, max_connections=MAX_CONNECTIONS,
                 idle_timeout=IDLE_TIMEOUT_SECONDS,
                 connect_timeout=CONNECT_TIMEOUT_SECONDS):
        self.listen = (str(listen[0]), int(listen[1]))
        self.upstream = (str(upstream[0]), int(upstream[1]))
        self.max_connections = max_connections
        self.idle_timeout = idle_timeout
        self.connect_timeout = connect_timeout
        #: Connections accepted since `open()`, for the close log.
        self.connections = 0
        self.opened_at = None
        self._server = None
        self._lock = threading.Lock()
        self._live = set()       # every socket of every connection in flight
        self._active = 0         # connections in flight
        self._closed = False

    # -- lifecycle ----------------------------------------------------------

    def open(self):
        """Bind and start accepting. Raises `OSError` when the address is
        taken or not on this machine; nothing is left open then."""
        server = socket.socket(_family(self.listen[0]), socket.SOCK_STREAM)
        try:
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind(self.listen)
            server.listen(_BACKLOG)
            # A timeout rather than a blocking accept: on Linux, closing a
            # socket does not wake a thread blocked in accept() on it.
            server.settimeout(ACCEPT_POLL_SECONDS)
        except OSError:
            server.close()
            raise
        self._server = server
        self.opened_at = time.monotonic()
        threading.Thread(target=self._accept_loop, daemon=True,
                         name=f'scan-relay-{self.listen[1]}').start()
        return self

    @property
    def address(self):
        """Where it actually listens — the real port when opened on port 0."""
        return self._server.getsockname()[:2] if self._server else self.listen

    def seconds_open(self):
        return 0 if self.opened_at is None else round(
            time.monotonic() - self.opened_at, 1)

    def close(self):
        """Stop accepting and end every connection in flight. Idempotent."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            live = list(self._live)
        for sock in live:
            # shutdown, not close: it wakes the serving thread, which owns the
            # socket and closes it on its way out.
            self._shutdown(sock, socket.SHUT_RDWR)
        if self._server is not None:
            # shutdown first: on Linux a listening socket that another thread
            # is waiting on keeps accepting after close() until that wait
            # ends; shutdown stops it at once. Windows refuses shutdown on a
            # listening socket, and close() alone is enough there.
            self._shutdown(self._server, socket.SHUT_RDWR)
            self._server.close()

    def _shutdown(self, sock, how):
        """Shut a socket down, one way or both. It failing is normal — the
        other side already hung up, or (on Windows) the socket is a listener
        — and changes nothing, so it is noted at DEBUG only."""
        try:
            sock.shutdown(how)
        except OSError as e:
            event(SERVICE, 'scan_relay_shutdown_skipped', logging.DEBUG,
                  listen_port=self.listen[1], error=e.strerror or str(e))

    # -- serving ------------------------------------------------------------

    def _accept_loop(self):
        server = self._server
        while not self._closed:
            try:
                client, _ = server.accept()
            except socket.timeout:
                continue
            except OSError as e:
                if not self._closed:
                    event(SERVICE, 'scan_relay_accept_failed', logging.WARNING,
                          listen_port=self.listen[1],
                          error=e.strerror or str(e))
                return
            if self._admit(client):
                threading.Thread(target=self._serve, args=(client,),
                                 daemon=True,
                                 name=f'scan-relay-{self.listen[1]}-conn').start()

    def _admit(self, client):
        """Count a new connection in, or turn it away when full or closed."""
        with self._lock:
            ok = not self._closed and self._active < self.max_connections
            if ok:
                self._active += 1
                self.connections += 1
                self._live.add(client)
        if ok:
            return True
        client.close()
        if not self._closed:
            event_every(LOG_EVERY_SECONDS, SERVICE, 'scan_relay_full',
                        logging.WARNING, listen_port=self.listen[1],
                        max_connections=self.max_connections)
        return False

    def _serve(self, client):
        upstream = None
        try:
            try:
                upstream = socket.create_connection(
                    self.upstream, timeout=self.connect_timeout)
            except OSError as e:
                # The app stopped, or is restarting. The scanner sees the
                # connection close, exactly as it would talking to the app.
                event_every(LOG_EVERY_SECONDS, SERVICE,
                            'scan_relay_upstream_failed', logging.WARNING,
                            listen_port=self.listen[1],
                            upstream_host=self.upstream[0],
                            error=e.strerror or str(e))
                return
            upstream.settimeout(None)
            with self._lock:
                if self._closed:
                    return
                self._live.add(upstream)
            self._pump(client, upstream)
        finally:
            with self._lock:
                self._active -= 1
                self._live.discard(client)
                self._live.discard(upstream)
            for sock in (client, upstream):
                if sock is not None:
                    sock.close()

    def _pump(self, client, upstream):
        """Copy bytes both ways until both sides are done, or nothing moves
        for `idle_timeout`. A side that finishes sending is passed on as a
        half-close, so a request/response over one connection still works."""
        peer = {client: upstream, upstream: client}
        sel = selectors.DefaultSelector()
        try:
            for sock in peer:
                sel.register(sock, selectors.EVENT_READ)
            while sel.get_map():
                ready = sel.select(timeout=self.idle_timeout)
                if not ready:
                    return
                for key, _ in ready:
                    src = key.fileobj
                    try:
                        data = src.recv(_CHUNK)
                    except OSError:
                        return
                    if data:
                        try:
                            peer[src].sendall(data)
                        except OSError:
                            return
                        continue
                    sel.unregister(src)
                    self._shutdown(peer[src], socket.SHUT_WR)
        finally:
            sel.close()


class RelayPool:
    """The relays this process holds, one per listening address.

    Each is shared by every owner (a scan) that asked for it, and closed when
    the last of them releases it — two scans of the same app run side by
    side, and the first to end must not cut the other off.
    """

    def __init__(self, factory=PortRelay):
        self._factory = factory
        self._lock = threading.Lock()
        self._relays = {}      # (host, port) -> PortRelay
        self._owners = {}      # owner -> (host, port)

    def acquire(self, owner, listen, upstream):
        """The relay for `listen`, opened for `owner` or shared with it.

        Raises `OSError` when it cannot be opened, holding nothing then.
        """
        listen = (str(listen[0]), int(listen[1]))
        with self._lock:
            held = self._owners.get(owner)
            if held is not None:
                return self._relays[held]
            relay = self._relays.get(listen)
            if relay is None:
                relay = self._factory(listen, upstream)
                try:
                    relay.open()
                except OSError as e:
                    event(SERVICE, 'scan_relay_open_failed', logging.WARNING,
                          listen_port=listen[1], errno=e.errno,
                          error=e.strerror or str(e), owner=owner)
                    raise
                self._relays[listen] = relay
                self._owners[owner] = listen
                event(SERVICE, 'scan_relay_opened', listen_port=listen[1],
                      upstream_host=relay.upstream[0], owner=owner)
            else:
                self._owners[owner] = listen
                event(SERVICE, 'scan_relay_shared', listen_port=listen[1],
                      owners=self._count(listen), owner=owner)
            return relay

    def release(self, owner):
        """Drop `owner`'s hold. Closes the relay when nobody else holds it.
        False when `owner` held nothing — safe to call twice."""
        with self._lock:
            listen = self._owners.pop(owner, None)
            if listen is None:
                return False
            if self._count(listen):
                return True
            relay = self._relays.pop(listen, None)
        if relay is not None:
            relay.close()
            event(SERVICE, 'scan_relay_closed', listen_port=listen[1],
                  connections=relay.connections,
                  seconds_open=relay.seconds_open(), owner=owner)
        return True

    def holds(self, listen):
        with self._lock:
            return (str(listen[0]), int(listen[1])) in self._relays

    def owns(self, owner):
        with self._lock:
            return owner in self._owners

    def upstream_for(self, listen):
        """Where the relay on `listen` forwards to, or None when none is held."""
        with self._lock:
            relay = self._relays.get((str(listen[0]), int(listen[1])))
            return relay.upstream if relay else None

    def _count(self, listen):
        return sum(1 for held in self._owners.values() if held == listen)


#: The pool every scan in this process shares. Built afresh per call, the
#: backend would otherwise forget which relays it opened.
SHARED = RelayPool()
