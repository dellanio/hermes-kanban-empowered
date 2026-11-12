"""The single adapter between the plugin and Hermes.

This is the ONLY module in ``ke/`` allowed to import ``hermes_cli.*`` (or other
Hermes internals). Everything else talks to Hermes through these functions, so a
Hermes upgrade only ever needs fixes here.
"""
from __future__ import annotations

import contextlib
import json
import logging
import re
import sqlite3
from pathlib import Path
from typing import Iterator

from hermes_cli import kanban_db as _kb
from hermes_cli import kanban_db_boards as _kbb
from hermes_cli import kanban_db_connect as _kbc

# Hermes revision this adapter was written and verified against.
HERMES_COMPAT = "bf0203a794"

COMMENT_AUTHOR = "kanban-empowered"
_COMMENT_PREFIX = COMMENT_AUTHOR + ": "

_VETO_HOOKS = frozenset({"kanban_pre_claim", "kanban_pre_complete"})

log = logging.getLogger(__name__)


# -- boards / connections ----------------------------------------------------
def boards() -> list[str]:
    """Slugs of all non-archived boards (``default`` first)."""
    return [b["slug"] for b in _kbb.list_boards(include_archived=False)]


def board_exists(board: str) -> bool:
    """True when ``board`` is a live (non-archived) board, ``default`` included."""
    return bool(board) and board in boards()


def task_exists(board: str, tid: str, live=None) -> bool:
    """True when card ``tid`` is on the live board ``board`` (False for an unknown or archived board, which
    is never opened, so a lookup can never create a board). ``live`` is the caller's list of live boards
    (:func:`boards`), so a scan over several boards lists them once; ``None`` lists them here."""
    if not board or board not in (boards() if live is None else live):
        return False
    with connect(board) as conn:
        return _kb.get_task(conn, tid) is not None


def _resolves_to_own_db(board: str) -> bool:
    """True when ``connect(board)`` in this context opens ``board``'s own ``kanban.db``. False under a
    ``HERMES_KANBAN_DB`` pin that wins over an explicit board (``pin_first_board_resolution()``, dispatched
    workers, delegated children): every slug then resolves to the pinned file."""
    own = _kb.kanban_home() / "kanban.db" if board == _kb.DEFAULT_BOARD else _kb.board_dir(board) / "kanban.db"
    try:
        return _kb.kanban_db_path(board=board).resolve() == own.resolve()
    except (OSError, ValueError):
        return False


def board_opened_here(board: str) -> bool:
    """True when this process has already opened (initialized) ``board``'s kanban DB, so ``connect`` takes
    Hermes' fast path instead of the first-time init (cross-process lock, integrity check, schema,
    migrations). True when this Hermes build does not expose that cache (the caller then simply opens it)."""
    initialized = getattr(_kbc, "_INITIALIZED_PATHS", None)
    if initialized is None:
        return True
    try:
        return str(_kb.kanban_db_path(board=board).resolve()) in initialized
    except (OSError, ValueError):
        return False


def claimable_task(board: str, tid: str, assignee=None, live=None) -> bool:
    """True when ``tid`` is a ``ready`` card of the live board ``board`` and, when ``assignee`` is given, is
    assigned to it: the card a ``kanban_pre_claim`` call is about (ids are only unique per board, so a card
    of another board with the same id does not match). Never opens an unknown or archived board, and False
    for a board this context cannot read as itself (a pinned ``HERMES_KANBAN_DB`` points elsewhere) or that
    this process never opened (the claiming process always has the claimed card's board open, so such a
    board cannot hold that card, and opening it would run Hermes' full first-time init)."""
    if not board or board not in (boards() if live is None else live):
        return False
    if not _resolves_to_own_db(board) or not board_opened_here(board):
        return False
    with connect(board) as conn:
        task = _kb.get_task(conn, tid)
    if task is None or task.status != "ready":
        return False
    return assignee is None or task.assignee == assignee


@contextlib.contextmanager
def connect(board: str) -> Iterator[sqlite3.Connection]:
    """Context manager yielding the kanban DB connection of ``board``.

    The connection is always closed on exit (``connect_closing``): a bare
    ``with sqlite3_conn`` only commits and would leak fds in a long-running
    process (Hermes incident #33159).
    """
    with _kbc.connect_closing(board=board) as conn:
        yield conn


