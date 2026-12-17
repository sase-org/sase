---
title: Approved launch
description: Launch grants, admission limits, holds, and uncertain submissions.
---

# Approved launch

Approved launch is [off by default](#kill-switches) and lets the scheduler start an
`open` task from a grant without a separate
[triage decision](bead-triage.md#standalone-task-workflow).

## The domain

- **Grant.** A human or a bridge (an integration that submits work to SASE) authorizes a
  single task. The grant records who approved it (`by`), the source (`via`), a request
  ID, a generation, and the grant time. Repeating the same request returns the original
  grant. Reusing a request ID in the same project for a different bead or generation
  fails.
- **Source report.** The bridge reports whether it accepts work and how many
  [worker returns](bead-cli-records.md#sase-bead-return-id) await review. Even a manual
  grant needs a current report matching its `via` value.
- **Reservation.** Before submitting work, the scheduler reserves the combination of
  project and request ID. An acknowledgement records the
  [SASE proc](../glossary.md#proc) ID. If submission is uncertain, the reservation
  prevents an automatic retry.

These records live in `approved_launch.sqlite` under the local SASE state directory.
Other hosts receive no grants through bead synchronization. Editing a bead cannot
authorize a launch.

## Admission predicates

The
[checks routine](../automation/scheduler-default-routines.md#checks-5-minute-interval)
evaluates active grants oldest first. The first matching row determines the result. A
**hold** lasts until the condition clears. A **deferral** means this pass has reached
its limit. **Retirement** ends consideration of that grant.

| Condition                                                           | Result                                        |
| ------------------------------------------------------------------- | --------------------------------------------- |
| Admission is paused                                                 | Hold with `admission paused`                  |
| The bead cannot be found                                            | Hold with `bead unavailable`                  |
| The bead has left `open`, including a move to `ready`               | Retire                                        |
| A dependency is active                                              | Hold with `waiting on <bead>`                 |
| The report is missing, future-dated, or older than `report_max_age` | Hold with `source unknown`                    |
| The source reports `off` or `tripped`                               | Hold with `source paused` or `source tripped` |
| Unreviewed returns reach `unreviewed_hold`                          | Hold with `review backlog`                    |
| The daily limit is reached                                          | Hold with `daily cap reached`                 |
| The limit for this pass is reached                                  | Defer with `tick cap reached`                 |
| A launch is proven or its reservation was released                  | Retire                                        |
| A reservation exists without proof of launch                        | Hold with `launch unproven`                   |
| All checks pass                                                     | Reserve and submit the task                   |

## Latency

`bead_task_triage` checks grants every five minutes by default. The interval controls
when the scheduler considers a grant. Holds, limits, and runner availability can delay
the start of work.

## Kill switches

The [`approved_launch` flag](../config/integrations.md#feature_flags-approved_launch) is
off by default. Turning it off stops admission and preserves recorded grants.
`sase bead approved-launch pause "<reason>"` suspends admission across sources until
`sase bead approved-launch resume`. An inactive or missing source report affects only
grants from that source.

## Configuration

The [`bead.approved_launch` settings](../config/automation.md#bead-approved_launch) set
the daily limit (measured from midnight in New York), limit per pass, review backlog
threshold, and maximum age of source reports. Each new reservation counts toward the
daily limit, even if later released.

## CLI

[`sase bead approved-launch`](../cli/bead.md#sase-bead-approved-launch) supports
`--json` on every subcommand.

| Subcommand         | Effect                                                                                                                                                         |
| ------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `status`           | Shows the pause state, grants, reports, reservations, and admissions for the current New York day. `status --json` retains counts by date in `daily_counts`.   |
| `dry-run`          | Evaluates each grant without submitting work, using the actual current-day admission count and zero admissions for this pass. It skips the feature flag check. |
| `grant` / `revoke` | Records permission for a task or withdraws an unused grant by request ID.                                                                                      |
| `pause` / `resume` | Suspends or restores admission on this host.                                                                                                                   |
| `resolve`          | Settles a single uncertain reservation by bead ID.                                                                                                             |

`grant` stores the supplied bead ID and any explicit `--project` value verbatim.
Admission matches the full bead ID and project key. Without `--project`, SASE infers the
project from the bead ID or falls back to the current project. `revoke` requires
`--project` when the request ID matches grants in multiple projects.

If the bead has left `open`, the scheduler retires the grant before checking for proof
of launch. For an `open` bead, a live agent working on it or a completion marker can
confirm the launch.

`resolve` accepts a full ID or suffix matching exactly one `reserved` or `submitted`
entry. With `--launched`, it records your confirmation that the launch happened. Without
it, the reservation is released. A retry then needs a new grant with a new request ID.

Only `status` and `dry-run` are available inside an agent run. The agent identity check
refuses writes with exit code 2.

## Plugin API

The `sase.bead.approved_launch` module exposes the same journal to integrations.

- `grant(project, bead_id, *, request_id, generation, via, by=None)` and
  `revoke(project, request_id)` manage grants.
- `report_source(via, *, intake, unreviewed)` updates the source's report.
- `reservation(project, request_id)`, `status()`, and `dry_run(...)` read state.
- `pause(reason)`, `resume()`, and `resolve(bead_id, launched=...)` control admission.

These write operations refuse callers inside an agent run or with unreadable agent
identity.

## Related

- [Starting bead work](bead-work.md)
- [Bead lifecycles](bead-lifecycles.md)
