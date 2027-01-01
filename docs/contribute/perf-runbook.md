---
title: "sase tui Performance Runbook"
description:
  "This runbook explains how to capture and compare performance data for sase's TUI, the
  sase tui terminal user interface."
---

# `sase tui` Performance Runbook

This runbook documents tracing and benchmark methods developed for the TUI performance
overhaul (bead `sase-w.1`, `sdd/epics/202604/tui_perf_overhaul_1.md`) and used by later
phases.

## Lean waiting-runner measurement

Planning baseline (athena, 2026-11-21): blocked runners used 330–355 MB RSS and 0.8–2.4%
CPU. Measure the lean waiter with three concurrent processes and 15-minute windows; the
harness prints median/max VmRSS, RssAnon, and PSS, CPU percent, release latency, and
kill latency. `--json` preserves each result for comparison.

```bash
tools/lean_wait_harness --heartbeat fresh --minutes 15 --waiters 3 \
  --json ~/.sase/perf/lean-wait-fresh.json
tools/lean_wait_harness --heartbeat stale --minutes 15 --waiters 3 \
  --end-action term --json ~/.sase/perf/lean-wait-stale.json
```

The harness uses a private temporary `SASE_HOME`, cleans up all waiters, and
distinguishes fresh steady-state from stale-probe and SIGTERM costs.

## Athena host-relief baseline

Bead `sase-zn.1` recorded athena's 2026-09-11 host-pressure baseline during prompt-input
lag. Later `sase-zn` phases use it to track CPU, heap, refresh, and scratch pressure.

| signal               | before                                                                                                                            | after host relief                                                                           |
| -------------------- | --------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------- |
| `/tmp` tmpfs         | 20G used, 13G available, 62% full                                                                                                 | 5.6G used, 26G available, 18% full                                                          |
| `/` filesystem       | 837G used, 29G available, 97% full                                                                                                | 815G used, 51G available, 95% full                                                          |
| swap                 | 30.4G used of 64G                                                                                                                 | 13.1G used of 64G                                                                           |
| sase's TUI process   | PID 2019865, 10036968 kB RSS, 3332948 kB swap                                                                                     | PID 2351038, 766372 kB RSS, 0 kB swap                                                       |
| SASE scratch matches | 24 matched `/tmp/*cargo-target*`, `/tmp/*core-target*`, `/tmp/sase-*-recovery*`, and synced managed-root build targets; 37G total | 0 remaining matches                                                                         |
| `SASE_TMPDIR`        | `/home/bryan/tmp/sase`, via `/home/bryan/tmp -> Sync/home/tmp`                                                                    | `/home/bryan/.cache/sase/tmp` in chezmoi-managed `.profile` and the live sase's TUI process |

The cleanup removed only SASE-named cargo/core target directories, SASE recovery
bundles, and the stale `~/.sase/perf/tui_trace.jsonl` file. The durable environment
change is in the chezmoi source `home/dot_profile`, applied to `~/.profile`, then sase's
TUI was restarted in tmux pane `sase:5.1` after sourcing the updated profile.

Py-spy profiles from the same run are stored outside the repo at:

- `~/.sase/perf/athena-host-relief-before-20260911T1542.svg`
- `~/.sase/perf/athena-host-relief-after-20260911T1546.svg`

Both profile runs reported delayed sampling under remaining host load, so treat the
flamegraphs as attribution hints rather than precise wall-clock percentages. The
resource deltas above are the reliable phase-1 baseline.

## Athena phase-8 verification

Bead `sase-zn.8` remeasured athena on 2026-09-12, 13:15–13:20 EDT, under agent and
pytest load: load average was `38.93 / 37.40 / 37.07`, with many runners and pytest
workers active.

| signal             | 2026-09-12 verification                                                                                                                                                           |
| ------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `/tmp` tmpfs       | 22M used of 32G; no `/tmp/*cargo-target*`, `/tmp/*core-target*`, or `/tmp/sase-*-recovery*` matches remained                                                                      |
| `/` filesystem     | 847G used, 19G available, 98% full                                                                                                                                                |
| swap               | 8.3G used of 64G                                                                                                                                                                  |
| sase's TUI process | PID 54331, up 5h09m; `VmRSS: 1199148 kB`, `VmSwap: 275464 kB`, `Anonymous: 1163148 kB`                                                                                            |
| sase's TUI CPU     | main thread sampled at 569 ticks over 60s, about 0.095 cores, or roughly 2.3 CPU-hours/day; whole process was about 0.30 cores under load                                         |
| SASE scratch       | live `SASE_TMPDIR=/home/bryan/.cache/sase/tmp`; managed `cargo-targets/` was present and bounded at 68K                                                                           |
| old hot frames     | 25s `py-spy` raw capture had no `reconcile_agent_artifact_index_dismissed_family_members` samples and only 4/2399 `read_current_notifications_snapshot` samples                   |
| watchdog           | not green: the last 30 minutes contained 17 `tui_hitch` and 5 `tui_pump_hitch` starts, with fresh Agents-tab hitches during the run                                               |
| key-to-paint       | not re-confirmed green: the live sase's TUI process was not started with `SASE_TUI_PERF=1`; the existing `tui_jk.jsonl` was stale from 2026-09-10 and showed Agents p95 174.06 ms |

Profile: `~/.sase/perf/athena-verify-sase-zn8-20260912T131736.raw`. Sampling delays and
550 read errors under load limit it to top-frame attribution. Phase 8 is mixed: memory,
scratch, CPU, and original hot frames look bounded, but watchdog and key-to-paint
targets remain unproven. Remaining hitches point to Agents-tab refresh/render work.

## Agents query load tiering

Bead `sase-zu.7` removed the `sase-zu` load-tiering beta flags on 2026-09-13 and
remeasured the `not machine:apollo` startup cliff. The key behavior is now
unconditional: safe indexed query pushdown stays on Tier 1, unsupported queries defer
full-history reconciliation instead of blocking first paint, and full-history artifact
index loads use the index before falling back to a source scan.

Reproduce the synthetic archive benchmark with the workspace virtualenv:

```bash
.venv/bin/python tests/perf/bench_agent_load_tiering.py \
  --output ~/.sase/perf/agent_load_tiering_sase-zu.7_20260913.json
```

The 2026-09-13 run used `sase-core-rs` 0.34.24 and a 13,000-artifact fixture with
`not machine:apollo`, 5 measured runs, 1 warmup run, and `requested_limit=100`.

| path / signal                | before evidence                                                                                             | after evidence                                                                                                      |
| ---------------------------- | ----------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| startup first paint          | 2026-09-12 04:57 EDT Tier 1 indexed load: 688 index rows, `agents_ready_seconds=8.036`                      | Real archive direct loader from this checkout: Tier 1 artifact-index load, 820 records, 100 returned rows, no error |
| source-scan cliff            | 2026-09-12 05:42, 05:56, 06:20 EDT Tier 2 source scans: `agents_ready_seconds=23.336`, `24.395`, `42.663`   | Synthetic source scan remains the expensive baseline: p50 `8621.35 ms`, p95 `8891.94 ms`                            |
| bounded indexed first window | Regressed path escalated to full source scan for `not machine:apollo`                                       | Synthetic Tier 1 indexed bounded path: p50 `107.17 ms`, p95 `113.48 ms`, 113 visible rows                           |
| full-history indexed parity  | Source scan was the only complete-history path for this query                                               | Synthetic full-history index path: p50 `7672.78 ms`, p95 `7986.75 ms`, `missing_count=0`, `visible_extra_count=0`   |
| live log tail                | 2026-09-13 `tui_agent_loads.jsonl` still contains old-process full reloads before this checkout is deployed | 2026-09-13 `tui_startup.jsonl` tail shows Tier 1 artifact-index startups, latest `agents_ready_seconds=8.013`       |

Interpretation: the measured first-window load is again in line with the indexed 04:57
baseline rather than the 06:20 source-scan cliff. The bounded window is intentionally
incomplete (`has_more=true`) while the complete indexed path proves parity with the
source scan. If a future query cannot be narrowed by the artifact index, the loader
should report the visible result as incomplete and defer history; it should not increase
the startup read to the full archive.

### Measured acceptance (sase-zu.8.5)

Bead `sase-zu.8.5` remeasured the repaired tree on 2026-09-13 15:00-15:30 EDT: main tree
`d698f92e05`, `sase-core-revision.txt` `23f19f0` built by `just install-venv` from the
linked checkout (`sase-core-rs` 0.34.24 dev build, index schema 30, scan wire 9). The
sase-zu.7 full-history rows above measured a cached index read, not production's
revalidating path, and are superseded by these numbers. The harness now routes every
path, the source scan reference included, through the tab's
`compute_apply_loaded_agents` dismissal step, reports read/repair/decode counters, a
periodic Tier 1 revalidate, and a settled unchanged-query session:

```bash
.venv/bin/python tests/perf/bench_agent_load_tiering.py \
  --fixture-root ~/.cache/sase/tmp/agent-load-tiering-13k --session-refreshes 10 \
  --output ~/.sase/perf/agent_load_tiering_sase-zu.8.5_synthetic13k_20260913.json
.venv/bin/python tests/perf/bench_agent_load_tiering.py --sase-home ~/.sase \
  --output ~/.sase/perf/agent_load_tiering_sase-zu.8.5_athena_real_20260913.json
```

Both runs used `not machine:apollo`, 5 measured runs, 1 warmup and `requested_limit=100`
on a host running other agents. Speedups divide the source-scan p50 by the path's p50;
the session baseline models the pre-epic behavior of one source scan per broad refresh.

13,000-artifact synthetic fixture (warm page cache, 270 hidden rows):

| path                       | p50 / p95 / max ms       | read / repair / decode work                        | speedup | missing / extra |
| -------------------------- | ------------------------ | -------------------------------------------------- | ------- | --------------- |
| source scan                | 8933.0 / 9711.8 / 9711.8 | 13,000 dirs, 26,003 marker files parsed            | 1.00x   | reference       |
| bounded first paint        | 101.1 / 110.8 / 110.8    | 0 marker checks, 104 records decoded               | 88.32x  | bounded prefix  |
| actual full history        | 9280.9 / 9928.0 / 9928.0 | 12,938 marker checks, 0 repaired, 12,803 decoded   | 0.96x   | 0 / 0           |
| periodic Tier 1 revalidate | 136.0 / 174.9 / 174.9    | 339 marker checks, 0 repaired, 204 decoded         | -       | -               |
| 10-refresh settled session | 10130.5 total            | 1 full-history read, 12,938 checks, 13,947 decoded | 10.6x   | -               |

Athena real archive (11,183 source artifacts):

| path                       | p50 / p95 / max ms          | read / repair / decode work                       | speedup | missing / extra |
| -------------------------- | --------------------------- | ------------------------------------------------- | ------- | --------------- |
| source scan                | 10866.4 / 11253.6 / 11253.6 | 11,183 dirs, 41,272 marker files parsed           | 1.00x   | reference       |
| bounded first paint        | 1002.4 / 1202.8 / 1202.8    | 0 marker checks, 1,062 records decoded            | 10.84x  | bounded prefix  |
| actual full history        | 2988.8 / 4381.5 / 4381.5    | 7,201 marker checks, 0 repaired, 1,389 decoded    | 3.64x   | 13 / 1          |
| periodic Tier 1 revalidate | 1087.6 / 1300.6 / 1300.6    | 6,813 marker checks, 0 repaired, 1,273 decoded    | -       | -               |
| 10-refresh settled session | 10315.0 total               | 1 full-history read, 7,201 checks, 13,071 decoded | 12.6x   | -               |

Stage attribution. On the warm synthetic fixture the raw Rust calls are close: source
scan p50 1916 ms, cached full-history index read 1624 ms, revalidating full-history read
2283 ms. Revalidation's source-directory reconcile plus 12,938 marker signatures is the
epic-added cost (about 660 ms). The remaining time is per-row Python work that both
paths share: dict-to-wire conversion (about 1.3 s), `Agent` decode (about 2.0 s) and the
agents-live filter building one field entry per row (about 2.9 s). A single
non-selective full-history load is therefore not faster than the source scan on a warm
fixture, and this benchmark does not claim it is. On the real archive the raw Rust
source scan is 5924 ms against a 1029 ms revalidating index read, because the index
drops hidden, dismissed and non-matching rows before decode (956 of 11,183 records).
Most of the Tier 1 revalidate cost there is hidden-row repair: about 6,800 marker
checks.

Real-archive parity. All 13 missing rows are `--code` and `--mon` members of dismissed
sessions. The Rust index hides descendants of a dismissed session root (sase-core
`34b3229`, before this epic), but the tab's Python dismissal step, which the source scan
reference uses, does not. The one extra row was an agent created during the run. Before
the dismissal step was added, 107 rows differed; every one was a dismissed identity or
one of those session members.

Live session: sase's TUI from this tree (`sase tui -x --tab agents`, PID 2078791, logs
in `~/.sase/perf/sase-zu.8.5-tui_{startup,agent_loads,trace}.jsonl`) against the real
archive, with the `not machine:apollo` query committed interactively:

| signal                     | observation                                                                                                   |
| -------------------------- | ------------------------------------------------------------------------------------------------------------- |
| startup                    | Tier 1 artifact-index startup, `on_mount_to_first_paint_seconds=0.414`, `agents_ready_seconds=6.457`          |
| query commit               | bounded `filter` load, 1506 ms, 171 rows, `has_more=true`                                                     |
| automatic history upgrade  | exactly one `input_quiet_tier2_reconcile`, 7154 ms, `complete_history=true`                                   |
| ordinary refreshes, 14 min | 13 cached index `auto_refresh` loads (p50 1421 ms, max 3181 ms), no repeated full-history load                |
| periodic revalidate        | 3 `tier1_index_revalidate` loads, p50 1570 ms                                                                 |
| exact deltas               | 20 watcher, starting-poll and notification deltas, p50 about 150 ms                                           |
| explicit Full history      | `,y`, then `f` in the Refresh panel: one `manual_full_history` load, 4066 ms, `complete_history=true`         |
| remaining expensive stage  | 3 bounded loads before the upgrade fell back to a 6.7-7.4 s source scan: `artifact index operation lock busy` |

