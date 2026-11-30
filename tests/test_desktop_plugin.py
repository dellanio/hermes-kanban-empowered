"""The Desktop half (``desktop/plugin.js``): Hermes' own admission lint plus the loader's import allowlist.

There is no Node toolchain in the test environment, so these are static checks: the file must pass
``hermes_cli.plugin_validate_desktop`` (the catalog's "desktop surface" check), import only the three
specifiers the runtime loader resolves, export the plugin id, avoid JSX syntax and hardcoded colours,
and the whole package must pass ``validate_plugin_dir`` (``hermes plugins validate``).
"""
from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PLUGIN_JS = REPO / "desktop" / "plugin.js"
ALLOWED = {"@hermes/plugin-sdk", "react", "react/jsx-runtime"}

_STRING = re.compile(r"\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`", re.DOTALL)
_COMMENT = re.compile(r"/\*.*?\*/|(?<![:\w])//[^\n]*", re.DOTALL)


def _source() -> str:
    return PLUGIN_JS.read_text(encoding="utf-8")


def _code_only(src: str) -> str:
    """The source with comments removed and string literals emptied."""
    from hermes_cli.plugin_validate_desktop import _strip_comments

    return _STRING.sub('""', _strip_comments(src))


def test_desktop_surface_lint_is_clean():
    from hermes_cli.plugin_validate_desktop import desktop_surface_findings, desktop_surface_hits

    assert desktop_surface_findings(_source()) == []
    assert desktop_surface_hits(REPO) == []


def test_imports_only_the_specifiers_the_loader_resolves():
    src = _source()
    specs = re.findall(r"^\s*import\s+(?:[^;'\"]*?\bfrom\s*)?['\"]([^'\"]+)['\"]", src, re.MULTILINE)
    assert specs and set(specs) <= ALLOWED, specs
    assert "import(" not in _code_only(src)  # no dynamic import at all
    assert "require(" not in _code_only(src)


def test_exports_the_plugin_id_and_feature_detects_new_sdk_exports():
    src = _source()
    assert re.search(r"\bid:\s*'kanban-empowered'", src)
    assert "export default" in src
    # WORKSPACE_PAGE_HEADER_AREA is "new in this release": never a named import (a missing named
    # export stops the module from loading on an older Desktop)
    named = re.search(r"import\s*\{([^}]*)\}\s*from\s*'@hermes/plugin-sdk'", src).group(1)
    assert "WORKSPACE_PAGE_HEADER_AREA" not in named
    assert "import * as sdk from '@hermes/plugin-sdk'" in src


def test_no_jsx_syntax_and_no_hardcoded_colours():
    code = _code_only(_source())
    # a JSX tag is "<div" / "</div" with no space after "<" (comparisons are written "a < b")
    assert not re.search(r"</?[A-Za-z][\w.]*[\s>/]", code), "JSX syntax does not parse uncompiled"
    src = _source()
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", src)
    assert not re.search(r"\brgba?\(|\bhsla?\(", src)


def test_uses_only_tracked_timers_and_listeners():
    code = _code_only(_source())
    assert "window.setInterval" not in code and "window.setTimeout" not in code
    assert not re.search(r"(?<![\w.])set(Interval|Timeout)\(", code)  # only ctx.setInterval / ctx.setTimeout
    assert "window.addEventListener" not in code
    assert "localStorage" not in code and "document." not in code


def test_identifiers_used_in_jsx_calls_are_imported():
    """A component used in jsx()/jsxs() but never imported is a ReferenceError at render (SDK doc pitfall)."""
    src = _source()
    used = set(re.findall(r"\bjsxs?\(\s*([A-Z][A-Za-z0-9]*)\b", src))
    declared = set(re.findall(r"\bfunction\s+([A-Z][A-Za-z0-9]*)\s*\(", src))
    declared |= set(re.findall(r"\bconst\s+([A-Z][A-Za-z0-9]*)\s*=", src))
    named = re.search(r"import\s*\{([^}]*)\}\s*from\s*'@hermes/plugin-sdk'", src).group(1)
    imported = {n.strip().split(" as ")[-1] for n in named.split(",") if n.strip()}
    react_named = re.search(r"import\s*\{([^}]*)\}\s*from\s*'react'", src)
    if react_named:
        imported |= {n.strip() for n in react_named.group(1).split(",") if n.strip()}
    assert used <= declared | imported | {"Fragment"}, used - declared - imported


