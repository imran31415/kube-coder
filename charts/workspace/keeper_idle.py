"""Is this workspace idle enough to be put to sleep? (#728)

The always-on keeper proposed in #728 scales `deploy/ws-<user>` to 0 when
nobody is using the workspace, and it needs the workspace itself to answer
that question — the keeper sits outside the pod and can see neither tmux nor
`~/.claude-tasks`. This module is that answer, and `GET /api/keeper/idle`
(handlers/system.py) is its wire format.

It is deliberately the *whole* decision input and none of the policy: the
keeper owns the threshold (`keeper.sleep.idleMinutes`) and owns the scaling.
Everything here is read-only observation.

FAIL SAFE, ALWAYS. Sleeping a busy workspace kills a live agent, a terminal
mid-command and an unsaved editor buffer, so every ambiguity resolves to
"busy":

  * a signal whose source cannot be read at all (`known=False`) blocks sleep
    outright — not "assume quiet because the probe broke";
  * `quiet_since` is clamped to when this process started watching, so a
    freshly booted server can never claim the workspace has been quiet for
    longer than it has been looking;
  * a task whose status is anything other than terminal counts as live, which
    is the same rule `ClaudeTaskManager._reconcile_status` applies.

The signals, and why each one is the right source:

  tasks        `ClaudeTaskManager.list_tasks()` — Builds and sub-agents. A
               `running` row is always live. A `waiting-for-input` row is live
               only when somebody could actually be answering it: an ATTENDED
               Build (the Build tab, source null / `manual`) parked on a
               question is a human's turn, so it blocks sleep. An UNATTENDED
               one (`webhook:`, `cron:`, `board:`, `desktop:`,
               `hypervisor-tool`) does not — see `probe_tasks` for why that
               state is indistinguishable from "finished" there (#804).
  board_runs   `BoardRunsManager.list_runs()` filtered by `boards.runs.is_live`
               — the run's own liveness predicate, which already knows that
               `status == 'running'` outlives the work (#712).
  hypervisor   `HypervisorSession.live_turn_ids()` and cached thread activity
               timestamps (#1027). Any live chat turn blocks sleep outright,
               and the newest thread `updated_at` pins `quiet_since` so active
               chat sessions never get scaled to 0 mid-conversation.
  terminals    Established TCP connections to ttyd (7681) and to the SSH
               sidecar's port. The ssh-server container shares this pod's
               network namespace, so /proc/net/tcp sees its sessions too.
  code_server  Established connections to code-server (8080). An open VS Code
               tab holds a websocket, so this is its heartbeat.
  dashboard    Established connections to the dashboard/API port (6080) from a
               NON-loopback peer, PLUS the wall-clock timestamp of the most
               recent successful non-loopback, non-probe, non-keeper HTTP
               request (#1027). Short REST/polling requests from the mobile app
               or browser close between the keeper's 60s polls, so connection
               counts alone missed them and left `quiet_since` pinned to boot
               time. In-pod callers (loopback), kubelet probes (`/livez`,
               `/health*`), Prometheus scrapes (`/metrics/prometheus`), the
               keeper's own polls (`/api/keeper/*`, `X-Keeper-Secret`), and
               `>= 400` error responses are excluded so automated traffic never
               keeps an idle workspace awake.

Connection counting reads /proc/net/tcp{,6} directly rather than shelling out
to `ss`: the keeper polls this endpoint every 60s for the life of the
workspace, and two file reads beat a subprocess every minute.
"""

import ipaddress
import os
import threading
import time

import task_status

#: Ports observed for the connection-backed signals. All four listeners live in
#: this pod (ttyd and code-server in the `ide` container, sshd in the
#: `ssh-server` sidecar, the dashboard in server.py itself), and a pod shares
#: one network namespace, so one /proc read sees all of them.
TTYD_PORT = int(os.environ.get('KC_TTYD_PORT', '7681'))
CODE_SERVER_PORT = int(os.environ.get('KC_CODE_SERVER_PORT', '8080'))
DASHBOARD_PORT = int(os.environ.get('KC_DASHBOARD_PORT', '6080'))
SSH_PORT = int(os.environ.get('KC_SSH_PORT', '22'))

