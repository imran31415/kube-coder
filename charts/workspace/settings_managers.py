"""ProviderKeysManager, UserPreferencesManager, SpeechTranscriber,
GatewayCredentialsManager, and SubscriptionStatusManager (plus path-resolver
helpers), moved out of server.py.
"""
from observability_logging import legacy_log
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

import agy_cli
import opencode_config
import runtimes
import voice_runtime
from task_manager import ClaudeTaskManager


#: What server.py hands over in bind().
_FROM_SERVER = ('READONLY_MODE', 'WORKSPACE_DEFAULT_ASSISTANT',
                'gw_build_provider', 'gw_get_field_normalizer',
                'gw_get_provider_spec')

READONLY_MODE = False
WORKSPACE_DEFAULT_ASSISTANT = 'claude'
gw_build_provider = gw_get_field_normalizer = gw_get_provider_spec = None


def bind(module):
    """Copy the `_FROM_SERVER` names from server.py's module object."""
    g = globals()
    for name in _FROM_SERVER:
        g[name] = getattr(module, name)


DEFAULT_PROVIDER_KEYS_FILE = '/home/dev/.claude-tasks/provider-keys.json'


def _resolve_provider_keys_file(env=None):
    """`$KC_PROVIDER_KEYS_FILE`, or the deployment default when unset/blank.

    Same contract, and the same reason, as `_resolve_feed_dir` (#685): a test
    run must not be able to reach the workspace's own state. This store holds
    the keys the user set in Settings, and `available_assistants` gates the
    assistant list on them — so on a workspace where the owner has an
    OpenRouter key, the suite read that key and two assistant tests failed on
    the developer's machine while passing in CI, which has no such file.
    Writing it would be worse: `ProviderKeysManager.set` in a test that forgot
    to redirect `KEYS_FILE` would overwrite real API keys.

    Leave it unset in every deployment, or that workspace forgets every
    self-service key.
    """
    src = os.environ if env is None else env
    return ((src.get('KC_PROVIDER_KEYS_FILE') or '').strip()
            or DEFAULT_PROVIDER_KEYS_FILE)


