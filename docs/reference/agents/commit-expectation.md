---
title: Commit expectation outcomes
description:
  Look up where a commit-expected agent's settled outcome appears and how loud it is.
---

# Commit expectation outcomes

This reference lists the outcomes a commit-expected agent can settle with and the
surfaces that show them. Coders of approved tales, epic phase workers, and task-bead
workers are expected to land a commit or say why not. The policy is active only when the
`expected_commit_policy`
[feature flag](../config/integrations.md#feature_flags-expected_commit_policy) is on.

## Outcomes

Each assignment settles once its work ends. When a monitor, gate follow-up, or handoff
successor continues the assignment, that later turn settles it instead.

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