#: The keeper's default threshold, matching `keeper.sleep.idleMinutes`. The
#: request may override it; the endpoint reports the value it used either way.
DEFAULT_IDLE_MINUTES = int(os.environ.get('KC_KEEPER_IDLE_MINUTES', '720'))

#: A task in either of these is still somebody's work in progress. Same pair
#: `_reconcile_status` treats as not-yet-finished (server.py). `running` is
#: unambiguous; `waiting-for-input` is qualified by the source — see
#: `WAITING_STATUS` and `probe_tasks`.
LIVE_TASK_STATUSES = task_status.LIVE_STATUSES

#: The ambiguous one. It means "this task's screen has not moved for
#: IDLE_WAITING_SECONDS", which is both "parked on a question" and "finished,
#: with its interactive CLI still sitting at the prompt".
WAITING_STATUS = task_status.WAITING

#: /proc/net/tcp state column for ESTABLISHED.
_TCP_ESTABLISHED = '01'

#: When this process started watching. `quiet_since` never predates it.
WATCHING_SINCE = time.time()

#: Exact normalized paths that are automated cluster probes/scrapes rather than
#: human activity on the dashboard port (#1027).
_NON_ACTIVITY_EXACT = frozenset((
    '/livez',
    '/health',
    '/healthz',
    '/metrics/prometheus',
))

#: Normalized path prefixes excluded from user HTTP activity (#1027).
_NON_ACTIVITY_PREFIXES = (
    '/health/',
    '/api/keeper/',
)

_HTTP_ACTIVITY_LOCK = threading.Lock()
_LAST_HTTP_ACTIVITY = None


def _normalize_activity_path(raw_path):
    """Strip query string and ingress `/bearer-api`/`/oauth`/`/browser` prefixes."""
    path = (raw_path or '').split('?', 1)[0]
    for prefix in ('/bearer-api', '/oauth', '/browser'):
        if path == prefix:
            path = '/'
            break
        if path.startswith(prefix + '/'):
            path = path[len(prefix):]
            break
    if not path.startswith('/'):
        path = '/' + path
    return path


def _is_loopback_peer(peer):
    """True when `peer` is loopback (including ::ffff:127.0.0.1) or invalid."""
    if not peer:
        return True
    try:
        ip = ipaddress.ip_address(str(peer).strip())
    except ValueError:
        return True
    mapped = getattr(ip, 'ipv4_mapped', None)
    return (mapped or ip).is_loopback


def _has_keeper_secret(headers):
    if not headers:
        return False
    if hasattr(headers, 'get'):
        val = headers.get('X-Keeper-Secret') or headers.get('x-keeper-secret')
        if val:
            return True
    if hasattr(headers, 'items'):
        for key, val in headers.items():
            if str(key).lower() == 'x-keeper-secret' and val:
                return True
    return False


def is_user_http_request(peer, path, status, headers=None):
    """True when an HTTP response on :6080 represents real user activity (#1027).

    Excludes loopback callers, kubelet probes, Prometheus scrapes, keeper
    polls, and error responses (>= 400) so unauthenticated scanners and cluster
    health checks cannot pin an idle workspace awake.
    """
    if isinstance(status, bool) or not isinstance(status, int):
        return False
    if status < 100 or status >= 400:
        return False
    if _is_loopback_peer(peer):
        return False
    if _has_keeper_secret(headers):
        return False
    norm = _normalize_activity_path(path)
    if norm in _NON_ACTIVITY_EXACT:
        return False
    if any(norm.startswith(p) for p in _NON_ACTIVITY_PREFIXES):
        return False
    return True


