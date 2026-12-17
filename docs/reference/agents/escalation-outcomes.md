---
title: "Escalation outcomes"
description: Escalation triggers, incident reports, and recovery after a failure.
---

# Escalation outcomes

An escalation gives another agent a chance to resolve a question, review a plan, or
finish stranded work.

## When SASE escalates

A **floor** is the minimum model size configured for a particular decision. SASE
compares the agent's model with the
[configured floors and size ladder](../config/agents.md#escalation).

| Trigger                                                          | What happens                                                                                                                                                          |
| ---------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Question, tale plan, or epic plan below its floor                | SASE holds the question or draft and hands it to a successor in the [same session](agent-sessions.md). The successor can finish the work or pass the decision to you. |
| [Stranded bead](../work-units/bead-lifecycles.md#stranded-beads) | The scheduler can fork the last turn to recover the work. The TUI also offers manual recovery.                                                                        |
| [Voluntary escalation](../cli/agent.md#sase-agent-escalate)      | The agent requests the top rung, optionally passing questions or a draft. An agent already there cannot escalate further.                                             |

By default, a concrete model explicitly named in the session's original typed prompt
exempts it from automatic escalation. An explicit request to escalate can override that
pin. The successor still needs your approval for decisions only you can make. It can
revise a carried plan before submitting it for normal review.

If a question or plan cannot escalate because no model is available, the handoff chain
is full, or the session has used its allowance, the original decision goes to the
reviewer.

The Agents tab marks a successor with `⇧ ESCALATED → <rung>`. On a row with a withheld
question or plan, `Enter` opens the material the successor received.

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

The table groups recorded incidents by trigger (`question`, `tale_plan`, `epic_plan`,
`strand`, or `voluntary`). It shows eligible ledger records, escalations, fail-open
outcomes, resolutions, forwards, failures, cancellations, provider switches, the median
time to a human notification, and duplicate launch deliveries stopped by replay
protection. The report also lists fail-open reasons and forward categories.

“Eligible incidents” counts records in the selected window. A decision that proceeds
without an incident is not stored, so this report does not count all boundaries
considered by the policy. Duplicate launch counts include only replay events recorded in
the selected window. The median includes forwarded, failed, cancelled, and fail-open
incidents, whose boundary or failure notification reaches a human; resolved incidents do
not. A missing median means no such incident in the window has both timestamps.

## How outcomes land

If the successor fails or stops, SASE sends the original question or plan to you as a
[gate](../automation/notification-gates.md). After a restart, it reuses a gate that
already reached you. If creation failed before publication, SASE can try twice more with
distinct gate IDs. If neither retry succeeds, one `escalation_chop` inbox notification
carries the question and option labels or the plan file. That notification has no
decision buttons. The original agent's chat stays intact.

The [scheduler](../automation/scheduler-default-routines.md#waits-10-second-interval)
checks unfinished incidents after a two-minute grace period.

- **Reserved but never adopted:** the incident is `cancelled` if you stopped it,
  otherwise `failed`. SASE passes any withheld decision back to you.
- **Lost:** a launched successor with no live process, gate, or monitor is `failed`, and
  any withheld decision goes back to you. A successor waiting on its own gate or monitor
  is not lost. If that gate or monitor settles and its follow-up fails or never
  launches, the incident is `failed` too.

A **strand** outcome is read from the bead. It is `resolved` once the bead is closed,
and `forwarded(stranded)` if the bead strands again. Until then the incident stays
`launched`. A strand has no withheld gate, so a failure restores the stranded alert.

A **voluntary** escalation (`sase_escalate` / `sase agent escalate`) may carry withheld
questions, a withheld plan, or no payload. The Agents tab Enter target follows that
shape: `View withheld questions`, `View withheld plan`, or `View escalation`. With no
payload there is no gate to republish, so a failure sends an inbox notification instead.

## Related

- [Agent commands](../cli/agent.md) — Look up the `sase agent` command tree.
- [Agent sessions](agent-sessions.md) — Look up sequential agent sessions and their
  shared history.
- [Agents tab](../tui/agents-tab.md) — Look up the escalation chip and Enter targets.