First paint stays in the indexed baseline range (8.036 s on 2026-09-12; 5.5-6.8 s in the
live sase's TUI today). Unchanged covered history is loaded once per committed query.
The lock-busy fallbacks come from the process-local index lock's 50 ms read timeout,
which `62ad9b657c` added. Old artifact directories are outside the bounded startup
inotify watch budget. Their marker changes therefore reach the tab through revalidation,
not watcher deltas: a touched July `done.json` showed up in the index as a new
`done_sig` without a rebuild.

## Idle-host CPU diet

An idle sase host (TUI open, routines running, no agent work) used to burn roughly four
cores: job subprocesses at ~109 spawns/min, each paying ~0.6s of import tax, plus the
TUI's unconditional full reconcile every `refresh_interval`. The idle-CPU-diet epic
(`sase-wn`) turns ticks cheap instead of rare. Use this recipe when a host looks busy at
rest again — it should take about five minutes.

Success criteria (idle, no agent work):

| signal                        | budget                                              |
| ----------------------------- | --------------------------------------------------- |
| sase sustained CPU            | < 0.4 cores                                         |
| job subprocess spawns         | < 25/min across every routine                       |
| representative job import     | < 0.2s / < 400 modules                              |
| idle TUI                      | < 10% of a core, ~0 stall-watchdog records / 30 min |
| idle axe collector file opens | near zero when nothing changed                      |

Agents refresh keeps the index and its WAL in the stat-only token. A quiet tick does not
open SQLite; index drift with a live watcher calls the bounded `changes_since` cursor
and queues exact artifact-dir deltas. Cursor overflow or an epoch reset gets one Tier 1
load and a new head anchor. Pulse-only drift still uses the in-memory bridge.

The spawn budget sits on a floor of unconditional starts. `stale_running_cleanup` waits
for process exits, which touch no file, so no fs trigger can guard it. Its hooks (5s)
copy uses the `process_exit` trigger, which looks for dead owners inside the routine. At
idle that copy starts only every `max_quiet: 60s`, and the unconditional checks (300s)
copy adds one start every five minutes: ~1.2/min together, down from ~12/min on the
`always` trigger. The rest of the shipped-config floor is `max_quiet: 120s` re-fires
from the nine fs-guarded jobs (~4.5/min), the `run_every: 30s` waits-lane pair (~4/min),
and the ≥60s always-trigger lanes (~2/min): ≈ 12/min total. At the post-diet import cost
(< 0.2s per boot) that floor is well under a tenth of a core, which is why the budget is
a low spawn _rate_, not zero.

The `process_exit` check itself runs on every hooks tick, so it has to stay cheap. It
starts no processes, does not decode the agent index, and parses a ProjectSpec or the
proc store again only after the file changed. On athena (2026-12-28, 80 project
directories, 12 dead owners) one check took 3.4 ms at the median; keep it under 5 ms.

`stale_running_cleanup` is the costliest of these jobs, because each run does real work
beyond its import. On athena (2026-11-21, 11 retained dead-pid monitor holds), one idle
run cost 4.3 s of CPU before the spawn-floor phase (`tailnet-1e.6.1.4`) and 0.8 s after
it. The retained holds were not new work on each sweep. The cost came from:

- resolving each hold's checkout through the workspace provider's `ensure_*` clone and
  sidecar functions;
- re-listing every ProjectSpec for each artifact-path lookup;
- re-reading the proc store for each monitor marker;
- importing the monitor-start, LLM-provider, and notification graphs.

The sweep now resolves paths read-only, memoizes the alias map and the proc snapshot per
sweep, and imports none of those graphs. What remains is mostly the
`reconcile_dead_supervisors` index query (about 0.25 s, because it decodes every active
row before filtering to monitors) plus one config load. The guards are
`test_cleanup_sweep_never_reaches_workspace_provider_ensure` and
`test_stale_running_sweep_closure_excludes_monitor_and_llm_graphs`.

The six Patch-glob hooks jobs fire only on Patch content changes. An fs trigger tokens a
watched ProjectSpec by its content without the `RUNNING` workspace-claim block, and
ignores dot-prefixed temp files. Agent launches, exits, and `external_issue_mirror`
leases rewrite only that block, and they used to re-fire all six jobs about every 20 s
on a busy host.

Deterministic regression floors live in tests, not wall-clock CI:

- job-SDK import closure: `tests/test_chop_import_budget.py` (and
  `tests/test_idle_cpu_diet_guardrails.py`)
- zero-spawn idle tick for fs-guarded hooks-lane jobs:
  `tests/test_axe_default_chop_triggers.py` / `tests/test_idle_cpu_diet_guardrails.py`

### Five-minute diagnosis

```bash
# 1. Fleet spawn rate and no-op ratio (reads routine metrics.json). spawns/min is a
#    rolling-window average that decays between ticks and sums across routines; see
#    docs/reference/automation/scheduler.md#routine-ticks
sase axe routine status

# 2. Confirm the human overlay matches on-disk counters
#    (the persisted spawn_rate_per_minute is as of the routine's last 30s write)
jq '{chops_spawned, chops_no_op, chops_skipped, last_tick_spawns, last_tick_skipped,
     spawn_rate_per_minute, spawn_window_seconds, no_op_ratio}' \
  ~/.sase/axe/lumberjacks/*/metrics.json

# 3. Process CPU over a quiet minute (/proc deltas)
pidof -x sase; ps -o pid,pcpu,pmem,comm -p $(pgrep -d, -f 'sase (tui|axe)')
# sample twice, 60s apart:
awk '{print $1,$14,$15}' /proc/$(pgrep -n -f 'sase tui')/stat; sleep 60; \
awk '{print $1,$14,$15}' /proc/$(pgrep -n -f 'sase tui')/stat
# utime+stime ticks / (HZ * elapsed) is cores used. On Linux HZ is usually 100.

# 4. Stall-watchdog count over a 30-minute idle TUI session
jq -s 'map(select(.event=="tui_stall" or .event=="tui_hitch")) | length' \
  ~/.sase/logs/tui_stalls.jsonl

# 5. Per-tick TUI counters (surfaces reloaded, axe collector file opens)
SASE_TUI_TRACE=1 sase tui
# quit after a few idle refresh intervals, then:
jq -c 'select(.span=="refresh.auto_tick")' ~/.sase/perf/tui_trace.jsonl | tail
jq -c 'select(.event=="axe.collect")' ~/.sase/perf/tui_trace.jsonl | tail
jq -c 'select(.span=="refresh.auto_tick") | {rows_changed, max_staleness_ms, surfaces}' \
  ~/.sase/perf/tui_trace.jsonl | tail

# 5b. Reading the rr witness (every This-tab Agents refresh that changed a row)
jq -c 'select(.event=="refresh.manual_fixed")' ~/.sase/logs/tui_agent_loads.jsonl | tail

# 6. Job import cost (wall-clock; the test suite locks the module set, not time)
python -X importtime -c "import sase.jobs.sdk" 2>&1 | tail -1
python -c "import sase.jobs.sdk, sys; print(len(sys.modules))"

# 7. Routine run-history gap analysis (idle ticks should be skipped, not no_op)
#    History lives under the legacy lumberjacks/<routine>/chops/<job>/ paths.
python - <<'PY'
from pathlib import Path
import json
root = Path.home() / ".sase" / "axe" / "lumberjacks"
for routine in sorted(root.iterdir()):
    jobs_dir = routine / "chops"
    for job in sorted(jobs_dir.glob("*")) if jobs_dir.exists() else []:
        index = job / "index.json"
        if not index.exists():
            continue
        ids = json.loads(index.read_text())[:8]
        print(f"== {routine.name}/{job.name} ==")
        for run_id in ids:
            meta = json.loads((job / "runs" / f"{run_id}.json").read_text())
            print(f"  {meta.get('started_at')} {meta.get('status')} {meta.get('reason')}")
PY
```

A quiet host after the diet should show `sase axe routine status` **Job load** at or
below the ~12/min shipped-config floor — fs-guarded jobs and the hooks copy of
`stale_running_cleanup` contribute 0.0 between `max_quiet` re-fires, and their lanes
report last tick `0 spawned` — and `refresh.auto_tick` records with
`surfaces_reloaded=0` (or only `axe`/`notifications` when those tokens actually moved)
and `axe_file_opens` near zero. If spawn rate is well above the floor, check whether
shipped jobs lost their `fs` or `process_exit` trigger in `src/sase/default_config.yml`.

### macOS idle-host measurement

The Linux recipe above reads `/proc`, so on macOS take two snapshots 30 minutes apart
with `proc_pid_rusage` (`RUSAGE_INFO_V4`) instead. Do not poll in between: macOS
accumulates each process's own CPU (`ri_user_time`, `ri_system_time`) and that of its
reaped children (`ri_child_user_time`, `ri_child_system_time`) on the parent process.
Convert those counters with `mach_timebase_info` — on Apple Silicon they are Mach
absolute time ticks (24 MHz, `125/3` ns), not nanoseconds.

The script below reports, for the TUI, the service host, the scheduler, each routine,
the Telegram receiver, and the gateway:

- own CPU (`SELF%`), finished children CPU (`CHILD%`), and combined CPU (`TOTAL%`) as a
  percentage of one core;
- physical memory footprint (`PHYS_MB`, from `ri_phys_footprint`) and the SASE total;
- job starts per minute (`SPAWNS/M`) and no-op share (`NO-OP%`) from routine
  `metrics.json` deltas;
- `tmux` server own + finished children CPU and footprint on a separate line outside
  SASE's total;
- any process that started or ended during the window (keyed by `(pid, start_abstime)`),
  plus the SASE commit, whether the TUI was open, any agents seen, and system sleep
  detection (`WALL_S - AWAKE_S`).

`SAMPLE_SECONDS` defaults to `1800` (30 minutes). Run it on the Mac (or pipe it over
SSH):

```bash
SAMPLE_SECONDS=1800 python3 - <<'PY'
import ctypes, datetime, json, os, pathlib, shlex, subprocess, sys, time

DURATION = float(os.environ.get("SAMPLE_SECONDS", "1800"))
RUSAGE_INFO_V4 = 4
MIB = 1024 * 1024
VALUE_FLAGS = frozenset({"-F", "-f", "--enable-feature", "--disable-feature"})
TMUX_CLIENT_CMDS = frozenset(
    {"attach", "attach-session", "a", "at", "ls", "list-sessions", "display-message"}
)
EXPECTED_ROLES = ("tui", "service_host", "scheduler", "telegram_receiver", "gateway")


class MachTimebaseInfo(ctypes.Structure):
    _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]


class RusageInfoV4(ctypes.Structure):
    _fields_ = [
        ("ri_uuid", ctypes.c_uint8 * 16),
        ("ri_user_time", ctypes.c_uint64),
        ("ri_system_time", ctypes.c_uint64),
        ("ri_pkg_idle_wkups", ctypes.c_uint64),
        ("ri_interrupt_wkups", ctypes.c_uint64),
        ("ri_pageins", ctypes.c_uint64),
        ("ri_wired_size", ctypes.c_uint64),
        ("ri_resident_size", ctypes.c_uint64),
        ("ri_phys_footprint", ctypes.c_uint64),
        ("ri_proc_start_abstime", ctypes.c_uint64),
        ("ri_proc_exit_abstime", ctypes.c_uint64),
        ("ri_child_user_time", ctypes.c_uint64),
        ("ri_child_system_time", ctypes.c_uint64),
        ("ri_child_pkg_idle_wkups", ctypes.c_uint64),
        ("ri_child_interrupt_wkups", ctypes.c_uint64),
        ("ri_child_pageins", ctypes.c_uint64),
        ("ri_child_elapsed_abstime", ctypes.c_uint64),
        ("ri_diskio_bytesread", ctypes.c_uint64),
        ("ri_diskio_byteswritten", ctypes.c_uint64),
        ("ri_cpu_time_qos_default", ctypes.c_uint64),
        ("ri_cpu_time_qos_maintenance", ctypes.c_uint64),
        ("ri_cpu_time_qos_background", ctypes.c_uint64),
        ("ri_cpu_time_qos_utility", ctypes.c_uint64),
        ("ri_cpu_time_qos_legacy", ctypes.c_uint64),
        ("ri_cpu_time_qos_user_initiated", ctypes.c_uint64),
        ("ri_cpu_time_qos_user_interactive", ctypes.c_uint64),
        ("ri_billed_system_time", ctypes.c_uint64),
        ("ri_serviced_system_time", ctypes.c_uint64),
        ("ri_logical_writes", ctypes.c_uint64),
        ("ri_lifetime_max_phys_footprint", ctypes.c_uint64),
        ("ri_instructions", ctypes.c_uint64),
        ("ri_cycles", ctypes.c_uint64),
        ("ri_billed_energy", ctypes.c_uint64),
        ("ri_serviced_energy", ctypes.c_uint64),
        ("ri_interval_max_phys_footprint", ctypes.c_uint64),
        ("ri_runnable_time", ctypes.c_uint64),
    ]


lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
lib.mach_timebase_info.argtypes = [ctypes.POINTER(MachTimebaseInfo)]
lib.mach_timebase_info.restype = ctypes.c_int
lib.proc_pid_rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
lib.proc_pid_rusage.restype = ctypes.c_int

tb = MachTimebaseInfo()
if lib.mach_timebase_info(ctypes.byref(tb)) != 0:
    raise RuntimeError("mach_timebase_info failed")
TICK_S = (tb.numer / tb.denom) * 1e-9
MY_UID = os.getuid()


def parse_tokens(args):
    try:
        return shlex.split(args)
    except ValueError:
        return args.split()


def sase_subcommands(tokens):
    pos, i = [], 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        pos.append(tok)
        i += 1
    return pos


def classify(ppid, args):
    tokens = parse_tokens(args)
    if not tokens:
        return None
    i = 0
    if os.path.basename(tokens[0]).startswith("python"):
        i = 1
        while i < len(tokens) and tokens[i].startswith("-"):
            if tokens[i] == "-m":
                i += 1
                break
            if tokens[i] == "-c":
                return None
            if tokens[i] in ("-W", "-X"):
                i += 2
                continue
            i += 1
        if i >= len(tokens):
            return None
    exe = os.path.basename(tokens[i])
    rest = tokens[i + 1 :]
    if exe == "sase_gateway":
        return "gateway"
    if exe == "sase_job_tg_inbound" and "--receiver" in rest:
        return "telegram_receiver"
    if exe == "sase":
        sub = sase_subcommands(rest)
        if sub[:2] == ["service", "run"]:
            return "service_host"
        if sub[:2] == ["scheduler", "run"]:
            return "scheduler"
        if sub[:3] == ["axe", "routine", "run"] and len(sub) >= 4:
            return f"routine:{sub[3]}"
        if sub[:1] in (["tui"], ["ace"]):
            return "tui"
    if exe == "tmux" and ppid == 1 and not (TMUX_CLIENT_CMDS & set(rest)):
        return "tmux"
    return None


def rusage(pid):
    ru = RusageInfoV4()
    if lib.proc_pid_rusage(pid, RUSAGE_INFO_V4, ctypes.byref(ru)) != 0:
        return None
    return (
        ru.ri_proc_start_abstime,
        (ru.ri_user_time + ru.ri_system_time) * TICK_S,
        (ru.ri_child_user_time + ru.ri_child_system_time) * TICK_S,
        ru.ri_phys_footprint,
    )


def snapshot():
    procs, agents = {}, []
    out = subprocess.check_output(
        ["ps", "-ww", "-axo", "pid=,ppid=,uid=,args="], text=True
    )
    for line in out.splitlines():
        parts = line.strip().split(None, 3)
        if len(parts) < 4:
            continue
        pid, ppid, uid, args = int(parts[0]), int(parts[1]), int(parts[2]), parts[3]
        if uid != MY_UID:
            continue
        if "run_agent_runner.py" in args or "run_agent_lean_wait.py" in args:
            agents.append(pid)
        label = classify(ppid, args)
        if not label:
            continue
        ru = rusage(pid)
        if ru is None:
            continue
        start_abs, self_s, child_s, phys = ru
        procs[(pid, start_abs)] = {
            "label": label,
            "pid": pid,
            "ppid": ppid,
            "self_s": self_s,
            "child_s": child_s,
            "phys": phys,
        }
    metrics = {}
    root = pathlib.Path.home() / ".sase" / "axe" / "lumberjacks"
    if root.exists():
        for path in sorted(root.glob("*/metrics.json")):
            try:
                data = json.loads(path.read_text())
                metrics[path.parent.name] = (
                    int(data.get("chops_spawned", 0)),
                    int(data.get("chops_no_op", 0)),
                )
            except (OSError, ValueError, TypeError):
                pass
    return procs, metrics, agents


def sase_commit():
    repo = pathlib.Path(
        os.environ.get(
            "SASE_REPO",
            str(pathlib.Path.home() / "projects" / "github" / "sase-org" / "sase"),
        )
    )
    if not repo.exists():
        return "unknown"
    try:
        return subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except OSError:
        return "unknown"


def recent_workflows(since_epoch):
    wf_root = pathlib.Path.home() / ".sase" / "workflows"
    found = []
    if wf_root.exists():
        for path in wf_root.glob("*/*.txt"):
            try:
                if path.stat().st_mtime >= since_epoch:
                    found.append(path.name)
            except OSError:
                pass
    return sorted(found)


wall0_dt = datetime.datetime.now().astimezone()
wall0, mono0 = time.time(), time.monotonic()
p0, m0, a0 = snapshot()
print(
    f"Snapshot 0 taken at {wall0_dt.isoformat(timespec='seconds')} "
    f"({len(p0)} tracked procs); sleeping {DURATION:.0f}s...",
    file=sys.stderr,
    flush=True,
)
time.sleep(DURATION)
p1, m1, a1 = snapshot()
wall1, mono1 = time.time(), time.monotonic()
wall1_dt = datetime.datetime.now().astimezone()

awake_s = mono1 - mono0
wall_s = wall1 - wall0
started = sorted(set(p1) - set(p0), key=lambda k: (p1[k]["label"], k[0]))
ended = sorted(set(p0) - set(p1), key=lambda k: (p0[k]["label"], k[0]))
stable_keys = sorted(set(p0) & set(p1), key=lambda k: (p1[k]["label"], k[0]))

restarted_routines = set()
for k in started:
    if p1[k]["label"].startswith("routine:"):
        restarted_routines.add(p1[k]["label"].split(":", 1)[1])
for k in ended:
    if p0[k]["label"].startswith("routine:"):
        restarted_routines.add(p0[k]["label"].split(":", 1)[1])

routine_spawns = {}
total_spawns = total_noops = 0
metrics_resets = []
for name in sorted(set(m0) | set(m1)):
    sp0, no0 = m0.get(name, (0, 0))
    sp1, no1 = m1.get(name, (0, 0))
    reset = name in restarted_routines or sp1 < sp0 or no1 < no0
    if reset:
        d_sp, d_no = sp1, no1
        metrics_resets.append(name)
    else:
        d_sp, d_no = sp1 - sp0, no1 - no0
    routine_spawns[name] = (d_sp, d_no, reset)
    total_spawns += d_sp
    total_noops += d_no

rows = []
for k in stable_keys:
    r0, r1 = p0[k], p1[k]
    ds = max(0.0, r1["self_s"] - r0["self_s"]) / awake_s * 100.0
    dc = max(0.0, r1["child_s"] - r0["child_s"]) / awake_s * 100.0
    rows.append((r1["label"], r1["pid"], ds, dc, ds + dc, r1["phys"] / MIB, "ok"))
for k in started:
    r1 = p1[k]
    ds = r1["self_s"] / awake_s * 100.0
    dc = r1["child_s"] / awake_s * 100.0
    rows.append((r1["label"], r1["pid"], ds, dc, ds + dc, r1["phys"] / MIB, "STARTED"))
for k in ended:
    r0 = p0[k]
    rows.append((r0["label"], r0["pid"], None, None, None, None, "ENDED"))

sase_rows = sorted(
    [r for r in rows if r[0] != "tmux"],
    key=lambda r: (r[4] is None, -(r[4] or 0.0), r[0], r[1]),
)
tmux_rows = sorted([r for r in rows if r[0] == "tmux"], key=lambda r: r[1])

live_labels = {p1[k]["label"] for k in p1}
missing = [role for role in EXPECTED_ROLES if role not in live_labels]
wfs = recent_workflows(wall0)
agents_info = []
if a0 or a1:
    agents_info.append(f"pids={sorted(set(a0) | set(a1))}")
if wfs:
    agents_info.append(f"workflows={wfs}")

start_iso = wall0_dt.isoformat(timespec="seconds")
end_iso = wall1_dt.isoformat(timespec="seconds")
tui_open = "tui" in live_labels
agents_str = ", ".join(agents_info) if agents_info else "none"
print(
    f"WINDOW {start_iso} -> {end_iso}  "
    f"AWAKE_S={awake_s:.1f}  WALL_S={wall_s:.1f}  TIMEBASE={tb.numer}/{tb.denom}"
)
print(
    f"SASE_COMMIT={sase_commit()}  TUI_OPEN={tui_open}  "
    f"AGENTS_SEEN={agents_str}  STABLE={not started and not ended}"
)
if wall_s - awake_s > 5.0:
    print(
        f"WARNING: system slept ~{wall_s - awake_s:.1f}s during window (rates use AWAKE_S)"
    )
if started or ended:
    print("WARNING: process lifecycle changed during window:")
    for k in ended:
        print(f"  ENDED   {p0[k]['label']} pid={p0[k]['pid']}")
    for k in started:
        print(f"  STARTED {p1[k]['label']} pid={p1[k]['pid']}")
if missing:
    print("MISSING_ROLES=" + ", ".join(missing))
if metrics_resets:
    print("METRICS_RESET=" + ", ".join(metrics_resets))

hdr = (
    f"{'PROCESS':<28}{'PID':>7}{'SELF%':>8}{'CHILD%':>8}{'TOTAL%':>8}"
    f"{'PHYS_MB':>9}{'SPAWNS/M':>10}{'NO-OP%':>8}  FLAG"
)
print(hdr)


def fmt_row(label, pid, ds, dc, dt, mb, flag):
    sp_col = no_col = "-"
    if label.startswith("routine:"):
        rname = label.split(":", 1)[1]
        if rname in routine_spawns and flag != "ENDED":
            d_sp, d_no, reset = routine_spawns[rname]
            sp_col = f"{d_sp * 60.0 / awake_s:.2f}" + ("*" if reset else "")
            no_col = f"{d_no / d_sp * 100.0:.0f}%" if d_sp else "n/a"
    s_ds = "-" if ds is None else f"{ds:.2f}"
    s_dc = "-" if dc is None else f"{dc:.2f}"
    s_dt = "-" if dt is None else f"{dt:.2f}"
    s_mb = "-" if mb is None else f"{mb:.1f}"
    return (
        f"{label:<28}{pid:>7}{s_ds:>8}{s_dc:>8}{s_dt:>8}"
        f"{s_mb:>9}{sp_col:>10}{no_col:>8}  {flag}"
    )


for row in sase_rows:
    print(fmt_row(*row))

tot_self = sum(r[2] for r in sase_rows if r[2] is not None)
tot_child = sum(r[3] for r in sase_rows if r[3] is not None)
tot_cpu = sum(r[4] for r in sase_rows if r[4] is not None)
tot_mb = sum(r[5] for r in sase_rows if r[5] is not None)
tot_sp_m = total_spawns * 60.0 / awake_s
tot_no_s = f"{total_noops / total_spawns * 100.0:.0f}%" if total_spawns else "n/a"
live_sase = sum(1 for r in sase_rows if r[6] != "ENDED")
tot_label = f"SASE TOTAL ({live_sase} live)"
print("-" * len(hdr))
print(
    f"{tot_label:<28}{'':>7}"
    f"{tot_self:>8.2f}{tot_child:>8.2f}{tot_cpu:>8.2f}{tot_mb:>9.1f}"
    f"{tot_sp_m:>10.2f}{tot_no_s:>8}  ({tot_mb / 1024.0:.2f} GiB)"
)
if tmux_rows:
    for row in tmux_rows:
        print(fmt_row("tmux (outside SASE)", *row[1:]))
else:
    print("tmux (outside SASE)          none")
PY
```

#### MacBook baseline and result (sase-26s.1)

**Before** was captured with the recipe above on **2026-12-28, 16:36:18–17:06:18 EST**
(`1800.1 s` awake, `1800.2 s` wall — no system sleep; `mach_timebase_info = 125/3`).

- **Host:** Apple M1, 8 GiB RAM, macOS 26.5 (build `25F71`), on battery power (37% → 22%
  discharging).
- **Commits:** `sase` `cfed2bef47` (`sase-core` `fdbdf13c`) — post-`sase-26r` (service
  shutdown and restart fixes live) and pre-`sase-26s.1` (before any `sase-26s.1` phase
  deployed to the Mac).
- **Workload:** `sase tui` open and idle (PID `51558`); no agents ran
  (`AGENTS_SEEN=none`).
- **Stability:** `STABLE=True` — all 19 SASE processes (service host, scheduler,
  gateway, Telegram receiver, 14 routines, and TUI) plus the `tmux` server stayed live
  for the full 30-minute window with zero restarts and zero routine errors.
- **Epic target (`sase-26s.1`):** at most **60%** of one core sustained SASE CPU (the
  `< 40%` idle-host budget stays the longer-term goal), at most **25** job starts/min
  across routines, and physical memory footprint compared before vs. after.

**After** was captured with the same recipe on the same Mac on **2026-12-28 23:43:23 to
2026-12-29 00:13:23 EST** (`1800.2 s` awake, `1800.2 s` wall, no system sleep).

- **Commits:** `sase` `721310ed64`, `sase-core` `5fecd1333b`, with every `sase-26s.1`
  code change and Mac setting live. SASE had been restarted 13 minutes earlier.
- **Workload:** `sase tui` open and idle (PID `48138`); no agents ran
  (`AGENTS_SEEN=none`). The Mac was on AC power; the baseline ran on battery.
- **Stability:** `STABLE=True`, the same 19 SASE processes plus `tmux`. One job error:
  `escalation_chop` hit its 40 s timeout once at 23:46:59.
- **Not quite like for like:** the selected agent row was `sase-26y`. Its MEMORY lane
  rechecks the git history of every note that agent read, so the idle TUI kept starting
  `git`. The baseline did not record its selected row.

| Metric                       | Before                                                 | After                                                | Target               | Result                |
| ---------------------------- | ------------------------------------------------------ | ---------------------------------------------------- | -------------------- | --------------------- |
| SASE total CPU (% of 1 core) | **99.39%** (`23.73%` own + `75.66%` children)          | **71.80%** (`23.11%` own + `48.69%` children)        | <= 60%               | missed by 11.8 points |
| SASE job starts/min          | **31.60** (`84%` no-op)                                | **19.66** (`81%` no-op)                              | <= 25                | met                   |
| SASE physical footprint      | **1970.2 MiB** (`1.92 GiB`, 19 live processes)         | **2005.1 MiB** (`1.96 GiB`, 19 live processes)       | compare before/after | +34.9 MiB (+1.8%)     |
| `tmux` CPU (outside SASE)    | **21.52%** (`1.10%` own + `20.42%` children; 12.2 MiB) | **3.69%** (`0.19%` own + `3.50%` children; 12.9 MiB) | —                    | —                     |

SASE's idle CPU fell by 27.6 points, or 28%, but it is still above the 60% target.
`tmux`, which is outside SASE's total, fell by another 17.8 points. Memory did not
improve.

Per-process breakdown (before → after, sorted by descending total CPU before):

| Process                     |             Own % |           Child % |           Total % |       Footprint MiB |        Starts/min |       No-op % |
| --------------------------- | ----------------: | ----------------: | ----------------: | ------------------: | ----------------: | ------------: |
| `routine:waits`             |       0.73 → 0.74 |      18.42 → 6.93 |      19.15 → 7.67 |         64.3 → 66.4 |       7.77 → 6.60 |     65% → 80% |
| `tui`                       |     13.38 → 12.35 |       4.43 → 9.05 |     17.82 → 21.40 |       888.7 → 929.1 |                 — |             — |
| `routine:bob_dispatch`      |       0.19 → 0.24 |     14.52 → 12.20 |     14.71 → 12.44 |         62.9 → 64.8 |              0.87 |    96% → 100% |
| `routine:hooks`             |       1.65 → 1.55 |       8.40 → 2.49 |      10.05 → 4.04 |         65.7 → 68.8 |      14.37 → 4.83 |          100% |
| `routine:checks`            |       0.16 → 0.18 |       7.96 → 5.94 |       8.12 → 6.12 |         62.0 → 61.7 |       1.20 → 0.83 |     50% → 40% |
| `routine:bob_dispatch_lane` |       0.77 → 0.88 |       4.73 → 0.00 |       5.49 → 0.88 |         64.9 → 57.3 |       0.07 → 0.00 |    100% → n/a |
| `routine:sidecar_sync`      |       0.22 → 0.25 |       5.11 → 5.51 |       5.34 → 5.76 |         61.9 → 62.2 |       1.87 → 1.80 |     86% → 74% |
| `routine:comments`          |       0.16 → 0.20 |       3.83 → 0.54 |       3.99 → 0.74 |         61.8 → 61.7 |       0.93 → 0.97 |          100% |
| `service_host`              |       1.77 → 1.72 |       1.24 → 0.00 |       3.00 → 1.72 |         65.3 → 64.1 |                 — |             — |
| `routine:usage`             |       0.18 → 0.15 |       2.02 → 1.36 |       2.20 → 1.52 |         61.7 → 61.3 |       0.97 → 0.20 |      59% → 0% |
| `telegram_receiver`         |       2.05 → 2.07 |              0.00 |       2.05 → 2.07 |                79.4 |                 — |             — |
| `routine:external_mirror`   |       0.14 → 0.18 |       1.58 → 2.10 |       1.73 → 2.27 |         61.8 → 61.4 |              0.67 |          100% |
| `routine:agent_waits`       |       0.75 → 0.85 |       0.80 → 0.77 |       1.54 → 1.62 |         63.9 → 64.1 |       0.70 → 0.73 |          100% |
| `routine:telegram`          |       0.37 → 0.44 |       1.00 → 1.07 |       1.37 → 1.51 |         61.6 → 63.6 |       1.00 → 0.97 |            0% |
| `routine:launch_admission`  |       0.70 → 0.76 |       0.39 → 0.46 |       1.10 → 1.22 |         63.8 → 64.0 |              1.00 |          100% |
| `routine:housekeeping`      |       0.13 → 0.14 |       0.91 → 0.00 |       1.04 → 0.14 |         61.4 → 55.6 |              0.00 |           n/a |
| `routine:publication`       |       0.25 → 0.29 |       0.31 → 0.28 |              0.57 |         61.5 → 61.9 |              0.20 |            0% |
| `scheduler`                 |              0.12 |              0.00 |              0.12 |         46.4 → 46.7 |                 — |             — |
| `gateway`                   |              0.00 |              0.00 |              0.00 |                11.3 |                 — |             — |
| **SASE total (19 live)**    | **23.73 → 23.11** | **75.66 → 48.69** | **99.39 → 71.80** | **1970.2 → 2005.1** | **31.60 → 19.66** | **84% → 81%** |
| `tmux` (outside SASE)       |       1.10 → 0.19 |      20.42 → 3.50 |      21.52 → 3.69 |         12.2 → 12.9 |                 — |             — |

`routine:housekeeping` runs on a 60-minute cadence and started no job inside either
window. In both windows memory splits roughly evenly between `tui` and the 14 routine
processes (`879.2` → `874.8 MiB` combined), with the other four service processes using
about `202 MiB`.

**Largest remaining costs:**

- **`tui` (21.40%)** is now the largest. Its own CPU fell slightly, but its children
  doubled from 4.43% to 9.05%, which fits the MEMORY lane's `git` calls. Removing all of
  the TUI's child CPU would still leave SASE at 62.8%, so this alone does not reach the
  target.
- **`routine:bob_dispatch` (12.44%)** is almost all `dispatch_tick`, which starts about
  once a minute, runs for about 7 s, and found nothing to do every time.
- **`routine:waits` (7.67%)** makes a third of all job starts, and 80% of them do
  nothing.
- **`routine:checks` (6.12%)** runs `bead_task_triage`, its slowest job, at about 17 s a
  run on average.
- **`routine:sidecar_sync` (5.76%)** did not improve; 74% of its runs do nothing.

## Service-host CPU diet (tailnet-1e.6)

Epic `tailnet-1e.6.1` cut athena's `sase.service` from 1.85 cores and about 46 job
spawns a minute to 0.75 cores and 26 job spawns a minute under agent load. It also keeps
the account to one service host. The targets under typical load are at most 0.8 cores
and 30 job spawns a minute, averaged over 30 minutes. On a quiet host, the
[Idle-host CPU diet](#idle-host-cpu-diet) budgets still apply.

| Phase                                 | Commit                           | Change                                                                                                                                                               |
| ------------------------------------- | -------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| host-guard (`tailnet-1e.6.1.1`)       | `436e18d9c4`                     | One service host per account. Agents no longer start hosts. `sase service status` lists stray hosts.                                                                 |
| claim-scans (`tailnet-1e.6.1.2`)      | `d1c93c6bea`                     | `bead_claim_checks` and `agent_auto_restart` read bounded index slices instead of full history.                                                                      |
| wait-pulse (`tailnet-1e.6.1.3`)       | `eaf1738783`                     | `wait_checks` lists waiting runs from the artifact index. The finalizer pulse is quieter.                                                                            |
| spawn-floor (`tailnet-1e.6.1.4`)      | `ff0baf13e9`, chezmoi `5ac3c1ef` | Cheaper `stale_running_cleanup` and `suffix_transforms`. Patch-glob jobs ignore RUNNING-claim churn. Athena's `tg_outbound` gets an fs trigger with a 60 s backstop. |
| routine-tick (`tailnet-1e.6.1.5`)     | `811576c390`                     | Cheaper routine ticks and an honest rolling `spawns/min`.                                                                                                            |
| restart-burst (`tailnet-1e.6.1.6`)    | `338543bd4b`                     | Long-interval routines keep their cadence across restarts. `max_concurrent_jobs` caps each tick (default 4).                                                         |
| hourly-artifacts (`tailnet-1e.6.1.7`) | `48e97d5bd8`                     | `artifact_link_backfill` skips unchanged passes. `artifact_retention` runs its full pass at most every 6 hours.                                                      |

### Before and after

The baseline is the planner's 180 s sample on 2026-11-21 at 14:33 EST. The after column
is a 30-minute sample on 2026-11-22, 08:16–08:46 EST, on sase `5054d44c67` with all
seven phases and the `tg_outbound` trigger live. Load average was 9.5 at the start and
15.7 at the end. The service host PID stayed the same, and nothing restarted during the
window.

| Job                                    | Cores before | Cores after | Runs/min before | Runs/min after | CPU/run before | CPU/run after |
| -------------------------------------- | ------------ | ----------- | --------------- | -------------- | -------------- | ------------- |
| `bead_claim_checks`                    | 0.36         | 0.029       | 1.3             | 0.87           | 16.3 s         | 2.0 s         |
| `stale_running_cleanup`                | 0.24         | 0.127       | 6.7             | 10.3           | 2.1 s          | 0.74 s        |
| `suffix_transforms`                    | 0.13         | 0.002       | 3               | 0.47           | 2.7 s          | 0.28 s        |
| `tg_outbound`                          | 0.11         | 0.015       | 9.3             | 1.17           | 0.74 s         | 0.77 s        |
| `agent_auto_restart`                   | 0.10         | 0.027       | ~0.7            | 0.93           | 8.9 s          | 1.75 s        |
| `wait_checks`                          | 0.10         | 0.055       | 1.7             | 1.13           | 3.5 s          | 2.9 s         |
| `comment_checks`                       | ~0.05        | 0.045       | —               | 0.90           | —              | 3.0 s         |
| `sidecar_auto_sync`                    | ~0.05        | 0.048       | —               | 1.73           | —              | 1.7 s         |
| Host, scheduler, and routine processes | 0.11         | ~0.05       | —               | —              | —              | —             |
| **Total cores**                        | **1.85**     | **0.75**    |                 |                |                |               |
| **SASE job spawns/min**                | **~46**      | **25.8**    |                 |                |                |               |

The after total comes from the cgroup's `cpu.stat` (`usage_usec`). Per-process sampling
accounted for 0.63 of the 0.75 cores. It misses processes that start and exit between
two 0.1 s polls, and CPU that a job's exited children hand back to it. All process
starts, including git (37.7/min) and ssh (16.7/min) children of jobs, ran at 92.8 a
minute. The job-spawn target counts only `sase_job_*` processes.

`stale_running_cleanup` ran more often after the change (10.3 a minute against 6.7)
because cheap hooks ticks let it reach the floor of about 12 a minute that its `always`
trigger had then. It was still the largest single cost; the
[Idle-host CPU diet](#idle-host-cpu-diet) section explains its remaining 0.25 s index
decode.

Hourly housekeeping wall time is the median of the 10 runs from 2026-11-21 22:08 to
2026-11-22 07:15 EST, against the baseline median of 10:

| Job                      | Before | After                      |
| ------------------------ | ------ | -------------------------- |
| `artifact_link_backfill` | 235 s  | 101 s (max 195 s)          |
| `artifact_run_prune`     | 46 s   | 42 s                       |
| `artifact_retention`     | 20 s   | 0.2 s (`stamp_fresh` skip) |
| `gate_turn_reclaim`      | 16 s   | 14 s                       |
| `state_retention`        | 9.5 s  | 8 s                        |

After a scheduler restart at 08:13:58 EST, `housekeeping` and `external_mirror` waited
for their recorded cadence instead of re-running every job. `housekeeping` next ran at
08:15:48, one hour after its previous tick.

An earlier 30-minute sample, on 2026-11-21 at 23:22 EST, ran on sase `a52054ed45`. That
commit lacked wait-pulse and restart-burst, and the chezmoi `tg_outbound` trigger was
not yet applied. It measured 0.74 sampled cores and 35 job spawns a minute, led by
`wait_checks` (0.17 cores) and `tg_outbound` (10.2 runs a minute). Check which commits
the primary checkout actually contains before you attribute a result to a phase.

### Attribution recipe

Run this on the service host. It polls `sase.service`'s `cgroup.procs` every 0.1 s,
reads utime and stime from `/proc/<pid>/stat`, and groups CPU and process starts by job
name. It prints the cgroup total, the sampled total, process starts and job spawns a
minute, and one row per group. `SAMPLE_SECONDS` defaults to 1800.

```bash
SAMPLE_SECONDS=1800 python3 - <<'PY'
import collections, os, pathlib, re, subprocess, time

DURATION = float(os.environ.get("SAMPLE_SECONDS", "1800"))
INTERVAL = 0.1
HZ = os.sysconf("SC_CLK_TCK")
NON_JOB = re.compile(r"^(routine:|other:|service_host$|scheduler$|gateway$|git$|ssh$)")


def unit(prop):
    return subprocess.check_output(
        ["systemctl", "--user", "show", "sase.service", "-p", prop, "--value"], text=True
    ).strip()


CG = pathlib.Path("/sys/fs/cgroup") / unit("ControlGroup").lstrip("/")


def cgroup_usec():
    for line in (CG / "cpu.stat").read_text().splitlines():
        if line.startswith("usage_usec "):
            return int(line.split()[1])
    raise RuntimeError("no usage_usec")


def name_of(comm, cmd):
    for pattern, prefix in ((r"\bsase_job_(\w+)", ""), (r"\bsase axe routine run (\w+)", "routine:")):
        m = re.search(pattern, cmd)
        if m:
            return prefix + m.group(1)
    for needle, label in (("sase service run", "service_host"), ("sase scheduler run", "scheduler"), ("sase_gateway", "gateway")):
        if needle in cmd:
            return label
    return comm if comm in ("git", "ssh") else "other:" + comm


def sample():
    seen = {}
    for pid in (CG / "cgroup.procs").read_text().split():
        try:
            stat = pathlib.Path(f"/proc/{pid}/stat").read_text()
            rp = stat.rfind(")")
            comm, fields = stat[stat.find("(") + 1 : rp], stat[rp + 2 :].split()
            cmd = pathlib.Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
            # fields[11]/[12] = utime/stime, fields[19] = starttime (stat fields 14, 15, 22)
            seen[(pid, fields[19])] = (name_of(comm, cmd), (int(fields[11]) + int(fields[12])) / HZ)
        except (FileNotFoundError, ProcessLookupError, PermissionError, ValueError):
            pass
    return seen


main0, usec0, load0 = unit("MainPID"), cgroup_usec(), os.getloadavg()
active = {k: [n, c, 0.0] for k, (n, c) in sample().items()}  # baseline: only count deltas
spawns, cpu = collections.Counter(), collections.Counter()
t0 = time.monotonic()
while (now := time.monotonic()) < t0 + DURATION:
    time.sleep(min(INTERVAL, t0 + DURATION - now))
    current = sample()
    for key, (name, c) in current.items():
        if key not in active:  # started inside the window: all its CPU so far counts
            spawns[name] += 1
            active[key] = [name, c, c]
        else:
            row = active[key]
            row[2] += max(0.0, c - row[1])
            row[1] = c
    for key in set(active) - set(current):
        name, _, used = active.pop(key)
        cpu[name] += used
for name, _, used in active.values():
    cpu[name] += used
elapsed = time.monotonic() - t0
usec1, main1 = cgroup_usec(), unit("MainPID")
job_spawns = sum(v for k, v in spawns.items() if not NON_JOB.match(k))
print(f"SECONDS={elapsed:.0f} INTERVAL={INTERVAL} LOADAVG_START={load0[0]:.2f} LOADAVG_END={os.getloadavg()[0]:.2f}")
print(f"MAINPID {main0} -> {main1} STABLE={main0 == main1}")
print(f"CGROUP_CORES={(usec1 - usec0) / 1e6 / elapsed:.4f} SAMPLED_CORES={sum(cpu.values()) / elapsed:.4f}")
print(f"PROCESS_STARTS_PER_MIN={sum(spawns.values()) * 60 / elapsed:.2f} JOB_SPAWNS_PER_MIN={job_spawns * 60 / elapsed:.2f}")
print(f"{'GROUP':<28}{'CORES':>8}{'STARTS/MIN':>12}{'CPU_S/RUN':>11}")
for name in sorted(set(cpu) | set(spawns), key=lambda n: -cpu[n]):
    if cpu[name] / elapsed >= 0.001 or spawns[name] * 60 / elapsed >= 0.5:
        per = cpu[name] / spawns[name] if spawns[name] else 0.0
        print(f"{name:<28}{cpu[name] / elapsed:>8.4f}{spawns[name] * 60 / elapsed:>12.2f}{per:>11.3f}")
PY
```

Then confirm the rate metric and that exactly one host runs:

```bash
sase axe routine status                                    # spawns/min is a rolling window
systemctl --user list-units 'sase-service-*' --no-legend   # expect no rows
sase service status                                        # one host, no stray-host rows
pgrep -af 'sase service run'                               # expect one process
```

Jobs pick up landed code on their next spawn. Routine processes pick up code and
`sase_<host>.yml` changes only when the scheduler restarts (`sase axe restart`, which
`sase update` also does). The service host itself needs a `sase.service` restart.

Lazy package imports can expose a latent import cycle that eager imports used to hide.
spawn-floor's lazy `sase.monitor` and `sase.procs` packages broke the hourly
`disk_pressure` job this way: `sase.core.agent_launch_claims` and `sase.running_field`
import each other, and the job imported the claims module first.
`tests/test_agent_launch_claims_import_order.py` now imports each entry point first in a
fresh interpreter. Do the same for any job script whose import closure you trim.

### Left for rollout-verify (tailnet-1e.9)

- `sase.service` restarted on its own at 07:50:44 EST on 2026-11-22, onto `5054d44c67`,
  so the host already runs host-guard. rollout-verify still owns its planned restart,
  the post-restart one-host check, the TUI restart, and its own 30-minute re-measure.
- No sase-core reinstall: none of the seven commits moves the sase-core pin.
- Only `~/.config/sase/sase_athena.yml` was applied from chezmoi `5ac3c1ef`, and the
  scheduler was restarted at 08:13:58 EST to load it. The next
  `chezmoi update -a --force` also runs the daily Neovim build.
- An inbound Telegram acknowledgement has not been exercised since the `tg_outbound`
  trigger went live. It rewrites `notifications.jsonl`, so the trigger should fire on
  it; confirm on the next real acknowledgement.

## Suite test-cost gate

The repository-wide pytest cost harness is separate from sase's TUI trace spans. Use it
when a change may affect the whole test suite's cost model rather than one TUI
interaction:

```bash
just test-cost
```

The lane runs the default fast suite, records per-file wall/CPU time, collection time,
the worker RSS curve, and attributed hot causes (now with a per-cause CPU-seconds
breakdown alongside wall seconds and count), then prints `tools/test_cost_report`.
Recordings live under `${SASE_HOME:-~/.sase}/test-selection/<project>/timings/cost/`;
set `SASE_TEST_COST_DIR` to redirect them. `tools/check_test_cost_budgets` compares the
newest recording with `tests/perf/baselines/test_cost_budgets.json`, and
`just check-full` plus CI Telemetry's `test-cost` job enforce that comparison.

### Severity model: hard vs. advisory

A single host regularly runs several agents' test suites at once, and Python's
`time.perf_counter()` wall-clock durations stretch under CPU contention that has nothing
to do with the suite's own cost -- a `causes.ace_page_enter` wall time can rise 17%
between a quiet host and a busy one for the exact same test run (same invocation count).
CPU seconds, invocation counts, and RSS do not move with contention, so the gate is
split by metric family instead of failing everything uniformly:

| family | metrics                                                                                    | default  | tolerance    |
| ------ | ------------------------------------------------------------------------------------------ | -------- | ------------ |
| wall   | `causes.<name>` (`limit`), `total_file_wall_seconds`, `idle_seconds`, `collection_seconds` | advisory | `ci`/`local` |
| cpu    | `causes.<name>.cpu` (`cpu_limit`), `total_file_cpu_seconds`, `collection_cpu_seconds`      | hard     | `cpu`        |
| count  | `causes.<name>.count` (`count_limit`)                                                      | hard     | none         |
| memory | `peak_worker_rss_kib`, `median_worker_rss_kib`, `post_collection_worker_rss_kib`           | hard     | `ci`/`local` |

**Advisory** failures are printed with full detail but never fail the gate and are
excluded from the exit code -- they are the "the host was probably busy" bucket.
**Hard** failures fail the gate; they are the contention-stable metrics, so an overage
there is a real signal. Any budget entry can override its dimension's family default
with an explicit `enforce` (for the wall `limit`), `cpu_enforce` (for `cpu_limit`), or
`count_enforce` (for `count_limit`) key set to `"hard"` or `"advisory"`. `--suggest`
always writes these explicitly so the committed file never silently depends on the
implicit default.

Count budgets are compared **without** the `cpu`/`ci`/`local` tolerance: a `count_limit`
already carries ~25% headroom over the worst observed invocation count
(`round_up_nice(max_observed_count * 1.25)`), because counts are near-deterministic --
the headroom belongs in the limit itself, not in a runtime tolerance. That policy trips
on a refactor that doubles a call site but tolerates a handful of newly added tests.

CPU attribution note: `CostRecorder.measure()` times `time.process_time()`, which is
process-wide, so CPU burned by other coroutines on the same event loop during an awaited
span is attributed to that span. This matches how wall time already behaves, and within
one xdist worker tests run sequentially, so the attribution stays meaningful.
Sleep-dominated causes such as `pilot_pause_delay` report near-zero CPU seconds -- that
is correct, and is exactly why the count dimension matters for them.

Run the gate with `--strict` to make advisories fatal too, for deliberate investigation
on a quiet host:

```bash
tools/check_test_cost_budgets --strict
```

`just test-cost` runs the fast suite and then `tools/check_test_cost_budgets`
(non-strict, so a wall-only advisory no longer breaks the lane). Inside
`just check-full`, `tools/run_silent` discards a wrapped command's captured output on
success, which would otherwise hide a printed advisory; `check-full` follows the wrapped
`just test-cost` line with an unwrapped
`tools/check_test_cost_budgets --report-advisories`, which re-reads the recording
`test-cost` just wrote and always exits `0`, so advisories still reach the operator.

Budget entries are either per-worker or suite-wide totals, and mixing the two up
silently defeats the gate:

- `collection_seconds` and `collection_cpu_seconds` are **per-worker** limits: every
  xdist worker collects the whole suite, so `build_cost_record()` sums the metric across
  workers before a budget entry marked `"per_worker": true` divides it back down by the
  record's worker count (falling back to the number of worker payloads that reported
  collection time, then to 1) before comparing against the limit.
- Every other summary entry (`total_file_wall_seconds`, `total_file_cpu_seconds`,
  `idle_seconds`, `peak_worker_rss_kib`, `median_worker_rss_kib`, and
  `post_collection_worker_rss_kib`) and every `causes.*` entry is a **suite-wide**
  metric, not normalized by worker count.
- Each worker records `start`, `post_collection`, `median`, and `peak` RSS summaries.
  The suite-level `worker_rss_curve_kib` takes the maximum worker value for `start`,
  `post_collection`, and `peak`; its `median` is the median of every positive worker
  summary value across those four fields, and its `sample_count` is the sum of worker
  sample counts. It is an aggregate summary, not one process's time series.
- `peak_worker_rss_kib`, `median_worker_rss_kib`, and `post_collection_worker_rss_kib`
  are flat aliases for the corresponding suite-level curve fields. The report and budget
  suggestion tools do not divide these RSS values by worker count.

Read failures by bucket:

- `total_file_wall_seconds` and `idle_seconds` point to broad suite cost or waiting, but
  are advisory-only -- pair them with `total_file_cpu_seconds` (hard) to tell contention
  from a real regression.
- `collection_seconds`, `collection_cpu_seconds`, and post-collection RSS point to
  import-time state. Median and peak RSS summarize later retained or run-time growth,
  but the suite median is over worker summary fields rather than raw time-series
  samples.
- Cause entries such as `textual_app_run_test_enter`, `ace_page_enter`, `parser_create`,
  `yaml_load`, and `subprocess_run` point to the hot pattern to audit; each reports up
  to three failures (`causes.<name>` wall/advisory, `causes.<name>.cpu` hard,
  `causes.<name>.count` hard).

For focused diagnosis, rerun the cost lane on a path or node and print more rows:

```bash
just test-cost -- tests/ace/tui/widgets/test_vim_normal_key_containment.py
tools/test_cost_report --top 20
```

The committed budgets intentionally have tolerance for host noise. Raise a limit with
this workflow, not a hand-picked number, and do not raise one to hide a one-off
regression:

```bash
just test-cost
tools/check_test_cost_budgets --suggest
```

`--suggest` reads the newest retained recordings (`--history N` to limit the sample),
derives each wall/cpu limit as `ceil(worst recorded value / (1 + tolerance))` (using the
`local`/`ci` tolerance for wall metrics and the `cpu` tolerance for CPU metrics) and
each `count_limit` as `ceil(max observed count * 1.25)` with no tolerance, rounds each
up to a round number, and prints a budget JSON -- with
`enforce`/`cpu_enforce`/`count_enforce` written explicitly on every entry -- along with
the `notes` provenance line (sample size, host, UTC date range, worker-count range,
node-count range, and per-metric min/median/max) to paste alongside the new limits.

`tools/check_test_cost_budgets --ci` defaults to
`os.environ.get("GITHUB_ACTIONS") == "true"`, not a bare `CI` variable: an agent runtime
that exports `CI=true` locally must not silently switch a local run onto the wider CI
tolerance. GitHub Actions always sets `GITHUB_ACTIONS`; nothing else does. Pass `--ci`
explicitly to force the CI tolerance on a non-GitHub-Actions host.

## Trace recorder

`SASE_TUI_TRACE=1` enables `tui_trace(...)` context managers spread across the Patch,
agents, and AXE hot paths. Each entered span emits one JSONL line to:

```text
~/.sase/perf/tui_trace.jsonl
```

Override the destination with `SASE_TUI_TRACE_PATH=/tmp/foo.jsonl`. When the env flag is
unset the context managers are near-zero-cost no-ops.

Each record contains at least:

```text
ts            unix epoch seconds
span          dotted span name (e.g. "agents.refresh_panel_widgets")
duration_ms   wall time inside the span
current_tab   "artifacts" | "agents" | "services" | null
```

…plus any per-call counters (`count`, `agents`, `panels`, `output_bytes`, …) and any
global context fields seeded via `sase.ace.tui.util.trace.set_trace_context(...)` (the
app pushes `current_tab` and `current_idx` automatically).

Point-in-time records emitted by `trace_event(...)` contain `event` instead of
`span`/`duration_ms`. They are used for selection and highlight watcher transitions
where there is no timed block to measure, and for the prompt-submit pipeline:
`launch.accepted` fires in the handler that unmounts the prompt composer, and
`launch.submitted` fires when the durable `sase run` proc takes over, carrying
`accept_to_submit_ms` and the pending-launch `stages` it waited in. Pair them by
`launch_id`
(`jq -c 'select(.event|startswith("launch."))' ~/.sase/perf/tui_trace.jsonl`) to measure
how long a submit stayed pending after the composer disappeared.

Timed spans for the main Patch, agents, and AXE hot paths (by file, relative to
`src/sase/ace/tui/`; run `rg 'tui_trace\(' src/sase` for the complete set, which also
covers loader stages and pager opens):

- `actions/patch/_display.py` — `patch.refresh_display`, `patch.refresh_debounced`,
  `patch.refresh_detail_only`
- `actions/patch/_loading.py` — `patch.filter`
- `actions/agents/_display.py` — `agents.refresh_display`,
  `agents.refresh_display_incremental`, `agents.refresh_debounced`
- `actions/agents/_display_panel_widgets.py` — `agents.refresh_panel_widgets`
- `actions/agents/_display_panel_layout.py` — `agents.refresh_panel_highlights`,
  `agents.refresh_focused_panel`
- `actions/agents/_loading_helpers.py` — `agents.load_from_disk`
- `actions/agents/_loading_live_hints.py` — `agents.live_hint_refresh`
- `actions/agents/_display_detail_render.py` — `agents.view_hints_refresh`
- `actions/hints/_files.py` — `agents.view_files`, `agents.view_agent_files`,
  `agents.view_hint_bar_mount`
- `actions/agents/_panel_artifact_open.py` — `artifact_viewer.open.select`,
  `artifact_viewer.open.materialize`, `artifact_viewer.open.split`,
  `artifact_viewer.open.decorate`
- `graphics/_viewer_trace.py` — child spans `artifact_viewer.child_ready`,
  `.first_visual`, `.storyboard_ready`, `.key_to_frame` (inspect view), plus
  `.motion_start` when motion-handoff lands
- `widgets/prompt_panel/_agent_display_hints.py` —
  `widget.prompt_panel.update_display_with_hints`
- `widgets/patch_list.py` — `widget.patch_list.update_list`,
  `widget.patch_list.update_highlight`, `widget.patch_list.patch_patch_row`
- `widgets/patch_detail.py` — `widget.patch_detail.update_display`
- `widgets/agent_list.py` — `widget.agent_list.update_list`,
  `widget.agent_list.update_highlight`, `widget.agent_list.patch_agent_row`,
  `widget.agent_list.try_remove_rows`
- `widgets/agent_detail.py` — `widget.agent_detail.update_display`,
  `widget.agent_detail.update_display_immediate`
- `widgets/artifacts/relation_panel.py` — `widget.relation_panel.update_relations`
- `widgets/prompt_panel/_agent_display.py` — `widget.prompt_panel.update_display`,
  `widget.prompt_panel.update_header_only`, `widget.prompt_panel.update_tribe_display`,
  `widget.prompt_panel.refresh_slow_tool_metadata_from_cache`
- `widgets/prompt_panel/_agent_display_header_summary.py` —
  `widget.prompt_panel.build_detail_header_summary` and one child span per resolver (see
  "SASE CONTEXT enrichment" below)
- `widgets/file_panel/_panel.py` — `widget.file_panel.update_display`
- `widgets/llm_calls_panel.py` — `widget.llm_calls_panel.update_display`
- `widgets/axe_dashboard.py` — `widget.axe_dashboard.update_display`,
  `widget.axe_dashboard.update_lumberjack_overview` (routine overview),
  `widget.axe_dashboard.update_chop_run_display` (job detail)

Spans nest cleanly: a single keypress that fires `agents.refresh_debounced` will record
one outer span plus inner `widget.agent_list.update_highlight` and
`agents.refresh_panel_highlights` spans.

Three agents-tab spans carry counters meant for soak assertions on tribe-panel
stability:

- `agents.finalize_query_filter` reports `agents_in` (the filter's input roster) and
  `agents_out` (its output). The old single `agents` counter was the input, which is
  easy to misread as the published roster size.
- `agents.apply_loaded_agents_prepared` reports `finalize_plan` as `applied`,
  `discarded`, or `absent`. A discard also carries `finalize_plan_discard_reason`
  (`stale_token` or `roster_fingerprint`). A soak that never sees `applied` proves
  nothing about the off-thread finalize path: every apply fell back to the inline one.
- `agents.refresh_panel_widgets` reports `panel_widget_ids`, the tribe-stable widget ids
  in mount order, so a tribe panel's continuous presence is assertable from the trace.

### Agents-tab paint frames (`agents.paint_frame`)

Counters such as the ones above pass on an idle tab, so they cannot show what a panel
_looks like_ while a node joins it. With `SASE_TUI_TRACE=1` every completed Agents
display refresh (and every out-of-band change of the agent-list column width) also emits
one `agents.paint_frame` event: `kind` (`full_rebuild`, `incremental`, `highlight`,
`container_width`), the refresh's `source` / `display_cost` / `fallback_reason`, the
app's `app_grouping_mode`, the `selected_identity`, `#agent-list-container`'s negotiated
`container_width` (its `styles.width`) beside the laid-out `container_layout_width`, and
a `panels` list. Each panel entry carries `widget_id`, `object_id` (the widget's Python
`id()`, so a remount is visible), `option_count`, `collapsed`, `collapse_intent`,
`grouping_mode`, `requested_width`, `height`, `highlighted`, `highlighted_identity`,
`scroll_y` and `viewport_height`. `seq` orders the frames.

```bash
# One row per frame: what changed on screen between consecutive refreshes.
jq -c 'select(.event == "agents.paint_frame")
       | {seq, kind, source, display_cost, fallback_reason, container_width,
          panels: [.panels[] | [.widget_id, .option_count, .requested_width, .height]]}' \
   ~/.sase/perf/tui_trace.jsonl
```

A node joining `@epic` should produce exactly one frame whose `panels` or
`container_width` differ from the previous one. A `full_rebuild` frame carrying
`fallback_reason: stale_grouping_mode`, or a `container_width` frame right after a
refresh frame that already widened a panel's `requested_width`, is the flicker itself.
`tests/ace/tui/test_epic_panel_arrival_frames.py` asserts these invariants
deterministically; the paint log lives in `actions/agents/_paint_log.py`.

The arrival's `display_cost` says which path painted it. An ordinary node (no clan,
session or workflow relation, no wider than the panel's existing rows, no new banner)
records `display_row_insert`: the row is inserted in place and no `update_list` runs. A
node that cannot be inserted still rebuilds only its own panel, recording
`display_panel_rebuild` after a `display_row_insert` record whose `fallback_reason`
names the gate that declined it (`width_growth`, `status_membership_change`,
`workflow_tree_change`, `panel_membership_change`). A STARTING agent is not rendered, so
the apply that first shows it is the arrival, not a status-bucket move. Tally the paths
over a soak:

```bash
jq -r 'select(.event == "agents.paint_frame" and .kind != "settled")
       | [.display_cost, .fallback_reason] | @tsv' ~/.sase/perf/tui_trace.jsonl \
   | sort | uniq -c | sort -rn
```

A soak that never creates a node shows no `display_row_insert` at all; that proves
nothing about arrivals.

Rebuild scope is decided per panel. When a roster change concerns only some panels (a
duplicated identity, a `BY_STATUS` bucket change, or a change to a panel's workflow
tree), the apply rebuilds those panels and patches the rest: `display_panel_rebuild` on
an `incremental` frame, never `display_full_rebuild`. Each panel it names is one
`agents.refresh_work` event with `stage: display_fallback`, the `fallback_reason`
(`panel_membership_change`, `status_membership_change`, `workflow_tree_change` or
`group_fold_change`), and `panel`, that panel's widget id. A `group_fold_change` rebuild
means only a grouping-banner fold changed: the roster is identical, but the panel's rows
were built under different fold state. Tally which panels a soak rebuilt, and why:

```bash
jq -r 'select(.event == "agents.refresh_work" and .stage == "display_fallback"
              and .panel != null)
       | [.panel, .fallback_reason] | @tsv' ~/.sase/perf/tui_trace.jsonl \
   | sort | uniq -c | sort -rn
```

A `display_full_rebuild` therefore means the whole tab was rebuilt: a changed search
query, an unsupported or stale grouping mode, or a fast path that refused the apply.

To look at the same arrival by eye, capture the `@epic` panel before and after a node
joins it with a live `sase screenshot`. This is a human check and stays out of the
golden lane (live captures carry real timestamps and host state):

```bash
# Before: capture a fresh TUI on the Agents tab and keep its tmux window.
sase screenshot --keep -o /tmp/epic_before.png -w "@epic" -- -t agents
# Copy the printed sase_tmux_target=..., launch a cheap agent that lands in the epic
# tribe (a prompt tagged `#tribe:epic`), wait for its row to appear, then:
sase screenshot --window <sase_tmux_target> -o /tmp/epic_after.png
```

The tmux-launched TUI that `sase screenshot` starts gets `SASE_TUI_TRACE=1` injected
automatically, so its frame events land in `~/.sase/perf/tui_trace.jsonl` to compare.

Compare the two PNGs for the panel border, scroll position, highlighted row and column
width, and confirm the same arrival in the `agents.paint_frame` events above. Do not
copy either PNG under `tests/ace/tui/visual/snapshots/png/`; goldens are maintained only
by `just fix-tui-screenshots`.

sase's TUI deliberately keeps live-workspace pencil hints off the startup-critical
agents loader. The first load classifies only cheap persisted `diff_path` badges. After
that agents list has applied, `agents.live_hint_refresh` runs VCS probes for active,
non-terminal rows that do not yet have a persisted diff and patches changed rows in
place. During startup investigations, treat `agents.load_from_disk` and
`agents.live_hint_refresh` as separate costs: the former controls time to first
interactive Agents-tab paint, while the latter explains deferred pencil-badge updates.

### Reading a view-hints capture

Pressing `v` on the Agents tab nests four spans, outermost first:

```text
agents.view_files                              whole v keypath (both tabs)
└─ agents.view_agent_files                     Agents-tab branch only
   ├─ widget.prompt_panel.update_display_with_hints    the annotated render
   └─ agents.view_hint_bar_mount               mounting the HintInputBar
```

`agents.view_files` is the keypress → hint-bar-mounted interval: today the bar is
mounted last, so this span is effectively the render cost plus the mount cost.
Subtracting `agents.view_hint_bar_mount` from it gives the part of the wait the user
pays for work that is not the bar appearing.

`agents.view_hints_refresh` is the same annotated render fired again from an Agents-tab
detail repaint or from the detail-header enrichment message, rather than from a
keypress. Seeing it repeatedly with hint mode active is the signal that the document is
being rebuilt on refresh.

Useful counters:

```text
agents.view_files          tab
agents.view_agent_files    agent_session_container, hints, commit_views,
                           header_enrichment_pending, outcome
                           (mounted | refocused | empty | no_agent |
                            detached_container)
agents.view_hints_refresh  agent_session_container, hints, commit_views
update_display_with_hints  agent_session_container, hints, commit_views,
                           tool_call_reports, annotated_chars,
                           header_summary (warm | cold)
```

`annotated_chars` counts every character handed to the hint scanner, summed across
fragments and session members, so it is the size term to divide a duration by.
`header_summary` says whether the render had a warm detail-header summary: a `cold`
render omits the SASE CONTEXT hints entirely and will be rebuilt when the enrichment
worker lands.

Slice one press out of a capture with:

```bash
jq -c 'select(.span | startswith("agents.view_") or . == "widget.prompt_panel.update_display_with_hints")
       | {span, duration_ms, hints, annotated_chars, header_summary, agent_session_container, outcome}' \
   ~/.sase/perf/tui_trace.jsonl | tail -20
```

Trace events currently wired include:

- `selection.current_idx.set`
- `widget.patch_list.watch_highlighted` and `.suppressed`
- `widget.agent_list.watch_highlighted` and `.suppressed`
- `widget.bgcmd_list.watch_highlighted` and `.suppressed`

### SASE CONTEXT enrichment (detail-header summary)

`build_detail_header_summary` (`widgets/prompt_panel/_agent_display_header_summary.py`)
is the worker that resolves the `PLAN`, `BEAD`, `ARTIFACTS`, `MEMORY`, `SKILLS`, and
`WORKSPACES` lanes of the SASE CONTEXT section (bead `sase-l6.1`,
`plans/202608/sase_context_incremental.md`). It emits one parent span,
`widget.prompt_panel.build_detail_header_summary`, plus one child span per resolver, all
sharing that dotted prefix:

```text
widget.prompt_panel.build_detail_header_summary                 (parent)
  .macros_used
  .bead_display
  .plan_enrichment
  .slow_tool_sources
  .agent_page_url
  .linked_delta_groups
  .artifact_file_paths        the one resolver with no cache — usually the
                               most expensive lane before phase `stores` lands
  .artifact_reads
  .memory_reads
  .skill_uses
  .opened_workspaces
  .delta_entries
  .wait_bead_statuses
```

The parent span carries `agent` (the agent's `cl_name`) and `cache_state` (`"cold"` on
the first time this process has resolved that agent identity, `"warm"` after). This
marker is process-local and best-effort — it tracks whether _this worker_ has touched
the identity before, independent of and coarser than each resolver's own on-disk cache —
so it exists to make a raw capture readable without cross-referencing every resolver's
cache state.

Since phase `stream` (bead `sase-l6.4`), one selection's enrichment worker resolves its
requested lanes cheapest-first across `LANE_RESOLUTION_BATCHES`
(`_agent_display_header_summary.py`) and merges/publishes each batch as it lands, so a
single selection now emits **up to three**
`widget.prompt_panel.build_detail_header_summary` parent spans back to back — one per
non-empty batch — instead of one. All three share the same `agent`; only the first
carries `cache_state: "cold"` for a never-before-seen identity; the batches after it
reuse the same process-local seen-set and read `"warm"`. Group by `agent` and read the
spans in capture order to see which lane group landed first (typically the
free/cached-lookup batch) versus last (typically the store-backed
`ARTIFACTS`/`MEMORY`/`SKILLS` batch, before phase `stores`'s caches are warm).

Slice one selection's enrichment out of a capture with:

```bash
jq -c 'select(.span | startswith("widget.prompt_panel.build_detail_header_summary"))
       | {span, duration_ms, agent, cache_state}' \
   ~/.sase/perf/tui_trace.jsonl | tail -20
```

Reproduce the baseline table (per-resolver cold/warm cost, plus where
`artifact_file_paths` spends its time inside `list_artifact_files`) with the committed
benchmark, which drives the exact same spans read above rather than re-timing the
resolvers by hand:

```bash
pytest -s -m slow tests/perf/bench_detail_header_summary.py

python -m tests.perf.bench_detail_header_summary --include-home \
    --count 20 --output ~/.sase/perf/detail_header_summary_baseline.json
```

`--include-home` is required to measure real `~/.sase` agents; without it the script
only exercises a tiny hermetic in-memory fixture, so it stays safe to run in CI.
`--count` controls how many non-clan agents from
`load_tiered_agents(full_history=False)` are sampled.

## Heap sampler

`SASE_TUI_HEAP=1` enables an opt-in `tracemalloc` sampler for long-lived sase's TUI
sessions. Tracing starts when `AceApp` initializes, while each snapshot is scheduled
from the TUI timer into a pump-free task and written from a worker thread. For
collector-side attribution of cyclic garbage (which types the idle collection actually
reclaimed, and which tracked types survived), use `SASE_TUI_GC_CENSUS=1` instead; that
path writes `tui_gc_census` rows into `tui_stalls.jsonl` and lengthens the pause. The
surviving-types half of the row needs Python 3.14+. On 3.12 and 3.13 it is skipped, and
the row records `survivor_census: "skipped_unsafe_python"`, because `gc.get_objects()`
on those versions can crash worker threads that are building tuples. Samples append one
compact JSONL record to:

```text
~/.sase/perf/tui_heap.jsonl
```

Override the destination with `SASE_TUI_HEAP_PATH=/tmp/tui_heap.jsonl`. The default
interval is 300 seconds; override it with `SASE_TUI_HEAP_INTERVAL_SECONDS`. One sample
is also written at startup. Each record includes `current_bytes`, `peak_bytes`, and the
top allocation sites grouped by source line, each with its captured traceback. The
sampler records 25 sites with 25 traceback frames by default; tune them with
`SASE_TUI_HEAP_TOP_N` and `SASE_TUI_HEAP_NFRAME`. It keeps no previous snapshots in
memory, so use adjacent JSONL records to compare growth over time.

## Quick capture

```bash
SASE_TUI_TRACE=1 sase tui
# … exercise the path you care about (cold start, query change, j/k burst,
#   auto-refresh, large reply select) …
# Quit with q.

# Inspect:
jq -c 'select(.span | startswith("widget.agent_list."))' \
   ~/.sase/perf/tui_trace.jsonl | head -20
```

To inspect point events instead of timed spans:

```bash
jq -c 'select(.event)' ~/.sase/perf/tui_trace.jsonl | head -20
```

For key-to-paint timing during j/k navigation, also enable the separate perf recorder:

```bash
SASE_TUI_TRACE=1 SASE_TUI_PERF=1 sase tui
jq -c . ~/.sase/perf/tui_jk.jsonl | head -20
```

Override the key-to-paint path with `SASE_TUI_PERF_PATH=/tmp/tui_jk.jsonl`.

Agents that launch the TUI via `sase tui --tmux` get `SASE_TUI_TRACE=1` and
`SASE_TUI_PERF=1` injected automatically; export the variable to `0` before invoking to
opt out. `SASE_TUI_HEAP` is never auto-enabled; set it explicitly for heap attribution.

### Offline Fleet fault j/k benchmark

Use the committed offline Fleet fault benchmark when changing unified remote projection,
federation refresh, remote lifecycle row metadata, or Agents navigation around remote
rows:

```bash
just test-slow tests/ace/tui/bench_tui_jk.py -k fleet_jk_fault_scenarios
```

The benchmark uses in-memory federation fixtures only: no enrolled machines, network
access, or real federation worker are involved. It warms the rendered remote rows, then
records Agents-tab `j`/`k` key-to-paint samples while each fault script is active:

- `hung_host` keeps a healthy host's rows while a second host contributes a deadline
  diagnostic.
- `reconnect_churn` keeps rows visible while one host reports aging/reconnecting health.
- `event_burst` applies a larger multi-host catalog burst.

Read the printed p50/p95/max tables per scenario. Every `next` and `prev` p95 must be
`< 16 ms`, and the run must leave no `tui_stalls.jsonl` rows. A p95 failure points at
the Agents remote-row key-to-paint path; any stall row means the event loop or Textual
pump was blocked and must be investigated before landing.

### Unread and idle baseline (epic sase-1d7)

Use the committed unread benches when changing unread acknowledgment, unread navigation,
the 1 Hz runtime tick, or fleet reprojection. They record the baseline the later epic
phases compare against:

```bash
just test-slow tests/ace/tui/bench_tui_jk.py -k "unread_bulk_ack or unread_jump"
just test-slow tests/perf/bench_tui_trace.py -k idle_tick_and_fleet_refresh
```

Both benches drive a screenshot-shaped roster (about 200 agents, clan containers, three
tribes) with in-memory fixtures only: the notification dismiss write is stubbed, so no
real notifications are touched. The unread bench covers `,u` and `,j` with the target
visible, inside a collapsed panel, inside a collapsed clan, and on another Agents tab;
the idle bench times one countdown tick (`_patch_agent_runtime_rows`) and one
`fleet_refresh` reprojection (forced and unchanged variants) by direct call, because the
tick and fleet apply are skipped while navigating and the j/k benches cannot see them.
The committed ceilings are deliberately generous (order-of-magnitude regression only);
compare the printed p50/p95/max tables against the bead-note baseline instead.

The same spans can be captured live from a real session:

```bash
SASE_TUI_TRACE=1 SASE_TUI_PERF=1 sase tui
# ... press ,u / ,j /,J on the Agents tab, then quit with q ...
jq -c 'select(.span == "leader.unread_bulk_ack" or .span == "leader.unread_jump"
  or .span == "unread.ack_complete" or .span == "unread.reconcile"
  or .span == "unread.chrome_apply"
  or .span == "agent_nodes.projection_index")' ~/.sase/perf/tui_trace.jsonl
jq -c 'select(.action == ",u" or .action == ",j" or .action == ",J")' \
  ~/.sase/perf/tui_jk.jsonl
```

A `,j` that falls back records `fallback: true` on its single `leader.unread_jump` span,
whose duration then includes the stopped jump. When that misses too, the same span
records `stranded_fallback: true`, and its duration includes the stranded jump.

Note: an off-tab `,j` that switches Agents tabs records its paint under the
`agents_tab_switch` action, not `,j` — the switch starts its own sample. The
`store_bytes` counter on `unread.ack_complete` is statted on the ack worker thread; the
UI thread never stats the store itself.

## Freeze and hitch capture

sase's TUI always-on watchdog writes event-loop and Textual message-pump diagnostics to
`~/.sase/logs/tui_stalls.jsonl`. There are two independent severity tiers:

- `tui_hitch` / `tui_pump_hitch` fire after 1.5 seconds by default. These are compact
  records containing the current tab and selection, the last action, keypress age, and
  the innermost 24 frames of the main-thread stack. Recovery rows use the corresponding
  `*_recovered` event, include the episode duration, and keep only the innermost 8
  frames, because they sample after the loop already resumed. Hitch records deliberately
  omit full asyncio-task and worker thread dumps, and are rate-limited;
  `suppressed_count` reports episodes omitted since the previous admitted record.
- `tui_stall` / `tui_pump_stall` retain the existing 5-second threshold and richer
  task/thread diagnostics. A long freeze can produce both a hitch and a stall because
  the two state machines are independent.
- While a loop stall is ongoing, the watchdog re-samples the main-thread stack every 10
  seconds, at most 6 times, keeping the innermost 32 frames of each sample. The samples
  ride on the `tui_stall_recovered` row as `stack_samples`, a list of `{at_s, stack}`
  entries, where `at_s` is the seconds since the stall began. A sample whose stack
  matches the previous one is stored as `{at_s, same_as_previous: true}`; the first
  sample compares against the `tui_stall` row's own stack. Stalls that recover before
  the first re-sample have no `stack_samples` field. The watchdog thread cannot sample
  while a stop-the-world pause holds the GIL, so a GC-bound stall may carry none.

Lower both tiers for a short verification soak with:

```bash
SASE_TUI_HITCH_THRESHOLD_SECONDS=0.25 \
SASE_TUI_PUMP_HITCH_THRESHOLD_SECONDS=0.25 \
SASE_TUI_STALL_THRESHOLD_SECONDS=0.75 \
SASE_TUI_PUMP_STALL_THRESHOLD_SECONDS=0.75 \
SASE_TUI_STALL_POLL_INTERVAL=0.02 \
SASE_TUI_PUMP_STALL_POLL_INTERVAL=0.02 \
SASE_TUI_STALL_PATH=/tmp/sase-tui-soak.jsonl \
sase tui
```

Exercise startup typing, launch and cleanup bursts, prompt-history and revive-agent
modal opens, tab switching during agent churn, and refreshes while the artifact or
dismissed-bundle indexes are contended. A fixed path should stay interactive and produce
no hitch/stall rows. Inspect any records in chronological order:

```bash
jq -c '{event, stall_seconds, duration_seconds, current_tab, current_idx,
        last_action, last_keypress_age_s, suppressed_count, main_thread_stack}' \
  /tmp/sase-tui-soak.jsonl
```

Read `main_thread_stack` from its final frame upward to find the blocking call. For a
pump-only event, the loop may still be running while one Textual message pump is
awaiting slow work; a loop event means the event loop itself stopped servicing the
watchdog beacon. Disable the compact tiers independently with `SASE_TUI_HITCH_DISABLE=1`
and `SASE_TUI_PUMP_HITCH_DISABLE=1`; the existing stall-tier disable flags remain
`SASE_TUI_STALL_DISABLE=1` and `SASE_TUI_PUMP_STALL_DISABLE=1`.

Hitch and stall rows (and their recoveries) carry additive whole-process fields:

- `late` and `detected_by` — `true` / `"watchdog_lateness"` when the watchdog's own poll
  was late even though the loop beacon had already run (the GIL-race blind spot: a
  stop-the-world pause on another thread freezes every thread, and the beacon recovers
  first). On-time rows report `false` / `"loop_gap"` (or `"pump_gap"`).
- `poll_lag_s` — the poll lateness minus one poll interval (`0.0` on on-time rows).
- `net_stall_seconds` — the duration minus one poll interval, floored at the tier
  threshold. `stall_seconds` / `duration_seconds` are unchanged.
- `app_instance_id` — the per-instance ID minted at app construction, so a busy hour
  spanning restarts splits cleanly per instance.
- Recovery rows add `gc_overlap_s` (GC pause seconds overlapping the episode),
  `gc_generations`, and `gc_triggers`, attributed from the GC telemetry ring. A hitch
  caused by an intentional idle collection is then distinguishable from an interactive
  freeze.

Filter one instance's late freezes with:

```bash
jq -c 'select(.event == "tui_hitch" and .late == true) | {ts, stall_seconds,
        poll_lag_s, net_stall_seconds, gc_overlap_s, app_instance_id}' \
  ~/.sase/logs/tui_stalls.jsonl
