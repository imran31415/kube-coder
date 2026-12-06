"""DevcontainerManager: the impure half of devcontainer.json support, moved
out of server.py.

Cut out unchanged. server.py re-exports it, so `server.DevcontainerManager`
and `handlers.server.DevcontainerManager` are this same class.

It still reads a few names that live in server.py. Importing server for them
would be a cycle, and in the pod (`python3 server.py`, so `__main__`) it would
execute a second copy of the file. server.py hands them over with `bind()`
instead, just before its `__main__` block; until then each is a placeholder.
`bind()` copies values, so a test that changes one of these must change it on
this module (`devcontainer_manager.READONLY_MODE = True`), not on server.
"""
from observability_logging import legacy_log
import subprocess
import os
import sys
import json
import time
import re
import threading
import signal


#: What server.py hands over in bind().
_FROM_SERVER = ('AppsManager', 'EventBroker', 'WorkspaceManager', 'READONLY_MODE',
                'devcontainer', '_DEVCONTAINER_AVAILABLE')

AppsManager = EventBroker = WorkspaceManager = devcontainer = None
READONLY_MODE = _DEVCONTAINER_AVAILABLE = False


def bind(module):
    """Copy the `_FROM_SERVER` names from server.py's module object."""
    g = globals()
    for name in _FROM_SERVER:
        g[name] = getattr(module, name)


