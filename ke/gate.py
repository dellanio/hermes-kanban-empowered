"""Automatic gate record for a card: ``Gate: required`` (or ``Gate: obrigatório``) in the body.

The project's gate script runs the checks on the card's commit and writes
``<git-common-dir>/kanban-gate/<sha>.json`` with at least ``{"sha", "status", "decision"}``:
``status`` is ``pass``, ``fail`` or ``vazio``/``empty`` (no checks configured) and ``decision`` is ``auto`` or
``reviewer``. The record sits inside git's own directory, so it never dirties the worktree, and it only counts for
the exact commit it names on a clean tree.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

_LINE = re.compile(r"^\s*gate\s*:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
_NONE = re.compile(r"^\s*(none|nenhum|nenhuma|sem|n/a|no)\b", re.IGNORECASE)
GREEN = {"pass", "vazio", "empty"}


def parse(body) -> tuple[bool, bool]:
    """(gate required, automatic approval allowed) from the card body."""
    if not isinstance(body, str):
        return False, False
    m = _LINE.search(body)
    if not m or _NONE.match(m.group(1)):
        return False, False
    return True, "auto" in m.group(1).lower()


def _git(repo: Path, *args: str) -> str | None:
    try:
        # stdin=DEVNULL: inside a Hermes managed worker on Windows the inherited stdin is the worker's control
        # pipe and git never returns on it; the timeout then kills only the wrapper and run() waits forever.
        r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=20, stdin=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def record(workspace) -> dict | None:
    """The gate record for the workspace's current commit, or None (no repo, dirty tree, no or stale record)."""
    if not workspace:
        return None
    repo = Path(str(workspace))
    if not repo.is_dir():
        return None
    sha = (_git(repo, "rev-parse", "HEAD") or "").strip()
    common = (_git(repo, "rev-parse", "--git-common-dir") or "").strip()
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or not common:
        return None
    status = _git(repo, "status", "--porcelain", "--untracked-files=no")
    if status is None or status.strip():
        return None  # uncommitted change (or git error): the record no longer describes the tree
    base = Path(common) if Path(common).is_absolute() else (repo / common)
    path = base / "kanban-gate" / f"{sha}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("sha") != sha:
        return None
    return data


def green(rec) -> bool:
    return isinstance(rec, dict) and str(rec.get("status", "")).lower() in GREEN


def auto(rec) -> bool:
    return isinstance(rec, dict) and str(rec.get("status", "")).lower() == "pass" and rec.get("decision") == "auto"