def test_validate_plugin_dir_passes():
    """``hermes plugins validate`` passes. On a Hermes carrying the optional veto-hooks patch the plugin
    registers ``kanban_pre_claim``, which is not in ``provides_hooks`` (a stock build does not know it), so
    there, and only there, ``declared hooks`` fails for exactly that hook, by design (README, Disclosures)."""
    from hermes_cli.plugin_validate import validate_plugin_dir
    from ke import hermes_api

    report = validate_plugin_dir(REPO)
    failed = [c for c in report.checks if not c[1]]
    if hermes_api.veto_hooks_available():
        expected = ("declared hooks", False, "undeclared hooks registered (not in provides_hooks): kanban_pre_claim")
        failed = [c for c in failed if tuple(c) != expected]
    assert not failed, failed
    assert any(c[0] == "desktop surface" for c in report.checks)


def test_kanban_button_follows_router_navigation_not_only_hashchange():
    """Review finding 2: Desktop's HashRouter navigates with pushState (no hashchange, no popstate).

    The header button is registered once with ``when: () => <route is /kanban>`` (re-evaluated whenever the
    header area is rebuilt) and a route watcher (hashchange, popstate and a 500 ms ctx.setInterval) forces a
    rebuild when the route flips, so it never stays on another page and appears after a sidebar navigation.
    """
    src = _source()
    block = src[src.index("id: 'kanban-button'"):][:400]
    assert re.search(r"when:\s*onKanban", block), block
    assert "'popstate'" in src and "'hashchange'" in src
    assert re.search(r"ctx\.setInterval\(\s*checkRoute\s*,\s*ROUTE_POLL_MS\s*\)", src)
    assert re.search(r"const ROUTE_POLL_MS = 500\b", src)


def test_attempts_copy_and_the_card_label_are_used():
    """Review minor 7: idiomatic Portuguese plural; ui.drawer.card labels the card title in the drawer."""
    from agent.i18n_layers import parse_locale_file

    for name in ("pt", "pt-br"):
        cat = parse_locale_file(REPO / "locales" / f"{name}.yaml")
        assert cat["kanban_empowered.ui.infra.attempts.one"] == "desfeito automaticamente {n} vez"
        assert cat["kanban_empowered.ui.infra.attempts.many"] == "desfeito automaticamente {n} vezes"
        assert "desfazeres" not in (REPO / "locales" / f"{name}.yaml").read_text(encoding="utf-8")
    assert "t('ui.drawer.card')" in _source()


def test_escape_is_handled_by_the_drawer_not_the_window():
    """Review minor 9: Escape that closes the palette or a popover must not also close the drawer."""
    src = _source()
    assert "'keydown'" not in src
    drawer = src[src.index("className: 'ke-drawer'"):][:600]
    assert "onKeyDown" in drawer and "tabIndex: -1" in drawer and "defaultPrevented" in src


# -- project map -------------------------------------------------------------------------------
def test_map_is_read_only_and_limited_to_its_routes():
    src = _source()
    assert "'/graph?board='" in src and "'/card?board='" in src
    assert not re.search(r"method:\s*'(POST|PUT|PATCH|DELETE)'[^\n]*(graph|card)", src)


def test_map_wheel_needs_ctrl_and_a_non_passive_listener():
    src = _source()
    assert "passive: false" in src and "e.ctrlKey" in src


def test_map_polling_stops_when_hidden_or_without_a_project():
    src = _source()
    assert "IntersectionObserver" in src and "enabled: !!board" in src and "active ? POLL_MS : false" in src


def test_map_pulse_respects_reduced_motion():
    assert "prefers-reduced-motion" in _source()