```

The persistent TUI diagnostic JSONL files under `~/.sase/logs/` rotate independently
before appending a record would make a non-empty file exceed its cap. Each keeps one
`.1` generation. Every append is one `O_APPEND` write under a sibling lock, and no
writer ever parses or rewrites a log in place.

- `tui_stalls.jsonl` is the freeze acceptance metric, so its cap is 24 MiB per segment.
  Right after a rotation only the `.1` segment holds history, so one segment alone must
  cover 48 hours. Measured on 2026-11-19 with the slimmed rows described here, athena
  writes about 19.8 MiB per 48 hours and apollo about 11.5 MiB, so 24 MiB leaves about
  20% headroom. Both segments together never exceed 48 MiB. Set
  `SASE_TUI_STALL_MAX_BYTES` to another byte limit, or `0` for no size rotation.
- The git-operation, launch-timing, external-tool, agent-load, and startup logs rotate
  past 2 MiB. Set `SASE_TUI_TELEMETRY_MAX_BYTES` to another per-file byte limit for
  them, or `0` for no size rotation. It does not change the stall-log cap.

A process killed mid-append can still leave one torn line. `tools/tui_freeze_report`,
the Rust perf-log reader behind the Statistics view (`malformed_skipped`), and the
stall-log test helpers skip torn or invalid lines and count them. With `jq`, parse each
line on its own so a torn line is dropped instead of aborting the stream:
`jq -cR 'fromjson? | select(.event == "tui_stall")' ~/.sase/logs/tui_stalls.jsonl`.
These bounds are separate from the opt-in trace files under `~/.sase/perf/`.

### Fault log

The TUI enables `faulthandler` (all threads) at startup, but it writes only when a fatal
signal kills the process. Each TUI process points it at its own headerless spool,
`~/.sase/logs/tui_faults.d/<pid>-<start_ms>-<version>.log`. A clean exit, including the
in-place re-exec of a TUI restart, disables `faulthandler` and deletes the spool when it
is still empty. At the next TUI start, every spool whose process is gone is harvested. A
non-empty spool is appended to `~/.sase/logs/tui_faults.log` under a
`[<start time>] pid=<pid> sase=<version>` header, and then every dead spool is deleted.
`tui_faults.log` therefore gets a header only when a fault actually happened. It rotates
to one `.1` generation past 2 MiB. A crash dump appears in `tui_faults.log` only after
the next TUI start; until then it sits in `tui_faults.d/`.

### GC pause and memory heartbeat rows

The GC telemetry service (`src/sase/ace/tui/util/gc_telemetry.py`, installed from
`_start_post_first_paint_services`) adds two more row kinds to `tui_stalls.jsonl`:

- `tui_gc_pause` — one row per gen-2 collection and per young (gen-0/1) collection of at
  least 0.5 s, with `generation`, `duration_s`, `thread`, `trigger` (`"automatic"`
  unless the collection ran under `gc_trigger(...)`, e.g. an intentional idle
  collection), `collected` / `uncollectable`, and `app_instance_id`. Additive fields:
  `start_ts` (wall-clock collection start, derived from `start_mono` through the
  exec-aware clock), `input_age_s` (seconds since the last input at that start, `null`
  if none was recorded), and `major_faults_delta` (process major-fault count across the
  collection, from `resource.getrusage`). Rows are rate-capped at 60/min;
  `suppressed_count` reports pauses folded into a row since the previous admitted one.
  Heartbeat totals stay exact either way.
- `tui_memory_heartbeat` — every 5 minutes (plus once ~15 s after startup), with
  `rss_bytes` / `vmswap_bytes` (from `/proc/self/status`, `null` off Linux),
  `major_faults` and `major_faults_delta` (from `/proc/self/stat`), `gc_count` /
  `gc_threshold` / `gc_freeze_count`, `gc_stats` (`gc.get_stats()`), `allocated_blocks`
  (`sys.getallocatedblocks()`, `null` when missing), `python_version`, exact
  per-generation `count` / `total_s` / `max_s` for the window they cover
  (`gc_generations`), instance `uptime_s` (since install), and `window_s` (wall-clock
  span since the previous heartbeat, so GC share is exact as `total_s / window_s`).
  `gc_young_notable` holds `count` / `total_s` / `max_s` for young collections that
  paused at least 50 ms in the window, whether or not they also earned a pause row.
  Young pauses from 50 ms to 0.5 s used to write a `tui_gc_pause` row each; on athena
  they were about 80% of all stall-log rows, so they now live only in these counters.

Every row carries `app_instance_id` (also on `tui_startup` and `tui_agent_load` rows),
so a busy hour spanning restarts splits cleanly per instance. Filter one instance's GC
share with:

```bash
jq -c 'select(.event == "tui_gc_pause" and .app_instance_id == "<id>")
  | {generation, duration_s, trigger, thread}' ~/.sase/logs/tui_stalls.jsonl
