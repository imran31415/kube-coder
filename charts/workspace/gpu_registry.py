"""User-configured Remote GPU Server registry for kube-coder workspaces (#1072).

Stores remote GPU server profiles on the workspace PVC so users can provision
any external GPU machine (RunPod, Lambda, Vast.ai, DigitalOcean GPU Droplet,
or a self-hosted host) and wire it into the workspace once from Settings:

    /home/dev/.claude-tasks/gpu-servers.json   (PVC, 0600 — metadata + masked hints)
    /home/dev/.claude-tasks/gpu-keys/<name>    (PVC, 0600 — write-only SSH private key)
    /home/dev/.claude-tasks/gpu.env            (PVC, 0600 — shell-sourceable defaults)
    ~/.ssh/config                              (0600 — managed kc-gpu-<name> / kc-gpu block)

Security invariants:
  * Raw SSH private keys and API keys are NEVER returned by `public_view()`.
  * All fields written to `~/.ssh/config` are strictly regex-validated so
    newlines, whitespace, or SSH config directives cannot be injected.
  * Live SSH probes execute with `shell=False` and explicit `argv` lists.

Runnable on workspace boot as `python3 gpu_registry.py --sync` (called from
start.sh right after `mcp_registry.py --sync`).
"""

from __future__ import annotations

import json
import logging
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

REGISTRY_FILE = '/home/dev/.claude-tasks/gpu-servers.json'
KEYS_DIR = '/home/dev/.claude-tasks/gpu-keys'
GPU_ENV_FILE = '/home/dev/.claude-tasks/gpu.env'
SSH_CONFIG_FILE = os.path.expanduser('~/.ssh/config')

SSH_BLOCK_BEGIN = '# BEGIN KUBE-CODER GPU SERVERS (managed — do not edit)'
SSH_BLOCK_END = '# END KUBE-CODER GPU SERVERS'

NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$')
# Hostname, IPv4, or bracketed/bare IPv6 without whitespace, newlines, or leading '-'.
HOST_RE = re.compile(r'^[A-Za-z0-9\[][A-Za-z0-9._:\-\[\]]{0,252}$')
USER_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9._-]{0,63}$')
MAX_KEY_BYTES = 32 * 1024

_LOCK = threading.RLock()
_LOG = logging.getLogger('gpu_registry')


def _atomic_write(path: str, content: str, mode: int = 0o600) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=parent or '.', prefix='.tmp-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(content)
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError as unlink_err:
            _LOG.warning('failed to remove temp file %s: %s', tmp_path, unlink_err)
        raise


def _mask_secret(value: str) -> str:
    if not value:
        return ''
    if len(value) <= 6:
        return '•••'
    return f'…{value[-4:]}'


def _key_path(name: str) -> str:
    return os.path.join(KEYS_DIR, name)


def _load_raw() -> Dict[str, Any]:
    if not os.path.exists(REGISTRY_FILE):
        return {'servers': {}}
    try:
        with open(REGISTRY_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get('servers'), dict):
            return {'servers': {}}
        return data
    except (OSError, json.JSONDecodeError):
        return {'servers': {}}


def _save_raw(data: Dict[str, Any]) -> None:
    _atomic_write(REGISTRY_FILE, json.dumps(data, indent=2, sort_keys=True) + '\n', mode=0o600)


