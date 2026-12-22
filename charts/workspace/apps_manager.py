"""AppsManager: listening port discovery, classification, and pinned apps,
moved out of server.py.
"""
from observability_logging import legacy_log
import json
import os
import re
import shutil
import subprocess
import sys
import time

import app_probe
import metrics_listener


#: What server.py hands over in bind().
_FROM_SERVER = ('T3_ENABLED', 'T3_PORT')

T3_ENABLED = False
T3_PORT = 3773


def bind(module):
    """Copy the `_FROM_SERVER` names from server.py's module object."""
    g = globals()
    for name in _FROM_SERVER:
        g[name] = getattr(module, name)


class AppsManager:
    """Backs the Applications page in the dashboard SPA.

    Discovers locally-listening TCP services (from /proc/net/tcp[6]) and
    merges them with a user-curated list of "pinned" ports persisted on
    the workspace PVC. A pinned port gives the user a friendly name and
    stays in the list even when the underlying process is stopped, so the
    UI can show "my Django app — stopped" instead of an entry that
    disappears every time the server restarts.

    The proxy itself (BrowserHandler._proxy_app_request) calls is_proxyable
    to confirm the requested port is currently listening on loopback before
    forwarding — that prevents bearer-authed callers from probing arbitrary
    pod-external ports through the dashboard.
    """

    PINS_PATH = os.path.expanduser('~/.claude-tasks/apps.json')

    # Ports the workspace itself owns. Hidden from the auto-list and
    # refused by the proxy even if the user tries to pin them.
    INTERNAL_PORTS = frozenset({22, 2376, 5900, 6080, 6081, 7681, 8080}
                               | {p for p in [metrics_listener.configured_port()] if p}
                               | ({T3_PORT} if T3_ENABLED else set()))

    # Bind addresses we accept as "on loopback". 0.0.0.0 / :: are
    # "all interfaces" which includes loopback, so anything bound that
    # way is reachable from the pod and safe to proxy.
    LOOPBACK_ADDRS = frozenset({'127.0.0.1', '::1', '0.0.0.0', '::'})

    _NAME_RE = re.compile(r'^[\w \-./@:]{1,80}$')

    # --- /proc/net/tcp parsing ---

    @staticmethod
    def parse_listen_ports(tcp_path='/proc/net/tcp', tcp6_path='/proc/net/tcp6'):
        """Return [{port, addr, inode}] for every LISTEN socket bound to a
        loopback address. Parameters allow injecting fixture files in tests."""
        out = []
        for path, family in ((tcp_path, 4), (tcp6_path, 6)):
            try:
                with open(path) as f:
                    lines = f.read().splitlines()[1:]
            except (FileNotFoundError, PermissionError):
                continue
            for line in lines:
                parts = line.split()
                if len(parts) < 10 or parts[3] != '0A':  # 0A = TCP_LISTEN
                    continue
                local = parts[1]
                if ':' not in local:
                    continue
                ip_hex, port_hex = local.rsplit(':', 1)
                try:
                    port = int(port_hex, 16)
                except ValueError:
                    continue
                if family == 4:
                    addr = AppsManager._decode_ipv4_hex(ip_hex)
                else:
                    addr = AppsManager._decode_ipv6_hex(ip_hex)
                if addr is None or not AppsManager._is_loopback(addr):
                    continue
                try:
                    inode = int(parts[9])
                except ValueError:
                    inode = 0
                out.append({'port': port, 'addr': addr, 'inode': inode})
        # Dedupe by port (a service bound on both v4 and v6 shows up twice).
        seen = {}
        for entry in out:
            seen.setdefault(entry['port'], entry)
        return list(seen.values())

    @staticmethod
    def _decode_ipv4_hex(s):
        if len(s) != 8:
            return None
        try:
            return '.'.join(str(int(s[i:i + 2], 16)) for i in (6, 4, 2, 0))
        except ValueError:
            return None

    @staticmethod
    def _decode_ipv6_hex(s):
        """/proc/net/tcp6 IPv6: 32 hex chars, little-endian per 32-bit word.
        Decode to a canonical lowercase form so the loopback check matches."""
        if len(s) != 32:
            return None
        try:
            groups = []
            for i in range(0, 32, 8):
                word = s[i:i + 8]
                # Reverse bytes within the 32-bit word.
                be = word[6:8] + word[4:6] + word[2:4] + word[0:2]
                groups.append(be[:4].lower())
                groups.append(be[4:8].lower())
            full = ':'.join(groups)
        except ValueError:
            return None
        # Canonicalize the addresses we care about; leave others as-is.
        if full == '0000:0000:0000:0000:0000:0000:0000:0000':
            return '::'
        if full == '0000:0000:0000:0000:0000:0000:0000:0001':
            return '::1'
        # IPv4-mapped (::ffff:a.b.c.d) — present the dotted form so the
        # loopback check below can match the v4 string directly.
        if full.startswith('0000:0000:0000:0000:0000:ffff:'):
            tail = full.split(':')[-2:]  # ['7f00', '0001']
            try:
                packed = int(tail[0] + tail[1], 16).to_bytes(4, 'big')
                return f'::ffff:{packed[0]}.{packed[1]}.{packed[2]}.{packed[3]}'
            except ValueError:
                return full
        return full

    @staticmethod
    def _is_loopback(addr):
        if addr in AppsManager.LOOPBACK_ADDRS:
            return True
        # IPv4-mapped IPv6 loopback (::ffff:127.0.0.1).
        if addr.startswith('::ffff:') and addr.endswith('.127.0.0.1'):
            return True
        if addr.startswith('::ffff:127.'):
            return True
        return False

    # --- naming a discovered app ---
    #
    # An unpinned app used to be "port 3000" everywhere — the Apps list, the
    # Security tab, every scan notification — although the workspace knows
    # exactly which project is serving it. The listening socket's inode leads
    # to the process holding it, the process to the folder it was started in,
    # and the folder to the name the project already gives itself.

    #: Folder names that say nothing about which app is running, so they are
    #: never offered as its name.
    _GENERIC_DIRS = frozenset({
        'app', 'apps', 'src', 'server', 'web', 'frontend', 'backend', 'dist',
        'build', 'public', 'tmp', 'dev', 'home', 'root', 'srv', 'workspace',
        'workspaces', 'code', 'project', 'projects',
    })
    #: How far up from the process's folder to look for a project file — a
    #: dev server started from `web/` or `src/` still belongs to the project
    #: one or two levels above.
    _NAME_SEARCH_DEPTH = 4
    _PYPROJECT_NAME_RE = re.compile(
        r'^\s*name\s*=\s*["\']([^"\']+)["\']', re.MULTILINE)

    #: inode → detected name. An inode belongs to one socket for that socket's
    #: whole life, so an entry can never go stale: a restarted app listens on a
    #: new socket with a new inode. Cleared wholesale when it grows, because
    #: dead sockets' entries are never looked up again.
    _detected_names = {}
    _DETECTED_NAMES_MAX = 256

    @staticmethod
    def socket_owner_pids(inodes, proc_root='/proc'):
        """`{inode: pid}` for whichever of `inodes` a process still holds open.

        One pass over /proc for the whole set rather than one per inode: the
        Apps page refreshes on a timer, and a workspace running a dozen
        services would otherwise re-read every process's file descriptors
        once per unnamed port. The pass stops as soon as every inode asked
        about has an owner.

        Only processes this server may inspect are visible — the same user's,
        which is every app the user started in the workspace. Anything else
        (another user's process, a pid that exits mid-walk) is skipped.
        """
        wanted = {f'socket:[{inode}]': inode for inode in inodes if inode}
        found = {}
        if not wanted:
            return found
        try:
            pids = [p for p in os.listdir(proc_root) if p.isdigit()]
        except OSError:
            return found
        for pid in pids:
            fd_dir = os.path.join(proc_root, pid, 'fd')
            try:
                fds = os.listdir(fd_dir)
            except OSError:
                continue
            for fd in fds:
                try:
                    link = os.readlink(os.path.join(fd_dir, fd))
                except OSError:
                    continue
                inode = wanted.get(link)
                if inode is not None:
                    found.setdefault(inode, int(pid))
            if len(found) == len(wanted):
                break
        return found

    @classmethod
    def project_name(cls, path, stop_at=None):
        """The name the project at or above `path` gives itself, or ''.

        `package.json` "name", then `pyproject.toml` name, searched upward a
        few levels but never past `stop_at` (the home directory) — a project
        file there belongs to the user's whole home, not to this app. Failing
        both, the folder's own name, unless it is one that names nothing
        (`src`, `web`, the home directory itself).
        """
        if not path or not os.path.isabs(path):
            return ''
        stop_at = os.path.normpath(stop_at or os.path.expanduser('~'))
        start = os.path.normpath(path)
        current = start
        for _ in range(cls._NAME_SEARCH_DEPTH):
            if current in (stop_at, os.path.dirname(current)):
                break
            name = cls._name_from_project_files(current)
            if name:
                return name
            current = os.path.dirname(current)
        folder = os.path.basename(start)
        if start == stop_at or folder.lower() in cls._GENERIC_DIRS:
            return ''
        return folder if cls._NAME_RE.match(folder) else ''

    #: Both project files are read with a cap rather than whole: this runs on
    #: a page refresh, against files nobody validated, and a name that is not
    #: in the first chunk of either format is not worth a large read.
    _PROJECT_FILE_MAX = 256 * 1024

    @classmethod
    def _name_from_project_files(cls, folder):
        try:
            with open(os.path.join(folder, 'package.json'), encoding='utf-8') as f:
                data = json.loads(f.read(cls._PROJECT_FILE_MAX))
            name = data.get('name') if isinstance(data, dict) else None
            if isinstance(name, str) and cls._NAME_RE.match(name.strip()):
                return name.strip()
        except (OSError, ValueError):
            pass
        try:
            with open(os.path.join(folder, 'pyproject.toml'), encoding='utf-8') as f:
                m = cls._PYPROJECT_NAME_RE.search(f.read(cls._PROJECT_FILE_MAX))
            if m and cls._NAME_RE.match(m.group(1).strip()):
                return m.group(1).strip()
        except OSError:
            pass
        return ''

    @classmethod
    def detected_names(cls, inodes, proc_root='/proc', stop_at=None):
        """`{inode: name}` for every inode asked about — '' where none was found.

        Never raises: a name is a nicety, and the list has to render without
        one. A miss is cached like a hit, so a port whose name cannot be
        worked out does not re-walk /proc on every refresh.
        """
        out = {}
        unknown = []
        for inode in inodes:
            if not inode:
                out[inode] = ''
            elif inode in cls._detected_names:
                out[inode] = cls._detected_names[inode]
            else:
                unknown.append(inode)
        if not unknown:
            return out
        owners = cls.socket_owner_pids(unknown, proc_root=proc_root)
        for inode in unknown:
            name = ''
            pid = owners.get(inode)
            if pid:
                try:
                    cwd = os.readlink(os.path.join(proc_root, str(pid), 'cwd'))
                    name = cls.project_name(cwd, stop_at=stop_at)
                except OSError:
                    name = ''
            if len(cls._detected_names) >= cls._DETECTED_NAMES_MAX:
                cls._detected_names.clear()
            cls._detected_names[inode] = name
            out[inode] = name
        return out

    @classmethod
    def detected_name(cls, inode, proc_root='/proc', stop_at=None):
        """A name for the app listening on socket `inode`, or ''."""
        names = cls.detected_names([inode], proc_root=proc_root,
                                   stop_at=stop_at)
        return names.get(inode, '')

    # --- naming an app that runs in a container ---
    #
    # A container's published port is held by the container runtime's own
    # proxy, which runs in the runtime's container where this server cannot
    # see it, so the /proc walk above finds no owner: `docker run -p
    # 3000:3000 bkimminich/juice-shop` stayed "Port 3000" on every page. The
    # runtime knows which container publishes which port, so it is asked.

    #: Docker's own name for a container started without `--name` —
    #: adjective_surname, sometimes with a digit. It names nothing, so the
    #: image is used instead.
    _GENERATED_CONTAINER_NAME_RE = re.compile(r'^[a-z]+_[a-z]+\d?$')
    #: An image given by id rather than by name.
    _IMAGE_ID_RE = re.compile(r'^(sha256:)?[0-9a-f]{12,64}$')
    #: `0.0.0.0:3000->3000/tcp`, `[::]:8000-8001->8000-8001/tcp`. A port
    #: that is only exposed (`3000/tcp`) is not reachable, so it never
    #: matches.
    _PUBLISHED_PORT_RE = re.compile(r':(\d+)(?:-(\d+))?->')
    #: A published range wider than this is a runtime's port pool, not an app.
    _PORT_RANGE_MAX = 64
    _CONTAINER_LOOKUP_TIMEOUT = 3
    #: How long to stop asking after the runtime failed to answer in time.
    #: The Apps list and the scan form both ask on every load, so a runtime
    #: that hangs would otherwise make each of them wait the full timeout.
    _CONTAINER_LOOKUP_BACKOFF = 30

    #: inode → container name, for the same reason and with the same rule as
    #: `_detected_names`: a socket's inode never changes hands.
    _container_names = {}
    #: monotonic time before which the runtime is not asked again.
    _container_lookup_paused_until = 0.0
    #: The failure last written to the server log, so a runtime that stays
    #: down is logged once rather than on every page load.
    _container_lookup_error = ''

    @classmethod
    def container_label(cls, names, image):
        """The name to show for one container, or ''.

        Its own name when someone chose it, else its image's — `juice-shop`
        for `bkimminich/juice-shop:latest` — and never an id.
        """
        name = (names or '').split(',')[0].strip().lstrip('/')
        if (name and not cls._GENERATED_CONTAINER_NAME_RE.match(name)
                and cls._NAME_RE.match(name)):
            return name
        ref = (image or '').split('@', 1)[0].strip()
        if cls._IMAGE_ID_RE.match(ref):
            return ''
        repo = ref.rsplit('/', 1)[-1].split(':', 1)[0]
        if repo and not cls._IMAGE_ID_RE.match(repo) and cls._NAME_RE.match(repo):
            return repo
        return ''

    @classmethod
    def parse_container_ports(cls, ps_output):
        """`{host port: name}` from `docker ps` in the format `_ps_containers`
        asks for — one container per line, name, image and ports by tab."""
        out = {}
        for line in (ps_output or '').splitlines():
            parts = line.split('\t')
            if len(parts) != 3:
                continue
            label = cls.container_label(parts[0], parts[1])
            if not label:
                continue
            for match in cls._PUBLISHED_PORT_RE.finditer(parts[2]):
                first = int(match.group(1))
                last = int(match.group(2) or first)
                if last < first or last - first > cls._PORT_RANGE_MAX:
                    last = first
                for port in range(first, last + 1):
                    out.setdefault(port, label)
        return out

    @classmethod
    def _ps_containers(cls):
        """`docker ps` output, '' when there is no runtime or it refused, or
        None when it did not answer in time — the one outcome worth asking
        again, after a pause so a hung runtime cannot slow every page."""
        if not shutil.which('docker'):
            return ''
        if time.monotonic() < cls._container_lookup_paused_until:
            return None
        try:
            r = subprocess.run(
                ['docker', 'ps', '--format',
                 '{{.Names}}\t{{.Image}}\t{{.Ports}}'],
                capture_output=True, text=True,
                timeout=cls._CONTAINER_LOOKUP_TIMEOUT)
        except subprocess.TimeoutExpired:
            cls._container_lookup_paused_until = (
                time.monotonic() + cls._CONTAINER_LOOKUP_BACKOFF)
            cls._note_container_lookup(
                f'docker ps gave no answer in {cls._CONTAINER_LOOKUP_TIMEOUT}s;'
                f' not asking again for {cls._CONTAINER_LOOKUP_BACKOFF}s')
            return None
        except (OSError, subprocess.SubprocessError) as e:
            cls._note_container_lookup(f'docker ps could not run: {e}')
            return ''
        if r.returncode != 0:
            why = (r.stderr or '').strip()[:300] or f'exit code {r.returncode}'
            cls._note_container_lookup(f'docker ps failed: {why}')
            return ''
        cls._note_container_lookup('')
        return r.stdout

    @classmethod
    def _note_container_lookup(cls, error):
        """Log a container-lookup failure once per distinct message, and the
        recovery after one. Apps then show their port, never an error."""
        if error == cls._container_lookup_error:
            return
        if error:
            legacy_log('workspace', f'[apps] {error}', file=sys.stderr, flush=True)
        else:
            legacy_log('workspace', '[apps] docker ps is answering again', file=sys.stderr,
                  flush=True)
        cls._container_lookup_error = error

    @classmethod
    def container_names(cls, port_inodes):
        """`{port: name}` for the ports in `{port: inode}` that a container
        publishes. One `docker ps` for the lot, and only for sockets not
        asked about before. Never raises."""
        out = {}
        unknown = {}
        for port, inode in port_inodes.items():
            if inode and inode in cls._container_names:
                out[port] = cls._container_names[inode]
            else:
                unknown[port] = inode
        if not unknown:
            return out
        listing = cls._ps_containers()
        published = cls.parse_container_ports(listing or '')
        for port, inode in unknown.items():
            out[port] = published.get(port, '')
            if inode and listing is not None:
                if len(cls._container_names) >= cls._DETECTED_NAMES_MAX:
                    cls._container_names.clear()
                cls._container_names[inode] = out[port]
        return out

    # --- pin persistence ---

    @staticmethod
    def _ensure_dir():
        os.makedirs(os.path.dirname(AppsManager.PINS_PATH), mode=0o700, exist_ok=True)

    @staticmethod
    def _load_pins():
        if not os.path.exists(AppsManager.PINS_PATH):
            return {}
        try:
            with open(AppsManager.PINS_PATH) as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(data, dict):
            return {}
        out = {}
        for k, v in data.items():
            if not isinstance(v, dict):
                continue
            try:
                out[int(k)] = v
            except (TypeError, ValueError):
                continue
        return out

    @staticmethod
    def _save_pins(pins):
        AppsManager._ensure_dir()
        # JSON keys must be strings; sort for stable diffs.
        on_disk = {str(p): pins[p] for p in sorted(pins.keys())}
        tmp = AppsManager.PINS_PATH + f'.tmp.{os.getpid()}'
        with open(tmp, 'w') as f:
            json.dump(on_disk, f, indent=2)
        os.replace(tmp, AppsManager.PINS_PATH)

    @staticmethod
    def _validate_port(port):
        try:
            p = int(port)
        except (TypeError, ValueError):
            raise ValueError('port must be an integer')
        if not (1 <= p <= 65535):
            raise ValueError('port must be between 1 and 65535')
        return p

    @staticmethod
    def _validate_name(name):
        s = str(name or '').strip()
        if not s:
            raise ValueError('name is required')
        if not AppsManager._NAME_RE.match(s):
            raise ValueError(
                'name must be 1-80 chars; letters, digits, space, _-./@: only'
            )
        return s

    @classmethod
    def add_pin(cls, port, name, strip_prefix=False):
        port = cls._validate_port(port)
        name = cls._validate_name(name)
        pins = cls._load_pins()
        pins[port] = {
            'name': name,
            'strip_prefix': bool(strip_prefix),
            'created_at': time.time(),
        }
        cls._save_pins(pins)
        return pins[port]

    @classmethod
    def remove_pin(cls, port):
        port = cls._validate_port(port)
        pins = cls._load_pins()
        if port in pins:
            del pins[port]
            cls._save_pins(pins)
            return True
        return False

    @classmethod
    def get_pin(cls, port):
        try:
            port = cls._validate_port(port)
        except ValueError:
            return None
        return cls._load_pins().get(port)

    # --- merged view ---

    @classmethod
    def list_apps(cls):
        """Merged list shown on the Applications page: pinned entries first
        (by name), then discovered ones (by port). `kind`/`owner`: app_probe.
        """
        listeners = {entry['port']: entry for entry in cls.parse_listen_ports()}
        pins = cls._load_pins()
        rows = []
        seen = set()
        for port in sorted(pins.keys(), key=lambda p: (pins[p].get('name', '').lower(), p)):
            seen.add(port)
            pin = pins[port]
            listening = port in listeners
            if port in cls.INTERNAL_PORTS:
                rows.append({
                    'port': port, 'name': pin.get('name', ''),
                    'pinned': True, 'status': 'blocked',
                    'strip_prefix': bool(pin.get('strip_prefix')),
                    'addr': listeners.get(port, {}).get('addr', ''),
                })
                continue
            rows.append({
                'port': port, 'name': pin.get('name', ''),
                'pinned': True,
                'status': 'running' if listening else 'stopped',
                'strip_prefix': bool(pin.get('strip_prefix')),
                'addr': listeners.get(port, {}).get('addr', ''),
            })
        # A pin's name is the user's choice and always wins; an unpinned app
        # gets the name its own project gives it, all of them resolved in one
        # pass over /proc rather than one per port. What /proc cannot name —
        # an app in a container — the container runtime is asked about.
        discovered = [p for p in sorted(listeners.keys())
                      if p not in seen and p not in cls.INTERNAL_PORTS]
        names = cls.detected_names(
            [listeners[p].get('inode') for p in discovered])
        names = {p: names.get(listeners[p].get('inode'), '') for p in discovered}
        unnamed = {p: listeners[p].get('inode') for p in discovered
                   if not names[p]}
        if unnamed:
            names.update(cls.container_names(unnamed))
        for port in discovered:
            rows.append({
                'port': port,
                'name': names.get(port, ''),
                'pinned': False, 'status': 'running',
                'strip_prefix': False,
                'addr': listeners[port].get('addr', ''),
            })
        return app_probe.annotate(rows, listeners, cls.socket_owner_pids)

    @classmethod
    def is_proxyable(cls, port):
        """(ok, reason). Called by the proxy before forwarding."""
        try:
            port = cls._validate_port(port)
        except ValueError as e:
            return False, str(e)
        if port in cls.INTERNAL_PORTS:
            return False, f'port {port} is reserved for the workspace'
        listeners = {e['port']: e for e in cls.parse_listen_ports()}
        if port not in listeners:
            return False, f'port {port} is not currently listening on loopback'
        return True, ''