def record_http_activity(peer, path, status, headers=None, *, now=None):
    """Stamp `_LAST_HTTP_ACTIVITY` when this response is real user traffic."""
    global _LAST_HTTP_ACTIVITY
    if not is_user_http_request(peer, path, status, headers=headers):
        return False
    ts = time.time() if now is None else float(now)
    with _HTTP_ACTIVITY_LOCK:
        if _LAST_HTTP_ACTIVITY is None or ts > _LAST_HTTP_ACTIVITY:
            _LAST_HTTP_ACTIVITY = ts
    return True


def last_http_activity():
    """Wall-clock timestamp of the newest user HTTP response, or None."""
    with _HTTP_ACTIVITY_LOCK:
        return _LAST_HTTP_ACTIVITY


def reset_http_activity():
    """Clear recorded HTTP activity (for tests)."""
    global _LAST_HTTP_ACTIVITY
    with _HTTP_ACTIVITY_LOCK:
        _LAST_HTTP_ACTIVITY = None


def signal(busy, *, since=None, detail=''):
    """One observation: is this source busy, and when did it last see anything?

    `since` is a wall-clock timestamp of the most recent activity the source
    can attest to, or None when it has no clock (a connection count knows
    "nobody is connected now" but not when the last one left).
    """
    return {'busy': bool(busy), 'known': True, 'since': since,
            'detail': detail}


def unknown(detail):
    """A source that could not be read. Blocks sleep — see the module docstring."""
    return {'busy': True, 'known': False, 'since': None, 'detail': detail}


# --- connection counting -----------------------------------------------------

def _parse_hex_addr(raw):
    """`/proc/net/tcp` hex address → (ip, port), or None if unparseable.

    The kernel prints the address in host byte order as one hex blob, and for
    IPv6 as four little-endian 32-bit words — so the bytes of each 4-byte group
    have to be reversed before they mean anything. A v4-mapped v6 address is
    unwrapped so `::ffff:127.0.0.1` reads as the loopback it is.
    """
    try:
        host, _, port = raw.rpartition(':')
        port = int(port, 16)
        packed = b''.join(bytes.fromhex(host[i:i + 8])[::-1]
                          for i in range(0, len(host), 8))
        ip = ipaddress.ip_address(packed)
    except ValueError:
        return None
    mapped = getattr(ip, 'ipv4_mapped', None)
    return (mapped or ip), port


def established(port, *, exclude_loopback=False, exclude_peers=(),
                proc_files=None):
    """ESTABLISHED connections to `port` in this pod, or None if /proc is unreadable.

    None rather than 0 on failure, so a broken read becomes an `unknown`
    signal instead of a silent "nobody is here".

    `exclude_peers` drops connections from those remote addresses. The caller
    that needs it is the poll itself: the keeper is a separate pod, so ITS
    request arrives non-loopback and would otherwise count as a dashboard
    client — every 60s, for ever, keeping the workspace awake on the strength
    of the question "may I put you to sleep?". Excluding the peer being served
    is what stops the signal observing its own observer.
    """
    paths = proc_files or ('/proc/net/tcp', '/proc/net/tcp6')
    skip = set()
    for peer in exclude_peers or ():
        try:
            skip.add(ipaddress.ip_address(peer))
        except ValueError:
            continue
    found = 0
    read_any = False
    for path in paths:
        try:
            with open(path, 'r') as fh:
                lines = fh.read().splitlines()
        except OSError:
            continue
        read_any = True
        for line in lines[1:]:
            fields = line.split()
            if len(fields) < 4 or fields[3] != _TCP_ESTABLISHED:
                continue
            local = _parse_hex_addr(fields[1])
            remote = _parse_hex_addr(fields[2])
            if not local or not remote or local[1] != port:
                continue
            if exclude_loopback and remote[0].is_loopback:
                continue
            if remote[0] in skip:
                continue
            found += 1
    return found if read_any else None