```

Disable with `SASE_TUI_GC_TELEMETRY_DISABLE=1`. The service never auto-installs under
the `sase.ace.testing` harness.

`tui_startup.jsonl` rows also carry `source_revision`: the git SHA of the editable
checkout this process imported, read from `.git/HEAD` (and `packed-refs` / worktree
`gitdir` files) without a subprocess, captured once at import. Non-git installs record
`null`. Use it to confirm a restarted TUI is running the instrumented code.

The watchdog contributes exact hitch totals to each heartbeat through a `stall_watchdog`
heartbeat provider: `loop_hitch_episodes` / `loop_hitch_seconds` and
`pump_hitch_episodes` / `pump_hitch_seconds` count every recovered episode in the
window, while `loop_suppressed_episodes` / `loop_suppressed_seconds` (and the pump
equivalents) count the rate-limited ones. Row counts stay bounded; the totals stay
exact.

### GC idle-collection policy

The idle-GC policy (`src/sase/ace/tui/util/gc_policy.py`, installed from
`_start_post_first_paint_services` right after telemetry) keeps automatic gen-2
collections off the interactive path:

- Once startup loads settle (`_mount_state_loads_done`) and input first goes idle, the
  policy calls `gc.freeze()` without first running a full collection. The existing heap
  is then outside ordinary full sweeps.
- After each policy full collection, survivors are frozen again. Ordinary sweeps then
  traverse objects allocated since the last freeze. The policy freezes and records a
  sweep only when `gc.get_stats()[2]["collections"]` advanced: while another thread's
  collection is in progress, `gc.collect()` returns in microseconds without collecting,
  and freezing then would move every young cycle into the permanent generation. Such a
  tick emits `tui_gc_collection_deferred` with reason `collector_busy` and the next tick
  retries; a skipped deep sweep still re-freezes the heap it unfroze.
- An unfreeze-and-collect pass reclaims cycles in the frozen heap after 15 minutes
  without input (no more often than every 30 minutes). An hourly deep pass may also run
  on an ordinary 3 s quiet window, but only when its full-heap estimate fits the 2 s
  budget. That estimate is the frozen-container rate times `gc.get_freeze_count()` plus
  the ordinary time-priced estimate for young-heap work since the last full collection,
  each times the safety factor of 2. `gc.get_count()` collection counters reset on young
  collections while promoted objects remain, so they never enter deep pricing; the
  frozen part uses only `gc.get_freeze_count()`. The seed rate is 0.763
  us/frozen-container (the attribute-phase 1.479 s pass over 1.94M frozen containers);
  verified deep sweeps refresh it as total measured deep pause over the positive frozen
  count captured before unfreezing, which conservatively includes unfrozen work and is
  therefore an upper bound, not an exact traversal cost. A missing frozen probe or a
  missing ordinary estimate gates only the bounded deep pass while ordinary sweeps still
  run to seed the missing estimate. At production heap sizes the frozen part alone is
  ~2.75 s at 1.8M frozen containers, still over the 2 s budget before adding unfrozen
  work, so the hourly cadence stays gated there and the 15-minute-idle pass reclaims. An
  over-budget deep pass emits reason `deep_cost_gate` with `deep_due: true`, total
  `predicted_pause_s`, `frozen_count`, `frozen_cost_s`, and `unfrozen_cost_s`, and the
  tick runs an ordinary sweep instead, so a pending deep pass never holds ordinary ones.
  The old numeric `gc_tracked_objects` field (freeze count plus generation counters) is
  retired because the counters understated promoted survivors; use `frozen_count` plus
  the split costs, and do not relabel the frozen count as a total object count. The
  runtime pricing path never enumerates `gc.get_objects()`; only the opt-in census walks
  the heap.
- On the classic three-generation collector the policy preserves the current `t0`/`t1`
  and raises `threshold2` to 10_000, so automatic full collections become a rare
  backstop (about once an hour at 2.9 gen-1/s). Any other collector shape leaves
  thresholds alone and records `threshold_policy: "unsupported"` (instead of `"raised"`)
  on the `tui_memory_heartbeat` row; the idle collector still runs.
- A 1 s tick considers a full collection only when input has been quiet for 3 s, no
  prompt is active, the navigation gate is idle, no modal screen is accepting text
  input, at least 60 s have passed since the last full collection of any trigger, and a
  collection is due (100 gen-1 collections since the last full one). A sweep is also due
  once its pause estimate reaches half the 2 s budget; then the 60 s minimum relaxes to
  15 s (`pause x 30` still applies). Mouse clicks and scrolls count as input for the
  quiet window without consuming the events.
- After 5 minutes without a full collection, or when RSS grew more than 500 MB since the
  last full one (from cached process samples, never a UI-thread `/proc` read), the quiet
  window remains 3 s and the backstops run tagged `backstop` / `rss_backstop` when their
  other gates pass.
- Every 5 s a telemetry worker samples `VmSwap` and major faults (stale after 20 s).
  Only paging is pressure: `VmSwap` growth above 16 MiB per sample, or over 100 major
  faults/s. It defers full collections (`tui_gc_memory_pressure` row) but holds the
  backstops at most 10 minutes, then one runs after 60 s of quiet.
- An ordinary sweep's pause estimate is time-priced: the latest post-freeze full sweep's
  pause (policy or automatic gen-2) over the seconds of accumulation it swept, times the
  seconds since the last full collection, times 2. Net allocated-block deltas are not
  scan sizes. Refcount frees of old frozen objects shrink the total while new garbage
  still needs scanning. The R3 spot check (sase a52054ed45) saw that price a 0.647 s
  sweep as one block and predict 645,427 s. Right after the freeze-only startup there is
  no estimate, so the first sweep runs on the first quiet window and seeds it
  (`cost_unknown` is no longer emitted).
- Above the 2 s budget the policy emits `tui_gc_collection_deferred` (reason
  `cost_gate`) and holds the sweep only while the expected pause grows by 0.5 s. The cap
  is 0.5 s divided by the sampled rate, at most 10 minutes; then the sweep runs on the
  next ordinary quiet window. A fixed cap cannot be calibrated. R3's 10-minute cap grew
  ~5.1M blocks at ~1.1 us/block into 5.6–5.7 s sweeps. At R3's ~0.0117 s of pause per
  second, the cap is ~43 s and a cost-due sweep comes about every 43 s at ~0.5 s.
  Deferred rows carry `cost_deferred_s` (seconds held) and `cost_deferral_cap_s`. Paging
  still reports `swapping`.
- After an idle or backstop collection, freed arenas are released with `malloc_trim` on
  a daemon worker thread (`sase-tui-gc-trim`, via the `trim_allocator` half of
  `sase.axe.runner_idle_memory`), at most every 10 minutes.

Confirm full collections from `tui_gc_pause` rows: policy sweeps carry `trigger` values
`idle` / `backstop` / `rss_backstop`, while anything tagged `"automatic"` started on its
own. Startup freeze does not run or emit a full collection. An idle collection that
overlaps a hitch is attributable through the same trigger. Disable freeze, threshold,
and the idle collector with `SASE_TUI_GC_POLICY_DISABLE=1` (telemetry stays on). The
policy never auto-installs under the `sase.ace.testing` harness, and teardown restores
the original thresholds, calls `gc.unfreeze()`, and stops the tick timer.

Set `SASE_TUI_GC_CENSUS=1` to opt into a type census on idle-triggered full collections,
at most once every 10 minutes. That collection runs with `gc.DEBUG_SAVEALL`, writes a
`tui_gc_census` row (the 40 most common collected types as `module.qualname` with
shallow `sys.getsizeof` bytes, the 40 most common surviving tracked types, a
`survivor_watch` list of suspected heap-owner types even when they are not in the top
40, `known_caches` probes of already-imported snapshot caches, and `census_duration_s`),
then clears `gc.garbage` and collects again to free them. The surviving-types half needs
Python 3.14+; on 3.12 and 3.13 it is skipped and the row records
`survivor_census: "skipped_unsafe_python"`, because `gc.get_objects()` on those versions
can crash worker threads that are building tuples. The census lengthens the pause; leave
it off unless you are attributing garbage. Default is off.

### Frozen-share report

`tools/tui_freeze_report` is the read-only measuring tool for the freeze epic. It
reports per `app_instance_id` (rows that predate instance IDs are bucketed into
`tui_startup` windows instead of being dropped) over a `--since` / `--until` window.
Real startup rows carry an ISO `timestamp` field, not `ts`. The rotated
`tui_stalls.jsonl.1` generation is read by default; pass `--no-rotated` to skip it. The
same window and instance filter also summarize slow Agents loads from
`tui_agent_loads.jsonl` (override with `--loads-path` or `SASE_TUI_AGENT_LOADS_PATH`):
full-load rate, `index` sub-stage buckets (`<1s`, `1-5s`, `5-15s`, `15-30s`, `>=30s`),
counts by `artifact_source` and `repair_reason` (missing fields count as `unrecorded`),
and the top `source` values. `--no-rotated` skips the loads `.1` file too.

```bash
tools/tui_freeze_report --since 2026-10-01T12:00 --until 2026-10-01T13:00
tools/tui_freeze_report --instance abc123 --path /tmp/sase-tui-soak.jsonl
tools/tui_freeze_report --acceptance --since 2026-10-01T12:00 --until 2026-10-01T16:00
```

Each instance reports the loop-only frozen share (preferring the heartbeat's exact
`loop_hitch_seconds` and `loop_suppressed_seconds`, falling back to the hitch-interval
union on old logs), hitch duration median / p90 / max, the late versus on-time split, GC
share by generation and trigger, pause p50 / p95 / max split by `idle` / `backstop` /
`rss_backstop` / `automatic` (startup freeze does not run a full collection), automatic
and backstop gen-2 collections within 2 s of input (preferring the pause row's
`input_age_s`; otherwise a documented heuristic that needs a `last_keypress_age_s`
context row within 2 s of the pause), and the RSS / swap trajectory from heartbeats.
`--acceptance` marks each sase-1f3 target pass or fail per instance (idle-collection p95
≤ 500 ms, total GC < 3% of wall, hitches < 0.5% of wall, no automatic or backstop gen-2
within 2 s of input, RSS growth < 500,000,000 bytes over four contiguous hours, zero
sampled VmSwap). Navigation samples come from the perf log (next section), loaded from
its default/environment path or `-p/--perf-path`; prompt states come from the stalls
log. Missing evidence yields INCOMPLETE. Late but fully accounted heartbeats (past the
on-time tolerance, within 1.5× cadence, with matching `window_s` and uptime) stay valid
and are counted as delayed. `--acceptance` and `--json` exit 1 for any FAIL or
INCOMPLETE target, and exit 2 for invalid arguments.

### Attributable perf and prompt-state evidence

`SASE_TUI_PERF=1` key-to-paint samples land in `~/.sase/perf/tui_jk.jsonl` (override
with `SASE_TUI_PERF_PATH`). Every sample carries `app_instance_id`, `pid`, a wall-clock
timestamp paired with the monotonic action time, and a provenance snapshot (sase
version, source revision, Python version) captured once at bind — never rediscovered per
key. Overwritten in-flight samples increment the sample's cumulative `dropped_total`
counter so a sparse distribution is not mistaken for all input. The sample log keeps one
row kind only (existing consumers read every row as a sample); it rotates to one `.1`
generation past 2 MiB. Prompt and modal activity travels separately: `prompt_activity`
rows — an initial activity state plus prompt open/close and modal open/close transitions
with the same instance/time attribution — go through the telemetry writer into
`~/.sase/logs/tui_stalls.jsonl`, which the report already joins per instance. Prompt
contents are never logged. Capture writes run on a bounded background queue. Each
transition has a sequence number; memory heartbeats repeat the latest sequence/state as
checkpoints and include cumulative perf drops, even if no later key paints. Unmounted
modals are modal-open with `text_entry: null` until their first refresh; nested modal
changes track the visible screen, distinguishing text-entry modals from other modals.

The report joins the perf log per instance with `-p/--perf-path` (rotation included) and
takes activity rows from the stalls log it already loads. The perf-input and workload
analysis lives in `tools/_tui_freeze_report_perf.py`, with sequence reconstruction in
`tools/_tui_freeze_report_activity.py`; the stall/heartbeat/GC acceptance stays in
`tools/_tui_freeze_report_acceptance.py`:

```bash
tools/tui_freeze_report --acceptance --instance abc123 \
  -p ~/.sase/perf/tui_jk.jsonl \
  -b 2026-10-24T14:00 -e 2026-10-24T15:00 -t agents -t artifacts -t services
