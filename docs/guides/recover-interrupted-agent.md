---
title: Recover an interrupted agent
description: Check whether an interrupted agent restarts itself, retry it, or revive it.
---

# Recover an interrupted agent

Choose the section that matches how your agent stopped or disappeared.

## Before you start

After a machine restart, see [Rebooting a machine](rebooting-a-machine.md) (or the
[Reboot recovery](../reference/automation/reboot-recovery.md) reference). For a run
still in the queue, see [Unstick a queued agent](unstick-queued-agent.md).

## Check recovery after a live update {#1-check-whether-it-restarts-itself}

Find the agent's name on the Agents tab or in `sase agent list -a`. Check its recovery
record.

```bash
sase agent auto-restart list -a
```

For `claimed`, `deferred`, `launching`, or `launched`, follow recovery on the Agents
tab. For `declined` or `settled_failed`, run `sase agent auto-restart show NAME` and
inspect any saved changes.

## Retry by hand {#2-retry-a-declined-agent-by-hand}

- For a [held handoff](../reference/agents/agent-sessions.md#handoff-recovery), fix the
  cause and run `sase agent readopt NAME` with the name of the turn that handed off.
- For a coder that failed, run `sase plan approve NAME` with the name of its plan, or
  launch [`#coder:PLAN`](../reference/macros/directive-composition.md#launch-coder).
  Both give the new coder the plan's bead, even if you dismissed the old session. SASE
  refuses while the old coder may still be working, and says what to stop.
- To repeat the turn, clear any marks on the Agents tab, select the run, press `,x`,
  then review and submit the prompt.

## Resume automatic recovery {#3-re-arm-after-a-storm-pause}

If you see “Auto-restart paused”, verify the update is safe before running this command.

```bash
sase agent auto-restart resume
```

## Revive a dismissed agent {#4-revive-a-dismissed-agent}

On the Agents tab, press `!R`, choose **Browse the Archive**, and press `Enter` on the
run to restore it to the Inbox. Check the
[revival log](../reference/agent-revive-log.md).

```bash
sase revive-log --limit 20
```

## If it goes wrong

Check recent failures without restarting anything.

```bash
sase agent auto-restart scan -s 7d -l 50
```

For a persistent `pending` row with no ledger record, check that the scheduler is
running. See [Diagnose problems with sase doctor](diagnose-with-doctor.md).

## Related

- [Agent auto-restart](../reference/agent-auto-restart.md) — eligibility, evidence, and
  current limits.
- [Agent revive log](../reference/agent-revive-log.md) — the audit record schema.
- [Automation and human checkpoints](../concepts/automation.md) — why recovery pauses
  for decisions.
