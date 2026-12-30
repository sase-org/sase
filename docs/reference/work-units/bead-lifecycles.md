---
title: Bead lifecycles
description:
  The status transitions for SASE beads, flag beads, bead claims, and stranded work.
---

# Bead lifecycles

This page describes the status transitions that govern beads and their claims.

## Status Lifecycle

| Status        | Icon | Description                                                                            |
| ------------- | ---- | -------------------------------------------------------------------------------------- |
| `open`        | `○`  | Work has not started. Ordinary tasks are drafts. Due flag tasks can enter flag review. |
| `claimed`     | `◎`  | Reserved by a live agent that has not started work                                     |
| `ready`       | `◇`  | Task offered for ordinary triage                                                       |
| `snoozed`     | `◈`  | Task deferred to a wake time with an optional additional `+1` target                   |
| `in_progress` | `◐`  | Being worked on, or preassigned by an epic/task launch checkpoint                      |
| `closed`      | `✓`  | Completed, canceled, or superseded                                                     |

Status can transition between values via `sase bead update --status=<status>`. A task
normally moves `open → ready` when its draft is proposed, `ready → open` when retracted,
and `ready → in_progress` when launched. Only task beads may carry `ready`; set it after
the title, description, notes, dependencies, and any desired size or model are ready for
human review. Moving a bead to `closed` is rejected while any descendant remains open,
claimed, ready, snoozed, or in progress. Close those descendants deliberately first;
`update --status=closed` never cascades. `sase bead open <id>` reopens the bead and
every closed ancestor above it, archiving their resolution, close reason, and close
timestamp into [close history](bead-triage.md#close-history) instead of discarding them,
so a closed parent never sits above reopened work but the reason it was closed is not
lost either. `claimed` is machine-managed by the agent runner (see
[Bead Claim Lifecycle](#bead-claim-lifecycle)); do not set it by hand. `snoozed` cannot
be set through `update --status`. The command `sase bead snooze <id> -u <time>` records
the required wake time. See [Snoozing a Task Bead](bead-triage.md#snoozing-a-task-bead)
for the full workflow.

When an agent invokes `sase bead open`, the target must be closed; any other status
exits `2` before mutation and points to `sase bead read` for inspection. A human opening
an already-open bead gets an `Already open` result without a new commit. A successful
reopen records the acting opener in the reopen events for the bead and any reopened
ancestors.

Every new close records a typed `resolution`: `done`, `canceled`, or `superseded`. The
default is `done`. A task can require a
[worker return](bead-cli-records.md#sase-bead-return-id) or an
[answer receipt](beads.md#required-answers) before it can close as `done`. A note or
close reason alone cannot satisfy these requirements. A bead that a
[run](beads.md#runs-on-a-bead) works on can close together with that run. Repeating a
close with matching details leaves the existing close intact. A new note is saved, but a
conflicting reason or resolution prevents any write. Historical closed beads are not
backfilled, so their resolution remains unset and human-readable detail views show
`(unrecorded)`.

## Canceling a bead {#canceling-a-bead}

By default, when a person closes a bead as `canceled`, SASE stops work on that bead and
its descendants and blocks automatic starts, including retries and follow-ups. The
[normal close rules](bead-cli-records.md#sase-bead-close-id-id2) apply first. Canceling
a tree with unfinished children requires a forced close and a reason.

```text
$ sase bead close <id> -R canceled -r "Not needed"
✓ Closed          <id> — Update the exporter
  Stopped 7 agents. <id>--code was already finishing, so it was left to finish.
```

SASE records which bead each agent was launched for. Cancellation follows that link
through [automatic follow-ups](../agents/agent-sessions.md#sequential-agent-sessions),
monitors, and gates. In a [task swarm](bead-work.md#task-launches), only the assigned
member receives [change notices](bead-changes.md), but cancellation covers the whole
swarm, including members waiting to start. A canceled queue entry shows `STOPPED` and
triggers no retry or escalation.

An agent with no bead assignment can acquire one during its run. That bead then
determines which cancellation can stop it. An existing assignment cannot be replaced
this way. Reading or mentioning a bead leaves the assignment unchanged. An agent that a
person edits and relaunches from the TUI keeps the bead of the agent it replaces.

SASE saves a snapshot of unfinished work before releasing a stopped agent's workspace.
The CLI lists the snapshot files. If saving fails, SASE keeps the workspace.

| Close                                                      | Its agents  |
| ---------------------------------------------------------- | ----------- |
| `canceled` by a person, in a terminal, the TUI, or a gate  | Are stopped |
| `canceled` in an app such as Bob that acts for a person    | Are stopped |
| `canceled` with `--keep-agents`                            | Carry on    |
| `canceled` by an agent, or by SASE for its own bookkeeping | Carry on    |
| `done` or `superseded`                                     | Carry on    |

Some agents are left alone, and the reply says why:

- An agent that is already finishing can finish its current turn. No automatic follow-up
  starts.
- An agent that a person [hijacked](../agents/agent-sessions.md#hijack-recovery) belongs
  to that person.
- An agent deliberately launched by a person with the cancellation already recorded
  keeps running.

The close takes effect first. The CLI then waits up to 15 seconds for agents to stop and
checks once more. The
[`bead_cancel_checks` job](../automation/scheduler-default-routines.md#waits-10-second-interval)
continues unfinished stops. Its first pass records the current state of each store.
Later passes catch new cancellations, including those made through a gate or synced from
another machine. If an epic is being created during cancellation, SASE lets creation
finish, then stops its agents and closes its beads.

Reopening the bead ends the stop: agents that still run are left alone, and agents that
were stopped stay stopped. Turn the whole behavior off with
[`bead.cancel.stops_agents`](../config/automation.md#bead-cancel-stops_agents).

## Flag Bead Lifecycle

A flag bead is not a fourth issue type and not the epic or task that introduced a
feature. It is a top-level task bead of type `flag`: the dedicated removal dossier for
one SASE feature flag, linked from the code-owned registry. Feature flags are a
`sase`-project concern only.

Two kinds exist, and the registry default is derived from the kind:

- **`beta`** — default **off**. The behavior is unproven; a user opts in.
- **`sunset`** — default **on**. The behavior is already the default; the flag keeps the
  old branch reachable while callers migrate.

The bead carries seven required fields. `sase flag new` supplies `key`, `kind`,
`remove_by_date` (today + 90 days), and `remove_by_release` (current minor + 2). The
author describes both branches with `--when-enabled` and `--when-disabled` and the
removal criteria with `--remove-when`. The typed body block renders those fields.
`-d/--description` seeds the registry entry's one-line help.

Create feature flags with `sase flag new <key>`, not by hand-editing the registry and
not with `sase bead create` or `/sase_new_task`. The command creates the typed task
bead, prints the registry entry to paste, and shows the both-states test checklist.
`sase bead create -T 'task(flag)'` is refused because the type is not agent-creatable.

Flag review requires an `open` flag task. The scheduler skips flag tasks in `ready` or
`snoozed` status for both flag review and ordinary task triage. A flag becomes due when
it reaches both the date and release thresholds. Reaching them leaves the status and
boolean value unchanged. `sase bead update <id> -b YYYY-MM-DD/release` sets both
thresholds.

The scheduler raises a
[FlagTriage gate](../automation/notification-types.md#flag-triage-notification) for a
due `open` flag bead. **Remove** lets the reviewer choose which branch to keep. **Keep**
requests a conversion to a permanent configuration setting.

## Bead Claim Lifecycle

An agent launched with `%id(<name>, bead=<id>)` reserves its bead before it starts
working, so a bead is never silently owned by a process that nothing else can see:

```
open ──claim──▶ claimed ──promote──▶ in_progress ──close──▶ closed
  ▲                │
  └────release─────┘        (claim owner died before launching)
```

- **Claim.** When a bead-carrying agent enters a wait phase (dependency `%wait`,
  runner-slot, or duration waits), the runner sets the bead to `claimed` and assigns it
  to the agent name. Claims are written to the project's canonical bead store, committed
  locally, and then published synchronously on a best-effort basis so other hosts can
  see the claim: the runner runs the managed sync worker for that store right after the
  commit lands. Publication never rolls a claim back — a missing git repo or missing
  remote is a silent local-only outcome, and a real sync failure only prints a warning
  with the managed-sync log path while the local commit stands. Claiming is advisory: it
  never blocks or fails an agent launch, and a straight-through launch with no waits
  skips it entirely. Because it is advisory, the claim is acquired **best-effort**: the
  runner retries a bounded number of times (refreshing the canonical store once when the
  bead is not there yet, which is normal right after an epic graph is published), and
  whatever it fails to acquire is picked up by the `bead_claim_checks` reconciler. A
  bead can therefore turn `claimed` a few seconds after its agent starts waiting rather
  than instantly.
- **Promote.** Immediately before model execution the runner performs the existing
  just-in-time claim, which sets `status=in_progress` and assigns the runner name.
  Promotion is what makes the claim permanent; from that point the claim is never
  released automatically. In managed standalone SDD stores the promotion must produce a
  local commit and is published the same best-effort way before model execution; in
  in-tree stores the agent commits the promotion along with its implementation instead.
- **Attach.** A launch whose bead was already closed when it was submitted attaches
  without reopening. Status, assignee, resolution, close reason, `closed_at`, close
  history, and every ancestor stay as they were. The same mutation appends one
  `CLOSED-BEAD LAUNCH:` note authored by the launching agent:

  ```text
  CLOSED-BEAD LAUNCH: agent <agent> launched against this closed bead; status left closed.
  Launch submitted <submitted_at>; run <run_id>.
  Prior close: <closed_at> · <resolution>.
  ```

  The `; run <run_id>` clause is omitted when the run id is absent; a missing
  `closed_at` or resolution prints `unknown`. There is no dedup: every such launch adds
  one note. The agent's prompt starts with this host notice:

  ```text
  Host notice: bead `<id>` was already closed (`<resolution>`, `<closed_at>`) when this
  run started. This run is attached to it without reopening it, and a
  `CLOSED-BEAD LAUNCH:` note on the bead records the relaunch. First check whether the
  earlier work already landed (`git log --grep <id>` and the bead's notes via
  `sase bead read <id>`). If it did, verify it and finish without redoing it; closing
  the bead again is a safe no-op. If the work is genuinely unfinished, run
  `sase bead open <id>` first and close it yourself with
  `sase bead close <id> --note "<what you verified>"` when done (the finalizer will not
  close a reopened `open` bead). If the resolution is `canceled` or `superseded`, do not
  redo the work unless this prompt explicitly asks for it.
  ```

  A [cancellation that stops agents](#canceling-a-bead) also covers queued launches.
  Other closes after submission can fail the launch with `closed_while_queued`. The
  error names the bead, its `closed_at`, its resolution (plus the close reason when
  present), the submission time, and the remedy: relaunch to run it against the closed
  bead deliberately. `sase bead open` remains the path for a premature close. An
  automatic [strand recovery](#stranded-beads) never fails this way: it ends as
  completed without starting.

- **Release.** If the owning agent dies before it ever promoted its claim, the bead
  returns to `open` with an empty assignee. The runner shutdown path releases the claim
  when somebody asked for the stop (except when a retry handoff is pending, which keeps
  the claim), and the `bead_claim_checks` job is the backstop for every other end:
  SIGKILL, crashes, unasked stop signals, and reboots. An agent that
  [a reboot can still bring back](../automation/reboot-recovery.md) keeps its claim. The
  job releases a claim only when the owning agent is dead, never promoted, and
  resolvable to its artifact; anything else is left untouched and reported by
  `sase doctor` instead. A committed release is published the same best-effort way as a
  claim, so a freed bead does not stay claimed on other hosts.
- **Reconcile.** The `bead_claim_checks` job — registered under the `waits` routine —
  runs in both directions. Next to the release pass above, an acquire pass claims a bead
  on behalf of a live agent that is waiting without a claim, which is what makes a lost
  or delayed claim self-healing within one `waits` interval. A held claim is recorded in
  the agent's `bead_claim.json` artifact file, so an agent that already holds its claim
  costs the job nothing: it is filtered out without opening a bead store. Each tick
  reads recent owners from the artifact index; hidden or dismissed owners that never
  wrote a done marker, and owners that finished more than a day ago, are reconciled by
  the job's hourly full-history pass instead (see
  [default routines](../automation/scheduler-default-routines.md)). `sase doctor`
  reports the residue in either direction — a claim with no resolvable owner, and a live
  pre-launch agent whose bead is still `open`.

Claim and release are compare-and-swap operations: a claim succeeds only from `open`
(re-claiming your own claim is a no-op), and a release succeeds only when the bead is
still `claimed` by the releasing agent. Both decline silently rather than overwriting
someone else's state, so all three layers are safe to run concurrently.

The diagram above describes an ordinary bead-carrying agent. `sase bead work` uses a
stronger batch checkpoint: before spawning any epic worker, it sets every scheduled
phase to `in_progress` with its deterministic worker as assignee and does the same for
the epic and land worker. The later runner-side wait claim and launch promotion become
idempotent no-ops. Scheduling still ignores bead status and decides from agent liveness
(artifacts and PID checks), so a retry can schedule preassigned work without creating a
duplicate name.

For a [task launch](bead-work.md#task-launches), the assignee is the worker named
`<task-id>` or the member the swarm macro designates as owner. Before starting any
agent, SASE sets the task to `in_progress`, commits the assignment, and synchronizes it.
This path skips `claimed`. With `--no-push`, a launch can proceed from a local
checkpoint only if the workers have access to it. A
[detached store with a remote](bead-work.md#task-launches) requires publication before
launch.

### Taking over another agent's bead

A launch can name a bead that another agent already has, with `%id(…, bead=…)` or
through the plan that [`#coder`](../macros/directive-composition.md#launch-coder) names.
SASE lets the new agent take the bead over only when it can prove that the earlier agent
is dead. It applies the first of these rules that fits:

| The bead                                                           | What happens                                                             |
| ------------------------------------------------------------------ | ------------------------------------------------------------------------ |
| is closed                                                          | An explicit launch attaches to it, as described above.                   |
| has no agent, or already belongs to this agent or its session      | It is claimed as usual.                                                  |
| has finished work that could not be committed                      | The launch is refused, because that work is still at risk.               |
| has an agent that runs, waits, asks, or hands over                 | The launch is refused. Stop that agent first; there is no force option.  |
| has an agent that is hijacked or paused by a restart               | The launch is refused. Continue that agent or give it up first.          |
| has an agent that ended less than two minutes ago                  | The launch is refused, and the message says how many seconds are left.   |
| has an agent whose end is unproven, or that ran on another machine | The launch is refused. Release the bead once you know the agent is gone. |
| has an agent that is proven dead                                   | The new agent takes the bead over.                                       |

SASE checks this twice: before the launch takes a workspace, and again when the runner
claims the bead. The second check reads a fresh copy of the bead store and lets one
claim at a time have the bead, so two launches at once start only one agent. If the bead
has changed in between, the runner refuses to start.

A refusal starts nothing else in the agent's place. It names the agent that has the
bead, what that agent is doing, and the command to run next. For a parked agent these
are [`sase agent recover NAME`](../agents/agent-sessions.md#hijack-recovery) after a
hijack or `sase reboot resume NAME` after a restart, and
`sase agent recover NAME -a dismiss` to give it up. For finished work that could not be
committed, it says where the work is and gives two commands: one continues in the
earlier agent's session, and the other gives the work up.

After a takeover, the bead has a `BEAD TAKEOVER:` note that names both agents and says
where the earlier agent's saved work is. The new agent's prompt starts with the same
facts. An automatic restart never takes a bead over, so an agent that lost its bead
cannot get it back by restarting.

These launches do not follow the table, because they settle who owns the bead
themselves: [`sase bead work`](bead-work.md), and the automatic recovery of a
[stranded bead](#stranded-beads).

## Stranded beads

A bead is stranded when nothing will resume it. The usual case is `in_progress` work
with no live session member, pending monitor, gate, handoff, or recovery, and no
launched child epic still working. Standalone `in_progress` task beads are included.

A terminal [workspace hold](../agents/workspaces.md#held-workspaces) preserves recovery
evidence but does not make that finished turn an active bead owner, even if it still has
a staged-handoff record. With no other live owner, the bead can become stranded. A live
successor still owns the bead through its own session member.

An adopted staged handoff whose successor has been delivered no longer owns the bead;
the successor owns it through its own session member, and with no other live owner the
bead can become stranded.

Host completion can also strand work it already closed. When a run's product commit or
declaration recovery fails with unlanded work, the host reopens that run's standing
`done` closes and any closed ancestors, appends one `STITCH FAILED:` note, and stores
structured failure facts on the bead. The reopened bead is `open`, not `in_progress`;
ordinary unassigned drafts stay excluded. Surfaces read the structured facts, never the
note text. The recovery action does not retry the product commit. Re-running the same
failed finalizer does not duplicate the note. A later claim or live successor owns the
work again, and a new verified close clears the active stranded verdict.

ACE names this state ⚐ STRANDED. Epic and phase waiters that also wait on the bead stay
parked until that close is verified; an agent finishing is not enough to release them.

Classifier states are `owned`, `delegated`, `settling` (a 120s grace after a turn ends),
`stranded`, `blocked` (an ancestor waiting on a stranded leaf), and `unknown` (the
collector could not read the session).

During a TUI `,x` / `,X` kill-and-edit or `w` wait-relaunch, an active relaunch hold
classifies the bead as `owned` with reason `relaunch` until the replacement launch lands
or the user cancels it.

Stranded causes, first match wins: `followup_failed`, `failed`, `stopped`, `lost`,
`child_landed`, `close_failed`, `kept`, `unclosed`. Completion-failure recovery uses
`failed`.

By default the
[scheduler](../automation/scheduler-default-routines.md#waits-10-second-interval) can
recover a bead left `kept` or `unclosed` by an agent below the
[strand floor](../config/agents.md#escalation-floors-strand). SASE uses the last agent
turn's model. The turn that began a session never counts as its last one once a later
agent in that session has finished, even if its own finish was recorded later.

The first scan sets a cutoff for each project. Only work stranded after that cutoff
qualifies. Automatic recovery skips work with no last-turn record and work already in
recovery. By default it also respects a concrete model pinned in the original typed
prompt. A recovery agent forks the last turn and takes over the bead. If that agent
leaves the bead stranded again, SASE [alerts you](../agents/escalation-outcomes.md) for
review.

A recovery can wait a long time for a runner slot, so it checks the bead again before it
starts. If the bead was closed, has another live owner, or was handed on to a child
epic, the recovery ends as completed with a `Not started:` reason in its output. It
sends no notification, and waits on its session resolve. A bead store that cannot be
read does not stop a recovery.

The [resolve modal](../tui/artifacts-tab.md#resolving-stranded-work) offers a fork,
manual escalation, or closure. The editable **Continue** prompt includes
`%id(bead=<id>) #fork:<turn>`. `sase doctor` reports stranded beads on the
`project.beads` check. In the TUI, `status:stranded` in the Beads pane lists the
stranded backlog as a worklist.

A live waiter blocked on a stranded bead raises one `wait_checks` notification for that
bead, shared by all waiters currently blocked on it.

ACE toasts each stranding incident once; a burst of more than three newly stranded beads
collapses into one summary toast. While the collector cannot read sessions (`unknown`),
ACE keeps showing the last complete report.

## Related

- [Beads](beads.md)
- [Bead triage](bead-triage.md)
