---
title: Standing tasks
description:
  List, create, pause and resume standing tasks, read local scheduler results and
  inspect a task's run history from the command line or the TUI.
---

# Standing tasks

A standing task keeps track of a statement a scheduled job checks, such as "Docs match
the code". Its title is the statement. It stays open until a person closes it, even when
a run succeeds.

## List tasks and checks

```bash
sase standing
sase standing list -f json
```

The list covers enabled projects. Paused tasks, failed checks, unavailable stores and
jobs missing a task appear before routine activity. A missing task means an enabled job
names a standing key that has no bead in its target project. A closed task keeps its
key.

Each row pairs the bead with this machine's scheduled check for that job and project.
Manual runs and dry runs don't replace it. A task can be visible on a machine where the
job is absent or has no recorded checks. Neither case tells you whether the statement is
true. JSON returns an array with the project, key, job, bead ID, title, state, reason
and last check. A missing check is `null`.

## Create or reopen a task

```bash
sase standing new refresh_docs -P sase -t "Docs match the code"
```

The job must have a project target and a `standing` key in its configuration. For
example, `standing: docs` selects the task with external reference `standing:docs` in
each target project. The job configuration owns the schedule, check and prompts.

Run `sase standing new` to choose from the configured jobs. Use `routine/job` and
`-P PROJECT` to narrow the choices. Review the last local check before confirming. If
the key belongs to a closed task, SASE offers to reopen that ID with its original title
and history. An open task already owns its key, even while paused.

## How a job starts a run

Set two keys on a job that has a project target. A target's `overrides` can change both.

```yaml
standing: file-size
runs:
  per_day: 12 # runs per calendar day
  review: misses # or: each
  observe: false # true: launch as if there were no standing task
```

When the job's check proposes agents, SASE first asks whether a run may start. The task
must be open and not paused, no other run may be open, and today's limit must not be
used up. An item that was missed twice is set aside for seven days while the other items
continue. If a run can't start, the job launches nothing and its job run gives the
reason. A bead store that can't be read also starts nothing.

Otherwise SASE records the run, publishes it, and only then launches. One run covers
every agent of that launch. After a crash, the job's next tick finds the same run and
finishes the same launch. If no agent could start, the run ends as `interrupted`.

`review: each` needs a review plugin. Without one the job launches nothing. A scheduled
job that launches agents without `standing` still works, but its output and
`sase axe job doctor` warn that a later version will refuse it.

### Report findings

The job script should list everything that is false now as `findings`, including what it
does not propose yet. Each finding has an `item`, its `evidence` and an optional
`title`. An empty list means that everything is true. A proposal can name the `item` it
works on.

```python
from sase.jobs import JobResultBuilder

result = JobResultBuilder(summary="files: over_limit=1")
result.add_finding("src/large.py", "900 lines", title="Split large.py")
result.propose("Split src/large.py.", "gh:sase-org/sase", item="src/large.py")
result.write(context=invocation.context)
```

`invocation` comes from the [job SDK](../automation/scheduler-jobs.md)'s
`load_job_invocation`. `context.set_aside` lists the items that no run may work on for
now. Skip those and propose the next one. A job that reports no `findings` counts as one
finding for the whole project whenever it proposes a launch.

## Pause, resume and close

```bash
sase standing pause sase-s1 -r "Waiting for the release"
sase standing resume sase-s1
sase bead close sase-s1 --note "This project no longer publishes docs"
```

Pausing prevents new runs and records the reason. Resuming clears the pause and resets
the starting point for counting misses. A person can resume an open task before it
pauses. Agents must ask a person through `/sase_gate` to create, pause or resume a task.
A `+1` adds evidence without changing the task's status.

Canceling a run stops its agents, also those that still wait in the queue. The task
stays open, so the next check can start another run. Canceling the standing task cancels
its open run too. Closing the task as done lets that run finish.

## Read the runs

```bash
sase bead list -T standing
sase bead show sase-s1
sase bead list -T run -s closed
```

An active run makes the standing task read as `running`. The task can have at most one
active run. Each run has its own bead and links back through `works_on` with
`close: never`. Its temporary dependency goes away when it ends. The **RUNS** section
shows the total and up to 20 runs, newest first, including completed work. Open an
individual run to see the item, evidence, verdict and return.

## In the TUI

The Beads pane marks a standing task with `⟳` and a state:

| Mark | State   | Meaning                                                    |
| ---- | ------- | ---------------------------------------------------------- |
| `●`  | running | A run is open                                              |
| `‖`  | paused  | No new run starts until you resume it                      |
| `○`  | open    | Nothing is running                                         |
| `✓`  | true    | Details only: the last check on this machine found nothing |
| `!`  | error   | Details only: the last check on this machine failed        |

Runs are folded under their task and don't count as tasks of their own. Press `l` to
show the newest 20 and a count of the rest, or `h` to fold them. The history unfolds
even while the filter hides closed beads. A filter that matches only a run shows that
run under its task.

The details show the last check, how many of the day's runs have started, the items that
are set aside, and the runs. A machine that doesn't run the job says so instead of
showing a check. The preview reader and the prompt's bead card show the same facts.

Press `z` to pause a task with a reason, or to resume a paused one. The scheduler owns
both kinds of bead, so `w` and `s` refuse a standing task or a run. On the Agents tab,
an agent that a run launched lists the run's bead under **Beads**.

## Related

- [Standing command options](../cli/standing.md)
- [Runs on a bead](beads.md#runs-on-a-bead)
- [Reading beads](bead-cli-inspection.md#runs)
