---
title: Agents tab search and modes
description: Search, leader, bang, and copy modes on the Agents tab.
---

# Agents tab search and modes

This page covers Agents tab search, the leader, bang, and copy key modes, and the
machine and repository context rows.

## Machines

When at least one remote machine is enrolled, the Agents tab shows local and remote rows
in one list. Remote agent, session, and clan nodes carry a short host-alias chip such as
`apollo` or `mac`; local rows never carry a `here` chip, including under a by-machine
group header. A fleet header row appears above the list only when there is something to
act on. A fleet configuration or follow-store error is shown on its own; otherwise the
row joins machine diagnostics and machine feed errors with `·`. Diagnostics naming one
or two machines read `apollo unknown` (or `apollo, mac unknown`); anything else reads as
a diagnostic count such as `3 machine issues`. One machine feed error reads
`<alias>: feed <status>: <detail>`, with `(cached 5m ago)` when a cache backs it; two or
more read `2 machines with feed errors`. Otherwise the row stays hidden. An entirely
local setup keeps the compact local view and exposes the machine connection route.

Remote rows use the same visible operations where the owner advertises support: machine
status, retry, bounded remote content, pending question/gate handling, stop, and fork.
The normal `x` stop and `F` fork actions work on capable remote rows; actions that
require local files, tmux, or local Patch state stay unavailable. Remote mutations are
durable requests, optimistically annotate the row while in flight, and refresh the
Agents list after they settle. Setup and recovery commands are covered by the
[Remote Dispatch Runbook](../integrations/remote-dispatch.md).

Remote agents are grouped into the same session and clan nodes as local ones, with the
same queue badges (`cN`, `wN`) and the same session and clan status rules. A remote row
stays free of connection chrome while its machine's feed is online and fresh; anything
else is shown on the row. A stale feed reads like `stale · cached 5h ago`, and an
invalid feed reads `feed invalid`, is named in the Agents header, and adds a **Feed
error** line to the detail panel, so cached data never looks silently healthy. A remote
row the owner reports as `WAS RUNNING` shows how long ago it was `last seen`.

## Opened Repository Context

Configured `linked_repos` are recorded in agent metadata at launch time, while linked
and external repos opened during a run are recorded in opened-repository markers. For
non-terminal agents, sase's TUI can include dirty opened repos in the agent detail
`SASE CONTEXT` `ARTIFACTS` lane under `Deltas`. The field counts primary and opened-repo
changes together, groups linked and external entries under distinct glyphs and canonical
repo names, and resolves file hints relative to the opened repo directory. Missing
workspace directories, clean repos, and completed/failed agents are not part of this
live delta display.

When a SASE-launched agent uses `/sase_repo`, the run records an opened-repository
marker. The underlying command infers the host project and workspace from cwd;
configured linked repos remain backed by hidden `PROJECT_STATE: sibling` project
records, while external repos remain workspace-local and create no project record.
sase's TUI shows the markers in the prompt/detail `SASE CONTEXT` section with the repo
name, kind, resolved path, open time, and reason. Live deltas, commit diffs, and revert
all retain the canonical external name (for example, `gh:pallets/click`); reverting an
external repo discards local clone changes without re-cloning from the network.

## Agent Search

