---
keyword: Below-Floor Human Boundaries Escalate Before a Human
aliases:
  - escalation floors
  - below-floor escalation
summary:
  Host-enforced capability floors route below-floor human boundaries through one
  durable, same-session successor before a human sees them.
metadata:
  status: superseded-in-part
  superseded_by: decisions/below-floor-strands-escalate
---

> _Superseded in part:_ the "An eligible kept or unclosed strand may receive one
> recovery attempt" clause is retired. Below-floor strands are now governed by
> [[decisions/below-floor-strands-escalate]].

**Claim.** A question or plan boundary from an agent below its configured capability
floor goes to one bounded, durable successor at the floor before it reaches a human. An
eligible kept or unclosed strand may receive one recovery attempt under the same rule.
The successor takes over the work and preserves the original boundary. If no floor
target exists, the chain is full, or the budget is spent, the original human boundary
proceeds with a stated fail-open reason. Every attempt records its outcome so the policy
can be reviewed against observed data.

**Why.** A voluntary skill relies on the lower-capability agent to recognize and route
its own boundary, while a one-rung ladder can leave a successor below the configured
floor. A stage-time `human_only` classifier adds an unreliable judgment before consent
questions reach the user. Host enforcement gives every front door one policy, and the
durable episode budget bounds cost and prevents repeated escalation through renames or
forks.

**Cost.** A human may wait for one additional agent turn, and that successor can still
forward the boundary. The ledger, adoption fallback, and incident reconciliation add
durable state and operational complexity. Cross-provider fallback can change provider
when the original provider has no candidate at the required floor.

**Reopens when.** After at least a month of outcomes data, a forward rate of roughly 70%
or more means the policy should be revisited. Reconsider the floors, triggers, and
successor prompt against the recorded forward categories and fail-open reasons.
