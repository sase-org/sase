---
title: Bead triage
description: How bead dependencies, follow-ups, corroboration, and snoozes are handled.
---

# Bead triage

This page lists the rules for task review, dependencies, launches, and follow-ups.

## Standalone Task Workflow

Ordinary tasks start as drafts. [Flag tasks](bead-lifecycles.md#flag-bead-lifecycle)
have a separate review process.

```
open (draft) ──mark ready──▶ ready (triage) ──launch──▶ in_progress ──close──▶ closed
                                  │
                                  └──close with reason──▶ closed (canceled)
```

### Draft

The `/sase_new_task` skill checks for duplicate work and related in-progress epics
before creating a task.

```bash
sase bead create -T 'task(bug)' -t "Remove the compatibility shim" \
  -w "The new parser has shipped and the old path is still imported" \
  -d "Verify callers and remove the old path." \
  -z medium -f location=src/compat.py -f repro='old path still imported'
sase bead note <task-id> "Found while landing the current change"
sase bead dep add <task-id> <blocking-bead-id>
```

New tasks start `open`. Editing a draft's title, description, notes, references,
dependencies, optional model, or required size does not trigger a triage notification.

### Ready status

Marking a task `ready` offers it for review.

```bash
sase bead update <task-id> --status ready
sase bead ready
```

`sase bead ready` lists tasks with status `ready` and no
[active blockers](#dependencies). Adding a blocker hides the task from this list without
changing its status. Closing or removing the last blocker restores it.
[Approved launch](bead-approved-launch.md) is a separate path for `open` tasks with a
grant on the current host.

### Scheduled review

Every five minutes by default, the scheduler scans enabled non-home projects. An
unblocked `ready` task qualifies for a `TaskTriage` gate once it has enough
[independent `+1` reports](beads.md#per-type-triage-bar). The task type sets the
threshold. For untyped or unregistered tasks,
[`bead.task_triage.min_plus_ones`](../config/automation-behavior.md#bead) applies. Below
the threshold, the task stays visible in `sase bead ready`, but the next scan cancels
its pending triage gate and dismisses the notification.

The preview shows the task title, description, and notes. When the task type declares
[section fields](../../contribute/plugin-api.md#task-type-plugins), each one appears
under its own heading above the description. Snooze previews do the same.

- **Launch** (default) reuses an active launch for this task. Otherwise it checks for
  blockers and submits a background [proc](../glossary.md#proc) running
  `sase bead work <task-id> --yes-to-all`. Only a new launch receives your feedback. The
  proc continues after you exit the client and appears in `sase proc list` and the
  [Admin Center's Procs tab](../tui/procs-tab.md).
- **Close** requires feedback and records it as the reason for
  [canceling the task](bead-lifecycles.md#canceling-a-bead).
- **Snooze** requires a [wake time](#snoozing-a-task-bead) and accepts an optional `+N`
  threshold and reason.

A blocker added after the gate opens leaves it pending. If you choose **Launch**, SASE
records the decision before checking for blockers. A blocked submission names the
dependencies. Once they close or you remove an incorrect dependency with
`sase bead dep rm <task-id> <blocking-id>`, the failed launch can be resumed.

The scheduler keeps at most one pending gate per task. A launch in flight or a live
worker suppresses a replacement. See
[Task triage notifications](../automation/notification-types.md#task-triage-notification)
for cancellation and replacement rules.

### Worker launch

A direct launch with `sase bead work` bypasses scheduled review.

```bash
sase bead work <task-id> --dry-run
sase bead work <task-id> --yes
```

A direct launch accepts `open`, `ready`, or recoverable `in_progress` task beads. It
rejects `claimed`, `snoozed`, and `closed` tasks. Active blockers cause exit 2 with a
message naming the blockers and `sase bead dep rm`. For an unblocked `in_progress` task
assigned to a live agent, the command succeeds without a second launch. If the assignee
is stale, SASE requests cleanup confirmation before reusing the task's agent name.
`--yes` skips the launch prompt. `--yes-to-all` also skips the cleanup prompt.

The default worker takes the task ID as its name. Its model comes from the task's
explicit `model` or its size, with `@small` as the fallback. The `large` and `xlarge`
sizes add `#plan`. A [`bob` task with a `sase_block` field](bead-work.md#task-launches)
can select a different model or launch a group of agents (a swarm). The swarm macro
assigns the task to one member, which can be the planner.

Before starting any agents, SASE commits the `in_progress` status and assignee. If that
checkpoint or the launch fails before any agent starts, SASE tries to restore the prior
status and assignee. After a partial launch, SASE stops the agents it started and keeps
the assignment for recovery.

### Completion

The default `#bd/work_task` macro receives the task ID and asks the worker to read the
bead, do the work, and close it with a verification note. The worker must read
[changes to the bead](bead-changes.md) and record any required
[return](bead-cli-records.md#sase-bead-return-id) or [answer](beads.md#required-answers)
before requesting closure as `done`. With `bead_action` set to `close`, the
[commit finalizer](../config/finalizers.md#assigned-beads) can also close the task after
a successful primary repository commit or PR.

## Snoozing a Task Bead

An `open`, `ready`, or already `snoozed` task can be deferred.

```bash
sase bead snooze <task-id> -u 3d
sase bead snooze <task-id> -u 2h -r "waiting on the upstream fix"
sase bead snooze <task-id> -u 7d -p 2
sase bead snooze <task-id> --cancel
```

A snooze sets the status to `snoozed`. The required `-u/--until` takes a positive
duration such as `30m`, `1h30m`, or `3d`, or a future ISO-8601 timestamp. The optional
`-r/--reason` records the reason for deferral.

- **Wake time.** On its next scan, the scheduler creates a muted
  [`BeadSnooze` notification](../automation/notification-types.md#snoozed-task-notification)
  in the [Snoozed tab](../automation/notifications.md#tabs-and-ordering). At the wake
  time, the notification returns to the Beads panel with **Close**, **Ready**, and
  **Snooze** options. The timer alone leaves the task `snoozed`.
- **Additional reports.** With `-p/--plus-ones N`, reaching `N` more independent `+1`
  reports moves the task directly to `ready` and adds a note. The next scan cancels the
  wake gate and checks whether the task qualifies for triage.
- **Cancellation.** `--cancel` takes no other snooze options. It clears the snooze and
  moves the task to `ready` immediately, even if it was originally `open`. It adds no
  note.

Every successful snooze (including a re-snooze) appends one attributed note recording
the wake time, the deferral length, any `+1` target, and the reason, in the same store
mutation that sets `status: snoozed`. This is what preserves the "why and until when"
after a wake clears the snooze record — `sase bead show` only renders the `SNOOZE` block
while the bead is still snoozed, so the note is the only place a past deferral's
conditions survive. For example:

```text
[2026-08-07T13:21:54Z · bryanbugyi34@gmail.com] Snoozed until 2026-08-10T09:21:53-04:00 (in 3d). Reason: waiting on the upstream fix
```

The **Snooze** option on either gate accepts the time and optional target on one
`duration` line, such as `3d +2`. Optional feedback supplies the reason.

`status:snoozed` and `-status:snoozed` work as query and filter tokens like any other
status. The default bead-list filter (`-status:closed`) does **not** hide snoozed beads:
a snoozed task is still live work the user chose to defer, not a black hole.
`sase bead list --status snoozed` / `sase bead search --status snoozed` filter to just
those beads.

Beads-pane query property values also accept `*` wildcards: `id:<epic-id>.*` lists an
epic's phases (see [Wildcards](../query-language.md#wildcards)). `sase bead search` is
not a property query: its argument stays a literal substring (or `--regex` pattern).

## Task Corroboration (+1)

`sase bead +1` records one additional independently attributed report of the same
actionable task. It is evidence, not a generic vote: duplicates share the same
underlying defect/root cause or desired remediation, rather than merely a subsystem or
similar symptom.

```bash
sase bead +1 <task-id> --note "<independent reproduction and impact>"
sase bead +1 <task-id> --note "<independent evidence>" --ref <artifact-ref>
```

The note is required, artifact refs are repeatable, and `--author` supports explicit
attribution. Each reporter counts at most once, and the task creator does not count as
an additional reporter; a retry is an unchanged no-op that points the reporter to
`sase bead note` for supplementary evidence. The evidence entries—not a mutable
counter—derive the visible total and machine-readable `plus_one_count`.

On a [standing task](standing-tasks.md) or its scheduler run, SASE records the evidence
and keeps the current status. The following promotion rules apply to ordinary tasks.

Adding new evidence to an `open` draft atomically promotes it to `ready`. A closed task
reopens and promotes only when the reporter's observation window starts strictly after
the current close. SASE CLI callers derive that window from the current agent's
`agent_meta.json` `run_started_at`; human callers and `--verified-after-close` use the
current instant. Non-CLI callers that omit `observed_since` preserve the default
closed-task reopen behavior.

If the report was already in flight before the close, the evidence is still recorded but
the close remains standing. The command prints that the reopen was withheld, appends a
durable note naming the standing close, and surfaces the entry as post-close evidence.
Use `--verified-after-close` only for an actual reproduction on a tree that already
contains the close. A `claimed`, `ready`, `in_progress`, or `snoozed` task keeps its
existing status behavior. The same mutation attaches normalized artifact refs, and
plan/phase targets are rejected without writing.

## Close History

A bead remembers how it was closed even after a later reopen undoes that close. The
_current_ close, when a bead is closed right now, stays exactly where it has always
lived: the flat `closed_at`, `close_reason`, and `resolution` fields. `close_history` is
strictly the past — an append-only, oldest-first list of close episodes that have since
been undone. This applies to every bead type, including flag-typed task beads, not just
ordinary tasks: non-task beads are reopened by `sase bead open` and by epic work
preclaims, and "why was this closed before?" is the same useful question there too.

Each record captures one undone close:

| Field          | Description                                                |
| -------------- | ---------------------------------------------------------- |
| `closed_at`    | When the archived close happened                           |
| `close_reason` | The free-text reason recorded on that close, if any        |
| `resolution`   | `done`, `canceled`, or `superseded`, if recorded           |
| `reopened_at`  | When the close was undone                                  |
| `reopened_via` | `plus_one`, `open`, `update`, or `epic_preclaim`           |
| `reopened_by`  | Who reopened it, populated only for `plus_one` (see below) |

A record is created whenever a closed bead leaves `closed`: a qualifying fresh
`sase bead +1` on a closed task (`plus_one`), `sase bead open` (`open`),
`sase bead update --status` moving a bead away from `closed` (`update`), and an epic
work preclaim relaunching a phase or epic whose status is closed (`epic_preclaim`).
Stale post-close `+1` evidence is retained on the still-closed task and does not archive
the current close into history. Reopening a bead that was never closed adds no record. A
bead closed, reopened, and closed again accumulates one record per undone close;
`sase bead show` renders them newest first.

`reopened_by` is populated only for `plus_one` reopens, because `add_task_plus_one` is
the one reopen path whose event actor is genuinely the agent that ran the command —
`sase bead close`/`open`/`update`'s mutations currently attribute their events to the
bead's creator rather than the acting agent, which is a separate, known defect.
Recording a `reopened_by` from those paths would confidently print the wrong name, so it
is left unpopulated there instead.

Because the canonical event log records every close and reopen, the reducer
automatically recovers close reasons lost during a reopen (for example, on the next
mutation or with `sase bead doctor --fix-projection`) — no backfill script is needed.

Every surface that shows a bead's status also shows its reopen history:

- The `↺N` badge sits next to the `+N` corroboration badge on `sase bead show`,
  `sase bead list`, `sase bead ready`, `sase bead blocked`, `sase bead search` rows, the
  sase's TUI beads pane, and the generated bead page lineage roster.
- A closed task with stale post-close evidence shows a `+1 after close` badge next to
  its normal `+N` corroboration badge; the same post-close marker appears in sase's TUI,
  generated bead pages, and task-triage previews.
- `sase bead show --format full` renders a `PREVIOUSLY CLOSED` section — placed where
  `RESOLUTION` sits, above `DESCRIPTION` — with one entry per record, newest first, and
  the `+1 EVIDENCE` entry that reopened the bead marked with `↺ reopened this task`.
- `sase bead show --format json` (and other JSON-emitting bead commands sharing the same
  issue schema) include `close_history` on the issue object. Each `plus_one_evidence`
  entry carries `observed_since` when provenance was provided, a derived
  `recorded_after_current_close` boolean for post-close evidence, and a derived
  `reopened_bead` boolean for the `+1` entry that actually reopened the task.
- `sase bead search` indexes archived close reasons, resolutions, and timestamps, so a
  reason recorded before a reopen is still findable.
- sase's TUI beads pane shows the `↺N` badge on list rows, a "Previously closed"
  property and a `## Previously Closed` body section in the detail pane, and a
  `has:reopened` filter label.
- Generated bead pages render a `## Previously Closed` section and a `**↺ Reopened:**`
  primary fact.
- The `TaskTriage` gate preview — the highest-value surface, since **Launch** is its
  default decision — renders one `> [!WARNING]` callout per record above the
  description, newest first, and adds the `↺N` badge to its notification note. A typed
  task's preview also includes a `**Task type:**` fact in the metadata block above
  `## Description`, for example `**Task type:** ≈ \`flake\``.

## Dependencies

Dependencies are one-way relationships: issue A **depends on** issue B. Every edge
records the source issue, the target issue, when the edge was added, and who added it.
An issue is:

- **Blocked** if it has at least one dependency with status `open`, `claimed`, `ready`,
  `snoozed`, or `in_progress`.
- **Unblocked** otherwise. Closed or missing dependencies do not block work.
- **Shown by `sase bead ready`** if it is an unblocked task with stored status `ready`.

A bead that a [run](beads.md#runs-on-a-bead) works on depends on that run, so it stays
out of triage until the run closes.

`sase bead dep list` prints the forward `DEPENDS ON` view, the reverse `BLOCKS` view, or
both, including the edge's provenance in `--format full`. `sase bead dep tree` walks the
same graph when a one-level detail view is not enough. Removing a dependency appends a
`dependency_removed` event rather than editing or erasing the original add event, so
history keeps both the mistake and its correction.

## Discovered Follow-Up Capture and Triage

Unless a prompt forbids bead creation, agents should run `/sase_new_task` for useful
work discovered outside their current scope. The skill searches every task status and
all in-progress epic plans before allowing a new task:

```bash
sase bead create -T 'task(flake)' -t "Fix flaky integration test" \
  -w "The retry test flakes under parallel pytest" \
  -d "Found while working on the current change." \
  --size small -f node_id=tests/retry.py::test_retry -f evidence='failed then passed'
sase bead update <task-id> -s ready
```

For a semantic duplicate, the skill uses `sase bead +1` and does not create a task. When
an in-progress epic credibly caused the issue—not merely shares its topic—the skill
records a `DISCOVERED ISSUE:` note on that epic and does not create a task. Both records
are made when both cases apply. Only a genuinely distinct issue becomes a sized draft.

Duplicate detection is not text search alone: the skill also sweeps
`sase bead list --type task --since 1w --status all` before drafting, because a
duplicate filed hours ago by another agent often shares no term with your query. If the
closest match is a closed task whose close reason declares it retired and forbids `+1`
(a "retired umbrella"), the skill does not corroborate or reopen it — it routes the
reporter to a new, node-specific task bead instead, then records a typed `related`
artifact link back to the retired umbrella.

The task stays `open` while its title, description, size, model, references, and
dependencies are drafted. Marking it `ready` proposes it to the project owner. The
`bead_task_triage` job scans enabled projects every five minutes and raises one
human-only `TaskTriage` gate per unblocked ready task bead that has accumulated at least
its [effective `+1` bar](beads.md#per-type-triage-bar) — its task type's own
`triage.min_plus_ones`, or
[`bead.task_triage.min_plus_ones`](../config/automation-behavior.md#bead) for an untyped
or unregistered type. The [triage rules](#standalone-task-workflow) also apply when a
blocker appears or the threshold changes. The compact `<bead-id> — <title>` notification
lands in the `Beads` panel. Every gate whose subject is a typed task bead also carries a
type chip (glyph + slug) and a second note with the compact typed facts line. The
Markdown preview's metadata block includes a **Task type** fact such as
`**Task type:** ≈ flake` next to **Size** and **References**. The filing agent travels
with the gate into its Markdown preview when that attribution is known. The job records
pending gates so later scans do not repeat the notification, defers re-gating while that
task bead's detached launch is still in flight, and uses a new deterministic generation
if the same task becomes ready again or its pending gate needs a presentation refresh.

A refresh happens only when something the gate renders changes, such as a new `+1`, an
edited description or note, or new references. Editing a field the gate does not show
never refreshes it; a flag-removal gate, for example, ignores `+1` evidence and close
history. The refreshed gate takes over the pending gate's notification row in place, so
the inbox keeps one row per bead and gate kind. A refresh never toasts, rings, or marks
the row unread, and a dismissal or notification snooze survives it. A new unread row
appears only when the gate kind changes (a snooze or a wake) or the bead re-enters
`ready`.

Dismissing a pending triage, snooze, or flag gate's notification cancels that gate with
reason `notification_dismissed` instead of refreshing it. The cancellation sticks: the
chop records the bead and does not raise a new gate for it until the gate kind changes
or the bead leaves and re-enters a gateable state. A dismissal never undismisses a row.
Settled triage, snooze, and flag bundles older than
[`bead.task_triage.settled_bundle_retention_days`](../config/automation-behavior.md#bead)
(default 30 days, by settlement time) are reaped under the bundle creation lock, up to
[`bead.task_triage.settled_bundle_reap_cap`](../config/automation-behavior.md#bead) per
pass. Pending bundles are always kept; other gate kinds are only counted.

The hourly `bead_stale_cleanup` job checks unblocked tasks that stay `ready` below the
review threshold. Once at least
[`bead.task_triage.stale_cleanup_min_beads`](../config/automation-behavior.md#bead) of
them have been below the bar for
[`bead.task_triage.stale_after_days`](../config/automation-behavior.md#bead) days, one
`BeadStaleCleanup` gate offers the oldest 50 (naming any remainder) so the reviewer can
close a selected subset as `canceled`. The job keeps a single pending gate and cancels
it when the backlog drops below the bar. See
[Stale Task Cleanup Notification](../automation/notification-types.md#stale-task-cleanup-notification)
and the
[housekeeping lane](../automation/scheduler-housekeeping.md#housekeeping-1-hour-interval).

Epic phase workers follow a stricter capture rule: they do not create beads. Instead, a
phase worker appends `PROPOSED FOLLOW-UP: <one-line summary — detail>` to its own bead
with `sase bead note`. The epic land agent collects those notes, files the worthwhile
proposals as `task` beads, marks them `ready`, and records why it declined any others.

## Related

- [Beads](beads.md)
- [Bead CLI](bead-cli.md)