def probe_connections(ports, *, exclude_loopback=False, exclude_peers=(),
                      label='connections', proc_files=None,
                      last_activity=None):
    """A signal from the live connection count on `ports`, plus optional `since`."""
    total = 0
    for port in ports:
        count = established(port, exclude_loopback=exclude_loopback,
                            exclude_peers=exclude_peers,
                            proc_files=proc_files)
        if count is None:
            return unknown('/proc/net/tcp unreadable')
        total += count
    since = (last_activity
             if (not isinstance(last_activity, bool)
                 and isinstance(last_activity, (int, float)))
             else None)
    plural = '' if total == 1 else 's'
    return signal(total > 0, since=since, detail=f'{total} {label}{plural}')


# --- task and board-run probes ----------------------------------------------

def probe_tasks(list_tasks, is_unattended=None):
    """Live Builds, plus the newest activity timestamp across ALL of them.

    Finished tasks still pin `quiet_since`: a Build that completed 30 seconds
    ago means the user was here 30 seconds ago, and they are very likely about
    to read its output.

    `waiting-for-input` is not the signal it looks like (#804). Builds run the
    *interactive* CLI, and nothing closes that session when the work is done —
    the agent answers, its screen goes still, and `_reconcile_status` calls it
    `waiting-for-input` 90s later. The row only becomes `completed` once its
    tmux session is gone, which for a Build means somebody deleted it. So
    "waiting" is the terminal state of every finished Build as much as it is
    the state of one parked on a question, and counting it live meant a single
    cron or webhook Build kept the workspace awake for ever — defeating the
    wake-on-webhook flow #728 exists for (#762 saw rows stuck like that for
    23.8 hours).

    `is_unattended` is the discriminator, injected the way `is_live` is for
    board runs: `ClaudeTaskManager._is_unattended_source`. For an unattended
    source (`webhook:`, `cron:`, `board:`, `desktop:`, `hypervisor-tool`)
    there is no human in front of that terminal to answer anything, so a
    waiting row there is finished work and reads as quiet — the same call
    `BoardRunsManager` already makes ("an interactive Build keeps its REPL
    alive after finishing the work, so quiescence IS its done signal"). For
    anything else — the Build tab's own Builds, source null / `manual`, and
    any source this server does not recognise — waiting still blocks sleep,
    because sleeping is scale-to-0 and would kill a session a person was
    about to type into.

    Fail safe in both directions: no predicate at all, an unreadable `source`,
    or a predicate that raises all leave the row counted as live.
    """
    try:
        rows = list(list_tasks() or ())
    except Exception as exc:                                    # noqa: BLE001
        return unknown(f'task listing failed: {exc.__class__.__name__}')
    live = []
    finished_unattended = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        status = row.get('status')
        if status not in LIVE_TASK_STATUSES:
            continue
        if status == WAITING_STATUS and is_unattended is not None:
            try:
                quiet = bool(is_unattended(row.get('source')))
            except Exception:                                   # noqa: BLE001
                return unknown('task source check failed')
            if quiet:
                finished_unattended += 1
                continue
        live.append(row)
    stamps = [_newest(r, 'last_activity_at', 'finished_at', 'created_at')
              for r in rows if isinstance(r, dict)]
    stamps = [s for s in stamps if s is not None]
    plural = '' if len(live) == 1 else 's'
    detail = f'{len(live)} live task{plural} of {len(rows)}'
    if finished_unattended:
        # Say what was discounted, so "why didn't it sleep?" — and its
        # opposite, "why DID it?" — stay answerable from the endpoint alone.
        detail += f' ({finished_unattended} finished unattended)'
    return signal(bool(live), since=max(stamps) if stamps else None,
                  detail=detail)


