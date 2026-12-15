"""Reconcile ~/.config/opencode/opencode.json at boot and on Settings key changes.

Single source of truth for OpenCode's on-disk configuration (#1020, #1022):
- `start.sh` invokes this module on pod boot so Helm values and PVC-stored
  provider keys (`provider-keys.json`) both populate `opencode.json`.
- `ProviderKeysManager._after_change()` (and server.py startup) invokes
  `reconcile()` whenever `OPENCODE_API_KEY`, `OPENROUTER_API_KEY`, or
  `DEEPSEEK_API_KEY` is added or removed via Settings, so OpenCode Zen gets
  its `provider.opencode-zen` stanza (`tool_call: true`) and kube-coder's
  default stdio MCP servers (`dashboard`, `memory`, `agent-orchestrator`)
  without requiring a pod restart.

Pure stdlib + `runtimes`, side-effect free on import.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
from typing import Any, Callable, Dict, Mapping, Optional

import runtimes

OPENCODE_CONFIG = os.path.expanduser('~/.config/opencode/opencode.json')
PROVIDER_KEYS_FILE = '/home/dev/.claude-tasks/provider-keys.json'

#: Provider keys saved via Settings whose arrival/removal affects opencode.json.
PROVIDER_KEY_VARS = (
    'OPENROUTER_API_KEY',
    'DEEPSEEK_API_KEY',
    'OPENCODE_API_KEY',
)

DEFAULT_MCP_SERVERS: Dict[str, Dict[str, Any]] = {
    'agent-orchestrator': {
        'type': 'local',
        'command': ['python3', '/tmp/browser/mcp_agent_orchestrator.py'],
        'enabled': True,
    },
    'memory': {
        'type': 'local',
        'command': ['python3', '/home/dev/.claude-memory/mcp_memory.py'],
        'enabled': True,
    },
    'dashboard': {
        'type': 'local',
        'command': ['python3', '/tmp/browser/mcp_dashboard.py'],
        'enabled': True,
    },
}


def _read_json_dict(path: str) -> Dict[str, Any]:
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _atomic_write_json(path: str, data: Dict[str, Any]) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.opencode-cfg-', dir=parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
            f.write('\n')
        os.replace(tmp, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def effective_env(
    extra_env: Optional[Mapping[str, str]] = None,
    *,
    base_env: Optional[Mapping[str, str]] = None,
    keys_file: Optional[str] = None,
) -> Dict[str, str]:
    """Merge pod env with PVC-stored provider keys (stored keys take precedence)."""
    env = dict(os.environ if base_env is None else base_env)
    if extra_env is None:
        kpath = keys_file or env.get('KC_PROVIDER_KEYS_FILE') or PROVIDER_KEYS_FILE
        stored = _read_json_dict(kpath)
        for k, v in stored.items():
            if isinstance(v, str) and v.strip():
                env[k] = v.strip()
    else:
        for k, v in extra_env.items():
            if isinstance(v, str) and v.strip():
                env[k] = v.strip()
    return env


def _has_any_provider(env: Mapping[str, str]) -> bool:
    return bool(
        env.get('OPENROUTER_API_KEY')
        or env.get('DEEPSEEK_API_KEY')
        or env.get('KC_FALLBACK_BASE_URL')
        or env.get('OPENCODE_API_KEY')
    )


def _zen_model_ids(env: Mapping[str, str]) -> list[str]:
    ids = list(runtimes.OPENCODE_ZEN_FREE_MODELS)
    extras = [env.get('KC_OPENCODE_ZEN_MODEL', '')] + env.get(
        'KC_OPENCODE_ZEN_MODELS', ''
    ).split(',')
    for extra in extras:
        extra = extra.strip()
        if extra and extra not in ids:
            ids.insert(0, extra)
    return ids


def build_config(
    env: Mapping[str, str],
    existing: Optional[Mapping[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Build the opencode.json dict for `env`, preserving user MCP servers.

    Returns None when no OpenCode-backed provider is configured.
    """
    if not _has_any_provider(env):
        return None

    cfg: Dict[str, Any] = {'$schema': 'https://opencode.ai/config.json'}
    # OpenRouter and DeepSeek are first-class OpenCode providers — the CLI
    # auto-discovers them from $OPENROUTER_API_KEY and $DEEPSEEK_API_KEY.
    # Never emit incomplete stub blocks for them (without an `npm` field,
    # OpenCode's config loader silently drops the remaining custom providers).
    provider: Dict[str, Any] = {}
    if env.get('KC_FALLBACK_BASE_URL'):
        options: Dict[str, str] = {'baseURL': env['KC_FALLBACK_BASE_URL']}
        if env.get('KC_FALLBACK_API_KEY'):
            options['apiKey'] = '{env:KC_FALLBACK_API_KEY}'
        provider[env.get('KC_FALLBACK_PROVIDER_ID') or 'kube-coder-fallback'] = {
            'npm': '@ai-sdk/openai-compatible',
            'name': env.get('KC_FALLBACK_PROVIDER_NAME') or 'Kube-Coder Fallback',
            'options': options,
            'models': {
                env.get('KC_FALLBACK_MODEL') or runtimes.OPENROUTER_DEFAULT_MODEL: {
                    'tool_call': True,
                },
            },
        }

    if env.get('OPENCODE_API_KEY'):
        zen_ids = _zen_model_ids(env)
        provider['opencode-zen'] = {
            'npm': '@ai-sdk/openai-compatible',
            'name': 'OpenCode Zen',
            'options': {
                'baseURL': env.get('KC_OPENCODE_ZEN_BASE_URL')
                or 'https://opencode.ai/zen/v1',
                'apiKey': '{env:OPENCODE_API_KEY}',
            },
            'models': {m: {'tool_call': True} for m in zen_ids},
        }

    if provider:
        cfg['provider'] = provider

    # Preserve user-added MCP servers from existing opencode.json, then ensure
    # kube-coder's default stdio MCP servers are always registered.
    mcp: Dict[str, Any] = {}
    existing_mcp = (existing or {}).get('mcp')
    if isinstance(existing_mcp, dict):
        mcp.update(existing_mcp)
    for name, entry in DEFAULT_MCP_SERVERS.items():
        mcp[name] = dict(entry)
    cfg['mcp'] = mcp
    return cfg


