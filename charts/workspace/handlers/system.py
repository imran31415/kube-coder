"""Workspace status surface: liveness, health, metrics, identity, VNC (#100).

The first domain lifted out of server.py's BrowserHandler. It was picked
because its fifteen GET routes are one *contiguous* run of elif branches in
do_GET — nothing had to move across anything else for the table below to
reproduce the old order exactly.

Two things about these routes are easy to lose and are therefore spelled out
in the table rather than left to a reader's memory of the chain:

  * Most of them match the RAW request path. `/livez`, `/health*`, `/metrics`
    and `/vnc*` have always been compared against `self.path`, so `/oauth/livez`
    and `/livez?probe=1` do not reach them — they fall through to the SPA
    history check, which 404s them because those prefixes are in
    `NON_SPA_PREFIXES`. Only `/metrics/prometheus`, `/api/github/*` and
    `/api/workspace/version` match the normalized path, because the dashboard
    SPA prefixes its own calls with `/oauth`.
  * `/vnc/` exactly is the viewer page; `/vnc/<anything>` is the noVNC proxy.

The handler methods are mixed into BrowserHandler, so they keep using the same
`self.send_json` / `self.check_claude_auth` helpers they always did; the move
is a pure relocation. Managers that still live in server.py are reached
through `handlers.server` — see handlers/__init__.py for why that injection
exists instead of an `import server`.
"""
from observability_logging import legacy_log

import html
import json
import os
import re
import secrets
import sys
import time
import urllib.parse

import handlers
import keeper_idle
try:
    import spend_attribution as _spend_attribution
except ImportError:
    _spend_attribution = None
try:
    import spend_caps as _spend_caps
except ImportError:
    _spend_caps = None
from handlers.routing import RouteTable

#: The header the keeper proves itself with on GET /api/keeper/idle (#728
#: step 5). Its own name, never `Authorization: Bearer`, so the keeper's shared
#: secret can never be mistaken for — or accepted as — a workspace API token.
KEEPER_SECRET_HEADER = 'X-Keeper-Secret'


def service_enabled(env_name):
    """True unless the optional service's flag (CODE_SERVER_ENABLED,
    BROWSER_ENABLED) is set to something other than 'true'. The chart sets the
    flag from its values, and start.sh turns it off when the binary is missing
    from the image (#1038). Unset counts as on, so test and legacy setups are
    unchanged. Same rule /api/mode applies in handlers/workspace.py."""
    return os.environ.get(env_name, 'true').lower() == 'true'


def _keeper_secret_ok(headers):
    """True when `headers` carry the keeper's shared secret (#728 step 5).

    Since step 4a the keeper holds only the SHA-256 of the workspace's API
    token, which cannot authenticate anything, so it proves itself on the idle
    poll with the secret it already shares with this pod for its control
    port (`KEEPER_CONTROL_SECRET`, from Secret `keeper-<user>-control`).

    Accepted on that one route only, and deliberately NOT inside
    `check_claude_auth`: that helper gates the whole API, so teaching it this
    secret would turn "may ask whether you are busy" into "may create tasks".
    An unset or empty secret refuses everything — a missing Secret must close
    this door, never open it. Compared as bytes, so a header that is not ASCII
    is a mismatch rather than a TypeError from `compare_digest`.
    """
    expected = (os.environ.get('KEEPER_CONTROL_SECRET') or '').strip()
    provided = (headers.get(KEEPER_SECRET_HEADER) or '').strip()
    if not expected or not provided:
        return False
    return secrets.compare_digest(provided.encode('utf-8'),
                                  expected.encode('utf-8'))


