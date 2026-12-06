"""Classify loopback listeners for the Apps page (#988).

The Apps page used to list every loopback listener as an app with an
"Open here" button, whether or not anything viewable was behind it. Each
running Claude Code CLI holds an internal port that answers `404
text/plain`, and because it was named after the agent's worktree folder it
looked exactly like a real app.

This module answers two questions about each listener, deterministically —
an HTTP probe and /proc, never a model:

* **owner** — `{pid, comm}` of the process holding the socket.
* **kind** — what is behind the port:

  ``web``    ``GET /`` answered with ``Content-Type: text/html`` (any status),
             or with a redirect. Redirects are not followed.
  ``http``   speaks HTTP but serves no page (JSON, ``text/plain``, a 404).
  ``tcp``    accepts connections but gave no HTTP response in time (a
             database, a raw socket, a WebSocket-only server).
  ``agent``  held by an agent CLI (claude, codex, opencode, …). Never probed:
             the owner alone settles it.

`/api/apps` is polled every few seconds, so probes run concurrently with a
short per-port timeout and a bounded overall budget, and results are cached
per ``(port, inode)``. A restarted process listens on a new socket with a new
inode, which is a cache miss. A definite answer (``web``/``http``/``agent``)
is kept for the socket's life; ``tcp`` is re-checked after a short while,
because a dev server that is still compiling its first page (Next.js) looks
exactly like a silent socket for a few seconds.

Only ports the caller already found listening on loopback are probed, and
only on a loopback address. Nothing here imports `server`.
"""

import os
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait

KIND_WEB = 'web'
KIND_HTTP = 'http'
KIND_TCP = 'tcp'
KIND_AGENT = 'agent'

#: Process names of agent CLIs and agent tooling whose listeners are their
#: own plumbing, never an app the user started. Matched against the
#: process's `comm`, its executable's name, and the first two argv entries'
#: names (so `node /usr/lib/node_modules/.bin/gemini` is caught too).
AGENT_PROCESS_NAMES = frozenset({
    'claude', 'codex', 'opencode', 'ante', 'gemini', 'librefang',
    'kc-harness', 'aider', 'goose', 'cursor-agent', 'amp', 'crush', 'dsh',
    'herdr',
})

#: Seconds one port's probe may take: connect, send, and read the headers.
PROBE_TIMEOUT = 0.3
#: Seconds one classify() call may spend probing, however many ports.
PROBE_BUDGET = 1.0
#: Concurrent probes.
MAX_WORKERS = 16
#: Seconds a `tcp` answer is trusted before the port is probed again.
TCP_RECHECK_AFTER = 15.0
#: Bytes read looking for the end of the response headers.
_HEADER_MAX = 16 * 1024
_CACHE_MAX = 512

_lock = threading.Lock()
#: (port, inode) -> (kind, monotonic expiry or None for "socket's life").
_kinds = {}
#: inode -> {'pid', 'comm', 'agent'} or None when no visible process holds it.
_owners = {}


def reset_cache():
    """Forget every cached answer. Tests use this; nothing else needs to."""
    with _lock:
        _kinds.clear()
        _owners.clear()


# --- owner ---------------------------------------------------------------

def _read(path, limit=4096):
    try:
        with open(path, 'rb') as f:
            return f.read(limit)
    except OSError:
        return b''


def _exe_name(base):
    """Basename of `/proc/<pid>/exe`, or '' when it cannot be read (another
    user's process, or one that has already exited)."""
    try:
        return os.path.basename(os.readlink(os.path.join(base, 'exe')))
    except OSError:
        return ''


def process_info(pid, proc_root='/proc'):
    """`{'pid', 'comm', 'agent'}` for `pid`. `agent` is True when any of the
    process's names is an agent CLI's."""
    base = os.path.join(proc_root, str(pid))
    comm = _read(os.path.join(base, 'comm')).decode('utf-8', 'replace').strip()
    names = {comm, _exe_name(base)}
    argv = _read(os.path.join(base, 'cmdline')).split(b'\0')
    for arg in argv[:2]:
        if arg:
            names.add(os.path.basename(arg.decode('utf-8', 'replace')))
    return {
        'pid': int(pid),
        'comm': comm,
        'agent': bool(names & AGENT_PROCESS_NAMES),
    }