def probe_board_runs(list_runs, is_live):
    """Board runs actually working something right now (`boards.runs.is_live`).

    `None` for either callable means the `boards` package did not import (see
    `_BOARDS_AVAILABLE` in server.py). That is a KNOWN quiet, not an unknown:
    a workspace with no board subsystem has no board runs to wait for, and
    treating it as unreadable would make such a workspace un-sleepable for
    ever.
    """
    if list_runs is None or is_live is None:
        return signal(False, detail='board subsystem unavailable')
    try:
        rows = list(list_runs() or ())
    except Exception as exc:                                    # noqa: BLE001
        return unknown(f'run listing failed: {exc.__class__.__name__}')
    live, stamps = [], []
    for row in rows:
        if not isinstance(row, dict):
            continue
        stamp = _newest(row, 'updated_at', 'finished_at', 'started_at',
                        'created_at')
        if stamp is not None:
            stamps.append(stamp)
        try:
            if is_live(row):
                live.append(row)
        except Exception:                                       # noqa: BLE001
            return unknown('run liveness check failed')
    plural = '' if len(live) == 1 else 's'
    return signal(bool(live), since=max(stamps) if stamps else None,
                  detail=f'{len(live)} live run{plural} of {len(rows)}')


def probe_hypervisor(live_turns, activity=None):
    """Live Hypervisor chat turns and newest thread activity (#1027).

    A turn currently running in `_RUNNING` blocks sleep immediately, regardless
    of `idle_minutes`. When no turn is running, the newest thread activity
    timestamp (`updated_at` / `created_at` / `deleted_at`) pins `quiet_since`
    so a recent conversation keeps the workspace awake for the full threshold.

    `None` for both callables means the hypervisor module did not import (same
    known-quiet convention as `probe_board_runs(None, None)`). Any exception
    from either probe fails safe as `unknown`.
    """
    if live_turns is None and activity is None:
        return signal(False, detail='hypervisor unavailable')
    if live_turns is None:
        return unknown('hypervisor live-turn probe missing')
    try:
        live = list(live_turns() or ())
    except Exception as exc:                                    # noqa: BLE001
        return unknown(f'hypervisor live-turn check failed: {exc.__class__.__name__}')
    thread_count = None
    latest_at = None
    if activity is not None:
        try:
            summary = activity()
        except Exception as exc:                                # noqa: BLE001
            return unknown(f'hypervisor activity scan failed: {exc.__class__.__name__}')
        if isinstance(summary, dict):
            raw_count = summary.get('threads')
            if not isinstance(raw_count, bool) and isinstance(raw_count, int):
                thread_count = raw_count
            raw_ts = summary.get('latest_at')
            if not isinstance(raw_ts, bool) and isinstance(raw_ts, (int, float)):
                latest_at = raw_ts
        elif isinstance(summary, (list, tuple)):
            thread_count = len(summary)
            stamps = [_newest(r, 'updated_at', 'created_at', 'deleted_at')
                      for r in summary if isinstance(r, dict)]
            stamps = [s for s in stamps if s is not None]
            latest_at = max(stamps) if stamps else None
    plural = '' if len(live) == 1 else 's'
    detail = f'{len(live)} live chat turn{plural}'
    if thread_count is not None:
        t_plural = '' if thread_count == 1 else 's'
        detail += f' across {thread_count} thread{t_plural}'
    return signal(bool(live), since=latest_at, detail=detail)


def _newest(row, *keys):
    """The largest numeric timestamp among `keys`, or None when there is none."""
    best = None
    for key in keys:
        value = row.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if best is None or value > best:
            best = value
    return best


# --- assembling the answer ---------------------------------------------------

def snapshot(*, list_tasks, list_runs, is_live, is_unattended=None,
             live_hypervisor_turns=None, hypervisor_activity=None,
             http_activity=None, exclude_peers=(), proc_files=None):
    """Every signal, read once. Order is the order the reason quotes them in.

    `exclude_peers` should carry the address of whoever is asking — see
    `established`. It applies to the dashboard signal only: a caller reaching
    ttyd or code-server is a human session by definition, whereas a caller
    reaching the API might be the keeper itself.

    `is_unattended` is the task-source predicate `probe_tasks` needs; omitting
    it keeps every `waiting-for-input` row live, which is the conservative
    reading.
    """
    return {
        'tasks': probe_tasks(list_tasks, is_unattended),
        'board_runs': probe_board_runs(list_runs, is_live),
        'hypervisor': probe_hypervisor(live_hypervisor_turns,
                                       hypervisor_activity),
        'terminals': probe_connections(
            (TTYD_PORT, SSH_PORT), label='terminal session',
            proc_files=proc_files),
        'code_server': probe_connections(
            (CODE_SERVER_PORT,), label='editor connection',
            proc_files=proc_files),
        # Loopback excluded: the pod's own probes and MCP servers talk to 6080
        # constantly and would otherwise pin the workspace awake for ever.
        'dashboard': probe_connections(
            (DASHBOARD_PORT,), exclude_loopback=True,
            exclude_peers=exclude_peers, label='dashboard client',
            proc_files=proc_files, last_activity=http_activity),
    }


