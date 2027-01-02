---
title: Runner slots
description: How runner capacity admits queued agents, and what waiting.json records.
---

# Agent queued for a runner slot

An agent shown as `QUEUED` is at an admission boundary: it has finished every
dependency, bead, and time wait and is holding for runner capacity under its current
admission budget, or for an [agent hold](#held-agents) that matches it. The effective
global `max_running_agents` value is an integer capacity budget (configured default:
10). A normal launch claims `1.0` unit and a
[worker](config/agents-and-runners.md#roles) claims `2` by default, while
`%queue(weight=...)` / `%q(w=...)` can request a non-negative finite weight (`%q(w=0)`
adds no load but still takes its queue turn, waiting only while the fleet is exactly
full or over-committed). An authored budget in units (`%q:3`), as a multiplier
(`%q:1.5x`), or as a fraction (`%q:3/4`) replaces the global budget for this launch. If
the budget is below the launch's weight, its effective admission limit is lifted to that
weight (`max(budget, weight)`), and occupied weighted load plus the candidate's own
weight must fit within that limit. Without an authored budget, the machine's
`max_running_agents` limit is left alone, so a launch heavier than `max_running_agents`
stays blocked (`weight-exceeds-limit`).

sase's TUI Agents header splits two different counts. On the left,
`6 running · 3 monitoring` counts visible agents: those doing work now, then those only
waiting on a live monitor. On the right, `⌂athena cap 5/8` is this machine's reserved
runner capacity against `max_running_agents`. Serial sessions share one claim; `-w 0`
wait monitors hold 0. Compact density keeps the `cap` label (`cap 5/8`) and never shows
a bare `5/8`. The effective limit is an active machine-wide override from
`~/.sase/max_running_agents_override.json` first and merged configuration second. The
queued count includes implicit-cap waits and authored `capacity=` waits.

Admission starts the first waiter that fits its own admission budget, ordered by lower
numeric `%queue(priority=N)` first and then first-in, first-out within the same
priority. Non-fitting waiters are skipped instead of blocking later waiters that can
run. sase's TUI shows currently eligible waiters first, then parked waiters by current
blocker severity, with priority/FIFO preserved inside each group. Priority defaults to
`10` and does not age, so sustained higher-priority arrivals can starve default- or
lower-priority waiters. Parallel clan members wait for their own capacity even when
sase's TUI renders them as nested rows. Serial members ride a session claim that is
already live; after a processless gate releases capacity, the successor must transfer a
still-live claim or reacquire capacity normally. Workflow Python/bash steps and axe
Patch runners hold none of this capacity.

The bundled task, phase, and lander macros used by `sase bead work` author neither a
wait priority nor a queue weight. They run at the default priority, and at the weight
that the [table below](#which-weight-a-turn-claims) gives them: `1.0`, or the `worker`
role weight (`2` by default) for a lander or a phase that implements directly. A
project, user, config, or plugin override of any bundled macro supplies its own body and
may author a different priority or weight. A `sase bead work --capacity N` below an
agent's weight is lifted to exactly that weight. The same rule applies to multipliers
and fractions of the machine limit.

Selecting a ranked waiter in sase's TUI also shows a bounded `QUEUE` ladder in that same
capacity-aware order. Its heading, such as
`QUEUE · 5 waiting · 5 blocked · 23 of 32 units in use`, counts every waiter on the
machine, including any whose row is not loaded. A blocked waiter has a hold or needs
capacity it cannot have yet. It uses an amethyst accent wherever it appears; the accent
is display context, not a different status, because every entry is still `QUEUED`.
Waiting for its turn or yielding to a higher priority is not blocked. Each row ends with
a short reason, such as `waiting for 11 units`. The ladder includes the front, up to two
entries on either side of the selected waiter, and gap counts; short queues show all
entries, while long queues show at most seven actual queue entries. Explicit capacities,
non-default priorities, and non-default weights appear as `cN`, `pN`, and `wN` (an
explicit zero weight renders `w0`). This is current admission context, not an ETA or a
prediction that no new waiter will arrive, and its entries are not digit-jump targets.

A deprioritized waiter — one whose priority is numerically worse than the `10` default —
is additionally held back for a bounded deference window before it may claim a freed
slot, because the sort above only compares waiters already parked at that instant.
Dependency-chained work joins the queue seconds after its predecessor exits, so without
the window a long-parked `priority=20` agent would win the race against exactly the
normal-priority successor it was meant to yield to. Three properties matter when
diagnosing a wait that looks longer than the queue explains:

- **Default and better priorities are unaffected.** `priority=10` or lower claims on the
  first eligible poll, with no window and no marker churn.
- **The window is bounded and priority-scaled**, `min((priority - 10) * 3, 60)` seconds
  with the default [`runner_slots`](config/agents-and-runners.md#runnerslots) settings —
  30s at `priority=20`, capped at 60s from `priority=30` up.
- **It exits early and resets.** The waiter defers only while some live, unstarted agent
  that has not yet parked holds a better priority; on the first poll where no such agent
  remains it claims immediately. The window measures _continuous_ eligibility, so losing
  eligibility (a full cap, for example) clears it and the next window starts from
  scratch. This is deference only: no running agent is preempted and no waiter's
  priority improves over time.

The agent's own log records the transition with a single
`Deferring for up to Ns (priority N)` line, and `waiting.json` carries `eligible_since`
for the window currently in progress.

An explicit priority is also visible in sase's TUI, which is usually the fastest way to
confirm which value the queue actually used. A `QUEUED` row with authored capacity shows
the `cN` badge before its status, with rank and priority inside the parentheses
(`c9 (QUEUED #4/4 p20)`). The agent detail pane shows it in the
[`Queue:` field](#queue-field). The queue ladder shows any normalized non-default
priority as `pN` beside the entry it reordered. Press `w` on the agent to open the wait
modal and edit the priority in place.

To diagnose a wait, follow [Unstick a queued agent](../guides/unstick-queued-agent.md).
The launch's `waiting.json` carries the full admission state behind those steps.
`queue_capacity` is the persisted spelling of an authored integer per-launch capacity
budget, and `queue_capacity_explicit` says whether it was authored;
`queue_capacity_multiplier` stores a multiplier or fraction of the effective
`max_running_agents` value as a number (`20/32` is stored as `0.625`). Older
`wait_runners` records still read as the legacy spelling. A `1.5x` multiplier resolves
to `8` against an effective limit of `5` (lifted to the launch's own weight when the
resolved budget is smaller) and is recalculated on each queue poll. The TUI badge shows
the product, rounded up to a whole unit, with a star, `c8*` (`1/3` of 32 is `c11*`). The
star means "worked out from the machine limit". A share whose machine limit is not known
shows `c?`. The [`Queue:` field](#queue-field) gives the calculation and any lift to
weight. After upgrading, restart the TUI and service host. Older readers can treat
fractions such as `5/8` as an omitted budget. A waiter without an authored budget
records `queue_capacity: 0` with `queue_capacity_explicit: false`, and
`runner_admission_limit` in `sase agent list -j` shows the admission limit that applies
to that waiter. `slot_requested_at` is the FIFO request time, and
`runner_slot_queue_position` in `sase agent list -j` is its current capacity-aware
display rank among all live capacity waiters. `queue_weight` is the requested capacity
units, and `wait_priority` is the value used inside each eligible or parked ordering
group. `wait_priority_explicit` distinguishes a deliberate `priority=N` from the
implicit `10` default.

The slot gate runs in each agent process under a global file lock. It does not depend on
the scheduler, so restarting the scheduler does not release or repair a slot wait.
Immediate slot-participating launches become admitted before primary and
linked-workspace preparation; dependency, time, and fork waiters do not consume a slot
until those prerequisites resolve.

Runner-slot waiters share a host-wide capacity scan cache under `~/.sase`. The scan
skips completed records and records that cannot be live (stopped runs without live
markers or runs with a provably dead process), while retaining related lineage, claim
owner, and clan records used by admission. It still keeps uncertain records, including
those with missing or malformed process ids, so pruning does not change capacity
decisions.

After upgrading from a build that did not enforce weighted capacity, restart sase's TUI
and the service host, then let old runner processes drain or relaunch them. The new
runtime treats legacy records with absent `queue_weight` as `1.0`, but that storage
compatibility does not make a mixed old/new scheduler fleet safe: an old runner binary
cannot enforce weighted claims for new work.

A modern unanswered `QUESTION` is a gate turn and consumes no runner capacity. On
answer, its next session member transfers or reacquires the session capacity claim
through the locked queue. Existing compatibility runs may instead carry
`pending_question.json`; that marker remains authoritative while the user decides and
while the same process is queued to resume. Killing a legacy run during either pause
cleans up its question and queue markers, and its authored priority is retained while
reacquiring.

Other gate turns follow the same rule while a human decides. Once the decision arrives,
the gate turn makes a single capacity attempt before running the chosen option's
commands, and that attempt never parks: if the gate's weight fits, it claims capacity
that its follow-up can inherit; otherwise the commands run immediately without a claim
and the follow-up queues normally. A gate that `%auto` resolves at creation time runs
inside the creating agent's existing claim.

A stand-alone `%proc` unit that authors `%queue` fields is checked against the same
budget just before dispatch, but it never becomes a `QUEUED` row, never appears in the
header count, and holds no claim once it runs. An omitted proc weight counts as `0` for
that check. For a direct submission, a proc still waiting on capacity is visible only
under `~/.sase/typed_launches/<request-id>/launch_admission/`: `journal.jsonl` records
the unit as `eligible` with the capacity message, and `receipt.json` summarizes unit
outcomes. Both the host-owned monitor that launches an approved epic and an agent's
`sase monitor start -w 0` pure-wait monitor record an explicit zero weight and occupy no
capacity. A wait monitor's follow-up re-enters admission at the starter's weight. Unlike
either monitor zero, a user-authored `%q(w=0)` is inherited by successors as an explicit
zero weight.

Lowering the effective cap below current occupied capacity is safe and non-preemptive:
no running process is killed or forced to yield, but no participant is admitted until
capacity falls far enough. Raising it does not bypass priority/FIFO order. If the
bounded temporary-state lock or file read is briefly unavailable, a launch fails closed
for that poll, remains parked, releases the slot lock, and retries instead of crashing
or silently admitting against configuration alone.

A `%queue(capacity=1)` launch is the run-alone barrier for any launch weighing at least
`1`: because an authored budget below the launch's own weight is lifted to that weight,
it starts only when occupied weighted load has drained to zero. Smaller weights (such as
`0.25`) can still share budget `1`. Newer immediate launches may start while the barrier
is parked when their own conditions permit it, keeping the barrier waiting until they
also finish. The barrier is a launch budget, not an exclusive fence: after it is
admitted, later work can still start whenever its own admission budgets permit. Authored
`capacity=0` is rejected with a migration message, and persisted legacy zero-capacity
records translate to the launch's own weight so already-parked upgrades keep the same
run-alone behavior.

## Recorded capacity days {#capacity-days}

While [telemetry](../contribute/telemetry.md#capacity-metrics) is on, the scheduler
records how much of this machine's capacity was in use on each local day, and how many
agents queued. Every five minutes it replaces `~/.sase/machine_capacity_days.json`,
which only you can read. The file holds up to 62 days, oldest first, counting today. The
mobile gateway serves it at `GET /api/v1/capacity/days`.

| Field                | Meaning                                                                            |
| -------------------- | ---------------------------------------------------------------------------------- |
| `day`                | The local date, in the file's `timezone`                                           |
| `finished`           | `true` once the day is over and all its time and starts are counted                |
| `day_seconds`        | The day's length: 86400, or 82800 or 90000 when the clocks change                  |
| `measured_seconds`   | How much of the day was measured                                                   |
| `used_unit_seconds`  | Units in use times seconds. Divide by `limit_unit_seconds` for the average share   |
| `limit_unit_seconds` | The machine limit times seconds                                                    |
| `queued`             | Agents that started this day after waiting at least 60 seconds for capacity        |
| `queue_wait_seconds` | How long those agents waited for capacity, all together, even if it began days ago |

- **Time that was not measured stays out.** That covers sleep, a stopped scheduler, a
  clock change by hand, and any time when the accounting is blocked or unknown. A day
  without any measurement has no entry.
- **A queued agent counts once, on the day it starts.** An agent canceled while it
  waited never counts. Neither does a turn that shares its session's claim.
- **A total is never guessed.** If a lookup fails, the day keeps its last totals and
  stays unfinished until a later pass works.
- **A new `timezone` setting recounts the days** when the scheduler restarts. It never
  relabels them.

`~/.sase/capacity_queue_waits.sqlite` is the private list behind the queue totals. It
keeps each wait for the same 62 days, so cleaning up old runs does not change a day.

## The Queue field {#queue-field}

The deck header puts everything about an agent's units in one `Queue:` field. Three
terms cover it:

- Agents need and hold **units** of capacity.
- The **machine limit** is the effective `max_running_agents`, including any temporary
  override.
- An agent's **own limit** comes from `%queue`. It replaces the machine limit for that
  launch's admission and can exceed it. Without one, the agent's
  [urgency level](#urgency) or role can set a limit.

A queued agent shows its place, then the reason it has not started:

```text
Queue: #5 of 5 · 2h49m in queue
       waiting for 11 units to free up (needs 4, 23 in use, own limit 16)
```

The first number is the one to watch: 23 + 4 − 16 = 11. Free units on the machine do not
help here, because this agent only starts once its 4 units fit under its own limit.
Other reasons are a hold (`held by …`), `fits now, waiting its turn`,
`fits now, briefly yielding to higher priority`, `ready to start`, and
`cannot start: …`, which needs a change from you. All of them describe the last check
and do not promise which agent starts next.

Every other agent shows one line, or no field when there is nothing to say:

| Agent                       | Field                                               |
| --------------------------- | --------------------------------------------------- |
| Waiting on something else   | `needs 4 units · own limit 16`                      |
| Holding units               | `holds 4 of the machine's 32 units · own limit 100` |
| Sharing its session's claim | `shares units held by <turn> · own limit 16`        |
| Paused for you              | `holds no units while it waits for an answer`       |
| Running, units not known    | `units not known: <reason>`                         |
| On another machine          | `requested 4 units · own limit 16`                  |
| Finished                    | `needed 4 units · own limit 16`                     |

Units, own limit, and priority appear only when they were set. A session shows what its
current turn holds and the limit of that turn, or no limit while its gate or monitor
runs. An own limit below the agent's weight reads
`own limit 4, raised from 2 to fit its weight`.

A limit that comes from the agent's [role](config/agents-and-runners.md#roles) names it.
A coder that runs under `roles.worker.capacity: 0.75x` has `▰4 c24*` on its row, as its
session does, and this field:

```text
Queue: holds 4 of the machine's 32 units · own limit 24* = 0.75x of the machine limit 32,
       from the worker role
```

The setting is the one that the agent started with, so a later change to the role does
not show here. Its number follows the machine limit. A role that asks for more than the
machine has reads `own limit 32, cut from 48* to the machine limit`. When the agent
finishes, a role's limit disappears from the row and the field. A typed limit stays on a
finished agent, but not on a finished turn inside a session.

A limit from an [urgency level](#urgency) names the level and the current profile. The
agent's row has `U2` in place of `c28`:

```text
Queue: #2 of 3 · 4m in queue
       waiting for 5 units to free up (needs 4, 29 in use, own limit 28)
       own limit 28 = U2 · Active
```

The number is what the level gives right now, so it changes with the profile. Once an
agent runs, its row and field show only a level that someone typed or picked. A planner
keeps the machine limit, so its level is on a line of its own:

```text
Queue: holds 1 of the machine's 32 units
       worker turns: U2
```

A finished agent, or one whose typed limit wins over its level, reads `urgency U2`. A
row from another machine shows the level and the limit that the machine sent, without a
profile.

A multiplier or fraction has the same starred number as the agent's row, and the field
says how it was worked out. For a queued agent the calculation has its own line. Press
`d` to expand the header and see it:

```text
Queue: #1 of 3 · 2m19s in queue
       waiting for 9 units to free up (needs 4, 29 in use, own limit 24*)
       24* = 0.75x of the machine limit 32
```

| Share                     | What the field says                                                     |
| ------------------------- | ----------------------------------------------------------------------- |
| Held, waiting, or running | `own limit 24* = 0.75x of the machine limit 32`                         |
| Raised to the weight      | `4* = 0.1x of the machine limit 32 · raised to 5 to fit its weight`     |
| Finished                  | `own limit 0.75x of the machine limit (24* at the current limit of 32)` |
| On another machine        | `own limit 0.75x of apollo's machine limit`                             |
| Machine limit not known   | `own limit 0.75x of the machine limit`                                  |

A finished agent did not record the limit it ran under, so its number uses the current
one.

A live agent that carries a [role line](macros/directive-syntax.md#queue-role) for
another role adds one line per role below its own, listing only the values that were
set:

```text
Queue: holds 1 of the machine's 32 units
       worker turns: own limit 16* = 0.5x of the machine limit 32 · priority 20
```

A turn running as that role shows the setting as its own limit instead, with the same
mark on its row as a typed limit, such as `▰4 c16*`. The extra line stays hidden while a
turn borrows that role, and disappears once the session is finished. A session's main
row follows its current turn, and a row from another machine shows the line when that
machine sends it.

## Which weight a turn claims

An approval panel weight takes precedence over the turn's own `%q(w=...)`. Otherwise, a
turn that continues in the same role or names no role keeps the previous turn's role,
weight and claim. This includes an approval override across questions, gates, pipes and
monitors.

A new role takes the weight from its [role line](macros/directive-syntax.md#queue-role),
such as `%q(w=2, role=worker)`, or else its
[configured weight](config/agents-and-runners.md#roles). For example, a phase that plans
first switches to `worker` when its coder starts. A heavier coder in the same process
releases the planner's capacity before queuing for its own. Each turn records
`agent_role` in `agent_meta.json`, and `role_capacity` when its role's configured
capacity limits it. That record is apart from a typed `queue_capacity`, so a follow-up
prompt never repeats a role's limit as if someone had typed it. Restarts, retries and
edited relaunches keep the role, except that a new `%role` in the prompt replaces any
role but `worker`. The host sets `worker`, so a prompt cannot make a coder lighter with
`%role`.

The queue keeps the requested weight and checks the role's capacity on each poll. A role
budget rises to the worker's weight when needed, up to the machine limit.

Capacity, priority and weight are looked up separately. The first match wins:

1. An edit of the queued agent, or the approval panel
2. A plain `%queue` in the turn's own prompt
3. A role line for the turn's role, from its own prompt or from the turn before it
4. The turn's [urgency level](#urgency), for capacity and priority
5. [`roles`](config/agents-and-runners.md#roles) in config, for capacity and weight
6. The default

Removing the limit of a queued agent is an edit too. Neither the prompt's limit nor the
role line comes back for that turn, but a limit from an urgency level or from `roles`
still applies.

A capacity from the first three was typed, so it can exceed the machine limit. One from
`roles` can't. `queue_roles` in `agent_meta.json` holds a session's role lines.

## Urgency levels {#urgency}

An urgency level says how soon work should start. `%u:0` is the most urgent. A level
sets an agent's capacity and priority, never its weight. Nothing here applies until the
machine has levels under [`urgency`](config/agents-and-runners.md#urgency) in its
config.

Most levels keep some units of the machine free for more urgent work. The current
**profile**, such as one for the night, gives some of those units back:

> own limit = machine limit − (`keep_free` − the profile's `free_up`)

The limit never goes above the machine limit, or below the agent's own weight. A level
that sets `capacity` instead works like a typed limit: it can pass the machine limit,
and no profile changes it. A profile never changes a priority.

Who a level covers depends on the turn. This table uses the
[example config](config/agents-and-runners.md#urgency), where 3 is the default level, 5
is the level of jobs, and level 0 applies to everyone:

| Turn                                                                         | No `%u`       | `%u:2`        | `%u:0`  |
| ---------------------------------------------------------------------------- | ------------- | ------------- | ------- |
| Worker: a coder, a phase that implements, a lander                           | Level 3       | Level 2       | Level 0 |
| No role                                                                      | Machine limit | Level 2       | Level 0 |
| Any turn of a session that a job started                                     | Level 5       | Level 2       | Level 0 |
| Planner or researcher, also while it [borrows](#role-request) a heavier role | Machine limit | Machine limit | Level 0 |

- **A waiting agent follows every change.** It looks its level up at each check, at
  least every 20 seconds. An edit of the config, the start of a profile's hours and a
  change of profile all reach it, and none needs the scheduler. Running agents are never
  stopped.
- **The level follows the work.** One `%u` covers
  [everything the launch starts](#urgency-reach).
- **Jobs and standing runs.** An agent that a scheduled job proposes saves
  `urgency.job_level` with `urgency_source: "job"` (a `%u` in the proposal's own prompt
  wins while keeping the `job` source), so every turn of its session — whether it has a
  role or not — follows that level. An agent that a job script dispatches directly, such
  as a Bob task, does not inherit `job_level` and uses `default_level` for workers. A
  reviewed standing run (`review: each`) writes `%u:<job_level>` into its task recipe
  unless the proposal already names a level.
- **An agent that [holds others](#held-agents)** has priority 5. Only a typed level
  replaces that.
- **If the `urgency` block has a mistake,** a waiting agent keeps the last limit it had,
  so a typo frees nobody. A new agent runs as if there were no levels. A launch with
  `%u` is refused and told what is wrong.

`agent_meta.json` has the level in `urgency_level` and who set it, `typed` or `job`, in
`urgency_source`. An agent on the default level has neither. A queued agent's
`waiting.json` names its level, and `urgency_capacity` and `urgency_priority` say which
of its values came from it. The `queue_capacity` and `wait_priority` there are from the
last check. sase's TUI, `sase agent list` and `sase agent load` work out the current
ones.

### What a level reaches {#urgency-reach}

A `%u` in a prompt covers everything that the launch starts:

- every later turn of the session, including after a question, monitor or gate
- every agent of a [swarm](macros/multi-agent-prompts.md) that comes after the `%u`
- every phase and lander of an epic that the session plans, and of epics inside it
- restarts, retries and edited relaunches, unless you take the `%u` out of the prompt
  you edit

A `%u` in a later prompt replaces the level from there on. To change it at approval, use
[Custom Approval](tui/agent-workflows.md#custom-approval). For a bead or plan file, use
[`sase bead work -u`](work-units/bead-work-queue.md#urgency).

The prompt that continues a hijacked agent can't contain a `%u`, because that agent
already has its session's level.

### Change an agent's level {#pick-urgency}

Press `w` on an agent that waits or runs, and focus **Urgency** in the
[wait modal](tui/agents-tab.md#wait-modal). The list has each level's description, and
the limit and priority that it gives this agent now. Type a number, or move with the
arrow keys and press `Tab`.

- Picking a level clears Capacity and Priority, because the level sets both. A value
  that you type there afterwards wins over the level.
- An empty field means that the agent has no level of its own.
- When only the level changes, no agent restarts. An agent that waits follows it from
  its next queue check, and one that runs goes on. The later turns of both follow it.

## Ask for a role during a turn {#role-request}

A light agent asks for a heavier role right before a build, a test suite, or another
long CPU-heavy command:

```bash
sase role request worker 'Run cargo test to confirm the claim race, then finish the plan'
```

| Reply              | When                                                   | What happens                                               |
| ------------------ | ------------------------------------------------------ | ---------------------------------------------------------- |
| **Granted**        | The role's weight fits now                             | The turn holds the weight until it ends                    |
| **Staged**         | It does not fit yet                                    | The turn ends without the command, and the next one queues |
| **Already enough** | The turn holds that much already                       | Nothing changes                                            |
| **Refused**        | It can never fit, or the role or the turn is not valid | Nothing changes, and the command exits with an error       |

- **A request is checked against the whole machine,** not against the role's own
  capacity or its [role line](macros/directive-syntax.md#queue-role). A queued agent
  that could start now goes first, and a matching [hold](#held-agents) stops the extra
  units.
- **A grant ends with the turn.** Later turns go back to the weight and role from before
  it. A monitor that the turn starts keeps the units until its command is done, unless
  it is a `-w 0` monitor.
- **A staged next turn is named after the role,** such as `<session>--worker`. It keeps
  the conversation, workspace and model, and waits as an ordinary queued agent. The turn
  that asked holds nothing while it waits. It counts toward `max_agent_pipe_chain`.
- **A retry** of a turn that grew starts at its old weight and can ask again. A turn
  that started as the role starts as it again.

### The Role field {#role-field}

The Agents tab marks the turn's row with `↑worker` between its status and its name, and
adds a `Role:` field right above `Queue:`:

```text
Role:  worker · asked and granted 14:02 · until this turn ends
       “Run cargo test to confirm the claim race, then finish the plan”
Queue: holds 4 of the machine's 32 units
```

| Moment                       | Row                             | `Role:` field                                                 |
| ---------------------------- | ------------------------------- | ------------------------------------------------------------- |
| Granted                      | `▰4 (RUNNING) ↑worker name`     | `worker · asked and granted 14:02 · until this turn ends`     |
| No room, turn ending         | `▰1 (FINALIZING) ↑worker name`  | `worker · asked 14:02 · next turn waits for 4 units`          |
| Next turn in line            | `w4 (QUEUED #1/7) ↑worker name` | `worker · asked 14:02 · starts by itself when 4 units fit`    |
| Next turn started            | `▰4 (RUNNING) ↑worker name`     | `worker · asked 14:02 · granted 14:20 · until this turn ends` |
| Turn over                    | no mark                         | `worker · granted 14:02 · ended 14:31`                        |
| A role that nobody asked for | no mark                         | no field                                                      |

The mark is bold only while the turn holds the role. A session's main row shows its
current turn, and a clan's row shows no mark. A row from another machine shows both only
when that machine runs a version that sends them.

`role_grant` in `agent_meta.json` records the role, the reason, and when it was asked
for, granted and ended. A turn that holds less than the project's `worker` weight gets
one line at the end of its prompt that names the command. The saved prompt leaves that
line out.

## What holds capacity

Run `sase agent load` to see this machine's capacity the way admission sees it. The
command shares the inspector's view: a headline of occupied units against the effective
limit, a text gauge, a plain-English verdict, limit provenance, then tiered sections in
this order — Needs attention (when accounting is invalid or unknown), Using capacity,
Queued for capacity, Running at zero weight, live Not running groups, and a dim count of
ignored inactive records. The Using-capacity and Queued tables add a MODEL column
immediately after NAME; both tables include KIND. KIND shows the
[role](#which-weight-a-turn-claims) that an LLM turn runs under, such as `planner` or
`worker`, and `default` when it has none. Monitors and gates keep their own labels.
Zero-weight, rider, and Needs attention lines show the same model token; attention and
rider lines also name non-LLM roles, while zero-weight rows already show the role in
their kind. MODEL follows the inspector's truth rules: monitors and gates never show an
inherited model (KIND names the role, so MODEL is empty), queued rows show the planned
identity in recessive styling (admission may re-resolve the selection before the run
starts), an LLM row with no usable model shows a dim `—`, and `@effort` appears only
when the provider honours that level. `sase agent load -j` prints the exact report (raw
snapshot plus provenance and metadata). Each `record_inputs` object includes the
additive keys `model`, `llm_provider`, `reasoning_effort`, `model_alias`,
`model_advisory_severity`, and `agent_role` (all nullable). Each `waiters` object
includes `queue_capacity_explicit`: `true` when the launch set its own capacity, as a
number or a multiplier, and `false` when any `queue_capacity` shown is only an implicit
default. A named multi-step workflow's in-process retry fallback keeps showing the
launch model until finalize; anonymous workflows reconcile the recorded identity at the
retry invocation. Every row below adds the stated amount to `occupied_capacity`, or
nothing for the stated reason:

- **A normal agent** adds `1.0`. It charges its own standalone claim at the default
  weight. A coder, direct phase agent, or lander adds the `worker`
  [role weight](#which-weight-a-turn-claims) instead, `2` by default.
- **A turn with a [granted role](#role-request)** adds that role's weight until it ends.
- **A verify monitor** adds its starter's weight (usually `1.0`). Monitors inherit
  `queue_weight` unless started with an override.
- **A `-w 0` wait or epic-launch monitor** adds `0`. The explicit zero weight is a real
  claim that occupies no capacity; its follow-up re-enters admission at the starter's
  weight.
- **A serial rider** adds `0`. It occupies under a session claim charged through another
  member and renders as `shared with <holder>`.
- **`WAITING`, not started** adds `0` (`not started`). The record is live but its run
  has not begun.
- **`QUEUED`** adds `0` (`queued`). The waiter is parked at the admission gate;
  `sase agent load` shows its real blocker instead of a start time.
- **A question or gate** adds `0` while a human decides (`waiting on a question` /
  `waiting on a gate`). The follow-up transfers or reacquires the session claim on
  resume.
- **Clan, proc, and step rows** add `0` on their own. Only agent rows charge: clan
  containers sum their members' distinct claims, `%proc` units are checked against the
  budget at dispatch but hold no claim once running, and workflow Python/bash steps
  never hold capacity.

When the snapshot is invalid, `sase agent load` prints the blocked verdict and the shown
occupied units are a known subtotal, never free capacity.

## Published machine capacity

While the scheduler (`sase axe`) holds its lifecycle lock, a background publisher thread
writes `<sase_home>/machine_capacity.json` (mode `0600`, replaced atomically) about two
seconds after startup and every 15 seconds thereafter, even when nothing changed, so the
file's timestamp proves the publisher is still running. Each tick reuses
`machine_capacity_report()` with a 30-second display rescan interval (the CLI default
stays 120 seconds) and projects the same `capacity_view()` verdict that
`sase agent load` renders:

- `schema_version`: currently `1`.
- `computed_at`: Unix epoch timestamp (seconds) when the report was computed.
- `state` and `summary`: the verdict tone (`ok`, `tight`, `full`, `over`, `blocked`, or
  `unknown`) and title.
- `used`, `limit`, and `queued`: occupied capacity units, effective limit, and live
  capacity waiter count.
- `free` and `room`: free units (negative when `over`) and whole default-weight agents
  that fit (never below `0`, with small float tolerance shared with the verdict). Both
  are `null` for `blocked` and `unknown`.
- `warnings`: list of `{"code", "message"}` advisory entries (currently empty).

Ticks are skipped while an editable code-swap writer is live. Errors on a tick are
caught without affecting supervisor state, logging the first failure of a streak and the
subsequent recovery. On scheduler exit, the file stays in place so readers can judge
freshness from `computed_at`.

## Held agents

An active [agent hold](macros/directive-launch.md#hold-directive) keeps every agent it
matches `QUEUED` at this gate even when capacity is free. A held row ends with
`held by <armer>`, and the agent's `waiting.json` and `sase agent list -j` entry carry
`held_by` (the armer key) and `hold_expires_at`. The runner rewrites these fields on
every poll, so they clear as soon as no hold matches.

To find and clear the hold, follow
[Unstick a queued agent](../guides/unstick-queued-agent.md). A hold ends by itself when
its armer ends or its TTL expires; `sase doctor -C agent_holds.stale` reports and prunes
holds whose armer died or whose TTL passed. The **Holds** pane in sase's TUI
[Config tab](tui/admin-center.md#config-tab) shows the same holds.

If a held agent and the agent that armed the hold are waiting on each other, SASE posts
a `Hold deadlock` notification. The TTL still guarantees that the pair eventually moves;
release the hold or kill one side to resolve it sooner. Holds fail open: if the hold
store cannot be read, admission ignores holds rather than stranding waiters.
