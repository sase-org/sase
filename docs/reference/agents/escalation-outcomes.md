---
title: "Escalation outcomes"
description: "Read per-trigger escalation outcomes from the durable incident ledger."
---

`sase agent escalation list` summarizes escalation incidents without changing the
ledger.

## Command

```sh
sase agent escalation list [--since DURATION] [--json]
```

Running `sase agent escalation` is the same as `sase agent escalation list`.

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

The report is a policy review signal. Revisit the escalation policy if roughly 70% or
more of resolved successor turns forward the boundary to a human after a month of data.

## Related

- [Agent commands](../cli/agent.md) — Look up the `sase agent` command tree.
- [Agent sessions](agent-sessions.md) — Look up sequential agent sessions and their
  shared history.