def board_name(board: str) -> str:
    """The board's display name (``board.json`` ``name``; Hermes derives one from the slug)."""
    try:
        name = _kbb.read_board_metadata(board).get("name")
    except Exception:
        return board
    return str(name).strip() if name else board


# -- reads -------------------------------------------------------------------
def task(conn: sqlite3.Connection, tid: str):
    return _kb.get_task(conn, tid)


def worker_task(tid: str):
    """The card a dispatched worker owns, read from the worker's own board (HERMES_KANBAN_DB/BOARD)."""
    with _kbc.connect_closing() as conn:
        return _kb.get_task(conn, tid)


def events(conn: sqlite3.Connection, tid: str) -> list:
    return _kb.list_events(conn, tid)


def flow_events(conn: sqlite3.Connection, since: int, kinds) -> dict[str, list]:
    """Events of ``kinds`` for every card that is still open or had an event since ``since``, grouped by
    card, oldest first (Hermes' ``Event`` rows). One read for the whole board; heartbeats are never read."""
    kinds = list(kinds)
    marks = ",".join("?" * len(kinds))
    rows = conn.execute(
        f"SELECT * FROM task_events WHERE kind IN ({marks}) AND task_id IN ("
        "SELECT task_id FROM task_events WHERE created_at >= ? "
        "UNION SELECT id FROM tasks WHERE status NOT IN ('done', 'archived')) "
        "ORDER BY created_at ASC, id ASC",
        (*kinds, int(since)),
    ).fetchall()
    out: dict[str, list] = {}
    for row in rows:
        event = _kb.Event.from_row(row)
        out.setdefault(event.task_id, []).append(event)
    return out


def comments(conn: sqlite3.Connection, tid: str) -> list:
    return _kb.list_comments(conn, tid)


def _worker_session(db: sqlite3.Connection, title: str, since) -> str | None:
    """The newest kanban session for a card: Hermes titles them "<clipped card title>… #N" on each restart."""
    rows = db.execute(
        "SELECT id, title FROM sessions WHERE source = 'kanban' AND started_at >= ? ORDER BY started_at DESC LIMIT 50",
        (since or 0,),
    )
    for sid, session_title in rows:
        prefix = re.sub(r"\s*#\d+$", "", session_title or "").rstrip("…").strip()
        if prefix and title.startswith(prefix):
            return sid
    return None


def worker_activity(profile: str, title: str, since=None, limit: int = 12) -> list[dict]:
    """What a card's worker did last, oldest first: ``{ts, text, tools}``, read-only from its profile.

    ``text`` is what the agent wrote (reply and reasoning) with secrets redacted; ``tools`` only the tool
    names. Commands and tool output are never read, since they carry tokens and keys.
    """
    from agent.redact import redact_sensitive_text
    from hermes_cli.profiles import get_profile_dir, profile_exists

    if not profile or not profile_exists(profile):
        return []
    path = Path(get_profile_dir(profile)) / "state.db"
    if not path.exists():
        return []
    db = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=2)
    try:
        sid = _worker_session(db, title, since)
        if sid is None:
            return []
        rows = db.execute(
            "SELECT timestamp, content, reasoning, tool_calls FROM messages WHERE session_id = ? AND role = 'assistant' "
            "ORDER BY id DESC LIMIT ?",
            (sid, limit),
        ).fetchall()
    finally:
        db.close()
    out = []
    for ts, content, reasoning, calls in reversed(rows):
        said = " ".join(str(p).strip() for p in (content, reasoning) if p and str(p).strip())
        try:
            tools = [c["function"]["name"] for c in json.loads(calls or "[]")]
        except (ValueError, KeyError, TypeError):
            tools = []
        out.append({"ts": ts, "text": redact_sensitive_text(said, force=True) if said else "", "tools": tools})
    return out


def redact(text: str) -> str:
    """``text`` with secrets masked by Hermes' redactor (``""`` when it cannot run)."""
    try:
        from agent.redact import redact_sensitive_text

        return redact_sensitive_text(text, force=True) if text else ""
    except Exception:
        return ""


