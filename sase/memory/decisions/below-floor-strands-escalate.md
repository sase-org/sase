---
keyword: Below-Floor Strands Escalate
aliases:
  - below-floor strands escalate
  - strand recovery ordering
summary:
  No agent turn below the strand floor leaves a bead stranded without one at-floor
  recovery attempt; the actual final agent turn is chosen by one sase-core ordering.
metadata:
  status: accepted
  decided: 2026-12-17
---

**Claim.** No agent turn below the strand floor (default `@xlarge`) leaves a bead
stranded for a human without one at-floor recovery attempt. "The turn that stranded" is
the actual final agent turn of the session. It is chosen by one sase-core ordering:
`ended_at`, then the later `started_at`, then name. A session root's mirrored done
marker never outranks the member it mirrors. Python gathers per-member facts and never
re-implements that choice. Strand recovery is on by default. The `kept` and `unclosed`
causes escalate. The only exits are stated, recorded fail-opens or exemptions: pinned
typed models; crash and host causes (`lost`, `failed`, `followup_failed`,
`close_failed`, `child_landed`), which auto-restart or host completion own; human stops,
kills and hijacks; strands before the rollout cutoff; missing last-turn artifacts; and
an `@xlarge` successor that strands again. See [[decisions/escalation-floors]].

**Why.** The `sase-1zk.8` incident: a plan→code session stranded its bead after its
`@medium` coder, but a name tie-break picked the mirrored planner as the last turn, so
both the chop and the manual Escalate path returned `at_or_above_floor`. Rejected
alternatives: a Python-side tie-break (it duplicated the Rust ordering and had already
drifted in the same wrong direction), and re-stamping or dropping the root's mirrored
`finished_at` (display surfaces depend on it, and legacy records would still tie).

**Cost.** Every member read now includes a finalizer-submission read. With strand
recovery on by default, fresh installs launch `@xlarge` successors without opting in.

**Reopens when.** Session roots stop mirroring their final member, or the
`escalation-floors` reopen condition fires.