def _validate_inputs(
    name: str,
    *,
    host: str,
    port: Any,
    username: str,
    remote_workdir: str,
    ssh_key: Optional[str],
    api_base_url: str,
    api_key: Optional[str],
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    clean_name = (name or '').strip()
    if not NAME_RE.match(clean_name):
        return None, (
            'Server name must start with a letter or digit and contain only '
            'letters, digits, hyphens, or underscores (max 48 chars).'
        )

    clean_host = (host or '').strip()
    clean_user = (username or '').strip()
    clean_workdir = (remote_workdir or '').strip()
    clean_api_url = (api_base_url or '').strip()

    if not clean_host and not clean_api_url:
        return None, 'Provide at least an SSH host or an inference API URL.'

    clean_port = 22
    if clean_host:
        if not HOST_RE.match(clean_host):
            return None, 'Invalid SSH host (no spaces, quotes, or leading hyphen).'
        try:
            clean_port = int(port) if port not in (None, '') else 22
        except (TypeError, ValueError):
            return None, 'SSH port must be an integer between 1 and 65535.'
        if not (1 <= clean_port <= 65535):
            return None, 'SSH port must be between 1 and 65535.'
        if not clean_user:
            clean_user = 'root'
        if not USER_RE.match(clean_user):
            return None, 'Invalid SSH username.'

    if any(ch in clean_workdir for ch in ('\n', '\r', '\x00')) or len(clean_workdir) > 256:
        return None, 'Invalid remote working directory.'

    if clean_api_url:
        if any(ch in clean_api_url for ch in ('\n', '\r', ' ', '\t')):
            return None, 'Inference API URL must not contain whitespace.'
        parsed = urllib.parse.urlparse(clean_api_url)
        if parsed.scheme not in ('http', 'https') or not parsed.netloc:
            return None, 'Inference API URL must start with http:// or https://.'

    if ssh_key is not None:
        if not isinstance(ssh_key, str):
            return None, 'SSH key must be a string.'
        if len(ssh_key.encode('utf-8')) > MAX_KEY_BYTES:
            return None, 'SSH private key exceeds maximum size (32 KB).'

    if api_key is not None and not isinstance(api_key, str):
        return None, 'API key must be a string.'

    return {
        'name': clean_name,
        'host': clean_host,
        'port': clean_port,
        'username': clean_user if clean_host else '',
        'remote_workdir': clean_workdir,
        'api_base_url': clean_api_url,
    }, None


def _ensure_single_default(servers: Dict[str, Dict[str, Any]], preferred: Optional[str] = None) -> None:
    if not servers:
        return
    if preferred and preferred in servers:
        for k, entry in servers.items():
            entry['is_default'] = (k == preferred)
        return
    defaults = [k for k, v in servers.items() if v.get('is_default')]
    if len(defaults) == 1:
        return
    keep = defaults[0] if defaults else sorted(servers.keys())[0]
    for k, entry in servers.items():
        entry['is_default'] = (k == keep)


def public_view() -> List[Dict[str, Any]]:
    """Return masked GPU server entries (never exposes private SSH or API keys)."""
    with _LOCK:
        servers = _load_raw()['servers']
        out: List[Dict[str, Any]] = []
        for name in sorted(servers.keys(), key=lambda n: (not servers[n].get('is_default', False), n)):
            entry = servers[name]
            has_key = bool(entry.get('has_ssh_key')) and os.path.exists(_key_path(name))
            api_secret = entry.get('api_key') or ''
            is_def = bool(entry.get('is_default'))
            out.append({
                'name': name,
                'host': entry.get('host', ''),
                'port': int(entry.get('port', 22)),
                'username': entry.get('username', ''),
                'remote_workdir': entry.get('remote_workdir', ''),
                'api_base_url': entry.get('api_base_url', ''),
                'has_ssh_key': has_key,
                'has_api_key': bool(api_secret),
                'api_key_hint': _mask_secret(api_secret),
                'is_default': is_def,
                'ssh_alias': 'kc-gpu' if (is_def and entry.get('host')) else (f'kc-gpu-{name}' if entry.get('host') else ''),
                'last_probe': entry.get('last_probe'),
            })
        return out


def set_server(
    name: str,
    *,
    host: str = '',
    port: Any = 22,
    username: str = 'root',
    ssh_key: Optional[str] = None,
    remote_workdir: str = '',
    api_base_url: str = '',
    api_key: Optional[str] = None,
    is_default: Optional[bool] = None,
) -> Tuple[bool, Optional[str]]:
    """Create or update a GPU server profile on PVC."""
    cleaned, err = _validate_inputs(
        name,
        host=host,
        port=port,
        username=username,
        remote_workdir=remote_workdir,
        ssh_key=ssh_key,
        api_base_url=api_base_url,
        api_key=api_key,
    )
    if err or cleaned is None:
        return False, err

    clean_name = cleaned['name']
    with _LOCK:
        data = _load_raw()
        servers = data['servers']
        existing = servers.get(clean_name) or {}

        # Write-only SSH private key: blank/None on edit preserves the stored key.
        has_ssh_key = bool(existing.get('has_ssh_key')) and os.path.exists(_key_path(clean_name))
        if ssh_key is not None and ssh_key.strip():
            os.makedirs(KEYS_DIR, mode=0o700, exist_ok=True)
            try:
                os.chmod(KEYS_DIR, 0o700)
            except OSError as chmod_err:
                _LOG.warning('failed to chmod %s: %s', KEYS_DIR, chmod_err)
            key_body = ssh_key.replace('\r\n', '\n').strip() + '\n'
            _atomic_write(_key_path(clean_name), key_body, mode=0o600)
            has_ssh_key = True

        # Write-only API key: blank/None on edit preserves the stored secret.
        stored_api_key = existing.get('api_key', '')
        if api_key is not None and api_key.strip():
            stored_api_key = api_key.strip()
        elif not cleaned['api_base_url']:
            stored_api_key = ''

        was_first = len(servers) == 0
        want_default = bool(is_default) if is_default is not None else bool(existing.get('is_default', was_first))

        servers[clean_name] = {
            'name': clean_name,
            'host': cleaned['host'],
            'port': cleaned['port'],
            'username': cleaned['username'],
            'remote_workdir': cleaned['remote_workdir'],
            'api_base_url': cleaned['api_base_url'],
            'api_key': stored_api_key,
            'has_ssh_key': has_ssh_key,
            'is_default': want_default,
            'last_probe': existing.get('last_probe'),
            'updated_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        }
        _ensure_single_default(servers, preferred=clean_name if want_default else None)
        _save_raw(data)
        sync_all()
        return True, None


def delete_server(name: str) -> bool:
    """Remove a GPU server profile and delete its stored private key."""
    clean_name = (name or '').strip()
    if not NAME_RE.match(clean_name):
        return False
    with _LOCK:
        data = _load_raw()
        servers = data['servers']
        if clean_name not in servers:
            return False
        del servers[clean_name]
        kp = _key_path(clean_name)
        if os.path.exists(kp):
            try:
                os.unlink(kp)
            except OSError as unlink_err:
                _LOG.warning('failed to remove SSH key %s: %s', kp, unlink_err)
        _ensure_single_default(servers)
        _save_raw(data)
        sync_all()
        return True


def set_default(name: str) -> Tuple[bool, Optional[str]]:
    clean_name = (name or '').strip()
    if not NAME_RE.match(clean_name):
        return False, 'Invalid server name.'
    with _LOCK:
        data = _load_raw()
        servers = data['servers']
        if clean_name not in servers:
            return False, 'GPU server not found.'
        _ensure_single_default(servers, preferred=clean_name)
        _save_raw(data)
        sync_all()
        return True, None


def _render_ssh_block(servers: Dict[str, Dict[str, Any]]) -> str:
    ssh_entries = [
        (name, servers[name])
        for name in sorted(servers.keys())
        if servers[name].get('host')
    ]
    if not ssh_entries:
        return ''
    lines = [SSH_BLOCK_BEGIN]
    for name, entry in ssh_entries:
        aliases = f'kc-gpu kc-gpu-{name}' if entry.get('is_default') else f'kc-gpu-{name}'
        lines.append(f'Host {aliases}')
        lines.append(f"    HostName {entry['host']}")
        lines.append(f"    Port {int(entry.get('port', 22))}")
        lines.append(f"    User {entry.get('username') or 'root'}")
        kp = _key_path(name)
        if entry.get('has_ssh_key') and os.path.exists(kp):
            lines.append(f'    IdentityFile {kp}')
            lines.append('    IdentitiesOnly yes')
        lines.append('    StrictHostKeyChecking accept-new')
        lines.append('    ServerAliveInterval 30')
        lines.append('    ServerAliveCountMax 3')
    lines.append(SSH_BLOCK_END)
    return '\n'.join(lines) + '\n'


def sync_ssh_config() -> str:
    """Write/update the managed kube-coder GPU block in ~/.ssh/config."""
    with _LOCK:
        servers = _load_raw()['servers']
        block = _render_ssh_block(servers)

        existing = ''
        if os.path.exists(SSH_CONFIG_FILE):
            with open(SSH_CONFIG_FILE, 'r', encoding='utf-8') as f:
                existing = f.read()

        pattern = re.compile(
            re.escape(SSH_BLOCK_BEGIN) + r'.*?' + re.escape(SSH_BLOCK_END) + r'\n?',
            re.DOTALL,
        )
        stripped = pattern.sub('', existing).rstrip('\n')

        if block:
            ssh_dir = os.path.dirname(SSH_CONFIG_FILE)
            if ssh_dir:
                os.makedirs(ssh_dir, mode=0o700, exist_ok=True)
                try:
                    os.chmod(ssh_dir, 0o700)
                except OSError as chmod_err:
                    _LOG.warning('failed to chmod %s: %s', ssh_dir, chmod_err)
            new_content = (stripped + '\n\n' + block) if stripped else block
            _atomic_write(SSH_CONFIG_FILE, new_content, mode=0o600)
            return 'ok'
        if existing and stripped != existing.rstrip('\n'):
            new_content = (stripped + '\n') if stripped else ''
            _atomic_write(SSH_CONFIG_FILE, new_content, mode=0o600)
            return 'cleared'
        return 'noop'


def sync_gpu_env() -> str:
    """Write shell-sourceable /home/dev/.claude-tasks/gpu.env for the default GPU server."""
    with _LOCK:
        servers = _load_raw()['servers']
        default_entry: Optional[Dict[str, Any]] = None
        for entry in servers.values():
            if entry.get('is_default'):
                default_entry = entry
                break
        if default_entry is None and servers:
            default_entry = servers[sorted(servers.keys())[0]]

        if default_entry is None:
            if os.path.exists(GPU_ENV_FILE):
                try:
                    os.unlink(GPU_ENV_FILE)
                except OSError as unlink_err:
                    _LOG.warning('failed to remove %s: %s', GPU_ENV_FILE, unlink_err)
            return 'cleared'

        name = default_entry['name']
        pairs = [
            ('KC_GPU_NAME', name),
            ('KC_GPU_ALIAS', 'kc-gpu' if default_entry.get('host') else ''),
            ('KC_GPU_HOST', default_entry.get('host', '')),
            ('KC_GPU_PORT', str(int(default_entry.get('port', 22))) if default_entry.get('host') else ''),
            ('KC_GPU_USER', default_entry.get('username', '')),
            ('KC_GPU_WORKDIR', default_entry.get('remote_workdir', '')),
            ('KC_GPU_API_BASE', default_entry.get('api_base_url', '')),
        ]
        if default_entry.get('api_key'):
            pairs.append(('KC_GPU_API_KEY', default_entry['api_key']))

        lines = ['# Managed by kube-coder gpu_registry.py — source in shell or agent sessions']
        for k, v in pairs:
            if v:
                lines.append(f'export {k}={shlex.quote(v)}')
        _atomic_write(GPU_ENV_FILE, '\n'.join(lines) + '\n', mode=0o600)
        return 'ok'


def sync_all() -> Dict[str, str]:
    """Sync both ~/.ssh/config and gpu.env from the stored registry."""
    res: Dict[str, str] = {}
    for target, fn in (('ssh_config', sync_ssh_config), ('gpu_env', sync_gpu_env)):
        try:
            res[target] = fn()
        except Exception as exc:
            res[target] = f'error: {exc}'
    return res


def _parse_nvidia_smi_csv(stdout: str) -> List[Dict[str, Any]]:
    gpus: List[Dict[str, Any]] = []
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line or line.startswith('__'):
            continue
        parts = [p.strip() for p in line.split(',')]
        if len(parts) < 3:
            continue
        try:
            total_mb = int(float(parts[1]))
            free_mb = int(float(parts[2]))
        except ValueError:
            continue
        gpus.append({
            'name': parts[0],
            'memory_total_mb': total_mb,
            'memory_free_mb': free_mb,
            'driver': parts[3] if len(parts) >= 4 else '',
        })
    return gpus


def _probe_ssh(entry: Dict[str, Any], *, timeout: int = 10) -> Dict[str, Any]:
    name = entry['name']
    argv = [
        'ssh',
        '-o', 'BatchMode=yes',
        '-o', f'ConnectTimeout={min(timeout, 8)}',
        '-o', 'StrictHostKeyChecking=accept-new',
        '-p', str(int(entry.get('port', 22))),
    ]
    kp = _key_path(name)
    if entry.get('has_ssh_key') and os.path.exists(kp):
        argv.extend(['-i', kp, '-o', 'IdentitiesOnly=yes'])
    target = f"{entry.get('username') or 'root'}@{entry['host']}"
    remote_cmd = (
        'nvidia-smi --query-gpu=name,memory.total,memory.free,driver_version '
        '--format=csv,noheader,nounits 2>/dev/null || echo "__NO_NVIDIA_SMI__"; '
        'echo "__TORCH__"; '
        'python3 -c "import torch; print(torch.cuda.is_available(), torch.__version__)" '
        '2>/dev/null || echo "__NO_TORCH__"'
    )
    argv.extend([target, '--', remote_cmd])

    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            argv,
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError:
        return {'ok': False, 'error': 'ssh binary not installed in workspace'}
    except subprocess.TimeoutExpired:
        return {'ok': False, 'error': f'SSH probe timed out after {timeout}s'}

    latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
    if proc.returncode != 0:
        err_msg = (proc.stderr or proc.stdout or f'ssh exited with code {proc.returncode}').strip()
        return {'ok': False, 'latency_ms': latency_ms, 'error': err_msg[:300]}

    out = proc.stdout or ''
    gpu_part, _, torch_part = out.partition('__TORCH__')
    gpus = _parse_nvidia_smi_csv(gpu_part)
    torch_line = torch_part.strip().splitlines()[0].strip() if torch_part.strip() else ''
    cuda_available = torch_line.startswith('True')
    return {
        'ok': True,
        'latency_ms': latency_ms,
        'gpus': gpus,
        'cuda_available': cuda_available,
        'torch_info': '' if torch_line in ('', '__NO_TORCH__') else torch_line,
    }


def _probe_api(entry: Dict[str, Any], *, timeout: int = 8) -> Dict[str, Any]:
    base = (entry.get('api_base_url') or '').rstrip('/')
    url = base if base.endswith('/models') else f'{base}/models'
    headers = {'User-Agent': 'kube-coder-gpu-probe/1.0'}
    if entry.get('api_key'):
        headers['Authorization'] = f"Bearer {entry['api_key']}"
    req = urllib.request.Request(url, headers=headers, method='GET')
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
            raw = resp.read(16384).decode('utf-8', errors='replace')
            models: List[str] = []
            try:
                parsed = json.loads(raw)
                items = parsed.get('data') if isinstance(parsed, dict) else None
                if isinstance(items, list):
                    models = [str(m.get('id', '')) for m in items[:5] if isinstance(m, dict) and m.get('id')]
            except json.JSONDecodeError as parse_err:
                _LOG.debug('non-JSON models response from %s: %s', url, parse_err)
            return {'ok': True, 'status': resp.status, 'latency_ms': latency_ms, 'models': models}
    except urllib.error.HTTPError as exc:
        return {
            'ok': False,
            'status': exc.code,
            'latency_ms': round((time.monotonic() - t0) * 1000.0, 1),
            'error': f'HTTP {exc.code}: {exc.reason}',
        }
    except Exception as exc:
        return {
            'ok': False,
            'latency_ms': round((time.monotonic() - t0) * 1000.0, 1),
            'error': str(exc)[:300],
        }


def test_server(name: str, *, timeout: int = 10) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Run a live connectivity + GPU hardware probe and store the summary."""
    clean_name = (name or '').strip()
    if not NAME_RE.match(clean_name):
        return None, 'Invalid server name.'
    with _LOCK:
        data = _load_raw()
        entry = data['servers'].get(clean_name)
        if not entry:
            return None, 'GPU server not found.'
        entry_copy = dict(entry)

    ssh_res = _probe_ssh(entry_copy, timeout=timeout) if entry_copy.get('host') else None
    api_res = _probe_api(entry_copy, timeout=min(timeout, 8)) if entry_copy.get('api_base_url') else None

    checks = [r for r in (ssh_res, api_res) if r is not None]
    overall_ok = bool(checks) and all(r.get('ok') for r in checks)
    errors = [r['error'] for r in checks if r.get('error')]
    probe: Dict[str, Any] = {
        'ok': overall_ok,
        'checked_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'latency_ms': (ssh_res or api_res or {}).get('latency_ms'),
        'gpus': (ssh_res or {}).get('gpus', []),
        'cuda_available': (ssh_res or {}).get('cuda_available', False),
        'torch_info': (ssh_res or {}).get('torch_info', ''),
        'api_ok': api_res.get('ok') if api_res is not None else None,
        'api_models': (api_res or {}).get('models', []),
        'error': '; '.join(errors) if errors else '',
    }

    with _LOCK:
        data = _load_raw()
        if clean_name in data['servers']:
            data['servers'][clean_name]['last_probe'] = probe
            _save_raw(data)

    return probe, None


def main(argv: Optional[List[str]] = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if args == ['--sync']:
        res = sync_all()
        print(json.dumps(res))
        return 0 if not any(v.startswith('error') for v in res.values()) else 1
    print('usage: gpu_registry.py --sync', file=sys.stderr)
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