def summarize(system: str, text: str, max_tokens: int = 160, timeout: int = 30) -> str:
    """One text from the Hermes auxiliary model (``auxiliary.kanban_empowered`` in config.yaml, else auto)."""
    from agent.auxiliary_client import call_llm, extract_content_or_reasoning
    from agent.redact import redact_sensitive_text

    response = call_llm(
        task="kanban_empowered",
        messages=[{"role": "system", "content": system}, {"role": "user", "content": text}],
        max_tokens=max_tokens,
        timeout=timeout,
    )
    return redact_sensitive_text(extract_content_or_reasoning(response) or "", force=True).strip()


def runs(conn: sqlite3.Connection, tid: str) -> list:
    """Runs of ``tid`` in start order (active and closed)."""
    return _kb.list_runs(conn, tid)


def latest_summary_run(conn: sqlite3.Connection, tid: str):
    """The run holding the newest non-empty summary, or ``None``.

    Same selection as Hermes' ``latest_summary``/``latest_summaries`` (newest by
    ``COALESCE(ended_at, started_at)`` then id), but returning the whole run so the
    caller also gets the timestamp and run id. Built on the public ``list_runs``.
    """
    best = None
    best_key = None
    for run in _kb.list_runs(conn, tid):
        if not run.summary:
            continue
        key = (run.ended_at if run.ended_at is not None else run.started_at, run.id)
        if best_key is None or key >= best_key:
            best, best_key = run, key
    return best


def list_tasks(conn: sqlite3.Connection, status: str | None = None) -> list:
    """Non-archived tasks, optionally filtered by ``status``."""
    return _kb.list_tasks(conn, status=status)


def children(conn: sqlite3.Connection, tid: str) -> list[str]:
    return list(_kb.child_ids(conn, tid))


def parents(conn: sqlite3.Connection, tid: str) -> list[str]:
    return list(_kb.parent_ids(conn, tid))


# -- writes ------------------------------------------------------------------
def unblock(conn: sqlite3.Connection, tid: str) -> bool:
    """Back to work: ``blocked`` through ``unblock_task``, a block loop's ``triage`` through ``specify_triage_task``."""
    current = _kb.get_task(conn, tid)
    if current is not None and current.status == "triage":
        return bool(_kb.specify_triage_task(conn, tid))
    return bool(_kb.unblock_task(conn, tid))


def comment(conn: sqlite3.Connection, tid: str, body: str) -> int:
    """Comment as ``kanban-empowered``; the body is stripped and prefixed unless it already is.

    Raises ValueError on an empty/whitespace-only body.
    """
    body = (body or "").strip()
    if not body:
        raise ValueError("comment body is required")
    if body.startswith(COMMENT_AUTHOR + ":"):
        body = body[len(COMMENT_AUTHOR) + 1:].strip()
        if not body:
            raise ValueError("comment body is required")
    body = _COMMENT_PREFIX + body
    return int(_kb.add_comment(conn, tid, COMMENT_AUTHOR, body))


def assign(conn: sqlite3.Connection, tid: str, profile: str) -> bool:
    """Assign ``tid`` to ``profile``; False if the task is unknown.

    Raises RuntimeError (from Hermes) while the task is running under a claim.
    """
    return bool(_kb.assign_task(conn, tid, profile))


# -- i18n --------------------------------------------------------------------
def translate(full_key: str, lang: str | None = None, **kw) -> str | None:
    """Hermes' translation of ``full_key`` (``agent.i18n.t``), or ``None`` when it has none.

    ``lang`` forces a language (the plugin's ``language`` setting); ``None`` follows the user's
    Hermes language. Hermes returns the bare key on a miss, so "the key came back" means
    untranslated; an import or lookup failure also yields ``None`` and the caller falls back to
    its own text.
    """
    try:
        from agent.i18n import t as _t

        out = _t(full_key, lang=lang, **kw) if lang else _t(full_key, **kw)
    except Exception:
        return None
    return None if not isinstance(out, str) or out == full_key else out


def resolve_language(value: str) -> str | None:
    """Hermes' canonical id for a language value (``agent.i18n.resolve_language_id``), ``None`` when
    Hermes does not support it. Raises when Hermes cannot be asked (the caller keeps the value)."""
    from agent.i18n import resolve_language_id

    return resolve_language_id(value)


_LOCALE_SENTINEL = "kanban_empowered.waits.header"
_dashboard_packs: list = []


