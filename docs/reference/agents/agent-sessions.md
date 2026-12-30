---
title: Agent sessions
description: Look up sequential agent sessions and their shared history.
---

# Agent sessions

This page describes the sequential session model and how related agent turns are shown.

SASE uses three kinds of agent grouping. The
[directive reference](../macros/directives.md) documents their prompt syntax.

| Group             | Purpose                                                              |
| ----------------- | -------------------------------------------------------------------- |
| **Agent clan**    | A named, rootless container for parallel agents                      |
| **Agent session** | A strictly sequential chain named `<session>--<suffix>`              |
| **Agent tribe**   | A user-managed label displayed with an `@` prefix, such as `@review` |

Dot-separated names also define an agent _hood_: `foo.bar` and `foo.baz` are neighbors
in hood `foo`, and the agent named `foo` belongs to hood `foo` as well. A deeper name
belongs to every hood along its dotted path, so sase's TUI can group `foo.bar.worker`
with peers under `foo.bar` and cousins under `foo`. A session joins hoods under its bare
session name, not its root member's `--` name, so a session `foo` and a single agent
`foo.bar` are related in both directions exactly as two single agents with those names
would be. Clans use that namespace rule deliberately, while dotted names alone do not
create clan or session membership.

In `audit.2--1`, the `.2` belongs to the clan member's name, `audit.2`, and `--1`
identifies its first numbered follow-up. Later turns use the same session name. For
example, if `audit.2--code` requests a successor named `review`, the new turn is
`audit.2--review`.

### Forced Session-Name Reuse

The bare session name is the part before `--`: `foo` names the session containing
`foo--reviewer`. Forced reuse of `foo` stops its running turns and deletes the run
artifacts and saved launch bundles that reserve the name, including records from earlier
uses of `foo`. Before launching the replacement, cleanup rebuilds the name registry; if
any record still reserves the name, launch fails with an error identifying that record.
Reusing a session inside a clan preserves the enclosing clan.

What happens to an old turn's uncommitted files depends on the state of that turn:

