---
title: "Footprint"
description: "Local usage census recording, its privacy limits, and the mode switch."
---

# Footprint

Footprint records a local census of allowlisted SASE features so you can see which
surfaces you use.

## What Footprint records

The CLI recorder appends one line per process to
`$SASE_HOME/footprint/spool/YYYY-MM-DD.jsonl` (default root: `~/.sase`). A record
contains:

- A catalogued command ID, or `cli:~other` for an unknown command.
- Up to 16 option destination names for the selected command. It records names such as
  `json`, never values passed to options.
- An actor (`human`, `agent`, `automation`, or `unknown`) and a source such as `cli`,
  `editor`, `chat`, or `auto`.
- An outcome (`ok`, `error`, `usage_error`, `help`, or `cancelled`), a count, elapsed
  milliseconds, the local calendar date, and the SASE version.

The spool uses private local files and is folded into a local daily ledger by the hourly
`footprint_fold` housekeeping job. A full daily file stops accepting CLI records after
32 MiB; a small drop record reports skipped lines when space remains.

## What it never records

Footprint does not store command arguments, option values, prompts, free text, paths,
project names, usernames, hostnames, process IDs, or session IDs. Custom plugin names
collapse to one `plugin:~third_party` ID. Actor and source are closed enums, not
identity strings.

Pytest runs are excluded by default. Set `SASE_FOOTPRINT=test` only for isolated
recorder tests; those writes pass the SASE pytest state-write guard.

## Turning it off

Run `sase footprint mode off` to stop recording new CLI hits. Run
`sase footprint mode local` to resume. With no mode file, the effective mode is `local`.

`SASE_FOOTPRINT=off` disables recording for one process and takes precedence over the
mode file. `sase footprint mode` prints the effective mode and a short disclosure. The
mode switch does not delete records already in the spool.

## Status and clear

Run `sase footprint status` to see the effective mode, privacy summary, first recorded
day, ledger size, spool backlog, catalog revision, seven-day coverage, and any dropped,
torn, or unknown-ID records. Status folds pending spool data when the last fold is more
than ten minutes old. Use `-f json` for the ledger status wire data.

Run `sase footprint clear` to remove the ledger and spool. The command asks for
confirmation; pass `-y` to skip the prompt. Clearing advances a generation number so TUI
counts buffered before the clear are discarded. The recording mode stays as set.

The hourly `footprint_fold` job ingests a changed catalog, folds pending spool lines,
applies spool retention, and prunes old daily aggregates. After a successful fold it
also refreshes derived rows from macro launch history, skill-use counts, the current
config-override snapshot, and AXE cycle telemetry. Each source is recomputed
idempotently; a failure in one source leaves that origin's previous rows intact.
`sase doctor` warns when local recording has unfolded spool bytes older than three days.
The first fold that stores records adds one disclosure notification to the inbox.

## History backfill

`sase footprint backfill` is a one-shot, local-only import of timestamped `sase` lines
from zsh extended history (`$HISTFILE` or `~/.zsh_history`). It is never automatic. The
command prints a per-command preview and asks for confirmation (`-y` skips the prompt).
It keeps command and option IDs only, discards the source lines, skips untimestamped
entries, and replaces the previous `derived.history` origin on re-run. The file it reads
still contains everything else you type.

## Merging machines

To review usage from two machines together, export on one and import on the other:

1. `sase footprint export -o week.jsonl` on the first machine.
2. Copy `week.jsonl` to the second machine.
3. `sase footprint import week.jsonl` on the second machine.

`sase footprint export -p` prints exactly the bytes `-o` would write, so you can inspect
a pack before sharing it. Each run mints fresh nonces. Use `-w N` to export only the N
most recent complete weeks.

Packs are weekly, bucketed (`1 | 2-5 | 6-20 | 21+`), and built-in IDs only: no custom
names, config values, option IDs, or plugin names, and no identity (no paths, hosts,
users, projects, or sessions).

Import is replace-all: it replaces the previous imports, so re-importing never double
counts. Usage days merge as `min(7, local + imported)` per week (an upper bound, erring
toward keeping), and observed days merge as `max(local, imported)` (a lower bound,
keeping the candidate gate conservative). Dead paths, friction, and coverage stay local.
Reports and cards with imports show `+N imported packs (imported YYYY-MM-DD)`.

## Reading the report

Run `sase footprint list` to report the ledger through one of nine lenses, and
`sase footprint show <id>` for the evidence card behind one feature or area. Both fold
pending spool data first when the last fold is more than ten minutes old, so the report
never goes stale by more than one fold interval. Bare `sase footprint` delegates to
`list`. Pick the lens with `-l/--lens`, the actor scope with `-a/--actor` (`you` shows
your use, `agents` and `automation` show theirs, `everyone` shows all use), and the
window with `-r/--range` (`today`, `yesterday`, `Nd`, `Nw`, or `all`). The default is
`60d`. Use `-f/--format json` for the report wire or `-f/--format markdown` for a
compact, agent-ready table with the evidence sentence and IDs in backticks.

