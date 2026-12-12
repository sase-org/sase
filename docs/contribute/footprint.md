---
title: "Footprint"
description: "How Footprint feature IDs, the catalog, and report queries work."
---

# Footprint: feature IDs and the catalog

Footprint is a local usage census: a generated **catalog** of every sase surface joined
with per-day aggregate counts, so a review can find surfaces with no recorded use. The
catalog is the denominator; without it, "never used" is indistinguishable from "never
measured."

## How IDs are formed

A feature ID has the form `<ns>:<path>` and matches `^[a-z]+:[a-z0-9_.~#-]+$`. The
namespaces are `cli`, `tui`, `view`, `macro`, `skill`, `config`, `auto`, and `plugin`.
Real registry names that predate the scheme are sanitized through
`sase.footprint.ids.sanitize` (lowercased, disallowed characters become `_`), so
`sase bead +1` is `cli:bead._1` and the `ref:plan` artifact reference is
`tui:artifacts.ref_plan`. Both the recorder and the generator sanitize through that one
helper, so IDs cannot drift between them.

| ns       | Example                      | Source of truth                                 |
| -------- | ---------------------------- | ----------------------------------------------- |
| `cli`    | `cli:bead.list`, `cli:_root` | Full argparse tree; options use `dest` names    |
| `tui`    | `tui:app.zoom_panel`         | Palette catalog, keymap scopes, built-in modes  |
| `view`   | `view:tab.agents`            | Tabs, subtabs, center tabs, stats views, modals |
| `macro`  | `macro:research`             | Bundled macros in `src/sase/macros/`            |
| `skill`  | `skill:sase_repo`            | Generated skill sources                         |
| `config` | `config:ace.page_size`       | `default_config.yml` leaf paths                 |
| `auto`   | `auto:axe.housekeeping.jobs` | AXE routine and job names                       |
| `plugin` | `plugin:listen`              | First-party plugin command words                |

Rules:

- **Allowlist, never denylist.** An unrecognized value collapses to `<ns>:~other`.
  User-defined names (custom macros, custom modes, saved-query contents) become
  `~custom`. `tui:saved_query.<n>` slot numbers are fine.
- **Aliases share one ID.** Legacy CLI words (`changespec`, `task`, `vcs`,
  `artifact-file`) resolve to their canonical command through `ids.CLI_ALIASES`, and TUI
  actions with another catalog name through `ids.TUI_ACTION_ALIASES`. The key binding
  and the palette entry for one action are one feature reached two ways (`via`).
- **Navigation chrome is neither counted nor catalogued.** Cursor movement, scroll, and
  focus/tab cycling live in `ids.NAVIGATION_ACTIONS`. A catalogued action that is never
  recorded would look like a false deletion candidate.
- The generator uses **bundled defaults only**: it never reads the user's config, keymap
  overrides, saved queries, or custom modes, and it keeps only built-in TUI IDs
  (provider-discovered artifact tabs are resolved at record time against their
  `view:tab.*` entries instead).
- **Dialogs come from a source scan** of `src/sase/ace/tui/` and `src/sase/pager/` for
  every class that inherits from a Textual screen, directly or not. A base class that
  nothing constructs is left out, because it can never open.

## How to regenerate

The catalog lives at `src/sase/footprint/catalog.jsonl` (plus a header line with the
schema, entry count, and `rev`). Regenerate it with `just fix` (runs
`just sync-footprint-catalog`); `just lint` fails when the checked-in file drifts from
the registries. A PR that adds a parser leaf, option, binding, macro, skill, view,
modal, or config leaf fails lint until the catalog is regenerated, so surface changes
stay visible in diffs.

`src/sase/footprint/catalog.py` loads the catalog and the overlay off the hot path; hot
paths import only `ids` and `paths`.

## Recording seams

Every TUI hit goes through one mixin, `FootprintTuiMixin` in
`src/sase/ace/tui/_app_watchers_footprint.py` (first in the `AceApp` bases), and one
counter, `bump` in `src/sase/footprint/_tui.py`:

- **`AceApp.run_action` override.** Counts only when `super()` returns `True`. The ID is
  `tui:<scope>.<action>`, with parameters stripped. `via` is `mouse` when
  `on_mouse_down` set a one-shot flag, otherwise `key`.
  - **Scope is declared, never guessed.** A class that owns a scoped keymap sets
    `FOOTPRINT_SCOPE` to its `KeymapRegistry` field name, such as `"gate"` on
    `PlanApprovalModal`. Every other class records under `app`.
  - **Aliases.** `ids.TUI_ACTION_ALIASES` maps an action to its catalog ID when the two
    differ: `reload_projects` is the `projects.reload` key, and `open_tasks_panel` is
    the `tasks` command. A numbered Artifacts jump records the pane's own command, such
    as `tui:artifacts.beads`.
  - **Textual's own actions are skipped.** Backspace, cursor movement, focus, and button
    presses are not sase features. An action whose name Textual also defines counts only
    when the declared scope's keymap binds it, as `app.quit` does. What is left in
    `tui:~other` is a sase action missing from the catalog.