```

Only `next` / `prev` and verified artifact-pane `<pane>.next` / `<pane>.prev` actions
contribute to j/k; leader (`,`-prefixed), prompt, and panel actions are reported
separately. Grouping is per instance and tab (n, p50, p95, max, dropped samples, and
ten-minute activity bins). Legacy rows without an instance ID are counted with an
explicit diagnosis and never silently assigned — recapture with fixed code instead.
`-b/--busy-since` with `-e/--busy-until` selects the observed busy hour inside the
covered interval (both required; a quiet window is not a busy hour). Agents needs at
least 100 measured next/prev actions across at least four ten-minute bins; each extra
`-t/--tab` tab needs 30 samples and its own p95 < 16 ms distribution. Without a valid
window the j/k target stays INCOMPLETE and the report lists candidate hourly windows.
Prompt-active versus idle durations require adjacent sequence and time witnesses. A
comparison also needs observed text-entry activity and idle time. Missing prefix/tail
witnesses, lost transitions, and clock discontinuities leave unknown durations and an
INCOMPLETE prompt target. Checkpoints can seed a rotated log without its original
initial row. GC/hitch heartbeat counters are grouped by state only for intervals
entirely in that state; mixed intervals have their own unassigned bucket. Emitted
pause/recovery observations are separate from heartbeat totals and must never be added
to them. The JSON report retains per-tab distributions, ten-minute bins, candidate
hours, prompt comparisons, and input paths. The selected hour must span 3,600 seconds
(with only microsecond rounding tolerance) inside contiguous observed coverage;
four-hour RSS coverage is a separate requirement. These sampling floors do not prove
that a workload represents normal use: record that explanation in the operational
report.

### Capture preflight

Before any long acceptance window, confirm the fixed code and its instrumentation are
live in the actual replacement processes:

1. Record source revision, `sase.__version__`, Python/Textual/Rich versions, boot and
   PID/start ticks, and capture paths on both hosts.
2. Launch with `SASE_TUI_PERF=1` (and `SASE_TUI_GC_CENSUS=1` only when attributing
   garbage) and confirm both flags plus the fixed source revision in the replacement
   processes. Every restart defines a new instance even if exec reuses the PID. An
   exec-based restart, including the TUI's own re-exec (for example
   `sase tui --restart-service`), keeps the PID, `/proc` start ticks, and boot ID, so a
   watcher following a long capture must key on `app_instance_id` from startup and
   heartbeat rows.
3. Exercise real j/k on each host, use the usual tabs, and open/close the prompt, then
   verify new samples carry the replacement instance ID, paired `t_wall`/`t_keypress`,
   PID and source revision. Check `prompt_activity` initial/open/close sequences and a
   heartbeat checkpoint; also open a text-entry modal and confirm `modal_active`.
   Capture both active files and their `.1` rotations before older evidence expires.
   Missing rows or sequence gaps need diagnosis before a long capture.
4. Allow the instance's 20-minute warmup, select exact observed heartbeat endpoints for
   coverage, and select a busy hour inside them with `-b`/`-e`. Declare every normally
   used tab with `-t` (Agents is always required), check the sample/bin floors early,
   and retain the JSON report with the raw logs. Do not pool restarts or host instances.

### Re-measure after the index-lock fix

Use this recipe after epic `sase-1q5` lands, on a **restarted** TUI. A running TUI keeps
the code it imported at start (tui_perf rule 15); restart so the measured process is
running the landed code.

1. Restart the TUI (quit and launch, or `sase tui --restart-service`). Confirm the new
   `app_instance_id` on startup and heartbeat rows.
2. Launch with `SASE_TUI_PERF=1`. Follow [Capture preflight](#capture-preflight) on that
   instance before any long window. Leave `SASE_TUI_GC_CENSUS=1` off until the census
   step below.
3. After a representative soak, run:

   ```bash
   tools/tui_freeze_report --acceptance --instance <id> \
     --since <coverage-start> --until <coverage-end> \
     -b <busy-start> -e <busy-end> -t agents
   ```

   Read the slow-agent-load section in the same report (text or `--json`). That section
   is computed from `tui_agent_loads.jsonl` (plus `.1`) in
   `tools/_tui_freeze_report_loads.py`.

**Leading indicators** (the load fix, before GC policy):

- the `>=15s` index-stage share (`15-30s` plus `>=30s`) of slow full loads falls from
  about 84% to about 0%;
- RSS stays under about 5 GB;
- swap stays near zero.

**Acceptance targets** (same gates as [Frozen-share report](#frozen-share-report)):

- Agents j/k p95 < 16 ms;
- idle full-GC p95 ≤ 0.5 s;
- GC < 3% of wall and hitches < 0.5% of wall;
- RSS growth < 0.5 GB over 4 h;
- zero sampled swap.

**GC decision rule.** Only if idle gen-2 p95 still exceeds 0.5 s on this restarted
instance, adopt the long-quiet, cost-gated gen-2 policy on the existing GC track
(`sase-1nc`). Do not lower `threshold2`, call `gc.disable`, or run `gc.collect()` on a
worker: the research rejected those three.

**Census.** If the load indicators are green and you still need to attribute residual
block growth (about 8 M → 19 M), run one `SASE_TUI_GC_CENSUS=1` soak on a restarted
instance _before_ any retention work. The census lengthens idle pauses; leave it off for
the acceptance window itself.

## Agent relaunch timings

`,x` on the Agents tab runs two procs in a row: `sase agent persist-cleanup` ends the
old agent, then `sase run` takes over its name and starts the new one. Each writes one
summary to `~/.sase/logs/tui_launch_timing.jsonl` when it ends, and one row per stage as
it goes.

| `operation`     | Top-level stages                                                                                 | Extra fields                       |
| --------------- | ------------------------------------------------------------------------------------------------ | ---------------------------------- |
| `agent_cleanup` | `load`, `terminate`, `dismissed_index`, `artifact_index`, `notifications`, `side_effects`        | `transaction`, `target`, `outcome` |
| `run_launch`    | `force_reuse_plan`, `wipe`, `launch` (`typed_launch` instead for a prompt with `%if` or `%proc`) | `outcome`                          |

```bash
# The last relaunches: total time and the top-level stages, in seconds.
jq -c 'select(.event == "launch_timing"
              and (.operation == "agent_cleanup" or .operation == "run_launch"))
  | {at: (.ts | todate), operation, outcome, total_s: (.total_ms / 1000 | round),
     stages: ([.stages[] | select(.parent_stage == null)
               | {(.stage): (.elapsed_ms / 1000 | round)}] | add)}' \
  ~/.sase/logs/tui_launch_timing.jsonl | tail -n 20