class ProviderKeysManager:
    """User-settable provider API keys, persisted on the PVC and injected into
    every CLI subprocess's env at spawn — so a user can set their own OpenRouter
    / DeepSeek / Anthropic key from the workspace Settings UI (no redeploy), the
    way Claude's oauth login is self-service. The helm value / pod env stays the
    default; a stored key overrides it only when set. Model: WebhookManager
    (one JSON on the PVC, atomic 0600 write, masked public view).
    """

    KEYS_FILE = _resolve_provider_keys_file()
    # ONLY these env var names may ever be set/injected — never arbitrary env.
    # Keep in sync with hypervisor_session._PROVIDER_KEY_VARS.
    # OPENAI_API_KEY (issue #396) also powers the voice interface's server-side
    # transcription (SpeechTranscriber) besides riding CLI spawns like the rest.
    # GEMINI_API_KEY (#958) is Antigravity's; saving or deleting it also
    # flips agy's settings.json (see _after_change), without which agy ignores
    # the key.
    ALLOWED = ('OPENROUTER_API_KEY', 'DEEPSEEK_API_KEY', 'ANTHROPIC_API_KEY',
               'OPENAI_API_KEY', 'OPENCODE_API_KEY', 'GEMINI_API_KEY')

    @classmethod
    def _read(cls):
        try:
            with open(cls.KEYS_FILE) as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    @classmethod
    def _write(cls, data):
        os.makedirs(os.path.dirname(cls.KEYS_FILE), mode=0o700, exist_ok=True)
        tmp = cls.KEYS_FILE + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(data, f, indent=2)
        os.chmod(tmp, 0o600)
        os.rename(tmp, cls.KEYS_FILE)

    @classmethod
    def set(cls, provider, key):
        if provider not in cls.ALLOWED:
            return False, 'unknown provider'
        key = (key or '').strip()
        if not key:
            return False, 'key is required'
        data = cls._read()
        data[provider] = key
        cls._write(data)
        cls._after_change(provider)
        return True, None

    @classmethod
    def delete(cls, provider):
        if provider not in cls.ALLOWED:
            return False
        data = cls._read()
        if provider in data:
            del data[provider]
            cls._write(data)
            cls._after_change(provider)
            return True
        return False

    @classmethod
    def _after_change(cls, provider):
        """Side effects a key's arrival or removal needs beyond the store."""
        if provider == agy_cli.API_KEY_VAR:
            cls.sync_antigravity_mode()
        elif provider in opencode_config.PROVIDER_KEY_VARS:
            opencode_config.reconcile(cls.env_overlay(), log=legacy_log)

    @classmethod
    def gemini_key_present(cls):
        return bool(cls.env_overlay().get(agy_cli.API_KEY_VAR)
                    or (os.environ.get(agy_cli.API_KEY_VAR) or '').strip())

    @classmethod
    def sync_antigravity_mode(cls):
        """Point agy at the Gemini API exactly when a Gemini key exists
        (#958) — a stored key or one in the pod env. Run on every key change
        and once at server start. Best-effort: a failure is logged, never
        raised, so it cannot fail the key save that triggered it."""
        result = agy_cli.reconcile_api_key_mode(cls.gemini_key_present())
        if result.startswith('error'):
            legacy_log('workspace', f'[antigravity] settings.json: {result}',
                       file=sys.stderr)
        return result

    @classmethod
    def public_view(cls):
        """Masked view for the UI — reports set/unset + a last-4 hint, NEVER the
        key itself (same idea as WebhookManager stripping hmac_secret)."""
        data = cls._read()
        out = {}
        for p in cls.ALLOWED:
            v = data.get(p)
            out[p] = {
                'set': bool(v),
                'hint': (f'…{v[-4:]}' if isinstance(v, str) and len(v) >= 4 else ''),
            }
        return out

    @classmethod
    def env_overlay(cls):
        """{VAR: value} for the keys the user has set — applied over the pod env
        at every CLI spawn (Build tab tmux + Hypervisor subprocess)."""
        data = cls._read()
        return {p: data[p] for p in cls.ALLOWED
                if isinstance(data.get(p), str) and data[p].strip()}


def _resolve_user_settings_file(env=None):
    """`$KC_USER_SETTINGS_FILE`, else `user-settings.json` beside the provider
    key store. Deriving it from the key store's directory means every test run
    that already redirects $KC_PROVIDER_KEYS_FILE (the Makefile does) also
    redirects this file, so no test can read or overwrite the user's choice."""
    src = os.environ if env is None else env
    explicit = (src.get('KC_USER_SETTINGS_FILE') or '').strip()
    if explicit:
        return explicit
    return os.path.join(os.path.dirname(_resolve_provider_keys_file(src)),
                        'user-settings.json')