def owners(inodes, owner_pids, proc_root='/proc'):
    """`{inode: owner-or-None}` for `inodes`.

    `owner_pids(inodes)` maps inodes to pids (AppsManager.socket_owner_pids:
    one /proc walk for the whole set). Only inodes not seen before are
    looked up; a socket's owner cannot change while the inode lives.
    """
    with _lock:
        unknown = [i for i in inodes if i and i not in _owners]
    found = {}
    if unknown:
        try:
            pids = owner_pids(unknown) or {}
        except Exception:
            pids = {}
        for inode in unknown:
            pid = pids.get(inode)
            found[inode] = process_info(pid, proc_root) if pid else None
        with _lock:
            if len(_owners) + len(found) > _CACHE_MAX:
                _owners.clear()
            _owners.update(found)
    with _lock:
        return {i: (_owners.get(i) if i else None) for i in inodes}


def watch_ports(listeners, owner_pids, internal=(), proc_root='/proc'):
    """Sorted ports of `listeners` (`[{port, inode}]`) a Hypervisor `port`
    watcher may fire on (#997): all but the `internal` ones and those held
    by an agent CLI.

    The watcher polls this, so it only looks up owners (cached per inode)
    and never probes a port. A probe here would be wrong as well as slow: a
    dev server still warming up would read as no page and be left out, and
    once a port is in the baseline it is never new again. A port whose
    owner cannot be seen (another user's process, an app in a container) is
    kept, as it was before agents were told apart.
    """
    entries = [e for e in listeners
               if e.get('port') and e['port'] not in internal]
    try:
        found = owners([e.get('inode') for e in entries], owner_pids,
                       proc_root=proc_root)
    except Exception:
        found = {}
    return sorted(e['port'] for e in entries
                  if not (found.get(e.get('inode')) or {}).get('agent'))


# --- probe ---------------------------------------------------------------

def probe_host(addr):
    """The loopback address to dial for a listener bound to `addr`."""
    if addr in ('::1', '::'):
        return '::1'
    return '127.0.0.1'


def parse_response_head(data):
    """Kind for the first bytes a server sent back to `GET /`."""
    if not data.startswith(b'HTTP/'):
        return KIND_TCP
    head = data.split(b'\r\n\r\n', 1)[0].split(b'\n\n', 1)[0]
    lines = head.decode('latin-1').splitlines()
    parts = lines[0].split(None, 2)
    try:
        status = int(parts[1])
    except (IndexError, ValueError):
        return KIND_TCP
    if 300 <= status < 400:
        return KIND_WEB
    for line in lines[1:]:
        name, _, value = line.partition(':')
        if name.strip().lower() == 'content-type':
            media = value.split(';', 1)[0].strip().lower()
            if media in ('text/html', 'application/xhtml+xml'):
                return KIND_WEB
            break
    return KIND_HTTP


