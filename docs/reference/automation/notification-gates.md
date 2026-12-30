---
title: Command-backed interaction gates
description:
  Gate decisions, inputs, actions, and continuation behavior for SASE interactions.
---

# Command-backed interaction gates

A gate records a decision and runs the commands for the selected options.

<a id="command-backed-interaction-gates-1"></a>

## Command-backed interaction gates

Each new gate is written once under `~/.sase/interaction_requests/<kind>/<request-id>/`.
The bundle contains canonical `request.json`, eventual write-once `response.json`,
reviewed previews or attachments, and adapter-owned commands. The request records the
continuation mode, optional gate timeout, typed payload, presentation metadata and icon,
option-query branches, the declared primary branch, options with configurable icons and
feedback modes, AND-group submit metadata, input/result schemas, and hashes for the
request and owned resources. Commands are argv arrays executed without a shell. Every
command resource must start with a `#!` interpreter line (for example `#!/bin/sh`), or
be a native executable; `sase gate create` rejects other content with `invalid_command`.
Commands run with the bundle as their working directory. On Linux a command is exec'd
through its hash-verified descriptor, so `$0` is `/proc/self/fd/N`, and sibling
resources are addressed as `commands/<name>`; `sase gate create` rejects `$0`-relative
lookups such as `dirname "$0"` with `invalid_command`. A gate may also declare
repeatable, non-terminal **actions** the reviewer can run any number of times without
answering the gate; see [Gate actions](#gate-actions) below.

Manual creation succeeds only after the bundle, notification row, and pending-action
registration are durable. A partial failure is compensated, and retries are idempotent
by request ID. Manual and automatic selections use the same hash, input, result, and
write-once response validation. A gate without `gate_timeout_seconds` has no deadline of
its own, even with a `turn` block. A positive timeout runs from creation. Some requests,
including [sudo requests](sudo.md), set a deadline. Remote controls can expire after 24
hours without ending the wait.

An answer or cancellation marks the pending action handled and dismisses its
notification. A replacement gate can take over the row, preserving its read, dismissed,
and snooze state when the old gate is cancelled. Opening the TUI notification modal
repairs any rows left active after their gates settled.

Dismissing a pending task-triage, bead-snooze, or flag-triage notification cancels the
gate with reason `notification_dismissed` on the next `bead_task_triage` pass. The chop
does not recreate the gate for that bead until the gate kind changes or the bead leaves
and re-enters a gateable state, and a dismissal never undismisses a row. Settled bundles
of those kinds older than `bead.task_triage.settled_bundle_retention_days` (default 30
days, by `response.json`/`cancellation.json` mtime) are deleted root-confined under the
bundle creation lock, up to `bead.task_triage.settled_bundle_reap_cap` per pass. Pending
bundles are always kept. Other gate kinds are counted but never cancelled or reaped
here. Reaping triage bundles does not change `agent_stats` aggregates, which only scan
`plan`, `epic_plan`, and `question` bundles.

sase's TUI, Telegram, and mobile derive gate-kind capabilities from the shared adapter
registry and render branches in query order from the same envelope. Registering a new
branch-actionable kind makes it actionable on every surface. Singleton branches are
buttons. AND branches expose one toggle per option and a configurable submit control;
the primary AND branch starts expanded. Top-level branches have fixed one-based digit
selectors in query order; AND members stay unnumbered and use Space to toggle. The TUI
Decision column shows those branches and toggles only — typed fields live in a dedicated
input panel. Enter submits the declared primary branch, Ctrl+S submits the active
branch, and `q` or Escape cancels the modal. A selection that needs typed input — any
declared `inputs` field, a raw `input_schema` with a property the host does not already
collect, or `feedback: required` — opens the panel first; confirming submits, cancelling
returns to the gate with the selection and typed values intact. An option that declares
only `feedback: optional`, or nothing, still answers on Enter or its digit. Press `i` on
the focused option to open the same panel for an optional note. For an AND group, the
panel opens when the group's submit control is activated, not when a member is toggled,
and then shows one section per selected option that declares input. Surfaces submit
`selected_option_ids`, feedback, and each selected option's declared input (see
[Gate inputs](#gate-inputs)), and the shared executor runs the selected commands in
query order.

Custom gates with a preview and sudo reviews show decision controls on the left and
content on the right. The controls column grows with the terminal up to a maximum width.
Custom gates with a preview stack the controls below the content on narrow terminals.
Custom gates without a preview use a compact, scrollable review that resizes with the
terminal and keeps its footer visible.

| Key             | Action                                                                                         |
| --------------- | ---------------------------------------------------------------------------------------------- |
| `j` / `k`       | Focus the next / previous branch control                                                       |
| Space           | Toggle the focused AND member                                                                  |
| Enter           | Submit the declared primary branch; opens the input panel first when the selection needs input |
| Ctrl+S          | Submit the active branch; same panel rule as Enter. Inside the panel, submit from anywhere     |
| `i`             | Open the input panel for the focused option's note or declared fields                          |
| `1`–`9`         | Submit the matching top-level branch                                                           |
| Tab / Shift+Tab | In the input panel, walk the next / previous field (wraps; includes the buttons)               |
| `q` / Escape    | Cancel the review modal. In the panel, Escape leaves INSERT, then closes without submitting    |

Tale plan approval uses `(approve AND commit) OR reject OR feedback`. The approve and
commit options start selected, the group submit is labeled **Tale**, and the two
singleton branches remain **Reject** and **Send Feedback**. Epics and legends use
`approve OR reject OR feedback`.

### Plan Decisions

A tale, epic, or legend plan may declare typed Plan Decisions in `decisions:`
frontmatter. Start with the
[authoring example and CLI review flow](../work-units/plan-format.md#plan-decisions) for
user-facing usage; this section describes the gate protocol. `decision_<id>` fields are
treated as already collected, so they do not appear as extra inputs. Override a default
with `sase gate answer` and `--set decision_<id>=...`.

Gate build freezes them into `payload.decisions` and compiles `decision_<id>` raw
properties onto `approve` and `feedback` for all tiers and `commit` for tales. Toggles
compile to `{"type": "boolean"}`. Choices compile to `{"enum": [keys]}` in author order.
They are never required, and `additionalProperties` stays `false`. Approve and commit
result schemas gain a required `decisions` object with the same fully-resolved value
types.

Normalization runs once at the top of `execute_gate_selection`, before
`accept_gate_decision`, and its output feeds both the receipt and execution paths.
Omitted ids take their effective default, so an omitted value and an explicit default
share one `input_identity`. Disagreeing `decision_*` values across selected options fail
as `decision_conflict` before any receipt or command. An agent memory value of true
fails as `memory_decision_requires_human` unless its effective default is already true
(a verified `asked`, `correction`, or `inherited` row). `claim_not_found` rows stay off
under no-human review and join the unrequested set for coder follow-up.

Submissions carry the displayed `review_revision`. A mismatch fails as `stale_review`
before any side effect; an absent revision stays unchecked so mobile and older clients
keep working. In-gate edits may change prose but never anything under `decisions:`; the
freeze compares the digest of a rebuild against `payload.decisions` and refuses with the
Decisions-panel message.

Approval writes the resolved answers and reviewer provenance into the durable plan.
Feedback carries changed values to the next planner as provisional choices, including an
explicit reminder that provisional memory choices are not authorization.

The typed projections remain deliberately distinct. Their default feedback, generic-form
rendering, and branch-action capabilities are declared by the same adapter entries that
map kinds to notification actions:

| Gate kind            | Notification action | Recommended producer                                                |
| -------------------- | ------------------- | ------------------------------------------------------------------- |
| `plan`               | `PlanApproval`      | `sase plan propose` with an authored `tier: tale`                   |
| `epic_plan`          | `EpicApproval`      | `sase plan propose` with an authored `tier: epic` or `tier: legend` |
| `task_triage`        | `TaskTriage`        | AXE's built-in `bead_task_triage` job                               |
| `bead_snooze`        | `BeadSnooze`        | AXE's built-in `bead_task_triage` job                               |
| `flag_triage`        | `FlagTriage`        | AXE's built-in `bead_task_triage` job                               |
| `bead_stale_cleanup` | `BeadStaleCleanup`  | AXE's built-in `bead_stale_cleanup` job                             |
| `plugins_required`   | `PluginsRequired`   | AXE's built-in `plugins_required` job                               |
| `question`           | `UserQuestion`      | `sase questions`                                                    |
| `launch`             | `LaunchApproval`    | Agent-initiated `sase launch request`                               |
| `hitl`               | `HITL`              | A workflow `HITL` step                                              |
| `sudo`               | `SudoRequest`       | Agent-initiated `sase sudo request` (beta)                          |
| `custom`             | `CustomGate`        | `sase gate create`                                                  |

`SudoRequest` gates use `approve OR deny`. Approval requires a terminal and is accepted
only from `sase sudo answer`, while denial works from any surface; see
[Sudo Requests](sudo.md).

`TaskTriage` uses `launch OR close OR snooze`, with Launch as the primary branch. The
preview shows the title, description, and notes. Only a human can decide.

- **Launch** reuses an active [proc](../glossary.md#proc) for the task or submits
  `sase bead work <bead-id> --yes-to-all` with optional feedback. The response records
  the proc ID. Active [blockers](../work-units/bead-triage.md#dependencies) prevent a
  new submission.
- **Close** cancels the task with the required feedback as its reason.
- **Snooze** requires a wake time. The task becomes `snoozed` and the next
  reconciliation swaps in a `BeadSnooze` gate.
  [Run requests](../work-units/standing-tasks.md#check-or-start-a-run-yourself) omit it.

Inside a running SASE agent, workflow `HITL` now uses the same gate-turn handoff as
questions and plans. Historical HITL bundles remain readable and use their compatibility
response-file path; every neutral bundle is resolved through the same hash-verified
executor in sase's TUI and Telegram.

### Copy items in user questions

Each question may include an optional `copy` array for exact values the user needs to
paste. An item can be a string or an object with `text` and an optional `label`:

```json
{
  "question": "Open Chrome's performance settings, then report what you changed.",
  "copy": [{ "label": "Chrome settings", "text": "chrome://settings/performance" }]
}
```

Items stay in array order. Text is copied byte-for-byte after trailing newlines are
removed. Creation accepts up to 20 unique items of 4 KiB each, with no control
characters except newline and tab. Labels are trimmed, single-line, and at most 48
characters. Invalid values fail with an indexed error before staging. Copy metadata is
omitted from the agent's successor prompt and included in the user's Q&A export. See
[the question copy panel](../tui/notifications-modal.md#user-question-copy-panel) for
TUI actions and [the `/sase_questions` skill](../cli/questions.md#sase-questions) for
schema and examples.

### Copy items in custom gates

A `custom` gate takes the same items in `presentation.copy`:

```json
{ "presentation": { "copy": [{ "label": "Sign-in", "text": "claude auth status" }] } }
```

Errors name positions like `presentation.copy[1].text`. Other kinds reject it. The
notification store and next agent's prompt omit them. See the
[copy panel](../tui/notifications-modal.md#gate-copy-panel) and
[notes layout](../tui/notifications-modal.md#gate-notes). Telegram adds buttons.

### Fast decision acceptance

Gate answers are split into fast decision acceptance and slower command execution.
Before a selected option runs its commands, the shared executor writes a durable,
write-once `decision_receipt.json` under an acceptance lock. The receipt binds the
request hash, selected option IDs, typed input identities, feedback identity, submitting
surface, acceptance time, and execution owner. An identical duplicate selection replays
the accepted decision; a conflicting selection fails before any command runs.
Cancellation is refused while the execution owner is alive. A conflicting answer while
the owner is live fails promptly with `gate_decision_conflict`; it never replaces the
receipt of a running attempt.

`decision_receipt.json` is the local signal for immediate notification dismissal and
targeted sase's TUI refresh. `response.json` remains the terminal execution record
written only after the command set and archive work have completed.

#### Approved versus committed status

The decision status and the execution status are separate:

- `TALE APPROVED` and `EPIC APPROVED` (and the reject and feedback labels) derive from
  the acceptance receipt on every load path. They mean the human decision is durable,
  not that anything has finished, and they never free a worker's resources.
- `PLAN COMMITTED` and other execution-dependent labels appear only after the archive
  succeeds. If the archive fails, the label is rolled back.
- A durably recorded failure outcome shows as a distinct failed status that the approved
  label cannot hide.
- `response.json`, the turn's terminal state, and the refresh pulse are published before
  post-terminal epic launch preparation, so sase's TUI does not wait on the follow-up
  launch.

#### Failure outcomes and recovery

Every failure after acceptance (an option command, terminal preparation or archive, a
side effect after `response.json`, or a `GateError` raised after acceptance) writes one
redacted `attempt_failed` journal event. It carries the attempt id, the failed stage
(`command`, `terminal_prepare`, `side_effects`, or `follow_up`), an error code and
message, and a timestamp, never raw input values, and it references the existing
`errors/*.json` record. `attempt_completed` is journaled only after terminal preparation
succeeds.

A failure publishes one deduped `GateExecutionFailed` notification per gate and attempt.
Failures in the `command` and `terminal_prepare` stages offer resume, restart, and
cancel; later stages offer resume only. A later successful attempt dismisses it.
`poll_gate` and waiting requesters receive the failure result instead of a pending or
`already_answered` state. The recovery actions work in sase's TUI even after the
original review notification was dismissed, and `partial_attempt` plan gates reuse the
gate retry modal.

- `resume` skips completed option commands and retries unfinished work, including a
  [blocked task launch](../work-units/bead-triage.md#standalone-task-workflow).
- `restart` re-runs the selected commands.
- `cancel` settles the gate without a follow-up.

In sase's TUI, pressing `Enter` on a `GateExecutionFailed` row in the notification panel
opens a `Gate execution failed: <stage>` dialog listing the completed and failed
options:

| Key         | Action                                                                    |
| ----------- | ------------------------------------------------------------------------- |
| `r`         | Resume after the failed step                                              |
| `R`         | Run the whole branch again (`command` and `terminal_prepare` stages only) |
| `c`         | Cancel the gate (`command` and `terminal_prepare` stages only)            |
| `e`         | Open the error report in `$EDITOR`                                        |
| `Esc` / `q` | Close without acting                                                      |

`r` and `R` need the selected option IDs from the failure bundle; when those cannot be
recovered, `R` is hidden. When no recovery action applies (no bundle, or a post-response
stage without recoverable options), `Enter` opens the error report directly.

A recorded failed outcome, or an execution owner that is provably dead, makes the
receipt supersedable, so a different answer or a cancel is accepted.

#### Old in-flight bundles

Bundles accepted before receipts existed have no `decision_receipt.json`. They keep
working: labels come from `agent_meta.json` and `response.json` as before, and they
finish through the historical `response.json` path.

Accepted unfinished decisions are protected from cleanup: `sase gate cancel` leaves them
unchanged, `gate_turn_reclaim` will not mark them lost or timed out, and
`sase gate show` displays an **Acceptance** block. A receipt whose attempt failed
partway, or whose owner died, is superseded by the next submission instead of blocking
it. sase's TUI submits gate decisions, including plan and epic approvals, as a tracked
`sase gate answer` proc, so an accepted decision keeps running after the modal closes.
Stop accepted execution with `sase agent kill -n <session>--gate`.

In-flight gates from earlier layouts still finish through `response.json`. Telegram
receiver adoption requires no config edit beyond enablement: the plugin declares a
`telegram_receiver` service proc that ships disabled, so enable it in the owning
machine's overlay and the sase service keeps it running. `--once` remains the diagnostic
direct poll path, and disabled or credential-less receivers self-terminate. Control it
with `sase service proc stop|restart|disable telegram_receiver`. A TUI update restarts
the service host and therefore the receiver; a CLI `sase update` restarts only the
scheduler, so restart the receiver manually after a package upgrade to load the current
code. See
[Automation migration notes](../upgrading/automation.md#neutral-gate-bundles-and-per-option-input).

Live Telegram callback acknowledgement, message delivery, and keyboard edits remain
bounded by Bot API round-trip time and rate limits; terminal keyboard cleanup is retried
from the on-disk tombstone when a remote edit fails.

### Gate turns and continuation

Agent-side plan, question, launch, sudo, custom turn-backed gate, and workflow HITL
requests that await a human are saved before publication. The gate becomes answerable
only after the requesting turn's host finalizers settle. A command that reports `Staged`
returns control to the root agent, which must finish through `/sase_final`; it must not
wait for a decision on its own staged request. Gates eligible for synchronous
auto-execution continue inline without staging. See
[Handoff completion](../agents/agent-sessions.md#handoff-completion).

A gate turn is a named, non-LLM member of an agent session, normally `--gate` or
`--gate-N`. It makes a user decision durable without keeping the asking provider process
or a runner slot alive. The turn can retain the session's workspace claim while pending,
records approved command output in `gate.log`, and settles only after the selected
commands finish. Its lifecycle is pending, settling, answered, completed, failed,
timeout, stopped, or lost. Answered commands start right away even when every runner
slot is busy. A free slot is claimed so a follow-up agent can inherit it, but a full
queue never delays the decision itself.

An accepted-but-failed gate turn is a non-terminal gate whose accepted option command
failed before publishing a response, when the gate declares no `branches.failed` (see
branch policy below). The durable `attempt_failed` journal event is the source of truth;
`agent_meta.json` mirrors a `gate_execution_failure` object (stage, code, message, error
report path, acceptance and attempt ids, and the resume / restart / cancel commands) and
clears the live settler pid so the row no longer reads as running.

Every surface projects that object through `gate_turn_runtime_json`
(`execution_failure`, combined `needs_attention`, `recovery_commands`) without reopening
the bundle; `followup_needs_attention` is unchanged. The member shows the `✗` failure
glyph and `GATE_STATUS_FAILURE_STYLE`, appends `✗` to the pending status, and stays in
the awaiting-human bucket (`Stopped`, same as `pending`). `sase gate list`,
`sase gate show`, and the ACE GATE section all render the failure plus recovery
commands; `Enter` on the failed row reuses the `GateExecutionFailed` dialog, so recovery
does not depend on the dismissed notification. A later `--resume` success, supersede,
cancellation, successful side effects, or terminal settlement clears the object.

Agents waiting for the [agent session](../glossary.md#sase-agent-session) to finish stay
pending while the gate's follow-up agent is being launched. Accepting the decision does
not complete the session: waits follow the successor once it is recorded. A failed
launch retains its recovery information instead of appearing as a running successor.

When a gate still owns a workspace at terminal settlement, uncommitted session work can
keep that workspace [held for recovery](../agents/workspaces.md#held-workspaces). A
claim is released when all relevant repositories are clean or contain only unchanged
pre-existing edits. A gate configured to release its workspace at creation does not
reacquire it during settlement, and settlement leaves a successor's claim untouched.

The hourly `gate_turn_reclaim` job settles turns for answered or cancelled gates. If an
unanswered gate has passed its deadline, the job cancels it and marks the turn
`timeout`. If the [grace period](../config/agents-and-runners.md#gate) has also passed
(one hour by default), the turn is `lost` instead. A missing or unreadable gate bundle
can also leave the turn `lost` without a deadline. The job defers that check while the
creator holds the session lock, including during inline `%auto` execution.

Reclaim settles a failed gate that declares `branches.failed`, including one whose
answering process died before settling or whose owner it records as lost. Otherwise it
backfills `gate_execution_failure` for an `accepted_failed` or `accepted_owner_lost`
gate whose meta lacks it. Backfill and resurface serialize under the lane lock with a
fresh re-read, so a stale pass never overwrites a resumed owner, restores a resolved
notification, or replaces a newer failure. A dismissed `GateExecutionFailed` row
resurfaces at most once per acceptance when request kind, gate ID, and acceptance match,
the failure is still current, and the row is still dismissed. The hour is measured from
dismissal (`dismissed_at` on every dismiss path, cleared on undismiss), never from
failure time. Rows dismissed before tracking wait a full hour from the first observation
recorded in member meta. Identical retries of a resurfaced acceptance never earn a
second allowance: history is stored apart from the transient failure object so recovery
does not reset it, and a new acceptance starts a new one. Only a changed undismiss write
proves restoration. Both human `list` formats show the same failure summary and
resume/restart/cancel commands as `show`.

Immediate agent-side gate creation writes a per-process intent marker before slow setup.
A clean creation error or the normal runner handoff clears it. If the provider turn ends
while a marker remains, the host waits up to 60 seconds for a still-running creator to
hand off. Otherwise it writes `gate_intent_lost.json` to the agent's artifacts and fails
the run with a `gate intent lost:` error naming the gate kind and request ID and
pointing at `sase gate list --all` (`sase sudo list --all` for a sudo gate). That failed
run is never retried.

If the agent's latest accepted final declaration was accepted strictly after the intent
was written, the host honors the declaration instead of failing. It writes the same
evidence with `superseded_by_final_submission: true` and the submission digest, discards
the intent, settles the gate's turn `lost` (withdrawing its notification and pending
action), posts a warning naming the request, and runs finalizers so the turn ends
`DONE`. An intent written after the declaration, or with no accepted declaration, still
fails the run.

The built-in front doors choose statuses and continuation policy for their domain:

- `/sase_questions` creates `QUESTION` / `ANSWERED`; an answer launches the next session
  member with the accumulated Q&A.
- `/sase_plan` creates a `TALE`, `EPIC`, or `PLAN` turn. Feedback launches a replanner,
  while approval follows the selected tale/epic/commit policy.
- Agent-side workflow HITL creates `HITL`; accept, edit, feedback, and rerun branches
  may launch a continuation, while rejection or an unconfigured terminal branch stops.
- Agent-side `sase launch request` creates `LAUNCH` and defaults to resuming the
  requester after approve, reject, timeout, or failure. The successor receives the gate
  outcome, feedback, typed dispatch result, requester identity, session/workspace
  context, and checkpoint. A stopped gate remains terminal; an explicit
  `terminal_handoff` mode suppresses requester continuation on every branch.
- Agent-side `sase sudo request` creates `SUDO`. Approval settles it as `SUDOED` and
  launches the request's `next.prompt` successor with the runner ledger; denial settles
  it as `DENIED` without a follow-up. See [Sudo Requests](sudo.md).

For a custom handoff, pass `--turn` to `sase gate create`. `--next` supplies the default
answered-branch prompt; `--next-fork session|turn|none`, `--next-model`, and repeatable
`--next-output none|results|tail|file` control its context, model, and output channels.
Retired shell spellings still work (`--shell`, `--shell-status`, `--shell-stop-status`,
the `--next-fork` value `shell`; spec `"shell"`, a `"fork"` key of `"shell"`,
`"continuation_mode": "gate_shell"`; `--shell` on `sase proc list|run`, replaced by
`--name`). Use turn spellings for gates. Stored records still read. Supplying both names
for the same option is an error. See
[feature_flags](../config/feature-flags.md#featureflags).

For an `inherit` gate turn, omitting the final declaration carries dirty repositories
into the gate uncommitted. The staged descriptor and final-context output name them.
Submit an explicit `commit` declaration through `/sase_final` when an option command or
the successor needs committed source; otherwise that command fails.

Branch policy in the specification may override or suppress that default. A turn block
without an explicit `continuation_mode` records the derived `gate_turn` mode; pairing a
turn block with an explicit `"none"` is rejected, because `"none"` would discard the
turn and leave the gate without a row in `sase gate list`. Selected option IDs joined
with `+` in query order form the answered branch key. Timeout, stopped, failed, and lost
branches never inherit the answered default: they launch only when explicitly
configured. A lost turn takes the `failed` branch.

An accepted decision whose execution fails before publishing a response (a nonzero exit,
invalid output, or failed terminal preparation) also takes a declared `branches.failed`.
The turn settles `failed` and launches that follow-up exactly once, from the answering
surface or else the next reclaim pass. Its outcome line names the failure code and error
report. The answering surface still reports the failure, and the bundle keeps its one
failure record and `GateExecutionFailed` notification, with resume, restart, and cancel
still available. A declared `branches.timeout` launches when reclaim times the gate out.

Answering a turn-backed gate runs its commands in a supervised detached proc by default,
so they survive the client that submitted the decision; `sase gate answer --no-detach`
opts into inline execution. ACE also submits neutral question-modal answers as durable
gate-answer procs, so question settlement and follow-up launch survive an ACE restart.
Use `sase gate list` for pending turns, `sase gate list --all` for their history,
`sase gate show <turn>` for the resolved branches and follow-up disposition, and
`sase gate cancel <turn>` to settle a pending turn without a follow-up. Approval history
keeps its decision label (`TALE APPROVED` and similar); that label does not imply the
coder is running. A failed or interrupted handoff is shown as needing attention with the
`sase gate answer --kind <kind> --id <id> --option ... --resume` recovery command. An
eligible interrupted launch is given a 120-second indexing window, then the hourly
`gate_turn_reclaim` job submits one supervised resume attempt. If that attempt was
already submitted or submission fails, reclaim sends one notification with the resume
command. An agent that creates a gate turn must end its turn rather than call
`sase gate wait`; direct waiting remains available to non-agent scripts.

Killing any other row never signals a gate's decision run, its option commands, or a
follow-up still parented to it. Only `sase agent kill -n <session>--gate` stops a
running decision.

### Gate inputs

An option's command reads its input as **stdin JSON**, never as command arguments —
templating reviewer-supplied values into `argv` would break the hashed-command trust
model, so there is no "extra args" escape hatch. An option declares what it needs under
`inputs`, a closed, declarative vocabulary that compiles into the option's
`input_schema` at creation time. `input_schema` stays the single enforcement layer: the
executor validates the submitted value against the compiled schema, so a reader that
knows nothing about `inputs` still enforces correctly.

```json
{
  "id": "restart",
  "label": "Restart service",
  "command": { "argv": ["commands/restart"] },
  "feedback": "optional",
  "inputs": [
    {
      "id": "target_env",
      "label": "Environment",
      "type": "enum",
      "required": true,
      "choices": ["staging", "production"]
    },
    { "id": "delay_seconds", "label": "Delay (seconds)", "type": "int", "default": 0 },
    { "id": "api_token", "label": "API token", "type": "line", "secret": true }
  ]
}
```

Each field has an `id` (the JSON property name, `^[a-z][a-z0-9_]*$`), a `label`, and a
`type`:

| `type`  | Compiles to                                 |
| ------- | ------------------------------------------- |
| `word`  | Non-empty string with no whitespace         |
| `line`  | String with no newlines                     |
| `text`  | Any string                                  |
| `path`  | Non-empty single-line string                |
| `agent` | Same as `word`                              |
| `int`   | Integer                                     |
| `bool`  | Boolean                                     |
| `float` | Number                                      |
| `enum`  | One of a declared, non-empty `choices` list |

`repeatable: true` wraps the compiled fragment in a JSON array. `choices` accepts either
plain strings or `{value, label}` objects and is required (and only valid) for `enum`.
`default`, `placeholder`, and `help` are optional; a declared `default` is validated
against the field's own compiled fragment, so a default no client could submit is a
creation error rather than a gate that fails on first answer. `secret: true` reaches the
command's stdin unredacted but is written to `response.json` and the execution journal
as `{"$redacted": true}` — masked display alone would not be enough, since the response
file is durable audit data. That covers every place those two files hold the value:
`option_inputs`, the shared `input` beside it, and the stored command result. A command
is free to echo its stdin back, so any result string that merely _contains_ a submitted
secret is replaced whole rather than spliced. Only non-empty string secrets are matched,
because a secret boolean or small integer carries no entropy and matching on it would
redact unrelated output. The journal's `result_digest` is taken from the raw result and
still identifies exactly what the command returned.

`inputs` and a raw `input_schema` are mutually exclusive per option: declaring both is a
creation error unless the raw schema exactly equals what `inputs` would compile to. An
option declaring neither means "this command takes no input", which compiles to the
honest `{"type": "object", "additionalProperties": false}` schema; an author who
genuinely wants the permissive schema writes `"input_schema": {}` explicitly. A declared
`format` keyword is annotation-only — the executor validates with no `FormatChecker` —
so it is documentation, never a constraint. Every stored schema is pinned to the Draft
2020-12 dialect.

At creation, every option's effective schema is checked for **answerability**: SASE
builds the richest value a client could actually submit and checks that the schema can
accept it. For an option declaring `inputs`, that value is `{}` plus every declared
field's default plus `feedback` when the option's feedback mode allows it, validated
against the compiled schema. For an option declaring a raw `input_schema` and no
`inputs`, the reviewer types the value into a raw-schema editor — sase's TUI input panel
(one YAML editor under that option's section), `sase gate answer --option-input`, or the
mobile bridge's `option_inputs` — so every property declared under `properties` is
producible and the schema's own constraints on those properties (patterns, bounds,
types) are the reviewer's to satisfy. What still fails closed is a `required` name that
nothing renders a control for: a name absent from `properties`, or `feedback` on an
option whose feedback mode is `disabled`. An option that could never be answered by any
surface fails `sase gate create` with `unanswerable_option`, naming the offending
required property, instead of being accepted and dying silently on first submission.
Every input value is also bounded, both at creation and at submission: canonical JSON at
most 64 KiB, nesting depth at most 16, at most 128 properties in one object, and at most
512 items in one array.

sase's TUI collects typed values in that input panel. Each selected option that declares
`inputs` or a raw schema gets its own section, headed by that option's icon and label.
When two selected AND options declare the same field id compatibly, the field is
collected once — it renders in the first declaring option's section, annotated
`also sent to` the other option's label — and `option_inputs` still carries the value
under every option that declared the id. An incompatible duplicate blocks submit and the
panel shows the conflict. Confirming the panel always submits; cancelling never does,
and the next open of the same selection restores the draft. Every freeform box in the
panel is a vim editor (insert and normal modes). Tab and Shift+Tab walk the fields;
Ctrl+S submits; a `path` field also accepts Ctrl+T to cycle filesystem completions. The
reviewer note editor also offers next-word autosuggest from typed prompt history:
`Ctrl+T` takes one word, `Ctrl+L` takes all, and a mid-sentence guess appears as a
border peek rather than inline ghost text.

**Feedback is one rule everywhere.** The reviewer's free-text note is injected as
`input.feedback` for a selected option **iff that option's effective `input_schema`
declares a `feedback` property** — an option with no `feedback` property is left alone,
and an option with an ordinary `feedback` field declared under its own `inputs` is
respected as-is. The same rule runs inside the shared executor for every caller — sase's
TUI, mobile, Telegram, and `sase gate answer` alike — so a gate answers identically
regardless of where it was tapped.

**Submission is per option.** A surface submits `option_inputs`, a mapping of selected
option id to that option's own JSON value; a two-member AND branch can hand each member
a different value without either schema having to tolerate the other's fields. The
shared-value contract (`input_data`, one JSON value applied to every selected option)
still works for bundles that predate per-option submission; the two are mutually
exclusive, and supplying both is a creation-time `conflicting_input` error.
`response.json` always records `option_inputs` (every entry is the same value under the
shared path) alongside the existing `input` field, so nothing that reads `input` today
breaks.

### Gate actions

A gate action is a control the reviewer may run **as many times as they need** and that
**never answers the gate** — it exists so a reviewer can iterate toward a decision (edit
the plan until it validates, read a diff, run a dry run) instead of being forced to
answer or cancel immediately. Actions are declared in the request's `operations` array
(the field name that predates this mechanism, kept for wire compatibility) and rendered
in an **Actions** section, kept visually distinct from and above **Decision**; the
section is omitted entirely when a gate declares no actions.

Two kinds are declared:

- **`edit_file`** opens an editable resource in `$EDITOR`. `edit_target: "resource"`
  (the default) edits the bundle's own copy, exactly as before. `edit_target: "origin"`
  instead opens the durable file the resource was copied from — for example, a plan or
  epic gate's `edit_plan` action opens the file under `~/.sase/plans/` that
  `sase plan propose` wrote, not the bundle's snapshot of it. The edit is copied into
  the bundle and accepted only when the kind adapter validates it (for plan and epic
  gates, only when `sase plan validate` passes); on rejection the bundle keeps its last
  accepted revision and the reviewer's draft stays in the origin file rather than being
  discarded, so reopening the editor resumes their work. **While an origin file holds an
  edit the gate never accepted, every submit control is disabled — including reject —**
  and the surface shows a banner naming the file; discarding the draft (a separate,
  confirmed action) restores the origin from the last accepted revision.
- **`run_command`** runs an owned bundle command and shows the reviewer its output. Its
  stdout must be one JSON value validated against the action's own `result_schema`; the
  surface reads a small closed display record out of it — `summary` (a one-line toast),
  `body` (rendered per the declared `display`: `markdown`, `text`, `json`, or `none`),
  and `refresh` (whether the surface should reload and re-verify the bundle before
  re-rendering) — and everything else stays in the result and the execution journal.
  `targets` lists the editable resources the command is allowed to rewrite; after the
  command exits every resource is re-hashed, and a change to any resource **not** listed
  in `targets` is a `hash_mismatch` failure. This is what stops a display command from
  quietly rewriting the very command the reviewer is about to approve.

An action never writes `response.json` and refuses to run once the gate already has a
response or a cancellation. Every run — successful or failed — appends to the bundle's
execution journal (`journal.jsonl`), which is also what `sase gate wait --json` reports
under `operations`: the audit trail of what a reviewer ran before deciding.

An action may declare a single-character `key` (for example `key: "e"` on the plan and
epic `edit_plan` action). Creation rejects a key already reserved by the static gate
modal bindings (`q`, `d`, `g`, `G`, and the digit branch selectors `1`-`9`) or reused by
another action on the same gate. A collision with the reviewer's own configured gate
modal keymaps cannot be known at creation time; sase's TUI resolves it at render time by
reassigning from a deterministic fallback pool and displaying whichever key it actually
bound.

<a id="debugging-a-gate"></a> Moved to [Gate Debug](gate-debug.md#debugging-a-gate).

### Compatibility window

Readers resolve the neutral bundle first and then fall back to in-flight plan, question,
launch, or HITL request directories. New producers do not dual-write the old trees.
Unanswered schema-v2 neutral bundles also remain hash-verifiable and answerable. Readers
project their historical first branch as the primary action in memory; new gate creation
requires schema v3 and an explicit `primary_branch`. See
[Automation migration notes](../upgrading/automation.md#neutral-gate-bundles-and-per-option-input).

Question summaries use the same resolver, so sase's TUI can render both layouts. Gate
command execution from sase's TUI is scheduled as tracked background work rather than
running on Textual's event loop.

## Related

- [Notifications](notifications.md)
- [Notification types](notification-types.md)
- [Gate Debug](gate-debug.md)
- [Automation migration notes](../upgrading/automation.md)

## `sase gate`

Create, inspect, answer, and manage durable command-backed gates and their optional
gate-turn session members.

<a id="cli-options-41"></a> Moved to [sase gate](#sase-gate).

<a id="command-behavior-26"></a> Moved to
[Command-backed interaction gates](#command-behavior-26).

## Command behavior {#command-behavior-26}

Gate creation accepts one option `query`, a required complete `primary_branch`, an
`options` list with configurable labels, icons, default selections, and feedback modes,
plus optional `groups` metadata for AND-branch submit controls. It returns a stable JSON
descriptor with the request identity, owned paths, continuation/auto state, and hashes.
`sase gate wait -j` emits `status`, `selected_option_ids`, `feedback`, and
`response_path`; failed execution also emits `failure` and `failure_recovery` with the
error report path and exact safe recovery commands. While the gate awaits a decision,
the earlier of its deadline and the caller's `--timeout` cancels the gate **for all
reviewers**. An accepted decision can finish after that deadline. The command exits 0
for `answered`, 3 for `cancelled`, 4 for `timeout`, or 5 for `failed`.

`--turn`, `--next`, `--next-fork`, `--next-model`, and `--next-output` are documented
under [Gate turns and continuation](#gate-turns-and-continuation). Use `sase gate wait`
from non-agent automation; an agent that created a turn-backed gate must hand off rather
than hold a provider process open. `-p/--panel` places the gate's notification in a
named notification-panel tab and requires `-P/--panel-icon`. For `sase gate answer`,
per-option input (`-s/--set`, `-O/--option-input`) and the legacy shared `-I/--input`
value are mutually exclusive; a gate turn answers through a supervised background proc
unless `-D/--no-detach` is given.
