---
title: Agent auto-restart
description: Recovery service for agents interrupted by a live update, and its limits.
---

# Agent Auto-Restart

The scheduler's `agent_auto_restart` job recovers eligible agents and handoffs
interrupted by a live SASE update.

The job runs by default. Its recovery process (the **healer**) checks for evidence that
the update caused the failure. The recovery action depends on how far the turn got.

| Where the update interrupted work                                              | What SASE can start again                                                                                                                   |
| ------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------- |
| Before the agent received a name                                               | Resubmit the [saved prompt](#rows-without-a-name).                                                                                          |
| After naming but before the model started                                      | Save the failure evidence and [relaunch the prompt](cli/agent.md#sase-agent-restart) under the same name with the current autonomy profile. |
| While the host was starting a finished turn's [handoff](#a-handoff-that-broke) | Start only the saved monitor, gate, or successor. The original turn stays `failed`.                                                         |

Each lineage (the original run and its retries) gets at most one automatic attempt
across all three cases. A `deferred` record can be checked again. A `declined` record
ends automatic recovery for that lineage. The
[troubleshooting messages](#troubleshooting) identify the manual recovery action.

## When a restart happens

The classifier recognizes specific update-skew signatures and checks corroborating
evidence. W1 means the runner's boot code identity differs from the current tree; W2
means an update journal entry falls between boot and failure; W3 is file-level evidence
of a changed symbol or culprit commit; W4 is a successful fresh-interpreter import
probe.

| Failure family                                                           | Evidence and permitted recovery                                                   |
| ------------------------------------------------------------------------ | --------------------------------------------------------------------------------- |
| Torn Python imports or module attributes in SASE-managed code            | Matching signature, W1 or W2, and W4                                              |
| Stale `sase_core_rs` binding or wire schema                              | Matching signature and W4; without a probe, W1 or W2 permits deferral for probing |
| Data-format skew, such as "written by a newer sase version"              | Matching signature and W1 or W2                                                   |
| Unexpected keyword, missing required argument, or wrong positional count | Only a held handoff can retry, with W1 or W2 and W4                               |
| Other signature mismatches and managed-code `NameError`                  | Annotate only                                                                     |

W3 helps explain and group the incident; it does not independently authorize a relaunch.
The healer also runs an import probe before executing a relaunch, including for a
data-format verdict. A successful import checks that current modules load; it does not
run the agent's task or its tests.

The healer also waits for **quiescence**: no update holds the code-swap writer lock and
the tree has been quiet for `quiescence_seconds`. A pass that cannot act yet defers.
Deferral expiry is measured from the lineage's first claim (the earliest ledger
`history[].at`, else `first_claimed_at`, else `claimed_at`): once `max_defer_seconds`
have elapsed since the first claim, the healer declines the lineage and does not loop
forever. A silenced row escalates with "Couldn't restart \<name> automatically"; a row
that was not silenced declines quietly.

For a `defer` verdict with reason `probe_pending`, the healer waits for the code to
settle, runs the import probe, and classifies the failure again. Only `relaunch` repeats
the prompt. A `readopt` verdict retries just the saved handoff.

## Who the healer considers

A failed row is a healer candidate only when at least one of these holds:

1. It has a doorbell.
2. Its `done.json` `recovery.state` is in flight (`pending`, `deferred`, or
   `launching`).
3. Its `failure_facts.skew_suspect` is true.
4. It is a **legacy** row: no `failure_facts` and no `recovery`, it died within
   `max_defer_seconds` of the tick, and its error, traceback, or runner-log tail matches
   the Tier 1–3 prefilter.

Dismissed bundles are never healer candidates; `scan` may still read them. Rows that are
not candidates get no ledger record, no `done.json` write, and no notification.
`write_recovery` and every other `done.json` writer in this feature write only when
`done.json` already exists — they never recreate a wiped or dismissed artifacts
directory.

`sase agent auto-restart run -p` and the scheduler job share this candidate rule.
`--dry-run` (`-n`) is read-only: it claims nothing, writes no ledger or `done.json`, and
does not notify.

## Phases and modes

The runner records its phase as it works. Only failures before the model starts
(`booting`, `waiting`, or `preparing`) qualify for an automatic prompt retry. A pending
question or handoff takes precedence over the recorded phase.

| Where the run stopped                                                          | Mode                   | What happens                                                      |
| ------------------------------------------------------------------------------ | ---------------------- | ----------------------------------------------------------------- |
| Before the model started                                                       | `relaunch`             | SASE retries the saved prompt once, keeping the name if assigned. |
| During or after model work (`provider_running`, `provider_done`, `finalizing`) | `notify_post_provider` | SASE leaves the run for review. Check the workspace for changes.  |
| While starting an eligible [held handoff](#a-handoff-that-broke)               | `readopt`              | SASE retries only the handoff.                                    |
| With a pending question or another handoff that requires a decision            | `ask`                  | Recovery needs your decision.                                     |

For older records without lifecycle markers, SASE checks the traceback first. Frames
from `run_execution_loop`, `invoke_agent`, or a finalizer indicate that model work may
have started. A traceback without those frames counts as `pre_provider`. Without frames,
SASE looks for evidence of a provider call or a runner refresh after a dependency wait.
If it cannot tell whether the model started, the mode is `ask` with reason
`phase_unknown`.

### A handoff that broke

A turn hands off after its model work is done, so repeating its prompt would redo
finished work. When a sase update breaks that last step, the healer adopts the saved
handoff again, as `sase agent readopt NAME` does. The starter keeps its row and its
`failed` outcome, and its recovery reads `readopted`. The monitor, gate, or successor it
handed to carries on.

This needs more proof than a relaunch, for every failure family in the table above:

- The current stage is held, and the hold records this very failure.
- Its saved files are complete. A pipe needs a recorded successor. A plan or question
  without one needs its frozen approval context, the model's response, and proof that
  the original workspace is still safe to use.
- W1 or W2, and W4. The probe also imports the code that adopts a handoff.
- No question is pending, the finalizers have settled, and the starter's process is
  proven dead. A process that is still running defers the attempt.

A canceled bead still starts nothing, and an adoption that you made first is reused
without an announcement. A recovered plan or question always waits for your answer, even
if automatic answers were enabled. SASE reuses an existing pending gate and leaves a
recorded decision alone.

A changed function call qualifies only when the runner saw the checkout move during its
run and the innermost exception is a matching `TypeError` in SASE-managed code. This
error can never relaunch the prompt. The probe checks imports only. If recovery
declines, times out, or fails again, the failure notice tells you how to inspect the
gate or recover the saved work. Submitting the original prompt after `,x` would repeat
the finished work.

### Rows without a name

Rows that died before acquiring a workflow name — a launcher row whose runner died
during bootstrap, so neither `agent_meta.json` nor `done.json` carries a name — are
relaunched by resubmitting the row's `raw_prompt.md` through the normal launch machinery
instead of the name-based restart planner; the prompt's own directives re-create the
intended identity. The resubmission still counts as the lineage's one automatic restart.
A launcher row is declined when `raw_prompt.md` is missing, empty, unparsable,
multi-segment, or requesting forced name reuse.

When the launcher prompt names an explicit agent, the healer hands off only the failed
row's own planned reservation: it releases that reservation with the existing
owner-checked primitive, rechecks ownership and liveness at the mutation boundary, and
re-validates with the real launch-name guard before spawning. A foreign or live owner's
name is never stolen — the pass fails closed instead of launching a duplicate — and an
ownership change, a missing row, or a guard refusal settles the lineage terminally
without a second automatic attempt. The failed row's artifacts and workspace hold
survive; the replacement claims a different workspace slot through the normal allocation
path.

Never restarted: provider errors, rate limits, auth, kills and cancels,
OOM/timeout/disk-full, directive or macro errors, tool and test failures, and any
`ImportError` from workspace-only or third-party code. A managed checkout that also
serves as the agent's workspace (self-hosted editable installs) still counts as managed.
The never-restart markers behind these declines are scanned over the exception text
whenever the row has exception evidence; the runner-log tail only counts for log-only
rows with no exception evidence. Remote rows are also excluded. Anything the restart
planner refuses is also left alone.

Skipped on purpose, every time: killed or dismissed agents, agents mid-`,x`, agents
holding a question or gate, and held handoffs that do not meet the
[conditions above](#a-handoff-that-broke). User intent wins.

## The ledger and the one-restart guarantee

Claims live outside every artifacts directory under `~/.sase/agent_auto_restart/` so a
workspace wipe can never remove them:

- `ledger/<project>__<lineage_root>.json` — one record per lineage, claimed atomically
  before any mutation.
- `doorbell/<project>__<artifacts_timestamp>.json` — dropped by the dying runner;
  deleted once a ledger record owns the failure.
- `episodes/<episode_slug>.report.json` — the live per-episode report, re-rendered on
  every change.
- `state.json` — storm-breaker pause state.

The state machine is `claimed → deferred | declined | launching`, then
`launching → launched | settled_failed` and `launched → settled_ok | settled_failed`. A
replacement that fails again is reported and never retried. When a claimer died
mid-launch, a later pass adopts the replacement it finds or settles the record as failed
(`launch_aborted`) — it never launches twice, because forced name reuse would wipe the
replacement it just started. Ledger-only orphan records whose failed `done.json` is gone
resolve without touching the row: stale `claimed`/`deferred` records decline quietly as
`row_gone` (no `done.json` write, no notification, doorbell deleted), while stale
`launching` records go through the adopt-or-settle path.

A record that starts a handoff again stores that action and the staged ID before it
adopts anything. Its `launched_artifacts_dir` is the monitor, gate, or successor, never
a replacement for the failed row. After an interrupted attempt, a later pass trusts only
the success receipt or work that provably started; otherwise the record settles as
failed. A launched record then settles by what it led to: a monitor that failed, timed
out, or was lost settles as failed even though its own outcome is `monitored`.

Update episodes are grouped by culprit commit (for example `sase@9fd8a08`), so one
update that breaks five agents produces one story, not five.

## CLI

A bare `sase agent auto-restart` delegates to `list`, which shows pending claims, newest
first and grouped by update episode. Use `list -a` to include launched, settled, and
declined records.

| Command                                                                           | Purpose                                                                                                           |
| --------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------- |
| `list [-a/--all] [-j/--json]`                                                     | Pending ledger claims (`claimed`, `deferred`, `launching`); `-a` includes launched, settled, and declined records |
| `resume`                                                                          | Re-arm after the storm breaker trips                                                                              |
| `run (NAME \| -a/--artifacts-dir DIR \| -p/--pending) [-n/--dry-run] [-j/--json]` | Run the healer; `-p` is the scheduler job's target and a manual run still honors the ledger                       |
| `scan [-j/--json] [-l/--limit N] [-s/--since DURATION]`                           | Read-only replay of the classifier over history; never writes the ledger                                          |
| `show TARGET [-j/--json]`                                                         | One card: verdict, witness checklist, state timeline, evidence paths                                              |

```bash
sase agent auto-restart list -a
sase agent auto-restart show my-agent
sase agent auto-restart scan -s 7d -l 50
```

`show` accepts a ledger key, lineage root, agent name, or episode ID. It returns the
most recently updated matching record. The **Verdict** line shows the recovery mode when
one has been recorded.

`scan` defaults to the last seven days and 50 displayed rows. `-l` must be positive and
limits only the human table. The summary and `-j` output cover the entire matching set.
A scan skips the import probe (W4), so `defer` can mean the probe is still needed.

For a non-empty resolved target set, `run -j` returns one JSON envelope and currently
exits `0` even when an individual outcome is `error`. Inspect every `outcomes[].action`
and `reason`. Without `-j`, an `error` outcome exits `1`. An empty target set prints
`No pending failures to heal.` even with `-j`; a disabled healer exits `3` without a
JSON envelope.

## Configuration

```yaml
agent_auto_restart:
  enabled: true # permanent kill switch
  quiescence_seconds: 30 # tree-quiet wait before acting
  max_defer_seconds: 1800 # longest a claim waits for quiescence
  pending_resurface_seconds: 600 # stale pending rows are re-surfaced loudly
  storm_max_per_episode: 12 # storm breaker: launches per episode
  storm_max_per_30m: 20 # storm breaker: launches per 30 minutes
```

Set `enabled: false` to disable automatic recovery. `run` then refuses before claiming
or relaunching anything. While disabled or paused, the scheduler resurfaces pending
failures instead of submitting healer work, so that scheduler path does not spend a
lineage's restart. A manual `run` during a storm pause can still claim or decline a
record; clear the pause with `resume` before requesting recovery.

See the [configuration reference](config/agents-and-runners.md#agentautorestart) for
field types and defaults. `resume` clears a storm pause; it does not turn a disabled
setting back on or reset a lineage's record.

## Notifications

One upserted amber `↻` row per update episode (`sender=agent.auto-restart`,
`action=ViewReport`). The first relaunch creates the row and its single information
toast; every further relaunch in the episode appends one `+1` note without toasting and
refreshes the title and the inline report snapshot in place. Agents restarted under the
same name and handoffs started again are counted separately. The title never contains
"fail" or "error"; exception text appears only in note 2 or later.

The live report (headline, update/culprit/witness facts, per-agent rows with a live
**Now** column, left-alone bullets, why-text, prevention line) is linked from the row. A
settlement tick refreshes both the report file and the episode row's inline snapshot
without moving delivery cursors, so **Now** settles without a re-toast.

A row was **silenced** when its runner dropped a doorbell or wrote
`recovery.state = "pending"` (the failure notification went out `silent=True`). Every
terminal outcome of a silenced row is made visible exactly once, with the escalation
copy below (escalation where the plan specifies one, otherwise `resurface_failure`). A
row that was not silenced already notified the user: a skew-shaped decline records the
ledger and shows only the dim Agents-tab hint (`quiet_declines = quiet`). It does not
get a second `resurface_failure` or escalation. Two exceptions stay loud regardless:
`already_restarted` for a replacement's second failure, and the single storm escalation.

Escalations are loud and land in the Errors bucket: post-provider deaths name the held
workspace, declined relaunches name the reason, re-broken replacements say sase will not
retry, and a tripped storm breaker pauses the feature until
`sase agent auto-restart resume`. The storm row is `sender=agent.auto-restart` at error
severity so it routes to the Errors tab. The pass that trips sends one storm escalation
for the episode; later targets while paused decline quietly as `paused`.

The Agents tab shows an in-flight recovery as amber `↻ RESTARTING` with a dim reason. A
replacement for a named agent keeps its name and shows a `↻` chip. Its details identify
the update and failure signature. The `v` file list includes the saved `error_report.md`
and other evidence files when available.

Dependency waits remain parked while recovery is `pending`, `deferred`, or `launching`.
Name-based waits find the replacement by name; waits pinned to the old artifacts
directory can follow the ledger's replacement mapping after the wipe. They then wait for
the replacement's actual outcome.

## Troubleshooting

- **`auto-restart never ran — is the sase scheduler running?`** The row sat `pending`
  past `pending_resurface_seconds` with no ledger record. Start the scheduler; nothing
  was claimed or spent.
- **"Couldn't restart \<name> automatically — \<reason\>."** The classifier, probe, or
  quiescence gate declined. To retry just this run, clear any marks, select the row,
  press `,x`, then review and submit the prompt.
- **"Couldn't start \<name>'s handoff again automatically — \<reason\>."** The turn is
  finished and its handoff is on hold. Repair the cause and run
  `sase agent readopt <name>`; do not relaunch the row.
- **"This was its automatic restart — not retrying."** The replacement broke again. Its
  one restart is spent; investigate it as a real failure.
- **"Auto-restart paused: N agents broke within one update — this looks like a real bug,
  not an update race."** The storm breaker tripped (N counts the already-launched
  records plus the current target). If the update really is that breaking, run
  `sase agent auto-restart resume` to re-arm.
- **`sase agent auto-restart scan -s 120d`** replays the classifier over history
  read-only. Zero `relaunch` verdicts among non-skew failures means the classifier is
  not over-eager.
- **Evidence.** Every relaunch preserves the error report, traceback, log tail, facts,
  and verdict in the recovery bundle linked from the ledger record (`show TARGET`) and
  the episode notification.

## `sase agent auto-restart`

The scheduler's recovery service classifies update-skew failures. Once per lineage it
can relaunch an eligible agent or start its held handoff again. Use `list` for pending
claims, `list -a` for the full ledger, `show TARGET` for one record's evidence, and
`scan` for read-only historical classification. `run NAME`, `run -a DIR`, or `run -p`
invokes the healer; `resume` clears a storm pause. The configuration switch is
[`agent_auto_restart.enabled`](config/agents-and-runners.md#agentautorestart).

A bare invocation delegates to `list`. `run --dry-run` is read-only, and a successful
`run -j` exit does not guarantee a relaunch. See the [CLI](#cli) for options and output
contracts, and [When a restart happens](#when-a-restart-happens) for probe and deferral
rules.

## Related

- [Reboot recovery](automation/reboot-recovery.md) — a machine restart or power loss.
- [Handoff recovery](agents/agent-sessions.md#handoff-recovery) — manual recovery of a
  saved handoff.
- [Recover an interrupted agent](../guides/recover-interrupted-agent.md) — retry or
  restore a run in the TUI.