def ensure_locales(locales_dir: Path) -> bool:
    """Register the plugin's locale catalogs with Hermes when no one did (the dashboard backend can run
    in a process where the agent half's ``provides_locales`` was not loaded). Returns True when it
    registered them; a no-op when Hermes already translates the plugin's keys. Never raises."""
    if translate(_LOCALE_SENTINEL, lang="en") is not None or _dashboard_packs:
        return False
    try:
        from agent.i18n_layers import parse_locale_file, register_pack

        for file in sorted(Path(locales_dir).glob("*.yaml")):
            lang = file.stem
            if "." in lang:  # <lang>.tui.yaml / <lang>.desktop.yaml: not the core surface
                continue
            _dashboard_packs.append(
                register_pack(lang, "core", parse_locale_file(file), source="plugin:kanban-empowered:dashboard")
            )
    except Exception:
        return False
    return bool(_dashboard_packs)


def release_locales() -> None:
    """Drop the catalogs :func:`ensure_locales` registered (tests, reloads)."""
    try:
        from agent.i18n_layers import unregister_pack
    except Exception:
        _dashboard_packs.clear()
        return
    while _dashboard_packs:
        try:
            unregister_pack(_dashboard_packs.pop())
        except Exception:
            pass


def plugin_settings(plugin: str = "kanban-empowered") -> dict:
    """A deep copy of ``plugins.entries.<plugin>.settings`` from the active profile's config (``{}`` when
    unset or unreadable): what ``ctx.get_config`` reads, for code that has no plugin ``ctx`` (the dashboard)."""
    import copy

    try:
        from hermes_cli.config import load_config_readonly

        cfg = load_config_readonly() or {}
    except Exception:
        return {}
    node = cfg
    for part in ("plugins", "entries", plugin, "settings"):
        node = node.get(part) if isinstance(node, dict) else None
    return copy.deepcopy(node) if isinstance(node, dict) else {}


def language() -> str | None:
    """The user's Hermes language id (``agent.i18n.get_language``), ``None`` when it cannot be read."""
    try:
        from agent.i18n import get_language

        return get_language()
    except Exception:
        return None


# -- Telegram network --------------------------------------------------------
class TelegramNet:
    """Hermes' Telegram network helpers behind plain, synchronous methods.

    Wraps ``plugins.platforms.telegram.telegram_network`` (the module Hermes' own Telegram adapter uses to
    survive a broken path to ``api.telegram.org``): fallback-IP parsing and discovery, the seed IPv4 list,
    proxy resolution, TCP keepalive options and the "retryable connect error" test. Each method looks its
    Hermes function up at call time; ``keepalive``, ``discover`` and ``proxy_url`` are fail-soft here, and the
    consumer (``ke.telegram.TelegramTransport``) also guards every call, so a helper renamed or moved by a
    Hermes upgrade can disable at most that one feature, never the send.
    """

    def __init__(self, module) -> None:
        self._tn = module
        self.seed_ips: list[str] = list(getattr(module, "SEED_FALLBACK_IPS", None) or ("149.154.166.110", "149.154.167.220"))

    def parse_ips(self, value: str | None) -> list[str]:
        """Valid public IPv4 literals out of a comma-separated list (Hermes' ``TELEGRAM_FALLBACK_IPS`` rules)."""
        return list(self._tn.parse_fallback_ip_env(value))

    def discover(self, timeout_s: float) -> list[str] | None:
        """Fallback IPs via Hermes' DNS-over-HTTPS discovery, or ``None`` on failure / after ``timeout_s``.

        Hermes' discovery is a coroutine; it runs on a private event loop in a helper thread, so this is safe
        to call from the coordinator's worker thread and even from inside a running loop.
        """
        import asyncio
        import threading

        box: list = []

        def run() -> None:
            try:
                box.append(asyncio.run(self._tn.discover_fallback_ips()))
            except Exception:
                pass

        worker = threading.Thread(target=run, name="ke-telegram-discover", daemon=True)
        worker.start()
        worker.join(max(0.0, timeout_s))
        return list(box[0]) if box and box[0] else None

    def proxy_url(self, hosts) -> str | None:
        """The proxy Hermes would use for ``hosts`` (``TELEGRAM_PROXY`` / system proxy), ``None`` when none."""
        try:
            return self._tn._resolve_proxy_url(target_hosts=list(hosts))
        except Exception:
            return None

    def keepalive(self) -> list:
        """``socket_options`` for httpx: SO_KEEPALIVE plus the idle/interval/count knobs the OS exposes."""
        try:
            return list(self._tn.tcp_keepalive_socket_options())
        except Exception:
            import socket

            return [(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)]

    def retryable(self, exc: Exception) -> bool:
        """Hermes' test for a connect-phase failure worth retrying on another path."""
        return bool(self._tn._is_retryable_connect_error(exc))

    @property
    def verify(self):
        """The platform trust store Hermes verifies Telegram TLS with (``True`` if it cannot be built)."""
        try:
            from agent.ssl_verify import platform_ssl_context

            return platform_ssl_context()
        except Exception:
            return True