class UserPreferencesManager:
    """The workspace owner's own settings that are not secrets (#958).

    Today one value: the DEFAULT AGENT. A workspace has one owner, so "per
    user" is per workspace, stored on the PVC so it survives reloads and pod
    restarts. It only ever narrows the operator's choice: the chart's
    `assistant.default` (KC_DEFAULT_ASSISTANT) is the starting point, and
    clearing the preference returns to it. New workspaces have no preference
    file, so they still start on Claude.
    """

    FILE = _resolve_user_settings_file()

    @classmethod
    def _read(cls):
        try:
            with open(cls.FILE) as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    @classmethod
    def _write(cls, data):
        os.makedirs(os.path.dirname(cls.FILE), mode=0o700, exist_ok=True)
        tmp = cls.FILE + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(data, f, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, cls.FILE)

    @classmethod
    def default_assistant(cls):
        """The stored default agent id, or '' when the user has not chosen."""
        v = cls._read().get('default_assistant')
        return v if isinstance(v, str) and v in runtimes.RUNTIMES else ''

    @classmethod
    def set_default_assistant(cls, assistant):
        """Store (or, with '', clear) the default agent. Returns (ok, error).
        Only an agent this workspace lists may be chosen; one that is listed
        but not ready (#702) is refused with what it needs, because a default
        that cannot run would silently fall back on every launch."""
        assistant = (assistant or '').strip()
        data = cls._read()
        if not assistant:
            data.pop('default_assistant', None)
            cls._write(data)
            return True, None
        listed = {a['id']: a for a in ClaudeTaskManager.available_assistants()}
        entry = listed.get(assistant)
        if entry is None:
            return False, f'{assistant!r} is not available in this workspace'
        if not entry.get('ready', True):
            return False, ClaudeTaskManager.assistant_not_ready_error(assistant) \
                or f'{assistant!r} is not ready'
        data['default_assistant'] = assistant
        cls._write(data)
        return True, None

    @classmethod
    def public_view(cls):
        """What Settings shows: the user's pick, the agent that is actually
        the default right now, and the operator's starting point."""
        listed = ClaudeTaskManager.available_assistants()
        effective = next((a['id'] for a in listed if a.get('default')), 'claude')
        return {'default_assistant': cls.default_assistant(),
                'effective': effective,
                'workspace_default': WORKSPACE_DEFAULT_ASSISTANT}

    @classmethod
    def voice_settings(cls):
        return voice_runtime.normalize_voice_settings(cls._read().get('voice'))

    @classmethod
    def set_voice_settings(cls, patch):
        data = cls._read()
        current = data.get('voice') if isinstance(data.get('voice'), dict) else {}
        merged, err = voice_runtime.validate_voice_settings_patch(patch, current)
        if err is not None:
            return False, err
        data['voice'] = merged
        cls._write(data)
        return True, None

    @classmethod
    def voice_public_view(cls):
        cfg = cls.voice_settings()
        return voice_runtime.build_voice_public_view(
            cfg, stt=SpeechTranscriber.resolved_target(settings=cfg),
            openai_key=SpeechTranscriber.api_key(),
            gemini_key=SpeechTranscriber.gemini_api_key(),
            readonly=READONLY_MODE)


class SpeechTranscriber:
    """Server-side speech-to-text (#396, #1066 slice 2): loopback local Whisper
    or OpenAI Cloud, delegated to voice_runtime.transcribe_audio."""

    API_URL = os.environ.get(
        'HYPERVISOR_STT_URL', 'https://api.openai.com/v1/audio/transcriptions')
    MODEL = os.environ.get('HYPERVISOR_STT_MODEL', 'whisper-1')
    MAX_AUDIO_BYTES = 25 * 1024 * 1024
    _EXT = {
        'audio/m4a': 'm4a', 'audio/x-m4a': 'm4a', 'audio/mp4': 'm4a',
        'audio/aac': 'aac', 'audio/mpeg': 'mp3', 'audio/mp3': 'mp3',
        'audio/wav': 'wav', 'audio/x-wav': 'wav', 'audio/webm': 'webm',
        'audio/ogg': 'ogg', 'audio/flac': 'flac',
    }

    @classmethod
    def _provider_key(cls, env_var):
        key = ProviderKeysManager.env_overlay().get(env_var)
        return key or os.environ.get(env_var, '').strip() or None

    @classmethod
    def api_key(cls):
        return cls._provider_key('OPENAI_API_KEY')

    @classmethod
    def gemini_api_key(cls):
        return cls._provider_key('GEMINI_API_KEY')

    @classmethod
    def resolved_target(cls, settings=None):
        cfg = settings if settings is not None else UserPreferencesManager.voice_settings()
        return voice_runtime.resolve_stt_target(
            cfg, openai_key=cls.api_key(), env=os.environ,
            class_api_url=cls.API_URL, class_model=cls.MODEL)

    @classmethod
    def available(cls):
        return bool(cls.resolved_target()['available'])

    @classmethod
    def transcribe(cls, audio, content_type='application/octet-stream', filename=None):
        return voice_runtime.transcribe_audio(
            audio, target=cls.resolved_target(), content_type=content_type,
            filename=filename, ext_map=cls._EXT, api_key=cls.api_key(),
            urlopen=urllib.request.urlopen)