```

How to read them:

- `total_ms` minus the top-level stages is unmeasured time. The two totals start after
  Python has started and the command is imported, which adds 2 to 3 s to each proc. For
  the whole time, compare the `kill` and `launch` procs in `sase proc list`.
- Dismissals run `notifications` inside `side_effects`, so do not add the two up.
- `side_effects` takes 2 to 3 s for one agent. More than that means one of three things.
  The cleanup names many agents. Or other agents wait for the ones that it removes: then
  each removed agent needs one dependency index of its whole project, which takes about
  7 s for 20,000 runs. Or the host is busy.
- The registry stages nest below `wipe` and `launch`. `registry_source_scan_counts` has
  `parsed_source_files` and `reused_source_files`. After the first use, only the files
  that changed are parsed.
- One relaunch needs one `registry_rebuild` stage and two `registry_source_scan` stages,
  or three for a whole session. More of them mean that another process kept changing the
  registry or the agents.
- `locked_fallback` on a `registry_rebuild` means that the rebuild gave up on scanning
  outside of the name lock. Every other launch waits for it. This should be rare.
- `lock_wait_ms` on `registry_lock_hold` is the time spent waiting for other launches.
- An `artifact_index` stage of a minute or more means that the machine had no verified
  projection to start from, so the cleanup checked every bundle once. Usually the TUI
  has done that in the background after an update. The next cleanup is fast again.
- A `run_launch` without any stage is an approval request, a remote dispatch, or an
  early refusal. Stages without a summary belong to a launch that restarted itself after
  a code swap.
- `store_git_write_lock` rows appear only for a wait of 100 ms or more, or when the lock
  was not acquired.

### Benchmark

`just bench-agent-relaunch` runs both procs as real processes in a private home, against
a generated archive. `--copy-home ~/.sase` copies the needed stores of a real home
instead and never changes that home; see `tests/perf/README.md` for what is stubbed. Run
it on a quiet host, because the scans are slow once other work has pushed the files out
of memory.

### Results in a large project (sase-29f.1)

The landing of `sase-29f.1` measured athena again on 2026-12-31, with the old agents in
the project with the most runs: `sase`, with 20,000. Each number is the wall time of a
whole proc, or of the slowest of four. "Before" is one round of `ca6fea19b4`. "Now" is
two rounds for one agent and four rounds for four. Both used the same benchmark code.

| Case                       | Cleanup before | Cleanup now   | `sase run` before | `sase run` now | Goal        |
| -------------------------- | -------------- | ------------- | ----------------- | -------------- | ----------- |
| finished agent, alone      | 12.8 s         | 5.3 to 5.7 s  | 21 s              | 22 to 24 s     | 10 s / 30 s |
| session of two turns       | 11.4 s         | 5.1 to 5.7 s  | 25 s              | 25 to 30 s     | 10 s / 30 s |
| finished agent, four       | 18.1 s         | 5.4 to 7.5 s  | 34 s              | 34 to 51 s     | 10 s / 60 s |
| session of two turns, four | 25.3 s         | 6.6 to 12.2 s | 48 s              | 42 to 77 s     | 10 s / 60 s |

- **What changed.** A cleanup built a dependency index of the whole project for every
  finished agent that it removed, even when nobody waited for that agent. Now it builds
  the index only for a waiter that needs it. `side_effects` of one agent went from 9 to
  10 s down to 2.3 to 2.7 s. `sase run` did not change.
- **Missed goals.** Four sessions at once missed the cleanup goal in two of four rounds,
  with 12.2 and 11.0 s, and the launch goal in one, with 77 s. Both times they ran last.
  In the first of these rounds the load was 33 and the host stalled for 9 s on memory
  and 8 s on the disk. Run first, they took 7.6 and 6.6 s, and 42 and 49 s to launch.
- **Raw results:** `~/.sase/perf/agent_relaunch_sase-29f.1_landing_*` on athena.

### Results in a small project (sase-29f.1.6)

These older numbers put the agents into the nearly empty project `bench`. They show the
launches and the cleanup of a running agent, but not what a cleanup costs in a large
project.

Bead `sase-29f.1.6` measured private copies of athena's stores on 2026-12-31: 31,000
artifact folders, 86,500 bundles, and 40,000 names. Both versions ran the same
benchmark. The host was in normal use, with a load of 16 to 60 on 64 threads and 33 GB
in swap. Each number is the wall time of a whole proc. For four at once it is the
slowest of the four. A range covers two rounds, or three for the running agent and the
session, which ran once more on the final code.

| Case                       | Cleanup before | Cleanup now  | `sase run` before | `sase run` now | Goal        |
| -------------------------- | -------------- | ------------ | ----------------- | -------------- | ----------- |
| running agent, alone       | 62 s           | 3.1 to 3.8 s | 159 s             | 22 to 31 s     | 10 s / 30 s |
| finished agent, alone      | 14 s           | 4.8 to 14 s  | 162 s             | 23 to 34 s     | 10 s / 30 s |
| session of two turns       | not measured   | 4.6 to 5.5 s | not measured      | 25 to 29 s     | 10 s / 30 s |
| running agent, four        | 69 s           | 4.0 to 4.4 s | 245 s             | 39 to 44 s     | 10 s / 60 s |
| finished agent, four       | failed         | 5.0 to 6.7 s | not reached       | 34 to 36 s     | 10 s / 60 s |
| session of two turns, four | not measured   | 5.0 to 8.9 s | not measured      | 36 to 71 s     | 10 s / 60 s |

The second round met every goal. Three batches of the other two missed one, while the
host was busy:

- The first two single relaunches, right after the 2.5 GB copy, took 31 and 34 s. One
  scan in each took 7 to 9 s instead of 2.3 s, because its files were no longer in
  memory. One of the cleanups took 14 s.
- Four sessions at once took 71 s in the last round, while the host stalled for 9 s on
  the disk and 3 s on memory.

The CPU time of a launch alone was 20 to 25 s.

- **Before**, one round of the code from before the epic (`d2d9e9580d`) ran under the
  same conditions. With four finished agents at once, one cleanup failed because the
  artifact index was locked. A launch did 3 to 7 rebuilds and 6 to 14 scans.
- **Counts.** Now each launch did one rebuild and two scans, or three for a session. No
  launch used the locked fallback, no cleanup verified the archive, and the scans parsed
  at most 4 of 122,700 files. Four at once waited up to 17 s for the name lock. All 40
  relaunches succeeded.
- **Raw results:** `~/.sase/perf/agent_relaunch_sase-29f.1.6_*` on athena.
- **First use after the upgrade**, with no caches and no files in memory: one relaunch
  took 27 s and four took 36 s. The cleanup before it took 132 s, because it verified
  the whole archive. That happens once per machine.
- **Not measured:** the start of the runner itself, its own claim of the name, any
  preparation of a workspace, the wait for a free runner slot, and about 40 short `git`
  calls that look up the remotes of known projects.

## Startup telemetry capture

`~/.sase/logs/tui_startup.jsonl` (`sase/logs/tui_telemetry.py:log_tui_startup`) gets one
durable record per sase's TUI session, written after both the Agents and Services
surfaces finish their first load — the same point the visible startup-stopwatch badge
stops. It exists so every "startup dropped from X to Y" claim in this repo's plans and
epics is checkable against a real terminal run instead of a modelled component sum
(`plans/202608/ace_startup_critical_path.md`).

Each record carries two headline metrics, both measured from the App's `on_mount` — the
same anchor the visible stopwatch badge uses, so the two numbers should visually track
what you saw on screen:

- `all_surfaces_ready_seconds` — elapsed time until **both** the Agents and Services
  tabs' first load finished, regardless of which tab was visible. This is today's
  stopwatch semantics.
- `visible_ready_seconds` — elapsed time until the **initially visible** tab's own
  surface was interactive. Recorded from day one even though nothing currently drives
  the stopwatch off of it, so a later change to end the stopwatch on the visible surface
  instead of both surfaces has an honest before/after rather than a redefinition that
  silently invalidates every prior capture.

The record also carries `process_start_to_on_mount_seconds` and
`on_mount_to_first_paint_seconds` (the two stages before either surface starts loading),
`agents_ready_seconds` / `axe_ready_seconds` (each surface's own elapsed time from
process start), `initial_tab`, `agent_row_count`, `index_row_count` (the Tier-1 index
query's row count when the load went through the persistent index, `null` otherwise),
`source` / `tier` / `artifact_source` from the load's `AgentLoadState`, and
`source_revision` (the imported git SHA, or `null`).

`process_start_to_on_mount_seconds` keeps its historical meaning (the AceApp init stamp
to `on_mount`). Four additive fields split the wider OS-process-start → compose path
without changing that field:

- `interpreter_cli_import_seconds` — OS process start to just before `AceApp` import
- `app_module_import_seconds` — `from sase.ace.tui import AceApp`
- `app_construct_seconds` — `AceApp()` construction
- `compose_seconds` — Textual consumption of `compose()`

Missing stamps record as `null` (unit tests and non-CLI constructions). A negative or
over-one-hour `interpreter_cli_import_seconds` is also `null`: without
`SASE_TUI_EXEC_MONO_NS` the process-start anchor falls back to the `/proc` start time,
which can skew, so bogus values are dropped instead of recorded.

Startup cliffs are diagnosable from the same row. `deferred_release_reason` is
`visible_ready`, `fallback`, or `fallback_schedule_failed`, with
`deferred_release_seconds` measured from `on_mount`; `load1` and `cpu_count` capture
host load at mount; `patch_relation_index_builds_before_ready` counts real Patch
relation-index builds up to visible-ready; and `auto_refresh_ticks_before_release`
counts auto-refresh timer fires while hidden work was held.

Slow Agents-loader rows in `tui_agent_loads.jsonl` (`SASE_TUI_AGENT_LOADS_PATH`) carry a
`disk_substages` object with always-on `perf_counter` timings for the `disk`-stage
substages — `dismissed_snapshot`, `index`, `decode`, `provider` (identity plus status
normalization), and `projections` — in seconds. The substages are measured on every load
but written only when the slow-stage threshold fires, so the existing threshold rules
are unchanged. The substage timers sum to no more than the `disk` stage.

Hidden-surface loads and CPU-heavy maintenance wait until the initially visible tab is
ready. A 45-second safety timeout still releases that work without marking
visible-ready, so a stuck Agents load cannot starve axe init forever. Auto-refresh ticks
armed at first paint keep their stat-only token probes during that hold and skip axe
collection, sanity/broad Agents loads, and Patch reloads until release. The first
post-release sanity refresh waits a full `--sanity-refresh-interval` because the startup
loads themselves are the first full loads. After release, prompt-catalog warm, the
app-wide link index, the startup update check, usage-refresh fallback, and prompt
composer import warm run one at a time.

### Attributed startup capture (sase-132.1)

One command sequence reproduces a fully attributed capture at a recorded SHA. Store
outputs under `~/.sase/perf/` with the epic prefix and label the host as `quiet` or
`busy` from load average plus `run_agent_runner.py` count (see the script's
`host_state`).

```bash
# 1. Standalone loader bench against the real archive (label host state)
.venv/bin/python tests/perf/capture_tui_startup.py bench \
  --sase-home ~/.sase \
  --output-dir ~/.sase/perf

# 2. Three live traced startups + one pyinstrument profile
.venv/bin/python tests/perf/capture_tui_startup.py live \
  --runs 3 --profile \
  --output-dir ~/.sase/perf

# 3. Import-time of the TUI app module in this environment
.venv/bin/python tests/perf/capture_tui_startup.py importtime \
  --output-dir ~/.sase/perf
