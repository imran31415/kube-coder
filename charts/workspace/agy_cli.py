"""Antigravity (`agy`) workspace glue (#958): its settings file, its Google
sign-in status, and where it reads MCP servers and skills.

Named `agy_cli`, not `antigravity`: `import antigravity` is the standard
library's xkcd easter egg, which opens a web browser.

Everything here was checked against agy 1.5.15 in a workspace pod:

* **API key.** agy uses a Gemini API key only when BOTH halves are present:
  `GEMINI_API_KEY` in the environment and `"modelProvider": "gemini"` in
  `~/.gemini/antigravity-cli/settings.json`. The key alone does nothing, and
  the setting without the key stops agy from starting at all ("modelProvider
  is set to "gemini" in settings.json, but the GEMINI_API_KEY environment
  variable is not set"). So the setting must follow the key: written when a
  key is saved, removed when it is deleted, and reconciled at server start in
  case the two drifted (a key set in the pod env, a store edited by hand).
* **Google sign-in.** `agy acp --login` prints a Google OAuth URL, reads the
  pasted code (or landing-page URL) and exits; it has no one-minute limit,
  unlike the prompt a signed-out `agy -p` shows. The token lands in agy's own
  storage under `~/.gemini` (no OS keyring in the pod), which is on the PVC.
  `agy models` is the status probe: it lists models when signed in and says
  "Please sign in" otherwise. agy has no headless sign-out — `/logout` is
  refused in print mode — so the dashboard cannot disconnect a Google
  sign-in; it can only tell the user how.
* **MCP servers** live in `~/.gemini/config/mcp_config.json` under
  `mcpServers` (stdio: command/args/env; remote: `serverUrl` + `headers`,
  Streamable HTTP only — agy does not speak the legacy SSE transport).
* **Skills** live in `~/.gemini/config/skills/<name>/SKILL.md`.

`$KC_GEMINI_DIR` relocates all of it, so a test never touches the
workspace's real agy state.
"""

import json
import os
import shutil
import subprocess
import threading
import time

#: The PVC copy. /home/ubuntu/.gemini is a symlink to it (start.sh), so both
#: homes resolve here; it is spelled out rather than derived from $HOME,
#: which differs between the server, its hooks and the agent shells.
DEFAULT_GEMINI_DIR = '/home/dev/.gemini'


def gemini_dir(env=None):
    src = os.environ if env is None else env
    return (src.get('KC_GEMINI_DIR') or '').strip() or DEFAULT_GEMINI_DIR


def settings_path(env=None):
    return os.path.join(gemini_dir(env), 'antigravity-cli', 'settings.json')


def mcp_config_path(env=None):
    return os.path.join(gemini_dir(env), 'config', 'mcp_config.json')


def skills_dir(env=None):
    return os.path.join(gemini_dir(env), 'config', 'skills')


def agy_home(env=None):
    """The HOME an `agy` subprocess needs so it finds `gemini_dir()`."""
    return os.path.dirname(gemini_dir(env).rstrip('/')) or '/'


API_KEY_VAR = 'GEMINI_API_KEY'
API_KEY_PROVIDER = 'gemini'

# ── settings.json: the `modelProvider` half of the API-key login ─────────────


def _read_settings(path):
    try:
        with open(path) as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return None  # unreadable/corrupt: leave it alone
    return data if isinstance(data, dict) else None


def _write_settings(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.kc-tmp'
    with open(tmp, 'w') as f:
        json.dump(data, f, indent=2)
        f.write('\n')
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def api_key_mode(env=None):
    """True when agy's settings.json routes it to the Gemini API."""
    data = _read_settings(settings_path(env)) or {}
    return data.get('modelProvider') == API_KEY_PROVIDER


def set_api_key_mode(enabled, env=None):
    """Write (`enabled`) or remove `"modelProvider": "gemini"`, keeping every
    other key the user or agy wrote. Returns 'set' | 'cleared' | 'unchanged' |
    'error: …'. Never raises: a broken settings file must not fail the key
    save that triggered this, and is reported instead."""
    path = settings_path(env)
    data = _read_settings(path)
    if data is None:
        return f'error: {path} is not a JSON object; left unchanged'
    current = data.get('modelProvider')
    if enabled:
        if current == API_KEY_PROVIDER:
            return 'unchanged'
        data['modelProvider'] = API_KEY_PROVIDER
        action = 'set'
    else:
        # Only remove OUR value: another provider string is the user's choice.
        if current != API_KEY_PROVIDER:
            return 'unchanged'
        data.pop('modelProvider', None)
        action = 'cleared'
    try:
        _write_settings(path, data)
    except OSError as e:
        return f'error: {e}'
    return action


def reconcile_api_key_mode(key_present, env=None):
    """Make settings.json agree with whether a Gemini key exists (boot)."""
    return set_api_key_mode(bool(key_present), env=env)


# ── Google sign-in status ────────────────────────────────────────────────────

#: Forces agy's Google sign-in path for one run, whatever settings.json says
#: (`modelProvider: ""` is the schema's "default backend" value).
GOOGLE_SETTINGS_OVERRIDE = json.dumps({'modelProvider': ''})

_SIGNED_OUT_MARKERS = ('please sign in', 'authentication required',
                       'not signed in', 'not logged in')
_STATUS_TTL = 60.0
_status_lock = threading.Lock()
_status_cache = {'at': 0.0, 'value': None}


def _probe_google(timeout=20.0):
    if not shutil.which('agy'):
        return {'logged_in': False, 'available': False}
    env = {k: v for k, v in os.environ.items() if k != API_KEY_VAR}
    env.update({'HOME': agy_home(), 'TERM': 'dumb', 'NO_COLOR': '1'})
    try:
        proc = subprocess.run(
            ['agy', '--settings', GOOGLE_SETTINGS_OVERRIDE, 'models'],
            capture_output=True, text=True, timeout=timeout, env=env,
            stdin=subprocess.DEVNULL)
    except (subprocess.SubprocessError, OSError):
        return {'logged_in': False, 'available': True, 'unknown': True}
    text = f'{proc.stdout}\n{proc.stderr}'.lower()
    if proc.returncode == 0:
        return {'logged_in': True, 'available': True}
    if any(m in text for m in _SIGNED_OUT_MARKERS):
        return {'logged_in': False, 'available': True}
    # A network error or an agy change: say we could not tell, rather than
    # claiming the user is signed out.
    return {'logged_in': False, 'available': True, 'unknown': True}


def google_status(force=False):
    """{'logged_in', 'available'[, 'unknown']} for agy's Google sign-in.

    Cached for a minute: Settings polls it, and each probe is an `agy`
    process (about half a second, plus a network call when signed in)."""
    now = time.time()
    with _status_lock:
        cached = _status_cache['value']
        if not force and cached is not None and now - _status_cache['at'] < _STATUS_TTL:
            return dict(cached)
    value = _probe_google()
    with _status_lock:
        _status_cache.update(at=time.time(), value=value)
    return dict(value)


def forget_status():
    """Drop the cached probe (after a sign-in finishes)."""
    with _status_lock:
        _status_cache.update(at=0.0, value=None)