class GatewayCredentialsManager:
    """Per-workspace messaging-provider credentials (issue #329), persisted on
    the PVC and read by the WhatsApp adapter at construction so saving new creds
    hot-swaps the live provider — no pod restart. Same discipline as
    ProviderKeysManager (one JSON on the PVC, atomic 0600 write, redacted public
    view) but the field set is DRIVEN by the provider registry (issue #328): a
    provider's spec declares which fields exist and which are secret, so this
    store never hardcodes provider knowledge.

    Stored shape: {"provider_id": "twilio", "creds": {<field_key>: value, ...}}.
    `creds` is flat and keyed by the provider spec's field_keys() (credential
    fields + the sender field), so it drops straight into build_provider().
    """

    CREDS_FILE = '/home/dev/.claude-tasks/gateway-credentials.json'

    @classmethod
    def _read(cls):
        try:
            with open(cls.CREDS_FILE) as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    @classmethod
    def _write(cls, data):
        os.makedirs(os.path.dirname(cls.CREDS_FILE), mode=0o700, exist_ok=True)
        tmp = cls.CREDS_FILE + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(data, f, indent=2)
        os.chmod(tmp, 0o600)
        # os.replace is atomic on both POSIX and Windows (os.rename raises on
        # Windows when the target exists), so re-saving credentials never fails.
        os.replace(tmp, cls.CREDS_FILE)

    @staticmethod
    def _spec(provider_id):
        """The provider spec from the registry, or None if unknown/unavailable."""
        if gw_get_provider_spec is None:
            return None
        return gw_get_provider_spec(provider_id)

    @classmethod
    def get_raw(cls):
        """The stored {provider_id, creds} incl. secret values, or None when the
        channel is unconfigured. The ONLY getter that returns secrets — read by
        _build_gateway_adapter() at construction, never logged or returned to a
        client."""
        data = cls._read()
        pid = data.get('provider_id')
        if not pid:
            return None
        creds = data.get('creds')
        return {'provider_id': pid, 'creds': creds if isinstance(creds, dict) else {}}

    @classmethod
    def set(cls, provider_id, creds, sender_number=None):
        """Persist provider + creds. Validates the provider against the registry,
        keeps only fields the spec declares (allowlist), folds sender_number into
        its spec field, normalizes fields whose spec declares a `format` (the
        Twilio sender coerces to `whatsapp:+E164` or the save is REJECTED —
        issue #458: a malformed sender used to save fine, keep Test-connection
        green, then 400 every outbound send), and preserves an existing secret
        when the incoming value is blank AND the provider is unchanged (so the
        form needn't re-enter a masked secret). Switching providers starts
        fresh. Returns (ok, err); on err nothing is written."""
        provider_id = (provider_id or '').strip().lower()
        spec = cls._spec(provider_id)
        if spec is None:
            return False, 'unknown provider'
        incoming = dict(creds) if isinstance(creds, dict) else {}
        if sender_number is not None:
            incoming[spec.sender_field.key] = sender_number
        allowed = set(spec.field_keys())
        normalizers = {}
        if gw_get_field_normalizer is not None:
            for f in list(spec.credential_fields) + [spec.sender_field]:
                fn = gw_get_field_normalizer(getattr(f, 'format', ''))
                if fn is not None:
                    normalizers[f.key] = (f.label, fn)
        prev = cls._read()
        same_provider = prev.get('provider_id') == provider_id
        prev_creds = prev.get('creds') if isinstance(prev.get('creds'), dict) else {}
        out = {}
        for key in allowed:
            val = incoming.get(key)
            if isinstance(val, str) and val.strip():
                val = val.strip()
                if key in normalizers:
                    label, fn = normalizers[key]
                    val, norm_err = fn(val)
                    if norm_err:
                        return False, f'{label} {norm_err}'
                out[key] = val
            elif same_provider and isinstance(prev_creds.get(key), str) and prev_creds[key]:
                # Blank/absent on update → keep the previously-stored value.
                out[key] = prev_creds[key]
        cls._write({'provider_id': provider_id, 'creds': out})
        return True, None

    @classmethod
    def clear(cls):
        """Remove the store — disables the channel (adapter falls back to env).
        Idempotent."""
        try:
            os.remove(cls.CREDS_FILE)
        except OSError:
            pass
        return True

    @classmethod
    def public_view(cls):
        """Redacted view for the UI, spec-driven. Per declared field: `set` bool
        always; secret fields add a last-4 `hint` and NEVER the value; non-secret
        identifiers (account SID, verify token, sender number) may include
        `value`. Empty store → {configured: false}."""
        data = cls._read()
        pid = data.get('provider_id')
        spec = cls._spec(pid) if pid else None
        if not pid or spec is None:
            return {'configured': False, 'provider_id': None, 'fields': {}}
        creds = data.get('creds') if isinstance(data.get('creds'), dict) else {}
        fields = {}
        for f in list(spec.credential_fields) + [spec.sender_field]:
            v = creds.get(f.key)
            is_set = isinstance(v, str) and bool(v)
            entry = {'set': is_set}
            if f.secret:
                entry['hint'] = (f'…{v[-4:]}' if is_set and len(v) >= 4 else '')
            elif is_set:
                entry['value'] = v
            fields[f.key] = entry
        return {
            'configured': True,
            'provider_id': pid,
            'sender_field': spec.sender_field.key,
            'fields': fields,
        }

    @classmethod
    def validate_stored(cls):
        """Test-connection over the stored creds: build the provider and probe it
        WITHOUT sending to a real user. Returns (ok, detail); detail never
        contains secret material."""
        raw = cls.get_raw()
        if raw is None:
            return False, 'no credentials configured'
        if gw_build_provider is None:
            return False, 'gateway unavailable'
        try:
            provider = gw_build_provider(raw['provider_id'], raw['creds'])
        except ValueError:
            return False, 'unknown provider'
        return provider.validate()


