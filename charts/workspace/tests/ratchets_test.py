"""One-way debt ratchets for god-file sizes, swallowed exceptions, and DOM sinks.

Tracks three categories in ``tests/fixtures/ratchets.json``:
- ``god_file_lines``: line counts for known oversized files.
- ``except_pass``: ``except ...: pass`` counts per Python file (via AST).
- ``innerhtml``: ``innerHTML`` / ``dangerouslySetInnerHTML`` counts per source
  file under ``charts/workspace/web/src`` and ``mobile/src`` (excluding tests).

Run with ``UPDATE_RATCHETS=1`` to lower budgets to current values. Budgets are
one-way: ``UPDATE_RATCHETS=1`` never raises an existing (or implicit 0) budget.
"""

import ast
import json
import os
import pathlib
import re
import tempfile
import unittest
from unittest import mock

TESTS_DIR = pathlib.Path(__file__).resolve().parent
FIXTURE_PATH = TESTS_DIR / "fixtures" / "ratchets.json"
REPO_ROOT = TESTS_DIR.parents[2]

SKIP_DIRS = frozenset({
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    ".worktrees",
})

GOD_FILE_GUIDANCE = {
    "charts/workspace/server.py": (
        "Extract new handlers into charts/workspace/handlers/<domain>.py "
        "(see charts/workspace/handlers/routing.py)."
    ),
    "charts/workspace/hypervisor_session.py": (
        "Extract new session/runtime helpers into focused modules under "
        "charts/workspace/ (e.g., adapters/ or hypervisor_*) rather than "
        "growing hypervisor_session.py."
    ),
    "charts/workspace-controller/controller.py": (
        "Extract new controller/provisioning logic into focused modules under "
        "charts/workspace-controller/ (e.g., provisioning.py, "
        "provision_backend.py, signup.py)."
    ),
    "mobile/src/screens/HypervisorScreen.tsx": (
        "Extract new UI components and hooks into mobile/src/components/ and "
        "mobile/src/util/ rather than growing HypervisorScreen.tsx."
    ),
}

DEFAULT_GUIDANCE = {
    "except_pass": (
        "Do not swallow exceptions with 'except ...: pass'; log, handle, or "
        "re-raise the error explicitly (see charts/workspace/observability_logging.py)."
    ),
    "innerhtml": (
        "Do not add innerHTML / dangerouslySetInnerHTML sinks; render "
        "structured React/JSX components or route sanitized markdown through "
        "existing safe helpers."
    ),
}

FRONTEND_ROOTS = (
    "charts/workspace/web/src",
    "mobile/src",
)
FRONTEND_EXTENSIONS = frozenset({".ts", ".tsx", ".js", ".jsx"})
TEST_FILE_RE = re.compile(r"\.(test|spec)\.[jt]sx?$")
INNERHTML_RE = re.compile(r"\b(innerHTML|dangerouslySetInnerHTML)\b")
EXCEPT_PASS_PREFILTER_RE = re.compile(r":\s*(?:#[^\n]*)?\s*\bpass\b")


def _should_skip(rel_path: pathlib.PurePosixPath) -> bool:
    return any(part in SKIP_DIRS for part in rel_path.parts)


def count_god_file_lines(repo_root: pathlib.Path) -> dict[str, int]:
    """Return line counts for each tracked god file."""
    counts: dict[str, int] = {}
    for rel in sorted(GOD_FILE_GUIDANCE):
        target = repo_root / rel
        if target.is_file():
            counts[rel] = len(target.read_text(encoding="utf-8").splitlines())
        else:
            counts[rel] = 0
    return counts


def count_except_pass_in_source(source: str, filename: str = "<string>") -> int:
    """Count ``except ...: pass`` handlers in a Python source string via AST."""
    if "except" not in source or not EXCEPT_PASS_PREFILTER_RE.search(source):
        return 0
    tree = ast.parse(source, filename=filename)
    count = 0
    stack: list[ast.AST] = [tree]
    while stack:
        node = stack.pop()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ExceptHandler):
                if len(child.body) == 1 and isinstance(child.body[0], ast.Pass):
                    count += 1
                stack.append(child)
            elif isinstance(child, (ast.stmt, ast.Module)):
                stack.append(child)
    return count


def count_except_pass(repo_root: pathlib.Path) -> dict[str, int]:
    """Return non-zero ``except ...: pass`` counts per Python file in repo."""
    counts: dict[str, int] = {}
    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for fname in sorted(filenames):
            if not fname.endswith(".py"):
                continue
            full_path = pathlib.Path(dirpath) / fname
            rel = full_path.relative_to(repo_root).as_posix()
            text = full_path.read_text(encoding="utf-8")
            n = count_except_pass_in_source(text, filename=rel)
            if n > 0:
                counts[rel] = n
    return counts


