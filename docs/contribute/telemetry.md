---
title: "Telemetry"
description: "SASE records debugging and health metric history locally."
---

# Telemetry

SASE records debugging and health metric history locally. No network service is
required: instrumented processes accumulate metric deltas in memory, periodically flush
them to a SQLite store through the Rust core, and query the same store through the
telemetry diagnostics CLI. "Which parts of sase do I actually use?" is a product-usage
question, not a health question: it is answered by Footprint, the local usage census in
`src/sase/footprint/` with its own SQLite ledger (`~/.sase/footprint/`), not by this
short-lived metric store. See the [Footprint contributor guide](footprint.md) and the
[Footprint reference](../reference/footprint.md).

Telemetry is enabled by default. Set `telemetry.enabled: false` to opt out;
instrumentation then remains connected to lightweight no-op stubs and no samples are
written.

## Architecture

```text
Instrumentation (.labels().inc() / .observe() / .set())
        |
        v
In-process accumulators
        |  periodic flush for daemons; exit flush for runners
        v
sase_core_rs telemetry bindings
        |
        v
~/.sase/telemetry/metrics.sqlite
        |
        +---- sase telemetry cleanup-test-data/health/list/snapshot/status
```

Counters and histograms flush only the delta accumulated since the previous write.
Gauges flush their latest value with a process source identifier; queries discard stale
sources so crashed processes do not remain active forever. Writes use short
transactions, WAL mode, and a bounded busy timeout. A failed flush is retried a bounded
number of times and then dropped at debug log level rather than interrupting normal SASE
work.

The Rust core owns storage, rollups, retention, range aggregation, and histogram
quantiles. Python owns instrumentation, configuration, local path selection, and
presentation.

## Configuration

The default configuration is:

```yaml
telemetry:
  enabled: true
  flush_interval_seconds: 15
  retention:
    raw_seconds: 172800
    rollup_5m_seconds: 2592000
    rollup_1h_seconds: 31536000
  health_thresholds:
    error_rate_warn: 10.0
    error_rate_critical: 25.0
    retry_rate_warn: 10.0
    retry_rate_critical: 25.0
    p95_latency_warn: 300.0
    p95_latency_critical: 600.0
```

| Field                                              | Default    | Meaning                                         |
| -------------------------------------------------- | ---------- | ----------------------------------------------- |
| `telemetry.enabled`                                | `true`     | Record telemetry locally.                       |
| `telemetry.flush_interval_seconds`                 | `15`       | Flush cadence for long-lived processes.         |
| `telemetry.retention.raw_seconds`                  | `172800`   | Raw sample retention: 48 hours.                 |
| `telemetry.retention.rollup_5m_seconds`            | `2592000`  | Five-minute rollup retention: 30 days.          |
| `telemetry.retention.rollup_1h_seconds`            | `31536000` | Hourly rollup retention: one year.              |
| `telemetry.health_thresholds.error_rate_warn`      | `10.0`     | Error-rate percentage that produces WARN.       |
| `telemetry.health_thresholds.error_rate_critical`  | `25.0`     | Error-rate percentage that produces CRITICAL.   |
| `telemetry.health_thresholds.retry_rate_warn`      | `10.0`     | Retry-rate percentage that produces WARN.       |
| `telemetry.health_thresholds.retry_rate_critical`  | `25.0`     | Retry-rate percentage that produces CRITICAL.   |
| `telemetry.health_thresholds.p95_latency_warn`     | `300.0`    | P95 duration in seconds that produces WARN.     |
| `telemetry.health_thresholds.p95_latency_critical` | `600.0`    | P95 duration in seconds that produces CRITICAL. |

The default database path is `~/.sase/telemetry/metrics.sqlite` (under the effective
SASE home). The parent directory and database are created when the first batch is
recorded.

## ToolRun recording metrics

Foreground `sase tool run` records low-cardinality counters only. Run ids, argv, and
agent ids are never metric labels; the detailed fingerprint, sample, and stage corpus
lives in the ToolRun entity store.