- **Keys that never reach `run_action`.** Textual offers a key to `on_key` handlers and
  focused lists before it checks bindings, so a handler that consumes a configured key
  hides it. Such a handler calls `note_scoped_key(node, field)` after it acts. The
  command-line input, the Tools, Machines, Projects, and Memory panes, and `Enter` on an
  Artifacts list all do this.
- **Pickers.** `note_copy_pick` records `tui:copy.<group>.<target>` with `via=mode` from
  the row chosen in the Copy as palette. The key is not used, because copy keys repeat
  across groups. `note_picker_command` records the palette command that a deck,
  panel-layout, or saved-query pick runs.
- **Handlers that run a command directly.** A click handler, a picker callback, or a
  shared key that hands over to another command must record the command it runs, because
  nothing else will. Call `note_scoped_key` for a command in a declared scope, or
  `note_picker_command` for a palette command ID, after the command runs. Record once
  per gesture, and only when the handler did something: a cancelled picker or a click on
  an inactive chip records nothing. A shared key counts twice on purpose, once for the
  key and once for the specific command, because both features were used. Retry on a
  remote agent does this. Tab clicks need no call, since they record their destination
  as a `view:` ID.
- **Palette.** `commands/execute.py:execute_command` records one hit for `tui:<spec.id>`
  with `via=palette` (`custom.*` collapses to `tui:~custom`).
- **Prefix modes.** `actions/_event_keyboard.py:on_key` records `tui:<mode>.<field>`
  with `via=mode` when a `_handle_<mode>_key` returns `True`, through a reverse
  key→fields map per mode that is rebuilt when the keymap registry object changes.
  Covered modes are `fold`, `leader`, `bang`, `bead_issue`, and `saved_query` (slot
  digits); custom modes record `tui:custom.~custom`. Fold keys that two fields share
  resolve by tab: `fold.agents.*` on Agents, the top-level fields elsewhere. `escape`
  cancels are never counted. Checkout, ancestry, and entry-jump keys are navigation
  chrome and are not recorded.
- **View entry.** `watch_current_tab` records `view:tab.<name>`, the artifacts/files
  subtab watchers record `view:tab.<subtab>`, the admin center callback records
  `view:admin.<tab>`, and the Statistics `_set_view` records `view:stats.<view>`. Tab
  switches count only after startup completes and never for the restored initial tab.
  All view entries use `via=key`.
- **Modals.** The `AceApp.push_screen` override records `view:modal.<snake>` for every
  `ModalScreen`.

`ids.NAVIGATION_ACTIONS` are skipped at every seam.

`tests/footprint/test_tui_parity.py` drives the recorder with every binding, mode key,
and picker command. It fails when a catalogued `tui:` ID cannot be recorded, when a
scoped binding records an ID the catalog lacks, or when a class installs scoped bindings
without declaring a scope. It cannot see a new `on_key` handler that consumes a
configured key, or a click handler that runs a command, so add a case to
`tests/footprint/test_tui_key_seams.py` with the recording call.

The counter is a `dict[(feature_id, via), int]` with one actor classified once at the
first flush. A daemon thread (`sase-footprint-flusher`) wakes every 60 s; when dirty it
swaps the dict, writes aggregated spool lines plus one `probe: tui` line via `_spool`,
and re-reads the mode and generation files. When the mode is `off`, or the generation
changed since the counts began, the batch is discarded. `flush_now(timeout=0.2)` runs
the same write synchronously and is called from `actions/lifecycle.py` `on_unmount` and
the `_hard_exit_ace` flush tuple.

## Performance budgets

| Path            | Budget                                                                                                                                           |
| --------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| CLI hit         | ≤ 100 µs p99 added. No new imports beyond stdlib plus `sase.footprint._cli`/`_spool`/`_actor`/`_mode`/`paths`/`ids`                              |
| TUI action bump | ≤ 2 µs. Zero event-loop I/O (asserted by monkeypatching `os.write` and by thread attribution of every spool write)                               |
| TUI flush       | Daemon thread only. No Textual timer, no pump involvement                                                                                        |
| TUI startup     | Zero Footprint work before first paint. Index maps are built lazily on the first hit                                                             |
| `j`/`k`         | p95 under 16 ms unchanged (`SASE_TUI_PERF=1`, `bench_tui_jk_panes.py::test_bench_patches_jk`); a regression over 0.5 ms blocks work on the seams |