def test_every_map_string_is_in_the_catalog():
    from ke import messages

    used = {k for k in re.findall(r"'(ui\.map\.[a-z_.]+)'", _source()) if not k.endswith(".")}  # dynamic prefixes aside
    assert used and used <= set(messages.EN)


def test_map_frames_and_binds_the_wheel_only_once_the_viewport_exists():
    """A board that is empty at first has a layout but no viewport: framing and the wheel wait for it."""
    src = _source()
    assert "if (framed.current !== key && frameBox(" in src  # marked framed only after a real framing
    assert "[vpEl, zoomAt]" in src  # the wheel listener follows the viewport element itself


def test_map_opens_the_existing_drawer_only_for_cards_that_need_you():
    src = _source()
    i = src.index("function ProjectMap(")
    assert "needs_you" in src[i:] and "onOpen({ board" in src[i:] and "MapCardPanel" in src[i:]


# -- running first, with the moving arc ---------------------------------------------------------
def _main_tab() -> str:
    src = _source()
    return src[src.index("className: 'ke-metrics'"):src.index("// -- indicators tab")]


def test_main_tab_order_is_metrics_then_map_then_two_columns():
    main = _main_tab()
    assert main.index("className: 'ke-metrics'") < main.index("jsx(ProjectMap,") < main.index("className: 'ke-cols'")


# -- next cards ----------------------------------------------------------------------------------
def test_next_cards_sit_right_below_running_now():
    cols = _main_tab()[_main_tab().index("className: 'ke-cols'"):]
    right = cols.split("className: 'ke-col'")[2]
    assert right.index("jsx(Running,") < right.index("jsx(UpNext,") < right.index("jsx(Timeline,")
    assert _main_tab().count("jsx(UpNext,") == 1


def test_next_cards_lane_runs_top_to_bottom_in_the_narrow_column():
    src = _source()
    lane = re.search(r"\.ke-next-lane \{[^}]*\}", src).group(0)
    assert "flex-direction: column" in lane and "overflow-x" not in lane
    assert "className: 'ke-next-arrow', 'aria-hidden': 'true', children: '↓'" in src


def test_next_cards_are_read_only_and_poll_only_when_seen_with_a_project():
    src = _source()
    i = src.index("function UpNext(")
    body = src[i:src.index("\nfunction ", i + 1)]
    assert "'/upcoming?board='" in src and "useUpcoming(" in body and "useInView(" in body
    assert not re.search(r"method:\s*'(POST|PUT|PATCH|DELETE)'[^\n]*upcoming", src)
    assert "MapCardPanel" in body  # a click opens the same read-only card panel as the map


def test_every_next_cards_string_is_in_the_catalog():
    from ke import messages

    used = {k for k in re.findall(r"'(ui\.next\.[a-z_.]+)'", _source()) if not k.endswith(".")}
    assert {"ui.next.title", "ui.next.forecast", "ui.next.behind"} <= used <= set(messages.EN)


def test_left_column_is_needs_you_and_right_column_running_coordinator_infra():
    cols = _main_tab()[_main_tab().index("className: 'ke-cols'"):]
    left, right = cols.split("className: 'ke-col'")[1:3]
    assert "jsx(NeedsYou," in left and "jsx(Running," not in left
    assert right.index("jsx(Running,") < right.index("jsx(Timeline,") < right.index("jsx(Infra,")


def test_running_cards_carry_the_desktop_kanban_arc():
    """The same highlight Desktop's Kanban draws around a card an agent is working: a conic arc on the border."""
    src = _source()
    assert "@property --ke-arc-angle" in src and "conic-gradient(" in src and "@keyframes ke-arc-spin" in src
    run = src[src.index("function Running("):][:2500]
    assert "className: 'ke-arc'" in run
    assert re.search(r"prefers-reduced-motion: reduce\)\s*\{[^}]*\.ke-arc", src)


# -- needs you, grouped by project ----------------------------------------------------------------
def _needs_you_src() -> str:
    src = _source()
    return src[src.index("function NeedsYou("):src.index("// Waits answered and handed off")]