def decide(signals, *, idle_minutes=None, now=None, watching_since=None):
    """Turn signals into `{idle, idle_for_s, quiet_since, reason, ...}`.

    Idle means every signal is quiet AND has been for `idle_minutes`. The two
    halves are reported separately (`busy` vs `idle_for_s`) so the keeper can
    log *why* it is not sleeping a workspace without re-deriving it.
    """
    now = time.time() if now is None else now
    minutes = DEFAULT_IDLE_MINUTES if idle_minutes is None else idle_minutes
    threshold = max(0.0, float(minutes) * 60.0)
    watching_since = WATCHING_SINCE if watching_since is None else watching_since

    blocked = [name for name, sig in signals.items() if sig.get('busy')]
    # Never claim a longer quiet stretch than this process has been watching,
    # and never let a clock-skewed future timestamp read as "quiet for -20s".
    stamps = [sig['since'] for sig in signals.values()
              if isinstance(sig.get('since'), (int, float))]
    quiet_since = min(now, max([watching_since] + stamps))
    idle_for = max(0.0, now - quiet_since)

    if blocked:
        first = blocked[0]
        detail = signals[first].get('detail') or first
        reason = f'busy: {detail}' + (f' (+{len(blocked) - 1} more)'
                                      if len(blocked) > 1 else '')
    elif idle_for < threshold:
        reason = (f'quiet for {int(idle_for)}s, needs '
                  f'{int(threshold)}s')
    else:
        reason = f'quiet for {int(idle_for)}s'

    return {
        'idle': not blocked and idle_for >= threshold,
        'idle_for_s': round(idle_for, 1),
        'quiet_since': round(quiet_since, 3),
        'idle_threshold_s': int(threshold),
        'idle_minutes': minutes,
        'busy_signals': blocked,
        'reason': reason,
        'signals': signals,
        'now': round(now, 3),
        'watching_since': round(watching_since, 3),
    }


def report(*, list_tasks, list_runs, is_live, is_unattended=None,
           live_hypervisor_turns=None, hypervisor_activity=None,
           http_activity=None, idle_minutes=None, now=None,
           exclude_peers=(), proc_files=None):
    """`snapshot` + `decide` — what the endpoint serialises."""
    return decide(
        snapshot(list_tasks=list_tasks, list_runs=list_runs, is_live=is_live,
                 is_unattended=is_unattended,
                 live_hypervisor_turns=live_hypervisor_turns,
                 hypervisor_activity=hypervisor_activity,
                 http_activity=http_activity,
                 exclude_peers=exclude_peers,
                 proc_files=proc_files),
        idle_minutes=idle_minutes, now=now)


def parse_idle_minutes(raw, default=None):
    """`?idle_minutes=` → a number, or `default` when absent or nonsense.

    A malformed override falls back to the configured default instead of
    erroring: the keeper asking a bad question must not make the workspace
    un-sleepable, nor sleepable on a value nobody set.
    """
    if raw in (None, ''):
        return DEFAULT_IDLE_MINUTES if default is None else default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_IDLE_MINUTES if default is None else default
    if value < 0 or value != value or value in (float('inf'), float('-inf')):
        return DEFAULT_IDLE_MINUTES if default is None else default
    return int(value) if value == int(value) else value
