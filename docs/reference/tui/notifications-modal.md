---
title: Notifications modal
description: The notifications modal, snooze scheduling, notification actions, and toasts.
---

# Notifications modal

This page lists the notifications modal, snooze scheduling, notification actions, and
toasts.

## Notifications Modal {#notifications-modal-1}

Press `i` to open the notifications modal. On the Agents tab, `Enter` opens the selected
agent's pending gate or Patch directly, without the modal. See the
[notifications reference](../automation/notifications.md) for the full keybinding
reference, modal tabs, priority/error/muted classification, and the per-notification
snooze and mute affordances.

Rows and the detail header begin with the notification's single-glyph icon when one is
present, with a per-action fallback icon otherwise. The text action badge remains
visible as the secondary label.

Press `d` on the highlighted inbox row to open Gate Debug, even when the row is not
gate-backed or its gate modal can no longer load. The same `d` binding is available
inside plan/epic approval, user-question, launch-approval, custom-gate, and workflow
HITL panels. Gate Debug presents Overview, Request, Response, Errors, and raw Row tabs;
`[` / `]` switch tabs, `y` copies the current tab, `Y` copies the bundle path, `e` opens
the backing file, and `d`, `q`, or `Esc` closes the overlay without losing state in the
underlying panel.

The `inbox:` top-bar group renders one colored `<icon><count>` chip per
notification-panel tab, in the panel's own order and colors, or a dim `inbox: 0` when
nothing is pending. See
[Top-Bar Indicator](../automation/notifications.md#top-bar-indicator) for the
snoozed-only and overflow forms.

### Snooze Reminder Scheduling

Snooze expiry does not depend on the general refresh cadence. sase's TUI keeps at most
one timer for the nearest deadline reported by the current notification snapshot, so
reminders fire on time even with clean inotify state or `--refresh-interval 0` (which
disables ordinary auto-refresh). The timer callback stays thin and synchronous: it
compares cached wall-clock values on Textual's message pump and hands the store read to
a coalesced proc, so no disk or worker I/O runs on the pump and an expired snooze never
triggers a full Agents-list rebuild.

While any snooze is pending, sase's TUI rechecks the wall clock at most one second
apart, so a suspended host, a resumed session, or a forward/backward system-clock change
re-evaluates the authoritative UTC deadline promptly instead of waiting out a monotonic
timer. Startup reconciliation, notification-file watcher events, ordinary polling, and
modal snooze/resnooze/unmute/dismiss completions all route through the same coalescing
guard, so an external mutation can replace or cancel the cached nearest deadline
immediately. The coordinator starts after first paint and its timer and task are
cancelled during normal and controlled teardown.

Once due, sase's TUI performs one current-state snapshot read, applies counts, toasts,
and status projections, then schedules the next future deadline. Each observed resurface
batch produces toasts (one per row, or grouped per severity when more than three rows
arrive together) and at most one tmux bell, unless a
[delivery rule](../automation/notifications.md#delivery-rules) overrides it —
including rows that were marked read while snoozed — and no repeat on later polls.
Cancelled, dismissed, permanently muted, and not-yet-due rows never ring. If another
process wins the expiry, the persisted unread state and `resurfaced_at` still make the
transition observable here. Resurfaced rows sort as recent activity in the modal while
continuing to display their original sent time. See the
[notifications reference](../automation/notifications.md#snooze-expiry-and-resurfacing)
for the full state and timing contract.

## Notification Actions

Some notifications carry an `action` field that triggers a handler when the notification
is selected. The following notification action types are supported:

| Action                | Source          | Behavior                                                                                                                                                                                               |
| --------------------- | --------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `CustomGate`          | Agent/tool      | Opens the generic choices, add-ons, and feedback modal                                                                                                                                                 |
| `ExpireWaiters`       | wait_checks     | Confirms, then expires every waiter a root-blocker notice names without launching them; already-started or settled waiters are skipped, and cancelling leaves waiters and the row unchanged              |
| `GateExecutionFailed` | Gate executor   | Opens the resume / restart / cancel dialog, or the error report when none applies                                                                                                                      |
| `HITL`                | Workflow        | Opens the workflow human-in-the-loop response modal                                                                                                                                                    |
| `JumpToAgent`         | Agent/workflow  | Jumps to the matching Agents-tab row, revealing it first like the Node Finder: expands collapsed folds, grouping banners, and panels; shows `I`-hidden rows; clears a hiding Agents query with a toast |
| `JumpToPatch`         | Sync/workflow   | Jumps to the referenced Patch on the Patches sub-tab                                                                                                                                                   |
| `JumpToMentorReview`  | Mentors         | Jumps to the Patch and opens mentor review output when available                                                                                                                                       |
| `LaunchApproval`      | Agent           | Opens the launch approval modal for an agent-requested launch                                                                                                                                          |
| `OpenToolRun`         | Tool run        | Selects the settled run's Agents-tab node with its ⚒ Runs card active and the run's block selected, or opens Admin Center → Tools focused on the run                                                   |
| `PlanApproval`        | Agent           | Opens the plan approval modal                                                                                                                                                                          |
| `RemoteAttention`     | Remote machine  | Opens the remote question or gate modal and submits to the owning machine                                                                                                                              |
| `SudoRequest`         | Agent           | Opens the [sudo review modal](../automation/sudo.md#review-ux); approving runs in a terminal                                                                                                    |
| `Tmux`                | External bridge | Runs `tm <workspace-name>` for the notification's `action_data.workspace_dir`                                                                                                                          |
| `UserQuestion`        | Agent           | Opens the structured user-question response modal                                                                                                                                                      |
| `ViewErrorReport`     | Axe/agent       | Opens `action_data.error_report_path`, or the first attached file, in `$EDITOR`                                                                                                                        |

The axe `error_digest` job creates `ViewErrorReport` notifications whose grouped digest
files live under `~/.sase/axe/error_digests/digest_<timestamp>.txt`. Each digest names
the true total, one line per cause, and the coverage interval. Missing files degrade
gracefully. User-agent failures can use the same action for their own attached error
reports.

The custom-gate modal is headed by the decision, then the gate's chip, kind, sender, and
the agent that filed it. The request ID is in the debug view (`d`). Below come the notes,
[laid out from a few text conventions](#gate-notes), beside the verified preview when
there is one. The Decision column holds one icon-led button per terminal choice and
checkboxes for that choice's independently selectable add-on commands. It holds those
controls only; an option that declares
typed input wears a dim `✎ n inputs` badge and collects those values in the dedicated
input panel instead (see [Remapping Gate Modal Keys](global-controls.md#remapping-gate-modal-keys)).
Required feedback also opens that panel, whose submit stays blocked until non-empty text
is present; optional feedback still answers in one keystroke and is attached by pressing
`i` first, and disabled feedback shows no note field at all. Unsupported future actions
produce a warning instead of silently doing nothing.

Custom gates and neutral HITL gates execute through the shared hash-verifying gate
executor. sase's TUI schedules the terminal command and each selected add-on through the
tracked proc queue, streams live stdout/stderr to the proc, shows each command as a
reporter phase, and refreshes the inbox when the proc completes. Older HITL bundles
retain the direct response-file fallback; see
[TUI migration notes](../upgrading/tui.md#hitl-and-launch-request-fallbacks).

### Toast Notifications

Each newly-arrived notification produces a short toast in the TUI. The toast text is
derived per-action type (plan, question, HITL, axe error, Patch sync, agent update) so
the message previews the actual event rather than a generic "N new notification(s)"
line. Severity is also picked per type: plans, questions, and HITL render as warnings;
axe errors (and sync failures) render as errors; everything else renders as information.

New tale, epic, and legend reviews appear as priority inbox rows with warning
toasts. A legend uses the `EpicApproval` action, with a 📜 icon and a `[legend]`
badge. The default tmux bell sounds three short beeps on arrival and again when
a snoozed review resurfaces. Already-answered reviews found while polling and the
handoff after approval stay silent.

These are defaults.
[`ace.notification_rules`](../automation/notifications.md#delivery-rules) can
suppress a toast or replace the bell with a sound file or silence for any notification,
including snooze-expiry reminders; rows whose toast is suppressed are left out of the
grouped-toast count.

When more than 3 notifications arrive in the same poll tick, per-notification toasts are
consolidated into one grouped toast per severity bucket (e.g.,
`2 warnings: 1 tale, 1 question`). Ordering is urgency-first: errors, then warnings,
then information. Silent notifications are excluded from this pipeline entirely.

Agent completion and failure toasts include the `%id`-set agent name with an `@` prefix
when present (e.g., `CLAUDE(opus) @sase-q.land completed: ace(run)-...`); anonymous
agents (no `agent_name`) keep the prior format.

### User-question copy panel

Inside the user-question response modal, `y` opens the copy panel for the current
question. A **snippet** is a value the agent explicitly supplies for copying; these
values appear under `SNIPPETS`. `QUESTION` contains the current question text, the
highlighted option, and a Q&A export of the **bundle** (all questions in this request).
The export includes the current answer selections and global note, even before
submission.

The preview shows up to six lines of the highlighted value, or three in a compact
layout, with a count of remaining lines. The clipboard receives the complete copy
value even when its row or preview is shortened.

The question pane shows these cues before the copy panel opens:

| Cue | Meaning |
| --- | --- |
| Teal chip | An agent-declared snippet occurs verbatim in the question text |
| Green chip | That snippet has been copied |
| Inline code styling | Single-backtick spans (the backticks dim; the code sits on a muted well). Fenced-block fence lines dim; fence content stays unstyled |
| Copy shelf | Every declared snippet, in declared order, with its key pill, optional label, and verbatim value. Click a card or press its key to copy |
| `k/N copied` or `✓ all copied` | Progress on the shelf subtitle; malformed stored entries add an unavailable count |

Declared snippets that are not in the prose still appear on the Copy shelf, so no
copiable value is hidden. Shelf pills for snippets 1–10 read `1`…`9`, `0`. Pills for
snippets 11–20 read `yb`, `yc`, … because bare letters collide with modal keys.
Pressing a digit with no snippet behind it does nothing. A successful copy (from a
digit, a click, or the `y` panel) marks the card and flashes it green briefly. Clicking
a card returns focus to the options list.

Snippet and detected-value rows gain a `✓` after clipboard delivery succeeds. Progress
is tracked by copied text across the bundle for the life of the TUI process; identical
values in different questions share a checkmark. The panel initially selects the first
uncopied declared snippet for the current question, or Q&A when none remain.

Choosing a copy row closes the panel and returns to the question. From the form, press
a digit to copy that snippet without opening the panel. To paste several snippets
separately, copy one, paste it into its destination, then copy the next. Copying
changes neither the answers nor the question's submission state. Copying question text,
an option, or Q&A does not mark snippets as copied.

The dim `FOUND IN TEXT` section offers up to five detected values from inline or fenced
code, URLs containing `://`, and syntactically valid
[SASE artifact references](../artifact-references.md). It omits duplicates and values
already declared for this question, and does not detect bare paths outside code.
Detected rows receive keys after the declared snippets and can be copied individually.
They do not add to this question's snippet count or copy-all action, and are not appended
to the Q&A export's **Copyable items** list; their original text remains in the exported
question.

These keys apply inside the copy panel. From the question form, `yy` means press `y`
to open the panel, then `y` again to copy Q&A. Bare digits on the form copy the matching
declared snippet without opening the panel.

| Key                                 | Copies                                                      |
| ----------------------------------- | ----------------------------------------------------------- |
| `1`–`9`, `0` (from the question form) | the matching declared snippet 1–10, exactly               |
| `1`–`9`, `0`, then `b`…`z`*         | one declared snippet or detected value, exactly              |
| `a` (2 or more declared snippets)   | all declared snippets for this question, joined with a newline; internal line breaks are preserved |
| `t`                                 | the question text                                           |
| `o`                                 | the highlighted option's label and description, whether selected or not (disabled on `Other…` or no options) |
| `y`                                 | all questions and current answers as Markdown, including declared copyable items |
| `Enter` / click                     | the highlighted row                                         |
| `j`/`k`, `↑`/`↓`, `ctrl+n`/`ctrl+p` | move                                                        |
| `q` / `Esc`                         | close; nothing is copied and the form is untouched          |

\* Snippet keys skip `a j k o q t y`. Pressing `y` while typing an `Other` answer, a
global note, or while the app's `%` copy mode is active types or forwards `y` instead
of opening the panel.

### Gate notes

A gate's notes are plain strings. The custom-gate modal and the inbox pane show every
character as written and use a few conventions for layout. Telegram, mobile, and the CLI
show the same text without it.

| Write this                                         | The TUI shows                                          |
| -------------------------------------------------- | ------------------------------------------------------ |
| Separate notes                                     | Paragraphs with a blank row between them               |
| `Safety: …` at the start of a note                 | A highlighted label of up to 48 characters             |
| Two or more `Label: value` lines in one note       | Aligned columns; labels are at most 24 characters      |
| `- item`, `* item`, `• item`, `1. step`, `1) step` | A hanging indent; bullets in adjacent notes stay close |
| `` `code` `` and closed fences                     | Code, with dim backticks and fence lines               |
| `**strong**` on one line                           | Bold text with dim asterisks                           |

Long commit hashes are dim. Other Markdown and markup stays literal, so `<branch>` and
`[x]` are never dropped. `/sase_gate` teaches agents to write notes this way.

### Gate copy panel

Inside the custom-gate modal, `y` opens a copy panel for that gate. The same modal
reviews custom, task-triage, bead-snooze, flag-triage, stale-bead cleanup, and
required-plugin gates, so all six kinds have it. Copying never answers or cancels the
gate: the highlighted decision, toggled add-ons, typed note, and scroll position are
unchanged when the panel closes.

`SNIPPETS` lists the values the author of a custom gate
[declared for copying](../automation/notification-gates.md#copy-items-in-custom-gates),
in the author's order. A malformed stored entry shows as unavailable.

`FOUND IN NOTES` lists up to five more values detected in the gate's notes, using the
same rules as `FOUND IN TEXT` on a question. The author of the gate does not have to do
anything for them to appear, and a declared value is not repeated. Values are not looked
for in the preview document.

The gate marks these values before the panel opens. The characters shown never change:

| Cue                           | Meaning                                                            |
| ----------------------------- | ------------------------------------------------------------------ |
| Teal chip                     | A declared snippet occurs in the notes                             |
| Underlined, with a faint tint | A value found in the notes                                         |
| Green chip                    | That value has been copied                                         |
| `Copy · 2 snippets · 3 found · y` | What the panel offers. Click it to open the panel              |
| Snippet list                  | Every declared snippet with its panel keys, such as `y1`. Click one to copy it |

A value is not marked inside a longer word or where it overlaps another marked value, but
it keeps its row in the panel. With no value the `Copy` line is hidden, and `y` still opens
the panel for the notes. The snippet list appears only when the author declared snippets.
Clicking a snippet leaves the highlighted decision and scroll position alone.

| Key inside the panel                | Copies                                                      |
| ----------------------------------- | ----------------------------------------------------------- |
| `1`–`9`, `0`, then `b`…`z`*         | one snippet or found value, exactly; snippets come first    |
| `a` (2 or more snippets)            | all snippets, joined with newlines                          |
| `t`                                 | the notes as shown, joined with newlines                    |
| `p`                                 | the preview document, when the gate has one                 |
| `Enter` / click                     | the highlighted row; the panel starts on the first uncopied snippet, or on the notes |
| `j`/`k`, `↑`/`↓`, `ctrl+n`/`ctrl+p` | move                                                        |
| `q` / `Esc`                         | close; nothing is copied and the gate keeps waiting         |

\* Value keys skip `a j k o p q t y`.

**Copy keys work only inside the panel.** On the gate itself `1`–`9` submit a decision,
so press `y` first, every time.

`p` copies the current text after an accepted edit. It is disabled, with the reason in
its row, when the preview was cut at 128 KiB, could not be read, or contains invalid
UTF-8, so a partial document is never copied as if it were whole. Snippets and found
values gain a `✓` in the panel once copied, for the life of the TUI process. The notes
and the snippet list show the same progress, also after the gate is reopened.

A gate action that asks for `y` is given another key, which its button and the footer
show. If [`ace.keymaps.gate`](global-controls.md#remapping-gate-modal-keys) binds `y` to
a gate control, that binding wins: the `y` hints disappear, and the `Copy` line and the
snippet list still work with a click. While the app's `%` copy mode is active, `y` goes to
the app.

### Copy keys on other gates

Every gate kind has a `y` key. These gates have their own modals, so `y` fits what each
one shows. It never answers the gate, and in `%` copy mode it goes to the app.

| Gate                                                               | What `y` does                                                |
| ------------------------------------------------------------------ | ------------------------------------------------------------ |
| [Sudo](../automation/sudo.md#review-ux)                            | opens the copy panel with one full command per row           |
| [Launch](agent-workflows.md#launch-approval)                       | copies the launch preview file exactly as written            |
| HITL                                                               | copies the text under **Output**, without any attached files |
| [Plan and epic plan](agent-workflows.md#plan-approval-keybindings) | copies the plan path; `Y` copies the plan                    |
| Question                                                           | opens the [question copy panel](#user-question-copy-panel)   |

A sudo row is the complete command, including any part the checklist cuts off, labeled
with its reviewed command id. It is the command only: the reviewed directory,
environment, and user are not part of it. The panel starts on the first command not yet
copied, and copying does not change which commands are selected. In the feedback box `y`
is typed as usual.

When a launch preview is missing, unreadable, empty, or not valid UTF-8, `y` shows a
warning and copies nothing. On launch and HITL gates `y` copies at once, so a following
`Enter` approves the launch or accepts the step.

## Related

- [TUI hub](index.md) — all TUI reference pages.
- [Notifications](../automation/notifications.md) — notification types, tags, and CLI.
- [Global controls](global-controls.md) — keys, palette, command line, refresh.
- [TUI migration notes](../upgrading/tui.md) — HITL response-file fallback.