## Derived sources

The hourly fold job also upserts usage that already exists elsewhere, as identity-free
daily rows through `footprint_upsert_derived`. Each source owns one `origin` and is
recomputed idempotently; a failure logs and leaves that origin's previous rows intact.

| Origin            | Source                                                 | Actor / via                                  |
| ----------------- | ------------------------------------------------------ | -------------------------------------------- |
| `derived.macros`  | Launch-prompt macros (`agent_stats_query_macro_usage`) | `human`, `agent`, or `automation` / `prompt` |
| `derived.skills`  | `skill_uses.jsonl` (`skill_name` + day only)           | `agent` / `prompt`                           |
| `derived.config`  | User + overlay config leaf paths (never values)        | `human` / `config`                           |
| `derived.auto`    | `sase_axe_cycles_total` by `cycle_type`                | `automation` / `auto`                        |
| `derived.history` | Opt-in `sase footprint backfill` of zsh history        | `human` / `cli`                              |

A macro row's actor is who launched the agent: `agent` when the launch has a parent,
`automation` when it has none and its `prompt_origin` is `generated`, and `human`
otherwise. Rows indexed before the core recorded `prompt_origin` stay `human`.

Non-catalog macro and skill names collapse to `~custom`. AXE jobs without a matching
telemetry series are left unmeasured. History backfill is never part of the hourly job.

## What the overlay is for

`src/sase/footprint/overlay.yml` holds curated human knowledge, reviewed in PRs:
`protected` classes (`recovery`, `safety`, `bootstrap`, `infra`) for rare-by-design
surfaces with a `why`, `keep` reasons (`rare_by_design`, `safety`, `agent_facing`,
`api_contract`, `other`), and `retire_with` siblings a cut should remove together. Every
key is an exact ID or a trailing-`*` glob, and every key must match at least one catalog
ID. The generator test fails otherwise.

**After fixing broken recording, set `measured_from`.** Zero use before the fix proves
nothing, so the feature must not become a candidate on old evidence. Add an entry for
each repaired ID with `measured_from: YYYY-MM-DD` and a `why`, using the day after the
fix lands so that every machine has time to update. The feature's catalog age then
counts from the later of that day and its first day in the catalog. An entry older than
the gate has no effect and can be removed. A newly catalogued feature needs no entry.

## Queries, evidence, and reviews

Report and card queries live in sase-core. Python calls them through
`sase.core.footprint_facade.footprint_report`, `footprint_card`, and `footprint_decide`.
The request carries the store path, the overlay as JSON (Python parses YAML), the
overlay's `measured_from` days as a separate field, `today`, an optional window (`60`
days by default, `null` for all), actor scope (`you` / `agents` / `automation` /
`everyone`), lens, optional area or feature ID, and the gate thresholds.

Each feature has exactly one evidence state: `not_measured`, `too_new`, `used`,
`rare_by_design`, `no_recorded_use`, or `retired`. A feature with no recorded use is
`not_measured` when its source cannot show non-use: a scheduler job (kind `auto` with a
parent) has no run counter, and a config leaf records only overrides. A local review
decision (`keep` / `later` / `cut`) is metadata on top of that state. Overlay `keep`
counts as decided. `later` re-enters Cold after `snooze_until`. The candidate gate is 60
catalog days and 30 observed active days, excluding a 3-day live calibration window.
Missing stores return an empty report and do not create the file.

Lenses: `map`, `cold`, `fading`, `agent-only`, `dead-paths`, `friction`, `hot`,
`coverage`, `decisions`. Map with no area returns area rows only. Multi-machine merge
arrives through export/import: the report header carries the imported-pack count and
day, usage days merge as `min(7, local + imported)` per week, and observed days merge as
`max(local, imported)`. Dead paths, friction, and coverage stay local.

## Export governance

Export packs carry exactly these fields per pack: `schema`, `nonce`, `week`, `sase`
(major.minor), `os` (`linux`/`darwin`), `observed` days per surface, `features` (`id`,
`actor`, `days`, bucketed `n`), and `not_measured` surfaces. Excluded: `~custom` and
`~other` IDs, config leaves, option IDs (`#dest`), plugin names, reviews, durations, and
imported data.

Any change to the exported fields requires a new decision record. A server can never
enable extra fields or modes: the pack shape is fixed by the exporter.
