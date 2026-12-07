"""Which new port a Hypervisor `port` watcher fires on (#997).

A `port` watcher (first-win auto-preview, #484) baselines the loopback
listeners when a Build is dispatched and fires when a new one appears,
embedding a live preview of it in chat. The port source already leaves out
the ports agent CLIs hold for themselves (app_probe.watch_ports); this
module picks among what is left.

A dev server can be listening before it serves a page (Vite and Next.js
warm up first), so the watcher prefers a new port that answers with HTML,
and waits a bounded while for one to. A Build that never serves a page (an
API-only server) still gets its preview on the smallest new port, just
WATCH_PORT_SETTLE later. Nothing here imports `server` or
`hypervisor_session`.
"""

#: Seconds after a new port first appears to keep waiting for one that
#: serves a page, before firing on the smallest new port anyway.
WATCH_PORT_SETTLE = 30.0
#: Most new ports page-checked per poll, smallest first. The watcher loop
#: runs the check inline, and each one can take app_probe.PROBE_TIMEOUT.
WATCH_PORT_PROBE_MAX = 4


def pick_new_port(w, new, now, port_kind=None):
    """Port among the sorted `new` ones that watcher `w` fires on, or None
    to wait for the next poll.

    `port_kind(port)` returns app_probe's kind ('web' | 'http' | 'tcp') or
    None. The smallest new port serving a page wins; the common dev-server
    ports (3000, 5173, 8000…) sort ahead of ephemeral helpers. With no page
    yet, wait until WATCH_PORT_SETTLE after a new port was first seen
    (recorded on `w`, which is persisted), then take the smallest new port.
    Without `port_kind`, the smallest new port at once, as before #997.
    """
    if not new:
        return None
    if port_kind is None:
        return new[0]
    for port in new[:WATCH_PORT_PROBE_MAX]:
        try:
            kind = port_kind(port)
        except Exception:
            kind = None
        if kind == 'web':
            return port
    first_seen = w.setdefault('new_port_seen_at', now)
    if now - first_seen < WATCH_PORT_SETTLE:
        return None
    return new[0]
