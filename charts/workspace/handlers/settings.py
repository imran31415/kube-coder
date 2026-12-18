"""Settings: provider keys, user MCP servers, subscription logins (#100).

Nine routes across three verbs — the credentials half of the dashboard's
Settings page. Contiguous on every verb, so the table is a straight lift.

The GitHub and workspace half of that page is NOT here: those writes went
into handlers/system.py, next to the `/api/github/status`, `/api/github/config`
and `/api/workspace/version` reads that #733 moved there. Splitting a domain
across two modules by verb was the one wart that PR left, and reuniting them
costs nothing now.

## Each of the three has a different failure mode, and each keeps it

* Provider keys degrade to a file-backed store that may simply not be
  configured.
* MCP servers are gated on `_MCP_REGISTRY_AVAILABLE` — `_mcp_registry_gate`
  answers 503 rather than 404 when the registry module is missing, because
  the surface exists, the backing does not.
* The Claude login flow is a four-step state machine (start / code / poll /
  cancel) against a single in-process manager, so its gate refuses when no
  login is in flight.

All three gates stay in the handlers, as before.
"""

import json
import re

import handlers
from handlers.routing import RouteTable


class SettingsRoutes:
    """BrowserHandler methods backing `ROUTES`."""

    def handle_provider_keys_list(self):
        # Secrets endpoint — must not be reachable in the unauth public demo
        # (same posture as send_git_config), so allow_none_mode=False.
        if not self.check_claude_auth(allow_none_mode=False):
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        # Masked view only — never returns the key itself.
        self.send_json({'providers': handlers.server.ProviderKeysManager.public_view()})

    def handle_provider_keys_set(self):
        if not self.check_claude_auth(allow_none_mode=False):
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        try:
            data = self.read_json_body()
        except (json.JSONDecodeError, ValueError):
            self.send_json({'error': 'Invalid JSON body'}, 400)
            return
        provider = (data.get('provider') or '').strip()
        ok, err = handlers.server.ProviderKeysManager.set(provider, data.get('key'))
        if not ok:
            self.send_json({'error': err}, 400)
            return
        self.send_json({'ok': True, 'provider': provider})

    def handle_provider_keys_delete(self, provider):
        if not self.check_claude_auth(allow_none_mode=False):
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        handlers.server.ProviderKeysManager.delete(provider)
        self.send_json({'ok': True})

    # --- User MCP servers (issue #353) ---
    # Env/header values may hold API keys, so gate like provider-keys: never
    # reachable in the unauth public demo (allow_none_mode=False), and the
    # list view is redacted (mcp_registry.public_view — hints, never values).

    def _mcp_registry_gate(self):
        if not self.check_claude_auth(allow_none_mode=False):
            self.send_json({'error': 'Unauthorized'}, 401)
            return False
        if not handlers.server._MCP_REGISTRY_AVAILABLE:
            self.send_json({'error': 'MCP registry unavailable'}, 503)
            return False
        return True

    def handle_mcp_servers_list(self):
        if not self._mcp_registry_gate():
            return
        self.send_json({'servers': handlers.server.mcp_registry.public_view()})

    def handle_mcp_servers_set(self):
        if not self._mcp_registry_gate():
            return
        try:
            data = self.read_json_body()
        except (json.JSONDecodeError, ValueError):
            self.send_json({'error': 'Invalid JSON body'}, 400)
            return
        name = (data.get('name') or '').strip()
        # `type` omitted = keep the stored transport (stdio for a new entry),
        # so clients that predate remote servers (#815) can still toggle one.
        ok, err = handlers.server.mcp_registry.set_server(
            name, data.get('command') or '',
            args=data.get('args'), env=data.get('env'),
            enabled=data.get('enabled', True),
            transport=data.get('type'), url=data.get('url'),
            headers=data.get('headers'))
        if not ok:
            self.send_json({'error': err}, 400)
            return
        self.send_json({'ok': True, 'name': name, 'sync': handlers.server.mcp_registry.sync_all()})

    def handle_mcp_servers_delete(self, name):
        if not self._mcp_registry_gate():
            return
        if not handlers.server.mcp_registry.delete_server(name):
            self.send_json({'error': 'MCP server not found'}, 404)
            return
        self.send_json({'ok': True, 'sync': handlers.server.mcp_registry.sync_all()})

    def handle_subscriptions_list(self):
        # Reports subscription-login status only (plan/expiry) — no token
        # material — but still a secrets-adjacent endpoint, so gate it like
        # provider-keys (never reachable in the unauth public demo).
        if not self.check_claude_auth(allow_none_mode=False):
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        self.send_json({
            'subscriptions': handlers.server.SubscriptionStatusManager.public_view(),
            # Whether a spawned Claude session would have a working credential —
            # the first-win gate (#494) reads this rather than re-deriving the
            # oauth/api-key precedence in the SPA.
            'claude_ready': handlers.server.SubscriptionStatusManager.claude_credential_present(),
            # Same question for Antigravity (#958): a Gemini key or a Google
            # sign-in. First-time setup reads it when Antigravity is the
            # default agent.
            'antigravity_ready': handlers.server.SubscriptionStatusManager.antigravity_credential_present(),
        })

    def handle_subscriptions_logout(self, provider):
        if not self.check_claude_auth(allow_none_mode=False):
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        ok, err = handlers.server.SubscriptionStatusManager.logout(provider)
        if not ok:
            self.send_json({'error': err or 'logout failed'}, 400)
            return
        self.send_json({'ok': True})

    # --- Browser-less "Connect Claude account" (dashboard Settings) ---
    # Same gate as the other subscription endpoints: secrets-adjacent, so
    # never reachable in the unauth public demo (allow_none_mode=False).

    def _claude_login_gate(self):
        if not self.check_claude_auth(allow_none_mode=False):
            self.send_json({'error': 'Unauthorized'}, 401)
            return False
        return True

    def handle_claude_login_start(self):
        """Start the server-side `claude auth login` flow and return the OAuth
        URL for the dashboard to open in the user's own browser."""
        if not self._claude_login_gate():
            return
        try:
            self.send_json(handlers.server.ClaudeWebLoginManager.start(), 200)
        except RuntimeError as e:
            self.send_json({'error': str(e)}, 502)

    def handle_claude_login_code(self):
        """Accept the authorization code the user pasted and feed it to the
        waiting CLI. The code is a one-time secret — never logged or echoed."""
        if not self._claude_login_gate():
            return
        try:
            data = self.read_json_body()
        except (json.JSONDecodeError, ValueError):
            self.send_json({'error': 'Invalid JSON body'}, 400)
            return
        ok, err = handlers.server.ClaudeWebLoginManager.submit_code(data.get('code'))
        if not ok:
            self.send_json({'error': err}, 400)
            return
        self.send_json({'ok': True})

    def handle_claude_login_poll(self):
        """Poll the in-flight login; on success the response carries
        connected:true plus the refreshed subscription view."""
        if not self._claude_login_gate():
            return
        self.send_json(handlers.server.ClaudeWebLoginManager.poll(), 200)

    def handle_claude_login_cancel(self):
        """Abort an in-flight login (user closed the dialog)."""
        if not self._claude_login_gate():
            return
        handlers.server.ClaudeWebLoginManager.cancel()
        self.send_json({'ok': True})

    # --- Browser-less "Sign in with Google" for Antigravity (#958) ---
    # The Claude flow's four steps, against `agy acp --login`. Same gate.

    def handle_agy_login_start(self):
        if not self._claude_login_gate():
            return
        try:
            self.send_json(handlers.server.AntigravityWebLoginManager.start(), 200)
        except RuntimeError as e:
            self.send_json({'error': str(e)}, 502)

    def handle_agy_login_code(self):
        """The pasted code (or landing-page URL) is a one-time secret —
        never logged or echoed."""
        if not self._claude_login_gate():
            return
        try:
            data = self.read_json_body()
        except (json.JSONDecodeError, ValueError):
            self.send_json({'error': 'Invalid JSON body'}, 400)
            return
        ok, err = handlers.server.AntigravityWebLoginManager.submit_code(data.get('code'))
        if not ok:
            self.send_json({'error': err}, 400)
            return
        self.send_json({'ok': True})

    def handle_agy_login_poll(self):
        if not self._claude_login_gate():
            return
        self.send_json(handlers.server.AntigravityWebLoginManager.poll(), 200)

    def handle_agy_login_cancel(self):
        if not self._claude_login_gate():
            return
        handlers.server.AntigravityWebLoginManager.cancel()
        self.send_json({'ok': True})

    # --- The user's default agent (#958) ---
    # Not a secret, but it changes what every new chat and Build runs on, so
    # it is gated like the rest of Settings.

    def handle_default_assistant_get(self):
        if not self.check_claude_auth(allow_none_mode=False):
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        self.send_json(handlers.server.UserPreferencesManager.public_view())

    def handle_default_assistant_set(self):
        if not self.check_claude_auth(allow_none_mode=False):
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        try:
            data = self.read_json_body()
        except (json.JSONDecodeError, ValueError):
            self.send_json({'error': 'Invalid JSON body'}, 400)
            return
        value = data.get('assistant')
        if value is not None and not isinstance(value, str):
            self.send_json({'error': 'assistant must be a string'}, 400)
            return
        ok, err = handlers.server.UserPreferencesManager.set_default_assistant(value or '')
        if not ok:
            self.send_json({'error': err}, 400)
            return
        self.send_json({'ok': True,
                        **handlers.server.UserPreferencesManager.public_view()})

    # --- On-demand agent harnesses (#1039 slice 2) ---
    # Installs pinned, digest-verified CLIs onto the workspace PVC. Gated like
    # the rest of Settings so the unauth public demo cannot trigger downloads.

    def handle_harnesses_list(self):
        if not self.check_claude_auth(allow_none_mode=False):
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        try:
            rows = handlers.server.HarnessManager.list_status()
        except Exception as e:
            self.send_json({'error': str(e)}, 503)
            return
        self.send_json({'harnesses': rows})

    def handle_harness_install(self, hid):
        if not self.check_claude_auth(allow_none_mode=False):
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        try:
            ok, payload, status_code = handlers.server.HarnessManager.start_install(hid)
        except Exception as e:
            self.send_json({'error': str(e)}, 503)
            return
        if not ok:
            self.send_json({'error': payload}, status_code)
            return
        self.send_json(payload, status_code)

    # --- Walkie-Talkie voice settings: local Whisper STT & Realtime Voice (#1066, slice 2) ---

    def handle_voice_settings_get(self):
        if not self.check_claude_auth(allow_none_mode=False):
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        self.send_json(handlers.server.UserPreferencesManager.voice_public_view())

    def handle_voice_settings_set(self):
        if not self.check_claude_auth(allow_none_mode=False):
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        if handlers.server.READONLY_MODE:
            self.send_json({'error': 'Workspace is in read-only mode'}, 403)
            return
        try:
            data = self.read_json_body()
        except (json.JSONDecodeError, ValueError):
            self.send_json({'error': 'Invalid JSON body'}, 400)
            return
        ok, err = handlers.server.UserPreferencesManager.set_voice_settings(data)
        if not ok:
            self.send_json({'error': err}, 400)
            return
        self.send_json({'ok': True,
                        **handlers.server.UserPreferencesManager.voice_public_view()})

    def handle_voice_stt_test(self):
        if not self.check_claude_auth(allow_none_mode=False):
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        try:
            data = self.read_json_body() if int(self.headers.get('Content-Length', 0) or 0) > 0 else {}
        except (json.JSONDecodeError, ValueError):
            self.send_json({'error': 'Invalid JSON body'}, 400)
            return
        raw_url = (data.get('url') if isinstance(data, dict) else None) or ''
        if not raw_url:
            cfg = handlers.server.UserPreferencesManager.voice_settings()
            raw_url = cfg.get('local_stt_url') or handlers.server.voice_runtime.DEFAULT_LOCAL_STT_URL
        res = handlers.server.voice_runtime.probe_loopback_stt(raw_url)
        status = 200 if res.get('ok') else (400 if 'loopback' in (res.get('error') or '').lower() else 200)
        self.send_json(res, status)

    # --- Remote GPU servers (issue #1072) ---
    # Stores SSH keys & inference API keys on the PVC, so gate like
    # provider-keys & mcp-servers (allow_none_mode=False) and return masked views only.

    def _gpu_registry_gate(self):
        if not self.check_claude_auth(allow_none_mode=False):
            self.send_json({'error': 'Unauthorized'}, 401)
            return False
        if not handlers.server._GPU_REGISTRY_AVAILABLE:
            self.send_json({'error': 'GPU registry unavailable'}, 503)
            return False
        return True

    def handle_gpu_servers_list(self):
        if not self._gpu_registry_gate():
            return
        self.send_json({'servers': handlers.server.gpu_registry.public_view()})

    def handle_gpu_servers_set(self):
        if not self._gpu_registry_gate():
            return
        try:
            data = self.read_json_body()
        except (json.JSONDecodeError, ValueError):
            self.send_json({'error': 'Invalid JSON body'}, 400)
            return
        if not isinstance(data, dict):
            self.send_json({'error': 'Invalid JSON body'}, 400)
            return
        name = (data.get('name') or '').strip()
        ok, err = handlers.server.gpu_registry.set_server(
            name,
            host=data.get('host') or '',
            port=data.get('port', 22),
            username=data.get('username') or 'root',
            ssh_key=data.get('ssh_key'),
            remote_workdir=data.get('remote_workdir') or '',
            api_base_url=data.get('api_base_url') or '',
            api_key=data.get('api_key'),
            is_default=data.get('is_default'),
        )
        if not ok:
            self.send_json({'error': err}, 400)
            return
        self.send_json({
            'ok': True,
            'name': name,
            'servers': handlers.server.gpu_registry.public_view(),
        })

    def handle_gpu_servers_delete(self, name):
        if not self._gpu_registry_gate():
            return
        if not handlers.server.gpu_registry.delete_server(name):
            self.send_json({'error': 'GPU server not found'}, 404)
            return
        self.send_json({
            'ok': True,
            'servers': handlers.server.gpu_registry.public_view(),
        })

    def handle_gpu_servers_default(self, name):
        if not self._gpu_registry_gate():
            return
        ok, err = handlers.server.gpu_registry.set_default(name)
        if not ok:
            code = 404 if err == 'GPU server not found.' else 400
            self.send_json({'error': err}, code)
            return
        self.send_json({
            'ok': True,
            'name': name,
            'servers': handlers.server.gpu_registry.public_view(),
        })

    def handle_gpu_servers_test(self, name):
        if not self._gpu_registry_gate():
            return
        probe, err = handlers.server.gpu_registry.test_server(name)
        if err is not None:
            code = 404 if err == 'GPU server not found.' else 400
            self.send_json({'error': err}, code)
            return
        self.send_json({
            'ok': bool(probe and probe.get('ok')),
            'name': name,
            'probe': probe,
            'servers': handlers.server.gpu_registry.public_view(),
        })