def telegram_net() -> TelegramNet:
    """The Hermes Telegram network helpers; raises (ImportError, AttributeError...) when Hermes has none."""
    from plugins.platforms.telegram import telegram_network as module

    return TelegramNet(module)


# -- credentials (catalog rule 11: only through Hermes' secret scope) ------------
TELEGRAM_TOKEN_NAME = "TELEGRAM_BOT_TOKEN"
_NO_LAUNCH_SCOPE = object()
_warned_unscoped: set[str] = set()


def secret(name: str) -> str | None:
    """A credential (or profile-scoped setting) read through Hermes' secret scope; ``None`` when unset.

    ``agent.secret_scope.get_secret`` honours the active profile: the scope bound for a gateway turn, a cron
    fire or a dashboard request, or ``os.environ`` in a single-profile process. Under multiplexing with no scope
    bound it fails closed (``UnscopedSecretError``); the gateway's kanban dispatch tick runs like that (a fresh
    context with nothing bound). In that case, when this context is the launch profile's own (no home override
    naming another profile), the value comes from Hermes' launch-profile body scope
    (``tui_gateway.launch_profile_policy.launch_body``: the launch env frozen when multiplexing was activated
    plus the launch home's ``.env``), the same mapping Hermes binds for launch-profile bodies. Otherwise the
    answer is ``None``, with one warning per name. Never a bare ``os.environ`` read under multiplexing.
    """
    from agent.secret_scope import UnscopedSecretError, get_secret

    try:
        return get_secret(name)
    except UnscopedSecretError:
        pass
    value = _launch_profile_secret(name)
    if value is not _NO_LAUNCH_SCOPE:
        return value
    if name not in _warned_unscoped:
        _warned_unscoped.add(name)
        log.warning(
            "kanban-empowered: Hermes has no profile secret scope for %s in this context (multi-profile "
            "hosting, no profile bound); treating it as unset rather than reading the process environment",
            name,
        )
    return None


def _launch_profile_secret(name: str):
    """``name`` from Hermes' launch-profile body scope, or ``_NO_LAUNCH_SCOPE`` when this context serves
    another profile or this Hermes build has no such scope."""
    try:
        from agent.secret_scope import get_secret
        from hermes_constants import get_hermes_home_override, get_routing_process_hermes_home, hermes_home_key
        from tui_gateway.launch_profile_policy import launch_body

        override = get_hermes_home_override()
        if override is not None and hermes_home_key(override) != hermes_home_key(get_routing_process_hermes_home()):
            return _NO_LAUNCH_SCOPE  # serving another profile: never the launch profile's credential
        with launch_body():
            return get_secret(name)
    except Exception:
        return _NO_LAUNCH_SCOPE


def telegram_token() -> str | None:
    """The Telegram bot token (``TELEGRAM_BOT_TOKEN``) through :func:`secret`; ``None`` when unset or blank.

    The single place the plugin reads it; the token itself is never logged or returned to a UI."""
    return (secret(TELEGRAM_TOKEN_NAME) or "").strip() or None


class ScopedEnv:
    """A read-only ``get(name, default)`` view whose every lookup goes through :func:`secret` (the default
    ``env`` of ``ke.telegram.TelegramTransport``: ``TELEGRAM_FALLBACK_IPS`` is a profile setting)."""

    def get(self, name: str, default=None):
        value = secret(name)
        return default if value is None else value


# -- environment -------------------------------------------------------------
def hermes_home() -> Path:
    """The active Hermes home directory."""
    from hermes_constants import get_hermes_home

    return Path(get_hermes_home())