| Metric                                 | Labels                                                 | Meaning                                                                      |
| -------------------------------------- | ------------------------------------------------------ | ---------------------------------------------------------------------------- |
| `sase_tool_run_attempts_total`         | `result=recorded\|unrecorded`                          | Begin succeeded or fail-open skipped recording                               |
| `sase_tool_run_recording_errors_total` | `op=begin\|finish\|sample\|fingerprint`                | A ledger write or observation persist failed                                 |
| `sase_tool_run_settlements_total`      | `state=succeeded\|failed\|signaled\|interrupted\|lost` | Terminal recorded outcomes                                                   |
| `sase_tool_run_admissions_total`       | `outcome=admitted\|forced\|abandoned\|unavailable`     | Host admission gate outcomes for capped named tools                          |
| `sase_tool_run_admission_wait_seconds` | `outcome=admitted\|forced\|abandoned\|unavailable`     | Histogram of the admission wait before the command started or the wait ended |

Observation budgets (not command timeouts): each toolchain probe 1s / 4 KiB of retained
output, all probes 2s, each repository or input pass 4s and 64 MiB of content hashing.
Omissions are typed incompleteness, never guessed zeros. Host samples capture monotonic
elapsed time, loadavg, logical CPU count, and Linux PSI `some avg10` at start,
approximately every 10 seconds, and finish.

## Capacity metrics

The scheduler adds up machine capacity over time in three counters without labels:

| Metric                                   | Meaning                                   |
| ---------------------------------------- | ----------------------------------------- |
| `sase_capacity_used_unit_seconds_total`  | Units in use, times seconds               |
| `sase_capacity_limit_unit_seconds_total` | The machine limit in units, times seconds |
| `sase_capacity_measured_seconds_total`   | Seconds that were measured                |

**They bypass the accumulators and the flusher.** The flusher dates a delta when it
flushes, drains each counter on its own, and can drop a batch.
`axe/capacity_intervals.py` instead saves each interval between two readings through
`telemetry/intervals.py`: all three deltas in one transaction, dated by the last second
they cover, and split at local midnight. Do not increment these counters anywhere else.

**Each second counts at most once.** Only the scheduler writes them. After a restart or
a failed save it reads the newest saved second back and credits nothing before it, so an
insert that may have worked is never repeated blindly.