def count_innerhtml(repo_root: pathlib.Path) -> dict[str, int]:
    """Return non-zero innerHTML/dangerouslySetInnerHTML counts in frontend src."""
    counts: dict[str, int] = {}
    for root_rel in FRONTEND_ROOTS:
        root_dir = repo_root / root_rel
        if not root_dir.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root_dir):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            for fname in sorted(filenames):
                if pathlib.PurePosixPath(fname).suffix not in FRONTEND_EXTENSIONS:
                    continue
                if TEST_FILE_RE.search(fname):
                    continue
                full_path = pathlib.Path(dirpath) / fname
                rel = full_path.relative_to(repo_root).as_posix()
                text = full_path.read_text(encoding="utf-8")
                n = len(INNERHTML_RE.findall(text))
                if n > 0:
                    counts[rel] = n
    return counts


def measure_all(repo_root: pathlib.Path = REPO_ROOT) -> dict[str, dict[str, int]]:
    """Collect all current debt metrics for the repository."""
    return {
        "god_file_lines": count_god_file_lines(repo_root),
        "except_pass": count_except_pass(repo_root),
        "innerhtml": count_innerhtml(repo_root),
    }


def ratchet_budgets(
    existing: dict[str, dict[str, int]],
    current: dict[str, dict[str, int]],
) -> dict[str, dict[str, int]]:
    """Lower budgets to current values and never raise any budget.

    For ``god_file_lines``, all tracked god files are retained.
    For ``except_pass`` and ``innerhtml``, files not present in ``existing``
    have an implicit budget of 0, so ``min(0, curr) == 0`` refuses to raise
    them; entries that reach 0 are omitted to keep the fixture compact.
    """
    updated: dict[str, dict[str, int]] = {}

    god_prev = existing.get("god_file_lines", {})
    god_curr = current.get("god_file_lines", {})
    god_next: dict[str, int] = {}
    for path in sorted(set(god_prev) | set(god_curr)):
        if path in god_prev and path in god_curr:
            god_next[path] = min(god_prev[path], god_curr[path])
        elif path in god_curr:
            god_next[path] = god_curr[path]
        else:
            god_next[path] = 0
    updated["god_file_lines"] = god_next

    for category in ("except_pass", "innerhtml"):
        prev_cat = existing.get(category, {})
        curr_cat = current.get(category, {})
        next_cat: dict[str, int] = {}
        for path in sorted(set(prev_cat) | set(curr_cat)):
            prev_val = prev_cat.get(path, 0)
            curr_val = curr_cat.get(path, 0)
            nxt = min(prev_val, curr_val)
            if nxt > 0:
                next_cat[path] = nxt
        updated[category] = next_cat

    return updated


def check_budgets(
    budgets: dict[str, dict[str, int]],
    current: dict[str, dict[str, int]],
) -> list[str]:
    """Return human-readable failure messages for any exceeded budgets."""
    failures: list[str] = []

    for category in ("god_file_lines", "except_pass", "innerhtml"):
        budget_cat = budgets.get(category, {})
        curr_cat = current.get(category, {})
        for path in sorted(set(budget_cat) | set(curr_cat)):
            budget_val = budget_cat.get(path, 0)
            curr_val = curr_cat.get(path, 0)
            if curr_val > budget_val:
                guidance = (
                    GOD_FILE_GUIDANCE.get(path)
                    if category == "god_file_lines"
                    else DEFAULT_GUIDANCE[category]
                )
                failures.append(
                    f"[{category}] {path}: current {curr_val} > budget "
                    f"{budget_val}. {guidance}"
                )

    return failures


def load_budgets(fixture_path: pathlib.Path = FIXTURE_PATH) -> dict[str, dict[str, int]]:
    return json.loads(fixture_path.read_text(encoding="utf-8"))


