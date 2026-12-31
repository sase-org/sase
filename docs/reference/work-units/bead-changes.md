---
title: Bead changes
description:
  How a running agent learns that its bead changed, and how a note can stop its monitor.
---

# Bead changes

This page describes what happens when a bead changes while an agent works on it: who is
told, what the agent has to do before it can finish, and how to interrupt a monitor.

```text
$ sase bead note <id> "Keep the existing JSON shape."
Noted: <id> — Return JSON from the exporter
Its agent is waiting on a monitor (just check, 8m so far) and will see this when that finishes.
To stop the monitor now, add -i to a note.
```

## What the agent has to read

An agent follows the bead assigned to it. Changes made by its own session never count,
and neither does anything SASE writes for its own bookkeeping.

| The agent has to read                                  | The agent is not told about                         |
| ------------------------------------------------------ | --------------------------------------------------- |
| A note added, edited, or removed                       | Links, references, and dependencies                 |
| An edited title, description, design, or task field    | Assignee, claim, size, model, tier, and ready marks |
| The bead closed, canceled, or reopened by someone else | `+1` reports, snoozes, and returns                  |

Notes from other agents count the same as notes from people. A note on an epic reaches
the agent assigned to the epic, usually its land agent. Phase agents follow their own
phase beads. In a [task swarm](bead-work.md#task-launches), the designated owner gets
the notice. Other members can see the note when they read the task.

For a [task launch](bead-work.md#task-launches), SASE records the bead's event IDs
before reading the text that goes into the prompt, so an edit made after launch still
reaches a waiting owner or single-agent worker. Epic phase and land agents read their
bead when they start, so their tracking begins on their first turn.

## How the agent is told

The notice names what changed and who changed it. It never quotes the text, which the
agent sees only when it reads the bead.

```text
◈ BEAD CHANGED · <id> · 2 unread changes
  + note from the user       18:12
  ~ description edited       18:14
  Read them before you continue:
    sase bead read <id> -r "Review bead changes"
```

- **While the agent works:** the notice ends its next `sase` command, on stderr, and
  leaves stdout and the exit code alone. It is shown in full once per set of changes,
  then as one line until the agent reads the bead. Claude agents also get it
  [after other tool calls](../providers/claude.md#bead-change-notices).
- **While it waits on a monitor:** the notice leads the follow-up agent's prompt.
- **When someone cancels the bead:** the heading reads `BEAD CANCELED`. An agent hears
  of a cancel only if it was allowed to carry on, because
  [a person's cancel stops the bead's agents](bead-lifecycles.md#canceling-a-bead).

Only a full or JSON [`sase bead read`](bead-cli-inspection.md#sase-bead-read-id-id2)
that includes the assigned bead clears pending changes. SASE takes a snapshot before
rendering and marks those changes read after writing the output. A change that arrives
during rendering stays unread, even if it appears in the text.

## Delivery steps

`sase bead show` and the TUI's bead detail show the furthest step each note or edit
reached. When several agents follow the bead, each one gets its own line.

| Step           | Meaning                                                                                                     |
| -------------- | ----------------------------------------------------------------------------------------------------------- |
| **Saved**      | The change is stored, and SASE has not told the agent yet.                                                  |
| **Shown**      | SASE told the agent that the bead changed.                                                                  |
| **Read 18:26** | SASE displayed the change to the agent at that time. It does not mean that the agent agreed.                |
| **Too late**   | The change came after the agent started to finish. The agent will not see it, and its run is not held back. |

The records are local, so a bead worked on another machine only ever shows **Saved**.
Integrations get each reader's role and delivery step from
[`bead_readers`](../../contribute/integration-apis.md#bead-changes). The older
`bead_followers` API reports only the owner, so a follower's read or delay cannot change
the owner's read status.

## Before the agent can finish

While a change is unread, these commands refuse, print the notice, and change nothing:
`sase final submit`, `sase final prepare`, `sase final defer`, `sase monitor start`,
`sase plan propose`, and closing the agent's own bead. Reading the bead clears the
refusal. People are never refused.

A [prepared completion](../automation/monitors.md#prepared-host-completion) checks as
well. If a change is unread, the host commits nothing and starts the follow-up agent.

If the agent's turn ends anyway, SASE syncs the bead store once and gives the agent one
more turn to read the changes, act on them, and declare again. Changes that arrive after
that sync are **Too late**. A turn that hands off to a monitor or a plan is not held
back; the next turn in the session inherits the change as unread.

### Enforcement {#enforcement}

`bead.changes.enforcement` decides what happens to a run that ignores a change even in
its extra turn.

| Value               | Result                                                                                                                                    |
| ------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| `observe` (default) | The run finishes. SASE adds a `would_fail` entry to `~/.sase/logs/bead_changes.jsonl` and shows it in `sase final status`.                |
| `enforce`           | The run fails with the code `bead_changes_unread`. Nothing is committed, the bead stays open, and the workspace is held for its recovery. |

To turn enforcement on, first look through the log for runs that `enforce` would have
failed without good reason. Entries hold event IDs, authors, and times, never note text.
Then set the value in `sase.yml`:

```yaml
bead:
  changes:
    enforcement: enforce
```

A problem in the tracking itself, such as an unreadable store, never refuses a command
or fails a run.

## Interrupting a monitor

SASE saves an ordinary note immediately. The agent sees it when its monitor finishes.
With `-i`, SASE saves the note first, then asks the monitor to stop and starts a
follow-up with the note.

```text
$ sase bead note -i <id> "Stop. Use tests/fixtures/new."
Noted: <id> — Return JSON from the exporter
Stopped just check after 8m 14s.
The agent is starting again with your note.
```

The TUI offers the same choice in [Add note](bead-attachments.md#from-the-beads-pane).
The dialog is available from Artifacts → Beads and from an
[Agents row with a bead](../tui/agents-tab-modes.md#bead-note).

- `-i` works with a new note only, for people only, and on the machine that runs the
  monitor. It stops only the monitor of the agent assigned to the bead.
- One follow-up agent starts in the same workspace. Its prompt leads with the change and
  warns that the partial output proves nothing. A prepared completion does not run.
- The monitor's label becomes **INTERRUPTED**. Its state is `stopped`.
- If the command finishes first, its follow-up carries the notice instead. If the
  command has not started, it is skipped.
- SASE's own epic launches are not stopped, because that could leave an epic half
  launched. The note is kept, and the reply says so.

SASE says that a command stopped only after checking that its process group is empty. A
command that resists is killed after 5 seconds. If something in the group still runs,
the command exits 1, the workspace stays claimed, and no agent starts.

A process that left the group, such as a daemon started with `setsid`, is outside this
check. It keeps running, and the reply does not mention it.

[`sase monitor stop`](../automation/monitor-operations.md#inspecting-and-stopping-monitors)
ends the monitor without starting a follow-up.
[Canceling the bead](bead-lifecycles.md#canceling-a-bead) normally stops the rest of the
work as well.

## Related

- [Bead changes for integrations](../../contribute/integration-apis.md#bead-changes)
- [Reading beads](bead-cli-inspection.md)
- [Monitors](../automation/monitors.md)
- [Finalizer configuration](../config/finalizers.md)
