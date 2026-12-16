---
title: Approved launch
description: How granted task beads are admitted under core caps on the TaskTriage tick.
---

# Approved launch

Approved launch admits granted task beads without a per-launch gate, under caps Bryan
controls. A bridge (or a human) records a grant; the `bead_task_triage` tick admits it
by submitting the normal task launch. The host-local journal is the only launch
authority: grants are not a bead field, so a forged bead field launches nothing.

Admission runs only while the `approved_launch` beta flag is on. With the flag off,
granted beads are never admitted and grants stay recorded.

## The domain

- **Grant.** A per-bead record with provenance: `by` (the trusted bridge identity, for
  example `bridge:bob_sase`, or a human login), `via` (the source tag, for example
  `bob-tag`), `request_id`, `generation`, and `granted_at`. An exact retry returns the
  prior row; a second grant for the same `(project, request_id)` with a different bead
  or generation is refused as a collision.
- **Source report.** Each bridge reports
  `{via, intake: on|off|tripped, unreviewed, observed_at}` every tick. A missing or
  stale report holds that source's grants; unknown never admits.
- **Reservation.** Admitting reserves `(project, request_id)` in the journal
  idempotently, submits through `submit_task_launch_task`, then records the proc id and
  acknowledgement. A submission whose acknowledgement is unknown stays reserved and is
  never resubmitted. A later pass marks it launched once proven (a live agent names the
  bead, the bead is in progress, or a `done.json` exists). A human can resolve it with
  `sase bead approved-launch resolve`.

The journal lives at `approved_launch.sqlite` under the SASE state root, outside every
git store. Only athena's bridge grants, and the journal is host-local, so admission
elsewhere finds no grants and does nothing.

## Admission predicates

The tick evaluates granted beads in grant order. The first failing predicate wins:

| #   | Predicate                                                                    | Hold reason (≤ 6 words)                        |
| --- | ---------------------------------------------------------------------------- | ---------------------------------------------- |
| 1   | admission not paused                                                         | `paused`                                       |
| 2   | bead still `open` (closed or in progress retires the grant)                  | (retired, no hold)                             |
| 3   | no active blocker                                                            | `waiting on <bead>`                            |
| 4   | source report present and younger than `report_max_age` (default 10 m)       | `source unknown`                               |
| 5   | source `intake == on`                                                        | `source paused` / `tripped`                    |
| 6   | source `unreviewed < unreviewed_hold` (default 8)                            | `review backlog`                               |
| 7   | today's admitted count `< daily_cap` (default 12, New York day)              | `daily cap`                                    |
| 8   | this pass's admitted count `< tick_cap` (default 5)                          | (deferred, no hold)                            |
| 9   | no reservation for `(project, request_id)` yet; no live agent named the bead | `launch unproven` if a reservation lacks proof |

## Latency

Admission runs on the TaskTriage tick (every 5 minutes), so a granted request launches
within about 5 minutes of its grant.

## Kill switches

Three independent switches stop launches without deleting grants:

- the `approved_launch` flag off (grants stay recorded),
- `sase bead approved-launch pause` (grants hold with `paused`),
- the bridge's source report with `intake` off or tripped, or no fresh report at all
  (grants hold with `source unknown`).

A hold past the bridge's own horizon hands the bead back to ordinary triage; see the
bridge runbook.

## Configuration

`bead.approved_launch` in the machine config:

| Key               | Default | Meaning                                                           |
| ----------------- | ------- | ----------------------------------------------------------------- |
| `daily_cap`       | `12`    | Task beads admitted per New York day                              |
| `tick_cap`        | `5`     | Task beads admitted per TaskTriage pass                           |
| `unreviewed_hold` | `8`     | Unreviewed returns a source may carry before its grants hold      |
| `report_max_age`  | `10m`   | How long a source report stays fresh (`600`, `600s`, `10m`, `1h`) |

## CLI

`sase bead approved-launch {status,dry-run,grant,revoke,pause,resume,resolve}`. Every
subcommand supports `--json`. `status` and `dry-run` only read; `dry-run` prints the
decision per granted bead and never submits. `grant`, `revoke`, `pause`, `resume`, and
`resolve` are human verbs and refuse inside an agent run.

## Plugin API

`sase.bead.approved_launch` is the stable bridge-facing API:

- `grant(project, bead_id, *, request_id, generation, via, by)` and
  `revoke(project, request_id)` — the two setters (an axe job, not an agent).
- `report_source(via, *, intake, unreviewed)` — the per-tick source report.
- `reservation(project, request_id)`, `status()`, `dry_run(...)` — reads.
- `pause(reason)`, `resume()`, `resolve(bead_id, launched=...)` — humans.

Every writer refuses inside an agent run and fails closed when caller identity cannot be
read.
