---
title: Recover an interrupted agent
description: Check whether an interrupted agent restarts itself, retry it, or revive it.
---

# Recover an interrupted agent

This guide recovers an agent that died or vanished: one interrupted by a live update,
one the restart service declined, or one dismissed from the active list. It assumes you
have the agent's name; if the run never started, see
[Unstick a queued agent](unstick-queued-agent.md) instead.

## Before you start

Find the agent's name on the Agents tab or in `sase agent list -a`. For a machine
restart, check [Reboot recovery](../reference/automation/reboot-recovery.md).

## 1. Check whether it restarts itself

After a live update, check the recovery records.

```bash
sase agent auto-restart list -a
```

For `launching` or `launched`, follow the recovery on the Agents tab. For `declined`,
check `sase agent auto-restart show NAME` and inspect any saved changes.

## 2. Retry a declined agent by hand

- If the turn finished with a
  [held handoff](../reference/agents/agent-sessions.md#handoff-recovery), fix the cause
  and run `sase agent readopt NAME` with the starter's name.
- If the turn itself needs repeating, select it on the Agents tab and press `,x`.

## 3. Re-arm after a storm pause

When many agents break in one update, the storm breaker pauses automatic recovery with
an "Auto-restart paused" message. Re-arm it once the update proves safe:

```bash
sase agent auto-restart resume
```

## 4. Revive a dismissed agent

On the Agents tab, press `!R`, choose **Browse the Archive**, and press `Enter` on the
dismissed run. Check the [revival log](../reference/agent-revive-log.md).

```bash
sase revive-log --limit 20
```

## If it goes wrong

Replay the classifier over recent failures without touching anything:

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