- **A finished turn that [still holds it](workspaces.md#held-workspaces).** Forced reuse
  saves a snapshot of each repository with unfinished work, frees the workspace, and
  sends a [`workspace-rescue`](../automation/notification-types.md) notification with
  the snapshot's location. `sase bead work` notes the snapshot
  [on the bead](../work-units/bead-work.md#earlier-agents) instead.
- **A running turn.** It normally frees the workspace itself as it stops, so forced
  reuse saves no snapshot. The files stay in that checkout until another launch prepares
  it. That launch saves the snapshot before cleaning the checkout.

The files never move into the replacement's workspace. SASE deletes snapshots after 30
days.

Forced reuse deletes nothing if the old turn is [hijacked](#hijack-recovery) or
[paused for a reboot](../automation/reboot-recovery.md#paused-workspaces), if an open
gate still needs the workspace, if a process of the turn can still write to it, or if
the work in a held workspace cannot be saved. The error names the agent and the reason.

Before deleting any records, forced reuse verifies that each monitor has finished
settling and its supervisor has exited. If ownership changes, a monitor is still
settling, or a successor starts outside the selected session, cleanup preserves the
records. Check the current session members before retrying.

If a monitor was staged but never launched, forced reuse discards the stage when cleanup
includes both the monitor and its starter. This includes a handoff held after the
starter's finalizer failed. Once discarded, the stage cannot be recovered with
`sase agent readopt`. If the starter is outside the selected session or adoption is in
progress, cleanup preserves the records.

An individual turn name, such as `foo--reviewer`, targets that turn's records. A clan
container with members cannot be replaced as though it were one agent. See the
[directive syntax](../macros/directive-syntax.md#syntax) for forced-reuse syntax, and
[hijack recovery](#hijack-recovery) for continuing with retained workspace changes.

## Sequential Agent Sessions

An agent session is a strictly sequential chain. Attaching the first follow-up to an
agent creates a session. A handoff can do this automatically, or a prompt can request it
with `%i(suffix, session=parent)`. SASE gives the original agent a `--<role>` suffix and
reserves the bare base name as a pure session container. Generic originals become
`<session>--0`; plan proposers use `<session>--plan`. Because creation requires an
attachment, a session always has at least two members.

For example, attaching a reviewer to agent `foo` creates session `foo`, renames the
original to `foo--0`, and names the new member `foo--reviewer`:

```text
%i(reviewer, session=foo) Review the diff produced by this session.
%i(tester, session=foo) Run the focused tests and report any failures.
%i(@, session=planner) #with_feedback:: Add failure handling before coding.
```

The positional suffix is a bare token: write `%i(reviewer, session=foo)`, not
`%i(--reviewer, session=foo)`. `%i(@, session=foo)` allocates the next free numeric
suffix.

When SASE starts a follow-up, an explicit bead assignment takes precedence. Otherwise
the follow-up inherits the preceding member's bead, phase, and epic IDs. If that member
has no recorded association, SASE checks the session parent. A member you attach
manually with `%i(suffix, session=parent)` gets no automatic bead assignment.

Every session member has an `agent_session_role` derived from its suffix:

| Suffix                                          | Role                           | Display behavior                 |
| ----------------------------------------------- | ------------------------------ | -------------------------------- |
| `plan`, `code`, `epic`, `commit`                | Corresponding built-in role    | Built-in plan-chain status rules |
| Numeric (`@` allocates the next free number)    | Feedback or question round     | Built-in round status rules      |
| Any other word (`reviewer`, `tester`, `audit`)  | The suffix itself, an open set | Ordinary RUNNING/DONE statuses   |
| A numbered `sase pipe --name` word (`review_2`) | The requested word (`review`)  | Ordinary RUNNING/DONE statuses   |

Arbitrary suffixes are ordinary session labels, not configured lifecycle hooks. SASE
does not discover or execute custom `kind: agent_session` definitions. Replace a stale
definition with an explicit session attachment or an agent-requested launch.

An agent turn is the assistant speaking, a monitor turn is a tool result arriving, and a
gate turn is the human's move.

A `--mon` suffix (and `--mon-0`, `--mon-1`, … for later members in the same session) is
a **monitor turn**: a session member whose work is one supervised OS command instead of
an LLM turn, created by `sase monitor start`. See [Monitors](../automation/monitors.md).

A `--esc` suffix identifies an **escalation successor**, the session member that takes
over a question, plan, or voluntary escalation.
[Stranded work](../work-units/bead-lifecycles.md#stranded-beads) joins the stranded
bead's session as a deterministic `--esc_<short>` member when local attachment is
available. Otherwise it uses a standalone fork named `escalation-<incident-id>`. See
[Escalation outcomes](escalation-outcomes.md).

A `--gate` suffix (then `--gate-0`, `--gate-1`, …) is a **gate turn**: a named, non-LLM
session member that owns a durable user decision. The asking agent ends its turn, the
pending gate occupies no runner slot and contributes no accumulated session or clan
runtime, and the turn settles after the decision's commands complete. It can retain or
release the workspace claim according to its claim policy. An answered branch may launch
the next agent-turn member; timeout, stop, failure, and loss do so only when that branch
explicitly declares a follow-up. The built-in question, plan, workflow HITL, and
agent-initiated launch flows use this model, as can custom `sase gate create --turn`
requests. See
[Command-backed interaction gates](../automation/notification-gates.md#command-backed-interaction-gates-1).
Killing the session or any non-gate member never signals that decision run, its option
command, or a follow-up still parented to it. Cancel stops a pending gate; once
execution is accepted, cancellation is refused. Stop that decision with
`sase agent kill -n <session>--gate`. See
[sase agent kill](../cli/agent.md#sase-agent-kill) and the Agents-tab
[kill](../tui/agents-tab.md#x-how-a-kill-is-carried-out) section.

`sase pipe '<prompt>'` hands work to the next session member in the same workspace and
claim, after the calling turn ends. The command stages its request; the caller then
finishes through `/sase_final` before [host completion](#handoff-completion) can start
the successor. The successor gets the next free numeric suffix (role `feedback`) by
default, or an explicit `--name TOKEN` suffix (role: the token itself), per the suffix
table above. When `<session>--TOKEN` is taken, the successor is numbered instead of
refused: `--name review` gives `foo--review`, then `foo--review_2` and `foo--review_3`,
all with the role `review`. The command previews that name (`successor` in `--json`)
without reserving it; the host makes the final choice when it starts the successor. The
built-in suffixes `plan`, `code`, `epic`, `commit`, `mon`, `gate`, and `esc` are refused
as names. An escalation successor whose `--esc` name is taken is numbered the same way
(`--esc_2`, role `esc`). Every host-composed successor inherits autonomy structurally
from its predecessor's live record. See
[Monitors: Pipe vs. monitor](../automation/monitor-operations.md#pipe-vs-monitor).

The successor reads the piped prompt as literal text, and so does an escalation
successor. Project tags, macros, directives, `$(...)`, Jinja, and `@path` in it do
nothing, so `%auto` there cannot change autonomy. Route with `--model`, `--name`, and
`--fresh`. The command refuses a prompt that opens with a project tag, a known macro, or
a known directive.

SASE resolves `parent` to the newest visible matching agent or session member in the
current project. If the parent is still running, the new member appears immediately as
WAITING and starts only after that exact parent artifact completes successfully. If the
parent fails, stops, or is killed, the queued member becomes STOPPED and SASE sends a
completion notification.

If the parent is missing, ambiguous, or dismissed, or the composed member name already
exists, launch preparation fails before spawning the member. Collision errors suggest
`%i(@, session=parent)`. `%wait:<session>` and `#fork` references to the bare session
name resolve through the session container; `sase agent wait <session>` uses the same
session target and waits for successors that appear after the wait begins. A bare name
also covers an agent that becomes a session after the fork or wait was bound: a fork
bound while the parent is still a plain agent stays waiting through review and coding
once that parent is promoted into a session. An exact `--<suffix>` name targets one
member. A member attached to an agent already inside a clan inherits that clan
membership.

A monitor or gate turn that ended unsuccessfully without handing off to a follow-up
member normally keeps a bare-session wait blocked. Retries are the exception: when the
same session generation (the newest root plus its attached members) also contains a
newer turn of the same kind, SASE ignores the older failed turn while resolving the bare
session name. For example, if `--mon` fails to start and `--mon-0` takes over, the
session wait follows `--mon-0` and the other members instead of staying blocked on
`--mon`. The newer turn only replaces the older failure; it still has to finish
successfully (or hand off) before the session can settle. Kinds never mix: a newer gate
does not excuse a failed monitor, or vice versa. An exact wait on the old turn's full
name still reports that turn's own failed outcome. A session member that has crossed its
own dependency waits and is only queued for a runner slot is still a live member, so
bare-session `%wait` and `#fork` targets stay blocked until it finishes. Members still
parked on their own dependency waits stay out of the session aggregate so sibling waits
cannot deadlock. A failed turn that handed off to a follow-up does not release a `#fork`
wait while that follow-up is still pending.

`%wait` uses the same session and turn vocabulary. `%wait:<session>` and
`%wait(session)` wait for the whole generation. `%wait(session, target=turn)` captures
the current turn when the wait is bound — a pending gate if the session is parked there
— and releases when that turn completes or hands off successfully. A failed pinned turn
does not release the wait merely because another session member succeeds. See
[Launch directives](../macros/directive-launch.md) for the `%wait` keyword contract,
including the epic-follow interaction.

`#fork:<session>` contributes every known concrete turn — agent, monitor, and gate turns
alike — in chain order, oldest first, including turns that ended unsuccessfully with
their recorded failure context. Only a turn that is still running, or whose transcript
or log is missing or unreadable, is listed as not shown rather than injected. Shared
inherited history is de-duplicated across the included agent-turn transcripts. When a
session member forks its own session, that member is omitted from both the shown and
not-shown member lists. At least one shown member is required. Use
`#fork:<session>--<suffix>` when only one member should be a parent — this also accepts
a monitor's `--mon`/`--mon-N` suffix, and a monitor's exact durable proc ID is always
the unambiguous choice if its reusable proc name is ever reused. A session container can
also be combined with independent agent, proc/monitor, session, clan, or tribe parents
in one multi-parent fork.

Fork history follows the wait record captured when the fork was bound. A session target
selects the generation by its root artifact identity, so a later session with the same
name cannot replace it. A turn target on a bare session name includes the session
through the pinned turn; later turns appear under **Not shown** with the reason “after
the bound turn.” An exact member target includes that member alone by default. Use
`#fork(<session>, target=turn)` to wait for and include the current turn captured at
launch, or `target=session` on an exact member name to select its whole owning session.
If the session is parked at its gate, a turn target waits for the gate decision; use
`#fork:<session>--plan` to fork the plan immediately. An explicit `%wait(<session>)`
remains session-scoped when combined with a turn-target fork, so the wait can cover the
whole session while the injected history stops at the captured turn.

### Handoff completion

Agent-side handoffs stage their work and return. The command prints `Staged` without
ending the turn; the host activates the monitor, gate, or successor after the turn ends
and finalizers settle.

The staged path covers `sase plan propose`, `sase questions`, `sase pipe`,
`sase monitor start`, agent launch requests (including agent-origin `sase run`),
turn-backed custom and sudo gates, and agent-side workflow HITL reviews. A custom gate
that can auto-execute synchronously keeps executing inline without a staged record.
Host-side commands keep their own creation and return behavior.

After a `Staged` result, the root agent finishes through `/sase_final`: it reads
`sase final context -f json` and submits the required declaration before returning. The
request must be staged before the declaration is submitted. Only one handoff may occupy
a turn; staging after an accepted final declaration is refused. Native helpers return to
their parent instead of declaring or starting a turn-ending handoff.

A staged result acknowledges a saved request, not a running command or an answerable
gate. The agent must not wait for its own staged work. Host completion checks the
request and repository disposition before activating it; a failed or held finalizer
prevents activation. A monitor may already have a reserved ID or ToolRun ID at this
point, but its command has not started. A joined ToolRun remains the existing execution;
staging its monitor does not start a second command.

### Handoff recovery

The `staged_handoff_reconcile` housekeeping job, scheduled hourly by default, recovers
staged handoffs after the process running the originating turn has died and the host has
recorded completion of its finalizers. It reuses any recorded gate, monitor, or
successor; when a successor is recorded but has not started, recovery completes its
delivery. Recovery never reruns the originating provider or finalizers. Live runners,
unknown runner liveness, missing completion evidence, and explicit kills or discarded
stages prevent automatic activation.

This job never retries a handoff recorded as held. Repair the reported cause, then
re-adopt it by hand, which retries its saved request. Hold notifications identify the
originating agent, cause, and retry command. The saved handoff and archived proposal
remain available for recovery. One kind of hold is retried without you: when a sase
update broke the adoption itself,
[auto-restart](../agent-auto-restart.md#a-handoff-that-broke) starts the handoff again
once.

When completion is held, repair the reported finalizer obligation first. Once its
completion evidence is recorded, run `sase agent readopt <origin-agent>` to retry the
handoff from its saved state. Re-adoption rechecks the original turn, workspace owner,
and settlement evidence; it does not rerun the provider or treat a clean working tree as
proof that finalization succeeded. If a session selector contains multiple staged turns,
the command lists their exact member names so one originating turn can be selected. What
it starts inherits the shell's environment, so run it where the agent's provider command
is on `PATH`. A non-interactive SSH command may not have it. The scratch directory of a
turn with a held monitor is kept for a prompt retry, because the monitored command may
live there. The dead-launch cleanup can still remove it a few hours later.

For a held plan or question without a recorded successor, `readopt` can open the saved
request once the original runner has exited. It checks the frozen conversation, the
workspace claim and any existing decision in the original project. It reuses a matching
pending gate. The gate always asks you, even if the original turn allowed automatic
answers. The starter stays failed and the follow-up inherits the conversation. A
canceled bead, an uncertain workspace owner or an existing approval prevents a new gate.

If the gate cannot be recovered, follow the notice. For a settled, undecided archive it
may offer `sase plan approve <archive>` for a tale or `sase bead work <archive>` for an
epic or legend. The latter uses the plan defaults. A pipe with no saved successor
requires manual salvage.

The result reports the destination and any refusal reason or repair action. Add `--json`
for explicit `adopted` and `already_adopted` fields. Exit `0` means adoption succeeded
or was already complete; exit `1` means held, refused, or an unresolved selector. A
failed handoff can leave a [held workspace](workspaces.md#held-workspaces) when work
still needs recovery. Successful re-adoption that transfers the original workspace
settles that hold; a delayed failed-adoption callback does not recreate it. A successor
that launches in a different workspace leaves the original hold unresolved.

In the TUI, a not-adopted handoff reads `NOT ADOPTED ‖` in bold salmon: the held monitor
member shows `staged <time> · never ran` with no ticking clock and sits in the settled
lane, while its session reads FAILED with a `✗ NEEDS ATTENTION` callout naming the
failed turn, the finalizer cause, the held handoff, the members it blocks, and the exact
`sase agent readopt <starter>` command. The held member never counts as started work, so
it never supersedes the failure.

A successfully readopted monitor with no follow-up owed releases session waits. When the
starter's staged monitor was adopted after the failure and the monitor finished
`completed` with exit 0, settled metadata, and no next action, prepared completion, or
follow-up, a wait on the bare session succeeds. The failed starter stays `failed` on
disk, so an exact wait on that turn still reports its own failure.

### Hijack recovery

Hijacking stops a local occupying turn while retaining its numbered workspace,
uncommitted work, Agents-tab row, and recovery evidence. It is available for `RUNNING`,
`STARTING`, and `RETRYING` agent turns launched with hijack support, for a running
monitor that holds the session's numbered workspace, and for `WAITING`/`QUEUED`/booting
turns that hold a numbered workspace. A settled monitor whose follow-up is still pending
latches at the monitor boundary instead of signalling a dead command. Home-mode turns,
named processes, and bulk selections are refused with a code and next action. Gates
awaiting a decision redirect to gate review while executing gates latch; clan containers
redirect (auto-retargeting a single live member); remote rows redirect with a command to
run on the owning host. Monitor stop, settlement, and recovery are documented under
[Hijack a monitor](../automation/monitor-operations.md#hijack-a-monitor).

Finalizing turns (`provider_done`/`finalizing`/`handoff`, or finalizer
`declaring`/`executing`) and staged-but-not-adopted agent handoffs latch instead of
stopping immediately: the hijack is accepted durably, the finalizer settles and commits
land, and the latch applies at the next safe boundary (staged adoption, or
`finished_first` moot when the turn ends with no handoff). A pending latch never stops
the owner or interrupts its finalizer.

`sase agent hijack NAME` waits for the process tree to stop and verifies that it is dead
before reporting `HIJACKED`. The workspace stays held while SASE attempts to capture
repository diffs, snapshots, model details, and recent tool context. Capture failures
can leave snapshots pending even after a successful stop. A refusal exits `2`; a failed
stop or operational error exits `1`; a completed hijack exits `0`; an accepted latch
exits `3` and reports `latched` with its `boundary` hint.

`sase agent hijack -c NAME` cancels a pending latch and exits `0` with a `cancelled`
status. A race that already applied or finished reports that durable state instead of
pretending to cancel. `sase agent hijack -n NAME` forces a pending latch only after its
120-second bound; forcing interrupts the finalizer and recovery carries "effect
uncertain — finalizer interrupted; inspect the snapshot". A latch mooted by clean
completion reports `finished_first` and holds nothing. The suppressed handoff payload is
retained unreadably-by-default, labeled untrusted in the continuation brief, and never
executed during recovery.

`sase agent recover NAME` prints a read-only recovery menu without launching anything.
The menu includes the held workspace, model, elapsed time, captured changes, and action
availability. The [CLI reference](../cli/agent.md#sase-agent-recover) lists exact
options.

| Action         | Result                                                                                                                                          |
| -------------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| Continue       | Launch a successor in the held workspace using the recorded concrete model and effort.                                                          |
| Escalate       | Keep the workspace and select a different model through the configured escalation ladder.                                                       |
| Instruct       | Edit the continuation prompt before continuing; the CLI accepts the full prompt through Continue's prompt-file option. Hidden for monitors.     |
| Re-run command | Start a new monitor for the recorded command in the held workspace. Monitor-only; hidden for agent turns.                                       |
| Restart        | Verify recovery snapshots, release the workspace, and relaunch the stored prompt under the same name in a fresh workspace. Hidden for monitors. |
| Edit           | Use a replacement prompt for Restart; snapshots are verified before workspace release. Hidden for monitors.                                     |
| Dismiss        | Verify recovery snapshots, retire the row, and release the held workspace without launching a successor.                                        |

For a hijacked monitor, Continue and Escalate launch the recorded follow-up with bounded
untrusted command output; they do not rerun the command. See
[Hijack a monitor](../automation/monitor-operations.md#hijack-a-monitor).

Continue and Escalate support a dry-run preview. A supplied continuation prompt is the
complete prompt, not just extra guidance. A concrete model override takes precedence
over its model directive. SASE validates the prompt before claiming recovery; duplicate
or stale submissions cannot launch a second successor. A queued result means recovery
was admitted but may still be waiting for capacity. The ledger remains resolving until
the successor has verified ownership and inherited its context, or reconciliation has
established another outcome.

For Continue, Escalate, and Instruct, recovery waits up to 180 seconds after spawning
the successor for a saved startup acknowledgement confirming workspace ownership and
inherited context. It checks process identity while waiting. If the successor is still
booting at the limit, the result is queued with `detail.code: ack_pending`; the recovery
record stays `resolving` and a second launch is refused. Reconciliation settles the
record after validating the acknowledgement. If a successor exits before acknowledging
and has vacated the workspace, recovery restores the predecessor's reserved workspace
claim before returning the record to `held`. A conflicting claim or unreadable ownership
evidence leaves recovery unresolved with an error.

A concrete recovery target (provider, model, and effort) may use a soft-disabled
provider; hard-disabled or unavailable targets are refused. See
[provider disable policy](../providers/agent-clis.md).

Continue, Escalate, and Instruct preserve the goal, any bead claim, repository
responsibilities, commit-finalizer baseline (the recorded starting repository contents),
and maximum permitted autonomy. Missing inheritance evidence prevents provider
execution. By default, the successor receives the predecessor's transcript. SASE uses a
brief instead when configured, when the transcript is unavailable, or when the
transcript exceeds the continuation budget; the brief includes its path when available.
Model selection and context settings are in [Agent configuration](../config/agents.md).
A successful continuation marks the predecessor `CONTINUED` or `ESCALATED`; session
waits follow the recovery successor. An unresolved hijack needs input and does not count
as successful completion.

Restart, Edit, and Dismiss verify or refresh snapshots against the current contents of
the held workspace's primary repository and recorded opened repositories before release.
A snapshot failure keeps an existing hold in place. The CLI's explicit
discard-without-snapshot option permits release after capture failures and can lose
uncommitted work. Once a hold has expired and its workspace has been released, Continue,
Escalate, Instruct, and Re-run command are unavailable; the menu still offers eligible
release actions. See [Held workspaces](workspaces.md#held-workspaces) for retention and
expiry, and [the recovery panel](../tui/agents-tab-modes.md#hijack-recovery-panel) for
TUI actions.

### Session detail folding

Selecting a real multi-member session root in sase's TUI opens the Main deck with
underlined `SESSION` (cyan, matching the name), with a numbered `SESSION TURNS` roster
in the jump panel in stable chain order: agent turns in chain order, with each monitor
spliced in directly after its starter turn. The original member and each follow-up are
direct jump targets; synthetic planner projections and parallel-family scaffolding are
not. The roster follows the global panel fold keys (`zz`, `zZ`, and the direct level
keys); the root's foldable output variables, workflow variables, SASE context, slow
calls, and errors use the same chords plus `za`/`zA`.

Session summaries have two effective levels. Level 1 shows bounded activity, wait/retry,
context, and compact member metadata; level 2 adds full foldable metadata plus member
workspace, timestamp, and attempt annotations (roster annotations show when the jump
panel is expanded with `.`). Press `zZ` at level 1 to open every fold to level 2, or at
level 2 to close every fold to level 1. Press `z1` or `z2` to select either level
directly. `z3` and `z4` are invalid in a session context and leave both the panel level
and section overrides untouched. A member-specific override inherits from the
`SESSION TURNS` section, which in turn inherits the panel level; any leftover roster
override still applies until a global fold key clears overrides. The numbered roster and
its digit jumps remain present at both effective levels.

The session root's `SLOW TOOL CALLS` section also follows that two-position scale. Level
1 keeps one aligned row per call with a short target digest and a tail explaining that
full commands are hidden. Level 2 retains those rows and adds the wrapped full command
or target, timing and outcome facts, errors, output previews, subagent statistics, and
relative slow-time rank beneath each call.

`AGENT PROMPT` and the consolidated `AGENT REPLY` are always shown in full at both
session levels, without fold glyphs or section overrides. They remain navigation anchors
for `Ctrl+J`/`Ctrl+K`; `za` and `zA` skip them without changing the override registry.
The session's `AGENT MACRO` renders in the sticky header panel above the data deck (a
collapsed preview, or in full after `d`) rather than in the body. Absent macro and
prompt sections are omitted, while reply rows for members that have not responded yet
remain visible with their pending state.

A session root is a sase agent, so its jump panel also carries a `NEIGHBORS` section
listing the sase agent's ancestors, descendants, and hood neighbors; it sits after
`SESSION TURNS` when both exist. The session participates under its bare session name
rather than the root member's `--` name, so a session `fam` lists `fam.helper` as a
descendant and `fam.helper` lists `fam` back as its ancestor. Both rosters draw their
digits from one continuous ladder, so session members are numbered first and neighbors
after, with a single shared number width. Session members already shown under
`SESSION TURNS` are never repeated in `NEIGHBORS`; they are reported as a dim
`… +N also listed under SESSION TURNS` tail. Every neighbor is always listed and
numbered after the session members, whatever the fold level. See
[Sase Agent Neighbors Section](../tui/agents-tab-panels.md#sase-agent-neighbors-section)
for the full behavior, which single agents share through their own three-level scale.

#### Session member detail folding

Selecting a session **turn** row — not the container — also renders a numbered
`SESSION TURNS` roster in the jump panel: every turn of the enclosing session in the
same stable chain order, except the selected turn itself, numbered starting from `0`.
The heading carries a dim ` · <session name>` suffix naming the session. Digit jumps
behave exactly as they do on the container roster — `0`–`9` (or two-key `00`–`99` past
ten turns) reveal the target turn, and a roster that changed since the panel was drawn
cancels the jump with a warning instead of landing somewhere stale.

Unlike the container's two-level session scale, a member panel folds every other section
on the selected member's own three-level agent scale (`z1`–`z3`, `zz`, `za`, `zA`),
while its jump-panel roster follows the global panel fold keys, so no `Fold: N/M` header
line appears. A member row is an agent turn node rather than a sase agent, so its panel
names that with underlined `AGENT TURN` (gold, matching the name), has no `NEIGHBORS`
section, and shows only `SESSION TURNS` for the enclosing session. The container panel
names itself `SESSION`.

#### Per-member model lanes

A session container has no single model: `%m` overrides, provider defaults, and
per-member reasoning effort can differ along the chain, and one shared `Model:` line
would hide that. So when a session projects to two or more concrete members, the
`Model:` field in the session root's detail-panel header expands into one lane per
member instead of a single value:

```text
Model:  --plan    · CLAUDE(opus) @ high ← @large
        --code    · CODEX(gpt-5.1-codex) ← @medium
        --review  · default
```

Each lane's value uses the same `PROVIDER(model) @ <effort> ← @<alias>` rendering as
every other SASE surface — the single-agent panel and `sase agent show` included — so
one reading habit covers all of them. The `← @<alias>` chip appears only when the member
was launched with an `@` model alias, and it is launch-time provenance: completed runs
keep showing the alias that launched them even if that alias is later retargeted or
deleted. Member labels are the `--<suffix>` labels from the `SESSION TURNS` roster,
padded to one aligned value column, and a member with no recorded model renders a dim
`default`. Long values wrap beneath that column rather than pushing the layout wide. At
most 12 lanes are shown; a larger session adds a dim
`… +N more turns (see SESSION TURNS)` tail. The lanes are not part of the two-level fold
scale — they read the same at level 1 and level 2. A session that projects to fewer than
two concrete members, and every ordinary single agent, keeps the original one-line
`Model:` field.

Two bundled macros help assemble common follow-up prompt bodies. They build text only;
`%i` performs the attachment:

```text
%i(@, session=planner) #with_feedback:: Add failure handling before coding.
%i(@, session=planner) #with_q_and_a(qa_file=/tmp/qa_rounds.json):: Continue with the base prompt.
```

The full directive grammar is documented under
[Macro directives](../macros/directive-syntax.md#supported-directives).

### Attaching within a multi-agent prompt

A later segment can attach to a statically named parent from an earlier segment:

```text
%i:foo Plan the change.
---
%i(reviewer, session=foo) Review foo's plan.
```

The attached member waits for the in-batch parent to complete successfully. This lookup
supports earlier static names such as `%i:foo` or `%i(foo)`; template-named and
auto-named parents must already have an artifact before they can be used as attachment
targets.

### Sase Agents, Sessions, and Commit Provenance

A sase agent is either a session or a single agent that does not belong to one. Commit
provenance is anchored on the sase agent, not on the concrete turn that happened to be
running: a commit by `fam--code` is tagged `SASE_AGENT=<username>.<machine>.fam` and
links to `sessions/<username>.<machine>.fam.md` with no member anchor, while a solo
agent's footer is exactly what it has always been. The same projection is used for the
sidecar publication identity and for the agent rows on plan headers and bead pages, so a
session appears once as itself instead of once per member.

The practical consequence is that the **session page is the durable home of a session's
commits**. Members come and go — a member's artifact can be cleaned up long before the
session is done — but the sase agent outlives them, so its commit history is carried on
the session container and rendered on the session page, with member-attributed rows
keeping their role and sase-agent-level rows showing `—`. Commits made before this
change name a concrete member and are still read that way forever; nothing is rewritten.
See
[runtime provenance](../../contribute/commit-workflow-orchestrator.md#cli-inputs-and-internal-payload)
and [browsing page anatomy](hood-sync.md#browsing-page-anatomy).

## Related

- [Agents and workspaces](index.md) — the section hub.

## `sase agent`

`sase agent` provides cross-project visibility into running agents and synchronizes
shared agent history. Subcommands:

<a id="cli-options-48"></a> Moved to [sase agent](agent-sessions.md#sase-agent).

<a id="command-behavior-32"></a> Moved to
[Agent sessions](agent-sessions.md#command-behavior-32).

## Command behavior {#command-behavior-32}

Agent-index paths default to `~/.sase/agent_artifact_index.sqlite` and
`~/.sase/projects`. `sase agent index vacuum` is a dry run unless `-a`/`--apply` is
supplied. It reports freelist pages left by normal SQLite deletes and dismissed-identity
row counts. Apply runs SQLite `VACUUM` to rebuild the index file and reclaim that free
space; it never removes or alters an index row. `-i/--index-path` selects another index
and `-j/--json` emits the machine-readable report.

`sase agent persist-cleanup`, `sase agent persist-directive`, and `sase agent revert`
are durable-operation entrypoints that sase's TUI runs as procs; they read their details
from the `-Q/--request-path` sidecar and are not meant for direct use.

## `sase agent wait`

`sase agent wait NAME ...` resolves each target the same way `%wait` does: clan, then
agent session, then workflow, then exact agent name. A session target waits on the whole
session, including successors that appear after the wait begins.
`-T/--target session|turn` selects that scope: `session` (the default) keeps this
whole-session behavior; `turn` pins each NAME's current turn at invocation through the
shared wait binder and then waits on that single member. JSON output includes the bound
`turn_name`. Clans and workflows reject `turn` with the same core message as
`%wait(..., target=turn)`. `-a/--all` stays session-scoped and cannot be combined with
`-T turn`. `sase agent wait -a` waits for every eligible agent running at command start
and deliberately does not absorb later unrelated launches; when run from inside an agent
it excludes the calling agent's own session so `-a` cannot wait on itself.
`-p/--project` scopes target resolution and the `--all` snapshot to one project.

By default the command stops when a target cannot progress without a human: a pending
question, a submitted plan awaiting review, or a stopped artifact with no completion
marker exits `3`. Use `-w/--wait-blocked` only when you want the gate to keep polling
through those states. `-t/--timeout` exits `4` if unfinished targets remain after the
duration, and `-i/--interval` pins the poll interval instead of using the adaptive
default.

Exit codes are `0` when every target succeeded, `1` when any target finished
unsuccessfully, `2` for command usage or resolution errors, `3` for human-blocked
targets without `-w`, `4` for timeout, and `130`/`143` for `SIGINT`/`SIGTERM`.
Precedence is `1 > 3 > 4` when more than one condition applies.

Progress output goes to stderr. The final settle summary goes to stdout, and `-j/--json`
prints one stdout JSON envelope with no progress noise, so gate JSON and command
substitution both stay predictable.

`sase agent list -j` reports every live runner-slot waiter as `status: "QUEUED"`,
whether it is waiting on the global budget or an authored `%queue(capacity=N)`
weighted-load threshold. Its `queue_weight` reports requested capacity units, and
`runner_slot_queue_position`/`runner_slot_queue_size` rank the same waiters in the
capacity-aware display order used by sase's TUI: eligible waiters first, then parked
waiters by current blocker severity, with priority and request FIFO preserved inside
each group. A waiter parked by an [agent hold](agent-holds.md#sase-agent-hold) also
reports the blocking hold's armer in `held_by` and that hold's expiry in
`hold_expires_at`. Each entry also exports the epic-follow state: `wait_for_epics_of`
(armed follow targets) and `epic_follows` (per-target `launching` / `following` /
`blocked` stages with `epic_ids`, `added_bead_ids`, and blocker details).
`sase agent wait` rows use the same shared phrasing (`↪ waits on <target>'s epic <id>`)
as the TUI lanes.

`sase agent show` uses that same list-view live status for the agent's exact artifact
directory, so a `WAITING` or `QUEUED` row cannot appear as `RUNNING`. The detail panel
prints the current wait targets, queue rank, hold owner, or capacity blocker from the
list projection. After a wait releases, authored `wait_for` metadata is ignored so a
running replacement does not keep printing the old dependency. Identity still comes from
the named-agent lookup; two same-name directories are distinguished by artifact path.