ROUTES = RouteTable()

#: Provider keys are environment-variable names; MCP server names are slugs;
#: a subscription provider is a bare lower-case word (claude|codex).
_ENV = r'([A-Z_]+)'
_MCP = r'([A-Za-z0-9_-]+)'
_PROVIDER = r'([a-z]+)'
_HARNESS = r'([a-z][a-z0-9-]{0,31})'

ROUTES.add('GET', '/api/provider-keys', 'handle_provider_keys_list')
ROUTES.add('GET', '/api/mcp-servers', 'handle_mcp_servers_list')
ROUTES.add('GET', '/api/gpu-servers', 'handle_gpu_servers_list')
ROUTES.add('GET', '/api/subscriptions', 'handle_subscriptions_list')
ROUTES.add('GET', '/api/settings/default-assistant', 'handle_default_assistant_get')
ROUTES.add('GET', '/api/settings/voice', 'handle_voice_settings_get')
ROUTES.add('GET', '/api/harnesses', 'handle_harnesses_list')

ROUTES.add('POST', '/api/provider-keys', 'handle_provider_keys_set')
ROUTES.add('POST', '/api/mcp-servers', 'handle_mcp_servers_set')
ROUTES.add('POST', '/api/gpu-servers', 'handle_gpu_servers_set')
ROUTES.add('POST', re.compile(rf'^/api/gpu-servers/{_MCP}/default$'),
           'handle_gpu_servers_default')
