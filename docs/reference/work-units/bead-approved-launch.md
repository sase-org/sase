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
  project and request ID. Just before it submits, it records the planned
  [SASE proc](../glossary.md#proc) ID. The reservation therefore shows whether a submit
  may have happened: one that never reached that point can
  [resume](#interrupted-launches), and any other prevents an automatic retry.

These records live in `approved_launch.sqlite` under the local SASE state directory.
Other hosts receive no grants through bead synchronization. Editing a bead cannot
authorize a launch.

## Admission predicates

An admission pass evaluates active grants oldest first. Two jobs run the same pass, one
at a time: [`approved_launch_admission`](#latency) and `bead_task_triage`. The first
matching row determines the result. A **hold** lasts until the condition clears. A
**deferral** means this pass has reached its limit. **Retirement** ends consideration of
that grant.

| Condition                                                           | Result                                                                            |
| ------------------------------------------------------------------- | --------------------------------------------------------------------------------- |
| Admission is paused                                                 | Hold with `admission paused`                                                      |
| The bead cannot be found                                            | Hold with `bead unavailable`                                                      |
| The bead has left `open`                                            | Retire (proves `in_progress` or live-worker reservations; releases unproven ones) |
| The submitted launch [started no agent](#refused-launches)          | Release the reservation and retire                                                |
| A dependency is active                                              | Hold with `waiting on <bead>`                                                     |
| The report is missing, future-dated, or older than `report_max_age` | Hold with `source unknown`                                                        |
| The source reports `off` or `tripped`                               | Hold with `source paused` or `source tripped`                                     |
| Unreviewed returns reach `unreviewed_hold`                          | Hold with `review backlog`                                                        |
| The daily limit is reached, unless this grant can resume            | Hold with `daily cap reached`                                                     |
| The limit for this pass is reached                                  | Defer with `tick cap reached`                                                     |
| An interrupted launch [can resume](#interrupted-launches)           | Finish the launch with its existing reservation                                   |
| A launch is proven or its reservation was released                  | Retire                                                                            |
| A reservation exists without proof of launch                        | Hold with `launch unproven`                                                       |
| All checks pass                                                     | Reserve and submit the task                                                       |

When a matching `reserved` or `submitted` reservation exists, moving the bead to
`in_progress` or observing a live agent working on it confirms the launch and marks the
reservation `launched` before retiring the grant (even if the live scan lags behind the
`in_progress` transition). Moving to `closed` or `ready` alone is not proof: without
prior `launched` state or a live worker on retirement, an outstanding reservation is
released when the grant retires, while historical `released` reservations stay
`released`. For an `open` bead, a live agent working on it or a genuine completion
marker confirms the launch.

## Interrupted launches

An update, a reboot, or a timeout can stop the scheduler after it reserves a launch and
before it submits one. Until the submit, the reservation records that none was
attempted.

A later pass finishes such a launch on its own if the reservation is at most 15 minutes
old and nothing proves the task already started. Every earlier check still applies, so a
pause or a new blocker holds it. Resuming reuses the reservation and does not count
toward the daily limit again. If preparation fails again, the next pass retries within
the same 15 minutes.

Otherwise the grant holds with `launch unproven` until the launch is proven or you
[resolve](#cli) it. That covers a launch stopped at or after its submit, a reservation
older than 15 minutes, and one recorded before SASE tracked submit progress. SASE never
submits these again on its own.

### Refused launches

A submitted launch can also fail before any agent starts, for example because the task's
`sase` block sets the model twice. When the launcher knows that, it records the reason
beside its own [SASE proc](../glossary.md#proc). The next pass then releases the
reservation and retires the grant, even if a new blocker, the source, or a limit would
hold new work. The launch still counts toward the daily limit, and SASE does not submit
it again. A pause still holds it, and any proof of a launch wins.

An exit code alone proves nothing. Without a matching record, the grant holds with
`launch unproven`.

## Latency

Recording a grant wakes the
[`approved_launch_admission` job](../automation/scheduler-jobs.md#builtin-approved_launch_admission),
which starts a pass within seconds. The job also looks once a minute, so a hold that has
cleared or a grant deferred by a limit is picked up then. `bead_task_triage` runs the
same pass every five minutes, even with that job disabled.

Admission reads agent artifacts only for projects with active grants. When no grants are
active, admission skips the scan entirely.

The scheduler starts no new launches once the admission pass reaches 45 seconds. It
counts remaining eligible grants as `admission_deferred` and checks them again on the
next pass. Scans, retirements, and launches already underway can finish after the
cutoff. Holds, limits, and runner availability can also delay the start of work.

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
| `dry-run`          | Evaluates each grant without submitting work, using today's count and zero admissions for this pass. It skips the feature flag check and the 45-second cutoff. |
| `grant` / `revoke` | Records permission for a task or withdraws an unused grant by request ID.                                                                                      |
| `pause` / `resume` | Suspends or restores admission on this host.                                                                                                                   |
| `resolve`          | Settles a single uncertain reservation by bead ID.                                                                                                             |

`grant` stores the supplied bead ID and any explicit `--project` value verbatim.
Admission matches the full bead ID and project key. Without `--project`, SASE infers the
project from the bead ID or falls back to the current project. `revoke` requires
`--project` when the request ID matches grants in multiple projects.

`resolve` accepts a full ID or suffix matching exactly one `reserved` or `submitted`
entry. With `--launched`, it records your confirmation that the launch happened. Without
it, the reservation is released. A retry then needs a new grant with a new request ID.

Only `status` and `dry-run` are available inside an agent run. The agent identity check
refuses writes with exit code 2.

## Plugin API

The `sase.bead.approved_launch` module exposes the same journal to integrations.

- `grant(project, bead_id, *, request_id, generation, via, by=None)` and
  `revoke(project, request_id)` manage grants. A recorded grant wakes admission.
- `report_source(via, *, intake, unreviewed)` updates the source's report.
- `reservation(project, request_id)` and `status()` read journal state. While a
  reservation is `reserved`, its `submit_phase` is `preparing` before a submit is
  attempted and `submitting` from then on. Older rows omit it.
- `build_evaluation_input(...)`, `issue_to_evaluator_dict(issue)`, and
  `evaluate(evaluation_input, *, now_unix=None)` run read-only admission evaluation
  without mutating the journal.
- `launch_proc_status(project, bead_id, proc_id)` inspects the exact task-launch proc
  and returns `"active"`, `"finished"`, `"missing"`, or `"unavailable"` without exposing
  command text, task data, or paths.
- `launch_refusal(project, bead_id, proc_id)` returns the `kind` and a one-line `reason`
  when that exact proc failed before any agent started, or `None` when that is unknown.
  `kind` is `"recipe"` (the same `sase` block fails every time), `"environment"`, or
  `"blocked"`. The reason quotes no task content, command, or path.
- `pause(reason)`, `resume()`, and `resolve(bead_id, launched=...)` control admission.

Write operations (`grant`, `revoke`, `report_source`, `pause`, `resume`, and `resolve`)
refuse callers inside an agent run or with unreadable agent identity; read operations
never refuse.

## Related

- [Starting bead work](bead-work.md)
- [Bead lifecycles](bead-lifecycles.md)