class SubscriptionStatusManager:
    """Read-only view of subscription-based CLI logins (Claude Max/Pro OAuth,
    Codex ChatGPT OAuth) so the Settings UI can show "logged in via subscription"
    next to the pasted-API-key rows (ProviderKeysManager). Two rules, mirroring
    ProviderKeysManager.public_view():
      * status is read from the credential file (cheap, no subprocess on every
        poll, and richer — gives plan + expiry). Logout shells out to the CLI's
        own subcommand so cleanup stays authoritative.
      * NEVER return the token / refresh token / raw JWT — only derived,
        non-secret fields (plan, expiry, expired-flag).
    """

    CLAUDE_CREDS = os.path.expanduser('~/.claude/.credentials.json')
    CODEX_AUTH = os.path.expanduser('~/.codex/auth.json')

    # provider -> CLI logout argv. Only these providers may be logged out, and
    # only via the CLI's own subcommand (never by us rm-ing credential files).
    LOGOUT_CMDS = {
        'claude': ['claude', 'auth', 'logout'],
        'codex': ['codex', 'logout'],
    }

    @staticmethod
    def _load_json(path):
        try:
            with open(path) as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError):
            return None

    @classmethod
    def _claude_status(cls):
        data = cls._load_json(cls.CLAUDE_CREDS) or {}
        oauth = data.get('claudeAiOauth')
        if not isinstance(oauth, dict) or not oauth.get('accessToken'):
            return {'logged_in': False}
        expires_at = oauth.get('expiresAt')
        expires_at = expires_at if isinstance(expires_at, (int, float)) else None
        # A pasted ANTHROPIC_API_KEY (user overlay or pod env) takes precedence
        # over the subscription at spawn — surface that so the UI can explain it.
        overridden = ('ANTHROPIC_API_KEY' in ProviderKeysManager.env_overlay()
                      or bool(os.environ.get('ANTHROPIC_API_KEY')))
        return {
            'logged_in': True,
            'kind': 'subscription',
            'plan': oauth.get('subscriptionType') or '',
            'expires_at': expires_at,
            'expired': bool(expires_at is not None and expires_at < time.time() * 1000),
            # Whether Claude Code can renew the access token by itself (#1142).
            # An expired token it can refresh is routine; one it cannot means
            # the user has to sign in again. A boolean, never the token.
            'refreshable': bool(oauth.get('refreshToken')),
            'overridden_by_key': overridden,
        }

    @classmethod
    def _codex_status(cls):
        # ~/.codex/auth.json is absent until `codex login`. A `tokens` object
        # means ChatGPT OAuth (subscription); an OPENAI_API_KEY-only file is an
        # api-key login, not a subscription.
        if not shutil.which('codex'):
            return {'logged_in': False, 'available': False}
        data = cls._load_json(cls.CODEX_AUTH)
        if not isinstance(data, dict):
            return {'logged_in': False}
        if isinstance(data.get('tokens'), dict) and data['tokens']:
            return {'logged_in': True, 'kind': 'subscription', 'plan': 'ChatGPT'}
        if data.get('OPENAI_API_KEY'):
            return {'logged_in': True, 'kind': 'api_key'}
        return {'logged_in': False}

    @classmethod
    def _antigravity_status(cls):
        """Antigravity's two logins (#958). `logged_in` is the Google sign-in,
        read by asking agy (agy_cli.google_status — cached, since it is a
        subprocess); `api_key` says whether a Gemini key is configured, which
        takes precedence over the sign-in at run time, exactly as a pasted
        ANTHROPIC_API_KEY does over a Claude subscription."""
        if not shutil.which('agy'):
            return {'logged_in': False, 'available': False}
        st = agy_cli.google_status()
        key = ProviderKeysManager.gemini_key_present()
        out = {'logged_in': bool(st.get('logged_in')), 'available': True,
               'kind': 'google', 'api_key': key,
               'overridden_by_key': key and bool(st.get('logged_in')),
               # agy cannot sign out headlessly (`/logout` is refused in
               # print mode), so the UI offers instructions, not a button.
               'can_logout': False}
        if st.get('unknown'):
            out['unknown'] = True
        return out

    @classmethod
    def public_view(cls):
        """Masked status for the UI — never includes any token material."""
        return {
            'claude': cls._claude_status(),
            'codex': cls._codex_status(),
            'antigravity': cls._antigravity_status(),
        }

    @classmethod
    def antigravity_credential_present(cls):
        """True when an agy turn started now has a credential to use: a Gemini
        API key, or a Google sign-in."""
        if ProviderKeysManager.gemini_key_present():
            return True
        return bool(cls._antigravity_status().get('logged_in'))

    @classmethod
    def claude_credential_present(cls):
        """True when a Claude session spawned right now would have SOME working
        credential — a non-expired subscription OAuth login, or a pasted/env
        ANTHROPIC_API_KEY. The onboarding first-win build is gated on this
        (#494): with no credential we surface a "connect Claude" prompt instead
        of firing a task that dies with a raw provider error. Mirrors the auth
        precedence at spawn (subscription oauth, else the env/overlay API key)."""
        st = cls._claude_status()
        if st.get('logged_in') and not st.get('expired'):
            return True
        if 'ANTHROPIC_API_KEY' in ProviderKeysManager.env_overlay():
            return True
        return bool(os.environ.get('ANTHROPIC_API_KEY'))

    #: agy refuses `/logout` in print mode and has no logout subcommand
    #: (agy 1.5.15), so this is the only honest answer the API can give.
    ANTIGRAVITY_LOGOUT_HELP = (
        'Antigravity cannot sign out from Settings: agy only signs out from '
        'its own terminal UI. Open the workspace terminal, run agy, type '
        '/logout and press Enter.')

    @classmethod
    def logout(cls, provider):
        if provider == 'antigravity':
            return False, cls.ANTIGRAVITY_LOGOUT_HELP
        argv = cls.LOGOUT_CMDS.get(provider)
        if not argv:
            return False, 'unknown provider'
        if not shutil.which(argv[0]):
            return False, f'{argv[0]} not available'
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=30)
        except (subprocess.SubprocessError, OSError) as e:
            return False, str(e)[:200]
        if proc.returncode != 0:
            return False, (proc.stderr or proc.stdout or 'logout failed').strip()[:200]
        return True, None

