# Performance Recipes

## Epic launch history scale

Measure isolated `sase bead work` orchestration against generated `SASE_HOME` history.
Cleanup, registry proof, reservations, and launch timing use the production path;
provider spawn and publication are stubbed.

```bash
just bench-epic-launch --runs 5 --history-sizes 1000,10000 --phase-counts 12
just bench-epic-launch --runs 5 --history-sizes 40000 --phase-counts 12 --warm-registry
```

The default CLI scale is modest. Pass `--history-sizes 40000` and larger slot counts on
a workstation when establishing acceptance numbers. Fixture construction is excluded
from timing; `--warm-registry` rebuilds the name registry after seeding and excludes
that rebuild from the measured window. Ordinary CI only runs
`test_bench_epic_launch_smoke`.

## Agent relaunch

Measure the two procs behind `,x`, `sase agent persist-cleanup` and then `sase run`, for
a running and a finished agent, alone and four at once:

```bash
just bench-agent-relaunch
just bench-agent-relaunch --copy-home ~/.sase --states warm --output relaunch.json
```

Every step is a real process in a private temporary `SASE_HOME`. Signals only reach
sleepers that the benchmark started, the only program it runs is `git` below its own
directory, and the agent runner is a made-up pid. The default archive is generated.
`--copy-home` copies the needed stores of a real home instead, moves every path into the
copy, and needs about 3 GB for athena. The agents to relaunch belong to the copied
project with the most run folders, because parts of a cleanup grow with the project. In
a generated home they belong to its only project, `bench`. `--source-root` measures
another checkout.

