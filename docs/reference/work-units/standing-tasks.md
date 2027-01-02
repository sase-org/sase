---
title: Standing tasks
description:
  List, create, check, start, pause and resume standing tasks, see how a run starts and
  how it is judged, and inspect a task's run history.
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

A scheduled job run whose result proposes agents (`proposed_launches`) without naming
`standing:` launches nothing. The job run ends as `action_failed` with an error naming
both steps to fix it (add `standing:` and run `sase standing new`), and SASE sends one
notification per job. The `scheduled_agents_require_standing_task` sunset flag (on by
default) controls this check: turning it off restores launching with a warning in the
job output and `sase axe job doctor`. Manual runs (`sase axe job run`, TUI `r`),
mentors, hooks, and recovery agents are unaffected.

### Review every run

With `review: each` the job launches no agents itself. It asks an installed
[review plugin](../../contribute/plugin-api.md#standing-review-plugins) for a task in
which you review the run. The plugin starts the agent, and its bead is the run.

- The job must propose exactly one launch. Its prompt, `model` and `effort` become the
  task's recipe. The plugin decides about names, tribes and runner limits.
- Until you finish the review, the next check finds the same task and starts nothing
  else. The other limits stay the same: a paused or closed task, the daily limit and
  items that are set aside.
- The plugin closes the bead. The job's next due check then judges the run as `fixed` or
  `missed`. If the work was canceled or replaced, it counts as neither.
- SASE stores that verdict in the bead's type fields, so every machine sees it. Two
  misses on an item and three misses in a row have the same effect as for other runs.
- No other run starts before that verdict. If it is still missing after six hours, or
  after two days while the check is `undecided`, SASE sends one notification with the
  reason. Resuming the task goes on without it.
- If no plugin can make or find the task, the job reports an error and launches nothing.
  It never starts an unreviewed run instead.

A check can still fail right after a good fix, for example when only the next nightly
job can prove it. Such a check should report
[`undecided`](#report-that-it-is-too-early-to-tell) with a reason until it can tell, or
the fix counts as a miss. That is not an error: the run keeps waiting for its verdict,
and no other run starts. Keep `check_error` for a check that did not work.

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

### Report that it is too early to tell

A check that works but can't answer yet reports `undecided` with a `reason`. An older
SASE rejects this status, so ask the SDK first:

```python
status = "undecided" if invocation.can_report_undecided else "check_error"
result = JobResultBuilder(status=status, reason="no nightly build has tried the fix yet")
result.write(context=invocation.context)
```

`can_report_undecided` is true when the runner set `accepts_undecided` in the
[job context](../automation/scheduler-jobs.md#script-jobs) and the script's own
`sase-core-rs` knows the status. The two can come from different environments.

- The result must omit `findings`, since even an empty list claims that everything is
  true. It can't propose launches either.
- The job run ends as `no_op` with that reason. It is no error, and `run_every` counts
  from it as usual.
- With `checkpoint: on_action_success` the committed checkpoint stays where it was. The
  other policies have already advanced. A skipped trigger counts as true, so a job that
  waits for outside evidence needs a trigger that fires again.

## Check or start a run yourself

```bash
sase standing check sase-s1
sase standing start sase-s1 -w "The big refactoring just landed"
```

`check` runs the job's check as a scheduled tick would, prints what is false, and starts
nothing. Both commands take a bead ID or a job name, and need a machine that has the job
configured. If the job covers several projects, add `-P PROJECT`.

`start` checks first and starts a run if the statement is false. It skips the schedule,
the trigger's threshold, the daily limit and `once_per`. The other rules still hold: no
second run while one is open, no run on a paused task, and nothing for an item that is
set aside. The job's `inhibit_if` guards apply too. If no run can start, the command
says why.

Inside an agent, `start` only asks. It records a run that is `ready`, prints its ID, and
the agent's turn goes on. An agent can have one open request per task. The next
[TaskTriage gate](../automation/notification-gates.md) shows you the reason and what the
check said:

- **Launch** checks again and starts the run. If nothing is left to do, the request
  closes as `already_true`.
- **Close** cancels the request.

If the job has [`review: each`](#review-every-run), a start asks for a task in which you
review the run. The bead of that task is the run, so an approved request closes as
canceled and names the task.

This gate offers no Snooze, and Launch takes no feedback, because the job's
configuration owns the prompts.

While another run is open or the task is paused, the request keeps waiting and SASE
raises no gate for it. If you approve one that can't start yet, SASE says why and asks
again once it can.

## How a run ends

A run lasts until its last agent has ended. That includes the later turns of an agent
after a monitor or a gate, and an agent that comes back after a restart of the machine.
Then SASE checks the statement again, on the next tick of the routine:

1. It waits until the project's main checkout contains every commit the run landed. An
   older checkout would still show the old problem.
2. It evaluates the job's trigger. If the trigger doesn't fire, the statement is true.
3. Otherwise it runs the job script as a dry run and reads its findings.

Only the items the run worked on count. The verdict closes the run:

| Verdict        | Meaning                                                                   |
| -------------- | ------------------------------------------------------------------------- |
| `fixed`        | The items are no longer found                                             |
| `missed`       | An item is still found, whether the agent reported success or failure     |
| `interrupted`  | An item is still found, but an agent vanished, was stopped or never began |
| `already_true` | No agent ran, and the items are gone anyway                               |

The run's return holds the evidence from before and after, such as `739 → 712 lines`,
and the landed commits. A run that fixed only some of its items lists the rest as still
false.

When an agent is over for good, SASE saves on the run's bead how it ended: its full
name, outcome, model, times, tries and commits, with the subject of its first commit.
The bead of a reviewed run gets the same for the agent that owns it. If that fails, the
next tick tries again. So you can dismiss an agent before its run has a verdict, and the
run is still judged by how the agent ended.

An agent that wasn't done also gets a cause, with the first line of its error if there
is one:

| Cause                  | Meaning                                                   | Counts as   |
| ---------------------- | --------------------------------------------------------- | ----------- |
| `crashed_before_reply` | SASE crashed before the agent wrote a word or used a tool | interrupted |
| `failed_before_reply`  | The same, but the provider failed and not SASE            | interrupted |
| `never_started`        | Stopped or dismissed before it got a slot                 | interrupted |
| `stopped`              | A person stopped it while it worked                       | interrupted |
| `vanished`             | Its process is gone and nobody asked for that             | interrupted |
| `failed`               | It replied and then failed                                | missed      |

A bead store can be public, so the error keeps only the last part of each full path.
Runs that ended before SASE saved all this are filled in once, from what the machine
still has of the last 14 days. Their verdicts don't change.

A check that fails or can't tell settles nothing. SASE tries again on every tick, and no
other run starts until then. A job that reports no findings is judged for the whole
project.

A documentation refresh advances its own checkpoint once its agents succeed, and the
trigger looks only at that checkpoint. So `fixed` proves that its agents finished. It
doesn't prove that the docs are right. For a run that you start below the trigger's
threshold, `fixed` proves even less, because the trigger wouldn't fire anyway.

### When SASE stops trying

- **Two misses on one item** set it aside for seven days, or until you resume the task.
  The other items go on.
- **Three misses in a row** pause the task.
- **An interruption** isn't a miss. The item gets one free retry. A second interruption
  in a row on the same item counts as a miss.

SASE sends one notification when an item is set aside and when the task pauses. It also
sends one when no agent of a run has started after six hours, with what the run waits
for, and one when a run ended six hours ago and could not be checked. While the check is
`undecided`, that last one waits for two days. Each names the bead and the command to
run next.

### Compare before you switch

With `runs.observe: true` the job launches as if there were no standing task, and needs
no bead. SASE records one line per scheduled tick with what the task would have done and
why, and one per ended launch with the verdict it would have given. The records are in
`standing_observe.jsonl` in the job's state directory. They also serve as the run
history for the next decision, so the daily limit, set-aside items and pauses show up in
them. Observing sends no notifications.

`sase standing check JOB --observed` prints the recorded launches and verdicts, and each
point where the task would have done something else.

## Pause, resume and close

```bash
sase standing pause sase-s1 -r "Waiting for the release"
sase standing resume sase-s1
sase bead close sase-s1 --note "This project no longer publishes docs"
```

Pausing prevents new runs and records the reason. Resuming clears the pause and resets
the starting point for counting misses. A person can resume an open task before it
pauses. Agents must ask a person through `/sase_gate` to create, pause or resume a task.
They can [request a run](#check-or-start-a-run-yourself) themselves. A `+1` adds
evidence without changing the task's status.

Canceling a run stops its agents, also those that still wait in the queue. The task
stays open, so the next check can start another run. Canceling the standing task cancels
its open run too. Closing the task as done lets that run finish.

## Read the runs

```bash
sase bead list -T standing
sase bead show sase-s1
sase bead list -T run -s closed
```

An active run makes the standing task read as `running`. `sase standing` and the TUI
details say `waiting` instead while none of the run's agents has started, and what they
wait for. Only the machine that runs the job can tell. The task can have at most one
active run. Each run has its own bead and links back through `works_on` with
`close: never`. Its temporary dependency goes away when it ends. The **RUNS** section
shows the total and up to 20 runs, newest first, including completed work. Open an
individual run to see the item, evidence, verdict and return.

## In the TUI

The Beads pane marks a standing task with `⟳` and a state:

| Mark | State   | Meaning                                                     |
| ---- | ------- | ----------------------------------------------------------- |
| `●`  | running | A run is open                                               |
| `◌`  | waiting | Details only: a run is open, but no agent of it has started |
| `‖`  | paused  | No new run starts until you resume it                       |
| `○`  | open    | Nothing is running                                          |
| `✓`  | true    | Details only: the last check on this machine found nothing  |
| `!`  | error   | Details only: the last check on this machine failed         |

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
