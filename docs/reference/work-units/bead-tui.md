---
title: Bead TUI integration
description: How SASE's TUI connects bead records with plans and task work.
---

# Bead TUI integration

This page describes the bead surfaces and plan links in SASE's TUI.

## sase's TUI Integration {#ace-tui-integration}

### Plan File Linking

When creating a plan bead with `--type plan(PATH)`, the file path is stored in the
`design` field. sase's TUI can navigate from a bead to its linked SDD file.

For SDD-generated epics, `PATH` should be the shared plan reference emitted by the plan
approval flow: `sdd/plans/...` in in-tree mode, `.sase/sdd/plans/...` in local and
separate-repo modes, or `<YYYYMM>/...` in the split `--plans` repository. SASE resolves
those references against the effective SDD root when launching bead work. For manual
commands and prompts, `SASE_SDD_PLANS_DIR` or `sase repo path plans` is less ambiguous
than guessing which relative prefix applies.

### Task Bead Surfaces

In Artifacts → Beads, `◆` marks a task, the next glyph identifies its task type, and
`◇ ready` shows its stored status; legend-backed epic beads carry a `✵ legend` badge
(`✵ LEGEND` in detail). A ready task can still have
[blocking dependencies](bead-triage.md#dependencies).

| Key | Action                                                                                                                                                                                                              |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `n` | Opens the task creation dialog for the selected project. A title, filing reason, size, and task type are required. **Ready for triage** is optional.                                                                |
| `e` | Edits the title, description, status, and other metadata. The filing reason and task type stay fixed. For a snoozed task, the editor defaults to `in_progress`. Saving that status clears the snooze.               |
| `s` | Cycles a task through `open → ready → in_progress → closed → open`. From `claimed` or `snoozed`, the next status is `ready`. Changing status never starts a worker.                                                 |
| `w` | Submits or reuses a launch for an `open` or `ready` task without asking for confirmation. A new launch checks dependencies and names any blockers, as do **Launch** in `TaskTriage` and `sase bead work <task-id>`. |

On a row marked as stranded or waiting on stranded work, `w` opens the
[resolve modal](../tui/artifacts-tab.md#resolving-stranded-work) first. Otherwise, an
unblocked epic with phases requires confirmation. Closed beads, blocked epics, epics
without phases, and individual phase rows show a warning. Phases launch with their epic.

Generated bead pages and the mobile bead bridge expose the same literal type and status.
Default non-closed mobile listings include ready tasks. sase's TUI task detail exposes
stored metadata and each dependency's status, but it does not show a reverse blocker
list. When task design metadata is present, the pane shows its plan reference without
loading the linked document. Its shared phase/task presentation also shows the `small`
fallback for a task with no stored size.

### Plan Approval Flow

The plan approval popup in sase's TUI includes normal approval, **E** (Epic), and **L**
(`✵ Legend`) actions. Normal approval saves to the resolved SDD `plans/` directory with
`tier: tale`. Every epic and legend approval surface behaves the same way — sase's TUI,
`sase plan approve --kind epic|legend`, Telegram, and bare gate responses all hand
`sase bead work <plan-file> --yes-to-all` to a detached supervisor that runs it from the
project's primary workspace, then record that the host owns the launch in the planner
response. Epic and Legend Custom Approval exposes an optional Capacity control (`c`)
beside Wait: blank (Default) means omission; an explicit value must be at least 1, and
`1` runs alone. The durable approve result retains that integer so launch argv can emit
`--capacity N`; tale, reject, and feedback actions never submit it.

The preferred handoff is a [monitor](../automation/monitors.md) turn under the planner's
own agent session, labeled `Epic launch · <plan>`. The monitor turn reads
`EPIC APPROVED` (or `LEGEND APPROVED` for a legend plan) while `sase bead work` runs.
After any terminal outcome its configured label is `EPIC CREATED` (or `LEGEND CREATED`),
including when the monitor failed, timed out, was stopped, or was lost; the monitor's
state, bucket, exit code, and output—not that label—show whether the command succeeded.
A successful launch separately attempts to back-fill the created epic ID; when that
metadata lands, the planner row moves to `EPIC CREATED` (or `LEGEND CREATED`), and
otherwise the planner remains `EPIC APPROVED` (or `LEGEND APPROVED`). No follow-up agent
is recorded because `sase bead work` launches the phase agents itself. The monitor takes
a zero workspace claim rather than the planner's, since the launch runs in the primary
workspace. When the planner's agent session cannot be resolved, the same command is
submitted as one deduplicated global `detached` proc instead.

Either handoff is durable and unowned by any interactive session: it survives the
approving process, and normal command success or failure emits the epic-completion
notification. For a monitor handoff, that notification is held until the monitor turn
itself settles, so opening it shows the settled monitor rather than a running one. If
the process that settles the monitor dies before sending it, monitor reconciliation or
the `epic_launch_flush` AXE job publishes it later, at most once. Inspect a monitor
through `sase monitor list` / `sase monitor show <id> --follow`, and the proc fallback
through every default `sase proc list` and Procs-tab scope,
`sase proc show <id> --follow`, and `sase proc kill`. The approval passes
`--artifacts-dir`, `--capacity N` when the durable result set an explicit capacity, and
`--cl-name` when a Patch is involved, so a successful launch attempts to back-fill the
epic ID and committed plan path into planner metadata.

There is no planner-side subprocess fallback and no foreground path. An absent or
unresolvable planner agent session selects the detached-proc fallback; other
monitor-start errors do not. If the host cannot resolve the primary workspace, finds the
approved-epic plans store unusable, or cannot submit the selected handoff, approval
fails loudly and reports the `sase bead work <plan> --yes-to-all` resume command rather
than launching invisibly. Immediately after a successful handoff, the planner publishes
its prompt archive entry, finishes as `EPIC APPROVED`, and does not race the command for
ownership of the epic plan file.

## Related

- [Beads](beads.md)
- [Starting bead work](bead-work.md)
