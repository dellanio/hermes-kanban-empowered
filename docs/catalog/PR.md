# plugin-catalog: update kanban-empowered to 0.5.0

<!-- Draft of the catalog PR (title above, body below). Not submitted yet: replace PLACEHOLDER_SHA in
     kanban-empowered.yaml (sha and image) with the full 40-character commit tagged v0.5.0. -->

Updates `plugin-catalog/kanban-empowered.yaml` from 0.4.0 to 0.5.0 ([dellanio/hermes-kanban-empowered](https://github.com/dellanio/hermes-kanban-empowered), MIT), submitted by the repository owner. `version`, `sha` and the `image` pin change, and the description gains a short feature mention and one disclosure clause (below).

## What changes

- **Next cards.** On the Desktop page, right under *Running now*, a single lane shows the next 5 cards of a project in the order Hermes' dispatcher is expected to take them (unheld review cards, then ready ones by priority and age; a `todo` card after the cards it waits on). Each card shows its profile and why it waits; cards held behind a blocked card are only counted. Read-only forecast (`GET /upcoming`), no new writes.
- **Review chain guard (opt-in, `guards.review_chain`).** A card whose body names its reviewers (`Reviews: a -> b`) is completed only by the last one: the existing `pre_tool_call` guard refuses `kanban_complete` from the implementer and from a middle reviewer, with the tool to use instead. Fails open.
- **Gate guard (opt-in, `guards.gate`).** A card marked `Gate: required` lets its implementer call `kanban_request_review` only with a passing gate record for the current commit, written by the project's own gate script under `<git-common-dir>/kanban-gate/<sha>.json`. With `auto allowed` on the card and decision `auto` in the record, the implementer may complete it past the review chain. Fails open.
- Fix: the gate guard's `git` calls close stdin. Inside a managed worker on Windows the inherited stdin is the worker's control pipe, so `git` never returned and the hook held every later tool call of that worker.

## Disclosures

One new behaviour, added to the description and to the README's Disclosures: with `guards.gate` on (off by default), the worker guard runs read-only `git rev-parse` and `git status --porcelain --untracked-files=no` in the card's workspace (no window, stdin closed, 20 s timeout) and reads that commit's gate record under the git directory. It runs no other command, and the plugin never runs the gate checks itself. No new hooks (the guards use the declared `pre_tool_call`), network destinations, data sent to a model, stored credentials or telemetry, and no new private core imports.

## Tests

The plugin's own suite ran for the release. I did not re-run `hermes plugins validate` for this update.

🤖 Generated with [Claude Code](https://claude.com/claude-code)