ROUTES.add('POST', re.compile(rf'^/api/gpu-servers/{_MCP}/test$'),
           'handle_gpu_servers_test')
# Browser-less "Connect Claude account": a four-step state machine. These are
# fixed paths under /subscriptions/claude/, so the DELETE logout route's
# `([a-z]+)` provider pattern cannot reach them.
ROUTES.add('POST', '/api/subscriptions/claude/login/start',
           'handle_claude_login_start')
ROUTES.add('POST', '/api/subscriptions/claude/login/code',
           'handle_claude_login_code')
ROUTES.add('POST', '/api/subscriptions/claude/login/poll',
           'handle_claude_login_poll')
ROUTES.add('POST', '/api/subscriptions/claude/login/cancel',
           'handle_claude_login_cancel')
# "Sign in with Google" for Antigravity — the same four steps (#958).
ROUTES.add('POST', '/api/subscriptions/antigravity/login/start',
           'handle_agy_login_start')
ROUTES.add('POST', '/api/subscriptions/antigravity/login/code',
           'handle_agy_login_code')
ROUTES.add('POST', '/api/subscriptions/antigravity/login/poll',
           'handle_agy_login_poll')
ROUTES.add('POST', '/api/subscriptions/antigravity/login/cancel',
           'handle_agy_login_cancel')
ROUTES.add('POST', '/api/settings/default-assistant',
           'handle_default_assistant_set')
ROUTES.add('POST', '/api/settings/voice/stt/test', 'handle_voice_stt_test')
ROUTES.add('POST', '/api/settings/voice', 'handle_voice_settings_set')
ROUTES.add('POST', re.compile(rf'^/api/harnesses/{_HARNESS}/install$'),
           'handle_harness_install')

ROUTES.add('DELETE', re.compile(rf'^/api/provider-keys/{_ENV}$'),
           'handle_provider_keys_delete')
ROUTES.add('DELETE', re.compile(rf'^/api/mcp-servers/{_MCP}$'),
           'handle_mcp_servers_delete')
ROUTES.add('DELETE', re.compile(rf'^/api/gpu-servers/{_MCP}$'),
           'handle_gpu_servers_delete')
# Log out of a subscription CLI (claude|codex). `antigravity` answers 400
# with how to sign out in agy's own UI: agy has no headless sign-out.
ROUTES.add('DELETE', re.compile(rf'^/api/subscriptions/{_PROVIDER}$'),
           'handle_subscriptions_logout')