`axe/capacity_days.py` turns them into the
[recorded days](../reference/runner-slots.md#capacity-days) on its own thread, away from
the 15-second reading. Retention still applies: in a zone that is not a whole number of
hours from UTC, a day older than the five-minute rollups cannot be rebuilt.

### Retention and rollups

Raw samples support recent health queries. As raw data ages, the store folds it into
five-minute and hourly rollups; range queries choose the appropriate resolution
transparently. Retention pruning is opportunistic on writes, so a read-only command
never performs cleanup.

## CLI commands

With no subcommand, `sase telemetry` prints a delegation notice and runs
`sase telemetry list`.

### `sase telemetry cleanup-test-data`

Preview or remove rows whose exact labels identify known test data. The match set is
deliberately narrow: `llm_provider=test-provider`, `llm_provider=fakey`, or
`workflow=test-workflow`. The command reports matching raw, five-minute-rollup, and
hourly-rollup rows plus the store size before and after the operation.

```bash
sase telemetry cleanup-test-data --dry-run
sase telemetry cleanup-test-data --yes
```

Every invocation prints the criteria and a preview first. `-n|--dry-run` stops after
that preview without changing the store. Running without either flag also leaves the
store unchanged but exits `2` with a refusal; deletion requires the explicit `-y|--yes`
flag. Exact matching preserves near misses such as `test-provider-local`.

### `sase telemetry health`

Assess the last hour of data using the configured error-rate, retry-rate, and p95
thresholds. Rich output is the default; JSON is available for automation.

```bash
sase telemetry health
sase telemetry health -j
```

Exit codes are `0` for healthy, `1` for degraded/WARN, and `2` for CRITICAL.

### `sase telemetry list`

Display the metric catalog derived from the same definitions used by instrumentation.

```bash
sase telemetry list
sase telemetry list -s "Agent Lifecycle"
sase telemetry list -t histogram
```

| Flag              | Values                          | Meaning                     |
| ----------------- | ------------------------------- | --------------------------- |
| `-s, --subsystem` | subsystem name                  | Restrict the catalog group. |
| `-t, --type`      | `counter`, `gauge`, `histogram` | Restrict the metric kind.   |

### `sase telemetry snapshot`

Query current values from the local store. Counters are summed, current gauges use only
fresh source values, and histograms include count, average, minimum, and maximum.

```bash
sase telemetry snapshot
sase telemetry snapshot -f json
sase telemetry snapshot -s "LLM Provider"
```

| Flag              | Values         | Default | Meaning                    |
| ----------------- | -------------- | ------- | -------------------------- |
| `-f, --format`    | `rich`, `json` | `rich`  | Output format.             |
| `-s, --subsystem` | subsystem name | all     | Restrict returned metrics. |

### `sase telemetry status`

Show whether recording is enabled, the resolved database path and size, raw and rollup
sample counts, inferred flusher state, and last-write freshness by subsystem.

```bash
sase telemetry status
```

## Admin Center Statistics tab

Open the SASE Admin Center with `#` or the command palette, then press `6` or select
**Statistics**. Press `v` or `0` to open its picker, search a name or metric such as
`latency`, and press Enter to open Perf. With an empty filter, `1`–`9` select views by
their assigned shortcut; typed digits filter the search. Bare top-level digits still
switch Admin Center tabs outside the picker. Navigation history survives closing and
reopening Admin Center in the same ACE process, while range and filter state reset. Six
of the first seven views aggregate durable agent run and activity records. **Projects**
loads the shared project-stats report instead: default-branch output, committed plans,
lifetime code, and this machine's runs. The eighth, **Perf**, combines bounded TUI
diagnostic logs with the telemetry metric store described above. The ninth,
**Footprint**, is the local usage census and reads the separate Footprint ledger, never
the telemetry store. The pane loads only while visible, performs aggregation off the UI
thread, refreshes every 30 seconds, and shows loading, empty-range, and query-error
states in place.

The scope header makes the current controls explicit: **Range** shows a friendly summary
and, when space permits, its absolute span; **Group** appears only in the Projects,
Macros, and Perf views and names the active dimension; and **Project** shows **All
projects** or the selected project's display name (falling back to its canonical key),
preceded by a categorical color swatch. A custom range is labeled **Custom**, and narrow
terminals compact the chips without changing the selection. Project keys remain
canonical internally even when a configured display name is shown. Perf is global, so
its project chip stays visible but adds **not applied**.

**All time** has no real start instant, so its absolute span reads
`through <end> · start bounded by retained data` instead of naming a date. What it
covers is whatever the agent-artifact index and the telemetry store still retain — see
[Retention and rollups](perf-runbook.md#retention-and-rollups) for the Perf view's two
retention rules.

The nine numbered views answer different questions:

| #   | View                  | Contents                                                                                                                                                                                                                                                                          |
| --- | --------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 01  | **Overview**          | Run volume over time plus top providers, skills, and projects.                                                                                                                                                                                                                    |
| 02  | **Runners**           | Historical runner occupancy and concurrency trends, with today's effective global limit (including a temporary override) as present-day context.                                                                                                                                  |
| 03  | **Projects**          | Default-branch output, committed plans, lifetime code, and this machine's runs. `g` cycles project, repo, language, model, and Project → Patch. Output/Runs paint first while Code shows `measuring code…`. A bounded Patch list closes with `N additional Patch rows not shown.` |
| 04  | **Providers**         | Provider, model, and effort usage with success rates and average runtime.                                                                                                                                                                                                         |
| 05  | **Activity**          | Skill, memory, and workspace use; the three panels are titled **Top …** because each is truncated to the highest-volume rows.                                                                                                                                                     |
| 06  | **Macros**            | Macro use by frequency, model, project, and co-usage, with an optional focused Macro drill-down.                                                                                                                                                                                  |
| 07  | **Plans & Questions** | Plan lifecycle and tier/phase distributions plus question-session counts and sizes.                                                                                                                                                                                               |
| 08  | **Perf**              | TUI startup and responsiveness, launch and agent/LLM latency, reliability, and the health of each data source.                                                                                                                                                                    |
| 09  | **Footprint**         | Local usage census by feature catalog, lens, and actor; see the [Footprint contributor guide](footprint.md).                                                                                                                                                                      |

Each populated view ends with a compact legend defining its calculated metrics. Press
`?` for the complete per-view glossary, control list, active range/group/project scope,
and freshness notes. On Overview, the Agents Run, Success Rate, and **Run commits (this
machine)** tiles open Projects when clicked; Plans Proposed and Questions open Plans &
Questions. Switching into Projects loads its report; switching back loads a composite
result.

Two Overview definitions differ from each other on purpose: the **Success Rate** tile is
completed ÷ _finished_ runs, while the **Top projects** success column is completed ÷
_all_ runs in the range. "Finished" means the run reached a terminal outcome, so the
tile ignores runs still in progress while the column counts them in its denominator. A
range holding many live runs therefore shows a tile percentage above the column's. The
legend states both.

Overview's **Runs over time** panel is clamped to observed activity. Leading and
trailing zero-run buckets are dropped, so a wide window does not render years of empty
rows, while interior zero buckets are kept so gaps in activity stay visible. If more
than 96 buckets remain, adjacent buckets are merged into equal-width chunks and the
panel title names the new width (for example `Runs over time · 7-day buckets`); an
unaggregated panel keeps the plain title.

The empty state is per view rather than global. Overview and Providers are entirely
run-derived, so they report "No agent runs recorded in …". Projects reports "No projects
recorded" and still shows a project with zero local runs when it has output or lifetime
code. Activity and Plans & Questions are timestamped by when their
skill/memory/plan/question events happened rather than by when the producing agent
launched, so they report their own emptiness ("No skill or memory activity recorded",
"No plans or questions recorded") and still render data in a window that contains no
launches. Runners, Macros, and Perf render their own empty states inside the view.

The default focused-pane keys are:

| Key                 | Action                                                                                   |
| ------------------- | ---------------------------------------------------------------------------------------- |
| `[`/`]`             | Cycle statistic views.                                                                   |
| `v` / `0`           | Open the searchable view picker (default `select_view` keys).                            |
| `1`–`9`             | In an empty picker, jump to the assigned view; otherwise type into the search.           |
| `'`                 | Open the same view picker from the Admin Center-wide jump key.                           |
| `t`/`T`             | Cycle Today, Yesterday, 24h, 7d, 30d, 90d, and All forward / backward.                   |
| `c`                 | Enter a custom absolute or relative time range.                                          |
| `g`                 | Cycle grouping in Projects, Macros, or Perf; cycle the lens on the Footprint view.       |
| `p`                 | Cycle All → each project from the latest unfiltered ranking → All.                       |
| `P`                 | Cycle the same project order backward, wrapping in either direction.                     |
| `x` / `X`           | Focus one Macro / return to all Macros in the Macros view.                               |
| `Ctrl+D` / `Ctrl+U` | Scroll the statistics body down / up by half a page when the range input is not focused. |
| `r`                 | Refresh immediately.                                                                     |
| `?`                 | Open contextual help; press the configured help key again to close.                      |

From a custom range, `t` returns to **Today** and `T` returns to **All time** before
subsequent presses continue through the preset cycle.

Custom ranges accept the named presets (`today`, `yesterday`, `24h`, `7d`, `30d`, `90d`,
`all`) and elapsed windows such as `12h`, `14d`, or `8w`. Calendar inputs accept a month
(`2026-07`), a single day (`2026-07-01`), a closed date range
(`2026-07-01..2026-07-18`), or an open-ended range (`2026-07-01..`). In the configured
SASE timezone, `yesterday` covers the previous calendar day from midnight to midnight,
even when the clocks change. Closed ranges and a bare day include the final date, and
future time is excluded. `sase.stats.ranges.parse_stats_range` is the shared parser.

The project choices are ranked by run count in the most recently loaded unfiltered
result. First open seeds the current project when `ace.current_project.seed_filters` is
on; `p` / `P` can always cycle away from that seed. The cycle is **All projects**
followed by those ranked projects: `p` moves forward and wraps, while `P` moves backward
and wraps. From **All**, `p` selects the first ranked project and `P` selects the last.
If you change the range while a project remains selected, both keys continue to use that
cached list; cycle back to **All** and let the pane reload to rank projects for the new
range. When the selected project has no rows in the range, either key clears the filter
directly to **All projects**.

The project filter applies to run-backed metrics, project-attributed activity (including
the Activity view's skill and memory panels), and—in Plans & Questions—the run-backed
plan lifecycle, Sessions, and Asking agents summaries. Plan tiers and phases, plus
total-question counts and questions-per-session distributions, come from global
documents rather than project-attributed runs. The detailed Plans & Questions view
labels those fields **all projects** while a project is selected. The Overview Plans
Proposed and Questions tiles also use all-project document aggregates, but their tile
faces do not append that scope label. Projects uses three clocks: default-branch commits
by committer time in the selected range, plan documents by first-add committer time in
the plan store, and this machine's runs by launch time. Code is a lifetime measurement
of the committed tree, not a range total. Fetch is a CLI preflight; the Statistics pane
never fetches remotes. Several projects default to project grouping; one project
defaults to model, skips project while cycling, and still offers repo, language, model,
and Project → Patch. The `(no Patch)` row is for runs that have a project but no Patch
attribution. Unchanged fingerprints skip a report-body rebuild, but the first Code
completion still paints. A failed refresh keeps the last good report for that selection
and shows `stale · <time>` with the failure; a first-load failure shows an error rather
than measured zeros. A Code failure keeps Output/Runs usable, ends `measuring code…`,
and stays retryable. Perf does not apply the project filter because its telemetry labels
and TUI diagnostic logs do not carry project attribution. See
[Reading the Admin Center Perf view](perf-runbook.md#reading-the-admin-center-perf-view)
for its panels, sources, retention, and probe flags.

Override these focused-pane bindings under `ace.keymaps.statistics`; the effective keys
are reflected in the pane's hint bar:

```yaml
ace:
  keymaps:
    statistics:
      prev_view: "["
      next_view: "]"
      select_view: "v,0"
      jump_to_entry: "apostrophe"
      cycle_range: "t"
      cycle_range_reverse: "T"
      custom_range: "c"
      cycle_group: "g"
      cycle_project_filter: "p"
      cycle_project_filter_reverse: "P"
      focus_macro: "x"
      clear_macro_focus: "X"
      scroll_down: "ctrl+d"
      scroll_up: "ctrl+u"
      refresh: "r"
      help: "question_mark"
```

The bindings are inactive on every other Admin Center tab and may safely overlap global
app keys. Empty ranges name the active range and show the effective keys for widening it
and, when applicable, clearing the project filter. A first-load query failure shows the
error and the effective refresh key for retrying; a failure after successful data has
loaded keeps the prior result visible while marking the refresh as failed.

## Metric catalog and integration

The catalog contains 45 counters, gauges, and histograms across nine groups: Agent
Lifecycle, LLM Provider, Finalizers, Axe Orchestrator, Machine Capacity,
Hooks/Mentors/Workflows, VCS/Workspace, Gate Turn, and Tool Runs. Run
`sase telemetry list` for the authoritative metric names, kinds, and labels.

Instrumentation remains at debugging and health boundaries: agent runner
setup/finalization, LLM invocation, commit finalizers, axe and routine loops, hook and
mentor runners, VCS operations, active-workspace tracking, zombie detection, the
gate-turn exact-id lookup, and ToolRun recording attempts/errors/outcomes. Call sites
keep the stable `.labels().inc()`, `.observe()`, and `.set()` API regardless of whether
recording is enabled.

The Gate Turn group covers the lookup that maps a gate request ID to its owning gate
turn. `sase_gate_turn_lookup_duration_seconds` times each lookup with a `path` label of
`indexed` (the agent-artifact index answered) or `fallback` (a full-history scan
answered). `sase_gate_turn_lookup_fallbacks_total` counts lookups where the indexed path
could not run at all, so a rising count points at a missing, corrupt, or mid-migration
index (or a stale Rust binding) rather than at slow gates.

## Migration from the external stack

The bundled Docker Compose, Grafana, Prometheus, and Pushgateway stack has been removed.
Existing exported stacks are no longer used by SASE and may be stopped and deleted
independently. Legacy `telemetry.prometheus` configuration is accepted but ignored;
remove it when convenient. Historical data from the old stack is not imported, so local
telemetry begins with samples recorded after upgrading.
