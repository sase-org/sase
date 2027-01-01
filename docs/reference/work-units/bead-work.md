---
title: Starting bead work
description: How `sase bead work` resolves plans and starts assigned bead work.
---

# Starting bead work

This page describes how `sase bead work` starts plan, epic, and task work.

## `sase bead work <target> [<target> ...]` {#sase-bead-work-target}

A target ending in `.md`, containing a path separator, or naming an existing file is a
plan file. Both `tier: epic` and `tier: legend` files create or resume an epic bead.
Other targets are bead IDs for existing epics or standalone tasks. An epic launches one
agent for each phase that is neither closed nor delegated, plus a final agent to finish
the work (the land agent). If all authored phases are closed, a retry launches only the
land agent. A [task](#task-launches) launches one worker or a group of agents.

A [standing task](standing-tasks.md) has no assigned worker. `sase bead work` refuses it
and points to `sase standing start <id>`. A run that an agent requested is the
exception: a person can approve it with `sase bead work <run-id>`.

With multiple targets, SASE processes each launch in order. Agents from earlier launches
can keep working while SASE processes the next target. The first error stops the command
before it validates or launches later targets. Earlier launches stand. Declining a
launch prompt prints `Aborted.` and counts as success, so the next target can run.

Flags are command-wide and are applied independently to every processed target.
Target-local validation is unchanged, so plan-only flags such as `--parent`,
`--artifacts-dir`, and `--cl-name` work for earlier plan files and then stop the
sequence if a later bead-ID target reaches the same incompatible flag. `--json` prints
one complete result object per processed target. A one-target JSON run is unchanged; a
multi-target JSON run is newline-delimited JSON, one object per line, including the
first failing target's error object when the command stops.

`-c/--capacity N` is an epic-only invocation control: every selected phase and land
segment emits `%queue(capacity=N)`. `N` is that launch's own admission budget and must
be at least 1. A budget below an agent's weight is lifted to exactly that weight, so `1`
means run alone for every weight of at least 1. Omission preserves default queue
behavior. The option applies to epic bead IDs and to epic or legend plan files. An
explicit capacity on a standalone task target is an actionable error: earlier successful
targets stand and processing stops. When an agent weighs more than `N`, the work-plan
summary prints `Capacity: requested N · <agent> raised to M (queue weight W)`. The
segment itself says `M` only for an integer weight set explicitly by a macro or the
reviewer.

Use a multiplier (`-c 0.6x`) or a fraction (`-c 20/32`) to scale with this machine's
[`max_running_agents`](../config/agents-and-runners.md) limit while an agent waits.
Multipliers must be positive with at most two decimal places. Percent forms such as
`60%` are rejected. For example, `sase bead work sase-64 -c 20/32` writes
`%queue(capacity=5/8)` into every segment. At a limit of 32 the summary shows
`Capacity: 5/8 of this machine's limit (32) = 20 units now`. A heavier agent keeps the
share in its segment and the summary reports the increase to its weight. With `--json`,
this share appears as `"capacity_multiplier": 0.625` and the integer `capacity` key is
left out.

`-W/--weight W` sets the load held by each phase and the lander for an epic bead or an
epic or legend plan file. Use a finite non-negative number, including a fraction or `0`
for no load. It includes `large` and `xlarge` phases, which plan first, but not the
coders of their plans. Omitting it preserves the macro weight or
[the role weight](../config/agents-and-runners.md#roles). Phases that plan first start
as planners, and their coders become workers. For example,
`sase bead work sase-64 -c 1 -W 4` waits for zero occupied load before each agent
starts. Standalone task targets reject both options.

Before marking the epic ready, reserving beads, or launching agents, SASE checks the
phase and land macros. A macro that sets its own capacity conflicts with `--capacity`. A
macro that sets its own weight conflicts with `--weight`, even at zero. Both errors name
the agent and macro. With an epic ID, `--dry-run` checks these conflicts too. With a
plan file, `--dry-run` previews the phases and waves without expanding launch macros.
`-C/--cl-name NAME` retains the existing completion-notification behavior and plan-file
restriction.

`-w/--wait SPEC` holds launched epic phases until every named dependency finishes.
`SPEC` accepts comma-separated agent names, `turn=<agent>`, `bead=<id>`, and
`hood=<name>` entries. `time=`, `runners=`, `priority=`, `unit=`, and `proc=` are
rejected. A parse error exits 2 before any bead or file mutation. The option applies to
plan-file targets and existing epic beads. Extra waits are appended only to segments
whose intra-epic `waits_on` is empty — the current root wave, and the land segment when
it does not wait on phases — after those segments' existing wait lines and before their
`#<macro>` line. Dependent segments inherit the wait transitively and do not repeat it.
A `bead=<id>` entry may name a full ID from another enabled project; the waiting segment
stays parked until that bead's owning store shows it closed, including while the ID is
ambiguous or its store is unavailable. Shorthand `bead=` entries keep the launching
project's scope.

A full epic or task bead ID from another enabled project launches in that project's
context: SASE reads and checkpoints the owner's bead store, resolves the owner project's
bead-work macros, and prefixes each segment with the owner's VCS workflow and project
name. `--dry-run` reads the owner's store without materializing it. In plan-file mode, a
`parent_bead` or `--parent` that belongs to another enabled project archives the plan
into that project's SDD store and creates the epic in its bead store. A machine-local
plan's frontmatter `project` field routes plan-file mode to that project's primary
checkout when the working directory is outside it (no project, `home`, or a different
project). The command then uses that project's lock, stores, archive links, and launch
context, as if it had been run from the primary checkout. A working directory already
inside that project (primary checkout, numbered workspace, or host-leased checkout)
keeps local store resolution. An unknown or ambiguous `project` value fails before any
mutation. When routing, a parent bead that belongs to a different project than the
frontmatter is refused; use `--parent top-level` to create an unparented epic. Plans
without the field keep working-directory and parent-bead routing as before.

### Task launches

`sase bead work <task-id>` accepts `ready`, `open` (manual launch), and recoverable
`in_progress` tasks. An active dependency blocks even a dry run. The command exits 2 and
lists the blockers. See the
[standalone task lifecycle](bead-triage.md#standalone-task-workflow).

The first matching rule determines the prompt.

1. **A `bob` task with a `sase_block` field** uses that block, even with
   `mode=research`. The block can launch one worker or a group of agents (a swarm). An
   invalid block stops the launch.
2. **A `bob` task with `mode=research` and no block** is refused. Add a block that calls
   a swarm macro, such as `#research_swarm`, and retry.
3. **All other tasks** launch one worker named `<task-id>` with the project's task macro
   (by default `#bd/work_task:<task-id>`). The stored model takes precedence over the
   model for the task's size. Missing size means `small`.

**Block validation.** SASE checks the block against the project's macros, substitutes
the task ID for `{{ bead_id }}`, then checks the rendered block again. Rendering cannot
add or remove directives or change a directive that contained no Jinja. A literal `---`
inside a code fence stays text. Static `%if(should_run=...)` can omit a step. A command
substitution can supply text only if the checked swarm stays the same. If a task has a
saved `swarm_fingerprint`, a change to the agents, models, waits, owner, project or
output stores stops the launch before cleanup. The fingerprint doesn't depend on the
task's ID, so it can be computed before the task is created.

**Declared swarm.** A single complete top-level call to a macro declaring
[`task_dispatch`](../macros/fields.md#task-dispatch-field) supplies the entire swarm.
SASE passes the task ID and a fenced brief to the macro. The macro defines the agent
names and clan. A separate worker, `#plan`, or agent identity in the block is invalid.
The clan's [launch-time summary](../agents/agent-clans.md#launch-time-clan-summaries) is
a card of the task: its title, request, notes, attachments, and page link.

**Swarm owner.** One member owns the task: its assignee, and the only one with
`SASE_BEAD_ID`. The others [follow the bead](bead-changes.md#followers). The macro
chooses the owner by binding the bead in that member's `%id`. `#research_swarm` names
its clan after the task, dots included, so the owner is the lead, `<task-id>.final`, or
the planner, `<task-id>.plan`, when `plan=true`. An epic the planner proposes then nests
under the task as `<task-id>.1`, which makes its agents
[neighbors](../agents/agent-sessions.md) of the swarm, and an approved tale's coder
inherits it. When a retry finds the task still assigned to the lead of an earlier
planning swarm, it moves the task to the planner. If that lead, its linker, or its
planner is still running, the retry launches nothing and keeps the assignment.

**One ID, two shapes.** A task can run as a single worker named `<task-id>` and later as
a swarm, or the reverse, and the swarm's clan may also be named `<task-id>`. A launch
that changes the shape applies these rules before it cleans up or reassigns anything:

| Earlier agents of the task                 | New launch           | Result                                                                                                              |
| ------------------------------------------ | -------------------- | ------------------------------------------------------------------------------------------------------------------- |
| Finished worker or session `<task-id>`     | swarm `<task-id>`    | The worker's turns are listed and removed, then the swarm starts.                                                   |
| Finished swarm `<task-id>`                 | one worker           | Every member is listed and removed, the clan name is released, then the worker starts.                              |
| Finished swarm with another name           | either               | The old agents stay.                                                                                                |
| Any of these with an agent that still runs | the other shape      | Nothing starts and nothing changes; the task is reported as already running.                                        |
| A running retry of the worker or the lead  | either               | The same, also when the task has no assignee.                                                                       |
| Swarm with the same clan                   | the same swarm again | An ordinary retry: running members stay, and the relaunched ones join their clan with the tribe the macro declares. |

Here an agent that waits, waits for a person at a gate, or is held for recovery counts
as running. Agents are matched by the bead they were launched for, not by name, so the
agents of an epic below the task (`<task-id>.1.…`) are never touched.

A launch replaces an agent only with proof that it is this task's. These block it, even
with `--yes-to-all`, before anything is stopped, removed, or reassigned:

- A clan, worker, swarm member, or assignee that nothing ties to exactly this task. A
  member that names no bead counts when another member of the same recorded clan
  generation does. Without a recorded generation, each member must name the task itself.
- An agent whose launch bead and assigned bead differ.
- A running agent of this task whose clan generation also has agents of other beads.
- A cleanup that would remove an agent it did not list, through a retry or parent link.
  Finished retries of a replaced agent are listed and go with it.
- Any change to these facts between the preview and the cleanup.

**Single worker.** A block with one agent and no dispatch macro launches a worker named
`<task-id>`. The block can supply a worker macro and select a model with `%model` or a
macro. Missing choices use the standard task defaults. With or without a block, `large`
and `xlarge` single-worker tasks add `#plan` unless planning is already requested.

`--dry-run` previews cleanup and prints the prompt for agents that would launch. For a
block with several agents and no declared swarm, it prints
[their plan](#planning-a-block-with-several-agents) instead. A real launch checks which
agents it can preserve and which names need cleanup. Destructive cleanup needs
confirmation unless `--yes-to-all` is in effect. Before starting those agents, SASE
saves `status=in_progress` and assigns the task to the worker or swarm owner. It
publishes that checkpoint before dispatch. `--no-push` skips publication for a local
store. A detached bead store with a remote requires publication, so `--no-push` stops
the launch before any agent starts.

If dispatch fails before any agent starts, SASE tries to restore the previous status and
assignee. After a partial launch it stops the agents it started and keeps the assignment
for recovery.

A launch that can only run on a **hard**-disabled provider is refused with a
provider-and-expiry diagnostic before any runner starts — the same fail-closed guard
`sase run` and sase's TUI use. A **soft** disable does not refuse the launch. See
[Provider routing](../tui/launch-control.md#provider-routing-controls).

The `TaskTriage` gate's default Launch branch submits this command as an unattributed
process with `--yes-to-all`. Feedback follows a single worker's prompt or goes into the
swarm's task brief. A human can invoke `#bd/work_task(<id>)` directly when a launch
surface refuses a blocked task.

#### Planning a block with several agents

`sase bead work <task-id> --dry-run` shows the agents that a block with `---`, a fork
(`%{ | }`), or a macro swarm without `task_dispatch` would start, without running a
command or reserving a name. It prints the error behind a refusal.

```text
sase block · swarm · 3 agents · ✓ allowed
  1  opus    saves a diff
     sonnet  saves a diff
  2  land ◆  waits for opus and sonnet, commits, returns the task
◆ added by SASE, because 2 agents finish last
```

**Owner.** If exactly one agent has nobody waiting for it, that agent owns the task.
When several do, SASE adds a land agent. To choose how the results are combined, write
the last step yourself, with a `%wait` for every agent that nobody else waits for. It
then owns the task.

```text
%{%m:opus | %m:sonnet} Compare the options.
---
%wait
Recommend one option and explain why.
```

Each agent gets its own step, the quoted task brief and its model or the task default.
Omit `#bd/work_task` and `#bob`. Supply required macro inputs explicitly. Members report
to the owner; `sase bead return`, bead closes, and `bead_action: close` refuse any
member whose run metadata records a different `swarm_owner`. Only the owner gets the
bead binding, return instructions and the
[results of its dependencies](../macros/templating.md#wait-results).

**Land agent.** `<task-id>.land` waits for the agents that finish last and runs the
macro tagged `land_task`, by default `#bd/land_task`. It applies or combines saved diffs
so that one commit lands, checks that commits work together, and writes one report, plan
or answer. If the agents conflict and the task doesn't settle it, the task returns
`partial` with the choice to make. The agent uses the task's default model.

To replace the macro, tag your own with `land_task`. It takes the task ID, may set a
model, and must be one prompt without `---`, `%{ | }`, `%id`, `%wait` or `#fork`. Two
tagged macros at the highest priority are an error.

**Retry.** Run `sase bead work <task-id>` again after a partial launch or failed step.
Only missing and failed agents start. A successful member, a running retry and an owner
still waiting for results keep their places in the clan.

**Names.** Every name starts with the task ID:

| Step                             | Agents                                                         |
| -------------------------------- | -------------------------------------------------------------- |
| `%id:impl`                       | `<task-id>.impl`                                               |
| No `%id`, second step            | `<task-id>.s2`                                                 |
| Fork over models                 | `<task-id>.opus`, `<task-id>.sonnet`                           |
| Fork over models with `%id:impl` | `<task-id>.impl.opus`, `<task-id>.impl.sonnet`                 |
| Any other fork, or a name clash  | A longer name, such as `<task-id>.s2.1` or `<task-id>.s2.opus` |

A step can't have a number as its name, because child epics use those names.

**Waits.** `%wait:<name>` and `#fork:<name>` accept a step's name. The name of a forked
step means every variant of it. A bare `%wait` means every agent of the previous step,
and a bare `#fork` continues the last one. A step can only wait for earlier steps.

**Code changes.** SASE adds `#propose` to the variants of a fork, so they save their
changes as diffs for the owner, unless they call `#commit` or `#pr`. Other steps commit
as usual, because later steps build on their work.

**Plans.** Only the owner proposes a plan. When `#plan` covers a whole fork in the last
step, SASE moves it to the land agent: each variant drafts a plan, and you approve one.
The owner of a `large` or `xlarge` task plans in the same way without `#plan`. A `#plan`
in one branch of a fork, or in a step that doesn't own the task, is refused.

**Project.** Every step runs in the task's project and calls its macros. The block can
name that project once, at its start.

A plan is refused, with a message that says what to write instead, when the block uses
`%repeat`, `%dispatch`, `%if::`, `%proc`, `%clan`, `%id(..., session=...)`, a standalone
`#!workflow` or another project, or when it mixes a declared swarm with other agents.

### Earlier agents in the way {#earlier-agents}

An earlier agent can leave uncommitted files in its workspace. Before a launch replaces
it, SASE stops it, saves a snapshot of every repository in that workspace, and frees the
workspace. The bead of the agent gets a `SAVED WORK:` note with the commands that bring
the files back. SASE does not apply them, and it deletes a snapshot after 30 days. If
the note cannot be written, the command prints the location to stderr.

SASE never removes an agent while its work cannot be saved, something of it can still
write to the workspace, or somebody else decides about it, such as a hijack, an open
gate, or a restart that brings it back. It waits two seconds, tries once more, and then:

- **An epic launched by its bead ID** goes on without that agent and without every agent
  that waits for it, directly or through others. Agents behind it are not stopped. A
  slot that the preview shows as `BLOCKED` is left out in the same way.
- **A task, a plan file, and a scheduler recovery** start nothing.

When agents are left out, the command lists each one with its reason and exits 1, also
if the others started. If you named several targets, the ones after this epic are not
launched. Fix the reason and run it again: running agents are kept. With `--json` the
object then has `ok: false`, an `error`, and `not_started`, a list of `agent_name`,
`bead_id` and `reason`. `launched` and the lists of names still say what runs.
`launch_state` is `blocked` if nothing was left to start.

If the agents change between the preview and the cleanup, SASE looks again, at most
twice. It asks again before it removes anything that you did not confirm, unless
`--yes-to-all` is in effect.

### Plan-file launches

For an approved epic or legend, `sase bead work` proceeds in this order.

1. Validates the file against the schema for its authored tier and reports the complete
   diagnostics on failure.
2. Resolves the project's SDD and bead stores, initializing the bead store when needed.
3. Archives the plan under the resolved `{YYYYMM}/` plans directory and commits it.
4. Refreshes a remote-backed bead store before the linked epic is resolved and before
   each mint attempt. Transient failures (remote unavailable, timeout, busy lock) warn
   and continue. Any other integration failure stops before creating beads, with a
   resume command.
5. Checks any existing `bead_id`. SASE reuses the epic if its `design` names this plan
   or is empty. If the bead is missing from an existing store or the epic names another
   plan, SASE warns and creates a new epic. A missing store for a linked bead or a link
   to a non-epic bead stops the launch.
6. If a new epic is needed, creates it from the plan's `title`, `goal`, top-level
   `model`, optional `parent_bead`, and optional Patch metadata. SASE creates phase
   beads with their authored sizes in `phases[]` order, wires every `depends_on` edge,
   and commits the new `bead_id` link.
7. Invokes the existing bead-ID launch path.

A missing phase description becomes a deterministic pointer to the plan and phase ID.
Failures before the launch checkpoint is committed remove the newly-created epic and
children and restore the plan link. When graph publication cannot merge with
concurrently published history and no agents have spawned, plan-file mode restores the
plan link, preserves the unpublished graph under `refs/sase/recovery/…`, resets the
beads clone to upstream, and re-mints, within the three creation attempts. When a safety
check refuses the replay, it prints manual recovery steps and `sase doctor -v`. Every
other publication failure after the checkpoint preserves the linked, preassigned epic as
the safe retry point even though no runner spawned. If dispatch fails with no runner
spawned, plan-file mode removes a newly created graph and restores the plan link; for an
epic that already existed, it instead restores that epic's prior readiness, assignments,
and statuses. Once a runner has spawned, the linked epic and checkpoint are preserved
for recovery and partial runners are terminated. Every plan-file failure after archiving
prints the exact `sase bead work ... --yes` command to resume.

A legend can be proposed at the top level or under a task. `sase plan propose` rejects a
legend if either the active bead or the explicit `parent_bead` resolves to a phase or
plan bead.

For both epics and legends, an explicit `parent_bead` takes precedence. Otherwise
`sase plan propose` takes the first available ID from `SASE_PHASE_BEAD_ID`,
`SASE_EPIC_BEAD_ID`, and `SASE_BEAD_ID`. If that bead is closed, the proposal stays at
the top level and the PARENT section can still link to the earlier plan. Plan-file mode
resolves the parent and creates the new epic beneath it, yielding recursive IDs such as
`beads-001.2.1` or `<parent-bead-id>.1`; an unresolved parent fails with a remedy
instead of silently creating a top-level epic. A task bead that spawned a child epic
cannot be closed until that child epic closes. `--parent <bead-id>` overrides the
authored association, while `--parent top-level` explicitly creates an unparented epic.
The override applies only to plan-file targets.

For a plan file, `--dry-run` validates the plan and previews the archive destination,
phases, models, and dependency waves. It creates no beads, reserves no names, and starts
no agents. A new top-level epic shows `Epic: dry-run`. The actual launch prints
`Epic: <id>` on its last line. That ID identifies the epic in `sase bead show` and on
retries. With `--json`, the command emits one result object per target.

Scheduler recovery procs run this same `sase bead work <epic_id> --yes-to-all` path with
an execution-time guard carried in an environment variable. Inside the epic launch lock,
before any readiness, preclaim, cleanup, or launch step, bead work rechecks the guard
and exits with an error, changing nothing, when it refuses:

- **Zombie recovery** (`SASE_RECOVERY_CLOSE_TOKEN`, submitted by
  [`epic_liveness`](../automation/scheduler-default-routines.md#waits-10-second-interval))
  passes only while the epic is still an eligible zombie with the claimed close token,
  and only when every phase is also closed in the checkout's own bead store. It launches
  the land agent and nothing else.
- **Re-arm** (`SASE_RECOVERY_REARM_BOOT_ID`, submitted by
  [`epic_rearm`](../automation/scheduler-default-routines.md#epic-rearm)) relaunches the
  epic waiters that [reboot recovery](../automation/reboot-recovery.md#epics) cannot
  bring back, under their original names. It passes only while the claimed boot is still
  the current boot and the epic still qualifies: it is open, no agent of the epic is
  alive, a waiter that died with a previous boot remains, and the restart is over and
  dealt with none of its agents.

A run that carries both variables refuses. Each guard refuses once the other kind's
launch has a live owner, so the two never both launch one epic. Manual runs set neither
variable.

Both procs also set `SASE_RECOVERY_PROJECT` to the project key of their recovery claim,
because a run inside the epic's own checkout has no other way to know it. A guarded run
refuses when it has no project key, or when that key disagrees with the project the epic
was routed to or the project of the current checkout. On its own the variable does
nothing. The agents a recovery launches inherit none of these variables.

Once an epic bead exists, the shared launch path:

1. Validates that `<epic_id>` resolves to an issue of type `plan` with `tier=epic`. If
   the plan is already marked `is_ready_to_work`, the command treats the run as a retry
   and schedules any remaining non-closed phases. If the epic has authored phase
   children but every one is already closed, the retry schedules zero phase agents and
   still launches or recovers `<epic_id>.land`; an epic with no authored phase children
   remains invalid. A phase that owns a non-closed child plan/epic is delegated work
   already in flight and is skipped until that child closes or is removed; retries
   therefore do not launch a duplicate phase agent.
2. On a confirmed launch, force-reuses the deterministic bead-work names —
   `<epic_id>.<N>` (for each open phase), `<epic_id>.land` (for the land agent), and the
   additional `<epic_id>` land-agent name. It wipes any prior owner of those names that
   is a completed, failed, dismissed, or planned reservation, or a live worker still
   waiting to start (waiting owners are stopped). A live owner that is already running
   is preserved: its slot is not relaunched. An agent that an active
   [hijack](../agents/agent-sessions.md#hijack-recovery) holds for recovery is preserved
   too, along with its session, and the preview prints the command that continues it.
   This also covers owners that hold the name only as a `workflow_name`. Unfinished work
   of the replaced agents is saved first, and an agent that cannot be cleared is left
   out: see [earlier agents in the way](#earlier-agents). If the cleanup fails after it
   gave back a workspace or removed anything, or a name is still reserved afterward, the
   command aborts before it assigns any bead. A waiting phase, land, or task worker is
   not considered reusable merely because a signal was sent: SASE records explicit kill
   intent, waits for the old process group to stop, escalates when needed, and only then
   removes artifacts, releases workspaces, preclaims beads, or launches the replacement.
   If two waiting turns share the same selected name, every matching turn must be
   confirmed stopped before the new turn can reuse that name; an unresolved or
   still-running duplicate blocks the launch. `--dry-run` performs no cleanup; it only
   warns which live agents a real launch would force-reuse.

   The itemized preview labels each existing agent with the action cleanup would take —
   `BLOCKED`, `PRESERVE`, `KILL`, `REMOVE`, or `RELEASE`. Rows are grouped in that
   order, then sorted by agent name, and each prints as
   `ACTION (current-state) agent-name bead=<expected-bead> reason`, with the `bead=`
   part omitted when the slot has no expected bead. `BLOCKED` marks a slot whose
   existing owner cannot be safely classified, usually a conflicting bead association,
   an unknown live state, or a second still-running turn that holds the same name;
   session and clan members reached without their own bead ids are accepted rather than
   treated as conflicts. Every blocker is listed instead of aborting on the first one,
   and a real launch leaves out the blocked slots. `--dry-run` renders the `BLOCKED`
   rows, says which agents a real launch would not start, prints the prompt for the
   others, and still exits `0`.

   A worker that failed before startup completed may have a reserved name but no name or
   bead metadata in its run artifacts. If the name reservation points to those
   artifacts, cleanup can identify the worker: a dead process gets `REMOVE`, while a
   live `STARTING` process gets `PRESERVE` and no replacement is launched for that slot.
   If the artifacts are already gone, cleanup removes the stale reservation only after
   rechecking ownership.

3. Flips the epic plan bead's `is_ready_to_work` flag to `True` when it was not already
   ready.
4. Builds a Kahn-wave schedule from the epic's schedulable open phase children,
   respecting dependencies and excluding delegated phases with an open child plan/epic.
   When every remaining phase is delegated, or when no non-closed phase remains on a
   retry, only the land agent is launched and remains parked behind the phase beads that
   have not closed yet.
5. Associates each rendered worker with exactly one bead in its `%id`: the first phase
   uses its full agent name plus `bead=<phase-id>` beside the separate clan declaration,
   later phases combine their suffix, `clan=<epic-id>`, and `bead=<phase-id>`, and the
   land agent combines `land`, the clan, and `bead=<epic-id>`.
6. Renders a single `---`-separated multi-prompt. Each per-phase agent is named
   `<epic_id>.<N>` and references the
   [`work_phase_bead`](../macros/tags.md#available-tags) macro; a final land agent named
   `<epic_id>.land` references the [`land_epic`](../macros/tags.md#available-tags)
   macro. Every segment joins clan `<epic_id>` and assigns that whole clan to tribe
   `@epic` with the single `%clan(<epic_id>, tribe=epic)` directive. Each phase
   dependency becomes both a `%w(<blocker-agent>, for_epic=false)` wait on the blocker
   phase-agent name and a `%w(bead=<blocker-phase-id>)` closure wait. The explicit
   `for_epic=false` keeps intra-epic sequencing agent-only under the flipped follow
   default. The land agent likewise waits on every launched phase agent and on every
   authored phase bead, including already-closed or currently delegated phases.
   Requiring both conditions prevents a phase that delegated to a child epic from
   releasing dependents merely because its original agent finished; the child epic must
   land and close the parent phase first. A failed or killed phase keeps dependents and
   the land agent parked until its agent name is retried successfully and its bead
   closes. A runner parked on one of these waits hands off to a lean waiter after 30
   seconds, preserving the visible WAITING row and process identity; it returns to the
   full runner when the dependency releases or the process is killed.
   `SASE_RUNNER_LEAN_WAIT=0` keeps the wait in the full runner for diagnosis. `xsmall`,
   `small`, and `medium` phases implement directly with `%model:@xsmall`,
   `%model:@small`, and `%model:@medium`, respectively. Only `large` and `xlarge` phases
   append `#plan` after their work reference and use `%model:@large` and
   `%model:@xlarge`. Each size alias resolves directly to its configured target — there
   is no intermediate hop through a second alias. A stored phase `model` always wins
   over the size-derived alias without changing whether the phase receives `#plan`, and
   a missing size behaves as `small`. The land agent emits `%model:<value>` when the
   epic plan bead has a stored `model`. Without one, it emits the configured
   `llm_provider.epic_lander_model` (shipped default `@large`) below
   `bead.big_epic_phase_threshold` and the configured
   `llm_provider.big_epic_lander_model` (shipped default `@xlarge`) at or above the
   threshold (default `5`), using the total authored phase count even when resumed work
   has already-closed phases. These two fields are independent, directly-configured
   scalars with their own shipped defaults; neither chains through the other or through
   any other alias. Builtin size aliases can be configured under
   `llm_provider.model_aliases.builtin`. Every phase and land segment carries the
   `%auto` line for its `autonomy.roles` profile (see
   [configuration.md#autonomy](../config/agents-and-runners.md#autonomy)). The default
   is `standard`: submitted tale plans are approved and archived, and submitted epic
   plans are approved and launched as child epics beneath the phase or land bead.
   Setting the role to `tale` makes nested epic plans park for human review. An agent
   may author a tale or an epic as needed; the plan's authored `tier` selects the
   corresponding follow-up path. The land agent prefers a tale for remaining work that
   one agent can finish. Because nothing resumes the landing after a tale's coder
   finishes, the land agent triages follow-ups first and writes the epic's closeout into
   the tale as its final step, while a child epic instead hands the resumed landing to
   its own land agent through `parent_bead`.
7. Before spawning any runner, batch-preassigns every scheduled phase bead to its
   rendered worker and the epic bead to `<epic_id>.land`, setting all of them to
   `in_progress`. It commits readiness, assignments, and the complete graph as one
   `chore(beads): checkpoint approved epic graph <id>` checkpoint. A retry whose graph
   is already committed may have no new checkpoint commit. Before dispatch, SASE applies
   the target-specific synchronization rules below.
8. Dispatches the rendered multi-prompt. Runner-side waiting claims and launch
   promotions see their preassignment and become no-ops. Each segment uses a force-reuse
   `%id(!<agent_name>, bead=<bead-id>)` form (with `clan=` on join segments), so
   re-running `sase bead work` after a killed or failed run wipes stale name owners
   before relaunch. The schedule is status-blind and uses agent liveness, which makes
   the checkpoint safe to retry.

The default phase prompt asks a planner to split work left unfinished by an earlier
agent into a child epic. While that child is open, retries of the parent epic skip the
delegated phase. Finishing the last child as `done` can
[close the phase automatically](bead-cli-records.md#sase-bead-close-id-id2). Canceling
or removing the child leaves the phase open. A retry can then schedule it again. Closing
the phase satisfies the bead wait. Dependents and the land agent also wait for the phase
agents named in their prompts.

When assigned work is finished, record a return before closing. See
[`sase bead return`](bead-cli-records.md#sase-bead-return-id). A later return on the
same open bead replaces the stored record. Return text and evidence are public on the
bead.

See the generated [`sase bead` CLI reference](../cli/bead.md#sase-bead-work) for this
command's options.

Progress, timing, and admission are separate from the dependency schedule. Kahn waves
and `%w` waits decide _order_; they do not wait for an LLM or a runner slot merely to
register the remaining deterministic names. Capacity admission is when a spawned child
actually acquires a runner. A fast CLI return means the requested names are reserved and
the children are registered, not that every child has already been admitted to a
provider. `already_running` retries return before cleanup, bead writes, publication, or
reservations.

Human stderr may print throttled `launch_timing target=... stage=...` lines while a
launch is in progress (current target/stage and completed/total owners when known).
Those lines are progress, not part of the command's JSON contract: `--json` still prints
one complete result object per processed target (newline-delimited for several targets)
and is otherwise byte-stable. Enable the same structured stage records at info level
with `SASE_BEAD_WORK_TIMING=1` (bead work) or `SASE_AGENT_LAUNCH_TIMING=1` (generic
agent launches). Durable stage and summary events also append to
`~/.sase/logs/tui_launch_timing.jsonl` (overridable with `SASE_TUI_LAUNCH_TIMING_PATH`).
`--dry-run` does not create reservations or mutate agent/bead state.

SASE selects the highest-priority macro tagged `work_phase_bead`, `work_task_bead`,
`land_epic`, or `land_task` for each role. Project and user macros can override the
built-ins. Two matches at the highest priority for one role cause an error. Dependency
waves proceed without a separate human approval between waves.

When the epic plan bead is attached to Patch metadata (`--patch`, `--changespec`, or
`--bug-id`), `sase bead work` preserves the current project's VCS context in the
generated prompt. The first phase segment targets the project reference and adds a `#pr`
reference for the Patch, while later phase and land segments target the Patch ref
directly. For non-Patch epics launched from a known SASE workspace, each segment is
still prefixed with the project's
[project tag](../macros/reference-syntax.md#project-tags) (for example `+sase`, which
expands to `#gh:gh_sase-org__sase`); a bead routed to another enabled project uses that
project's tag. If the current directory is not associated with a SASE project, the
prompts are left unprefixed and run in the caller's normal launch context.

If checkpoint creation fails before it commits, the command restores every phase/epic
status and assignee it changed, and restores `is_ready_to_work` only when this attempt
set it. A detached-store publication failure after the local checkpoint commit stops
before spawning and preserves that checkpoint as the safe retry point; rerun without
`--no-push` after fixing the remote. For an existing epic, an agent-dispatch failure
before any runner spawns restores the prior assignments and commits the recovery.
Plan-file mode additionally removes a graph created by that invocation and restores its
plan link. A partial-spawn failure SIGTERMs the children it did start and preserves the
preassigned checkpoint for recovery. An epic that was already ready remains ready.

Successful launches do not add a post-launch bead commit: the pre-spawn graph checkpoint
is the complete launch-owned state. The accepted `bead.push_after_commit` configuration
field is not consulted by this current path. The exact synchronization sequence depends
on the target:

- For a bead-ID target, SASE runs the managed sync worker synchronously after the
  checkpoint unless `--no-push` was passed. A store with no Git remote makes that sync a
  local no-op. Any reported sync or push error stops the launch before dispatch,
  including for an in-tree Git store. A remote-backed detached store has the additional
  requirement that the checkpoint was actually pushed.
- For a plan-file target, SASE synchronously publishes a remote-backed detached bead
  graph before dispatch. After a successful dispatch it makes a best-effort synchronous
  push of the plans store, which publishes the archived plan and its `bead_id` link. A
  failure in this later plans-store push is a warning, not a launch failure.
- `--no-push` skips these synchronization steps. It is usable only when workers can see
  the local checkpoint directly; a remote-backed detached bead store exits nonzero
  before any agent is spawned.

## Related

- [Bead CLI](bead-cli.md)
- [Bead TUI integration](bead-tui.md)
- [Plans](plans.md)
