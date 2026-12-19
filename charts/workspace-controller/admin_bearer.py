"""Dedicated bearer-only admin API listener (#1024).

Separates non-browser Bearer-token callers (the website waitlist admin, mobile
app, and CLI scripts) from the browser-facing oauth2-proxy listener (:8080):

- Port 8080 stays locked to workspace-controller-oauth2 only and remains the
  only port where TRUSTED_PROXY (X-Forwarded-User) is accepted.
- Port 8083 (started ONLY when CONTROLLER_ADMIN_TOKEN is configured) NEVER
  trusts proxy identity headers, NEVER accepts CONTROLLER_DEV_TOKEN, refuses
  browser-only endpoints (`allow_token=False`, e.g. /api/admin/token), and
  serves only `/api/*` + health probes.
"""

import hmac
import os
import sys
import threading

DEFAULT_ADMIN_API_PORT = 8083
_HEALTH_PATHS = ('/health', '/livez', '/healthz')


def admin_api_port(env=None):
    """Parse CONTROLLER_ADMIN_API_PORT (default 8083)."""
    src = os.environ if env is None else env
    raw = str(src.get('CONTROLLER_ADMIN_API_PORT', DEFAULT_ADMIN_API_PORT)).strip()
    port = int(raw)
    if not (1 <= port <= 65535):
        raise ValueError('CONTROLLER_ADMIN_API_PORT must be between 1 and 65535')
    return port


def is_bearer_only(server):
    """True when the request arrived on the dedicated bearer-only listener."""
    return bool(getattr(server, 'bearer_only', False))


def bearer_only_path_allowed(path):
    """Only /api/* routes and plain health probes exist on the bearer listener."""
    return path in _HEALTH_PATHS or path.startswith('/api/')


def bearer_only_blocked(server, path):
    """True when `server` is the bearer-only listener and `path` is disallowed."""
    return is_bearer_only(server) and not bearer_only_path_allowed(path)


def check_bearer_only_admin(token, admin_token, *, allow_token=True):
    """Strict bearer-only auth: ignores proxy headers and rejects browser-only routes."""
    if not allow_token:
        return False
    return bool(token and admin_token and hmac.compare_digest(token, admin_token))


def start_bearer_listener(server_cls, handler_cls, *, admin_token, port,
                          reserved_ports=(), log_fn=None):
    """Start the bearer-only admin API listener when ADMIN_TOKEN is configured."""
    if port in reserved_ports:
        raise ValueError('admin bearer API port must be separate from other controller ports')
    if not admin_token:
        if log_fn:
            log_fn('controller',
                   '[controller] bearer admin API disabled (CONTROLLER_ADMIN_TOKEN unset)',
                   file=sys.stderr)
        return None
    httpd = server_cls(('0.0.0.0', port), handler_cls)
    httpd.bearer_only = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    if log_fn:
        log_fn('controller',
               f'[controller] bearer admin API listening on 0.0.0.0:{port} (token-only)',
               file=sys.stderr)
    return httpd
