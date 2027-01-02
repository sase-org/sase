---
title: Queue settings for an epic
description:
  How `sase bead work` sets the urgency, capacity, weight and role queue settings of an
  epic's agents.
---

# Queue settings for an epic

`sase bead work` has four options that decide how the agents of an epic wait for
[runner slots](../runner-slots.md). They apply to epic bead IDs and to epic or legend
plan files. `-u` also works for tasks and tales.
[Custom Approval](../tui/agent-workflows.md#custom-approval) uses the same options.

| Option            | Sets                                                  |
| ----------------- | ----------------------------------------------------- |
| `-u/--urgency N`  | The urgency level of all the work                     |
| `-c/--capacity N` | The budget of every agent of the epic                 |
| `-W/--weight W`   | The units that every agent of the epic holds          |
| `-q/--queue SPEC` | Capacity, priority or weight for the agents of a role |

## Urgency

`-u/--urgency N` gives the work one of this machine's
[urgency levels](../runner-slots.md#urgency), for any kind of target:

```bash
sase bead work sase-64 -u 2
```

- **Epic:** every phase and lander prompt gets `%urgency:2`, and so do epics inside it.
- **Task:** its worker or every agent of its swarm gets the level. It replaces a level
  in the task's own `sase` block.
- **Tale:** its coder gets the level instead of the planner's.

SASE checks the level before it reserves a bead. The summary shows what the level gives
now, such as `Urgency: U2 · Next up · 28 units`, and `--json` adds it as `urgency`. A
run that a [standing task](standing-tasks.md) asked for refuses the option.

Without `-u`, an approved epic gets the level of its planner. The other options on this
page win over the level for the values they set.

## Capacity

`-c/--capacity N` is an epic-only invocation control: every selected phase and land
segment emits `%queue(capacity=N)`. `N` is that launch's own admission budget and must
be at least 1. A budget below an agent's weight is lifted to exactly that weight, so `1`
means run alone for every weight of at least 1. Omission preserves default queue
behavior. The option applies to epic bead IDs and to epic or legend plan files. On a
standalone task or tale it is an error, and processing stops. When an agent weighs more
than `N`, the work-plan summary prints
`Capacity: requested N · <agent> raised to M (queue weight W)`. The segment itself says
`M` only for an integer weight set explicitly by a macro or the reviewer.

Use a multiplier (`-c 0.6x`) or a fraction (`-c 20/32`) to scale with this machine's
[`max_running_agents`](../config/agents-and-runners.md) limit while an agent waits.
Multipliers must be positive with at most two decimal places. Percent forms such as
`60%` are rejected. For example, `sase bead work sase-64 -c 20/32` writes
`%queue(capacity=5/8)` into every segment. At a limit of 32 the summary shows
`Capacity: 5/8 of this machine's limit (32) = 20 units now`. A heavier agent keeps the
share in its segment and the summary reports the increase to its weight. With `--json`,
this share appears as `"capacity_multiplier": 0.625` and the integer `capacity` key is
left out.

## Weight

`-W/--weight W` sets the load held by each phase and the lander for an epic bead or an
epic or legend plan file. Use a finite non-negative number, including a fraction or `0`
for no load. It includes `large` and `xlarge` phases, which plan first, and the coders
of their plans. Omitting it preserves the macro weight or
[the role weight](../config/agents-and-runners.md#roles). Phases that plan first start
as planners, and their coders become workers. For example,
`sase bead work sase-64 -c 1 -W 4` waits for zero occupied load before each agent
starts. Standalone task targets reject both options.

## Settings for one role {#role}

`-q/--queue SPEC` sets queue values for the agents of one role. `SPEC` is what goes
inside the parentheses of a
[`%queue(..., role=...)` line](../macros/directive-syntax.md#queue-role), and `role=` is
required:

```bash
sase bead work sase-64 -q '0.5x, priority=20, role=worker'
```

Every phase and lander prompt gets the line, and each turn follows the line of its own
role. Small and medium phases and the lander are workers. A `large` or `xlarge` phase
follows a `worker` line only when it codes. If its plan is an epic instead, the agents
of that epic follow the line too. Repeat `-q` for more roles or values. The same value
twice for one role is an error, and so is a role that the project does not define. SASE
checks both before it creates or reserves a bead. The summary prints one line per role,
and `--json` adds the `-q` values as `queue_roles`. Tasks and tales reject the option.

You seldom type `-q`. When an epic is approved, by hand or by `%auto`, SASE takes the
lines from its planner.

`-c` and `-W` also reach the workers that start inside the epic: each replaces that one
value of the `worker` line in every prompt. With `-c 12 -q '0.5x, p=20, role=worker'`,
the phases and their coders wait for 12, and the workers keep priority 20.

## Conflicts with macros

Before marking the epic ready, reserving beads, or launching agents, SASE checks the
phase and land macros. A macro that sets its own capacity conflicts with `--capacity`. A
macro that sets its own weight conflicts with `--weight`, even at zero. A role line in a
macro conflicts with the same value for the same role, and a `%urgency` in a macro
conflicts with any other level. Every error names the agent and macro. With an epic ID,
`--dry-run` checks these conflicts too. With a plan file, `--dry-run` previews the
phases and waves without expanding launch macros.

## Settings that later launches keep {#kept-settings}

The saved launch command of an approved epic and every resume command that SASE prints
have all four options. So do the commands that restart an epic automatically. A recovery
reads them from the launch command saved with the agent that created the epic. If it
can't, it takes the role lines and the level of the epic's newest agent. If that fails
too, it logs a warning and relaunches without them. A role that the project no longer
defines is left out, and so is a level that the machine no longer has.