Footprint commands use the host's local date, which can differ from the configured
Statistics timezone. `today` is equivalent to `1d`. `yesterday` selects the previous
calendar day. Both filter local daily records to the selected day. Imported packs
contribute totals for each overlapping week, so their use cannot be isolated to one day.

An area card (`sase footprint show cli.bead`) has no evidence state of its own. It
reports how many of the area's features were used, by which actor, over which window,
and across how many observed active days, then the recency buckets and the largest
unused features.

The lenses are:

- `map`: one row per area with a proportional hot-to-cold heat strip, used/total, and
  the share used. A `◂` marker flags areas below 25%.
- `cold`: deletion candidates: zero use by anyone, gate met, unprotected, and undecided
  (or snooze expired), hottest carrying cost first.
- `fading`: used before the last `fading_days`, nothing since.
- `agent-only`: used by agents, never by you.
- `dead-paths`: bound TUI keys never pressed, though the feature was used another way
  such as the palette, and zero-use options whose command was used. Pressing a key
  inside a prefix mode counts as pressing it.
- `friction`: `(usage_error + help) / total ≥ 0.25` with at least 3 hits.
- `hot`: top 50 by days used, with CLI time spent.
- `coverage`: measured and active days per surface family, plus torn, dropped, and
  unknown-ID counts.
- `decisions`: every local review decision with its current evidence.

Each feature is in exactly one evidence state:

- `used`: at least one record in the window for the lens's actor scope.
- `no_recorded_use`: zero use, gate met, unprotected: a candidate.
- `rare_by_design`: zero use but overlay-protected (recovery, safety, bootstrap, or
  infra): shown with a lock-like glyph, never a candidate.
- `too_new`: the gate is not met (under 60 days in the catalog or under 30 observed
  active days, excluding a 3-day calibration window). When recording for a feature was
  broken and then fixed, its 60 days restart on the day of the fix, because earlier use
  may be missing.
- `not_measured`: a lack of recorded use says nothing about this feature, so it is never
  a candidate. Either its surface family has no measured day in the window, or its use
  cannot be seen: a scheduler job has no run counter (its routine does), and a setting
  you never override may still be in use through its default.
- `retired`: no longer in the latest catalog revision.

The candidate gate needs at least 60 days in the catalog and 30 observed active days on
the relevant surface. The header chip reads `PREVIEW 12/30 active days` (amber) until
the gate is met, then `READY`. An amber qualifier marks incomplete evidence (dropped or
torn days in the window). A zero is neutral grey, never red; red is reserved for
collector faults. Every evidence sentence states its denominator, for example "No
recorded use by you across 41 observed active days."

The sentence also says why a feature cannot be judged yet, for example "Too new for
review: tui:tasks counts from 2026-12-13, when its recording was fixed."

Record review decisions with
`sase footprint decide <id> {keep,later,cut,clear} [-r/--reason]` (reasons:
`rare_by_design`, `safety`, `agent_facing`, `api_contract`, `other`). A decision is
metadata on top of the evidence state; `later` snoozes 30 days and then re-enters Cold.

## What counts as you

`-a you` counts `human` records: anything you start from a terminal, in the TUI, or from
an editor or chat client. A few cases are less obvious:

- **Commands the TUI runs for you in your terminal count as yours**, such as a `sudo`
  prompt or `sase bead work`. So does a TUI restart. You started them.
- **Macros count for whoever launched the agent.** Macros in a prompt that an agent
  launched count as `agent`. Macros in a prompt that SASE generated, with no agent
  behind it, count as `automation`. All others count as yours, including launches
  recorded before SASE tracked where a prompt came from.
- **Setting overrides always count as yours.**

Who used a feature never affects the Cold lens: use by anyone keeps a feature off it.

## Reviewing in the TUI

Open Admin Center → Statistics → Footprint for the same report with drill-down. In
Statistics, press `v` or `0`, type `cold`, and press Enter to select Footprint (it opens
on its current lens—Map initially—and `g` cycles to Cold). The header shows the actor,
window, observed active days, and a `PREVIEW` / `READY` chip; tiles jump to the Map,
Cold, and Agent-only lenses. `g` cycles the nine lenses, `a` cycles the actor scope, and
`t` / `T` cycle the shared range presets (the report default is `60d`). `enter` drills
from the Map into an area, `backspace` returns, `/` finds a feature, and `y` copies its
ID. `k` opens the keep-reason picker, `l` snoozes, `x` marks for cut, and `u` clears the
decision. `F` launches the `#footprint_review` agent in the configured review project to
turn cut decisions into deletion task beads and keep decisions into overlay reasons.

Related: [`sase footprint`](cli/footprint.md) ·
[Environment variables](environment-variables.md).
