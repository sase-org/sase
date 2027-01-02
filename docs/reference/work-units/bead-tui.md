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

An epic bead linked to a legend plan shows `✵ legend` in Artifacts → Beads and
`✵ LEGEND` in the detail pane. Its stored bead tier is `epic`.

### Task Bead Surfaces

In Artifacts → Beads, `◆` marks a task, the next glyph identifies its task type, and
`◇ ready` shows its stored status. A ready task can still have
[blocking dependencies](bead-triage.md#dependencies).

| Key | Action                                                                                                                                                                                                              |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `n` | Opens the task creation dialog for the selected project. A title, filing reason, size, and task type are required. **Ready for triage** is optional.                                                                |
| `e` | Edits the title, description, status, and other metadata. The filing reason and task type stay fixed. For a snoozed task, the editor defaults to `in_progress`. Saving that status clears the snooze.               |
| `s` | Cycles a task through `open → ready → in_progress → closed → open`. From `claimed` or `snoozed`, the next status is `ready`. Changing status never starts a worker.                                                 |
| `w` | Submits or reuses a launch for an `open` or `ready` task without asking for confirmation. A new launch checks dependencies and names any blockers, as do **Launch** in `TaskTriage` and `sase bead work <task-id>`. |

[Standing tasks](standing-tasks.md#in-the-tui) have a section of their own above the
tasks, with their runs and the agents of each run folded below them.

The detail pane and the bead preview list a bead's [runs](beads.md#runs-on-a-bead) apart
from its other dependencies, and show on a run which bead it is for.

Closing a bead opens a dialog that asks for a resolution and a reason. If you choose
`canceled`, it shows how many agents
[the cancel stops](bead-lifecycles.md#canceling-a-bead) and offers **Keep its agents
running**.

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

In the [review modal](../tui/agent-workflows.md#plan-workflows), `Enter` submits the
primary choice for the plan's tier. For a tale, **Commit plan** and **Launch coder**
start selected. An epic or legend offers one approval action, **Epic** or **✵ Legend**,
which launches bead work.

Before approval, `c` opens [Custom Approval](../tui/agent-workflows.md#custom-approval).
For Epic or Legend, `w` edits dependencies and `c` edits capacity. Leaving capacity
blank keeps the queue defaults. Enter a positive whole number of units (`--capacity 3`)
or a multiple of the machine's limit (`--capacity 0.6x`) for this launch. With the
default agent weight, `1` runs one agent at a time.

After approval the host starts `sase bead work` in a leased workspace. The planner's
session normally gains an **Epic launch** or **Legend launch** monitor. Its **Created**
label means the launch command ended, even if it failed. The monitor state, exit code,
and output show whether it succeeded. On the planner row **Created** means the epic bead
ID was recorded. See [approval and launch](plans.md#approval-and-launch) for the
detached process fallback and commands to inspect both paths.

The completion notification for a monitored launch waits until the monitor settles. If
settlement is interrupted, reconciliation or the `epic_launch_flush` job can deliver the
notification later.

## Related

- [Beads](beads.md)
- [Starting bead work](bead-work.md)
