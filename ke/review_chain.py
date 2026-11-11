"""Review chain read from a card body: ``Reviews: a -> b`` (or ``Revisões: a → b``).

A card that names its reviewers is finished by the last one: the implementer asks the first reviewer
(``kanban_request_review``), each middle reviewer hands it on (``kanban_request_changes`` with
"approved, on to <next>"), and only the last reviewer may call ``kanban_complete``. Without this a
worker that completes its own card skips every review, and the cards that depend on it start as if
it had been approved.
"""
from __future__ import annotations

import re

_LINE = re.compile(r"^\s*(?:revis(?:õ|o)es|reviews?)\s*:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
_SPLIT = re.compile(r"\s*(?:→|->|=>|>|,|;)\s*")
_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_NONE = {"none", "nenhuma", "nenhum", "sem", "n/a", "na"}


def parse(body) -> tuple[str, ...]:
    """Profiles named on the first review line, in order; () when the card has none."""
    if not isinstance(body, str):
        return ()
    m = _LINE.search(body)
    if not m:
        return ()
    names = []
    for part in _SPLIT.split(m.group(1).strip().rstrip(".").strip()):
        name = part.strip().strip("`*").strip().lower()
        if name in _NONE:
            return ()
        if _NAME.match(name):
            names.append(name)
    return tuple(names)


def verdict(chain: tuple[str, ...], profile) -> tuple[str, str] | None:
    """None when ``profile`` may complete; else ``("implementer", first)`` or ``("middle", next)``."""
    if not chain or not isinstance(profile, str) or not profile.strip():
        return None
    profile = profile.strip().lower()
    if profile == chain[-1]:
        return None
    if profile in chain:
        return ("middle", chain[chain.index(profile) + 1])
    return ("implementer", chain[0])