class DevcontainerManager:
    """The impure half of devcontainer.json support (#594).

    devcontainer.py locates, parses, normalizes and classifies — and imports no
    subprocess. Everything that TOUCHES the workspace lives here, because it
    needs AppsManager, EventBroker and READONLY_MODE, and a pure module that
    imported `server` for them would be a cycle. Same split as skills
    (pure model + impure syncer).

    THE SAFETY CONTRACT, in one table, because it is the whole feature:

        discover() / brief() / any GET       never executes anything
        POST /apply with hooks: []           appliers only, no execution
        POST /apply with hooks               executes, and only after the
                                             caller echoes back the config
                                             hash it was shown
        boot pass                            postStart only, and only with a
                                             per-workdir opt-in AND an
                                             unchanged hash AND the chart flag

    The hash echo is a compare-and-swap, not decoration. Without it, a
    `git pull` between the confirm dialog rendering the command text and the
    user clicking OK means they authorized command A and command B ran. A
    `postStartCommand` that rewrites its own devcontainer.json is the same
    attack from inside.

    Boot never runs postCreate even when it is pending: a ten-minute `npm ci`
    would delay every pod start, and a user restarting to escape a broken
    state would re-trigger exactly what broke it.
    """

    ENABLED = os.environ.get('DEVCONTAINER_ENABLED', 'true').lower() == 'true'
    AUTO_APPLY = os.environ.get('DEVCONTAINER_AUTO_APPLY', 'true').lower() == 'true'
    try:
        TIMEOUT = max(30, int(os.environ.get('DEVCONTAINER_TIMEOUT', '900')))
    except (TypeError, ValueError):
        TIMEOUT = 900

    HOME_DEV = '/home/dev'
    # Lifecycle commands run with HOME=/home/dev, NOT the /home/ubuntu that
    # interactive shells use (start.sh). server.py's own HOME is already
    # /home/dev (devlaptop/Dockerfile sets USER dev / WORKDIR /home/dev and the
    # deployment never overrides it), so this is belt-and-braces — but it is
    # what makes `nvm`/`pip --user` land on the PVC and survive a restart.
    HOOK_HOME = '/home/dev'
    CODE_SERVER_USER_DIR = '/home/dev/.local/share/code-server/User'
    CODE_SERVER_DATA_DIR = '/home/dev/.local/share/code-server'
    CODE_SERVER_EXT_DIR = '/home/dev/.local/share/code-server/extensions'
    SETTINGS_PATH = os.path.join(CODE_SERVER_USER_DIR, 'settings.json')
    EXTENSION_TIMEOUT = 180
    LOG_CAP_BYTES = 1024 * 1024
    LOG_TAIL_BYTES = 8192
    POLL_SECONDS = 0.25

    # One run per workdir. A second POST while a hook is running gets 409
    # rather than a second `npm ci` racing the first over node_modules.
    _lock = threading.Lock()
    _running = {}

    # ── availability / validation ────────────────────────────────────────

    @classmethod
    def available(cls):
        """Gated on its own flag, NOT on cto_available(). Reading the file a
        repo already carries is a workspace capability; the CTO gate is about
        whether CTO mode is offered, and a deployment can reasonably have one
        without the other."""
        return bool(cls.ENABLED and _DEVCONTAINER_AVAILABLE)

    @classmethod
    def resolve_workdir(cls, raw):
        """(abs_path, error). Confined to /home/dev — realpath-compared with a
        separator on the prefix, so neither `/home/dev/../etc` nor a lookalike
        sibling like `/home/devious` passes. Same idiom as
        _resolve_under_home_dev."""
        if not raw or not isinstance(raw, str):
            return '', 'workdir is required'
        confine = os.path.realpath(cls.HOME_DEV)
        path = os.path.realpath(raw)
        if path != confine and not path.startswith(confine + os.sep):
            return '', f'workdir must be under {confine}'
        if not os.path.isdir(path):
            return '', 'workdir is not a directory'
        return path, ''

    # ── read side ────────────────────────────────────────────────────────

    @classmethod
    def describe(cls, workdir):
        """Everything the UI needs for one workdir: the parsed file, what we
        have already done, and the derived per-hook status."""
        parsed = devcontainer.parse(workdir)
        record = devcontainer.get_record(workdir)
        out = dict(parsed)
        out['applied'] = {
            'ports_pinned': record.get('ports_pinned') or [],
            'extensions_installed': record.get('extensions_installed') or [],
            'settings_written': record.get('settings_written') or {},
            'env': record.get('env') or {},
            'applied_at': record.get('applied_at'),
            'auto_apply': bool(record.get('auto_apply')),
            'consented_hash': record.get('consented_hash', ''),
        }
        out['lifecycle_status'] = devcontainer.lifecycle_status(parsed, record) \
            if not parsed.get('error') else {}
        out['busy'] = workdir in cls._running
        return out

    @classmethod
    def scan(cls):
        """One pass over the workspace dirs, so the SPA never fans out N
        requests to find out which projects even have a devcontainer."""
        out = []
        for d in WorkspaceManager.list_dirs():
            try:
                summary = devcontainer.summarize(d['path'])
            except Exception:          # a bad file must not break the list
                continue
            if not summary.get('found'):
                continue
            summary['workdir'] = d['path']
            summary['label'] = d['label']
            out.append(summary)
        return out

    # ── appliers (no execution) ──────────────────────────────────────────

    @classmethod
    def apply_ports(cls, parsed, record):
        """Pin declared ports on the Applications page.

        AppsManager already merges discovered LISTENs with declared pins, which
        is exactly forwardPorts semantics — a port stays listed with its label
        whether or not the process happens to be up.

        Never clobbers: a port the user already named by hand keeps that name
        and is reported as a conflict. Two repos both forwarding 3000 is the
        common case and the second one silently renaming the first would be a
        bug you would never trace back to here.
        """
        pinned, conflicts = [], []
        already = set(record.get('ports_pinned') or [])
        for entry in parsed.get('ports') or []:
            port, label = entry['port'], entry['label']
            existing = AppsManager.get_pin(port)
            if existing and port not in already:
                conflicts.append({
                    'port': port, 'label': label,
                    'existing': existing.get('name', ''),
                    'reason': 'already pinned under another name — left alone'})
                continue
            try:
                AppsManager.add_pin(port, label)
                pinned.append(port)
            except ValueError as e:
                conflicts.append({'port': port, 'label': label,
                                  'existing': '', 'reason': str(e)})
        return pinned, conflicts

    @classmethod
    def _read_settings(cls):
        try:
            with open(cls.SETTINGS_PATH, 'r', encoding='utf-8') as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    @classmethod
    def apply_settings(cls, parsed, record):
        """Merge customizations.vscode.settings into code-server's settings.json.

        NEVER CLOBBERS A HAND EDIT. A key is written only when it is absent, or
        when its current value is exactly what we last wrote for it. start.sh
        seeds this file on first run only, and users edit it — silently
        reverting someone's editor preference because a repo disagreed is the
        kind of bug that gets a feature switched off.
        """
        want = parsed.get('settings') or {}
        if not want:
            return {}, []
        previous = record.get('settings_written') or {}
        current = cls._read_settings()
        written, skipped = {}, []
        merged = dict(current)
        for key, value in want.items():
            if key in current and current[key] != previous.get(key, object()):
                skipped.append({'key': key,
                                'reason': 'edited in the workspace — left alone'})
                continue
            if current.get(key, object()) == value:
                written[key] = value      # already correct; still record it
                continue
            merged[key] = value
            written[key] = value
        if not written:
            return {}, skipped
        os.makedirs(cls.CODE_SERVER_USER_DIR, exist_ok=True)
        tmp = f'{cls.SETTINGS_PATH}.tmp.{os.getpid()}'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(merged, f, indent=2, sort_keys=True)
        os.replace(tmp, cls.SETTINGS_PATH)
        return written, skipped

    @classmethod
    def _installed_extensions(cls):
        try:
            names = os.listdir(cls.CODE_SERVER_EXT_DIR)
        except OSError:
            return set()
        out = set()
        for n in names:
            # Directories are `<publisher>.<name>-<version>`; strip the version.
            out.add(re.sub(r'-\d[\w.\-]*$', '', n).lower())
        return out

    @classmethod
    def apply_extensions(cls, parsed, record):
        """Install declared extensions into the PVC-backed extensions dir.

        argv list, shell=False, always. code-server's --install-extension also
        accepts a FILESYSTEM PATH, so a shell string built from a repo-supplied
        value is arbitrary editor code execution out of the cloned tree. The id
        regex in devcontainer.py is the first guard; this is the second.

        One failure does not abort the rest — a marketplace hiccup on extension
        three should not lose extensions four and five.
        """
        want = parsed.get('extensions') or []
        if not want:
            return [], []
        installed_now = cls._installed_extensions()
        done = list(record.get('extensions_installed') or [])
        installed, failed = [], []
        for ext in want:
            base = ext.split('@', 1)[0].lower()
            if base in installed_now or ext in done:
                installed.append(ext)
                continue
            argv = ['code-server', '--install-extension', ext,
                    '--extensions-dir', cls.CODE_SERVER_EXT_DIR,
                    '--user-data-dir', cls.CODE_SERVER_DATA_DIR]
            try:
                proc = subprocess.run(argv, capture_output=True, text=True,
                                      timeout=cls.EXTENSION_TIMEOUT)
            except (OSError, subprocess.SubprocessError) as e:
                failed.append({'id': ext, 'reason': str(e)[:200]})
                continue
            if proc.returncode == 0:
                installed.append(ext)
            else:
                failed.append({
                    'id': ext,
                    'reason': (proc.stderr or proc.stdout or
                               f'exit {proc.returncode}').strip()[:200]})
        return installed, failed

    @classmethod
    def env_for_workdir(cls, workdir):
        """containerEnv/remoteEnv for a task launched in this workdir.

        Read-through from the file — not from state — so removing a variable
        from devcontainer.json takes effect immediately rather than lingering
        until someone re-applies. Returns {} for everything that is not an
        applied devcontainer, and never raises: a task launch must not fail
        because a repo shipped a broken JSON file.
        """
        if not cls.available():
            return {}
        try:
            wd, err = cls.resolve_workdir(workdir)
            if err:
                return {}
            record = devcontainer.get_record(wd)
            if not record.get('applied_at'):
                return {}
            parsed = devcontainer.parse(wd)
            if parsed.get('error'):
                return {}
            return dict(parsed.get('env') or {})
        except Exception as e:
            legacy_log('workspace', f'[devcontainer] env lookup failed for {workdir}: {e}',
                  file=sys.stderr)
            return {}

    # ── lifecycle execution ──────────────────────────────────────────────

    @classmethod
    def _spawn(cls, entry, cwd, env, log_file):
        """One command as its own process GROUP.

        start_new_session=True is not a nicety: without it a runaway
        `npm install` that spawns children outlives the SIGTERM we send on
        timeout, and the workspace keeps burning CPU with nothing tracking it.

        String -> ['bash', '-lc', s] per the spec. Array -> exec'd directly with
        shell=False. The two are never mixed: concatenating an argv list into a
        shell string would re-introduce quoting bugs the array form exists to
        avoid.
        """
        if entry['kind'] == 'argv':
            argv = list(entry['command'])
        else:
            argv = ['bash', '-lc', entry['command']]
        return subprocess.Popen(
            argv, cwd=cwd, env=env,
            stdout=log_file, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True)

    @classmethod
    def _kill_group(cls, proc):
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (OSError, AttributeError):
            proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (OSError, AttributeError):
                proc.kill()

    @classmethod
    def _await(cls, proc, log_path, started):
        """Wait for one command, enforcing BOTH the timeout and the log cap.

        Returns (exit_code, reason) where reason is '' | 'timeout' | 'log_cap'.

        Polling rather than a plain proc.wait(timeout=): the log is the other
        way this can hurt the workspace. `npm install` with a verbose
        postinstall can emit hundreds of MB, and /home/dev is the PVC every
        other feature depends on — a full volume breaks memory, tasks and the
        project registry, not just this run. A wait() that only watches the
        clock would let that happen for the full 15 minutes.

        The cap is a CONTAINMENT bound, not a byte-exact one: the child writes
        to the file directly, so overshoot is (write rate × POLL_SECONDS). A
        pathological writer can exceed the cap several-fold in one interval.
        The alternative — piping every byte through a Python reader thread —
        would make this process the throughput bottleneck for every legitimate
        build, which is a worse trade for a mechanism whose job is to stop a
        runaway, not to trim a log.
        """
        deadline = started + cls.TIMEOUT
        while True:
            try:
                code = proc.wait(timeout=cls.POLL_SECONDS)
                return code, ''
            except subprocess.TimeoutExpired:
                pass
            if time.time() >= deadline:
                cls._kill_group(proc)
                return -1, 'timeout'
            try:
                if os.path.getsize(log_path) > cls.LOG_CAP_BYTES:
                    cls._kill_group(proc)
                    return -1, 'log_cap'
            except OSError:
                pass

    @classmethod
    def _tail(cls, path):
        try:
            size = os.path.getsize(path)
            with open(path, 'r', encoding='utf-8', errors='replace') as f:
                if size > cls.LOG_TAIL_BYTES:
                    f.seek(size - cls.LOG_TAIL_BYTES)
                return f.read()[-cls.LOG_TAIL_BYTES:]
        except OSError:
            return ''

    @classmethod
    def run_hook(cls, workdir, hook, parsed, base_env=None):
        """Run every command in one hook, in order. Returns the state record.

        Non-zero exit stops the chain, per the spec: `npm ci` failing means
        `npm run build` is going to fail too, and running it anyway buries the
        real error under a second one.
        """
        cmds = (parsed.get('lifecycle') or {}).get(hook) or []
        if not cmds:
            return {'status': 'none'}
        devcontainer.ensure_dirs()
        log_path = devcontainer.log_path_for(workdir, hook)
        cwd = parsed.get('workspace_folder') or workdir
        if not os.path.isdir(cwd):
            cwd = workdir
        env = dict(os.environ)
        env.update(base_env or {})
        env.update(parsed.get('env') or {})
        env['HOME'] = cls.HOOK_HOME
        env['DEVCONTAINER'] = 'true'
        env['REMOTE_CONTAINERS'] = 'true'

        started = time.time()
        result = {'status': 'ok', 'exit_code': 0, 'ran_at': started,
                  'log_path': log_path,
                  'hook_hash': (parsed.get('hook_hashes') or {}).get(hook, ''),
                  'boot_id': devcontainer.boot_id()}
        with open(log_path, 'w', encoding='utf-8') as log_file:
            for entry in cmds:
                log_file.write(f'\n$ {entry["display"]}\n')
                log_file.flush()
                try:
                    proc = cls._spawn(entry, cwd, env, log_file)
                except (OSError, ValueError) as e:
                    result.update({'status': 'failed', 'exit_code': -1})
                    log_file.write(f'\n[devcontainer] could not start: {e}\n')
                    break
                code, why = cls._await(proc, log_path, started)
                if why == 'timeout':
                    log_file.write(
                        f'\n[devcontainer] timed out after {cls.TIMEOUT}s '
                        '— killed the whole process group\n')
                    result.update({'status': 'timed_out', 'exit_code': -1})
                    break
                if why == 'log_cap':
                    log_file.write(
                        f'\n[devcontainer] log exceeded {cls.LOG_CAP_BYTES} '
                        'bytes — killed the whole process group\n')
                    result.update({'status': 'failed', 'exit_code': -1})
                    break
                if code != 0:
                    log_file.write(f'\n[devcontainer] exited {code}; '
                                   'stopping the remaining commands\n')
                    result.update({'status': 'failed', 'exit_code': code})
                    break
        result['finished_at'] = time.time()
        result['log_tail'] = cls._tail(log_path)
        return result

    @classmethod
    def _run_hooks_async(cls, workdir, hooks, parsed):
        def _worker():
            try:
                for hook in devcontainer.HOOKS:
                    if hook not in hooks:
                        continue
                    record = devcontainer.get_record(workdir)
                    life = dict(record.get('lifecycle') or {})
                    life[hook] = {'status': 'running',
                                  'ran_at': time.time(),
                                  'hook_hash': (parsed.get('hook_hashes')
                                                or {}).get(hook, '')}
                    record['lifecycle'] = life
                    devcontainer.put_record(workdir, record)
                    cls._publish(workdir, hook, 'running')

                    result = cls.run_hook(workdir, hook, parsed)

                    record = devcontainer.get_record(workdir)
                    life = dict(record.get('lifecycle') or {})
                    life[hook] = result
                    record['lifecycle'] = life
                    devcontainer.put_record(workdir, record)
                    cls._publish(workdir, hook, result.get('status'))
                    if result.get('status') not in ('ok', 'none'):
                        break
            except Exception as e:      # a worker crash must not wedge the lock
                legacy_log('workspace', f'[devcontainer] hook run failed for {workdir}: {e}',
                      file=sys.stderr)
            finally:
                with cls._lock:
                    cls._running.pop(workdir, None)
                cls._publish(workdir, '', 'idle')

        thread = threading.Thread(target=_worker, daemon=True,
                                  name=f'devcontainer-{os.path.basename(workdir)}')
        thread.start()
        return thread

    @staticmethod
    def _publish(workdir, hook, status):
        try:
            EventBroker.publish('devcontainer.changed',
                                {'workdir': workdir, 'hook': hook,
                                 'status': status})
        except Exception:
            pass

    # ── apply ────────────────────────────────────────────────────────────

    @classmethod
    def apply(cls, workdir, hooks=None, config_hash=None, auto_apply=None):
        """Apply a devcontainer.json to this workspace. Returns (result, error).

        Appliers run synchronously — they are fast, deterministic, and their
        outcome is what the user wants to see immediately. Hooks start in a
        daemon thread and the caller gets 202: a ten-minute `npm ci` inside the
        request handler blocks a ThreadingHTTPServer worker until the browser
        gives up, and the user then retries and runs the install twice.
        """
        hooks = [h for h in (hooks or []) if h in devcontainer.HOOKS]
        parsed = devcontainer.parse(workdir)
        if not parsed.get('found'):
            return None, ('not_found', 'no devcontainer.json in this directory')
        if parsed.get('error'):
            return None, ('invalid', parsed['error'])

        if hooks:
            # Compare-and-swap on the file the user was actually shown.
            if not config_hash:
                return None, ('hash_required',
                              'config_hash is required when running commands')
            if config_hash != parsed['config_hash']:
                return None, ('hash_mismatch',
                              'devcontainer.json changed since it was shown — '
                              'reload and confirm the new commands')
            with cls._lock:
                if workdir in cls._running:
                    return None, ('busy', 'a devcontainer run is already in '
                                          'progress for this directory')
                cls._running[workdir] = time.time()

        record = devcontainer.get_record(workdir)
        try:
            pinned, port_conflicts = cls.apply_ports(parsed, record)
            settings_written, settings_skipped = cls.apply_settings(parsed, record)
            extensions, extension_failures = cls.apply_extensions(parsed, record)
        except Exception as e:
            with cls._lock:
                cls._running.pop(workdir, None)
            return None, ('apply_failed', str(e))

        record['config_hash'] = parsed['config_hash']
        record['consented_hash'] = config_hash or record.get('consented_hash', '')
        if auto_apply is not None:
            record['auto_apply'] = bool(auto_apply)
        record['ports_pinned'] = sorted(
            set(record.get('ports_pinned') or []) | set(pinned))
        record['extensions_installed'] = sorted(
            set(record.get('extensions_installed') or []) | set(extensions))
        merged_settings = dict(record.get('settings_written') or {})
        merged_settings.update(settings_written)
        record['settings_written'] = merged_settings
        record['env'] = dict(parsed.get('env') or {})
        record['applied_at'] = time.time()
        record.setdefault('lifecycle', {})
        devcontainer.put_record(workdir, record)
        cls._publish(workdir, '', 'applied')

        result = {
            'workdir': workdir,
            'config_hash': parsed['config_hash'],
            'ports_pinned': pinned, 'port_conflicts': port_conflicts,
            'settings_written': sorted(settings_written.keys()),
            'settings_skipped': settings_skipped,
            'extensions_installed': extensions,
            'extension_failures': extension_failures,
            'env': sorted((parsed.get('env') or {}).keys()),
            'hooks_started': hooks,
            'unsupported': parsed.get('unsupported') or [],
        }
        if hooks:
            cls._run_hooks_async(workdir, hooks, parsed)
        return result, None

    @classmethod
    def reset(cls, workdir, unpin_ports=False):
        """Forget that we applied anything here, so the next apply starts clean.

        Settings and extensions are NOT rolled back. Silently uninstalling an
        extension the user now relies on, or reverting an editor setting they
        have since come to expect, is worse than leaving them — and the user
        can remove either by hand. Ports are opt-in because those we did create
        under a name from the repo.
        """
        record = devcontainer.get_record(workdir)
        unpinned = []
        if unpin_ports:
            for port in record.get('ports_pinned') or []:
                try:
                    if AppsManager.remove_pin(port):
                        unpinned.append(port)
                except ValueError:
                    pass
        existed = devcontainer.drop_record(workdir)
        cls._publish(workdir, '', 'reset')
        return {'workdir': workdir, 'cleared': existed, 'unpinned': unpinned}

    # ── boot pass ────────────────────────────────────────────────────────

    @classmethod
    def boot_pass(cls):
        """Re-run postStart once per pod boot, for workdirs that opted in.

        Three independent conditions, all required: the chart flag, a
        per-workdir `auto_apply` the user set explicitly, and a config hash
        still equal to the one they consented to. Anything less and a pod
        restart becomes a way to run whatever the repo last committed.
        """
        if not cls.available() or not cls.AUTO_APPLY or READONLY_MODE:
            return {'ran': [], 'skipped': 'disabled'}
        ran, skipped = [], []
        state = devcontainer.read_state()
        for workdir, record in (state.get('workdirs') or {}).items():
            if not record.get('auto_apply'):
                continue
            wd, err = cls.resolve_workdir(workdir)
            if err:
                skipped.append({'workdir': workdir, 'reason': err})
                continue
            parsed = devcontainer.parse(wd)
            if not parsed.get('found') or parsed.get('error'):
                skipped.append({'workdir': workdir, 'reason': 'missing or invalid'})
                continue
            if parsed['config_hash'] != record.get('consented_hash'):
                skipped.append({'workdir': workdir,
                                'reason': 'devcontainer.json changed since consent'})
                continue
            status = devcontainer.lifecycle_status(parsed, record)
            if status.get('postStart', {}).get('status') != 'pending':
                continue
            with cls._lock:
                if wd in cls._running:
                    continue
                cls._running[wd] = time.time()
            cls._run_hooks_async(wd, ['postStart'], parsed)
            ran.append(wd)
        return {'ran': ran, 'skipped': skipped}

    @classmethod
    def start_boot_pass(cls, delay_seconds=20):
        """Fire boot_pass once, off the request path, after the workspace has
        settled. A daemon thread rather than a separate python3 invocation from
        start.sh, so it shares this process's state and cannot outlive it."""
        if not cls.available() or not cls.AUTO_APPLY:
            return False

        def _later():
            time.sleep(delay_seconds)
            try:
                out = cls.boot_pass()
                if out.get('ran'):
                    legacy_log('workspace', f'[devcontainer] boot pass ran postStart for '
                          f'{len(out["ran"])} workdir(s)')
            except Exception as e:
                legacy_log('workspace', f'[devcontainer] boot pass failed: {e}', file=sys.stderr)

        threading.Thread(target=_later, daemon=True,
                         name='devcontainer-boot').start()
        return True
