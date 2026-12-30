---
title: Reboot recovery
description:
  Which agents return after a machine restart, how to recognize a paused workspace, and
  what happens to interrupted commands.
---

# Reboot recovery

After a reboot or power loss, SASE checks each interrupted agent and reports which ones
came back and which need your attention.

[`sase reboot status`](../cli/reboot.md#sase-reboot-status) shows the latest restart on
this machine and outstanding pauses from earlier restarts. It indicates when to wait,
inspect a run, or resume it. More agents may appear if the scan is incomplete. Reading
the status starts no work.

On the [Agents tab](../tui/agents-tab.md#after-a-restart), press `,b` for the same
results. The count includes interrupted commands and outstanding turns from earlier
restarts. It excludes work that stayed stopped or was left alone. The line disappears
when recovery finishes and everyone is back. If any agents need review, opening Details
acknowledges the result. Pauses stay visible until resolved.

When SASE calls off a planned restart, the line tracks how many agents continued. The
final reason stays visible until you open Details, or until the reboot screen or
`sase reboot` shows the completed rollback.

Restarting the [service host](../agents/service-host.md) alone leaves detached agents
running. For failures during a live software update, see
[Agent auto-restart](../agent-auto-restart.md).

## Planned restarts

[`sase reboot`](../cli/reboot.md) previews live local work, authenticates once with
`sudo`, pauses working agents in place, and orders a Linux restart only after their
snapshots are verified.

### Prerequisites

SASE refuses a planned restart before prompting for confirmation or authentication when
any prerequisite fails:

- Run on a Linux host with a readable boot identifier and restart record.
- No other planned restart is active, and no earlier boot is still waiting for recovery.
- A systemd user unit for this SASE home is installed and persistently enabled
  (`sase service init`, `systemctl --user enable ...`), and user lingering is enabled
  (`loginctl enable-linger`) so recovery starts before login.
- Never invoked from inside an agent or monitor (request one through `/sase_gate`; there
  is no bypass). `sase reboot status` and `sase reboot resume` stay independent.

### From the TUI

Press `Q` then `4` or `b`, or choose **Reboot** in the command palette on any tab. The
preview shows which agents will return, which need you and what happens to watched
commands. Enter does nothing. If a prerequisite fails, the screen explains why and
offers only `Esc` to close.

Press `y` to start now. While agents are working, `w` opens a picker. Choosing `1`, `2`,
`3` or `4` starts the reboot with up to 10 minutes, 30 minutes, 1 hour or 2 hours for
them to finish. `Esc` in the picker returns to the preview.

SASE saves your prompt draft to Stash before handing the terminal to `sudo`. Use
`Ctrl-C` at the password prompt to cancel. The checklist shows progress and any work
that changed since the preview. Answer questions with the keys shown (`r` to retry, `p`
to proceed or `c` to cancel). Until the order goes out, `Esc`, `Ctrl-C` or a quit key
cancels and continues paused agents. If recovery needs more time, it continues in the
background. Press `Esc` to close the result.

### Preview, confirmation, and flags

`sase reboot` shows the grouped preview, then prompts on the controlling terminal with
the machine name and defaults to no. Only affirmative `y` confirms; piped `stdin` is
never consumed as confirmation.

- `-n`, `--dry-run` — print the read-only preview and stop without touching locks,
  records, agents, or `sudo` (including when combined with `-w` or `-y`).
- `-w`, `--wait DURATION` — give working agents time (for example `30m`) to finish
  naturally before pausing them, without shortening a finishing agent's grace period.
- `-y`, `--yes` — skip only the initial preview confirmation. Without a controlling
  terminal, only `-y` can reach noninteractive `sudo -n` authentication, and any later
  exception question cancels instead of proceeding unattended.

Action flags cannot be mixed with `status` or `resume`, and long options cannot be
abbreviated.

### Exceptions, cancellation, and partial recovery

Nothing changes before `sudo` succeeds; an aborted or failed password leaves the machine
and agents untouched. Once recorded, SASE arms a host launch hold, waits up to 3 minutes
for finishing turns (such as host commits, handoffs, or a watched check that is
committing), pauses working agents in parallel, rescans live work, gives finished agents
up to 30 seconds to exit, and flushes the reboot order to disk before telling the
privileged helper to reboot.

An agent that has just left the queue gets up to 10 seconds to claim its workspace
before SASE asks about it.

Interactive prompts require an explicit answer (defaulting to cancel):

- **Slow finishers** — wait another interval, proceed and leave the named turn for
  post-reboot review, or cancel.
- **New risks** — accept newly arrived work that will not return automatically, or
  cancel.
- **Failed saves** — retry saving a stopped agent's workspace, proceed while keeping its
  workspace on hold for manual review, or cancel. Uncertain custody is never waived.
- **Repeated churn** — retry pausing after repeated rounds of newly active work, or
  cancel.

Until the final reboot order is sent, pressing `Esc` or `Ctrl-C`, losing the terminal,
or losing the helper cancels the restart, disarms the helper, releases the launch hold,
and rolls back by continuing eligible paused agents in place. After the order is sent,
`Esc`, `Ctrl-C`, and terminal loss do not cancel; if the machine is still up after 60
seconds, SASE treats the reboot as failed and rolls back.

If rollback cannot finish immediately (for example, a provider is offline or the command
exited early), `reboot_recovery` finishes continuing paused agents on the same boot, and
`sase reboot status` shows what remains.

| Exit code | Meaning                                                            |
| --------- | ------------------------------------------------------------------ |
| `0`       | Machine restarted, or `--dry-run` preview found no blockers        |
| `1`       | Refused, failed cleanly, or `--dry-run` preview found blockers     |
| `2`       | Invalid arguments                                                  |
| `3`       | Canceled or failed after starting, with recovery still in progress |
| `130`     | Declined or canceled cleanly                                       |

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

Once the [machine is ready](#what-an-agent-needs-first), a **waiting or queued** turn
can resume waiting in a new process, even if its dependencies have yet to finish. It
keeps its name, artifacts, session, clan, bead, workspace, model, and submission time.

- Time offline counts toward timers. On return, the agent skips any elapsed timer and
  continues waiting for other dependencies.
- A queued agent keeps its place in the [runner queue](../runner-slots.md).
- New output continues in the same log.

While recovery checks a turn, cleanup protects its workspace and bead claims. The
[workspace retention period](../config/repositories.md#workspace-held_claim_ttl_days)
for a waiting agent's reserved workspace runs from boot. A reboot pause has its own
deadline measured from the pause.

## Paused workspaces

**⏻ PAUSED · reboot** means the process has stopped and SASE is holding its numbered
workspace. This row appears under **Stopped** and uses no runner slot. A personal
[hijack](../agents/agent-sessions.md#hijack-recovery) shows **⏏ HIJACKED**.

After an unexpected restart, SASE waits for you by default. On the Agents tab, press `b`
(footer **bring back N**) to continue every paused agent that needs no review. In a
shell, run `sase reboot status` to inspect the pause and `sase reboot resume NAME` to
continue. An agreed pause can continue automatically once the saved work is verified. To
opt into the same behavior after an unexpected restart, set
[`reboot.continue_after_unplanned`](../config/runtime.md#reboot-continue_after_unplanned)
to `true`. A failed snapshot or interrupted commit always needs your review. Later
restarts preserve a pause that already awaits your decision.

| Where to look                              | What it shows                                                                                                                                  |
| ------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| `sase agent show NAME`                     | The **Hijack** section lists the hold state, its expiry when enabled, and any failure to send a warning or save a snapshot.                    |
| `sase agent recover NAME`                  | A read-only menu of available recovery actions.                                                                                                |
| `Enter` on the local row in the Agents tab | The [recovery panel](../tui/agents-tab-modes.md#hijack-recovery-panel), including **View diff** and **Continue** when available.               |
| `sase agent list -j`                       | A pending reboot hold has `status: "HIJACKED"`, `status_bucket: "Stopped"`, `paused_for_reboot: true`, and the display text in `status_label`. |
| Mobile agent list                          | The status is `paused`. The kill action is unavailable.                                                                                        |

A **needs you** entry in `sase reboot status` points to `sase agent show NAME` for
inspection. Only a verified local pause offers
[`sase reboot resume`](../cli/reboot.md#sase-reboot-resume). Check for warnings about
unsaved work or an unfinished commit before resuming.

| Request                    | Effect                                                                                                                |
| -------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| `b` on the Agents tab      | Requests each eligible pause on this machine that has no warning. Also works in Details (`,b`).                       |
| `sase reboot resume NAME`  | Requests a new turn in the same workspace. Takes the exact name from `sase reboot status`, including any turn suffix. |
| `sase reboot resume --all` | Requests each eligible pause on this machine once, including those with a warning, and reports skipped pauses.        |

`b` never continues an agent with an unfinished commit or unsaved work. The count leaves
it out, and Details shows the warning and the command to continue it yourself. The
request runs in the background, even if you close the TUI. A message then says how many
agents continued, are waiting and why, or were refused.

The scheduler retries a **deferred** request as prerequisites become available.
`sase reboot status` shows the reason and whether to keep waiting.

When available, **Continue** (`sase agent recover NAME -a continue`) starts a new turn
in the same workspace with the recorded model and effort. The original process stays
stopped. The scheduler, CLI, and recovery panel share one launch decision. If the
workspace changed hands, a
[cancellation](../work-units/bead-lifecycles.md#canceling-a-bead) stopped the work, or
SASE cannot tell whether a successor already started, it will not launch another copy.

The [hold deadline](../agents/workspaces.md#held-workspaces) defaults to 14 days after
the pause. Cleanup starts trying to send a warning 24 hours before expiry (12 hours for
a one-day hold). If the deadline passes without a warning, the first successful warning
leaves the workspace reserved. Only a later pass can release it, after the deadline and
after checking ownership and verifying current snapshots. A failed warning or snapshot
keeps the hold in place. Setting `workspace.held_claim_ttl_days` to `0` disables both
warning and expiry.

## When it happens

1. **Service startup.** Before starting its children, the service host spends up to 10
   seconds looking for interrupted agents locally. It starts no agents during this
   check. The scheduler can finish an incomplete scan.
2. **Recovery.** The `reboot_recovery` job in the
   [`waits` routine](scheduler-default-routines.md#waits-10-second-interval) checks
   interrupted launches, continues the scan, and starts eligible agents and monitor
   follow-ups. It also retries deferred requests to resume a pause. By default it checks
   at the next tick after the restart record changes and at least once a minute.
3. **[Summary](#the-summary).** SASE reports the outcome once the scan is complete and
   no launches remain pending or awaiting confirmation.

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
| A monitor has no follow-up                  | `sase monitor show ID`            | Shows the monitor record and the tail of its retained output.                                                                                    |

## Epics

Waiting agents of an epic return individually. If a phase needs your attention,
dependent agents continue to wait for it. An epic relaunch preserves a phase whose
workspace is still protected by reboot recovery.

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

- [Rebooting a machine](../../guides/rebooting-a-machine.md) — step-by-step guide for
  planned restarts, paused agents, and fallback when SASE is broken.
- [Default scheduler routines](scheduler-default-routines.md) — recovery and cleanup
  jobs.
- [Notification types](notification-types.md) — senders and actions.
- [Service host](../agents/service-host.md) — logins that survive a reboot.
- [Monitor operations](monitor-operations.md#after-a-reboot) — commands and waits after
  a reboot.
