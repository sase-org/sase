---
title: "Escalation outcomes"
description: Escalation triggers, incident reports, and recovery after a failure.
---

# Escalation outcomes

An escalation gives another agent a chance to resolve a question, review a plan, or
finish stranded work.

## When SASE escalates

A **floor** is the minimum model size configured for a trigger. Each step on the
[size ladder](../config/agents.md#escalation) is a **rung**. SASE treats a model whose
rank it cannot determine as below the floor.

| Trigger                                                          | What happens                                                                                                                                                          |
| ---------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Question, tale plan, or epic plan below its floor                | SASE holds the question or draft and hands it to a successor in the [same session](agent-sessions.md). The successor can finish the work or pass the decision to you. |
| [Stranded bead](../work-units/bead-lifecycles.md#stranded-beads) | The scheduler can fork the last turn to recover the work. The TUI also offers manual recovery.                                                                        |
| [Voluntary escalation](../cli/agent.md#sase-agent-escalate)      | The agent requests the top rung, optionally passing questions or a draft. An agent already there cannot escalate further.                                             |

By default, SASE skips automatic escalation if the session's original typed prompt
explicitly names a concrete model. A size alias such as `@small` does not pin a model.
Voluntary escalation and manual escalation of stranded work can override a pin. The
successor still needs your approval for decisions only you can make. It can revise a
carried plan before submitting it for normal review.

If a question or plan cannot escalate because no model is available, the handoff chain
is full, or the session has used its allowance, the original decision follows its usual
review path. The report calls this `fail_open`.

The Agents tab marks a successor with `⇧ ESCALATED → <rung>`. During an escalation,
`Enter` on the agent row offers a view of the withheld question or plan.

## Command

```sh
sase agent escalation list [--since DURATION] [--json]
```

Running `sase agent escalation` is the same as `sase agent escalation list`. Both read
the incident ledger without changing it.

| Option                   | Meaning                                                                                                           | Default |
| ------------------------ | ----------------------------------------------------------------------------------------------------------------- | ------- |
| `-s`, `--since DURATION` | Include incidents created during this rolling window. Use seconds or a suffix: `90s`, `45m`, `2h`, `7d`, or `2w`. | `30d`   |
| `-j`, `--json`           | Print a stable JSON report.                                                                                       | Off     |

The table groups incidents by trigger (`question`, `tale_plan`, `epic_plan`, `strand`,
or `voluntary`). It lists outcomes, provider switches, and duplicate launches prevented.
The report also breaks down fail-open reasons and forwarding categories.

- **Eligible** counts recorded incidents. Decisions that proceed without an incident are
  absent. **Escalated** counts all those records except `fail_open`, including
  reservations awaiting launch.
- **Median notice** uses the time from incident creation to its last update for
  `forwarded`, `failed`, `cancelled`, and `fail_open` incidents. A dash means none of
  those records has both timestamps.
- **Dup launches stopped** counts replay events by their own timestamps. The time filter
  keeps incidents and replays with missing or unreadable timestamps.

## How outcomes land

If the successor fails or stops, SASE sends the original question or plan to you as a
[gate](../automation/notification-gates.md). After a restart, it reuses a gate that
already reached you. If creation failed before publication, SASE can try twice more with
distinct gate IDs. If neither retry succeeds, one `escalation_chop` inbox notification
carries the question and option labels or the plan file. That notification has no
decision buttons. The original agent's chat stays intact.

The [scheduler](../automation/scheduler-default-routines.md#waits-10-second-interval)
checks unfinished incidents every minute by default. It allows two minutes for missing
evidence of a launch or completion to appear.

- **Reserved handoff.** If a question, plan, or voluntary handoff never starts, the
  incident is `cancelled` if you stopped it and `failed` otherwise. SASE passes any
  withheld decision back to you.
- **Lost successor.** If the successor disappears without finishing, the incident
  becomes `failed` and any withheld decision goes back to you. A live gate or monitor
  keeps the work active. If its requested follow-up fails or never launches, the
  incident becomes `failed` too.

A **strand** incident tracks a recovery fork. After the fork finishes, the scheduler
marks the incident `resolved` if the bead is closed or otherwise no longer a recovery
candidate. If the recovery turn leaves the bead stranded again, the incident becomes
`forwarded` with category `stranded`. A strand has no withheld gate, so a failure
restores the stranded alert.

A recovery that is [no longer needed](../work-units/bead-lifecycles.md#stranded-beads)
when its turn comes ends as completed without starting, and its incident becomes
`resolved`, even if another agent is still working on the bead.

A **voluntary** escalation (`sase_escalate` / `sase agent escalate`) may carry withheld
questions, a withheld plan, or no payload. The Agents tab Enter target follows that
shape: `View withheld questions`, `View withheld plan`, or `View escalation`. With no
payload there is no gate to republish, so a failure sends an inbox notification instead.

## Related

- [Agent commands](../cli/agent.md) — Look up the `sase agent` command tree.
- [Agent sessions](agent-sessions.md) — Look up sequential agent sessions and their
  shared history.
- [Agents tab](../tui/agents-tab.md) — Look up the escalation chip and Enter targets.
