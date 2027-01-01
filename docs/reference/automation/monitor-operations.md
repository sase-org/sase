---
title: Monitor operations
description: Inspect, stop, hijack, and recover monitors in the SASE TUI.
---

# Monitor operations

This page lists the CLI and TUI controls for inspecting, stopping, and recovering
monitors.

## Inspecting and stopping monitors

```bash
sase monitor list                          # active monitors, newest first
sase monitor list --all --agent acme       # include finished monitors for one agent
sase monitor list --status failed --status timeout

sase monitor show <id>                     # details plus an output tail
sase monitor show <id> --follow            # stream new output until it finishes
sase monitor show <id> --all-lines --output-only
sase monitor show <id> --diagnostics       # selected failed-stage diagnostics
sase monitor show <id> --range 0:65536     # retained raw-output byte range
sase monitor resume <id> [-j] [-k checkpoint.yml] [-m codex/gpt-5]

sase monitor stop [<id>]                   # stop a running monitor; omit id to target
                                            # the calling agent's active monitor
```

`ID` accepts a monitor id (or unique prefix), the monitor turn's agent name, or the
owning sase-agent name. `sase monitor stop` never launches the recorded follow-up agent,
even when `--next` was given. If a follow-up was recorded, settlement marks it
`suppressed`. The monitor's workspace claim is released or retained according to the
dirty-workspace retention rules below.

