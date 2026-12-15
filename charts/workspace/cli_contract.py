"""Single-source-of-truth CLI flag contract & offline smoke test (#944).

Derives the required CLI flags directly from the runtime argv builders
(`hypervisor_session._ADAPTERS`, `runtimes.RUNTIMES`, `publish_summary`,
and `server.ClaudeTaskManager`) so the contract check and production code
cannot drift, and verifies inside the built image that every installed
agent CLI exits 0 on `--version` and still advertises every required flag
in its `--help` output.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import tempfile
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

SUPPORTED_BINARIES: Tuple[str, ...] = (
    'claude',
    'codex',
    'opencode',
    'ante',
    'agy',
)

# Ante and Antigravity install their real binaries under /opt and place
# symlinks under /usr/local/bin pointing to PVC-backed /home/dev paths that
# start.sh populates at pod boot. In a raw `docker run` smoke test before
# start.sh runs, those /usr/local/bin symlinks are dangling, so fall back to
# the baked /opt paths.
_FALLBACK_BINARY_PATHS: Dict[str, str] = {
    'ante': '/opt/ante/ante',
    'agy': '/opt/antigravity/agy',
}

_SUBCOMMAND_PREFIXES: Tuple[Tuple[str, ...], ...] = (
    ('codex', 'exec', 'resume'),
    ('codex', 'exec'),
    ('opencode', 'run'),
)

# Flags that a CLI accepts at runtime (e.g. publish_summary's --max-turns)
# but intentionally omits from `--help` output in the pinned version.
# publish_summary.py itself only gates on its `needed` subset in `--help`.
_UNLISTED_HELP_FLAGS: Dict[Tuple[str, ...], frozenset] = {
    ('claude',): frozenset({'--max-turns'}),
}


def resolve_binary(name: str) -> Optional[str]:
    """Return the executable path for `name`, checking PATH then /opt fallbacks."""
    found = shutil.which(name)
    if found:
        return found
    fallback = _FALLBACK_BINARY_PATHS.get(name)
    if fallback and os.path.isfile(fallback) and os.access(fallback, os.X_OK):
        return fallback
    return None


def split_command_and_flags(argv: Sequence[str]) -> Tuple[Tuple[str, ...], List[str]]:
    """Split an argv into `(command_tuple, sorted_unique_flags)`."""
    if not argv:
        return (), []
    cmd: Tuple[str, ...] = (argv[0],)
    for prefix in _SUBCOMMAND_PREFIXES:
        n = len(prefix)
        if tuple(argv[:n]) == prefix:
            cmd = prefix
            break
    flags: List[str] = []
    seen = set()
    for tok in argv[len(cmd):]:
        if not tok.startswith('-') or tok == '-':
            continue
        flag = tok.split('=', 1)[0]
        if flag not in seen:
            seen.add(flag)
            flags.append(flag)
    return cmd, flags


def flag_in_help(flag: str, help_text: str) -> bool:
    """Return True if `flag` appears as a distinct option token in `help_text`."""
    pattern = r'(?:^|[\s,])' + re.escape(flag) + r'(?:$|[\s,=<\[\(])'
    return re.search(pattern, help_text, re.MULTILINE) is not None


def _record_argv(contracts: Dict[Tuple[str, ...], set], argv: Sequence[str]) -> None:
    if not argv or argv[0] not in SUPPORTED_BINARIES:
        return
    cmd, flags = split_command_and_flags(argv)
    bucket = contracts.setdefault(cmd, set())
    bucket.update(flags)


def _collect_from_hypervisor(contracts: Dict[Tuple[str, ...], set]) -> None:
    import hypervisor_session

    sample_uuid = '00000000-0000-4000-8000-000000000001'
    adapter_contexts: Dict[str, List[Tuple[Dict[str, object], bool]]] = {
        'claude': [
            ({'preamble': 'p', 'model': 'opus', 'lost_bg_watchers': ['w'],
              'workdir': '/tmp'}, True),
            ({'claude_session_id': sample_uuid, 'model': 'opus',
              'workdir': '/tmp'}, False),
        ],
        'ante': [
            ({'preamble': 'p', 'workdir': '/tmp'}, True),
            ({'ante_session_id': 'sid-1', 'workdir': '/tmp'}, False),
        ],
        'opencode': [
            ({'preamble': 'p',
              'cli_cmd': "opencode --model 'openrouter/anthropic/claude-sonnet-5.5'",
              'model': 'anthropic/claude-sonnet-5.5',
              'opencode_session_id': 'sid-1',
              'workdir': '/tmp'}, True),
        ],
        'codex': [
            ({'preamble': 'p', 'model': 'o3', 'effort': 'high',
              'workdir': '/tmp'}, True),
            ({'codex_session_id': 'sid-1', 'model': 'o3', 'effort': 'high',
              'workdir': '/tmp'}, False),
        ],
        'antigravity': [
            ({'preamble': 'p', 'model': 'gemini-2.5-pro', 'effort': 'high',
              'agy_conversation_id': 'sid-1', 'workdir': '/tmp'}, True),
        ],
    }
    for kind, ctx_list in adapter_contexts.items():
        adapter = hypervisor_session._ADAPTERS[kind]
        for ctx, first in ctx_list:
            spec = adapter.build(dict(ctx), 'smoke', first)
            _record_argv(contracts, spec['argv'])


def _collect_from_runtimes(contracts: Dict[Tuple[str, ...], set]) -> None:
    import runtimes

    for name, entry in runtimes.RUNTIMES.items():
        skip_flag = entry.get('skip_permissions_flag')
        skip = [skip_flag] if skip_flag else []
        if name == 'antigravity':
            effort = ['--effort', 'high']
        elif name == 'codex':
            effort = ['-c', 'model_reasoning_effort=high']
        else:
            effort = []
        for key in ('launch_args', 'orch_launch_args', 'headless_args'):
            template = entry.get(key)
            if not template:
                continue
            rendered = runtimes.render(
                name, template,
                quote=shlex.quote,
                model='smoke-model',
                prompt='smoke-prompt',
                arg='smoke-arg',
                skip=skip,
                effort=effort,
            )
            prefix = entry.get('shell_prefix') or ''
            if prefix and rendered.startswith(prefix):
                rendered = rendered[len(prefix):]
            _record_argv(contracts, shlex.split(rendered))


def _collect_from_publish_summary(contracts: Dict[Tuple[str, ...], set]) -> None:
    import publish_summary

    _record_argv(contracts, publish_summary.build_summary_argv())


def _collect_from_server(contracts: Dict[Tuple[str, ...], set]) -> None:
    import server

    mgr = server.ClaudeTaskManager
    prev_sid = mgr._CLAUDE_SESSION_ID_SUPPORTED
    prev_resume = mgr._CLAUDE_RESUME_SUPPORTED
    try:
        mgr._CLAUDE_SESSION_ID_SUPPORTED = True
        mgr._CLAUDE_RESUME_SUPPORTED = True
        sample_uuid = '00000000-0000-4000-8000-000000000001'
        for sid, resume_sid in ((sample_uuid, ''), ('', sample_uuid)):
            frags, _ = mgr._claude_session_args('opus', sid, resume_sid)
            for frag in frags:
                _record_argv(contracts, ['claude', *shlex.split(frag)])
    finally:
        mgr._CLAUDE_SESSION_ID_SUPPORTED = prev_sid
        mgr._CLAUDE_RESUME_SUPPORTED = prev_resume


def collect_cli_contracts() -> Dict[Tuple[str, ...], List[str]]:
    """Extract `{command_tuple: sorted_flags}` from all runtime argv builders."""
    raw: Dict[Tuple[str, ...], set] = {}
    _collect_from_hypervisor(raw)
    _collect_from_runtimes(raw)
    _collect_from_publish_summary(raw)
    _collect_from_server(raw)
    return {cmd: sorted(flags) for cmd, flags in sorted(raw.items())}


def run_smoke_check(
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    resolver: Callable[[str], Optional[str]] = resolve_binary,
    contracts: Optional[Dict[Tuple[str, ...], List[str]]] = None,
    env: Optional[Dict[str, str]] = None,
) -> Tuple[bool, List[str]]:
    """Verify `--version` and `--help` flag contracts for all agent CLIs.

    Runs offline with an isolated temporary HOME when `env` is not provided.
    Returns `(passed, report_lines)`.
    """
    if contracts is None:
        contracts = collect_cli_contracts()

    report: List[str] = []
    ok = True
    tmp_home: Optional[str] = None
    if env is None:
        tmp_home = tempfile.mkdtemp(prefix='kc-cli-smoke-')
        run_env = {'PATH': os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin'),
                   'HOME': tmp_home}
    else:
        run_env = dict(env)

    try:
        resolved: Dict[str, str] = {}
        for binary in SUPPORTED_BINARIES:
            path = resolver(binary)
            if not path:
                ok = False
                report.append(f'FAIL {binary}: binary not found on PATH or /opt fallback')
                continue
            resolved[binary] = path
            try:
                res = runner(
                    [path, '--version'],
                    capture_output=True, text=True, timeout=20, env=run_env,
                )
            except Exception as exc:
                ok = False
                report.append(f'FAIL {binary} --version: {exc}')
                continue
            ver_out = ((res.stdout or '') + (res.stderr or '')).strip().splitlines()
            ver_line = ver_out[0] if ver_out else '(no output)'
            if res.returncode != 0:
                ok = False
                report.append(f'FAIL {binary} --version (rc={res.returncode}): {ver_line}')
            else:
                report.append(f'OK   {binary} --version: {ver_line}')

        for cmd_tuple, flags in sorted(contracts.items()):
            binary = cmd_tuple[0]
            path = resolved.get(binary)
            if not path:
                ok = False
                report.append(f'FAIL {" ".join(cmd_tuple)}: skipped (binary missing)')
                continue
            argv = [path, *cmd_tuple[1:], '--help']
            try:
                res = runner(
                    argv,
                    capture_output=True, text=True, timeout=20, env=run_env,
                )
            except Exception as exc:
                ok = False
                report.append(f'FAIL {" ".join(cmd_tuple)} --help: {exc}')
                continue
            if res.returncode != 0:
                ok = False
                report.append(f'FAIL {" ".join(cmd_tuple)} --help (rc={res.returncode})')
                continue
            help_text = (res.stdout or '') + '\n' + (res.stderr or '')
            unlisted = _UNLISTED_HELP_FLAGS.get(cmd_tuple, frozenset())
            checked_flags = [f for f in flags if f not in unlisted]
            missing = [f for f in checked_flags if not flag_in_help(f, help_text)]
            if missing:
                ok = False
                report.append(
                    f'FAIL {" ".join(cmd_tuple)}: missing flags in --help: {", ".join(missing)}'
                )
            else:
                report.append(
                    f'OK   {" ".join(cmd_tuple)}: {len(checked_flags)} flags verified ({", ".join(checked_flags)})'
                )
    finally:
        if tmp_home:
            shutil.rmtree(tmp_home, ignore_errors=True)

    return ok, report


def main() -> int:
    ok, report = run_smoke_check()
    for line in report:
        print(line)
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