def profile_home(name: str) -> Path:
    """The Hermes home of profile ``name``: the root for ``default``, ``<root>/profiles/<name>`` otherwise.

    Hermes' own resolver (``hermes_cli.profiles.get_profile_dir``), anchored to the Hermes root and not
    to the active profile, so every profile process computes the same path for the same name.
    """
    from hermes_cli.profiles import get_profile_dir

    return Path(get_profile_dir(name))


def profiles() -> list[str]:
    """Profile names: sub-directories of ``<hermes root>/profiles`` plus ``default``."""
    from hermes_constants import get_default_hermes_root

    names = {"default"}
    pdir = Path(get_default_hermes_root()) / "profiles"
    if pdir.is_dir():
        for child in pdir.iterdir():
            if child.is_dir() and not child.name.startswith("."):
                names.add(child.name)
    return ["default"] + sorted(names - {"default"})


def veto_hooks_available() -> bool:
    """True when this Hermes build exposes the kanban veto hooks (checked at call time)."""
    import hermes_cli.plugins as plugins

    return _VETO_HOOKS <= set(getattr(plugins, "VALID_HOOKS", ()))


def active_profile() -> str:
    """Name of the profile this process runs as (``default``, a profile name, or ``custom``)."""
    from hermes_cli.profiles import get_active_profile_name

    return str(get_active_profile_name())


def _git_dir(root: Path) -> Path | None:
    """The real git directory of a checkout: ``.git`` itself, or the target of a ``gitdir:`` file."""
    dot_git = root / ".git"
    if dot_git.is_dir():
        return dot_git
    try:
        text = dot_git.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not text.startswith("gitdir:"):
        return None
    target = Path(text[len("gitdir:"):].strip())
    return target if target.is_absolute() else (root / target).resolve()


def _read_head_sha(git_dir: Path) -> str | None:
    """Full sha ``HEAD`` points at (loose ref, then packed-refs; detached HEAD is the sha itself)."""
    head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
    if not head.startswith("ref:"):
        return head or None
    ref = head[len("ref:"):].strip()
    # Worktrees keep per-worktree HEAD in git_dir but shared refs in the "commondir".
    dirs = [git_dir]
    try:
        common = (git_dir / "commondir").read_text(encoding="utf-8").strip()
        dirs.append((git_dir / common).resolve())
    except OSError:
        pass
    for d in dirs:
        try:
            sha = (d / ref).read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if sha:
            return sha
    for d in dirs:
        try:
            lines = (d / "packed-refs").read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            parts = line.split()
            if len(parts) == 2 and parts[1] == ref and not line.startswith(("#", "^")):
                return parts[0]
    return None


def hermes_head() -> str | None:
    """Short (10-char) git HEAD of the installed Hermes checkout, or ``None`` when it cannot be read.

    Pure file reads (no git subprocess): ``.git/HEAD`` -> loose ref -> ``packed-refs``.
    """
    import hermes_cli

    root = Path(hermes_cli.__file__).resolve().parent.parent
    try:
        git_dir = _git_dir(root)
        sha = _read_head_sha(git_dir) if git_dir is not None else None
    except Exception:
        return None
    return sha[:10] if sha else None


def _names(value) -> list:
    """``value`` as a list of names (a bare string or anything else that is not a list counts as empty)."""
    return list(value) if isinstance(value, (list, tuple)) else []


def profiles_with_plugin(plugin: str = "kanban-empowered") -> list[str]:
    """Profiles that have ``plugin`` installed and enabled (``default`` first).

    A profile counts when ``<profile home>/plugins/<plugin>`` exists and its ``config.yaml`` either lists
    the plugin in ``plugins.enabled`` (and not in ``plugins.disabled``; this is how Hermes records
    enablement) or has a ``plugins.entries.<plugin>`` section.
    """
    try:
        from hermes_yaml import safe_load  # Hermes' own loader (PyYAML is not a declared dependency)
    except ImportError:
        return []

    found: list[str] = []
    for name in profiles():
        try:
            home = profile_home(name)
            if not (home / "plugins" / plugin).is_dir():
                continue
            data = safe_load((home / "config.yaml").read_text(encoding="utf-8"))
        except Exception:
            continue
        section = data.get("plugins") if isinstance(data, dict) else None
        if not isinstance(section, dict):
            continue
        entries = section.get("entries")
        listed = plugin in _names(section.get("enabled")) and plugin not in _names(section.get("disabled"))
        if listed or (isinstance(entries, dict) and plugin in entries):
            found.append(name)
    return found
