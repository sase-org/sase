---
title: Reboot recovery
description:
  Which agents return after a machine restart, how to recognize a paused workspace, and
  what happens to interrupted commands.
---

# Reboot recovery

After a reboot or power loss, SASE checks each interrupted agent and reports which ones
came back and which need your attention.

Restarting the [service host](../agents/service-host.md) alone leaves agents running.
For failures during a live software update, see
[Agent auto-restart](../agent-auto-restart.md).

## What becomes of each agent

| State at shutdown                                             | Recovery                                                                                                                           |
| ------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------- |
| Waiting for agents, beads, a timer, or a runner slot          | SASE starts the same turn again when its prerequisites are available.                                                              |
| Working                                                       | SASE [pauses the turn](#paused-workspaces) in its numbered workspace and verifies a snapshot.                                      |
| Finishing                                                     | Review the [paused work](#paused-workspaces) for a partial commit or [held handoff](../agents/agent-sessions.md#handoff-recovery). |
| [Paused for reboot](#paused-workspaces)                       | The workspace stays reserved. A continuation starts a new turn there.                                                              |
| Waiting without a saved launch record                         | Manual recovery or a [whole-epic relaunch](#epics).                                                                                |
| [Monitoring a command](monitor-operations.md#after-a-reboot)  | A saved result stands. If the result is unknown, SASE can start the requested follow-up with that warning.                         |
| Monitoring a check that would commit on success               | An unknown result leaves the work for review. SASE commits nothing.                                                                |
| Stopped or hijacked by a person, or canceled through its bead | Stays stopped, including when the cancellation happened on another machine while this one was offline.                             |
| Missing or inconsistent records                               | SASE reports the reason it cannot safely start the agent.                                                                          |

Pending questions and approvals keep waiting for an answer. For a monitor, a policy with
its own `lost` branch, a plain `sleep` command, or the absence of a follow-up can change
the outcome. See [monitor recovery](monitor-operations.md#after-a-reboot).

A **waiting or queued** turn gets a new process. It keeps its name, artifacts, session,
clan, bead, workspace, model, and submission time.

- Time offline counts toward timers. A timer that expired during the reboot clears
  immediately. Other dependencies still apply.
- A queued agent keeps its place in the [runner queue](../runner-slots.md).
- New output continues in the same log.

While recovery checks a turn, cleanup protects its workspace and bead claims. The
[workspace retention period](../config/repositories.md#workspace-held_claim_ttl_days)
for a workspace reserved by the restart runs from boot, even if the agent had already
waited for weeks.

## Paused workspaces

**⏻ PAUSED · reboot** means the process has stopped and SASE is holding its numbered
workspace. This row appears under **Stopped** and uses no runner slot. A personal
[hijack](../agents/agent-sessions.md#hijack-recovery) shows **⏏ HIJACKED**.

After an unexpected restart, SASE waits for you by default. Run `sase reboot status` to
inspect the pause and `sase reboot resume NAME` to continue. An agreed pause can
continue automatically once the saved work is verified. To opt into the same behavior
after an unexpected restart, set
[`reboot.continue_after_unplanned`](../config/runtime.md#reboot-continue_after_unplanned)
to `true`. A failed snapshot or interrupted commit always needs your review. Later
restarts preserve a pause that already awaits your decision.

| Where to look                              | What it shows                                                                                                                                  |
| ------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| `sase agent show NAME`                     | The **Hijack** section lists the hold state, its expiry when enabled, and any warning delivery or snapshot failure.                            |
| `sase agent recover NAME`                  | A read-only menu of available recovery actions.                                                                                                |
| `Enter` on the local row in the Agents tab | The [recovery panel](../tui/agents-tab-modes.md#hijack-recovery-panel), including **View diff** and **Continue** when available.               |
| `sase agent list -j`                       | A pending reboot hold has `status: "HIJACKED"`, `status_bucket: "Stopped"`, `paused_for_reboot: true`, and the display text in `status_label`. |
| Mobile agent list                          | The status is `paused`. The kill action is unavailable.                                                                                        |

When available, **Continue** (`sase agent recover NAME -a continue`) starts a new turn
in the same workspace using the recorded model and effort. The original process stays
stopped. The scheduler, CLI, and recovery panel share one launch decision. If the
workspace changed hands, a
[cancellation](../work-units/bead-lifecycles.md#canceling-a-bead) stopped the work, or
SASE cannot tell whether a successor already started, it will not launch another copy.

The [hold deadline](../agents/workspaces.md#held-workspaces) runs from the pause. With
the default 14-day period, cleanup starts trying to send an expiry warning 24 hours
before the deadline. If the machine was offline through the deadline, the first cleanup
warns you and keeps the workspace. Only a later cleanup can release it, after confirming
ownership and verifying current snapshots. A failed warning or snapshot keeps the hold
in place. Setting `workspace.held_claim_ttl_days` to `0` disables both the warning and
expiry.

## When it happens

1. **Service startup.** Before starting its children, the service host spends up to 10
   seconds looking for interrupted agents locally. It starts no agents during this
   check. The scheduler can finish an incomplete scan.
2. **Recovery.** The `reboot_recovery` job in the
   [`waits` routine](scheduler-default-routines.md#waits-10-second-interval) checks
   interrupted launches, finishes the scan, and starts eligible agents and monitor
   follow-ups. By default it checks at the next tick after the restart record changes
   and at least once a minute.
3. **[Summary](#the-summary).** SASE reports the outcome once no launches remain
   pending.

The first service startup records the current boot. Recovery applies to subsequent boots
and requires a machine that supplies a boot identifier.

### What an agent needs first

The scheduler checks prerequisites in the service host's environment. It checks each
agent independently, so one missing login does not delay other agents.

- Network access if the Git remote or provider needs it
- Access to the project's hosted Git remote, if any
- The provider CLI and any required login
- Up-to-date bead records for agents working on a bead, including cancellations

The job logs the blocker, for example `2 agent(s) wait: the network is down`, and checks
again on later passes. Restoring access is enough to let recovery proceed.

### When a launch fails

SASE makes up to three launch attempts in total. It retries only when it can verify that
the previous attempt never started the agent. An uncertain launch needs review because
the agent may already have run.

### Two restarts in a row

If the machine restarts again within 10 minutes of a recovery, SASE suspends automatic
launches for that restart and lists the affected agents for review.

## The summary

A [notification](notification-types.md) from `reboot_recovery` lists agents that
returned, commands handed to follow-ups with unknown results, and items that need
attention. A restart with nothing to report produces no summary.

| Situation                                   | Command in the summary            | Effect                                                                                                                                           |
| ------------------------------------------- | --------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| A working agent is paused                   | `sase reboot resume NAME`         | Continues the agent in its reserved workspace after checking the hold.                                                                           |
| An agent can start over                     | `sase agent restart NAME`         | Runs the stored prompt again under the same name. Deletes the previous run's artifacts and keeps its chat.                                       |
| The original run cannot be restarted safely | `sase agent show NAME`            | Shows the agent for inspection.                                                                                                                  |
| An epic needs work                          | `sase bead work EPIC`             | Replans the [epic launch](../work-units/bead-work.md#sase-bead-work-target). This can replace waiting agents, including ones that just returned. |
| A monitor needs a follow-up                 | `sase monitor resume ID`          | Starts the follow-up from the saved result without rerunning the command.                                                                        |
| An earlier follow-up may have started       | `sase monitor resume ID -m MODEL` | Starts a new recovery branch when SASE has blocked the original delivery. Check for work already done first.                                     |
| A monitor has no follow-up                  | `sase monitor show ID`            | Shows the monitor record and retained output.                                                                                                    |

## Epics

Waiting agents of an epic return individually. If a phase needs your attention,
dependent agents continue to wait for it.

[`epic_rearm`](scheduler-default-routines.md#epic-rearm) can relaunch an eligible epic
whose waiters all lack saved launch records. It waits for reboot recovery to finish. If
recovery brought back, held, or stopped any agent of that epic, the job leaves the epic
alone.

## Turn it off

```yaml
reboot:
  recover_agents: false
```

[`reboot.recover_agents`](../config/runtime.md#reboot-recover_agents) defaults to
`true`. Turning it off prevents new automatic launches, including whole-epic recovery,
and lets cleanup release waiting agents' claims. A launch already in progress can
finish. Enabling recovery later does not replay boots handled while it was off.

## Look at it

`sase axe job run reboot_recovery -n` reports the saved state without performing a
recovery pass. These counters describe outstanding work.

| Counter        | Meaning                                                              |
| -------------- | -------------------------------------------------------------------- |
| `boots_left`   | Previous boots whose interrupted agents have yet to be accounted for |
| `pending`      | Agents and follow-ups due to start                                   |
| `starting`     | Launches awaiting confirmation                                       |
| `notices_left` | Summaries awaiting delivery                                          |

Without `-n` the command runs one recovery pass. SASE stores the restart record in
`~/.sase/reboot/<host>.json`.

## Related

- [Default scheduler routines](scheduler-default-routines.md) — recovery and cleanup
  jobs.
- [Notification types](notification-types.md) — senders and actions.
- [Service host](../agents/service-host.md) — logins that survive a reboot.
- [Monitor operations](monitor-operations.md#after-a-reboot) — commands and waits after
  a reboot.