def save_budgets(
    budgets: dict[str, dict[str, int]],
    fixture_path: pathlib.Path = FIXTURE_PATH,
) -> None:
    fixture_path.parent.mkdir(parents=True, exist_ok=True)
    fixture_path.write_text(
        json.dumps(budgets, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def evaluate_ratchets(
    repo_root: pathlib.Path = REPO_ROOT,
    fixture_path: pathlib.Path = FIXTURE_PATH,
) -> list[str]:
    """Run ratchet check, honoring UPDATE_RATCHETS=1 (one-way lower only)."""
    existing = load_budgets(fixture_path)
    current = measure_all(repo_root)
    if os.environ.get("UPDATE_RATCHETS") == "1":
        updated = ratchet_budgets(existing, current)
        if updated != existing:
            save_budgets(updated, fixture_path)
        existing = updated
    return check_budgets(existing, current)


class RatchetsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.current = measure_all(REPO_ROOT)

    def test_repo_within_ratchet_budgets(self) -> None:
        existing = load_budgets(FIXTURE_PATH)
        if os.environ.get("UPDATE_RATCHETS") == "1":
            updated = ratchet_budgets(existing, self.current)
            if updated != existing:
                save_budgets(updated, FIXTURE_PATH)
            existing = updated
        failures = check_budgets(existing, self.current)
        if failures:
            self.fail(
                "Debt ratchet budget(s) exceeded:\n  - "
                + "\n  - ".join(failures)
            )

    def test_update_ratchets_lowers_and_never_raises(self) -> None:
        existing = {
            "god_file_lines": {
                "charts/workspace/server.py": 100,
                "charts/workspace/hypervisor_session.py": 50,
            },
            "except_pass": {
                "charts/workspace/foo.py": 5,
                "charts/workspace/bar.py": 2,
                "charts/workspace/clean.py": 1,
            },
            "innerhtml": {
                "charts/workspace/web/src/A.tsx": 3,
                "charts/workspace/web/src/B.tsx": 1,
            },
        }
        current = {
            "god_file_lines": {
                "charts/workspace/server.py": 90,   # lowered
                "charts/workspace/hypervisor_session.py": 65,  # must NOT raise
            },
            "except_pass": {
                "charts/workspace/foo.py": 3,      # lowered
                "charts/workspace/bar.py": 4,      # must NOT raise
                "charts/workspace/clean.py": 0,    # lowered to 0 -> omitted
                "charts/workspace/new.py": 2,      # implicit 0 -> must NOT raise
            },
            "innerhtml": {
                "charts/workspace/web/src/A.tsx": 1,  # lowered
                "charts/workspace/web/src/B.tsx": 2,  # must NOT raise
                "mobile/src/New.tsx": 1,              # implicit 0 -> must NOT raise
            },
        }

        updated = ratchet_budgets(existing, current)

        self.assertEqual(updated["god_file_lines"]["charts/workspace/server.py"], 90)
        self.assertEqual(
            updated["god_file_lines"]["charts/workspace/hypervisor_session.py"], 50
        )
        self.assertEqual(updated["except_pass"], {
            "charts/workspace/foo.py": 3,
            "charts/workspace/bar.py": 2,
        })
        self.assertEqual(updated["innerhtml"], {
            "charts/workspace/web/src/A.tsx": 1,
            "charts/workspace/web/src/B.tsx": 1,
        })

        # Exceeded budgets still fail after UPDATE_RATCHETS=1 refuses to raise them.
        failures = check_budgets(updated, current)
        self.assertEqual(len(failures), 5)
        joined = "\n".join(failures)
        self.assertIn("charts/workspace/hypervisor_session.py", joined)
        self.assertIn("current 65 > budget 50", joined)
        self.assertIn("charts/workspace/new.py", joined)
        self.assertIn("current 2 > budget 0", joined)

    def test_update_ratchets_env_writes_lowered_fixture_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            # Minimal synthetic repo
            (tmp_path / "charts/workspace").mkdir(parents=True)
            (tmp_path / "charts/workspace-controller").mkdir(parents=True)
            (tmp_path / "mobile/src/screens").mkdir(parents=True)
            (tmp_path / "charts/workspace/web/src").mkdir(parents=True)

            (tmp_path / "charts/workspace/server.py").write_text(
                "x = 1\n" * 10, encoding="utf-8"
            )
            (tmp_path / "charts/workspace/hypervisor_session.py").write_text(
                "x = 1\n" * 20, encoding="utf-8"
            )
            (tmp_path / "charts/workspace-controller/controller.py").write_text(
                "x = 1\n" * 5, encoding="utf-8"
            )
            (tmp_path / "mobile/src/screens/HypervisorScreen.tsx").write_text(
                "export const x = 1;\n" * 5, encoding="utf-8"
            )

            fixture = tmp_path / "ratchets.json"
            save_budgets(
                {
                    "god_file_lines": {
                        "charts/workspace/server.py": 15,  # will lower to 10
                        "charts/workspace/hypervisor_session.py": 12,  # will stay 12
                        "charts/workspace-controller/controller.py": 5,
                        "mobile/src/screens/HypervisorScreen.tsx": 5,
                    },
                    "except_pass": {},
                    "innerhtml": {},
                },
                fixture,
            )

            with mock.patch.dict(os.environ, {"UPDATE_RATCHETS": "1"}):
                failures = evaluate_ratchets(repo_root=tmp_path, fixture_path=fixture)

            persisted = load_budgets(fixture)
            self.assertEqual(
                persisted["god_file_lines"]["charts/workspace/server.py"], 10
            )
            self.assertEqual(
                persisted["god_file_lines"]["charts/workspace/hypervisor_session.py"], 12
            )
            self.assertEqual(len(failures), 1)
            self.assertIn("charts/workspace/hypervisor_session.py", failures[0])
            self.assertIn("current 20 > budget 12", failures[0])

    def test_failure_message_includes_guidance(self) -> None:
        budgets = {
            "god_file_lines": {"charts/workspace/server.py": 10},
            "except_pass": {},
            "innerhtml": {},
        }
        current = {
            "god_file_lines": {"charts/workspace/server.py": 11},
            "except_pass": {"charts/workspace/server.py": 1},
            "innerhtml": {"charts/workspace/web/src/Foo.tsx": 1},
        }
        failures = check_budgets(budgets, current)
        self.assertEqual(len(failures), 3)
        self.assertIn("handlers/<domain>.py", failures[0])
        self.assertIn("current 11 > budget 10", failures[0])
        self.assertIn("except ...: pass", failures[1])
        self.assertIn("innerHTML", failures[2])


if __name__ == "__main__":
    unittest.main()