```

Or all three:

```bash
.venv/bin/python tests/perf/capture_tui_startup.py all --output-dir ~/.sase/perf
```

Query startup-window contention without reconstructing the window from timestamps:

```bash
jq -c 'select(.startup_window==true)' ~/.sase/perf/sase-132.1-*/tui_trace.jsonl
```

Loader wait-vs-work inside the startup `agents.load_from_disk` span:

```bash
jq -c 'select(.span=="agents.load_from_disk"
        or .span=="agents.load_from_disk.dismissed_snapshot"
        or .span=="agents.load_from_disk.provider"
        or .span=="agents.load_from_disk.index"
        or .span=="agents.load_from_disk.decode"
        or .span=="agents.load_from_disk.projections")' \
  ~/.sase/perf/sase-132.1-*/tui_trace.jsonl
```

Axe first load (duration span plus the legacy point event, both with `file_opens`):

```bash
jq -c 'select(.span=="axe.startup" or .span=="axe.load_status"
        or .span=="axe.collect" or .event=="axe.collect")' \
  ~/.sase/perf/sase-132.1-*/tui_trace.jsonl
```

To capture a before/after pair:

```bash
# baseline, before your change
git stash  # or check out the prior commit in a second workspace
sase tui   # quit once the tabs finish loading; repeat 3x for a stable read
git stash pop

# after your change
sase tui   # quit once the tabs finish loading; repeat 3x
```

Then compare the two sets of records:

```bash
jq -c '{timestamp, all_surfaces_ready_seconds, visible_ready_seconds,
        agents_ready_seconds, axe_ready_seconds, agent_row_count,
        index_row_count, source, tier, artifact_source,
        process_start_to_on_mount_seconds,
        interpreter_cli_import_seconds, app_module_import_seconds,
        app_construct_seconds, compose_seconds}' \
  ~/.sase/logs/tui_startup.jsonl
```

`tui_agent_loads.jsonl`'s slow-stage records are censored below
`_DEFAULT_SLOW_LOADER_STAGE_THRESHOLD_SECONDS` (2.0 s in
`src/sase/ace/tui/actions/agents/_loading_disk_support.py`); a capture run against a
tree that has already dropped under 2 s needs the sub-threshold stages too. Override the
threshold for the run instead of editing the constant (non-numeric or non-positive
values fall back to the default):

```bash
SASE_TUI_LOADER_LOG_THRESHOLD_SECONDS=0.05 sase tui
```

### TUI import-budget ratchet (sase-13p)

`tests/ace/tui/test_app_import_budget.py` guards the fresh-interpreter source footprint
of `import sase.ace.tui.app`. The footprint is the sum of UTF-8 byte lengths of the
significant Python tokens in the unique source files of the imported first-party modules
(names equal to `sase` or starting with `sase.`). It leaves out whitespace, comments,
import statements, docstrings, and plain literal `__all__` lists, so a mechanical module
split (a facade plus helper files holding the same code) leaves it unchanged while
additional imported implementation grows it. Everything else counts, including computed
`__all__` values and executable code that shares a line with an import. The definition
and its metric version live in `tools/_tui_import_footprint.py`.

The assertion is a strict `<` against a fixed cap: the clean baseline measured when the
metric was introduced plus a 4,096-byte allowance. The test comment records the exact
baseline, revision, interpreter, metric version, allowance, and cap, plus the replayed
splits. The allowance is small and absolute (it is not a percentage of the roughly 23 MB
raw tree); it covers the small source changes that accompany real splits and, like the
old module-count headroom, admits small code growth. The cap only moves down: raising it
requires a named first-party source that is genuinely needed on the first-paint path
with deferral considered and impossible, recorded in the test comment with its commit,
and the raise covers only the attributed bytes. Never redefine success as `<=`, never
recalibrate the baseline automatically from HEAD or the merge-base, never grow the
allowance to absorb unattributed drift, and never edit the cap to make a failing replay
pass. Third-party and stdlib growth do not fail this cap, and first-party module counts
are diagnostics only.

The other guards stay as they were. A much looser total-module bound
(`_MAX_TOTAL_MODULE_COUNT`, measured plus 10%) exists only to catch a large dependency
regression, the app import has a CPU budget with a two-attempt retry, and the test's
deferred-module probe fails on any listed heavy module regardless of size. New TUI code
must not add eager imports to the startup closure; use use-site or `TYPE_CHECKING`
imports and extend the probe with the deferred heavy modules.

Measure and attribute with the closure tool (run it with the project venv):

```bash
.venv/bin/python tools/tui_import_closure
.venv/bin/python tools/tui_import_closure --diff $(git merge-base HEAD origin/master)
```

The bare form prints the current first-party (`sase` / `sase.*`) count, the total module
count, import CPU, and the footprint. `--diff REV` measures the same import at `REV`
from a temporary detached worktree (removed afterwards) and prints the signed footprint
and module deltas. Its contributor list names each source whose footprint changed,
largest first, including edits inside modules present on both sides; when a split only
moves code, the list says the footprint is unchanged overall. It also lists the `sase.*`
modules added and removed. The tool reads each source after the import, in the calling
process, so measuring the footprint never changes the measured interpreter's module
counts or import CPU. Parsing the roughly 2,860 sources takes 10 to 20 seconds cold
(depending on host load), so the footprint is memoized by source content: `--diff`
parses only the files that differ between the two trees, and the test keeps a
per-checkout cache under `.pytest_cache` that a changed metric or interpreter
invalidates.

## Synthetic-data benchmark harness

The harness lives at `tests/perf/bench_tui_trace.py`. It generates in-memory Patch and
agent fixtures, then drives the TUI through Textual Pilot without touching real
`~/.sase` data. It is marked `pytest.mark.slow`, so it does not run as part of
`just test`.

For the Updates > Plugins catalog-scale path, use the focused benches and the committed
measuring-stick baseline:

```bash
just bench-plugin-catalog-scale
```

That records p50/p95/max at 10 / 250 / 1000 / 2000 entries for pane open, one filter
keystroke, 20 j presses (through the queued `OptionHighlighted` handler), `'` jump-hint
allocation, and one `I` mark toggle, plus non-TUI enrich/fetch cost curves. The
committed numbers live in `tests/perf/baselines/plugin_catalog_scale_baseline.json`.
Filter-keystroke and j-press p95 must stay under 16 ms at n=2000; eager enrich fetches
must stay O(installed) and enrich's `scan_work` (catalog rows walked, counted through
`CountingEntries`) must stay linear in `n`. Rewrite the recorded rows after a capture
run with `python -m tests.perf.bench_plugin_catalog_scale --write-baseline` and
`SASE_PLUGIN_CATALOG_SCALE_WRITE_BASELINE=1 pytest -s -m slow tests/ace/tui/bench_plugins_catalog_scale.py`.
`just plugin-catalog-scale-check` is the CI regression floor.

For the Admin Center home-first path, use the focused Textual Pilot benchmark:

```bash
pytest -s -m slow tests/ace/tui/bench_admin_center_open.py
```

It reports `#` dispatch-to-paint p50/p95/max values for empty and populated
project/config stores. Treat zero mounted concrete panes and comparable results across
fixture sizes as the hard acceptance criteria; use the timing table for before/after
comparison rather than adding a unit-test wall-clock threshold.

For the `sase-zu` Agents-tab load-tiering path, use the source/index oracle benchmark:

```bash
just bench-agent-load-tiering
```