Press `/` or `f` on the Agents tab to open the auto-hiding filter bar. `,/` (leader
mode) starts forward inline deck search over the focused deck panel — the text of all
Main cards (with card titles as separators), the Files view content, or the Tools LLM
Calls text: type to jump to matches, `Ctrl+R` reverses the search direction, `Enter`
keeps the matches (`Esc` or `Ctrl+C` cancels), `n` / `N` move between them, `y` / `Y`
yank the current match or selection / its whole line, and `Esc` or `q` closes a
committed search. The filter bar uses the same **structured Boolean Agent dialect** as
the Archive view (`in:archive`) and [`sase agent search`](../cli/agent.md#sase-agent-search),
evaluated against the live `agents-live` profile. Bare words match an agent's `cl_name`,
`display_name`, `agent_name`, and `status`, plus its **macro, live reply/response, chat
transcript, and prior attempt replies** through the `text` corpus. When
`ace.current_project.seed_agents_query` is on, sase's TUI seeds this query with the
current project's exact `project:` term on first load and marks it `seeded` until you
edit it. That setting defaults **off** because the same query also drives unread jumps
and prospective clans. While a filter is active, the Agents header shows it as
`filter: <query>` with any `seeded` marker, a `[matched/loaded]` count, and the edit-key
hint; clicking the query opens the filter bar.

The bar previews each valid edit against the loaded snapshot, `Enter` commits and adds
the previous query to history, `Escape` restores the pre-edit query and result, `Tab`
accepts completions, and `^` / `_` walk query history while the bar is open. Each
successful `Enter` commit is remembered in machine-local SASE state and restored in the
next sase's TUI session; submitting an empty or whitespace-only query remembers the
unfiltered view. Typing, `Escape`, invalid submits, history preview, saved-slot
commands, and `,/` deck search do not replace the remembered query.

Restored Agents queries are applied before provider filtering and before current-project
seeding. A restored query does not push history, change saved-query slots, or write back
to disk until you submit again. Non-empty remembered records from the inactive query
dialect, or from an older `agents-live` profile, are ignored with a warning; explicit
empty records restore across dialects.

A leading `#` saves or deletes an Agents-tab saved-query slot in the `agents-live`
namespace: `#3 status:FAILED`, `# status:queued`, and `#3` save, allocate, or delete a
slot without changing the committed query.

Property keys (closed allowlist):

| Key                                                | Form                                    | Matching behavior                                                                                                               |
| -------------------------------------------------- | --------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------- |
| `name`, `session`, `clan`, `project`               | `key:value`                             | Exact, case-insensitive identity fields; completions include observed values.                                                   |
| `kind`                                             | `kind:agent`, `kind:workflow`, etc.     | Enum for agent/member/session/clan/workflow rows.                                                                               |
| `status`, `provider`, `source`, `needs`            | `key:value`                             | Enums; `source` accepts `axe` / `manual`, and `needs` accepts `input`.                                                          |
| `role`, `workflow`, `model`, `cl`, `text`          | `key:value`                             | Case-insensitive substring fields; `text:` searches the full text corpus.                                                       |
| `machine`, `tribe`, `tab`                          | `key:value`                             | Exact live operational fields; `machine` accepts `here`, aliases, and hostnames; `tab` is exact and `main` means no stored tab. |
| `pinned`, `unread`, `hidden`, `attention`, `retry` | `key:true` / `key:false`                | Boolean properties.                                                                                                             |
| `since`, `until`, `after`, `before`                | `key:2h`, `key:today`, `key:YYYY-MM-DD` | Start and finish bounds; `Nh` / `Nd` / `Nw` / `Nm`, `today`, and ISO dates.                                                     |
| `min`, `max`                                       | `key:5m`, `key:1h`                      | Runtime duration bounds.                                                                                                        |
| `attempt`                                          | `attempt:2`                             | Retry attempt number.                                                                                                           |

Boolean operators: juxtaposition is implicit `AND`; explicit `AND`, `OR`, and `NOT` (or
`!`) are honored, and parentheses group expressions. Bare and quoted strings are
case-insensitive; prefix a quoted string with `c` for case-sensitive matching, as in
`c"FAILED"`.

Parse failures are non-fatal: the filter bar renders the error inline and keeps the last
good result. When the bad token is a known older spelling such as `age>2h` or
`type:run`, the error appends the unified replacement hint. See
[TUI migration notes](../upgrading/tui.md#agent-query-tokens).

A committed query also decides how much agent history is loaded. When the persistent
artifact index can answer every term exactly — `cl:`, `model:`, `provider:`, `project:`,
`kind:agent` / `kind:workflow`, and `machine:` (including a negated `machine:` filter),
combined with `AND` / `OR` — the loader selects matching agents from the whole archive.
Any other term (for example `status:`, `name:`, `tribe:`, `tab:`, or free text) is first
evaluated against the bounded recent-history window, and the header adds
`filtered on partial history; loading full history...` until a quiet-window full-history
reconcile finishes and older matches can appear. Whenever the applied roster is
knowingly less than the visible inbox for the current query — a fallback scan, a
truncated inbox, a query-incomplete read, or a committed-query change still loading —
the header shows a loading indicator instead (`⟳ loading agents...` with no filter
committed), which clears on the completing apply. Pushdown-miss queries are only partial
when the read was viewport-bounded or truncated; a non-truncated baseline read saw the
whole visible inbox.

Transcript files are read only by the background content-index worker while a query is
active and are cached by `(path, mtime_ns)` so auto-refresh stays cheap. Per-file reads
are capped at 512 KB; missing or unreadable files are skipped silently. Keystrokes do
string-level canonicalization only; row matching runs through the Rust-backed
`agents-live` query index.

## Leader Mode (`,` prefix) {#leader-mode-prefix-1}

Leader mode is available on every tab. In the Agents tab it also exposes notification
shortcuts for the currently loaded agent list; global entries such as `,m` and `,U`
behave the same from other tabs. Unread-completed actions operate on terminal rows that
are loaded in the Agents tab; `,j` can reveal a direct member hidden by a collapsed
clan. When no unread completed agent can be reached, `,j` falls back to the `,J`
stopped-agent jump. When no stopped agent exists either, `,j` jumps to stranded rows,
most recently stranded first. These are owner rows that show `STRANDED ⚐` or a leaf
`⚐`, and that `stranded:true` matches; see [stranded beads](../work-units/bead-lifecycles.md#stranded-beads).
Repeated `,j` presses cycle through stranded rows from newest to oldest, then wrap.
It toasts only when all three tiers miss. Help is not a leader command: press the
app-level `?` to open the Help modal.

Press `,b` or choose **Show what came back after the reboot** in the command palette
to see this machine's latest restart. Details groups agents by outcome, with reasons,
warnings and workspace deadlines. Use `j` and `k` to move, `Enter` to jump to the selected
turn, or `Esc` to close. If the turn is no longer loaded, the TUI shows its command.
The selection follows the same turn as recovery progresses.

Here, "stopped" means a row in the Agents header's **Stopped** bucket, such as a pending
`PLAN`, `TALE`, `EPIC`, `QUESTION`, or custom gate awaiting user action. Terminal rows
such as `DONE`, `FAILED`, and `PLAN DONE` are excluded from the stopped-agent jump.

The CLI equivalent of `,x` without the edit pause is `sase agent restart NAME`: it stops
the named agent and immediately relaunches the stored prompt under the same name. A
crashed process remains a restart target even if it never wrote a completion record.
For a matching name, lookup prefers a live run, then an unfinished run whose process is
dead, then a completed run. The original launch prompt must still be available;
planning refuses a missing prompt before stopping anything. Use
`sase agent restart NAME --dry-run` to preview the relaunch and deletion of the previous
run's artifacts without changing anything. The chat transcript is kept. The restart
frees the old workspace without saving a snapshot. Uncommitted files stay there until
another launch prepares that workspace and
[saves them](../agents/agent-sessions.md#forced-session-name-reuse). A relaunch whose
bead is already closed runs attached to that closed bead and records
a `CLOSED-BEAD LAUNCH:` audit note, rather than failing; see
[Bead Claim Lifecycle](../work-units/bead-lifecycles.md#bead-claim-lifecycle).

For failures during a live update, [Agent auto-restart](../agent-auto-restart.md)
allows at most one automatic attempt across a run and its retries. An in-flight
recovery appears as amber `↻ RESTARTING` with a dim reason. A replacement for a
named agent keeps the name and shows a `↻` chip. Its details identify the update.
The `v` file list includes the saved error report when available.
`sase agent auto-restart list -a` lists attempts and `sase agent auto-restart show NAME`
shows the evidence for one.

If the turn finished and only its [handoff](../agent-auto-restart.md#a-handoff-that-broke)
failed, recovery can start that handoff again. The original row stays failed. For a
handoff that remains held, `sase agent readopt NAME` retries the saved handoff after
the cause is fixed. Submitting the original prompt after `,x` repeats the finished
turn.

On a focused session, `,x` asks you to confirm any running descendants, including
monitors hidden under a collapsed `DONE` row. If a new target appears while the dialog
is open, select the row again to review it. After confirmation you can edit the prompt
immediately. The replacement waits for cleanup before launching.

If any agents are marked, `,x` acts on that marked set instead of the focused row. Stale
marks are ignored; if any remaining marked agent has no recoverable prompt, sase's TUI
warns and leaves the set untouched. After confirmation, sase's TUI kills or dismisses
the marked agents and opens a prompt stack with one editable pane per original prompt in
mark order. Embedded `---` inside an individual agent prompt stays inside that agent's
pane.

Raw placeholder labels already live in a recovered prompt stay literal while editing
that relaunch, so examples such as `<absolute-report-path>` remain unchanged and do not
open Prompt Inputs. A new label typed during the edit requests input. A fresh composer
still treats the same text as a live placeholder.

Each recovered prompt is marked for forced name reuse so the relaunch keeps the original
agent's name instead of claiming `<name>1`. The marker is a `!` on the `%id` directive,
and its exact shape follows the prompt:

| Original prompt           | Rewritten as                        |
| ------------------------- | ----------------------------------- |
| `%id:foo`                 | `%id:!foo`                          |
| `%id(foo)`                | `%id(!foo)`                         |
| a clan member's prompt    | `%id(!<suffix>, clan=<clan>)`       |
| a session member's prompt | `%id(!<suffix>, session=<session>)` |
| no `%id` directive        | unchanged — a fresh name is used    |

Note that the clan and session forms carry the member's trailing `<suffix>` — the part
after the `<clan>.` prefix, or the session role segment — not the full agent name; the
membership keyword supplies the rest. An existing `bead=` value is carried across, and a
standalone `clan:` declaration is dropped in favor of the `clan=` keyword. The last row
is not a failure: a prompt that never named its agent has nothing to reuse, so it simply
relaunches under a newly allocated name. A serial session member is the one case where a
prompt with no `%id` is still rewritten, because its `session=` attachment comes from
the row rather than the prompt; session roots are not treated that way. Forced reuse of
a session member replaces only that member and its own descendants; the session root and
the sibling members are left untouched, so the `session=` attachment still finds its
parent.

sase's TUI is the surface that confirms that reuse, and it carries the authorization
through to the launch, so no second confirmation is asked for. Forced reuse cannot be
combined with alt/fan-out directives in one segment; such a prompt is rejected with an
explanatory error and preserved in prompt history, so you can reopen it from `,.` and
split the launch.

`,X` targets the most recently launched agent this sase's TUI session accepted, instead
of the focused or marked row(s) — marks are ignored entirely, even when agents are
marked. Repeating `,X` walks back through this session's launch history one accepted
launch at a time; a launch already killed or dismissed by hand is skipped. A launch
leaves that history only once its kill or dismissal actually starts, so canceling the
confirmation, losing the row mid-action, or failing to resolve the prompt leaves the
same launch as the next `,X` target instead of walking back to an older one — and
pressing `,X` again while that confirmation is still up neither opens a second one nor
advances. Once its target row exists, `,X` reuses the exact `,x` machinery above (the
same confirmation rule and forced-name-reuse rewrite), so a single-agent launch opens
one editable pane and a bulk-Patch or multi-prompt `---` launch opens one pane per
launched agent in launch order. Nothing is recorded across sase's TUI restarts: the
targetable history is this session's in-memory launch stack, not disk state.

`,X` is meant to undo a premature `<enter>` press, including the moment right after
submit before the launched agent's row exists yet. In that in-flight window sase's TUI
restores the submitted prompt immediately (no confirmation — the `,X` press is the
confirmation) and kills the launched agent(s) once the launch proc finishes. A
replacement submit from the restored prompt waits until that kill settles so the
original name is not resurrected underneath it. Repeat `,X` while the kill is still
pending re-focuses the restored prompt and does not walk back to an earlier launch.
Restarting sase's TUI mid-flight drops the pending kill: the launch completes, the row
appears, and ordinary `,x` applies.

Submitting a prompt returns immediately: `<enter>` removes the prompt composer on the next
repaint, even when the launch still has to wait, and the launch carries on as a pending
launch. The launch shows as a `launch <name>` row in the proc indicator and the Procs
tab from the moment you press `<enter>`; its message names what it is waiting for (for
example "waiting for kill/dismiss cleanup" while a `,x` or `,X` cleanup settles), and
the durable `sase run` row takes over when it is submitted. A launch that has not been
submitted yet has nothing to kill, so `,X` on it simply cancels the launch and reopens
its prompt in the composer (still marked for forced name reuse, so a re-submit stays behind the
same cleanup). A cancelled bulk-Patch launch restores its shared prompt; the Patch marks
are not restored. Quitting sase's TUI while a launch is still pending stashes its prompt
so `@` can restore it.

Press `,r` on a `DONE` or `FAILED` agent to preview commits attributed to that agent
before creating git revert commits. For plan/follow-up sessions, sase's TUI reverts the
session scope when the row carries session metadata; otherwise it reverts the focused
agent name. The preview includes the primary workspace plus recorded `linked_repos`
metadata entries that still point at an existing workspace directory; never-opened
linked workspaces are not part of this action. Each repository is checked before
execution, and a dirty or non-git linked repo is reported and skipped while clean
repositories can still be reverted. Successful execution creates one revert commit per
repository, pushes when a remote tracking branch is available, and writes
`revert_result.json` beside the agent artifacts.

When agents are marked, `,r` previews the combined commit set for the marked `DONE` /
`FAILED` rows. Marked agents must come from the same primary workspace. The bulk path
still groups work by repository, deduplicates overlapping session matches, skips marked
rows with no matching commits, and reports partial linked-repo failures instead of
hiding them.

### Adding a bead note {#bead-note}

`,n` opens [Add note](../work-units/bead-attachments.md#from-the-beads-pane) for the bead
the highlighted row is assigned, and the leader footer shows `n bead note` when there is
one. Every turn of a session, monitors and gates included, uses the session's bead, and a
workflow step uses its parent's. A clan uses the epic its phases belong to, or else the
one bead its agents share. A bead the agent only read, created, or launched never counts.
When there is no bead, or SASE cannot tell which loaded agent a turn belongs to, a toast
says why and nothing opens. Marks are ignored. Archived rows are read-only,
and for an agent on another machine the toast gives the `sase bead note` command to run
there. On the Beads pane, `,n` does what `N` does.

### Viewing a bead {#view-bead}

`,v` opens the highlighted row's bead in the
[bead card](prompt-completion-panels.md#bead-ids), and the leader footer shows
`v view bead` when there is one. A dim line under the card's chips says why this bead
opened. SASE takes the first of these:

1. The bead [`,n`](#bead-note) would add a note to: "`<row>` works on this bead".
2. The bead the row, or else its nearest parent, was launched for: "`<row>` was launched
   for this bead".
3. The one bead the row's clan works on: "`<row>` is in clan `<clan>`, which works on
   this bead".

A clan row uses only the first. A bead the agent only read, or an epic it launched,
never counts. When the turns of a session or the agents of a selected clan follow
different beads, a toast asks you to select one. A toast also says when there is no bead,
and for a row on another machine it gives the `sase bead show` command to run there.

`,v` also works in the Archive, where it uses only the highlighted run. A run whose
record is still loading asks you to try again in a moment.

## Hijack recovery panel

The default `,k` binding hijacks the session's occupying turn for the focused row, and
the kill dialog offers **h Hijack instead** when that decision is immediate or latched.
The footer chip follows the same backend decision: it stays visible for immediate,
latched, and redirect modes (recovery, gate review, remote copy, clan retarget) and
hides on a refusal, which `,k` then toasts with a code, message, and next action. The
row stays visible while its process stops and its workspace is retained. The action is
unavailable for bulk selections. Eligibility and recovery ownership are documented
under [Hijack recovery](../agents/agent-sessions.md#hijack-recovery).

The Stopped bucket shows `⏏ HIJACKED` for a personal hijack and
[`⏻ PAUSED · reboot`](../automation/reboot-recovery.md#paused-workspaces) for a pending
reboot hold. `Enter` opens the recovery panel on either local row. Its header shows the
workspace and model, plus the run duration, time since the stop, diff totals, and last
tool when recorded. Model choices initially show `computing…`. Unavailable choices show
the reason.

For a reboot pause, the panel is titled `⏻ Continue` and says which restart interrupted
the agent. **Continue** is preselected instead of **Escalate**. If the pause has a
warning about an unfinished commit or unsaved work, or its restart record is
unavailable, nothing is preselected and `Enter` does nothing until you pick a row. To
continue every pause without a warning, press
[`b`](../automation/reboot-recovery.md#paused-workspaces) on the Agents tab.

Operations show `HIJACKING…` while stopping and `RECOVERING…` during recovery. Once
the hold expires, the row reads `⏏ HIJACKED · workspace released`. After a successful
continuation, the previous turn reads `CONTINUED` in grey if the model stayed the
same or `ESCALATED` if it changed. The successor determines when the session finishes.

| Choice | Effect |
| --- | --- |
| **Escalate** or **Switch** | Continue with the displayed different model in the held workspace. |
| **Continue** | Continue with the recorded concrete model in the held workspace. |
| **Instruct** | Open the continuation prompt in the prompt composer, with the cursor at the guidance line. Hidden for monitors. |
| **Re-run command** | Start the recorded monitor command again in the held workspace. Monitor-only. |
| **Restart** | Relaunch the original prompt in a fresh workspace after snapshot verification. Hidden for monitors. |
| **Edit** | Open the original prompt for editing; submit runs snapshot-verified restart with the replacement prompt. Hidden for monitors. |
| **View diff** | Open current repository diffs, or saved snapshot references when no diff is available, in the pager. |
| **Shell** | Open tmux at the recorded workspace path without resolving the hijack. |
| **Dismiss** | Verify the snapshot, dismiss the row, and release the workspace. |

`j`/`k` select a row, `Enter` activates it, and `Esc` leaves recovery pending. Instruct
and Edit release nothing when the prompt composer opens. Canceling leaves the agent hijacked
and saves the draft through prompt history. Submitting uses a durable recovery operation
that continues if the TUI closes. `x` on a hijacked row also uses snapshot-verified
dismissal. Expired holds omit Continue, Escalate, Instruct, and Re-run command. A
hijacked monitor keeps Continue, Escalate, Re-run command, View, Shell, and Dismiss
from the shared preview; see
[Hijack a monitor](../automation/monitor-operations.md#hijack-a-monitor).

## Bang Mode (`!` prefix) {#bang-mode-prefix-1}

## Copy Mode (`%` prefix) {#copy-mode-prefix-1}

Press `%` to open the **Copy as…** palette for the focused agent. It supports mouse
selection, arrows or `j`/`k` plus `Enter`, and every configured direct accelerator
below. `q`/`Esc` cancels unless that key is itself configured for a copy target, in
which case the target wins.

## Related

- [TUI hub](index.md) — all Agents tab reference pages.
- [Agents tab](agents-tab.md) — tabs, keys, lists, and actions.
- [TUI migration notes](../upgrading/tui.md) — older agent query tokens.