To stop a monitor and have its agent start again with new instructions, leave a note
with `sase bead note -i` on the agent's bead instead. See
[Interrupting a monitor](../work-units/bead-changes.md#interrupting-a-monitor).

`sase agent kill -n <name>` uses the same stop behavior when the name resolves to a live
monitor member or its owner. `sase monitor stop` remains the clearest explicit form. To
stop the occupying monitor while **keeping** its numbered workspace for recovery, hijack
it instead; see [Hijack a monitor](#hijack-a-monitor).

Every subcommand can emit machine-readable output, but not with the same flag: `start`,
`list`, `resume`, and `stop` take `-j/--json`, while `list` and `show` take
`-f/--format` (`table`/`markdown`/`json` for `list`, `markdown`/`json` for `show`).
`sase monitor show` has **no** `-j` — use `--format json` there. Short options also
differ by subcommand: `-f` is `--completion` on `start` but `--format` on `list` and
`show`, and `-a` is `--agent` on `start` but `--all` on `list`, where `-l` is `--agent`.
See `sase monitor --help` and each subcommand's `--help` for the complete flag
reference, or the [CLI command groups](../cli/index.md).

`--diagnostics` reads the bounded stage diagnostics selected for a failed monitor;
`--range START:END` reads a bounded byte interval from retained raw output. Both default
to at most 65,536 bytes and accept `-b/--max-bytes`. They are snapshot modes, so neither
can be combined with `--follow`; diagnostics and ranges are mutually exclusive, and a
range cannot be combined with `--all-lines`.

`sase monitor resume <id>` reconciles a terminal monitor's frozen result and launches an
eligible requested follow-up without rerunning the monitored command. Repeating a
successful resume returns the same acknowledged successor. Supplying `-k/--checkpoint`
or `-m/--model` creates an immutable manual-recovery branch only when the original
delivery was not already acknowledged. Concurrent receiver adoption is revalidated under
the delivery lock before any undelivered branch is fenced, so an acknowledged delivery
is never overwritten.

A launch receipt records the follow-up agent's name, process ID, and process identity.
While that agent starts or waits for a runner slot, a wait on its session, clan,
workflow, or hood can stay pending. Stranded-work and escalation checks use the same
evidence. The process must be alive and its full identity, including the system boot ID,
must match the receipt. A reused process ID alone is insufficient.

Delivery reconciliation also checks for a live receiver by name. If a dispatching branch
has a recorded launch but the receiver is gone, reconciliation marks the branch
`needs_attention` and names the receiver. It does not start a duplicate.
`sase monitor list` and `show`, and agent stop and dismiss, run this same
terminal-delivery reconciliation. A receiver whose delivery was fenced exits before
invoking its provider, and its error names the fence reason. When settlement recorded a
follow-up as `not-launchable` only because the starter had not settled in time, resume
first repairs that missing parent link. Ineligible monitors — still running, stopped,
lost while the machine stayed up, fire-and-forget, owned by host completion, already
delivered, or with a pending hijack (`hijack_pending`), among others — make `resume`
exit `2` and print the precise eligible resume command to stderr when one exists; with
`-j`, the JSON result carries `code` and `suggested_command` fields. A pending hijack
has no resume command: recover it with `sase agent recover` instead of reviving the
suppressed automatic follow-up. If the starter settled but its continuation capture
failed, the `not-launchable` error names that capture failure and gives the `-k FILE` /
`-m MODEL` resume command.

If the starter capture error says `authored_local_request is too large`, changing the
model does not repair the missing parent. Inspect the retained starter request and
response, plus the monitor result and evidence, then write a concise checkpoint that
states the objective, constraints, findings, unresolved decisions, or remaining work.
Resume that monitor with the checkpoint:

```yaml
objective: Continue the blocked monitor follow-up from its frozen result.
constraints:
  - Preserve the constraints in the retained starter request.
findings:
  - The starter continuation capture exceeded the authored request limit.
remaining_work:
  - Use the retained response and monitor evidence to complete the requested work.
```

```bash
sase monitor resume <id> -k checkpoint.yml
```

The checkpoint is a bounded authored recovery summary; it does not rewrite the immutable
starter capture or rerun the monitor command.

Terminal settlement checks for uncommitted work before releasing the monitor's
workspace. A failed, missing, or degraded follow-up can leave the original checkout
[held for recovery](../agents/workspaces.md#held-workspaces), including when the monitor
command itself succeeded. **Degraded** means workspace ownership could not be
transferred normally: the follow-up may take a fresh claim on the same workspace or use
another checkout. Its prompt states which happened. A follow-up in another checkout does
not take ownership of the original edits. The hold's detail callout lists its cause and
any captured recovery diffs. When resume is eligible it names `sase monitor resume`.
Stopped monitors, and those lost while the machine stayed up, stay inspection-only and
the callout names dismissal instead. A later successful same-workspace resume settles
the retention record; a failed resume leaves it unresolved. Inspect that work before
dismissing the monitor row.

## Hijack a monitor

A running monitor that holds the session's numbered workspace is immediately hijackable.
`,k` on the monitor row, the session container, or `sase agent hijack NAME` resolves to
that occupying member, writes a hijack intent, and stops the command through
`stop_monitor` — the same adapter as `sase monitor stop`, not the LLM process-tree stop.
A command that has already settled while its follow-up is still pending accepts a
durable latch at the monitor boundary instead of signalling a dead process. An already
delivered follow-up is never replayed.

Hijack keeps the numbered workspace claim pinned and writes a `hijacked` done marker
with the command's real `boundary_outcome`. Automatic `--next` delivery, prepared host
completion, and ordinary claim release are suppressed. `sase monitor stop` without a
hijack intent still suppresses the follow-up and follows the dirty-workspace retention
rules; it does not open recovery. `sase monitor resume` refuses a pending hijack with
code `hijack_pending`.

The toast and CLI name the member actually acted on, for example
`⏏ hijacked acme--mon · ws #4 held`. A surviving command stays `stop_blocked` rather
than reporting a false held completion.

### Recovery

`sase agent recover NAME` and `Enter` on the pink `⏏ HIJACKED` row share the monitor
recovery menu. Keep-work actions stay in the held workspace. View and Shell do not
resolve the hijack. Dismiss snapshots before release. Restart, Edit, and Instruct are
hidden for monitors.

| Action         | Result                                                                                                                                                                                                |
| -------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Continue       | Launch the recorded follow-up now, using that follow-up's concrete model. Partial command output is bounded, labeled untrusted, and treated as data. The command is not rerun.                        |
| Escalate       | Launch that same recorded follow-up on the configured higher rung.                                                                                                                                    |
| Re-run command | Start a new monitor for the same recorded command, argv, cwd, limits, and follow-up policy in the held workspace, under a new monitor ID. The interrupted ToolRun's verification proof is not reused. |
| View           | Open diffs or saved snapshots without resolving the hijack.                                                                                                                                           |
| Shell          | Open tmux at the held workspace without resolving the hijack.                                                                                                                                         |
| Dismiss        | Verify the recovery snapshot, retire the row, and release the claim.                                                                                                                                  |

Missing or corrupt follow-up data disables Continue and Escalate with an actionable
reason. It does not hide Re-run, View, Shell, or Dismiss, and it never synthesizes a
follow-up from an absent record. Duplicate clicks, retries, and crashes around launch
create at most one successor. The original monitor's automatic delivery stays suppressed
after explicit recovery.

Continue and Escalate start a follow-up agent using the same acknowledgement and
workspace-ownership checks as
[agent hijack recovery](../agents/agent-sessions.md#hijack-recovery). A queued
`ack_pending` result means the successor is still booting; it does not authorize a
second recovery launch. Re-run command starts a monitor and verifies its command,
working directory, and workspace claim separately.

```bash
sase agent hijack -e acme           # occupant and decision, no stop
sase agent hijack acme              # stop or latch the occupying monitor
sase agent recover acme             # shared recovery menu
sase agent recover -a continue acme
sase agent recover -a escalate acme
sase agent recover -a rerun acme
```

In the TUI, Continue is `c`, Escalate is `u`, Re-run command is `r`, View is `v`, Shell
is `t`, and Dismiss is `d`. Enter from a collapsed session opens the occupying monitor's
recovery panel.

If a proc-backed monitor loses its supervisor, its failure message in
`sase monitor show` and `done.json` includes `last supervisor error: <line>` when the
supervisor log has a readable diagnostic. SASE reads only the last 4 KiB and caps the
final non-empty line at 500 characters. Disk-exhaustion errors include a `disk full`
hint. A missing, empty, or unreadable log leaves the generic loss message. A monitor
that is lost this way does not launch its follow-up.

Log write failures keep draining command output, recording an incomplete log without
changing a known command exit. If settlement runs out of disk space or quota, the
supervisor retries for up to 70 minutes, allowing housekeeping to reclaim space. A
successful retry publishes the original command result.

### Supervisor loss

`sase monitor list`, the TUI Agents tab, and the scheduler check for unfinished monitors
whose supervisors have exited. **Settlement** records the command result, handles the
workspace claim, and applies the follow-up policy. On the same boot, recovery depends on
the saved evidence.

- **Known result.** When a [proc](../glossary.md#proc) enters `settling`, SASE saves the
  command status, reason, exit code, and end time together. Recovery keeps that result
  and applies the original follow-up policy once.
- **Unknown result.** A running monitor tracked by a proc becomes `lost`. If only the
  monitor's own files track it and its supervisor ID is known, it becomes `failed`. SASE
  tries to stop a leftover process group when there is no evidence of command exit.
- **Missing supervisor process ID.** If the monitor's files show a running command but
  no supervisor PID, recovery allows 60 seconds from startup for the PID to appear.
  After that, the monitor becomes `lost` without signalling a process or releasing its
  claim. A reboot ends this startup grace period.
- **Unasked stop signal.** A shutdown or a manual `kill` of the supervisor is not a
  `sase monitor stop`. The supervisor stops the command and exits, but does not record
  the monitor as `stopped`. If the machine stays up, the monitor becomes `lost` after 30
  seconds. A result that was saved before the signal stands.

### After a reboot

| Evidence at restart                                                    | Result                                                                                                                           |
| ---------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------- |
| SASE saved the command outcome before the reboot                       | The recorded outcome stands. Follow-up delivery depends on [how far settlement got](#interrupted-settlement).                    |
| The command was exactly `sleep <duration>` and its deadline has passed | SASE can recover the wait as `completed` with reason `reboot` and run the requested follow-up once.                              |
| SASE recorded a stop request before shutdown                           | The monitor becomes `stopped`. No follow-up starts.                                                                              |
| The command has an unknown outcome and the wait cannot be recovered    | The monitor becomes `lost`. A `monitor` notification reports whether a [follow-up](#a-command-with-an-unknown-result) can start. |

A recoverable sleep uses a single number of seconds or one duration with an `s`, `m`,
`h`, or `d` suffix. For example, `sleep 90` and `sleep 1.5m` qualify. `sleep 1m 30s` and
`sh -c 'sleep 90'` do not. Time spent offline counts toward the original deadline.
Before that deadline, recovery from the monitor's own records waits. If the proc that
ran the command settles first after a reboot, it can mark the monitor `lost` while time
remains.

#### A command with an unknown result

[Reboot recovery](reboot-recovery.md) checks the
[prerequisites](reboot-recovery.md#what-an-agent-needs-first) for each eligible
follow-up. The monitor keeps its workspace while it waits. The new agent receives the
requested next step and any saved output, which may be incomplete. Its prompt explains
that the command may have run in part and asks the agent to check its effects before
repeating it.

Once the monitor records `lost`, `sase monitor resume <id>` can request an eligible
follow-up immediately. It never repeats the command. Manual and automatic recovery share
the same delivery record, so only one can launch that follow-up. If SASE cannot confirm
a launch and blocks the original delivery, the
[restart summary](reboot-recovery.md#the-summary) gives
`sase monitor resume <id> -m MODEL`. This creates a separate recovery branch. The first
agent may already have done work.

| The lost command                                                   | What SASE does                                                       |
| ------------------------------------------------------------------ | -------------------------------------------------------------------- |
| Has an eligible follow-up from `--next`, a profile, or a policy    | Attempts to start the follow-up once the machine is ready            |
| Would have [committed](monitors.md#prepared-host-completion)       | Commits nothing, holds the work, and waits for `sase monitor resume` |
| Has a policy with its own `lost` branch                            | Follows that branch                                                  |
| Has no follow-up                                                   | Reports it. `sase monitor show <id>` displays the record             |
| Belongs to a canceled bead, or was hijacked                        | Skips the follow-up                                                  |
| Was cut off while recovery is off, or by a second restart in a row | Waits for `sase monitor resume`                                      |

### Interrupted settlement

If a proc is still in `settling`, SASE uses the result saved by the proc and applies the
original follow-up policy, even after a reboot. Once the proc no longer owns settlement,
recovery from the monitor's own files keeps the recorded state, exit code, and timeout
and checks how far the follow-up got.

- If a follow-up was launched, it is recorded as `launched` and never spawned again.
- If nothing was dispatched, a recorded continuation can proceed on the same boot. After
  a reboot, recovery from the monitor's files marks an unsent follow-up or pending host
  completion `not-launchable`.
- If a follow-up was dispatched but nothing shows it started, SASE waits until 60
  seconds after the dispatch, then fences the delivery as `needs_attention` and records
  `not-launchable`. A receiver that turns up later exits before calling its provider.

Each of these refusals gives its reason in `followup_error`, with the command that
continues the work: `sase monitor resume <id> -k FILE` or `-m MODEL`. Plain
`sase monitor resume <id>` cannot reopen a fenced delivery. If host completion had
already started, resume is not available, and the error says to check the workspace.

## In sase's TUI

A monitor row renders with an amber `⚙` glyph beside the agent list's bash/python step
glyphs and omits a left-side title — identity is the right-hand `%id`
(`<session>--mon`), not the configured monitor label or command. A live elapsed suffix
shows while running, or an exit-code / timeout badge once terminal. Monitor turns appear
in the session roster and contribute to the session's total runtime (unlike a gate turn,
whose window is a human wait and is excluded from that total), but — like workflow steps
— they are not counted as agents in the
[Statistics tab](../tui/machines-and-tools.md#statistics-tab) or tribe/clan summaries: a
session with one agent and one monitor turn is a one-agent session that ran one command.
A collapsed session or clan container row carries an amber `⚙N` badge for its running
monitors and a grey `⚙N` badge for its finished ones, so both counts are visible without
expanding the subtree; the two badges partition the subtree's monitors exactly, and a
failed, timed-out, or lost monitor counts in the finished (grey) lane along with a clean
completion. The tribe panel title aggregates both lanes across the whole tribe, so a
fully collapsed panel still reports running and completed monitored work.

Selecting a monitor row keeps the ordinary agent header and renders a `MONITOR TURN`
section in place of the usual prompt and reply body. Its headline is the monitor's
`--label` and its status; without a label of its own, the monitor is named by the first
line of its command. The rows below answer, in order:

- **Why**: the recorded `--reason`.
- **Now** while the command runs: the elapsed time and when it gives up, for example
  `Running for 7m53s · gives up after 3h, at 13:14`. The row turns amber once 80% of the
  timeout is used. A finished command shows **Result** instead, for example
  `Failed with exit code 1 after 12m`.
- **Then**: the planned follow-up and its instructions, or what followed once that is
  recorded. An outcome policy can choose a different branch per result, so the row says
  `Next step depends on the result` when the record names no shared instruction.
- **Command**: the shell-highlighted command. It is left out when the headline already
  shows all of it.
- **Id**: the short id and the exact `sase monitor show <short-id> --follow` command.

At fold level 1 the instructions show their first 3 lines and the command its first 4,
then `+N more lines (zz to show)`. Higher levels show both in full and add a dim
**Details** group with everything else the monitor recorded: the status pair and machine
state, working directory, profile, policy, tool run, full id, unused instructions,
follow-up problems, the host-completion status (`Host final`), and the evidence and
continuation locators.

The panel says `Loading details…` until it has read the full record, and
`Details unavailable here` when there is none. A monitor on another machine shows the
facts that machine sends, then `Details are on <machine>`.

Beneath that, an `OUTPUT` block renders the captured stdout/stderr. Because
`live_reply.md` holds a command's raw merged output rather than prose, it is rendered as
a plain ANSI-aware log rather than through the markdown path used for agent replies, and
a monitor whose retained output was capped shows an
`… output truncated (head + tail retained) …` notice above it. A monitor that has not
written anything yet shows `No output yet.`, and a finished one that wrote nothing shows
`No output.`. The log's own `sase: running unwrapped (<reason>)` first line is not
command output, so the panel lists it under Details as `Wrapper`.

When the monitor's session (or its starter) is selected, that same block appears inline
as a `MONITOR` phase in the AGENT REPLY stream, at the starter's position in the session
conversation: an amber `⚙ MONITOR` divider, the command, the recorded detail fields, and
the full captured output. File-hint mode renders the monitor document with `[N]` markers
on the command and log instead of falling back to the empty prompt view.

With a **running** monitor row selected, the Agents tab's kill key (`x` by default)
stops the monitor instead of killing an agent: it opens a `Stop Monitor` confirmation
that defaults to **Keep running**, and confirming runs the same `stop_monitor` path as
`sase monitor stop`, so no follow-up agent launches. `,k` (or **h Hijack instead** in
that confirmation) hijacks the occupying monitor instead: the command still stops
through `stop_monitor`, but the workspace stays held for recovery. On a settled monitor
row, `x` behaves like an ordinary dismiss. See
[Agent Row Glyphs](../tui/agent-row-glyphs.md#agent-row-glyphs-1) and
[Sequential Agent Sessions](../agents/agent-sessions.md#sequential-agent-sessions).

A monitor row is also a fork target, active or settled: `F` opens a prompt prefilled
with `#fork:<id>`, where `<id>` is the monitor's exact durable proc ID (not the reusable
`<session>--mon` proc name), so a later monitor that reuses the same proc name can never
hijack an already-queued fork. The footer and prompt label still show the friendly proc
name. Because a monitor has no chat, retry, edit-chat, and rename are never offered for
it. The injected fork content is the same command execution record described above
(`Command`, `Status`/`State`, timeout/elapsed, and the captured `OUTPUT`), explicitly
labeled as untrusted program output rather than a prior conversation. An implicit
`%wait` on a monitor fork target releases on that monitor's terminal state — completed,
failed, timed out, stopped, or lost — not only on a clean completion.

### Sessions that end on a monitor

A session shows `DONE` when its last turn is a monitor that finished successfully and no
follow-up was recorded, or when the host completed the session, even if it accepted a
failed check. The monitor turn keeps its own stop label, such as `TESTED`.

The session keeps that label in every other case: the monitor failed, timed out, was
stopped or was lost, or its follow-up was launched, could not launch, was suppressed or
was hijacked. Two sessions keep the label even after a success:

- One that ends on an epic or legend launch monitor (`EPIC CREATED`, `LEGEND CREATED`).
- One on another machine, which does not report whether a follow-up is coming.

A monitor's label never decides between dismiss and kill; its state does. A settled
monitor row is dismissed. So is a session that ended on that monitor, whether it reads
`DONE` or still shows the label of a failed, timed-out, lost or stopped monitor. You can
restore a dismissed session from the Archive. A monitor that is still running or
settling, a handoff that was not adopted, and a session whose follow-up is launching are
not treated as finished. The same rule sets the `cleanup (N done)` count, the cleanup
panel's counts and filters, and "dismiss completed".

## Visibility

A stalled monitor handoff — a supervisor that never reported a real outcome, or a
follow-up that never launched — is not something a project owner should have to notice
by its absence. Two independent conditions render distinctly, in the Agents tab and
`sase monitor list`, wherever the plain exit-code/timeout badges above do not already
cover them:

- **A terminal monitor with no recorded exit code.** A `failed` or `lost` monitor whose
  supervisor never reported a real exit code (died on arrival, or belongs to a previous
  boot) renders with a red `⚠` badge in place of the exit-code badge — the command's
  outcome is unknown, not merely non-zero.
- **A dropped or degraded follow-up.** A monitor whose outcome selected `continue` but
  did not launch, or launched degraded, renders with an amber `⚑` flag independent of
  the monitor's own state — a monitor can finish cleanly and still strand its follow-up.

`sase monitor list` marks the same monitor row with the `⚑` flag next to its `STATE`
cell (in both the table and `--format markdown` output) so a stalled handoff is visible
without `--json` plumbing; `sase monitor show <id>` prints a `Follow-up error` line for
a dropped follow-up and a `Follow-up degraded` line for a degraded one, and both
commands' JSON envelopes carry `followup_outcome` (`launched` / `launched-degraded` /
`not-launchable` / `suppressed` / `host-completed`), `followup_error`, and
`followup_degraded_reason`, plus versioned `result`, `evidence`, `continuation`, and
`context_budget` objects for compact clients.

Ordinary continuation delivery is keyed by monitor result and outcome branch. SASE
reserves the successor identity before spawning it, and the intended receiver
acknowledges that reservation before its provider is invoked. Concurrent settlement or
reconciliation therefore discovers the same delivery instead of launching a duplicate
model turn. A dispatch that cannot be proved safe remains visible as not launchable or
needing attention with its saved prompt and delivery record.

Monitors themselves are notification-neutral: a monitor is an execution and handoff
mechanism, not a workflow that files notifications, so neither a completed monitor nor a
dropped `--next` appends a notification row. The badges and flags above, plus
`monitor_followup_outcome` / `monitor_followup_error` in `agent_meta.json` and
`done.json`, are the durable signals — read them with `sase monitor list`,
`sase monitor show <id>`, or the Agents tab. Two related notifications belong to other
features: an agent whose `%wait` targets a monitor that ended without a launchable
follow-up gets a `wait_checks` "never self-resolve" notification, and the approved-epic
launcher below releases the planner's completion notification when its monitor settles.

## Example: approved epic launches

Launching an approved epic (`sase bead work <plan> --yes-to-all …`) is itself a
long-running command, so it normally runs under a monitor rather than a bare detached
proc. Its monitor turn reads `EPIC APPROVED` while running and uses the configured
`EPIC CREATED` label after every terminal state, even failure, timeout, stop, or loss;
check the state and exit details instead of treating that label as success. A successful
launch attempts to back-fill the epic ID; when that metadata lands, the planner row
itself moves to `EPIC CREATED`, and otherwise it remains `EPIC APPROVED`. The launch
acquires an operational workspace lease for the project and runs in that leased
checkout, never in the user's primary checkout; the lease's claim moves to the monitor.
The monitor records an explicit zero queue weight, and no follow-up agent is recorded —
`sase bead work` launches the phase agents itself. If the planner's agent session cannot
be resolved (a very old artifacts layout, a wiped agent), the launch falls back to a
detached proc in the same leased workspace rather than silently dropping the approval.
Other monitor-start errors fail the approval instead of using the proc fallback. The
planner's completion notification is held until the launch monitor settles, folds in the
launch outcome, and is published once even if more than one settlement path observes the
result. AXE's `epic_launch_flush` job flushes a held notification whose launch never
settled after a 90-second grace period, with a resume command. See
[Plan Approval Flow](../work-units/bead-tui.md#plan-approval-flow) for the approval side
of that handoff.

The host-owned epic launcher keeps `sase bead work` as the visible logical command. If
an editable-source update is swapping that checkout when approval arrives, a minimal
pre-import bootstrap prints
`sase: waiting for the source-tree swap to finish before launching`, waits for the
shared lock, and only then starts `sase bead work` against one consistent source tree.
Direct `sase bead work` invocations also wait for a swap and can
[restart once in a fresh process](../integrations/plugins-update.md#launches-across-a-swap).

## Pipe vs. monitor

`sase pipe '<prompt>'` (the `/sase_handoff` skill) continues the run as a new session
member after the calling turn ends. Both commands
[stage a handoff](../agents/agent-sessions.md#handoff-completion) that the host adopts
after `/sase_final`. A monitor runs and waits on an OS command; nothing about the
command's content is an LLM turn. Pipe hands the agent's own unfinished _turn_ to a
fresh successor: no command runs, nothing is captured or timed out, and the successor's
prompt is written by the agent, not derived from a command's outcome.

Concretely:

|                         | Monitor                                      | Pipe                                            |
| ----------------------- | -------------------------------------------- | ----------------------------------------------- |
| What runs               | A supervised OS command                      | Nothing — the successor is an ordinary LLM turn |
| New member's turn       | `--mon` named proc, then a `--<n>` follow-up | One `--<n>` (or `--<name>`) session member      |
| Follow-up prompt source | `--next` text plus a command-run breakdown   | The `PROMPT` argument, verbatim                 |
| Bound                   | One monitor active per agent                 | `max_agent_pipe_chain` config field             |

Use `sase pipe` for a hand-off that does not supervise a command. See the
`/sase_handoff` skill for the command's flags and hazards, and
[Automation migration notes](../upgrading/automation.md#monitor-hand-off-is-sase-pipe)
for the retired `sleep 1` pattern.

<a id="see-also"></a>

## Related

- [Monitors](monitors.md)
- [Rebooting a machine](../../guides/rebooting-a-machine.md)
- [Hijack recovery](../agents/agent-sessions.md#hijack-recovery)
- [Named tools and ToolRuns](tools.md)
- [`sase monitor`](../cli/monitor.md)
- [Agent queued for a runner slot](../runner-slots.md)
- [Automation migration notes](../upgrading/automation.md)
