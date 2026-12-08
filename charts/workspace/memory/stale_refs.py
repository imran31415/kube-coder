"""Find file paths a memory names that no longer exist (#956).

A memory saying "the config lives in /home/dev/app/config.yaml" turns wrong
the day that file moves, and nothing tells the agent reading it. This checks
the paths a memory's text names, at read time, with no LLM and no index:

- an absolute workspace path (/home/dev/...) is checked as written, but only
  when the workspace root exists (so a dev machine without /home/dev does not
  report every such path as gone);
- a repo-relative path (src/app/main.py) is checked only against the caller's
  working folder, and only when the path's first folder exists there, so a
  memory about some other repo is not reported as stale.

Best-effort and never raises: a path that cannot be checked counts as
present, so a warning only ever names a file that is really gone. Shared by
the server and the memory MCP process (both import the `memory` package).
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, Iterable, List, Optional

# Paths checked per memory. Bounds the stat() calls one read can cost.
MAX_REFS = 10

# Characters of a value scanned for paths. A value may be 256 KiB and a list
# response carries hundreds of rows; the paths that matter come early.
SCAN_CHARS = 20_000

WORKSPACE_ROOT = '/home/dev'

# A path must not continue a word, URL or other path: `https://host/home/dev`
# and `~/home/dev` are not workspace paths.
_NOT_AFTER = r'(?<![\w.~/:@-])'

# Repo-relative: at least one folder, ending in a file name with an extension
# (`src/app.py`, `charts/workspace/start.sh`). Bare words like `and/or` or
# `owner/repo` have no extension and are skipped.
_REL_RE = re.compile(_NOT_AFTER + r'((?:\.?/)?(?:[\w.-]+/)+[\w-][\w.-]*\.[A-Za-z0-9]{1,10})(?![\w/])')

# Trailing punctuation a sentence puts after a path.
_TRAILING = '.,;:'


def _abs_re(root: str) -> re.Pattern:
    return re.compile(_NOT_AFTER + re.escape(root) + r'/[\w.@+-][\w.@+/-]*')


_ABS_RE = _abs_re(WORKSPACE_ROOT)


def _exists(path: str) -> bool:
    """os.path.exists, but a path that cannot be checked counts as present."""
    try:
        return os.path.exists(path)
    except (OSError, ValueError):
        return True


def _is_dir(path: str) -> bool:
    try:
        return os.path.isdir(path)
    except (OSError, ValueError):
        return False


def _absolute_refs(text: str, root: str) -> List[str]:
    pattern = _ABS_RE if root == WORKSPACE_ROOT else _abs_re(root)
    return [m.group(0).rstrip(_TRAILING) for m in pattern.finditer(text)]


def _relative_refs(text: str) -> List[str]:
    out = []
    for m in _REL_RE.finditer(text):
        path = m.group(1).rstrip(_TRAILING)
        if path.startswith('./'):
            path = path[2:]
        if path.startswith('/') or path.startswith('../'):
            continue        # absolute (handled above) or outside the folder
        out.append(path)
    return out


def find_stale_refs(text: Any, base_dir: Optional[str] = None, *,
                    root: str = WORKSPACE_ROOT) -> List[str]:
    """The paths named in `text` that no longer exist, as written, in order
    of first appearance. At most MAX_REFS paths are checked.

    `base_dir` is the caller's working folder for repo-relative paths; None
    checks absolute paths only. `root` is the workspace root (a parameter so
    tests can point it at a temp folder).
    """
    if not isinstance(text, str) or not text:
        return []
    text = text[:SCAN_CHARS]
    try:
        candidates: List[str] = []
        if _is_dir(root):
            candidates.extend(_absolute_refs(text, root))
        if base_dir and _is_dir(base_dir):
            candidates.extend(_relative_refs(text))

        stale: List[str] = []
        seen = set()
        for path in candidates:
            if path in seen:
                continue
            seen.add(path)
            if len(seen) > MAX_REFS:
                break
            if path.startswith(root + '/'):
                if not _exists(path):
                    stale.append(path)
                continue
            first = path.split('/', 1)[0]
            if not _is_dir(os.path.join(base_dir, first)):
                continue    # not this repo's folder: can't tell, say nothing
            if not _exists(os.path.join(base_dir, path)):
                stale.append(path)
        return stale
    except Exception:
        # A warning is a hint; a bug here must never break a recall.
        return []


def annotate(rows: Iterable[Dict[str, Any]], base_dir: Optional[str] = None
             ) -> List[Dict[str, Any]]:
    """Add `stale_refs` to each memory row whose value names missing files.
    Rows with nothing missing are left without the field. Mutates and
    returns the rows."""
    out = []
    for row in rows:
        if isinstance(row, dict):
            stale = find_stale_refs(row.get('value'), base_dir)
            if stale:
                row['stale_refs'] = stale
        out.append(row)
    return out


def warning_line(stale: List[str]) -> str:
    """The sentence shown to an agent next to a memory with missing files."""
    return ('Names files that no longer exist: ' + ', '.join(stale)
            + '. Check before relying on it.')
