---
title: Commit expectation outcomes
description: How to read commit outcomes, notifications, and missing commit reasons.
---

# Commit expectation outcomes

SASE tracks whether a worker landed a commit or explained why work ended without one.
The host records this expectation for coders implementing approved tales and for workers
implementing phases or tasks directly. Direct phases include `xsmall`, `small`,
`medium`, and older phases with no size. A tale or direct phase can set
`expect_commit: false` to make the commit optional.

In [bead work](../work-units/bead-work.md#task-launches), a phase or task that starts
with planning has no commit expectation for that step. This includes `large` and
`xlarge` workers launched with `#plan`. Workers implementing the approved plan receive
their own expectations. Land agents and research swarm members have no project commit
expectation from bead work.

## Outcomes

Each assignment settles once its work ends. When a monitor, gate follow-up, or handoff
successor continues the assignment, that later turn settles it instead.

A chain that ends at a monitor or gate with no follow-up settles `unexplained`, with
that ending as its cause. Examples are a monitor without `--next`, a stopped or lost
monitor, a gate branch with `prompt: null`, or an unanswered gate with no declared
branch. A cause reads like `ended at --gate answered reject (no follow-up)`. No
`NO_COMMIT_REASON` explains such an ending. When a clean agent stages a monitor that has
neither a `--next` follow-up nor a prepared completion, `sase final context` warns about
this outcome before the turn ends.

| Status          | Shown as                                    | Tone        |
| --------------- | ------------------------------------------- | ----------- |
| `met`           | `met · 1 commit` (or upheld deferrals)      | quiet       |
| `pending`       | a later turn of the assignment settles it   | quiet       |
| `explained`     | `NO COMMIT (<kind>): <detail>`              | loud or dim |
| `unexplained`   | `NO COMMIT (unexplained): <cause>`          | loud        |
| `optional_none` | `no commit (optional)` for opted-out work   | dim         |
| `unavailable`   | `unavailable · <error>` when evidence fails | dim         |

An explained outcome is loud only for the `blocked` and `incomplete` kinds. The other
kinds (`already_done`, `no_change_needed`, `non_repository_work`, `delegated`) stay dim.
An agent explains a clean finish through the `NO_COMMIT_REASON`
[output variable](output-variables.md#no-commit-reason).

## Surfaces

- **Agents tab.** The row shows `⊘ no commit: <reason>` in amber for loud outcomes and
  dim amber for other explanations or optional work. The detail header shows the full
  reason and any warnings. `unavailable` appears only in the header. A session shows the
  latest recorded outcome unless a newer turn is in progress. Clan containers have no
  commit badge.
- **⊛ FINAL receipt.** Loud and dim outcomes add one line under the finalizer lines: an
  amber `⚠` for loud outcomes, a dim `○` otherwise. Quiet outcomes add nothing.
- **Notification.** A loud outcome sends one notification from the `commit-expectation`
  sender. Opening it jumps to the agent.
- **Bead note.** An `explained` or `unexplained` outcome appends one
  `NO COMMIT (<kind>): <detail>` or `NO COMMIT (unexplained): <cause>` note to the
  assigned bead, so epic landers can audit phases that ended without a commit.
- **`sase agent show`.** A `Commit expectation:` line shows the newest settlement of the
  agent's assignment.
- **`sase final status`.** Pretty output adds a `COMMIT EXPECTATION` line. JSON output
  adds a top-level `commit_expectation` block with the status fields, the rendered
  `line` and `tone`, and the `artifacts_dir` of the turn that settled it.

The notification and the bead note are each sent at most once per assignment. Replayed
receipts, retries, monitor resumes, and re-settled turns never repeat them.

`sase var list --key NO_COMMIT_REASON` lists the reasons agents have given, newest
first.

## Related

- [Agent output variables](output-variables.md)
- [Agent statuses](../tui/agent-statuses.md)
- [`sase final`](../cli/final.md)
