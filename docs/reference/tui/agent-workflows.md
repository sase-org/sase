---
title: Agent workflows
description: Plan workflows, approvals, holds, and retries on the Agents tab.
---

# Agent workflows

This page describes agent workflows on the Agents tab: auto-naming, plan workflows,
launch approval, holds, linked chats, and retry display.

## Agent Auto-Naming

Prompts with no `%id` directive, or with a bare `%id`, use the plain auto-name template
`@`. SASE reserves the lowest available token from the sequence `0`, `1`, ..., `9`, `a`,
..., `z`, `00`, `01`, ...; with no reserved names, plain auto-naming yields concrete
names such as `0`, then `1`.

An explicit `%id` value containing exactly one marker is an agent-name template. The
`@` marker is bare, so the first allocation for `%id:@.cld` becomes `0.cld`,
`%id:build-@` becomes `build-0`, and `%id:research.@.final` becomes `research.0.final`.
Keyed markers such as `%id:research.{@1}.final` are preferred for macro swarms: SASE
resolves every matching key in `%id`, `%clan`, `clan=`, waits, fork/resume references,
and prose before any spawned member can start. Bare `@` still works, but template
references use latest-wins lookup and can be unsafe when a swarm member starts after a
newer overlapping launch. See [Macro template directives](../macros/directive-syntax.md#directives) for
`{@<id>}` and `{@<id>!}` qualification rules.

Names are permanent IDs: a name used by any existing agent state remains reserved until
that agent is explicitly wiped or deleted. This enables the fork-by-name workflow: press
`F` on a running named agent to queue a follow-up that waits for it to finish and then
loads its conversation history.

### Provider/Model Suffixes

When the same base name is shared by multiple co-launched agents (e.g. multi-model
fan-out via the `%model:` directive), the rendered display name carries a short
`.<provider>` or `.<provider>(<model>)` suffix so each row is distinguishable. Provider
suffixes are supplied by the LLM provider plugins via the `llm_provider_short_name` hook
(built-in defaults: `cld` for Claude, `cdx` for Codex, `agy` for Antigravity).
Additional provider plugins can contribute their own short names. Model-name shorthands
come from the `llm_model_short_aliases` hook (e.g. `fable` for `claude-fable-5`,
`gpt61sol` for `gpt-6.1-sol`; see [Model Short Aliases](../providers/models.md#model-short-aliases))
and are resolved against the configured model so the suffix stays compact regardless of
how the model was spelled in the prompt or config. Single-runtime spawns omit the
suffix.

An explicit `%id:<name>` launch fails before spawning if `<name>` is already reserved.
The prompt is saved as a cancelled history entry and the error suggests the lowest free
numeric suffix, such as `<name>1`. To deliberately reuse a reserved name from the TUI,
launch with `%id:!<name>`; the `!` form confirms that SASE should wipe the previous
owner and then claim the name for the new agent. Reviving and dismissing agents preserve
their stored names.

The durable registry lives at `~/.sase/agent_name_registry.json` and is rebuilt from
visible artifacts plus dismissed bundles when missing or stale. Rebuilds and forced name
reuse keep the fields they parsed in `~/.sase/agent_name_sources.sqlite`, so that the
next one reads only the files that changed. You can delete that cache at any time: the
next rebuild creates it again and takes longer once. If SASE cannot read an agent file,
it refuses to call any other name free until the file is readable or gone. Use
`sase agent names migrate-auto` to move older generated names into the permanent
namespace; see [TUI migration notes](../upgrading/tui.md#auto-name-migration).

### Per-Step Naming for Multi-Agent Workflows

Sequential plan-session workflows have a stable session container plus member suffixes.
When the first follow-up attaches, the original agent is renamed and the bare session
name becomes a pure container. Generated follow-up rows and phase metadata use canonical
double-dash suffixes. For example, if the initial agent was named `a`:

1. The first attachment creates session container `a` and gives the original its
   persisted role suffix (`a--plan` for a plan proposer or `a--0` for a generic agent).
2. The planner phase uses a canonical `--plan` role suffix.
3. Feedback and question-continuation rounds become `a--2`, `a--3`, etc.
4. Terminal follow-ups use the phase suffix, such as `a--code`, `a--epic`, or
   `a--commit`.

The base name (`a`) is reserved for the session as a whole, so `%wait:a` or `@a`
references resolve through the session container. In sase's TUI, the aggregate session
row displays that bare container name, while expanded concrete member rows keep their
exact suffixed names (`a--0`, `a--plan`, `a--code`, and so on). New plan-session
metadata stores double-dash `role_suffix` values (`--plan`, `--2`, `--code`, ...).
sase's TUI still canonicalizes older dotted suffixes (`.plan`, `.2`, `.code`, etc.) and
single-dash suffixes (`-plan`, `-2`, `-code`, etc.) when reading older artifacts. See
[TUI migration notes](../upgrading/tui.md#session-member-suffixes).

## Plan Workflows

A submitted plan can wait for review, receive a decision, and start follow-up work.
The [status labels](agent-statuses.md) distinguish those steps.

- **TALE**, **EPIC**, or **LEGEND** means a plan awaits review. The label follows
  the plan's `tier` field. **PLAN** is the fallback for a missing or unreadable tier.
- **PLAN APPROVED** means the reviewer requested a coder only. **TALE APPROVED**
  also requests a plan commit. **EPIC APPROVED** and
  **LEGEND APPROVED** request bead work. These labels appear as soon as the
  decision is recorded, before the launch outcome is known.
- **PLAN REJECTED** — The plan was rejected. A no-feedback rejection from sase's TUI or
  `sase plan reject` writes the rejection response first, then attempts to dismiss the
  notification, user-kill the matching planner, and persist dismissed-agent state so the
  row is hidden on refresh. If the matching row is already gone, the plan is still
  rejected. Rejected archived plans can still appear in history-oriented views, and
  redundant completion notifications are suppressed.

Plan files generated by the agent are displayed in the file panel alongside other agent
artifacts. Plan approval notifications include the LLM provider and model name, so users
can see which model proposed the plan (visible in both the TUI notification modal and
Telegram delivery).

A review toast starts with **Tale ready**, **Epic ready**, or **Legend ready**.
When the gate includes a summary, an epic shows the phase count and nonzero size
counts (`XS` through `XL`). A legend counts planned child epics (`xlarge` phases)
separately from supporting phases, as in `2 epics (XL) · 1 support`. Both include
the number of dependency waves when available. These counts come from gate creation.
Grouped toasts count legends together with epics.

`sase plan propose` touches the project's
`~/.sase/projects/<project>/artifacts/.ace_refresh_pulse` to trigger
[auto-refresh](global-controls.md#auto-refresh).

When a planner submits a revision after feedback, the root row shows the latest
proposal's pending label again. SASE compares the plan and feedback timestamps
across rounds (`--2`, `--3`, and so on). Once a follow-up such as `--code` or
`--epic` starts, the root row reflects that follow-up.

The modal title is **Plan Review**, **Epic Review**, or **✵ Legend Review**, with
a provider and model badge when available. Legend Review shows the phase and wave counts
and the child epic approval policy when known. Its primary choice is **1 ✵ Legend**.

When a plan of any tier lists [`research:`](../work-units/plan-format.md#plan-research),
the modal shows each report above the plan, with what the plan takes from it on the next
line. A plain-string entry has no reason line. A long list scrolls, and the full-width
decision sheet hides it. The Agents tab's PLAN section and `sase plan show` print the same
rows. The Beads pane and bead preview show them for beads with an epic or legend plan.

Uppercase `R` opens a preview of the first report. SASE finds it the way
`sase artifact read` does, in the plan's own project, so it need not be checked out here.
Closing the preview returns to the same scroll position and draft answers. If SASE
cannot resolve that reference, it shows a warning.

Whole-document Markdown previews in plan, launch, and custom-gate review modals
highlight leading YAML frontmatter as YAML and the remaining body as Markdown.
Highlighting does not alter validation or the reviewed file contents.

Plan Decisions (see [Plan Decisions](../work-units/plan-format.md#plan-decisions)) add typed choices and
toggles to plan frontmatter. The modal renders them as cards in a Decisions section
above the verdict: the current card shows its full question, options, and rationale with
a `▌` focus bar, while the other cards collapse to a header plus a one-line ask preview.
The header reads `Decisions · N`, gains `· M changed` when values move off their
defaults, and names memory decisions with `· 🧠 K`. Each card's answer chip shows its
value with `★` at the default and gold `●` once changed (`☑`/`☐` for toggles); the
current card wraps the chip in `‹ … ›` as the "h/l changes this" hint. Change a value
with `Space`, `h`/`l`, or `r`, move between cards with `j`/`k` or by clicking a card,
and click an option line in the current choice card to select it. Press `z` for a
full-width sheet with every card expanded; Esc leaves the sheet, and a second Esc
cancels. The primary action approves exactly the values on display. `decision_<id>`
fields are treated as already collected, so they do not appear as extra inputs either.
Changing decision definitions through the gate's plan editor is refused. Override a
default outside the modal with `sase gate answer` and `--set decision_<id>=...`.

For tales the primary branch has two checkboxes, **Launch coder** and **Commit
plan**. Both start selected. Clearing one requests only the other action. When
a coder will run, the verdict shows its model, from the tale's `model:` or its size.

`Enter` submits the primary branch. For rejection or feedback, move to that branch
with `j` or `k` and submit it with `Ctrl+S`. Pressing `c` opens
[Custom Approval](#custom-approval).

sase's TUI submits the decision as a tracked `sase gate answer` proc labeled
`Plan response: <choice>`, so a slow or failed submission shows up in the Procs tab and
an error toast rather than blocking the TUI; the inbox and Agents rows refresh once the
answer is recorded.

For the Tale and Commit choices, SASE publishes the reviewed plan to the archive before
the approval response is made terminal. The response carries a canonical `plan:`
reference, so a coder launched from a different numbered workspace resolves the same
archived plan without depending on the approver's checkout path. If publication fails,
SASE does not write the terminal response. The PlanApproval notification remains
actionable and can be retried after the archive problem is fixed.

The CLI lists the same pending reviews under **Proposed** in `sase plan`. A tale
defaults to saving the plan and launching a coder. A pending epic or legend needs
an explicit kind, such as `sase plan approve <name> --kind legend` for a legend.
See [approval kinds](../work-units/plan-cli.md#approval-kinds).

### Auto-Approve Toggle

On an active agent, `A` changes the selected agent's autonomy record from its next gate.
If any auto-approval is on (including a launch-time `%auto:tale` / `%auto:epic`), it
switches the record to manual, and the next plan, epic, or question gate parks for
review. If auto-approval is off, turning it back on restores the last non-manual profile
(else `standard`): a `%auto:tale` agent comes back as tale, not bare. Later successors
inherit the toggled record.

The `standard` profile covers tales and epics. The `tale` and `epic` profiles
each cover only their named tier. Legends always need human review. An epic proposed
by a supporting phase of a legend also waits for review. Planned child epics from
`xlarge` phases follow the applicable profile. `sase autonomy explain NAME` shows
the agent's live policy and predicted decisions.

The row shows `⚡` while enabled, and the footer label switches between `auto-approve`
and `unapprove`.

Questions always wait for you, whichever profile is enabled. See the
[profile matrix](../macros/directive-launch.md#auto-directive).

### Plan Approval Keybindings

| Key           | Action                                                                  |
| ------------- | ----------------------------------------------------------------------- |
| `j` / `k`     | Move through Actions, then Decisions, then Verdict                      |
| `Space`       | Next choice (wrapping) or flip a toggle; on an AND member, toggle       |
| `l` / `Right` | Next choice, or set yes                                                 |
| `h` / `Left`  | Previous choice, or set no                                              |
| `r`           | Reset the focused decision row to ★                                     |
| `R`           | Preview the first `research:` entry or, if absent, reset all decisions to ★ |
| `z`           | Toggle the full-width decision sheet (Esc leaves the sheet first)       |
| `Enter`       | Submit the primary (approve) decision with the values on display        |
| `Ctrl+S`      | Submit the focused decision (for example reject or feedback)            |
| `1`–`9`       | Submit the correspondingly numbered decision                            |
| `i`           | Open the input panel for the focused decision's note or declared fields |
| `c`           | Open [Custom Approval](#custom-approval)                                |
| `e`           | Edit the plan file in `$EDITOR`                                         |
| `y`           | Copy the plan file path to the clipboard                                |
| `Y`           | Copy the plan content to the clipboard                                  |
| `d`           | Open Gate Debug                                                         |
| `Ctrl+D`/`U`  | Scroll plan content down / up                                           |
| `g` / `G`     | Scroll to top / bottom                                                  |
| `q` / `Esc`   | Cancel                                                                  |

The navigation, submit, and input-panel keys are the shared gate-modal keys; see
[Remapping Gate Modal Keys](global-controls.md#remapping-gate-modal-keys).

The question modal uses `y` to open its
[copy panel](notifications-modal.md#user-question-copy-panel), where a second `y` copies
the questions and selected answers.

### Custom Approval

Pressing `c` opens Custom Approval. The dialog lists four choices. The pending
gate determines which actions can run.

- For a tale, **Approve** launches only the coder. **Tale** saves the plan and
  launches the coder.
- For an epic or legend, the matching choice configures
  [bead work](../work-units/plans.md#approval-and-launch). The gate uses the
  authored tier.

| Key          | Action                             |
| ------------ | ---------------------------------- |
| `Enter`      | Choose the highlighted action      |
| `a`          | Highlight Approve                  |
| `t`          | Highlight Tale                     |
| `e`          | Highlight Epic                     |
| `l`          | Highlight Legend                   |
| `m`          | Select coder model                 |
| `p`          | Edit additional coder prompt       |
| `w`          | Edit wait dependencies             |
| `c`          | Edit capacity                      |
| `W`          | Edit weight                        |
| `Ctrl+N`/`P` | Next / previous action             |
| `q` / `Esc`  | Cancel                             |

The model and prompt controls remain visible, but only coder launches use them.
Epic and legend phases and the land agent use plan models or their configured
defaults.

- **Additional prompt** — Optional extra instructions for the coder follow-up. It is
  used by Approve and Tale.
- **Wait for** — Optional comma-separated agent names, `turn=<agent>`, `bead=<id>`,
  and `hood=<name>` entries. Press `w` to edit it. The dialog validates the same grammar
  as `sase plan approve --wait` before returning to the approval screen. A `turn=<agent>`
  entry waits for that agent's current turn instead of the whole session; the approval
  row shows it as `agent (turn)`. Approve and Tale hold the coder follow-up; Epic and
  Legend hold the launched bead work.
- **Urgency** — Press `u` to set the
  [urgency level](../runner-slots.md#urgency) of everything the approval starts. The
  row starts at the planner's level, or else the default, and shows what it gives now,
  such as `U3 · Normal work · 24 units (default)`. Capacity shows that limit until you
  type one. A level you enter also replaces a `%u` in **Additional prompt**. The row is
  hidden on a machine without levels.
- **Capacity** — Approve and Tale set the coder's queue budget. Epic and Legend set
  the budget for each agent they launch. Enter a positive whole number of units
  such as `3`, or a multiple of the machine's limit such as `0.6x`. When the limit
  is available, the row shows the current units, for example `0.6x (20 units now)`
  at a limit of 32. The queue recalculates the budget while the agent waits.
  A budget of `1` waits for zero occupied load if the agent weighs at least 1.
  Lighter agents can share that budget. Leave the field blank to keep queue
  defaults or the coder's budget from **Additional prompt**.
- **Weight** — Press `W` to set how many runner units the coder or each phase and
  lander holds. Enter a non-negative number, including fractions or `0` for no
  load. Clear the field to preview the default. For a coder, a weight in
  **Additional prompt** takes precedence over role defaults and an inherited
  phase weight. An explicit Weight overrides that prompt weight and leaves the
  priority intact. Epic and Legend show separate defaults when phases and the
  lander differ, or when the plan has `large` or `xlarge` phases, which plan first
  and weigh 1. An explicit Weight applies to those phases and to the coders of their
  plans. See [runner slots](../runner-slots.md).
- If the planner has a
  [role line](../macros/directive-syntax.md#queue-role) for `worker`, Capacity and Weight
  show its values as the defaults, such as `Default · 0.5x = 16 units (role line)`. A
  value you enter replaces only that value. Epic and Legend hand the line on to every
  agent they launch.
- **Coder model** — Select an LLM model for the next follow-up agent instead of using
  the role default. For Approve and Tale that agent is the coder. Shows all registered
  models grouped by provider (Claude, Codex, Antigravity, Qwen, OpenCode, Muse Code,
  Grok Build) with a "Custom..." option for freeform input. A model its provider flags
  with an advisory carries a warning-styled `⚠ <label>` suffix on its row (`ⓘ` for
  informational advisories), with the full advisory sentence in the row's secondary text
  — this is where somebody actually chooses a model, so the trade is impossible to miss.
  See [LLM Providers — Model advisories](../providers/models.md#model-advisories). Type to filter by
  provider, model id, label, or short alias; use `j`/`k` or arrows to navigate, `Enter`
  to select, `Esc` to clear the filter or cancel, and `'` for jump hints over the
  visible selectable rows. The displayed default resolves to the model the handoff will
  actually use: for Approve and Tale, an explicit tale `model:` shows as
  `Plan model — ...`; otherwise the validated tale size selects the corresponding
  `@<size>` alias (`Follow-up — ...`), with sizeless tales using `@medium`. Selecting a
  specific model and then re-opening the picker and choosing "Follow-up default" resets
  the follow-up back to that role default (distinct from pressing `Esc`, which keeps the
  current selection).

## Launch Approval

Launches requested by a running agent (see
[Agent-initiated launches](../agents/agent-launches.md#agent-initiated-session-launches)) arrive
as priority notifications with a `LaunchApproval` action. Selecting one opens the launch
approval modal, which renders the request's human-readable preview
(`launch_preview.md`). The preview lists every agent the prompt starts, each under its own
project, after macro swarms, `%repeat`, and `%{a | b}` alternations fan out. That count is
what the request's `max_slots` limits. It reads `at least N agents` when a `$(command)`,
which previewing never runs, could add more. Clan slots identify their rootless clan
alongside the model, kind, and planned member name. Press `a` to approve, `r` to reject,
`y` to [copy the preview file](notifications-modal.md#copy-keys-on-other-gates) exactly
as written, and `q` or `Esc` to cancel. Approving starts every listed agent at once, and
one with a `%wait` appears as an ordinary WAITING agent. A prompt that needs
[typed admission](../macros/directive-syntax.md#typed-launch-units), such as one with
`%if` or `%proc`, instead starts each agent when its waits resolve. sase's TUI resolves
the same hash-verified command bundle used by mobile and remote callbacks, while retaining the older launch-request fallback (see
[TUI migration notes](../upgrading/tui.md#hitl-and-launch-request-fallbacks)). The CLI equivalents
are `sase launch approve <selector>` and `sase launch reject <selector>`. From inside an
agent, `sase launch request` hands work to a `LAUNCH` gate turn; with
[staged handoffs](../agents/agent-sessions.md#handoff-completion), publication waits for
host completion. The requesting process does not wait for the response. By default,
approval, rejection, timeout, or
gate/dispatch failure settles the turn and resumes the original requester as one session
successor. That successor receives the decision, reviewer feedback, typed dispatch
result, requester/workspace/session identity, and checkpoint; a stopped gate does not
resume. A request can explicitly choose `terminal_handoff` when every branch should end
without a requester continuation. Outside a SASE agent, terminal handoff is the default:
the command registers the gate, prints its creation descriptor, and returns. Automation
that needs the terminal gate result can then run
`sase gate wait -i <request-id> -k launch -j`.

## Agent Holds

An agent hold is a durable reverse wait: while it is active, matching `WAITING` or
`QUEUED` agents, later launches, and undispatched procs are kept from starting. Holds
are armed with [`sase agent hold`](../cli/agent.md#sase-agent-hold) or the
[`%hold` directive](../macros/directive-launch.md#hold-directive). sase's TUI shows holds in three places:

- **Agents tab rows.** A `QUEUED` row parked by a hold appends `held by <armer>` after
  its queue position. If a held agent and the agent that armed the hold end up blocking
  each other, SASE also sends a **Hold deadlock** notification; the hold's TTL still
  guarantees progress, but you can release the hold or kill one side sooner.
- **Launch-preview confirmation.** Submitting a prompt with a broad `%hold` — one that
  combines `future` with `scope=host`, or whose `pending` capture would freeze more
  WAITING and QUEUED agents than `agent_hold_confirm_capture_threshold` (default `10`) —
  opens an **Arm this hold?** confirmation before anything launches. It lists each broad
  hold's directive and live `pending` capture, plus a warning for a host-wide `future`
  hold. The accepted prompt is already represented by a preparing proc row. Cancelling
  restores it when safe, or stashes it when another prompt or modal has focus; a
  standalone hold confirmation defaults to **Cancel**. Narrow holds launch without
  asking. During the current beta, pressing **Arm** only confirms the launch preview; it
  does not write a hold to the store.
- **Holds pane.** Open SASE Admin Center with `#`, then Config > **03 Holds** (`0` then
  `3`). Each row shows the armer and its kind, the scope (`host` or `project:<name>`),
  the selectors (`names=`, `hoods=`, `tribes=`, `future`, and `pending=N`), and the time
  until expiry. Press `j` / `k` (or the arrow keys) to move, `d` to release the
  highlighted hold, `r` to reload, and `q` or `Esc` to close Admin Center.

## Linked Chats in Multi-Step Workflows

When a workflow spawns multiple agents (e.g., a planner step followed by a coder step),
the chat history files for each step are cross-linked via a `## Linked Chats` markdown
section. This section is inserted near the top of each chat file and lists all related
agents with their roles and file paths, making it easy to trace the full workflow from
any individual agent's chat history.

For example, a plan-then-code workflow produces chat files with:

```markdown
## Linked Chats

- **1. planner** — `/path/to/planner_chat.md`
- 2. coder — `/path/to/coder_chat.md`
```

The current agent's entry is bolded for quick identification.

## Retry/Fallback Display

When an agent encounters a retryable error (configured via `llm_provider.retry`), the
Agents tab shows retry state:

- **RETRYING** — Shown in bold orange when waiting before the next retry attempt.
  Includes a countdown timer: `RETRYING (45s)`.
- **↻N** — Shown after the status for running agents that have retried. The number
  indicates how many retries have occurred (e.g., `↻2` means two retries so far).
- **▸Model** — Appended to the retry annotation when the agent has fallen back to an
  alternate model (e.g., `↻3▸flash`).

### Prior Agent Attempts

Every time the axe retry loop retries an agent — context-limit retry, provider/API-error
retry, user-configured retry, or fallback-model switch — the failed attempt's partial
reply, error text, timestamps, and model are snapshotted under
`<artifacts_dir>/attempts/<N>/`. The AGENT REPLY area in the Agents tab renders these
prior attempts inline with styled dividers before the current/final attempt, so the full
arc of the agent's work stays visible in one scroll.

sase's TUI hydrates prior-attempt history lazily. Normal Agents-tab refreshes do not
enumerate every `attempts/<N>/` directory; the selected detail panel, `D` attempt-view
toggle, and content search hydrate the needed attempt records on demand.

Press `D` to collapse the view to the current attempt only; press `D` again to
re-expand. The binding only appears in the keybinding footer when the selected agent has
one or more prior attempts.

<a id="sase-repro"></a>
Moved to [sase repro](../cli/repro.md#sase-repro).
<a id="cli-options-17"></a>
Moved to [sase repro](../cli/repro.md#sase-repro).
<a id="command-behavior-11"></a>
Moved to [Agents Tab Reproduction Bundles](agents-tab.md#agents-tab-reproduction-bundles).

## Related

- [TUI hub](index.md) — all Agents tab reference pages.
- [Agent statuses](agent-statuses.md) — agent, wait, and completion statuses.
- [TUI migration notes](../upgrading/tui.md) — suffixes, auto-names, and launch fallbacks.