def test_needs_you_groups_cards_in_one_container_per_project():
    """Many cards across projects read as one list of tags: each project gets its own labelled box."""
    body = _needs_you_src()
    assert "groupByBoard(items)" in body and re.search(r"jsx\(\s*ProjectBox,", body)
    box = _source()[_source().index("function ProjectBox("):][:1600]
    assert "className: 'ke-project" in box and "ke-project-title" in box
    assert "'ui.needs.project_count'" in body
    src = _source()
    assert ".ke-project {" in src and ".ke-project-head {" in src


def test_project_boxes_fold_and_remember_it():
    body = _needs_you_src()
    assert "useFolded('needsClosed')" in body
    fold = _source()[_source().index("function useFolded("):][:600]
    assert "storageGet(storeKey" in fold and "storageSet(storeKey" in fold
    box = _source()[_source().index("function ProjectBox("):][:1600]
    assert "'aria-expanded'" in box


def test_groups_keep_the_order_of_the_most_urgent_card():
    src = _source()
    fn = src[src.index("function groupByBoard("):][:700]
    assert "new Map()" in fn  # insertion order: a project sits where its first (most urgent) card was


def test_cards_inside_a_project_box_drop_the_project_chip():
    src = _source()
    card = src[src.index("function NeedCard("):src.index("function NeedsYou(")]
    assert card.count("inProject ? null") >= 3  # guard, infra and human cards


def test_card_text_can_be_selected_and_wraps_in_full():
    src = _source()
    need = re.search(r"\.ke-need \{([^}]*)\}", src).group(1)
    assert "nowrap" not in need and "ellipsis" not in need
    assert "white-space: pre-wrap" in need
    assert re.search(r"\.ke-card \{[^}]*user-select: text", src)


def test_commands_in_backticks_become_copyable_blocks():
    src = _source()
    assert "function splitCode(" in src and "function NeedText(" in src
    text = src[src.index("function CmdBlock("):src.index("function groupByBoard(")]
    assert "className: 'ke-cmd'" in text and "clipboard" in text and "'ui.handoff.copy'" in text
    assert "jsx(CmdBlock," in text  # NeedText puts each command in one
    card = src[src.index("function NeedCard("):src.index("function NeedsYou(")]
    assert "jsx('div', { className: 'ke-need'" not in card
    assert card.count("jsx(NeedText,") >= 3


# -- project map: starts folded, opens on a project, can be folded again ---------------------------
def _map_src() -> str:
    src = _source()
    return src[src.index("function ProjectMap("):src.index("function EmpoweredPage(")]


def test_map_starts_without_a_project_and_loads_nothing_until_one_is_picked():
    m = _map_src()
    assert "useState('')" in m  # no project restored on load: the map starts folded
    assert "useGraph(known && open ? board : ''" in m


def test_picking_a_project_opens_the_map_and_a_button_folds_it():
    m = _map_src()
    assert "setOpen(true)" in m[m.index("const setBoard"):][:400]
    assert "'aria-expanded': open" in m and "ui.map.fold" in m and "ui.map.unfold" in m
    assert "closed: !open" in m
    src = _source()
    assert "function Section({ title, count, tone, children, extra, closed })" in src


# -- running now, grouped by project ----------------------------------------------------------------
def test_running_cards_are_grouped_in_project_boxes():
    src = _source()
    run = src[src.index("function Running("):src.index("// -- coordinator timeline")]
    assert "groupByBoard(rows)" in run and re.search(r"jsx\(\s*ProjectBox,", run)
    assert "'ui.running.project_count'" in run
    assert "useFolded('runClosed')" in run
    needs = src[src.index("function NeedsYou("):src.index("// Waits answered and handed off")]
    assert re.search(r"jsx\(\s*ProjectBox,", needs)  # the same box on both sides