`refused_programs` counts what the benchmark kept from starting. In a generated home it
is 0 for a cleanup and 2 for a launch, which probes `systemd-run`. In a copy it is about
27 for a cleanup and 44 for a launch, because both also look up the `git` remotes of the
real checkouts. Those lookups take about 0.1 s in a real relaunch. The results and how
to read them are in the
[perf runbook](../../docs/contribute/perf-runbook.md#agent-relaunch-timings).

## Prompt Search

Measure fresh-process `sase prompt search` on disposable synthetic prompt stores:

```bash
just bench-prompt-search
```

The default corpus uses 5,000 archived prompts and 8,000 local history entries with
Unicode text, many fenced code blocks, long tail-only matches, metadata-only hits,
cross-source duplicates, and artifact-heavy archive headers. The harness runs compact,
JSON, and full output across `all`, `archive`, and `local` source selections for common,
rare-tail, and no-match queries, captures output bytes, and prints phase medians for
imports/root resolution, archive loading, local loading, matching, rendering, elapsed
time, and peak memory. Use smaller counts while iterating, for example:

```bash
just bench-prompt-search --archive-count 100 --local-count 150 --runs 1
```

## Plugins Catalog Scale

Measure the Updates tab's Plugins rows (and the shared fetch/enrich paths behind them)
at 10 / 250 / 1000 / 2000 synthetic catalog entries:

```bash
just bench-plugin-catalog-scale
```

That runs the slow pytest benches. They print p50/p95/max tables and enforce the
fetch/enrich _operation-count_ curves (page count, O(installed) eager PyPI fetches, and
an enrich catalog walk that stays linear in `n` instead of rescanning the catalog once
per fetched miss) plus filter-keystroke and j-press p95 under 16 ms at n=2000.
`just plugin-catalog-scale-check` is the CI regression floor: live enrich/fetch/
truncation gates plus the committed TUI p95 ceilings in
`tests/perf/baselines/plugin_catalog_scale_baseline.json`. The filter fixture holds the
match count at 100 rows (10 at n=10) so the keystroke curve does not invert with catalog
size.

```bash
just plugin-catalog-scale-check
pytest -s -m slow tests/ace/tui/bench_plugins_catalog_scale.py
pytest -s -m slow tests/perf/bench_plugin_catalog_scale.py
python -m tests.perf.bench_plugin_catalog_scale --write-baseline
SASE_PLUGIN_CATALOG_SCALE_WRITE_BASELINE=1 pytest -s -m slow \
    tests/ace/tui/bench_plugins_catalog_scale.py
```

## TUI startup attribution

Capture the sase-132 baseline (quiet/busy loader benches, traced live startups,
importtime) with:

```bash
.venv/bin/python tests/perf/capture_tui_startup.py all --output-dir ~/.sase/perf
```

Individual steps and the jq recipes live in `docs/contribute/perf-runbook.md` under
[Attributed startup capture (sase-132.1)](../../docs/contribute/perf-runbook.md#attributed-startup-capture-sase-1321).
Label each bench from the script's `host_state` (`quiet` vs `busy`). Startup-window
contention is `startup_window=true` on `tui_trace.jsonl` spans.

## Admin Center First Paint

Measure `#` dispatch through the painted, home-first SASE Admin Center under both empty
and populated config/project fixtures:

```bash
pytest -s -m slow tests/ace/tui/bench_admin_center_open.py
```

The benchmark prints p50/p95/max tables and asserts only structural invariants (zero
concrete panes and no fixture-scaled home work), not a flaky wall-clock budget. Compare
the reported rows from the same machine and checkout.

## Artifacts Sub-Tab First Paint

Measure, per Artifacts sub-tab (Agent, Bead, Plan, File), the split between
snapshot-load, query-index build, and what a default `limit:100` blank-query view
actually costs today, over a live-scale synthetic corpus:

```bash
just install-venv
.venv/bin/python -m pytest -s -m slow tests/perf/bench_artifacts_first_paint.py
```

Prints a p50/p95/max table per pane per phase and asserts only structural invariants (no
tight wall-clock budgets, per `tests/ace/tui/bench_admin_center_open.py`'s style) —
including whether each pane's first paint already short-circuits past the full query
index. Pair with the repaired `bench_agent_catalog.py` (see below) when investigating
Agent pane regressions, since both fixtures share the same synthetic registry corpus.

The corpus shape is live-scale synthetic data matching the `sase-tt` baseline: 12,525
agent registry names, 4,346 beads, 1,900 archived plan files, and 8,099 file rows. The
Agent fixture also writes a real synthetic artifact tree and dismissed summaries so
registry revalidation and owner-existence checks stay represented.

Certified on 2026-08-25 from this checkout:

| Pane  | Corpus | Baseline first paint |    Target | Measured first-paint p50 | Measured first-paint p95 | p50 vs target | p95 vs target |
| ----- | -----: | -------------------: | --------: | -----------------------: | -----------------------: | ------------- | ------------- |
| Agent | 12,525 |            ~3,100 ms | <= 400 ms |                171.22 ms |                311.65 ms | met           | met           |
| Bead  |  4,346 |            ~2,500 ms | <= 700 ms |                631.20 ms |                786.34 ms | met           | over          |
| Plan  |  1,900 |            ~2,500 ms | <= 400 ms |                239.33 ms |                449.52 ms | met           | over          |
| File  |  8,099 |              ~800 ms | <= 500 ms |                 39.75 ms |                 41.63 ms | met           | met           |

The `sase-tt` targets are median targets: every pane met its target at p50, and Bead and
Plan sit above it at p95 on a five-sample run. Judge a change by p50 against the numbers
above and treat a p95 move as a signal to re-run with more samples, not as a gate. The
epic accepted the p95 spread rather than chasing it, because Bead's floor is three Rust
bead reads and Plan's is a bounded archived-plan scan.

The 2026-08-25 land re-run of the same bench measured Agent 169.30 ms p50 / 298.75 ms
p95, Bead 661.78 / 704.10, Plan 202.43 / 364.32, and File 31.21 / 32.56 -- same picture,
and the run-to-run spread on Bead and Plan is itself worth about 10% of the target.

The same verification run reported Agent background query-index build p95 1,427.12 ms,
inside the epic's "available within ~1.5s after first paint" target. Re-run the repaired
agent catalog bench with:

```bash
.venv/bin/python -m pytest -s -m slow tests/perf/bench_agent_catalog.py
```

On 2026-08-25 it passed both variants: real-source median 157.82 ms and no-real-source
median 149.44 ms over the 12,525-name synthetic registry.

## Artifact-link index parity baseline

Capture current chip, target, and Patch-projection outputs plus CPU/wall timings before
replacing `_build_link_index` / `artifact_link_edges`. The sanitized oracle lives at
`tests/ace/tui/fixtures/artifact_link_parity/`. The reusable helper is
`tests/perf/artifact_link_index_bench.py`.

```bash
.venv/bin/python -m tests.perf.artifact_link_index_bench write-fixture-goldens
.venv/bin/python -m tests.perf.artifact_link_index_bench capture \
    --project gh_sase-org__sase --output-dir /tmp/artifact-link-parity
.venv/bin/python -m tests.perf.artifact_link_index_bench measure \
    --aggregate /tmp/artifact-link-parity/aggregate.json \
    --patches /tmp/artifact-link-parity/patches.json
.venv/bin/python -m tests.perf.artifact_link_index_bench compare \
    --expected /tmp/artifact-link-parity/expected_chips.json \
    --actual /tmp/after/expected_chips.json
```

Load a saved aggregate with `load_saved_aggregate` after `sase artifact read`; do not
open the live sidecar copy. `measure_snapshot` records input-load time separately from
cold `_build_link_index`, eager `by_ref` consumption, selected chip/target queries, full
Patch projection, and warm `link_index_for_snapshot` reuse. If no nonempty real
aggregate exists, `build_synthetic_scale_rows()` builds a 45k-row stand-in and must not
be labeled real-data parity.

Artifact-link aggregates are already loaded on the Agent snapshot path through
`load_artifact_links_snapshot(project)`, but the pane benchmark does not break that cost
out. Record it separately when changing relation or artifact-link facets:

```bash
.venv/bin/python - <<'PY'
import statistics
import time

from sase.ace.tui.relations.artifact_links import _CACHE, load_artifact_links_snapshot

runs = []
row_count = 0
errors = 0
for index in range(7):
    _CACHE.clear()
    start = time.perf_counter()
    snapshot = load_artifact_links_snapshot(None)
    elapsed = (time.perf_counter() - start) * 1000
    if index > 0:
        runs.append(elapsed)
    row_count = len(snapshot.rows)
    errors = len(snapshot.errors)

print(f"artifact_links rows={row_count} errors={errors}")
print(
    "cold_load_ms "
    f"count={len(runs)} median={statistics.median(runs):.2f} "
    f"p95={sorted(runs)[round(0.95 * (len(runs) - 1))]:.2f} max={max(runs):.2f}"
)
start = time.perf_counter()
snapshot = load_artifact_links_snapshot(None)
print(f"cache_hit_ms={(time.perf_counter() - start) * 1000:.4f} rows={len(snapshot.rows)}")
PY
```

On 2026-08-25, this machine's aggregate held 185 rows with zero errors; cold load median
was 6.38 ms, p95 6.54 ms, and max 6.54 ms. The immediate cache-hit probe measured 4.8130
ms for the same 185 rows. This is the baseline to re-check when artifact-link facet
joins are added to `agent_catalog_query_entry`.

## Agent Artifact Startup

Use this recipe when changing `sase tui` startup loading, dismissed archive queries,
revive, run-log loading, or artifact-index rebuilds.

Capture cold-process timings from a checkout with the same `HOME` and artifact tree the
user normally runs:

```bash
just install-venv
.venv/bin/python - <<'PY'
import time

from sase.ace.tui.actions.agents._loading_helpers import load_agents_from_disk_with_state
from sase.ace.dismissed_agents import load_dismissed_agents, load_dismissed_bundles
from sase.ace.tui.modals.agent_run_log_modal import _load_agents_for_cl

def timed(label, fn):
    start = time.perf_counter()
    result = fn()
    elapsed = time.perf_counter() - start
    size = len(result) if hasattr(result, "__len__") else "n/a"
    print(f"{label}: {elapsed:.3f}s ({size})")
    return result

dismissed = timed("load_dismissed_agents", load_dismissed_agents)
timed("load_agents_from_disk_with_state", lambda: load_agents_from_disk_with_state(dismissed))
timed("load_dismissed_bundles(all)", load_dismissed_bundles)
timed("run_log_open(sample)", lambda: _load_agents_for_cl("replace_with_cl_name"))
PY
```

For revive modal checks, run the same process and time
`load_dismissed_bundles({raw_suffix})` for a parent workflow suffix with known
`__c{idx}` child bundles. For index work, capture full rebuild wall time and a second
query immediately after rebuild so the cold rebuild and warm lookup costs are visible
separately.

## Agent Load Tiering

Measure the `sase-zu` Agents-tab load paths against a synthetic artifact archive:

```bash
just bench-agent-load-tiering
just bench-agent-load-tiering --artifact-count 500 --runs 1 --warmup 0
```

The default fixture writes about 13,000 real artifact directories, rebuilds the SQLite
agent artifact index once, then reports p50/p95/max wall time for the authoritative
source scan, the raw index-facade probes (`index_bounded`/`index_full_history`, which
use a harness-chosen freshness), and the real `load_tiered_agents` production entry
point (`production_bounded`/`production_full_history`, which forces the same
`revalidate` freshness and query-pushdown compilation the TUI uses). The shared oracle
lives in `tests/perf/agent_load_tiering_harness.py` and is also covered by fast smoke
tests with a small within-window corpus; the production-path diagnostics that reproduce
known sase-zu audit defects live in
`tests/test_agent_load_tiering_production_oracle.py`.

## Pager

Measure the `sase-1es` pager against a deterministic synthetic corpus over the 500 / 2k
/ 20k / 100k line ladder:

```bash
just bench-pager
just bench-pager --cases code-sparse,log-dense --max-lines 2000 --no-cold
just bench-pager --cases markdown --ladder 500,2000 --output /tmp/pager-bench.json
```

Each case runs in a fresh subprocess with a per-case timeout (`TIMEOUT` is reported,
never hung) and records document build, headless mount to first paint at 120x40,
syntax-overlay publish, per-key CPU, peak RSS, and a dismissed-view leak probe, plus a
trivial-app floor so CPU numbers read both raw and above the floor. Cold-path probes
(`-X importtime` for the pager entry points, `pager --plain` wall time, a pty first
paint) run in the parent process. The corpus generator is
`tests/perf/_pager_bench_corpus.py`; the harness is `tests/perf/bench_pager.py` (slow).
`test_pager_bench_smoke.py` is the fast non-slow smoke test that runs the smallest case
end to end.

Baseline numbers are not committed: shared-host timing is noisy. Later `sase-1es` phases
rerun the relevant cases and record before/after numbers in their bead notes; the final
before/after table lives on bead `sase-1es.8`. The performance model is documented in
`docs/reference/tui/pager.md` ("Performance") with the bench recipe in
`docs/contribute/perf-runbook.md` ("Pager bench"). The committed regression gates are
regular tests: dismissed-view release in `tests/pager/test_view_leak.py`, and the
strip-cache bound plus the 20k-line `tracemalloc` ceiling in
`tests/pager/test_perf_gates.py`.

## Prompt keys (`<space>` / `<ctrl+n/p>`, epic `sase-1ex`)

Key-to-paint samples for the prompt keys (actions `prompt_space`, `prompt_cycle_ctrl_p`,
`prompt_cycle_ctrl_n`) flow through the same `SASE_TUI_PERF=1` JSONL harness as the j/k
benches. Run the slow bench for the full matrix and one paint+handler table:

```bash
pytest -s -m slow tests/ace/tui/bench_prompt_bar_keys.py
```

`tests/ace/tui/test_prompt_key_perf_smoke.py` is the fast non-slow smoke test that runs
the smallest case end to end, and `tests/ace/tui/_prompt_key_io_probes.py` is the
main-thread I/O probe helper the `sase-1ex` structural tests assert zeros through. See
the "Prompt keys" recipe in `docs/contribute/perf-runbook.md`, including its "Final
results" table. Baseline numbers are not committed: the final before/after table lives
on bead `sase-1ex.12` and in the runbook.