def probe(port, addr='127.0.0.1', timeout=PROBE_TIMEOUT):
    """Kind of whatever listens on loopback `port`. Never raises, and
    returns within about `timeout` seconds."""
    host = probe_host(addr)
    deadline = time.monotonic() + timeout
    data = b''
    try:
        family = socket.AF_INET6 if ':' in host else socket.AF_INET
        with socket.socket(family, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect((host, port))
            host_header = f'[{host}]' if ':' in host else host
            s.sendall(
                f'GET / HTTP/1.1\r\nHost: {host_header}:{port}\r\n'
                'User-Agent: kube-coder-app-probe\r\nAccept: text/html,*/*\r\n'
                'Connection: close\r\n\r\n'.encode())
            while len(data) < _HEADER_MAX and b'\r\n\r\n' not in data \
                    and b'\n\n' not in data:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                s.settimeout(left)
                chunk = s.recv(4096)
                if not chunk:
                    break
                data += chunk
    except (OSError, ValueError):
        # Refused, reset, or timed out: whatever arrived before that (often
        # nothing) is all there is to classify.
        return parse_response_head(data) if data else KIND_TCP
    return parse_response_head(data) if data else KIND_TCP


def page_kind(port, listeners):
    """Kind of whatever listens on loopback `port` among `listeners`
    (`[{port, addr}]`), or None when nothing does. Uncached, unlike
    classify(): a `port` watcher asks again each poll until a dev server
    warming up serves its first page (#997)."""
    entry = next((e for e in listeners if e.get('port') == port), None)
    return probe(port, entry.get('addr', '')) if entry else None


# --- classify ------------------------------------------------------------

def classify(listeners, owner_pids, proc_root='/proc', prober=None,
             timeout=PROBE_TIMEOUT, budget=PROBE_BUDGET):
    """`{port: {'kind', 'owner'}}` for each listener in `listeners`
    (`[{port, addr, inode}]`, already filtered to loopback).

    `owner` is `{'pid', 'comm'}` or None. Never raises. A probe that has not
    finished inside `budget` reports `tcp` for this call and is not cached,
    so the next refresh asks again.
    """
    prober = prober or probe
    entries = [e for e in listeners if e.get('port')]
    owner_map = owners([e.get('inode') for e in entries], owner_pids,
                       proc_root=proc_root)
    out = {}
    to_probe = []
    now = time.monotonic()
    for e in entries:
        port, inode = e['port'], e.get('inode')
        owner = owner_map.get(inode) if inode else None
        public_owner = ({'pid': owner['pid'], 'comm': owner['comm']}
                        if owner else None)
        if owner and owner.get('agent'):
            out[port] = {'kind': KIND_AGENT, 'owner': public_owner}
            continue
        with _lock:
            cached = _kinds.get((port, inode)) if inode else None
        if cached and (cached[1] is None or cached[1] > now):
            out[port] = {'kind': cached[0], 'owner': public_owner}
            continue
        out[port] = {'kind': KIND_TCP, 'owner': public_owner}
        to_probe.append(e)
    if not to_probe:
        return out
    pool = ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(to_probe)),
                              thread_name_prefix='app-probe')
    try:
        futures = {pool.submit(prober, e['port'], e.get('addr', ''), timeout): e
                   for e in to_probe}
        done, _ = wait(futures, timeout=budget)
    finally:
        # Never wait for a straggler: each probe is bounded by its own
        # timeout and finishes on its own thread.
        pool.shutdown(wait=False)
    finished = time.monotonic()
    with _lock:
        if len(_kinds) + len(done) > _CACHE_MAX:
            _kinds.clear()
        for fut in done:
            e = futures[fut]
            try:
                kind = fut.result()
            except Exception:
                kind = KIND_TCP
            out[e['port']]['kind'] = kind
            if e.get('inode'):
                expiry = finished + TCP_RECHECK_AFTER if kind == KIND_TCP else None
                _kinds[(e['port'], e['inode'])] = (kind, expiry)
    return out


def annotate(rows, listeners, owner_pids, **kwargs):
    """Add `kind` and `owner` to each `/api/apps` row in place, and return
    `rows`. A row that is not listening right now (stopped, or a reserved
    port) gets `kind: None, owner: None`; the fields are additive, so a
    client that ignores them sees the list exactly as before."""
    running = [listeners[r['port']] for r in rows
               if r.get('status') == 'running' and r['port'] in listeners]
    try:
        found = classify(running, owner_pids, **kwargs)
    except Exception:
        found = {}
    for r in rows:
        info = found.get(r['port']) if r.get('status') == 'running' else None
        r['kind'] = info['kind'] if info else None
        r['owner'] = info['owner'] if info else None
    return rows