# -- "Explain this project's blocks" ---------------------------------------------------------------
def test_each_needs_you_project_box_has_the_explain_button():
    body = _needs_you_src()
    assert "'ui.story.button'" in body and "jsx(StoryPanel," in body
    box = _source()[_source().index("function ProjectBox("):][:1800]
    assert "action" in box  # the button sits in the box head


def test_story_panel_polls_only_while_the_story_is_being_written():
    src = _source()
    panel = src[src.index("function StoryPanel("):][:2500]
    assert "'/story?board='" in panel
    assert "'working'" in panel and "refetchInterval" in panel
    assert "jsx(NeedText," in panel  # selectable, commands copyable
    for key in ("ui.story.title", "ui.story.working", "ui.story.error", "ui.story.close", "ui.story.note"):
        assert "'" + key + "'" in panel


def test_every_story_and_grouping_string_is_in_the_catalog():
    from ke import messages

    used = set(re.findall(r"'(ui\.(?:story|needs\.project_count|running\.project_count|map\.(?:un)?fold)[a-z_.]*)'", _source()))
    keys = {k[:-len(".one")] if k.endswith(".one") else k for k in messages.EN}
    assert used and used <= set(messages.EN) | keys


def test_plugin_js_parses_when_node_is_available(tmp_path):
    """The static checks above do not parse the file; a stray bracket only shows up in the app. Node, when
    present, parses it as the ES module the Desktop loads."""
    import shutil
    import subprocess

    import pytest

    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    copy = tmp_path / "plugin.mjs"
    copy.write_text(_source(), encoding="utf-8")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    r = subprocess.run([node, "--check", str(copy)], capture_output=True, text=True, timeout=60, creationflags=flags)
    assert r.returncode == 0, r.stderr


def test_short_code_stays_in_the_sentence_and_only_commands_get_a_copy_block(tmp_path):
    """A story full of card names broke every sentence into copy boxes. Short code without spaces (a card,
    branch or file name) stays inline; a fenced block, or inline code with a space (a command, a reply to
    type), becomes a Copy block."""
    import json
    import shutil
    import subprocess

    import pytest

    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    src = _source()
    fn = src[src.index("function splitCode("):src.index("function CmdBlock(")]
    script = tmp_path / "split.mjs"
    script.write_text(fn + "\nconsole.log(JSON.stringify(splitCode(process.argv[2])))\n", encoding="utf-8")
    text = "Trate `DEPLOY-FIN` primeiro (branch `matrix-x-1`); responda `aprovo deploy`.\n```\nmake test\n```"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    r = subprocess.run([node, str(script), text], capture_output=True, text=True, timeout=60, creationflags=flags)
    assert r.returncode == 0, r.stderr
    parts = json.loads(r.stdout)
    assert [(p["kind"], p["text"]) for p in parts if p["kind"] != "text"] == [
        ("inline", "DEPLOY-FIN"), ("inline", "matrix-x-1"), ("block", "aprovo deploy"), ("block", "make test")]
    nt = src[src.index("function NeedText("):src.index("function groupByBoard(")]
    assert "'ke-code'" in nt and "jsx(CmdBlock," in nt
    assert re.search(r"\.ke-code \{[^}]*user-select: all", src)


def test_story_panel_shows_that_it_is_working_while_the_model_writes():
    """A static line looked finished; the user clicked elsewhere. While the story is written the panel shows
    an animated indicator announced to screen readers, a hint that it takes a while, and the button is busy."""
    src = _source()
    panel = src[src.index("function StoryPanel("):src.index("function NeedsYou(")]
    assert "className: 'ke-spinner'" in panel and "role: 'status'" in panel and "'aria-busy': true" in panel
    assert "'ui.story.working_hint'" in panel
    needs = src[src.index("function NeedsYou("):src.index("// Waits answered and handed off")]
    assert "'aria-busy'" in needs
    assert re.search(r"\.ke-spinner \{[^}]*animation:", src)
    assert re.search(r"prefers-reduced-motion: reduce\) \{[^}]*\.ke-spinner", src)
    assert "ui.story.working_hint" in (REPO / "ke" / "messages.py").read_text(encoding="utf-8")