It builds a temporary synthetic `SASE_HOME` with about 13,000 artifact directories by
default, rebuilds the agent artifact index once, then compares authoritative source-scan
rows with bounded and full-history index rows through the same Agents-tab query
evaluator. The report includes p50/p95/max wall time, read/decode counters,
`decoded_records_per_returned_row` on production paths, and speedups versus the source
scan for `source_scan`, `index_bounded`, `index_full_history`, and the production
loader's `production_bounded` and `production_full_history` paths, plus a periodic Tier
1 revalidate, a settled unchanged-query refresh session, and missing/extra row diffs.
The synthetic fixture includes a production-shaped population of marker-only
waiting/question records; `production_bounded` must stay at or below 3.0 decoded records
per returned row while still filling the requested viewport. Pass `--artifact-count`,
`--runs`, `--warmup`, `--requested-limit`, `--session-refreshes`, and repeated `--query`
flags while iterating; `--fixture-root` reuses (or creates) the fixture under a
directory, and `--sase-home` measures an existing archive instead (see
[Measured acceptance](#measured-acceptance-sase-zu85) above).

Run via pytest:

```bash
pytest -s -m slow tests/perf/bench_tui_trace.py
```

Or as a script (writes a baseline numbers file the next phase can diff):

```bash
python -m tests.perf.bench_tui_trace --output ~/.sase/perf/tui_perf_baseline.json
```

The script also accepts explicit trace and key-to-paint output paths:

```bash
python -m tests.perf.bench_tui_trace \
  --output ~/.sase/perf/tui_perf_baseline.json \
  --trace-path ~/.sase/perf/tui_trace.jsonl \
  --perf-path ~/.sase/perf/tui_jk.jsonl
```

Fixture sizes:

```text
Patches: 100,  500, 2000   (tests/perf/fixtures.py: PATCH_SIZES)
Agents:       50,  200, 1000   (tests/perf/fixtures.py: AGENT_SIZES)
Large reply:   1,    5,   20 MB (LARGE_REPLY_SIZES_MB)
```

Scenarios per fixture size:

- cold start
- query change
- repeated query edits
- 50-key j/k burst
- auto-refresh with no changes
- large-reply select

The per-scenario summary records wall-clock times, then aggregates p50 / p95 / max for
every trace span and key-to-paint action observed during that scenario.

### View-hints scenarios and committed baseline

The Agents-tab `v` keypath has its own scenario set, run separately because it needs
disk-backed fixtures — the hint render reads `raw_macros.md`, `*_prompt.md`, and
`live_reply.md` from a real artifacts dir:

```text
large_reply_first_press           v on a plain agent with a 100 KB reply, cold header summary
large_reply_repeat_press          v again on the same row after the bar is torn down
session_container_press           v on a 5-member session container at the default metadata level;
                                  conversation content is full under the shared hint cap
session_container_unfolded_press  the same row at FoldLevel.FULLY_EXPANDED; foldable metadata grows,
                                  while conversation visibility and the shared hint cap stay unchanged
hint_mode_auto_refresh            an Agents-tab refresh tick while hint mode is active
```

Spans are sliced per step rather than pooled, so the plain-agent and session-container
costs can be compared independently. Each step also carries a `hint_counters` block
(`annotated_chars`, `hints`, `commit_views`, `header_summary`,
`agent_session_container`) so a duration change can be attributed to the document
actually getting smaller rather than to a quieter machine.

Run just these scenarios and print the table:

```bash
pytest -s -m slow tests/perf/bench_tui_trace.py::test_view_hints_scenario
```

Regenerate the committed baseline (5 runs, median per step and span, plus every raw
run):

```bash
python -m tests.perf.bench_tui_trace --view-hints-baseline
# writes tests/perf/baselines/view_hints_baseline.json
```

Compare against `tests/perf/baselines/view_hints_baseline.json` rather than a transient
capture. Two caveats when reading it:

- `wall_ms` measures key dispatch through Pilot settle, so it carries unrelated repaint
  work and is much larger and much noisier than the spans. Compare the per-step `spans`
  table, not `wall_ms`.
- An `agents.view_hints_refresh` span can appear inside a press step: a detail repaint
  often lands inside that step's settle window. That is real behavior, not bookkeeping
  noise.

Run the regression floor after changing this path:

```bash
just view-hints-perf-check
```

The floor compares traced spans against the committed baseline and ignores wall-clock
Pilot settle time. It also checks that warm repeat presses and unchanged auto-refreshes
do not rescan annotated text, and that session rows stay within the shared hint scan cap
at both metadata levels. If long output is capped, sase's TUI shows a dim notice in the
detail panel; hints are not generated past that notice. The committed baseline remains
the synchronous pre-optimization reference and is not rewritten merely because
conversation sections became fold-inert.

### Prompt keys (`<space>` / `<ctrl+n/p>`, epic sase-1ex)

`SASE_TUI_PERF=1` records key-to-paint samples for the prompt keys through the same
`JKPerfTimer` (`app._jk_perf`) as the j/k harness, with one action per key and
`tab=current_tab`:

- `prompt_space` — begins at `action_start_agent_from_patch` entry; the model timestamp
  lands in `activate()` (reveal or fresh mount) when the prompt composer focuses, and
  paint lands on the next refresh.
- `prompt_cycle_ctrl_p` / `prompt_cycle_ctrl_n` — begin when the key reaches
  `_handle_vcs_mru_cycle_key` (after macro arg-name completion declines it); the model
  timestamp lands once the cycle edit applies, and paint lands on the next refresh.

Samples append to `~/.sase/perf/tui_jk.jsonl` (`SASE_TUI_PERF_PATH` overrides); the
disabled path is a true no-op and the JSONL path and env vars are unchanged from the j/k
harness. Run the slow bench (prints one paint+handler table, asserts no budgets —
shared-host timing is noisy):

```bash
pytest -s -m slow tests/ace/tui/bench_prompt_bar_keys.py
```

The bench seeds an isolated SASE home with about 30 MRU entries (five launchable
projects in canonical plus display spellings, Patch refs, one stale entry per prune
class) and covers first `<space>` after startup, steady `<space>`, single `ctrl+p`, a
six-key `ctrl+p` burst at 50 ms cadence, and a first-visit `ctrl+p`; it also prints the
stall-watchdog row count. The fast smoke test runs the smallest case end to end under
`just check`:

```bash
pytest tests/ace/tui/test_prompt_key_perf_smoke.py
```

Later sase-1ex phases assert zeros through the I/O probe helper
(`tests/ace/tui/_prompt_key_io_probes.py`), a context manager counting main-thread-only
MRU reads/writes, `list_project_records` calls (facade plus by-name importers),
`subprocess.Popen` constructions, `ArtifactWatcher` start/stop, and
`threading.Thread.join`:

```python
with prompt_key_io_probe() as probe:
    await pilot.press("ctrl+p")
    await pilot.pause()
probe.assert_quiet()
```

### Final results (epic sase-1ex acceptance, bead sase-1ex.12)

Final rerun on 2026-10-03 with every phase landed, against the `sase-1ex.1` baseline
(shared host, so cross-run timing is noisy; paint_ms / handler_ms):

| case                       | baseline        | final           | verdict                        |
| -------------------------- | --------------- | --------------- | ------------------------------ |
| first `<space>` (n=1)      | 321.02 / 280.75 | 101.93 / 74.99  | improved, still above target   |
| steady `<space>` p50 / p95 | 168.58 / 242.86 | 114.40 / 143.30 | improved, p95 above target     |
| single `ctrl+p` (n=1)      | 518.44 / 509.89 | 32.16 / 0.99    | handler target met             |
| burst `ctrl+p` p50 / p95   | 369.54 / 500.79 | 6.55 / 12.17    | paint and handler targets met  |
| first-visit `ctrl+p` (n=1) | 451.68 / 442.31 | 16.24 / 0.61    | spike gone, handler target met |

Stall-watchdog rows during the final run: 1 (baseline: 0; host noise, not attributed).

Target verdicts: the synchronous handler is at most ~1 ms everywhere (target: at most 5
ms, met); burst key-to-paint p95 is 12.17 ms (target: at most 16 ms, met); the
multi-hundred-millisecond first-press and first-visit spikes are gone. `<space>` p95
stays above the 60 ms target (143.30 ms steady, 101.93 ms first) even with the
`sase-1ex.11` hidden hot spare landed, so the remaining lever is the overlay-docked
prompt composer experiment, recorded as a follow-up on the bead. A cold snapshot never
blocks the first `<space>`: it opens a blank composer at once and late-prefills only an
untouched session. No budget assertions live in the slow bench by design; the committed
regression gates are the structural tests below, all cheap enough for `just check`:

- warm `ctrl+p` / `ctrl+n`, first-visit getters, and warm `<space>` perform zero
  main-thread MRU reads/writes, `list_project_records` calls, `Popen`s, watcher
  start/stop, and thread joins (`test_launchable_mru.py`, `test_space_prefill.py`,
  `test_prompt_catalog.py`, `test_prompt_key_perf_smoke.py`);
- each prompt text-area mount/unmount/worker body runs once, base-first
  (`test_prompt_mount_dedup.py`);
- a stale snapshot generation never overwrites text or reorders an in-flight cycle, and
  a cold `<space>` followed by typing is never clobbered by a late prefill
  (`test_launchable_mru.py`, `test_space_prefill.py`).

### Main-thread filesystem guard (phase sase-1tz.2.1.11)

`tests/_main_thread_fs_guard.py` records and fails `os.stat`, `os.lstat`, `os.scandir`,
and `Path.resolve` calls made on the test's own thread, while worker threads keep the
real calls. Tests assert on the yielded violation list, because tick handlers swallow
exceptions. It guards three paths that apollo's low-GC stalls sampled on the UI thread:

- the 2 s launchable-MRU tick only schedules a single-flight pump-free peek of
  `peek_current_project_change_token`; the stat and config token run on a worker
  (`test_launchable_mru.py`);
- `hijack_row_local_deps` copies row fields only; the artifacts-dir index is
  canonicalized lazily on the hijack-decision worker
  (`test_agent_hijack_roster_offload.py`);
- while `sase tui` runs, `load_project_alias_map` / `resolve_project_alias_ref` serve a
  memory-only alias map. `refresh_project_display_snapshot` revalidates it at the same
  worker and tick boundaries as project labels, and in-process project and alias
  mutations invalidate it. CLI processes still load the map fresh on every call
  (`test_project_alias_map_tick_cache.py`).

## Pager bench

The pager benchmark (epic `sase-1es`) measures open, keystroke, search, memory, leak,
and cold-start cost against a deterministic synthetic corpus over the 500 / 2k / 20k /
100k line ladder. Each case runs in a fresh subprocess with a per-case timeout
(`TIMEOUT` is reported, never hung), plus a trivial-app floor so CPU numbers read both
raw and above the floor:

```bash
just bench-pager
just bench-pager --cases code-sparse,log-dense --max-lines 2000 --no-cold
just bench-pager --cases markdown --ladder 500,2000 --output /tmp/pager-bench.json
```

The corpus generator is `tests/perf/_pager_bench_corpus.py`; the harness is
`tests/perf/bench_pager.py` (slow). `test_pager_bench_smoke.py` is the fast non-slow
smoke test that runs the smallest case end to end. Baseline numbers are not committed:
shared-host timing is noisy, so record before/after tables in bead notes instead.

The committed tripwires are the regular tests, not the bench: dismissed-view release in
`tests/pager/test_view_leak.py`, and the strip-cache bound plus the 20k-line
`tracemalloc` ceiling in `tests/pager/test_perf_gates.py`.

## Targets per phase gate

The targets below come from `sdd/research/202604/sase_perf_research.md` and are restated
here so each phase agent has a single page to check against. A phase is green when the
relevant targets are met **without regressing** any other span.

```text
j/k highlight p95             < 16 ms
  (Stitches next/prev/up10: documented CommitsTimeline carve-out ≤ 30 ms;
  unmodified-master baseline was stitches.next 16.47 / stitches.up10 17.95,
  conform verification observed stitches.next 20.17 serial / 24.84 under xdist,
  agent-pane landing verification observed 26.59 serial / 27.22 under xdist)
key-to-paint p95              < 33 ms
debounced detail paint        < 150–250 ms
warm Patch reload, 1k    < 100 ms
no-change auto-refresh stall  ~0 ms (event-driven path; Phase 7)
large reply first paint       immediate plain render, syntax later/optional
```

Per-phase responsibilities:

- **Phase 2** (Patch j/k hot path): `widget.patch_list.update_list` call count drops to
  zero for j/k navigation; `update_highlight` p95 < 16 ms at 500 patches.
- **Phase 3** (data layer): warm Patch reload < 100 ms at 1k specs; `patch.filter` p95
  should drop materially after the snapshot cache and query context land.
- **Phase 4** (agent panel + list): `agents.refresh_panel_highlights` and
  `widget.agent_list.update_highlight` p95 < 16 ms at 1k agents.
- **Phase 5** (incremental loader): `agents.load_from_disk` near zero on a no-change
  auto-refresh.
- **Phase 6** (artifact + render caching): `widget.prompt_panel.update_display` /
  `widget.file_panel.update_display` immediate first paint on the largest reply fixture.
- **Phase 7** (event-driven auto-refresh): no-change auto-refresh shows no agents/patch
  spans firing at all.

## Adding a new span

```python
from sase.ace.tui.util.trace import tui_trace

with tui_trace("module.name", count=len(items)):
    ...
```

Names use dotted lowercase. Counters should be ints / strs only — the emitter falls back
to `str(...)` for unknown types via `default=str`, but keeping payloads JSON-friendly
speeds downstream `jq` slicing.

When a span boundary forces a refactor (most existing hot paths split into `foo()` →
`_foo_impl()` so the wrapping context manager doesn't fight indentation rules), keep
both methods next to each other and let the public name stay the trace span name.

## Reading the Admin Center Perf view

Perf is the eighth view in the **Statistics** tab of the Admin Center in sase's TUI.
Open Admin Center with `#`, press `6` for Statistics, then press `v` (or `0`) and type
`latency`; press Enter to open Perf. With an empty picker, `8` jumps to Perf directly.
`[` / `]` also cycle to it. The selected Statistics range applies, and `g` groups
latency by subsystem, provider, or workflow. Perf is global rather than project-scoped:
the project chip stays visible but is marked **not applied** because the underlying
telemetry and TUI logs do not carry project attribution.

There is no CLI rendering of this dashboard. Use `sase telemetry status` for store and
configuration state or `sase telemetry health` for the related traffic-light health
assessment.

### What the view shows

Five headline tiles summarize **Startup**, **Stalls**, **Launch**, **Agent p95**, and
**LLM p95**. Startup, stalls, and launch timing come from bounded TUI diagnostic logs;
agent and LLM latency come from the local telemetry store. Each tile shows one number,
and they are deliberately not the same statistic:

| Tile          | Value                       | Detail line                             |
| ------------- | --------------------------- | --------------------------------------- |
| **Startup**   | median visible-ready time   | sessions in range · slowest initial tab |
| **Stalls**    | stall count                 | hitch count · worst freeze duration     |
| **Launch**    | p95 total launch time       | launches · slow stages                  |
| **Agent p95** | p95 agent-run duration      | agent runs                              |
| **LLM p95**   | p95 LLM invocation duration | error rate · retry rate                 |

The detailed body contains:

1. **Startup breakdown** — p50, p95, and maximum durations for process→mount,
   mount→first paint, visible ready, and all surfaces ready, plus the slowest session in
   the range. The Startup tile itself reports the _median visible-ready_ time and grades
   it OK below two seconds, warning from two to five seconds, and critical at five
   seconds or more.
2. **Stalls & hitches** — per-event counts, worst and median duration, recency,
   suppressed counts, a **Freeze records by context** ranking, and recoveries. The two
   tiers are independent watchdogs with different thresholds (hitch at 1.5 seconds,
   stall at 5, both configurable — see
   [Freeze and hitch capture](#freeze-and-hitch-capture)), so one freeze long enough to
   trip the stall threshold has already tripped the lower hitch threshold and is
   recorded as both. The two counts therefore overlap and must not be added together.
   The tile reports stalls only and names hitches separately in its detail line. Any
   hitch makes the tile warn; any stall makes it critical.
3. **Latency & reliability** — telemetry-backed p50, p95, maximum, a count, error rate,
   and retry rate. The count column is labeled by what it actually counts: **LLM
   invocations** under provider grouping, **Agent runs** under workflow grouping, and a
   plain **Count** under subsystem grouping. Provider grouping also shows input/output
   token and cache data, plus a note that provider rows without LLM invocation samples
   fall back to agent runs (which is why those rows read `—` for Err%/Retry%). Subsystem
   grouping omits the **Share** column entirely, because its rows measure different
   things and share no denominator; a subsystem with no counter renders `—` rather than
   `0`. The configured `telemetry.health_thresholds` grade every row in this panel as
   well as the Agent p95 and LLM p95 tiles, using the same rules as
   `sase telemetry health`.
4. **Data & instrumentation** — telemetry enablement, selected resolution, store size,
   raw/rollup counts, write freshness, and one coverage row per diagnostic log. Coverage
   reports file presence, records in the selected window, earliest retained record,
   truncation, and unreadable lines. A final line lists the optional probe flags; see
   [Deep profiling and probe flags](#deep-profiling-and-probe-flags) for how to read it.

The dashboard reads these files from `~/.sase/logs/` by default:

- `tui_startup.jsonl`
- `tui_stalls.jsonl`
- `tui_launch_timing.jsonl`
- `tui_agent_loads.jsonl`
- `tui_git_ops.jsonl`
- `tui_external_tools.jsonl`

Missing, disabled, truncated, or partially unreadable sources degrade independently, so
the rest of the view remains usable.

The two data sources compute percentiles differently, and the in-app `?` help names both
methods:

- **Log-derived numbers** (startup stages, launch timing, stall medians) use
  nearest-rank on the sorted sample, at index `round(q * (n - 1))` clamped to
  `[0, n - 1]`.
- **Telemetry-derived numbers** (the Latency & reliability rows and the Agent p95 / LLM
  p95 tiles) are estimated by linear interpolation between cumulative histogram bucket
  bounds. They are bucket estimates, not exact sample percentiles.

Perf counts come from the telemetry store and the TUI logs, never from the
agent-artifact index, so they are not comparable with the run counts on Overview,
Projects, or Macros.

Every range except **All time** also loads the immediately preceding window of the same
length; that second load is what the Startup and Agent p95 tiles compare against to show
a delta. The other three tiles never show one.

### Retention and rollups

The view's two data sources age out on entirely different rules:

- Each TUI JSONL diagnostic log is byte-bounded, not time-retained: nothing expires on a
  clock, but the oldest records fall off once the file grows. The default limit is 2 MiB
  per current file (24 MiB for `tui_stalls.jsonl`, sized to hold at least 48 hours), and
  rotation preserves exactly one `.1` segment before discarding the previous one. Set
  `SASE_TUI_TELEMETRY_MAX_BYTES` (or `SASE_TUI_STALL_MAX_BYTES` for the stall log) to
  override the byte limit.
- The telemetry store is time-retained and rolled up: raw samples for 48 hours,
  five-minute rollups for 30 days, and hourly rollups for 365 days by default. These
  durations are configurable under `telemetry.retention`.

So a long lookback reads telemetry at the coarser rollup resolution, and reads only the
current plus rotated segment of each JSONL log. **All time** means everything still
retained under those two rules, not an unbounded history.

### Deep profiling and probe flags

Both probes are off by default and write to their own files under `~/.sase/perf/`, which
is a different directory from the `~/.sase/logs/` diagnostic logs the dashboard reads.
The dashboard only names these flags; it never parses what they produce.

- `SASE_TUI_PERF=1` records per-keystroke `j`/`k` key-to-paint samples in
  `~/.sase/perf/tui_jk.jsonl` by default. Override the path with `SASE_TUI_PERF_PATH`.
- `SASE_TUI_TRACE=1` records hot-path spans in `~/.sase/perf/tui_trace.jsonl` by
  default. Override the path with `SASE_TUI_TRACE_PATH`; see
  [Trace recorder](#trace-recorder).
- `SASE_TUI_HEAP=1` records periodic top heap allocation sites in
  `~/.sase/perf/tui_heap.jsonl` by default. Override the path with `SASE_TUI_HEAP_PATH`;
  see [Heap sampler](#heap-sampler).

Each probe records only when its variable is exactly `1`. The **Probes** line in **Data
& instrumentation** is looser: it prints `on` whenever the variable is _set_ in the
environment that started the TUI, so a deliberate `SASE_TUI_PERF=0` still displays as
`on` while nothing is being recorded. The same applies to `SASE_TUI_TRACE` and
`SASE_TUI_HEAP`. Read that line as "set / unset", and check the value yourself when an
expected probe file stays empty.

`sase tui --tmux` turns the perf and trace probes on unless the caller has already set
the variable, so `SASE_TUI_TRACE=0 sase tui --tmux …` (or the `SASE_TUI_PERF=0`
equivalent) opts out. `SASE_TUI_HEAP` stays explicit because snapshots add overhead. Use
`just view-hints-perf-check` for the automated hint-mode regression floor.

## Bead history-independence gate (epic sase-1h8, phase sase-1h8.14)

The A1 criterion says hot-path bead latency must not move with closed history: on 1x to
8x scaled corpora, p95 of `ready`, default `list`, detail read, and a local mutation
moves less than 10%, with warm point read <= 20 ms, active list <= 50 ms, and TUI board
no-change refresh < 100 ms. The gate lives in
`tests/perf/bench_bead_scale.py --check-gate` (unit-tested by
`tests/perf/test_bead_scale_gate.py`). `list` is the paged active-status query that
default `sase bead list` runs (`list_issue_page`), not the unbounded `list_issues` dump;
the TUI op is the cached-snapshot (`previous=`) path.

```bash
# Strict local check: all criteria at <10%, 1x/2x/4x/8x.
just bead-perf-scale -- --check-gate
# CI gate: 1x+4x, runner-noise tolerance, known misses reported not skipped.
just bead-perf-scale-gate
```

CI (`just bead-perf-scale-gate`, tolerance 0.5) no longer blocks on any criterion
(sase-1io.7.6.1). Every A1 criterion — all five ratios plus all three absolute ceilings
— runs as a recorded known-miss (`--gate-allow`): shared-runner wall clocks are
contention-sensitive, and the misses below are real scaling gaps with follow-ups, not
noise. Drop ids off the `--gate-allow` list as follow-ups land; the strict local run
(`just bead-perf-scale -- --check-gate`) keeps enforcing everything.

### Before/after (medians, ms)

Before is the `bench`-phase baseline (bead sase-1h8.1 notes); after is the
`sdd/plans/202610/perf_artifacts/bead_perf_gate.json` sweep (runs=5, core pin
`5c4033f6`, host load ~27, so small-op medians are inflated — clean-window probes in
parentheses).

| op                                    | 1x before   | 1x after       | 8x before | 8x after |
| ------------------------------------- | ----------- | -------------- | --------- | -------- |
| detail read                           | 495         | 37.8 (6.9)     | ~4,800    | 60.3     |
| ready                                 | 408         | 34.9 (4.1)     | 4,100     | 38.5     |
| default list (paged)                  | 775†        | 65.8 (25.8)    | 8,200†    | 318.1    |
| note append                           | 511         | 132.7 (19.4)   | —         | 257.0    |
| update                                | 549         | 134.6 (19.1)   | —         | 258.7    |
| TUI no-change refresh                 | 33          | 15.6 (9.8)     | —         | 133.2    |
| remote-backed CLI note                | 4,446       | ~1,500 (1,075) | —         | —        |
| audited `sase bead read` (live store) | 5,000–8,000 | 3,045          | —         | —        |

† Before measured the unbounded `list_issues`; after measures the paged default-list
query. Unbounded list still costs ~456 ms at 1x (Python hydration of ~6,900 rows).

### Verdict and known misses

`ratio:ready` misses and stays open as a known miss (corrected sase-1io.7.6.1; the
earlier "passes (1.03 at 1x to 8x)" verdict was load noise). Measured: Full CI
`perf-floors` failed on every run since the gate landed — ratio 2.849 in run 37947270619
(ready p95 5.4 ms at 1x to 15.5 ms at 4x) and 3.329 in run 37963193136 (4.5 ms at 1x to
14.9 ms at 4x). Locally (sase-core-rs 0.37.2) a warm `ready` call takes a 5.7 ms median
at 1x vs 13.9 ms at 4x (30-run medians), and the ready-only subset fails at 1.793. The
verdict artifact itself (`sdd/plans/202610/perf_artifacts/bead_perf_gate.json`, load
~27) is non-monotonic (34.9 / 59.5 / 62.5 / 38.5 ms median at 1x / 2x / 4x / 8x), while
the clean-window 1x probe was 4.1 ms. The rest miss and stay open with measured
breakdowns (each miss is owned by a task bead):

- `ratio:ready` (2.8–3.3x in Full CI, ~1.8–2.4x locally): the scaled synthetic corpus
  (`tests/perf/_bead_corpus.py`) grows the active set along with closed history (6,899
  to 27,807 beads, 561 to 2,057 active), and `ready` returns 41 rows at 1x vs 171 rows
  at 4x, so its per-row cost (`ready_ids_in` / `has_active_blocker_in` / `load_ids_in`
  in sase-core `bead/read_model/queries.rs`, plus Python `issues_from_list` hydration)
  grows about 4.2x. One warm call shows SQLite page reads rising from 694 to 2,784 with
  no stat sweep. The cause is not core drift and not the sase-1io.7 cache-race fix: the
  gate already failed at core pin `01b0ad73`, which predates that fix, and no read-model
  code changed between `5c4033f6` and `01b0ad73`. Owned by sase-1j5.
- `ratio:list` (5.1x) and `abs:active-list` (318 ms at 8x): the paged query touches only
  active rows, but hydration cost is per row and the active set itself grows 8x with the
  corpus. Needs bounded serving for unbounded active lists. Owned by sase-1iw.
- `ratio:detail` (marginal formally, 3.7x in clean probes) and `abs:point-read` (25 ms
  at 4x vs 20 ms): the `bead_show_issue_detail` binding itself scales (~6 ms at 1x to
  ~23.5 ms at 4x) while plain `bead_show` is flat (0.6 to 0.8 ms), so the relations
  expansion scans corpus-sized state. Facade hydration adds ~nothing. Owned by sase-1iv.
  The cause is `neighborhood_in` in sase-core `read_model/queries.rs`, which loads every
  issue id and scans every `link_provenance` row.
- `ratio:note` (1.8x) and `ratio:update` (2.1x; binding-level 2.8x/2.9x in the epic
  notes): per-mutation cost still grows with stream count. An `strace` count during one
  facade append (1,383 stat calls total including interpreter startup, under 2,000
  streams) shows no full per-mutation stat sweep on that path, so the sweep theory needs
  revisiting — the follow-up owns the breakdown into admission, publication, and binding
  overhead. Owned by sase-1iu.
- `abs:tui-nochange` (133 ms at 8x, doubling per scale doubling): the no-change path
  cost is linear in active rows. Needs row virtualization. Owned by sase-1ix.

Contention caveat: this shared host regularly sits at load 20+. One formal sweep was
discarded outright (1x `ready` p95 88 ms vs 4 ms minutes later on the same store).
Ratios are measured within a single run so both scales share the window, every report
records `/proc/loadavg`, and borderline verdicts should be re-run before acting on them.

## sase-1t3 soak-verify (2026-11-19)

Separate-instance 80-minute soak of the whole `sase-1t3` epic under real load. Soak dir:
`~/.sase/perf/sase-1t3.14-soak-20261119T012212Z/` (window
2026-11-19T01:22:12Z..02:42:22Z, instance `7eb96199`). Measured build: installed
`sase 0.19.0+185.g194b1a1ef`, `sase-core-rs 0.44.2+42.gb1a036399` (pin `b1a0363997e`
matches linked core). Workspace HEAD was 3 test/refactor splits ahead of the measured
build. Host load 11-20 on 64 CPUs with a second pytest suite running elsewhere; the live
TUI stayed untouched. Treat wall-clock stages as loaded-host numbers, not quiet-host
p95s.

**The soak's timing and heap numbers are not valid stage measurements.** The soak script
exported `SASE_TUI_HEAP=1`, which starts `tracemalloc` with 25-frame tracebacks when
`AceApp` initializes. It also takes a full snapshot every 5 minutes while holding the
GIL. Everything after construction starts is traced: construction, loads, GC, RSS, and
paint. Phases that ran before tracing match untraced runs (module import 2.08 s against
a 2.02 s untraced probe). Traced construction took 12.30 s; the untraced live TUI on the
same build took 0.46 s. Use the untraced table below as the epic's result. When grading
timing or heap stages, leave `SASE_TUI_HEAP` and `SASE_TUI_GC_CENSUS` unset. Set them
only for attribution runs.

### Untraced result: live TUI on the same build

Instance `1886c10a` (pid 3820644) ran build `194b1a1ef4`, the commit the soak measured.
It started 2026-11-18T23:12:45Z at load1 13.9 and ran for 4.1 h (14,771 s, 50
heartbeats). It had no `SASE_TUI_HEAP`, `SASE_TUI_TRACE`, `SASE_TUI_PERF`, or
`SASE_TUI_GC_CENSUS`. Sources are `~/.sase/logs/tui_startup.jsonl`, `tui_stalls.jsonl`,
and `tui_agent_loads.jsonl`, filtered by that `app_instance_id`. `tui_agent_loads.jsonl`
logs only loads slower than 2 s, so its load percentiles describe slow loads only.

| Stage        | Target                                   | Untraced measurement                                                                                                                                                  | Verdict                    |
| ------------ | ---------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------- |
| Storm        | <= 1 hijack thread; no saturation        | `saturated=false`, queue 0 on all 50 heartbeats; the traced soak's py-spy dumps showed 0 hijack threads                                                               | PASS                       |
| Construction | about 1 s                                | `app_construct_seconds` 0.46 s                                                                                                                                        | PASS                       |
| Provider     | < 1 s cold                               | 1.80 s cold at startup; slow `auto_refresh` loads p50 0.62 s, p95 2.12 s                                                                                              | MISS                       |
| Loads        | about 1 s warm / 5-6 s `agents_ready`    | slow `auto_refresh` loads p50 4.70 s, p95 8.11 s (n=269, 208 rows); `agents_ready` 9.02 s                                                                             | MISS                       |
| Startup      | < 3 s process to `on_mount`              | 1.24 s (one startup)                                                                                                                                                  | PASS                       |
| Heap         | < 1.5-2 GB; gen-2 p95 <= 1 s; < 8M; 0.5% | RSS 3.73 GB, 9.0M blocks at 30 min; 3.74 GB, 12.0M blocks at 4.1 h (max 4.67 GB, 14.3M); gen-2 n=190 p50 2.01 s, p95 3.07 s; loop hitches 1,581 s of 14,771 s (10.7%) | MISS                       |
| Interaction  | j/k p95 toward 16 ms; detail < 100 ms    | Not recorded by the live TUI. `sase-1t3.13` bench: ordinary j/k p95 17.98-20.25 ms, detail chrome p95 17.44 ms                                                        | j/k near miss; detail PASS |
| Overall      | about 6-7 s to a usable list             | `visible_ready` 7.78 s                                                                                                                                                | near miss                  |

Compared with the research baselines below, the storm is gone, and construction and
mount are back under target. Allocated blocks fell from 18-21M to 9-14M. RSS and gen-2
pauses stayed near the pre-storm steady state, and the loader still misses its warm
target. Note: in-process `--restart-service` restarts inflate later rows'
`app_construct_seconds`, so grade construction on the first startup row of a process.

### Recovered baselines (research `tui_hijack_storm_trust_root_and_heap`)

- Storm (A): RSS 20-35 GB plus up to 30 GB swap within minutes; 31 of 45 threads stuck
  in the archive scan; 26% of wall frozen; 50 s GC pauses; every other
  `asyncio.to_thread` user queued behind the shared default executor. Pre-storm steady
  state: ~4 GB RSS after restart; chronic 3-5.6 GB RSS with 18-21M allocated blocks.
- Trust root (B): `app_construct_seconds` 0.7-1.0 s drifted to 5.2-6.3 s (about 4.5 s
  slower every startup); the same path cost about 6 s on cold agent-identity discovery.
- Heap + recompute (C): gen-2 GC pauses of about 3 s (p50 ~3.1 s); warm 131-145-row
  loads took 2-5 s pre-storm; `agents_ready` drifted ~5 s to ~11.6 s; 95% of >= 1.5 s
  hitches overlapped full GC; j/k p95 400-500 ms against the 16 ms target.

### What the traced soak measured

These rows include `tracemalloc` overhead. Only the storm-thread and executor-saturation
rows are valid stage evidence.

- Storm threads/saturation PASS: 0 hijack threads in both py-spy dumps (29 threads
  total); executor `saturated=false` on all 16 heartbeats. Loop/pump hitches remain
  massive (235 loop + 224 pump episodes, 95.8% frozen, 38 hitches and 41 stalls within
  30 s of a keypress), so the remaining hitches come from loads/GC/host contention, not
  the storm.
- Construction 12.30 s; startup mount 59.19 s with 14.11 s to first paint and a 69.19 s
  fallback release (812 agents, 591 index rows).
- Cold `provider` substage 134.7 s (decode 208.4 s); warm full loads 101-169 s
  (`auto_refresh`, 210 rows) and 281-412 s (`tier1_index_revalidate`, 812-816 rows);
  `agents_ready` 554.8 s, `visible_ready` 495.6 s.
- Heap at 30.4 min: RSS 7.29 GB with 35.6M allocated blocks; gen-2 n=9, p50 3.84 s, p95
  8.57 s; VmSwap 41 MB at endpoint.
- Interaction: soak paint p50 19.7 s, p95 91.3 s (n=23, every sample hitch-inflated, no
  busy window so the gate stays INCOMPLETE); model p50 3.1 ms, p95 33.7 ms. Bench
  supplement from `sase-1t3.13`: isolated ordinary j/k p95 20.25/17.98 ms, clan-fold
  steady-state p95 ~10-12 ms, detail chrome p95 17.44 ms (under the 100 ms target).
- Freeze-report acceptance overall FAIL (GC 3.68% of wall, hitches 102%, swap nonzero;
  j/k and 4 h RSS INCOMPLETE).

### Executor-saturation gauge fields

`sase-1t3.2` added four fields to every `tui_memory_heartbeat` row in
`tui_stalls.jsonl`, sampled from the shared default executor without a UI-thread read:

- `default_executor_workers` — configured max workers (32 on this host).
- `default_executor_threads` — live worker threads at the heartbeat.
- `default_executor_queue_depth` — queued-but-unstarted work items.
- `default_executor_saturated` — true only when work is queued and no worker slot is
  free.

Query one instance:

```bash
jq -c 'select(.event == "tui_memory_heartbeat"
        and .app_instance_id == "<id>")
  | {ts, rss_bytes, allocated_blocks, default_executor_workers,
     default_executor_threads, default_executor_queue_depth,
     default_executor_saturated}' ~/.sase/logs/tui_stalls.jsonl
```

This soak: 32 workers, threads 5 rising to 13, queue depth 0 on every heartbeat,
`saturated=false` throughout. Use `saturated=true` or a climbing queue depth alongside
slow `tui_agent_load_slow` rows as the storm-return signal; RSS growth with
`saturated=false` points at the heap/loader path instead.
