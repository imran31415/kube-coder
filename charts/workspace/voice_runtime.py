"""Voice runtime helpers for Walkie-Talkie (issue #1066, Slice 2).

Pure-stdlib module covering two opt-in voice upgrades:

1. **Loopback-guarded local Whisper STT** (e.g. ``whisper.cpp`` server exposing
   ``/v1/audio/transcriptions`` or ``/inference``): validates that every local
   STT target resolves to a loopback address (``localhost``, ``127.0.0.0/8``,
   ``::1``), blocks HTTP redirects so a local endpoint cannot bounce requests
   to cloud metadata or external hosts, never forwards cloud API keys to local
   endpoints, and supports a short TCP reachability probe for Settings.

2. **Opt-in Realtime Voice session minting + curated tool bridge** (OpenAI
   Realtime via WebRTC and Gemini Live via WebSocket): mints short-lived
   ephemeral client credentials on the server so long-lived ``OPENAI_API_KEY`` /
   ``GEMINI_API_KEY`` secrets never reach the browser, and exposes a strict
   allowlist of kube-coder dashboard + memory tools (with ``READONLY_MODE``
   enforcement and explicit two-step confirmation for destructive actions).
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import ipaddress
import json
import os
import socket
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple


STT_MODES = ('auto', 'local', 'cloud')
REALTIME_PROVIDERS = ('openai', 'gemini')

DEFAULT_CLOUD_STT_URL = 'https://api.openai.com/v1/audio/transcriptions'
DEFAULT_LOCAL_STT_URL = 'http://127.0.0.1:8178/v1/audio/transcriptions'
DEFAULT_STT_MODEL = 'whisper-1'

DEFAULT_OPENAI_REALTIME_MODEL = 'gpt-4o-realtime-preview'
DEFAULT_OPENAI_REALTIME_VOICE = 'alloy'
OPENAI_REALTIME_VOICES = (
    'alloy', 'ash', 'ballad', 'coral', 'echo', 'sage', 'shimmer', 'verse',
)

DEFAULT_GEMINI_LIVE_MODEL = 'models/gemini-2.5-flash-native-audio-preview-12-2025'
DEFAULT_GEMINI_LIVE_VOICE = 'Aoede'
GEMINI_LIVE_VOICES = ('Aoede', 'Charon', 'Fenrir', 'Kore', 'Puck')

OPENAI_REALTIME_SESSIONS_URL = 'https://api.openai.com/v1/realtime/sessions'
OPENAI_REALTIME_SDP_BASE = 'https://api.openai.com/v1/realtime'
GEMINI_AUTH_TOKENS_URL = (
    'https://generativelanguage.googleapis.com/v1alpha/auth_tokens'
)
GEMINI_LIVE_WS_URL = (
    'wss://generativelanguage.googleapis.com/ws/'
    'google.ai.generativelanguage.v1alpha.'
    'GenerativeService.BidiGenerateContentConstrained'
)


# ── Loopback SSRF guard for local Whisper STT ────────────────────────────────


def is_loopback_host(host: Optional[str]) -> bool:
    """Return True iff *host* is strictly a loopback literal or ``localhost``.

    Rejects wildcard bindings (``0.0.0.0``, ``::``), link-local metadata IPs
    (``169.254.169.254``), RFC1918 LAN addresses, and arbitrary DNS names.
    """
    if not host or not isinstance(host, str):
        return False
    h = host.strip().lower()
    if not h or any(c.isspace() or ord(c) < 32 for c in h):
        return False
    # Strip IPv6 brackets if passed raw.
    if h.startswith('[') and h.endswith(']'):
        h = h[1:-1]
    if h.rstrip('.') == 'localhost':
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    return bool(ip.is_loopback)


def normalize_and_validate_loopback_stt_url(
    raw_url: str,
) -> Tuple[Optional[str], Optional[str]]:
    """Validate and normalize a local Whisper STT URL.

    Accepts either an OpenAI-style base URL (``http://127.0.0.1:8178`` or
    ``http://127.0.0.1:8178/v1``) or a full transcription endpoint path
    (``http://127.0.0.1:8178/v1/audio/transcriptions`` or ``/inference``).

    Returns ``(normalized_url, None)`` or ``(None, error_message)``.
    """
    if not isinstance(raw_url, str) or not raw_url.strip():
        return None, 'Local STT URL is required.'
    url = raw_url.strip()
    if any(ord(c) < 32 for c in url):
        return None, 'Local STT URL contains invalid control characters.'

    parsed = urllib.parse.urlsplit(url)
    scheme = (parsed.scheme or '').lower()
    if scheme not in ('http', 'https'):
        return None, 'Local STT URL must use http:// or https://.'
    if parsed.username is not None or parsed.password is not None:
        return None, 'Local STT URL must not embed credentials.'
    if parsed.query or parsed.fragment:
        return None, 'Local STT URL must not include a query string or fragment.'
    if not parsed.hostname or not is_loopback_host(parsed.hostname):
        return (
            None,
            'Local STT URL must target a loopback address '
            '(localhost, 127.0.0.1, or ::1).',
        )
    try:
        port = parsed.port
    except ValueError:
        return None, 'Local STT URL has an invalid port.'
    if port is not None and not (1 <= port <= 65535):
        return None, 'Local STT URL port must be between 1 and 65535.'

    path = parsed.path or ''
    stripped_path = path.rstrip('/')
    if stripped_path in ('', '/v1', '/v1/audio'):
        path = '/v1/audio/transcriptions'

    host_part = parsed.hostname
    if ':' in host_part:
        host_part = f'[{host_part}]'
    netloc = f'{host_part}:{port}' if port is not None else host_part
    normalized = urllib.parse.urlunsplit((scheme, netloc, path, '', ''))
    return normalized, None


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Block HTTP 3xx redirects so a loopback service cannot SSRF-bounce."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            'Redirects are disabled for local loopback STT requests',
            headers,
            fp,
        )


def open_loopback_request(
    req: urllib.request.Request,
    *,
    timeout: float = 60.0,
    opener_factory: Optional[Callable[[], Any]] = None,
):
    """Execute a validated loopback HTTP request with redirects disabled."""
    normalized, err = normalize_and_validate_loopback_stt_url(req.full_url)
    if err is not None:
        raise ValueError(err)
    if opener_factory is not None:
        opener = opener_factory()
    else:
        opener = urllib.request.build_opener(NoRedirectHandler())
    return opener.open(req, timeout=timeout)


def probe_loopback_stt(
    raw_url: str,
    *,
    timeout: float = 2.0,
    connect_fn: Callable[..., Any] = socket.create_connection,
) -> Dict[str, Any]:
    """Check whether a loopback Whisper STT endpoint is listening."""
    normalized, err = normalize_and_validate_loopback_stt_url(raw_url)
    if err is not None or normalized is None:
        return {'ok': False, 'reachable': False, 'error': err or 'Invalid URL'}
    parsed = urllib.parse.urlsplit(normalized)
    host = parsed.hostname or '127.0.0.1'
    port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    try:
        sock = connect_fn((host, port), timeout=timeout)
        with contextlib.suppress(OSError):
            sock.close()
    except OSError as exc:
        return {
            'ok': False,
            'reachable': False,
            'url': normalized,
            'error': f'Could not connect to {host}:{port} ({exc})',
        }
    return {
        'ok': True,
        'reachable': True,
        'url': normalized,
    }


# ── Voice settings normalization & STT resolution ────────────────────────────


def default_voice_settings(
    env: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    e = os.environ if env is None else env
    return {
        'stt_mode': 'auto',
        'local_stt_url': '',
        'local_stt_model': (e.get('HYPERVISOR_STT_MODEL') or DEFAULT_STT_MODEL).strip() or DEFAULT_STT_MODEL,
        'realtime_enabled': False,
        'realtime_provider': 'openai',
        'realtime_voice': DEFAULT_OPENAI_REALTIME_VOICE,
        'realtime_model': '',
    }


def normalize_voice_settings(
    raw: Optional[Mapping[str, Any]],
    *,
    env: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """Return a clean, fully-populated voice settings dict."""
    base = default_voice_settings(env=env)
    if not isinstance(raw, Mapping):
        return base

    stt_mode = raw.get('stt_mode')
    if isinstance(stt_mode, str) and stt_mode in STT_MODES:
        base['stt_mode'] = stt_mode

    local_url = raw.get('local_stt_url')
    if isinstance(local_url, str) and local_url.strip():
        norm, err = normalize_and_validate_loopback_stt_url(local_url)
        if err is None and norm:
            base['local_stt_url'] = norm

    local_model = raw.get('local_stt_model')
    if isinstance(local_model, str) and local_model.strip():
        base['local_stt_model'] = local_model.strip()[:80]

    if isinstance(raw.get('realtime_enabled'), bool):
        base['realtime_enabled'] = raw['realtime_enabled']

    provider = raw.get('realtime_provider')
    if isinstance(provider, str) and provider in REALTIME_PROVIDERS:
        base['realtime_provider'] = provider

    voice = raw.get('realtime_voice')
    if isinstance(voice, str) and voice.strip():
        base['realtime_voice'] = voice.strip()[:40]
    elif base['realtime_provider'] == 'gemini':
        base['realtime_voice'] = DEFAULT_GEMINI_LIVE_VOICE

    model = raw.get('realtime_model')
    if isinstance(model, str):
        base['realtime_model'] = model.strip()[:120]

    return base


def validate_voice_settings_patch(
    patch: Any,
    current: Mapping[str, Any],
    *,
    env: Optional[Mapping[str, str]] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Validate an incoming JSON patch for ``POST /api/settings/voice``."""
    if not isinstance(patch, Mapping):
        return None, 'Settings payload must be a JSON object.'

    merged = normalize_voice_settings(current, env=env)

    if 'stt_mode' in patch:
        val = patch['stt_mode']
        if not isinstance(val, str) or val not in STT_MODES:
            return None, f'stt_mode must be one of: {", ".join(STT_MODES)}.'
        merged['stt_mode'] = val

    if 'local_stt_url' in patch:
        val = patch['local_stt_url']
        if val is None or (isinstance(val, str) and not val.strip()):
            merged['local_stt_url'] = ''
        elif not isinstance(val, str):
            return None, 'local_stt_url must be a string.'
        else:
            norm, err = normalize_and_validate_loopback_stt_url(val)
            if err is not None:
                return None, err
            merged['local_stt_url'] = norm

    if 'local_stt_model' in patch:
        val = patch['local_stt_model']
        if val is None or (isinstance(val, str) and not val.strip()):
            merged['local_stt_model'] = DEFAULT_STT_MODEL
        elif not isinstance(val, str):
            return None, 'local_stt_model must be a string.'
        else:
            merged['local_stt_model'] = val.strip()[:80]

    if 'realtime_enabled' in patch:
        val = patch['realtime_enabled']
        if not isinstance(val, bool):
            return None, 'realtime_enabled must be a boolean.'
        merged['realtime_enabled'] = val

    if 'realtime_provider' in patch:
        val = patch['realtime_provider']
        if not isinstance(val, str) or val not in REALTIME_PROVIDERS:
            return None, f'realtime_provider must be one of: {", ".join(REALTIME_PROVIDERS)}.'
        prev_provider = merged['realtime_provider']
        merged['realtime_provider'] = val
        # Reset voice to provider default when switching provider without an explicit voice.
        if val != prev_provider and 'realtime_voice' not in patch:
            merged['realtime_voice'] = (
                DEFAULT_GEMINI_LIVE_VOICE if val == 'gemini'
                else DEFAULT_OPENAI_REALTIME_VOICE
            )

    if 'realtime_voice' in patch:
        val = patch['realtime_voice']
        if val is None or (isinstance(val, str) and not val.strip()):
            merged['realtime_voice'] = (
                DEFAULT_GEMINI_LIVE_VOICE if merged['realtime_provider'] == 'gemini'
                else DEFAULT_OPENAI_REALTIME_VOICE
            )
        elif not isinstance(val, str):
            return None, 'realtime_voice must be a string.'
        else:
            merged['realtime_voice'] = val.strip()[:40]

    if 'realtime_model' in patch:
        val = patch['realtime_model']
        if val is None:
            merged['realtime_model'] = ''
        elif not isinstance(val, str):
            return None, 'realtime_model must be a string.'
        else:
            merged['realtime_model'] = val.strip()[:120]

    return merged, None


def _env_loopback_stt_url(
    env: Mapping[str, str],
    class_api_url: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Return a validated loopback URL from env, if configured.

    Checks ``HYPERVISOR_STT_BASE_URL`` first (explicit local/OpenAI-compatible
    base URL) and then ``HYPERVISOR_STT_URL`` / ``class_api_url`` when it
    points at a loopback host.
    """
    base_url = (env.get('HYPERVISOR_STT_BASE_URL') or '').strip()
    if base_url:
        return normalize_and_validate_loopback_stt_url(base_url)
    candidate = (env.get('HYPERVISOR_STT_URL') or class_api_url or '').strip()
    if candidate:
        parsed = urllib.parse.urlsplit(candidate)
        if parsed.hostname and is_loopback_host(parsed.hostname):
            return normalize_and_validate_loopback_stt_url(candidate)
    return None, None


def resolve_stt_target(
    settings: Mapping[str, Any],
    *,
    openai_key: Optional[str],
    env: Optional[Mapping[str, str]] = None,
    class_api_url: Optional[str] = None,
    class_model: Optional[str] = None,
) -> Dict[str, Any]:
    """Resolve which STT backend (loopback local vs. cloud OpenAI) is active."""
    e = os.environ if env is None else env
    cfg = normalize_voice_settings(settings, env=e)
    mode = cfg['stt_mode']
    env_local_url, env_local_err = _env_loopback_stt_url(e, class_api_url=class_api_url)
    user_local_url = cfg['local_stt_url']
    model = (
        cfg['local_stt_model']
        or (class_model or '').strip()
        or (e.get('HYPERVISOR_STT_MODEL') or DEFAULT_STT_MODEL).strip()
        or DEFAULT_STT_MODEL
    )

    if mode == 'local':
        raw_local = user_local_url or env_local_url or DEFAULT_LOCAL_STT_URL
        norm, err = normalize_and_validate_loopback_stt_url(raw_local)
        if err is not None or not norm:
            return {
                'effective_mode': 'local',
                'available': False,
                'url': '',
                'model': model,
                'send_auth': False,
                'loopback_guarded': True,
                'error': err or env_local_err or 'Invalid local STT URL.',
            }
        return {
            'effective_mode': 'local',
            'available': True,
            'url': norm,
            'model': model,
            'send_auth': False,
            'loopback_guarded': True,
            'error': None,
        }

    if mode == 'auto':
        if user_local_url:
            return {
                'effective_mode': 'local',
                'available': True,
                'url': user_local_url,
                'model': model,
                'send_auth': False,
                'loopback_guarded': True,
                'error': None,
            }
        if env_local_url:
            return {
                'effective_mode': 'local',
                'available': True,
                'url': env_local_url,
                'model': model,
                'send_auth': False,
                'loopback_guarded': True,
                'error': None,
            }
        if env_local_err:
            # HYPERVISOR_STT_BASE_URL was set to a non-loopback URL — refuse
            # rather than silently exfiltrating audio to an arbitrary host.
            return {
                'effective_mode': 'local',
                'available': False,
                'url': '',
                'model': model,
                'send_auth': False,
                'loopback_guarded': True,
                'error': env_local_err,
            }

    # Cloud mode (explicit or auto fallback when no local URL is configured).
    cloud_url = (
        (class_api_url or '').strip()
        or (e.get('HYPERVISOR_STT_URL') or '').strip()
        or DEFAULT_CLOUD_STT_URL
    )
    cloud_model = (
        (class_model or '').strip()
        or (e.get('HYPERVISOR_STT_MODEL') or '').strip()
        or DEFAULT_STT_MODEL
    )
    return {
        'effective_mode': 'cloud',
        'available': bool(openai_key),
        'url': cloud_url,
        'model': cloud_model,
        'send_auth': True,
        'loopback_guarded': False,
        'error': None,
    }


def _read_http_error_detail(exc: urllib.error.HTTPError) -> str:
    """Safely extract up to 300 chars from an HTTPError body."""
    try:
        return exc.read().decode('utf-8', 'replace')[:300]
    except (OSError, ValueError):
        return ''


def transcribe_audio(
    audio: bytes,
    *,
    target: Mapping[str, Any],
    content_type: str = 'application/octet-stream',
    filename: Optional[str] = None,
    ext_map: Mapping[str, str] = (),
    api_key: Optional[str] = None,
    urlopen: Callable[..., Any] = urllib.request.urlopen,
) -> Tuple[Optional[str], Optional[Tuple[int, str]]]:
    """POST multipart audio to a resolved loopback or cloud Whisper target."""
    if not target.get('available'):
        if target.get('error'):
            return None, (400, str(target['error']))
        return None, (
            503,
            'No speech-to-text provider is configured — set an OpenAI API key '
            'under Settings → Provider keys (or OPENAI_API_KEY in the pod '
            'env), or enable Local Whisper under Settings → Providers → Voice.',
        )
    if not filename:
        ext = ext_map.get(content_type, 'm4a') if isinstance(ext_map, Mapping) else 'm4a'
        filename = f'audio.{ext}'
    boundary = uuid.uuid4().hex
    parts = [
        (
            f'--{boundary}\r\n'
            'Content-Disposition: form-data; name="model"\r\n\r\n'
            f'{target["model"]}\r\n'
        ).encode(),
        (
            f'--{boundary}\r\n'
            'Content-Disposition: form-data; name="file"; '
            f'filename="{filename}"\r\n'
            f'Content-Type: {content_type}\r\n\r\n'
        ).encode(),
        audio,
        f'\r\n--{boundary}--\r\n'.encode(),
    ]
    headers = {'Content-Type': f'multipart/form-data; boundary={boundary}'}
    if target.get('send_auth') and api_key:
        headers['Authorization'] = f'Bearer {api_key}'
    req = urllib.request.Request(
        target['url'], data=b''.join(parts), method='POST', headers=headers,
    )
    try:
        if target.get('loopback_guarded'):
            with open_loopback_request(req, timeout=60) as resp:
                data = json.loads(resp.read().decode('utf-8'))
        else:
            with urlopen(req, timeout=60) as resp:
                data = json.loads(resp.read().decode('utf-8'))
    except ValueError as exc:
        return None, (400, str(exc))
    except urllib.error.HTTPError as exc:
        detail = _read_http_error_detail(exc)
        return None, (502, f'transcription provider error ({exc.code}): {detail}')
    except Exception as exc:
        return None, (502, f'transcription request failed: {exc}')
    text = (data.get('text') or '').strip() if isinstance(data, dict) else ''
    return text, None


def build_voice_public_view(
    cfg: Mapping[str, Any],
    *,
    stt: Mapping[str, Any],
    openai_key: Optional[str],
    gemini_key: Optional[str],
    readonly: bool,
) -> Dict[str, Any]:
    """Assemble the redacted GET/POST /api/settings/voice response payload."""
    rt = realtime_status(cfg, openai_key=openai_key, gemini_key=gemini_key)
    return {
        **cfg,
        'stt': {
            'effective_mode': stt['effective_mode'],
            'available': stt['available'],
            'url': stt['url'],
            'model': stt['model'],
            'loopback_guarded': stt['loopback_guarded'],
            'error': stt['error'],
            'default_local_url': DEFAULT_LOCAL_STT_URL,
        },
        'realtime': rt,
        'readOnly': bool(readonly),
    }


def realtime_status(
    settings: Mapping[str, Any],
    *,
    openai_key: Optional[str],
    gemini_key: Optional[str],
    env: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """Summarize opt-in Realtime Voice availability without exposing secrets."""
    cfg = normalize_voice_settings(settings, env=env)
    provider = cfg['realtime_provider']
    providers = {
        'openai': {
            'ready': bool(openai_key),
            'needs': 'OPENAI_API_KEY',
            'default_model': (
                (os.environ if env is None else env).get(
                    'HYPERVISOR_REALTIME_OPENAI_MODEL',
                    DEFAULT_OPENAI_REALTIME_MODEL,
                )
                or DEFAULT_OPENAI_REALTIME_MODEL
            ),
            'voices': list(OPENAI_REALTIME_VOICES),
        },
        'gemini': {
            'ready': bool(gemini_key),
            'needs': 'GEMINI_API_KEY',
            'default_model': (
                (os.environ if env is None else env).get(
                    'HYPERVISOR_REALTIME_GEMINI_MODEL',
                    DEFAULT_GEMINI_LIVE_MODEL,
                )
                or DEFAULT_GEMINI_LIVE_MODEL
            ),
            'voices': list(GEMINI_LIVE_VOICES),
        },
    }
    selected = providers[provider]
    return {
        'enabled': bool(cfg['realtime_enabled']),
        'available': bool(cfg['realtime_enabled'] and selected['ready']),
        'provider': provider,
        'voice': cfg['realtime_voice'],
        'model': cfg['realtime_model'] or selected['default_model'],
        'providers': providers,
    }


# ── Realtime Voice instructions, curated tools & ephemeral token minting ─────


REALTIME_INSTRUCTIONS = (
    'You are the hands-free Walkie-Talkie voice controller for a kube-coder '
    'engineering workspace. Keep spoken replies concise (1 to 3 short sentences) '
    'with no markdown or code fences. Use the provided workspace tools to check '
    'live Build status, list projects, search or save workspace memory, switch '
    'the default assistant, or delegate coding work to the Hypervisor agent via '
    'send_to_hypervisor. Before stopping or killing any Build with stop_build, '
    'ALWAYS ask the user for explicit spoken confirmation and only pass '
    'confirmed=true after they confirm.'
)


REALTIME_TOOL_SPECS: List[Dict[str, Any]] = [
    {
        'name': 'get_workspace_status',
        'description': (
            'Get a concise live summary of running, waiting, and recent Builds, '
            'projects, and the active default assistant.'
        ),
        'parameters': {
            'type': 'object',
            'properties': {},
            'additionalProperties': False,
        },
    },
    {
        'name': 'list_builds',
        'description': 'List recent kube-coder Builds (tasks) with status, assistant, and prompt summary.',
        'parameters': {
            'type': 'object',
            'properties': {
                'status': {
                    'type': 'string',
                    'description': 'Optional filter: running, waiting, completed, parked, killed.',
                },
                'limit': {
                    'type': 'integer',
                    'description': 'Max number of builds to return (1-20, default 8).',
                },
            },
            'additionalProperties': False,
        },
    },
    {
        'name': 'list_projects',
        'description': 'List configured projects in this workspace.',
        'parameters': {
            'type': 'object',
            'properties': {},
            'additionalProperties': False,
        },
    },
    {
        'name': 'search_memory',
        'description': 'Search workspace memory for saved decisions, goals, notes, or context.',
        'parameters': {
            'type': 'object',
            'properties': {
                'query': {
                    'type': 'string',
                    'description': 'Search keywords or question.',
                },
                'limit': {
                    'type': 'integer',
                    'description': 'Max results (1-10, default 5).',
                },
            },
            'required': ['query'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'add_memory',
        'description': 'Save a decision, goal, or note to persistent workspace memory.',
        'parameters': {
            'type': 'object',
            'properties': {
                'namespace': {
                    'type': 'string',
                    'description': 'Namespace such as workspace.notes or project.<id>.decisions.',
                },
                'key': {
                    'type': 'string',
                    'description': 'Short kebab-case memory key.',
                },
                'value': {
                    'type': 'string',
                    'description': 'Content to remember.',
                },
                'tags': {
                    'type': 'string',
                    'description': 'Optional comma-separated tags (e.g. decision, voice).',
                },
            },
            'required': ['namespace', 'key', 'value'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'switch_assistant',
        'description': 'Switch the workspace default coding assistant (e.g. claude, codex, deepseek-harness, antigravity).',
        'parameters': {
            'type': 'object',
            'properties': {
                'assistant': {
                    'type': 'string',
                    'description': 'Assistant id to activate.',
                },
            },
            'required': ['assistant'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'stop_build',
        'description': (
            'Stop/kill a running or waiting Build. Destructive: call with '
            'confirmed=false first to inspect and ask the user for spoken '
            'confirmation, then call again with confirmed=true only after the '
            'user confirms.'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'task_id': {
                    'type': 'string',
                    'description': 'Task ID or name fragment to stop; omit to target the active build.',
                },
                'confirmed': {
                    'type': 'boolean',
                    'description': 'Must be true only after explicit spoken confirmation from the user.',
                },
            },
            'additionalProperties': False,
        },
    },
    {
        'name': 'send_to_hypervisor',
        'description': (
            'Forward a coding, debugging, file-editing, or multi-step engineering '
            'request to the Hypervisor agent thread in Walkie-Talkie.'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'message': {
                    'type': 'string',
                    'description': 'Clear instruction to send to the Hypervisor agent.',
                },
            },
            'required': ['message'],
            'additionalProperties': False,
        },
    },
]


def openai_realtime_tools() -> List[Dict[str, Any]]:
    return [
        {
            'type': 'function',
            'name': spec['name'],
            'description': spec['description'],
            'parameters': spec['parameters'],
        }
        for spec in REALTIME_TOOL_SPECS
    ]


def gemini_live_tools() -> List[Dict[str, Any]]:
    declarations = []
    for spec in REALTIME_TOOL_SPECS:
        params = dict(spec['parameters'])
        params.pop('additionalProperties', None)
        declarations.append({
            'name': spec['name'],
            'description': spec['description'],
            'parameters': params,
        })
    return [{'functionDeclarations': declarations}]


def mint_realtime_session(
    settings: Mapping[str, Any],
    *,
    openai_key: Optional[str],
    gemini_key: Optional[str],
    provider_override: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    urlopen: Callable[..., Any] = urllib.request.urlopen,
) -> Tuple[Optional[Dict[str, Any]], Optional[Tuple[int, str]]]:
    """Mint a short-lived ephemeral Realtime Voice session credential.

    Long-lived provider API keys stay strictly on the server.
    """
    e = os.environ if env is None else env
    cfg = normalize_voice_settings(settings, env=e)
    if not cfg['realtime_enabled']:
        return None, (
            403,
            'Realtime voice mode is disabled — enable it in Settings → Voice.',
        )

    provider = (provider_override or cfg['realtime_provider'] or 'openai').strip().lower()
    if provider not in REALTIME_PROVIDERS:
        return None, (400, f'Unsupported realtime voice provider: {provider!r}')

    if provider == 'openai':
        if not openai_key:
            return None, (
                503,
                'OpenAI Realtime requires OPENAI_API_KEY in Settings → Provider keys.',
            )
        model = (
            cfg['realtime_model']
            or e.get('HYPERVISOR_REALTIME_OPENAI_MODEL', DEFAULT_OPENAI_REALTIME_MODEL)
            or DEFAULT_OPENAI_REALTIME_MODEL
        )
        voice = (
            cfg['realtime_voice']
            if cfg['realtime_voice'] in OPENAI_REALTIME_VOICES
            else DEFAULT_OPENAI_REALTIME_VOICE
        )
        payload = {
            'model': model,
            'voice': voice,
            'instructions': REALTIME_INSTRUCTIONS,
            'modalities': ['audio', 'text'],
            'input_audio_transcription': {'model': 'whisper-1'},
            'turn_detection': {
                'type': 'server_vad',
                'create_response': True,
                'interrupt_response': True,
            },
            'tools': openai_realtime_tools(),
            'tool_choice': 'auto',
        }
        req = urllib.request.Request(
            OPENAI_REALTIME_SESSIONS_URL,
            data=json.dumps(payload).encode('utf-8'),
            method='POST',
            headers={
                'Authorization': f'Bearer {openai_key}',
                'Content-Type': 'application/json',
            },
        )
        try:
            with urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            detail = _read_http_error_detail(exc)
            return None, (502, f'OpenAI Realtime session error ({exc.code}): {detail}')
        except Exception as exc:
            return None, (502, f'OpenAI Realtime session request failed: {exc}')

        secret_obj = data.get('client_secret') if isinstance(data, dict) else None
        secret_val = (
            secret_obj.get('value')
            if isinstance(secret_obj, dict)
            else None
        )
        if not isinstance(secret_val, str) or not secret_val:
            return None, (502, 'OpenAI Realtime response did not include an ephemeral client_secret.')
        return {
            'provider': 'openai',
            'transport': 'webrtc',
            'model': model,
            'voice': voice,
            'client_secret': secret_val,
            'expires_at': secret_obj.get('expires_at') if isinstance(secret_obj, dict) else None,
            'sdp_url': f'{OPENAI_REALTIME_SDP_BASE}?model={urllib.parse.quote(model, safe="")}',
            'tools': openai_realtime_tools(),
        }, None

    # provider == 'gemini'
    if not gemini_key:
        return None, (
            503,
            'Gemini Live requires GEMINI_API_KEY in Settings → Provider keys.',
        )
    model = (
        cfg['realtime_model']
        or e.get('HYPERVISOR_REALTIME_GEMINI_MODEL', DEFAULT_GEMINI_LIVE_MODEL)
        or DEFAULT_GEMINI_LIVE_MODEL
    )
    if not model.startswith('models/'):
        model = f'models/{model}'
    voice = (
        cfg['realtime_voice']
        if cfg['realtime_voice'] in GEMINI_LIVE_VOICES
        else DEFAULT_GEMINI_LIVE_VOICE
    )
    now = _dt.datetime.now(_dt.timezone.utc)
    expire_iso = (now + _dt.timedelta(minutes=30)).strftime('%Y-%m-%dT%H:%M:%SZ')
    new_session_iso = (now + _dt.timedelta(minutes=2)).strftime('%Y-%m-%dT%H:%M:%SZ')

    setup_block = {
        'model': model,
        'generationConfig': {
            'responseModalities': ['AUDIO'],
            'speechConfig': {
                'voiceConfig': {
                    'prebuiltVoiceConfig': {'voiceName': voice},
                },
            },
        },
        'systemInstruction': {
            'parts': [{'text': REALTIME_INSTRUCTIONS}],
        },
        'tools': gemini_live_tools(),
    }
    token_req_body = {
        'uses': 1,
        'expireTime': expire_iso,
        'newSessionExpireTime': new_session_iso,
        'bidiGenerateContentSetup': setup_block,
    }
    req = urllib.request.Request(
        GEMINI_AUTH_TOKENS_URL,
        data=json.dumps(token_req_body).encode('utf-8'),
        method='POST',
        headers={
            'x-goog-api-key': gemini_key,
            'Content-Type': 'application/json',
        },
    )
    try:
        with urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        detail = _read_http_error_detail(exc)
        return None, (502, f'Gemini Live token error ({exc.code}): {detail}')
    except Exception as exc:
        return None, (502, f'Gemini Live token request failed: {exc}')

    token_name = data.get('name') if isinstance(data, dict) else None
    if not isinstance(token_name, str) or not token_name:
        return None, (502, 'Gemini Live response did not include an ephemeral token.')
    return {
        'provider': 'gemini',
        'transport': 'websocket',
        'model': model,
        'voice': voice,
        'ephemeral_token': token_name,
        'expires_at': expire_iso,
        'ws_url': GEMINI_LIVE_WS_URL,
        'setup': setup_block,
    }, None


# ── Curated Realtime Voice tool bridge ───────────────────────────────────────


class RealtimeToolBridge:
    """Executes the curated allowlist of kube-coder tools for Realtime Voice."""

    ALLOWED_TOOLS = frozenset(spec['name'] for spec in REALTIME_TOOL_SPECS)

    def __init__(
        self,
        *,
        list_tasks: Callable[[], List[Dict[str, Any]]],
        kill_task: Callable[[str], Any],
        list_projects: Callable[[], List[Dict[str, Any]]],
        list_assistants: Callable[[], List[Dict[str, Any]]],
        set_default_assistant: Callable[[str], Tuple[bool, Optional[str]]],
        search_memory: Optional[Callable[..., List[Dict[str, Any]]]] = None,
        add_memory: Optional[Callable[..., Dict[str, Any]]] = None,
        send_to_hypervisor: Optional[Callable[[str], Dict[str, Any]]] = None,
        readonly_mode: bool = False,
    ):
        self._list_tasks = list_tasks
        self._kill_task = kill_task
        self._list_projects = list_projects
        self._list_assistants = list_assistants
        self._set_default_assistant = set_default_assistant
        self._search_memory = search_memory
        self._add_memory = add_memory
        self._send_to_hypervisor = send_to_hypervisor
        self._readonly = bool(readonly_mode)

    @staticmethod
    def _parse_args(arguments: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        if arguments is None:
            return {}, None
        if isinstance(arguments, str):
            raw = arguments.strip()
            if not raw:
                return {}, None
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                return None, 'Tool arguments must be valid JSON.'
            if not isinstance(parsed, dict):
                return None, 'Tool arguments must be a JSON object.'
            return parsed, None
        if isinstance(arguments, dict):
            return arguments, None
        return None, 'Tool arguments must be a JSON object.'

    def execute(
        self,
        name: str,
        arguments: Any = None,
    ) -> Tuple[Dict[str, Any], int]:
        if not isinstance(name, str) or name not in self.ALLOWED_TOOLS:
            return {'ok': False, 'error': f'Unknown or disallowed voice tool: {name!r}'}, 400
        args, err = self._parse_args(arguments)
        if err is not None or args is None:
            return {'ok': False, 'error': err or 'Invalid arguments'}, 400

        handler = getattr(self, f'_tool_{name}')
        try:
            return handler(args), 200
        except Exception as exc:
            return {'ok': False, 'error': str(exc)}, 200

    def _tool_get_workspace_status(self, _args: Dict[str, Any]) -> Dict[str, Any]:
        tasks = list(self._list_tasks() or [])
        running = [t for t in tasks if t.get('status') in ('running', 'starting')]
        waiting = [t for t in tasks if t.get('status') in ('waiting', 'needs_input')]
        projects = list(self._list_projects() or [])
        assistants = list(self._list_assistants() or [])
        default_asst = next(
            (a.get('id') for a in assistants if a.get('default')),
            '',
        )
        return {
            'ok': True,
            'running_builds': len(running),
            'waiting_builds': len(waiting),
            'total_builds': len(tasks),
            'active': [
                {
                    'id': t.get('id', ''),
                    'status': t.get('status', ''),
                    'assistant': t.get('assistant', ''),
                    'prompt': (t.get('prompt') or '')[:120],
                }
                for t in (running + waiting)[:5]
            ],
            'project_count': len(projects),
            'default_assistant': default_asst,
            'readonly': self._readonly,
        }

    def _tool_list_builds(self, args: Dict[str, Any]) -> Dict[str, Any]:
        status_filter = (args.get('status') or '').strip().lower()
        try:
            limit = max(1, min(int(args.get('limit') or 8), 20))
        except (TypeError, ValueError):
            limit = 8
        tasks = list(self._list_tasks() or [])
        if status_filter:
            tasks = [
                t for t in tasks
                if (t.get('status') or '').lower() == status_filter
            ]
        return {
            'ok': True,
            'builds': [
                {
                    'id': t.get('id', ''),
                    'status': t.get('status', ''),
                    'assistant': t.get('assistant', ''),
                    'workdir': t.get('workdir', ''),
                    'prompt': (t.get('prompt') or '')[:140],
                }
                for t in tasks[:limit]
            ],
        }

    def _tool_list_projects(self, _args: Dict[str, Any]) -> Dict[str, Any]:
        projects = list(self._list_projects() or [])
        return {
            'ok': True,
            'projects': [
                {
                    'id': p.get('id', ''),
                    'name': p.get('name', ''),
                    'status': p.get('status', ''),
                    'repo': p.get('repo', ''),
                }
                for p in projects[:20]
            ],
        }

    def _tool_search_memory(self, args: Dict[str, Any]) -> Dict[str, Any]:
        q = (args.get('query') or '').strip()
        if not q:
            return {'ok': False, 'error': 'query is required.'}
        if self._search_memory is None:
            return {'ok': False, 'error': 'Workspace memory is unavailable.'}
        try:
            limit = max(1, min(int(args.get('limit') or 5), 10))
        except (TypeError, ValueError):
            limit = 5
        hits = list(self._search_memory(q=q, limit=limit) or [])
        return {
            'ok': True,
            'results': [
                {
                    'namespace': h.get('namespace', ''),
                    'key': h.get('key', ''),
                    'value': (h.get('value') or '')[:240],
                    'tags': h.get('tags', ''),
                }
                for h in hits[:limit]
            ],
        }

    def _tool_add_memory(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if self._readonly:
            return {'ok': False, 'error': 'Workspace is in read-only mode.'}
        if self._add_memory is None:
            return {'ok': False, 'error': 'Workspace memory is unavailable.'}
        ns = (args.get('namespace') or '').strip()
        key = (args.get('key') or '').strip()
        val = (args.get('value') or '').strip()
        tags = (args.get('tags') or 'voice').strip()
        if not ns or not key or not val:
            return {'ok': False, 'error': 'namespace, key, and value are required.'}
        entry = self._add_memory(
            namespace=ns, key=key, value=val, tags=tags, source='walkie-realtime',
        )
        return {
            'ok': True,
            'namespace': entry.get('namespace', ns),
            'key': entry.get('key', key),
        }

    def _tool_switch_assistant(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if self._readonly:
            return {'ok': False, 'error': 'Workspace is in read-only mode.'}
        target = (args.get('assistant') or '').strip()
        if not target:
            return {'ok': False, 'error': 'assistant is required.'}
        ok, err = self._set_default_assistant(target)
        if not ok:
            return {'ok': False, 'error': err or f'Could not switch to {target}.'}
        return {'ok': True, 'default_assistant': target}

    def _tool_stop_build(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if self._readonly:
            return {'ok': False, 'error': 'Workspace is in read-only mode.'}
        query = (args.get('task_id') or '').strip()
        confirmed = bool(args.get('confirmed'))
        tasks = list(self._list_tasks() or [])
        active = [t for t in tasks if t.get('status') in ('running', 'starting', 'waiting', 'needs_input')]

        match = None
        if query:
            q_low = query.lower()
            for t in active + tasks:
                tid = str(t.get('id') or '')
                prompt = str(t.get('prompt') or '')
                if tid.lower() == q_low or q_low in tid.lower() or q_low in prompt.lower():
                    match = t
                    break
        elif active:
            match = active[0]

        if match is None:
            return {'ok': False, 'error': 'No matching active Build found.'}

        tid = str(match.get('id') or '')
        label = (match.get('prompt') or tid)[:80]
        if not confirmed:
            return {
                'ok': False,
                'requires_confirmation': True,
                'task_id': tid,
                'prompt': (
                    f'Ask the user to explicitly confirm stopping build {tid} '
                    f'({label}) before calling stop_build with confirmed=true.'
                ),
            }

        self._kill_task(tid)
        return {'ok': True, 'stopped_task_id': tid}

    def _tool_send_to_hypervisor(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if self._readonly:
            return {'ok': False, 'error': 'Workspace is in read-only mode.'}
        message = (args.get('message') or '').strip()
        if not message:
            return {'ok': False, 'error': 'message is required.'}
        if self._send_to_hypervisor is None:
            return {'ok': False, 'error': 'Hypervisor gateway is unavailable.'}
        res = self._send_to_hypervisor(message)
        return {'ok': True, **(res if isinstance(res, dict) else {})}