class SystemRoutes:
    """BrowserHandler methods backing `ROUTES`."""

    def send_response_only(self, code, message=None):
        """Record real user HTTP activity for keeper idle detection (#1027)."""
        super().send_response_only(code, message)
        client = getattr(self, 'client_address', None)
        peer = client[0] if client else ''
        keeper_idle.record_http_activity(
            peer, getattr(self, 'path', ''), code,
            headers=getattr(self, 'headers', None))

    def send_livez(self):
        """Liveness probe — proves the HTTP server thread is alive and can
        answer, nothing more. Deliberately does ZERO blocking work: no socket
        connects to sub-services (see send_health_check), no auth, no disk, no
        JSON. On a 2-CPU pod a busy assistant task + many tmux-streaming
        handler threads can starve the GIL enough that a heavier handler can't
        finish inside the 10s liveness timeout for 3 straight probes (~90s),
        and the kubelet then SIGTERMs the container — killing the user's live
        tmux + tasks. A handler this cheap needs the GIL for only microseconds,
        so it returns even under heavy contention. Sub-service status belongs
        to /health (readiness) and the /health/* detail endpoints."""
        self.send_response(200)
        self.send_header('Content-type', 'text/plain')
        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
        self.end_headers()
        self.wfile.write(b'ok')

    def send_health_check(self):
        """Overall health check endpoint - always returns 200 to avoid blocking"""
        terminal_status = self.check_service_health('localhost', 7681)
        # A service that is off — by Helm value, or because start.sh found its
        # binary missing in the lean `core` image (#1038) — is 'disabled', not
        # 'down', and does not make the workspace 'degraded'.
        vscode_on = service_enabled('CODE_SERVER_ENABLED')
        browser_on = service_enabled('BROWSER_ENABLED')
        vscode_status = vscode_on and self.check_service_health('localhost', 8080)
        browser_status = browser_on and self.check_service_health('localhost', 6081)

        def state(on, up):
            return ('up' if up else 'down') if on else 'disabled'

        services = {
            'vscode': {'status': state(vscode_on, vscode_status), 'port': 8080},
            'terminal': {'status': state(True, terminal_status), 'port': 7681},
            'browser': {'status': state(browser_on, browser_status), 'port': 6081},
        }
        if handlers.server.T3_ENABLED and not handlers.server.READONLY_MODE:
            t3_status = self.check_service_health('localhost', handlers.server.T3_PORT)
            services['t3'] = {
                'status': 'up' if t3_status else 'down',
                'port': handlers.server.T3_PORT,
            }
        health_data = {
            'status': ('healthy' if terminal_status and (browser_status or not browser_on)
                       else 'degraded'),
            'services': services,
            'timestamp': time.time()
        }
        
        # Always return 200 to avoid blocking the service
        self.send_response(200)
        self.send_header('Content-type', 'application/json')
        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
        self.end_headers()
        self.wfile.write(json.dumps(health_data).encode())

    def send_vscode_health(self):
        """VS Code health check - always returns 200"""
        status = self.check_service_health('localhost', 8080)
        response = {'service': 'vscode', 'status': 'up' if status else 'down', 'port': 8080}
        
        self.send_response(200)
        self.send_header('Content-type', 'application/json')
        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
        self.end_headers()
        self.wfile.write(json.dumps(response).encode())

    def send_t3_health(self):
        """T3 Code health check - always returns 200"""
        port = handlers.server.T3_PORT
        enabled = handlers.server.T3_ENABLED and not handlers.server.READONLY_MODE
        status = self.check_service_health('localhost', port) if enabled else False
        response = {
            'service': 't3',
            'enabled': enabled,
            'status': 'up' if status else ('disabled' if not enabled else 'down'),
            'port': port,
        }
        self.send_response(200)
        self.send_header('Content-type', 'application/json')
        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
        self.end_headers()
        self.wfile.write(json.dumps(response).encode())

    def send_terminal_health(self):
        """Terminal health check - always returns 200"""
        status = self.check_service_health('localhost', 7681)
        response = {'service': 'terminal', 'status': 'up' if status else 'down', 'port': 7681}
        
        self.send_response(200)
        self.send_header('Content-type', 'application/json')
        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
        self.end_headers()
        self.wfile.write(json.dumps(response).encode())

    def send_browser_health(self):
        """Browser/VNC health check - always returns 200"""
        vnc_status = self.check_service_health('localhost', 5900)  # x11vnc
        websockify_status = self.check_service_health('localhost', 6081)  # websockify
        
        status = vnc_status and websockify_status
        response = {
            'service': 'browser',
            'status': 'up' if status else 'down',
            'components': {
                'vnc': 'up' if vnc_status else 'down',
                'websockify': 'up' if websockify_status else 'down'
            }
        }
        
        self.send_response(200)
        self.send_header('Content-type', 'application/json')
        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
        self.end_headers()
        self.wfile.write(json.dumps(response).encode())

    def check_service_health(self, host, port):
        """Check if a service is listening on the given port"""
        import socket
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(2)
                result = s.connect_ex((host, port))
                return result == 0
        except Exception:
            return False

    def send_metrics(self):
        """Send system metrics (CPU, memory, disk) as JSON.
        Auth-gated to avoid double-duty as an unauthenticated workload
        side-channel — public-demo callers get through via AUTH_MODE=none."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        metrics = handlers.server.MetricsCollector.get_all_metrics()

        self.send_response(200)
        self.send_header('Content-type', 'application/json')
        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
        self.end_headers()
        self.wfile.write(json.dumps(metrics).encode())

    def send_prometheus_metrics(self):
        """GET /metrics/prometheus — the platform's own metrics in Prometheus
        text exposition format (#105).

        A SEPARATE PATH from the JSON /metrics above, on purpose. That endpoint
        is what the dashboard SPA's Metrics page reads; content-negotiating the
        two off one URL would put the Metrics page one `Accept`-header change
        away from rendering nothing, and would need a correct `Vary: Accept`
        to survive the ingress and oauth2-proxy in front of this server. A
        scraper's `metrics_path` is a one-line config field, so the separate
        path costs nothing and cannot break the SPA. See
        PrometheusMetricsCollector for what is exposed and why.

        Same auth gate as the JSON endpoint — it reports the same underlying
        facts, so anything that could read it there can read it here. A
        Prometheus scrape does NOT come here: it uses the metrics-only listener
        (metrics_listener.py, KC_METRICS_PORT) with the per-workspace scrape
        token, so the NetworkPolicy never has to open 6080 to the monitoring
        namespace (#869).
        """
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if not handlers.server._PROMETHEUS_AVAILABLE:
            self.send_json({'error': 'prometheus exposition unavailable'}, 503)
            return
        try:
            body = handlers.server.PrometheusMetricsCollector.scrape().encode('utf-8')
        except Exception as e:
            # render() already isolates each section, so reaching here means the
            # document itself could not be built — serve nothing rather than a
            # half-formed exposition Prometheus would reject wholesale anyway.
            legacy_log('workspace', f'[prom-metrics] render failed: {type(e).__name__}: {e}',
                  file=sys.stderr)
            self.send_json({'error': 'metrics unavailable'}, 500)
            return
        self.send_response(200)
        self.send_header('Content-type', handlers.server.prom.CONTENT_TYPE)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
        self.end_headers()
        self.wfile.write(body)

    def send_spend(self, query):
        """GET /api/spend — attributed agent spend by project, task/thread,
        assistant, and day (#573, Phase 3)."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        qs = query if isinstance(query, dict) else urllib.parse.parse_qs(query or '', keep_blank_values=False)
        days = None
        if 'days' in qs:
            try:
                days = int(qs['days'][0])
                if days <= 0:
                    raise ValueError('days must be positive')
            except (ValueError, IndexError):
                self.send_json({'error': 'days must be a positive integer'}, 400)
                return
        item_limit = 50
        if 'limit' in qs:
            try:
                item_limit = int(qs['limit'][0])
                if item_limit <= 0:
                    raise ValueError('limit must be positive')
            except (ValueError, IndexError):
                self.send_json({'error': 'limit must be a positive integer'}, 400)
                return
        project_id = (qs.get('project_id') or [''])[0].strip() or None
        assistant = (qs.get('assistant') or [''])[0].strip() or None
        if _spend_attribution is None:
            self.send_json({'error': 'Spend attribution unavailable'}, 503)
            return
        try:
            payload = _spend_attribution.collect_for_server(
                handlers.server,
                days=days,
                project_id=project_id,
                assistant=assistant,
                item_limit=item_limit,
            )
        except Exception as e:
            self.send_json({'error': f'Failed to compute spend attribution: {e}'}, 500)
            return
        if _spend_caps is not None:
            try:
                caps_info = _spend_caps.get_caps_payload_for_server(handlers.server)
                payload['caps'] = caps_info['status']
            except Exception as e:
                payload['caps_error'] = str(e)
        self.send_json(payload, 200)

    def send_spend_caps(self):
        """GET /api/spend/caps — workspace and per-project spend cap config + status (#573, Phase 4)."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if _spend_caps is None:
            self.send_json({'error': 'Spend caps unavailable'}, 503)
            return
        try:
            payload = _spend_caps.get_caps_payload_for_server(handlers.server)
        except Exception as e:
            self.send_json({'error': f'Failed to read spend caps: {e}'}, 500)
            return
        self.send_json(payload, 200)

    def handle_put_spend_caps(self):
        """PUT /api/spend/caps — validate and persist workspace + per-project spend caps (#573, Phase 4)."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if _spend_caps is None:
            self.send_json({'error': 'Spend caps unavailable'}, 503)
            return
        try:
            data = self.read_json_body()
        except (json.JSONDecodeError, ValueError):
            self.send_json({'error': 'Invalid JSON body'}, 400)
            return
        try:
            _spend_caps.save_caps_config(data)
            payload = _spend_caps.get_caps_payload_for_server(handlers.server)
        except ValueError as e:
            self.send_json({'error': str(e)}, 400)
            return
        except Exception as e:
            self.send_json({'error': f'Failed to save spend caps: {e}'}, 500)
            return
        payload['ok'] = True
        self.send_json(payload, 200)

    def send_spend_cap_receipts(self, query):
        """GET /api/spend/caps/receipts — recent soft/hard spend cap decision receipts (#573, Phase 4)."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if _spend_caps is None:
            self.send_json({'error': 'Spend caps unavailable'}, 503)
            return
        qs = query if isinstance(query, dict) else urllib.parse.parse_qs(query or '', keep_blank_values=False)
        limit = 50
        if 'limit' in qs:
            try:
                limit = int(qs['limit'][0])
                if limit <= 0:
                    raise ValueError('limit must be positive')
            except (ValueError, IndexError):
                self.send_json({'error': 'limit must be a positive integer'}, 400)
                return
        self.send_json({'receipts': _spend_caps.list_receipts(limit=limit)}, 200)

    def send_keeper_idle(self, query):
        """GET /api/keeper/idle — may this workspace be put to sleep? (#728)

        The workspace-side half of the always-on keeper's sleep decision. The
        keeper runs outside the pod and can see neither tmux nor
        `~/.claude-tasks`, so it polls this endpoint; `keeper_idle` holds the
        observation and the fail-safe rules, and this method is only the wire.

        `?idle_minutes=` lets the keeper state the threshold it was configured
        with (`keeper.sleep.idleMinutes`) instead of the two having to be kept
        in step; the response echoes whichever value was used. The facts
        (`busy_signals`, `idle_for_s`) are reported alongside the verdict so a
        keeper that disagrees — or an operator asking why a workspace never
        sleeps — does not have to re-derive them.

        Strictly auth-gated (allow_none_mode=False): it reports whether a human
        is currently at the keyboard, and answering that unauthenticated on a
        public demo would be an activity side-channel. It is also the SLEEP
        decision's input. Two credentials open it: the keeper's shared secret
        in `X-Keeper-Secret` (step 5 — see `_keeper_secret_ok`), and anything
        `check_claude_auth` accepts, so a person holding the API token can
        still ask the same question the keeper does.
        """
        if not (_keeper_secret_ok(self.headers)
                or self.check_claude_auth(allow_none_mode=False)):
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        srv = handlers.server
        runs = getattr(srv, 'BoardRunsManager', None)
        hv = getattr(srv, 'HypervisorSession', None)
        report = keeper_idle.report(
            list_tasks=srv.ClaudeTaskManager.list_tasks,
            list_runs=(runs.list_runs if runs and srv._BOARDS_AVAILABLE
                       else None),
            is_live=(srv.boards.runs.is_live if srv._BOARDS_AVAILABLE
                     else None),
            # Which `waiting-for-input` Builds are finished rather than
            # parked on somebody's question (#804) — see `probe_tasks`.
            is_unattended=srv.ClaudeTaskManager._is_unattended_source,
            live_hypervisor_turns=(hv.live_turn_ids if hv is not None
                                   else None),
            hypervisor_activity=(hv.activity_summary if hv is not None
                                 else None),
            http_activity=keeper_idle.last_http_activity(),
            idle_minutes=keeper_idle.parse_idle_minutes(
                (query.get('idle_minutes') or [None])[0]),
            # Don't count the caller as a user of the thing it is asking
            # about — see `keeper_idle.established`.
            exclude_peers=(self.client_address[0],))
        self.send_json(report, 200)

    def send_github_status(self):
        """Send combined GitHub status as JSON.
        Strictly auth-gated (allow_none_mode=False) — the response leaks
        the SSH public-key fingerprint, gh CLI username, and git
        name/email, none of which should ever surface on a public demo."""
        if not self.check_claude_auth(allow_none_mode=False):
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        status = handlers.server.GitHubManager.get_full_status()

        self.send_response(200)
        self.send_header('Content-type', 'application/json')
        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
        self.end_headers()
        self.wfile.write(json.dumps(status).encode())

    def send_git_config(self):
        """Send git config as JSON. Strictly auth-gated (allow_none_mode=False)
        — exposes the operator's git name + email."""
        if not self.check_claude_auth(allow_none_mode=False):
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        config = handlers.server.GitHubManager.get_git_config()

        self.send_response(200)
        self.send_header('Content-type', 'application/json')
        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
        self.end_headers()
        self.wfile.write(json.dumps(config).encode())

    def send_workspace_version(self):
        """Current vs latest workspace version, brokered from the controller.
        Auth-gated (exposes the workspace's image version). Returns
        {available:false} cleanly when self-serve updates aren't wired, so the
        SPA can simply hide the section instead of erroring."""
        if not self.check_claude_auth(allow_none_mode=False):
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if not handlers.server.UpdateManager.enabled():
            self.send_json({'available': False,
                            'reason': 'self-serve updates not configured'})
            return
        status, payload = handlers.server.UpdateManager.get_version()
        if status == 200:
            self.send_json({'available': True, **payload})
        else:
            self.send_json({'available': True, 'error': payload.get('error', 'controller error')},
                           status if status >= 400 else 502)

    def send_vnc_viewer(self):
        # Defense-in-depth: oauth2-proxy should already have rejected an
        # unauth'd visitor, but if this handler is ever reached directly
        # (e.g. a misconfigured ingress) refuse rather than render the
        # iframe URL anyway. The deeper /vnc/<path> proxy IS authed; this
        # wrapper page used to slip through.
        if not self.check_claude_auth():
            self.send_response(401)
            self.send_header('Content-Type', 'text/plain')
            self.end_headers()
            self.wfile.write(b'Unauthorized')
            return
        # Instead of embedding, redirect to the noVNC URL directly
        host = self.headers.get('Host', 'localhost').split(':')[0]
        vnc_url = f"https://{host}/vnc-direct/vnc.html?host={host}&port=6081&autoconnect=true&resize=scale"
        
        vnc_html = f'''<!DOCTYPE html>
<html>
<head>
    <title>VNC Viewer</title>
    <style>
        body {{ font-family: Arial, sans-serif; margin: 20px; text-align: center; }}
        .container {{ max-width: 600px; margin: 0 auto; }}
        .btn {{ background: #007cba; color: white; border: none; padding: 12px 24px; margin: 10px; border-radius: 4px; text-decoration: none; display: inline-block; }}
        .btn:hover {{ background: #005a8b; }}
        .warning {{ background: #fff3cd; border: 1px solid #ffeaa7; color: #856404; padding: 10px; border-radius: 4px; margin: 10px 0; }}
    </style>
</head>
<body>
    <div class="container">
        <h1>🖥️ Remote Desktop Viewer</h1>
        <div class="warning">
            <strong>🔒 Secure Access:</strong> This VNC viewer is protected by authentication.
            You must be logged into this workspace to access the remote desktop.
        </div>
        <p>Click the button below to open the VNC viewer in a new window:</p>
        <a href="{vnc_url}" target="_blank" class="btn">Open VNC Viewer</a>
        <p><small>If the VNC viewer doesn't load, make sure you've launched a browser first.</small></p>
        <p><a href="/browser/">← Back to Browser Controls</a></p>
    </div>
</body>
</html>'''
        self.send_response(200)
        self.send_header('Content-type', 'text/html')
        self.end_headers()
        self.wfile.write(vnc_html.encode())

    def redirect_to_vnc(self):
        # Defense-in-depth — see send_vnc_viewer above. This handler
        # actually proxies localhost:6081 content, so unauth'd access
        # would have exposed the VNC HTML directly.
        if not self.check_claude_auth():
            self.send_response(401)
            self.send_header('Content-Type', 'text/plain')
            self.end_headers()
            self.wfile.write(b'Unauthorized')
            return
        # Redirect to the noVNC URL running on localhost:6081
        import urllib.request
        try:
            # Proxy the request to the local noVNC server
            vnc_url = "http://localhost:6081/vnc.html?autoconnect=true&resize=scale"
            with urllib.request.urlopen(vnc_url, timeout=10) as response:
                content = response.read()
                self.send_response(200)
                self.send_header('Content-type', 'text/html')
                self.end_headers()
                self.wfile.write(content)
        except Exception as e:
            # Escape so a crafted upstream error message can't inject HTML
            # into this authenticated origin (reflected XSS).
            error_html = f'''<!DOCTYPE html>
<html>
<head><title>VNC Connection Error</title></head>
<body>
    <h1>VNC Connection Error</h1>
    <p>Unable to connect to VNC server: {html.escape(str(e))}</p>
    <p><a href="/browser/">← Back to Browser Controls</a></p>
    <p>Make sure a browser is launched first, then try again.</p>
</body>
</html>'''
            self.send_response(500)
            self.send_header('Content-type', 'text/html')
            self.end_headers()
            self.wfile.write(error_html.encode())

    def proxy_vnc_request(self):
        # Proxy requests to the local noVNC server.
        # Gate behind the same auth as the rest of the dashboard — the VNC
        # iframe is loaded from an already-authenticated SPA page, so callers
        # will always carry OAuth2 headers or a Bearer token.
        if not self.check_claude_auth():
            self.send_response(401)
            self.end_headers()
            return

        import urllib.request
        import urllib.parse
        vnc_url = None
        try:
            # Split off path + query; reject anything with control characters
            # before we paste it into a URL. self.path is attacker-controllable.
            raw = self.path[5:]  # strip "/vnc/"
            if any(ord(c) < 0x20 or c in ('\x7f',) for c in raw):
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b'invalid characters in path')
                return
            if '?' in raw:
                path_part, query_part = raw.split('?', 1)
            else:
                path_part, query_part = raw, ''

            # Normalize and confine: drop empty / "." / ".." segments so the
            # caller cannot climb above /. The destination host is hardcoded
            # to localhost:6081, but a normalized path keeps proxied requests
            # to the shapes noVNC actually serves.
            segments = [
                seg for seg in path_part.split('/')
                if seg and seg not in ('.', '..')
            ]
            safe_path = '/'.join(
                urllib.parse.quote(urllib.parse.unquote(s), safe='') for s in segments
            )
            vnc_url = f"http://localhost:6081/{safe_path}"
            if query_part:
                vnc_url += f"?{query_part}"

            with urllib.request.urlopen(vnc_url, timeout=10) as response:
                content = response.read()
                content_type = response.headers.get('Content-Type', 'text/html')
                self.send_response(200)
                self.send_header('Content-type', content_type)
                self.end_headers()
                self.wfile.write(content)
        except Exception as e:
            safe_url = html.escape(vnc_url) if vnc_url else 'N/A'
            error_html = f'''<!DOCTYPE html>
<html>
<head><title>VNC Proxy Error</title></head>
<body>
    <h1>VNC Proxy Error</h1>
    <p>Error accessing VNC: {html.escape(str(e))}</p>
    <p>Path: {html.escape(self.path)}</p>
    <p>VNC URL: {safe_url}</p>
</body>
</html>'''
            self.send_response(500)
            self.send_header('Content-type', 'text/html')
            self.end_headers()
            self.wfile.write(error_html.encode())


    # ── the write side of the same surface ────────────────────────────────
    # Reunited with the reads above: #733 moved /api/github/status,
    # /api/github/config and /api/workspace/version here and left their
    # POST counterparts behind in server.py. Nothing about the domain
    # wanted that split; it was just where the contiguous GET block
    # ended.

    def handle_workspace_update(self):
        """Broker a 'restart and pull latest' for THIS workspace to the
        controller. The controller authorizes the action on our own user."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if not handlers.server.UpdateManager.enabled():
            self.send_json({'error': 'self-serve updates not configured'}, 501)
            return
        try:
            n = int(self.headers.get('Content-Length', 0))
            raw = self.rfile.read(n).decode('utf-8') if 0 < n <= handlers.server.MAX_REQUEST_BODY_BYTES else ''
            data = json.loads(raw) if raw else {}
        except (ValueError, OSError):
            data = {}
        status, payload = handlers.server.UpdateManager.do_update(data.get('version') or None)
        self.send_json(payload, status)

    def handle_workspace_restart(self):
        """Broker a plain restart (current image, no version change) for THIS
        workspace to the controller (#352). Same token-gated self-serve channel
        as update, so the controller authorizes it on our own user only."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if not handlers.server.UpdateManager.enabled():
            self.send_json({'error': 'self-serve restart not configured'}, 501)
            return
        status, payload = handlers.server.UpdateManager.do_restart()
        self.send_json(payload, status)

    def handle_ssh_generate(self):
        """Handle SSH key generation request"""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        try:
            content_length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(content_length).decode('utf-8')
            data = json.loads(body) if body else {}

            email = data.get('email', 'user@example.com')
            result = handlers.server.GitHubManager.generate_ssh_key(email)

            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(result).encode())
        except Exception as e:
            self.send_response(500)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'error': str(e)}).encode())

    def handle_git_config_post(self):
        """Handle git config update request"""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        try:
            content_length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(content_length).decode('utf-8')
            data = json.loads(body) if body else {}

            name = data.get('name', '')
            email = data.get('email', '')

            if not name or not email:
                self.send_response(400)
                self.send_header('Content-type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'error': 'Name and email are required'}).encode())
                return

            result = handlers.server.GitHubManager.set_git_config(name, email)

            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(result).encode())
        except Exception as e:
            self.send_response(500)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'error': str(e)}).encode())

    def handle_set_auth_mode(self):
        """Switch the workspace GitHub auth mode: 'app' (managed installation
        token) or 'personal' (the user's own `gh auth login`). Persists the
        choice and re-points git's credential helper immediately (issue #256).
        Auth-gated; blocked in read-only demo via the do_POST chokepoint."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        try:
            content_length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(content_length).decode('utf-8')
            data = json.loads(body) if body else {}
            mode = (data.get('mode') or '').strip()
            status = handlers.server.GitHubManager.set_auth_mode(mode)
            self.send_json(status, 200)
        except ValueError as e:
            self.send_json({'error': str(e)}, 400)
        except Exception as e:
            self.send_json({'error': str(e)}, 500)

    def handle_gh_login_instructions(self):
        """Return instructions for gh CLI authentication"""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        instructions = handlers.server.GitHubManager.start_device_flow()

        self.send_response(200)
        self.send_header('Content-type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps(instructions).encode())

    def handle_gh_check_auth(self):
        """Check if gh CLI authentication is complete"""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        status = handlers.server.GitHubManager.get_gh_cli_status()

        self.send_response(200)
        self.send_header('Content-type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps(status).encode())

    def handle_gh_web_login_start(self):
        """Start the browser-less 'Connect GitHub' device flow (issue #303) and
        return the one-time code + verification URL for the dashboard to show.
        Auth-gated; blocked in read-only demo via the do_POST chokepoint."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        try:
            self.send_json(handlers.server.GitHubManager.start_web_login(), 200)
        except Exception as e:
            self.send_json({'error': str(e)}, 502)

    def handle_gh_web_login_poll(self):
        """Poll the in-flight device flow. On success the workspace is switched
        to 'personal' mode server-side and the response carries connected:true."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        try:
            self.send_json(handlers.server.GitHubManager.poll_web_login(), 200)
        except Exception as e:
            self.send_json({'error': str(e)}, 500)

    def handle_gh_web_login_cancel(self):
        """Abort an in-flight device flow (user closed the dialog)."""
        if not self.check_claude_auth():
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        handlers.server.GitHubManager.cancel_web_login()
        self.send_json({'ok': True}, 200)

#: Consulted by do_GET immediately after the SPA roots, which is exactly where
#: the elif chain these entries replace used to sit. Registration order is
#: match order.
ROUTES = RouteTable()

# Kubelet probes and the JSON metrics endpoint: raw-path only (see module
# docstring). /livez must stay the cheapest handler in the file.
ROUTES.add('GET', '/livez', 'send_livez', raw_path=True)
ROUTES.add('GET', '/health', 'send_health_check', raw_path=True)
ROUTES.add('GET', '/health/vscode', 'send_vscode_health', raw_path=True)
ROUTES.add('GET', '/health/t3', 'send_t3_health', raw_path=True)
ROUTES.add('GET', '/health/terminal', 'send_terminal_health', raw_path=True)
ROUTES.add('GET', '/health/browser', 'send_browser_health', raw_path=True)
ROUTES.add('GET', '/metrics', 'send_metrics', raw_path=True)

# Normalized-path reads: the SPA prefixes these with /oauth in oauth2 mode, and
# a Prometheus scrape may carry a query string.
ROUTES.add('GET', '/metrics/prometheus', 'send_prometheus_metrics')
ROUTES.add('GET', '/api/spend', 'send_spend', query=True)
ROUTES.add('GET', '/api/spend/caps', 'send_spend_caps')
ROUTES.add('GET', '/api/spend/caps/receipts', 'send_spend_cap_receipts', query=True)
ROUTES.add('PUT', '/api/spend/caps', 'handle_put_spend_caps')
ROUTES.add('GET', '/api/github/status', 'send_github_status')
ROUTES.add('GET', '/api/github/config', 'send_git_config')
ROUTES.add('GET', '/api/workspace/version', 'send_workspace_version')
# The keeper's sleep poll (#728). Bearer-only; `?idle_minutes=` is the
# keeper's own threshold, so `query=True`.
ROUTES.add('GET', '/api/keeper/idle', 'send_keeper_idle', query=True)

# ORDERING HAZARD: the `^/vnc/` prefix pattern below also matches a bare
# `/vnc/`, so the two exact viewer routes have to be registered ahead of it.
# `/vnc-proxy` does not start with `/vnc/`, so its position is free.
ROUTES.add('GET', '/vnc', 'send_vnc_viewer', raw_path=True)
ROUTES.add('GET', '/vnc/', 'send_vnc_viewer', raw_path=True)
ROUTES.add('GET', '/vnc-proxy', 'redirect_to_vnc', raw_path=True)
ROUTES.add('GET', '/vnc-proxy/', 'redirect_to_vnc', raw_path=True)
ROUTES.add('GET', re.compile(r'^/vnc/'), 'proxy_vnc_request', raw_path=True)

# --- the write side ------------------------------------------------------
# Self-serve update: both broker the action to the controller, which
# authorizes it against this workspace's own user.
ROUTES.add('POST', '/api/workspace/update', 'handle_workspace_update')
ROUTES.add('POST', '/api/workspace/restart', 'handle_workspace_restart')

# GitHub configuration. `/config` is the write counterpart of the GET above;
# the rest drive the two login flows the Settings page offers (paste a token
# from the `gh` CLI, or the device-code web flow).
ROUTES.add('POST', '/api/github/ssh/generate', 'handle_ssh_generate')
ROUTES.add('POST', '/api/github/config', 'handle_git_config_post')
ROUTES.add('POST', '/api/github/auth-mode', 'handle_set_auth_mode')
ROUTES.add('POST', '/api/github/cli/login-url', 'handle_gh_login_instructions')
ROUTES.add('POST', '/api/github/cli/complete-auth', 'handle_gh_check_auth')
ROUTES.add('POST', '/api/github/connect/start', 'handle_gh_web_login_start')
ROUTES.add('POST', '/api/github/connect/poll', 'handle_gh_web_login_poll')
ROUTES.add('POST', '/api/github/connect/cancel', 'handle_gh_web_login_cancel')
