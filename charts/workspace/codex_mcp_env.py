#!/usr/bin/env python3
"""Let Codex hand the Build or chat id to the workspace MCP servers (#955).

Codex starts each stdio MCP server with a short allow-list of environment
variables (HOME, PATH, USER, ... in codex-rs/rmcp-client) plus the server's own
`env_vars` list. The ids the workspace sets for a Build (KC_TASK_ID) or a chat
(KC_HYPERVISOR_THREAD_ID, KC_RUNNER_CONTEXT) are in neither, so under Codex the
memory server could not say who used a memory (it showed "Unknown session"),
and the dashboard server could not say who searched.

This adds `env_vars = [...]` to those two servers in Codex's config.toml.
`codex mcp add` cannot set `env_vars`, and it rewrites the server's table each
time it runs, so start.sh calls this right after its `codex mcp add` loop.

Safe by construction: it only inserts one line under a server's own header,
then re-parses the result and refuses to write unless the file still parses,
the added lists are exactly ours, and nothing else changed. A server that
already has `env_vars` (someone set them on purpose) is left alone.

    python3 codex_mcp_env.py /home/dev/.codex/config.toml

Exit 0 when the file is right (patched, already set, or no servers to patch);
1 when it could not be read, parsed or written (the file is left unchanged).
"""

import os
import re
import sys
import tomllib

#: The built-in servers that attribute work to a Build or chat.
SERVERS = ('memory', 'dashboard')

#: What they read to know which Build or chat they serve.
FORWARD = ('KC_TASK_ID', 'KC_HYPERVISOR_THREAD_ID', 'KC_RUNNER_CONTEXT')

_LINE = 'env_vars = [' + ', '.join(f'"{name}"' for name in FORWARD) + ']'


def _log(msg, *, error=False):
    print(f'[codex_mcp_env] {msg}', file=sys.stderr if error else sys.stdout, flush=True)


def _header(name):
    """The server's own table header, `[mcp_servers.NAME]`, bare or quoted."""
    n = re.escape(name)
    return re.compile(rf'^\[mcp_servers\.(?:{n}|"{n}")\][ \t]*$', re.MULTILINE)


def patch(text):
    """`(new_text, patched_names)`. Raises ValueError when the result would
    not be exactly the input plus our lists (nothing is written then)."""
    before = tomllib.loads(text)
    servers = before.get('mcp_servers') or {}
    patched = []
    for name in SERVERS:
        entry = servers.get(name)
        if not isinstance(entry, dict) or 'env_vars' in entry:
            continue
        match = _header(name).search(text)
        if match is None:          # e.g. written as an inline table: leave it
            continue
        text = text[:match.end()] + '\n' + _LINE + text[match.end():]
        patched.append(name)

    after = tomllib.loads(text)
    for name in patched:
        if after['mcp_servers'][name].pop('env_vars', None) != list(FORWARD):
            raise ValueError(f'env_vars for {name} did not land as written')
    if after != before:
        raise ValueError('the edit would change more than env_vars')
    return text, patched


def main(argv):
    if len(argv) != 2:
        _log('usage: codex_mcp_env.py <path to config.toml>', error=True)
        return 1
    path = argv[1]
    try:
        with open(path, encoding='utf-8') as f:
            text = f.read()
    except FileNotFoundError:
        _log(f'{path} does not exist; nothing to do')
        return 0
    except OSError as e:
        _log(f'reading {path} failed: {e}', error=True)
        return 1
    try:
        new_text, patched = patch(text)
    except (tomllib.TOMLDecodeError, ValueError) as e:
        _log(f'{path} left unchanged: {e}', error=True)
        return 1
    if not patched:
        _log('nothing to add (already set, or the servers are not registered)')
        return 0
    tmp = path + '.tmp'
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(new_text)
        os.chmod(tmp, os.stat(path).st_mode & 0o7777)
        os.replace(tmp, path)
    except OSError as e:
        _log(f'writing {path} failed: {e}', error=True)
        if os.path.exists(tmp):
            os.remove(tmp)
        return 1
    _log(f'Codex now passes {", ".join(FORWARD)} to: {", ".join(patched)}')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