def reconcile(
    extra_env: Optional[Mapping[str, str]] = None,
    *,
    config_path: Optional[str] = None,
    base_env: Optional[Mapping[str, str]] = None,
    keys_file: Optional[str] = None,
    log: Optional[Callable[..., Any]] = None,
) -> str:
    """Write or update opencode.json to match effective env + stored keys.

    Best-effort: logs and returns `'error: ...'` on failure rather than raising,
    so a key save in Settings never fails on an OpenCode config write error.
    """
    target = config_path or OPENCODE_CONFIG
    try:
        existing = _read_json_dict(target)
        env = effective_env(extra_env, base_env=base_env, keys_file=keys_file)
        cfg = build_config(env, existing=existing)
        if cfg is None:
            # No OpenCode provider left: remove stale opencode-zen stanza if
            # one was written earlier, preserving any user MCP servers.
            existing_provider = existing.get('provider')
            if isinstance(existing_provider, dict) and 'opencode-zen' in existing_provider:
                updated = dict(existing)
                cleaned = {k: v for k, v in existing_provider.items() if k != 'opencode-zen'}
                if cleaned:
                    updated['provider'] = cleaned
                else:
                    updated.pop('provider', None)
                _atomic_write_json(target, updated)
                return 'cleaned'
            return 'skipped'
        _atomic_write_json(target, cfg)
        return 'written'
    except (OSError, ValueError, TypeError) as e:
        if log is not None:
            log('workspace', f'[opencode] config sync failed: {e}', file=sys.stderr)
        return f'error: {e}'


if __name__ == '__main__':
    path = sys.argv[1] if len(sys.argv) > 1 else OPENCODE_CONFIG
    res = reconcile(config_path=path)
    if res.startswith('error:'):
        print(res, file=sys.stderr)
        sys.exit(1)
