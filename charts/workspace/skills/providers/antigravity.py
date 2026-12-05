"""Antigravity (`agy`) skill provider (#958).

The layout is agy's own documented one, confirmed in-pod against agy 1.5.15
(its built-in `agy-customizations` skill, and the paths in the binary):

    user:     ~/.gemini/config/skills/<name>/SKILL.md
    project:  <checkout>/.agents/skills/<name>/SKILL.md

`~/.gemini` is the PVC directory `/home/dev/.gemini` in both homes
(/home/ubuntu/.gemini is a symlink to it, see start.sh), so one user root
covers every shell. The SKILL.md format is the Claude-compatible one (YAML
frontmatter with `name` and `description`), so the shared scan/render/install
code applies unchanged.

The former guess, `~/.antigravity/skills`, is not a directory agy reads —
`~/.antigravity` only holds the binary.

Enabled by default; scanning a skills folder that does not exist yet is a
no-op. Set KC_SKILLS_ANTIGRAVITY=0 to turn the provider off.
"""

from __future__ import annotations

import os
from typing import Iterable, List, Tuple

from . import SkillProvider

#: The PVC copy of agy's home (`$KC_GEMINI_DIR` relocates it, as in agy_cli).
DEFAULT_GEMINI_DIR = '/home/dev/.gemini'

PROJECT_ROOT_ENV = 'KC_SKILLS_PROJECT_ROOTS'
DEFAULT_PROJECT_ROOTS = ('/home/dev',)


def _gemini_dir() -> str:
    return (os.environ.get('KC_GEMINI_DIR') or '').strip() or DEFAULT_GEMINI_DIR


class AntigravityProvider(SkillProvider):
    key = 'antigravity'
    enabled = os.environ.get('KC_SKILLS_ANTIGRAVITY', '1') != '0'

    def scan_roots(self) -> List[Tuple[str, str]]:
        roots: List[Tuple[str, str]] = []
        seen = set()

        def add(scope: str, path: str):
            rp = os.path.realpath(path)
            if rp in seen:
                return
            seen.add(rp)
            roots.append((scope, path))

        add('user', os.path.join(_gemini_dir(), 'config', 'skills'))
        for base in self._project_roots():
            if not os.path.isdir(base):
                continue
            add('project', os.path.join(base, '.agents', 'skills'))
            try:
                for entry in sorted(os.listdir(base)):
                    add('project', os.path.join(base, entry, '.agents', 'skills'))
            except OSError:
                continue
        return roots

    @staticmethod
    def _project_roots() -> Iterable[str]:
        env = os.environ.get(PROJECT_ROOT_ENV, '')
        if env:
            return [p for p in env.split(os.pathsep) if p]
        return DEFAULT_PROJECT_ROOTS

    # ── write path ──────────────────────────────────────────────────────

    def _install_dir(self, scope):
        if scope == 'user':
            return os.path.join(_gemini_dir(), 'config', 'skills')
        if scope == 'project':
            roots = list(self._project_roots())
            if not roots:
                return None
            base = next((r for r in roots if os.path.isdir(r)), roots[0])
            return os.path.join(base, '.agents', 'skills')
        return None
