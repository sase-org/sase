---
title: "Integration APIs"
description:
  "SASE exposes a small set of Python helpers for external plugins, chat clients, mobile
  clients, and editor integrations."
---

# Integration APIs

SASE exposes a small set of Python helpers for external plugins, chat clients, mobile
clients, and editor integrations. These APIs live under `sase.integrations` when they
are meant for integration-facing use, or under the subsystem package when they are
already part of an existing provider contract. Externally consumed public symbols use
`# symvision: <repo-uri>` pragmas so unused-code tooling validates them against the
tracked files of the consuming repository.

For editor setup and user-facing behavior, start with the
[editor integration guide](../reference/integrations/editor.md). This page focuses on
the integration-facing Python and bridge contracts.

## Patch Macro Tags

`sase.integrations.changespec_tags.list_changespec_macro_tags()` is the legacy-named
helper that returns copyable VCS macro references for active Patches. A Patch is SASE's
stored record for a change list or pull request, and a macro tag is the
`#workflow:target` reference that launches an agent in that workspace. This helper is
intended for plugins and editors that need to show a picker of targets such as
`#gh:my_change` or `#git:local_branch`.

```python
from sase.integrations.changespec_tags import list_changespec_macro_tags

listing = list_changespec_macro_tags(project="sase")
for entry in listing.entries:
    print(entry.project, entry.name, entry.status, entry.workflow_type, entry.tag)

if listing.skipped:
    print("Some Patches could not be tagged:", listing.skipped)
```

The optional `project` argument is an exact project-name filter. Terminal Patches are
excluded after normalizing workspace/status suffixes, so `Submitted`, `Archived`, and
`Reverted` entries are not returned. Results are sorted deterministically by project,
Patch name, and normalized status.

The helper uses the same enabled-project default as normal Patch discovery. Disabled
projects are omitted from the broad list. The mobile helper bridge wraps explicit
disabled-project tag requests with a partial-success warning telling the caller to
enable the project before launching new work.

Each entry in `listing.entries` has:

| Field           | Description                                                        |
| --------------- | ------------------------------------------------------------------ |
| `project`       | Parsed project basename                                            |
| `name`          | Patch `NAME`                                                       |
| `status`        | Normalized non-terminal status                                     |
| `workflow_type` | Detected registered workspace workflow type, such as `git` or `gh` |
| `tag`           | Copyable macro target in `#{workflow_type}:{name}` form            |

If workspace workflow detection fails for an entry, that Patch is omitted and a
human-readable message is appended to `listing.skipped`. This lets callers still show
the rest of the list while surfacing degraded entries.

Source: `src/sase/integrations/changespec_tags.py`

## Agent Status Groups

`sase.integrations.agent_status_groups` exposes the same status-bucketing semantics used
by sase's TUI Agents tab for external chat or editor surfaces that want a compact
running-agent summary.

```python
from sase.agent.running import list_all_agents
from sase.integrations.agent_status_groups import group_agent_statuses, status_bucket_header

for group in group_agent_statuses(list_all_agents()):
    print(status_bucket_header(group.bucket, len(group.agents)))
    for agent in group.agents:
        print(" ", agent.name, agent.status)
```

Buckets are emitted in sase's TUI display order and empty buckets are omitted. Each
returned `AgentStatusGroup` contains the bucket label and the running-agent records
assigned to that bucket.

| Bucket     | Meaning                                                                            |
| ---------- | ---------------------------------------------------------------------------------- |
| `Stopped`  | User-facing blockers: pending `PLAN`, `TALE`, or `EPIC` reviews and `QUESTION`.    |
| `Failed`   | Terminal failure statuses (`FAILED...`).                                           |
| `Starting` | `STARTING` agents whose launch is still being set up.                              |
| `Running`  | Active execution, including `PLAN APPROVED`, `ANSWERED`, and unrecognized actives. |
| `Queued`   | `QUEUED` agents parked at the runner-slot admission gate.                          |
| `Waiting`  | `WAITING` agents with timer/dependency progress.                                   |
| `Done`     | Terminal success/plan handoff states, including `STOPPED` repeat-chain slots.      |

Source: `src/sase/integrations/agent_status_groups.py`,
`src/sase/agent/status_buckets.py`

## Agent List Entries

`sase.integrations.agent_list_entries.agent_list_entries()` returns a richer
presentation-neutral projection for surfaces that need more than the compact
`sase agent list -j` schema. It is intended for plugins, chat clients, and future UI
surfaces that want one row model for running and recent agents without importing sase's
TUI internals.

```python
from sase.integrations.agent_list_entries import agent_list_entries

for entry in agent_list_entries(include_recent=True, project="sase"):
    print(entry.status_glyph, entry.name, entry.status_bucket, entry.provider_badge)
    if entry.wait.has_wait:
        print("waiting for", entry.wait.wait_for, entry.wait.remaining_seconds)
```

By default the helper returns active agents. `include_recent=True` includes recently
completed `DONE` and `FAILED` rows using the same cap as `sase agent list -a`; `project`
filters by exact project key after projection. Each `AgentListEntry` includes the basic
CLI fields plus status bucket/glyph, provider and VCS display labels, retry and wait
metadata, session role, parent, tribe, bead and Patch names, direct-child counts, output
variables, artifact and commit counts, and error text when available. Output-variable
values retain their JSON scalar, list, and map shapes, so integrations should not coerce
containers to strings before rendering or transport. The nested wait/retry/children
objects are frozen dataclasses, not raw JSON; bridge commands should convert them into
their own wire shape.

Every live runner-slot waiter is promoted in memory from the scan-level `WAITING` state
to `QUEUED`; the status is never persisted. `entry.wait.runner_slot_queue_position` and
`runner_slot_queue_size` describe the same set in capacity-aware display order:
currently eligible waiters first, then parked waiters by the threshold that opens
soonest, with lower `wait_priority` and `slot_requested_at` FIFO preserved inside each
group. The same `wait` object carries the capacity picture behind that order
(`runner_occupied_capacity`, `runner_effective_limit`, `runner_admission_limit`, and
`runner_capacity_blockers`) and, when a `%hold` barrier is parking the agent, `held_by`
and `hold_expires_at` (epoch seconds, when the hold has an expiry).

Epic-follow waits expose `wait_for_epics_of` as the targets whose launched epics should
be followed, and `epic_follows` as persisted per-target stages on the same `wait`
object. Each stage dict has `target`, `state` (`launching`, `following`, or `blocked`),
`epic_ids`, `added_bead_ids` (bead-closure conditions added for those epics), `members`,
`since` (one epoch-seconds value), `reason`, `detail`, `resume_command`, and
`skipped_epic_ids`. The states that park the waiter on the follow itself are `launching`
and `blocked`. Once the state is `following`, the waiter stays parked through the
ordinary bead waits those epics added. `entry.wait.has_wait` stays false when only
`wait_for_epics_of` and `epic_follows` are set, so read those fields directly. The
sample above checks `has_wait` and will not show an epic-only follow. Use these fields
alongside `wait_for_beads` to explain why a completed agent's dependent still waits. The
shared phrasing helpers live in `sase.core.wait_epic_follow_view`; see
[Agent Names, Waits, and Queue Admission](../reference/macros/directive-launch.md#agent-names-waits-and-queue-admission)
for scheduling semantics.

Source: `src/sase/integrations/agent_list_entries.py`,
`src/sase/integrations/provider_badges.py`

## Usage Windows

`sase.integrations.usage_windows.usage_windows_report()` returns every usage window for
the user's configured LLM providers without applying the TUI header's
`usage_metrics.indicator` always/never/threshold policy. A provider is configured when
`eligible_usage_providers()` selects it: registered, able to probe usage, with a ready
CLI, referenced by the model config, explicitly enabled, or backed by a local credential
file declared in its auth metadata, and not disabled under
`llm_provider.usage_metrics.providers`.

```python
from sase.integrations.usage_windows import (
    request_usage_windows_refresh,
    resolve_usage_provider,
    usage_windows_report,
)

report = usage_windows_report()
for provider in report.providers:
    print(provider.display_name, provider.status_label)
    for window in provider.windows:
        print(" ", window.key, window.remaining_text, window.reset_state)

key = resolve_usage_provider("antigravity")
if key is not None:
    filtered = usage_windows_report((key,))
    refresh = request_usage_windows_refresh((key,))
    print(refresh.summary)
```

Each `UsageWindowRow` has:

| Field                 | Description                                                    |
| --------------------- | -------------------------------------------------------------- | ------------ | ------------- | ----------------- | -------------------- |
| `key`                 | Snapshot window key                                            |
| `label`               | Vendor label, falling back to key                              |
| `period`              | `session` \\                                                   | `weekly` \\  | `monthly` \\  | `duration` \\     | `unknown`            |
| `duration_seconds`    | Period length for `duration` windows, else `None`              |
| `scope`               | `all_models` \\                                                | `product` \\ | `models` \\   | `model_family` \\ | `unknown`            |
| `scope_family`        | Family name for `model_family` scopes                          |
| `scope_models`        | Short aliases via `model_short_alias_map()`                    |
| `scope_vendor_label`  | Vendor label for `unknown` scopes                              |
| `used_percent`        | Core-classified used percentage                                |
| `remaining_percent`   | Clamped 0..100 remaining percentage                            |
| `remaining_text`      | Core `provider_usage_format_remaining_text`, e.g. `"62% left"` |
| `exceeded_by_percent` | Over-limit amount, else `None`                                 |
| `resets_at`           | Reset epoch seconds, else `None`                               |
| `reset_state`         | `future` \\                                                    | `passed` \\  | `unknown`     |
| `seconds_until_reset` | Seconds until reset, else `None`                               |
| `freshness`           | `fresh` \\                                                     | `stale` \\   | `unknown`     |
| `age_seconds`         | Observation age in seconds                                     |
| `vendor_state`        | Raw vendor state                                               |
| `attention`           | Core `display_attention`: `none` \\                            | `low` \\     | `very_low` \\ | `rejected` \\     | `collection_problem` |

The projection uses a select-everything indicator config
(`{"enabled": True, "default": "always", "weekly_all": "always"}`), so a window hidden
from the TUI header by an indicator policy (for example Muse's 5-hour session with
`never`) is still returned here. Status and retry labels reuse the existing
`sase.llm_provider.usage.presentation` helpers, keeping `/usage` numerically identical
to `sase usage list` and the TUI. Callers catch `ProviderUsageStateError` and `OSError`
from `usage_windows_report()` and render the store-unreadable state.

Source: `src/sase/integrations/usage_windows.py`,
`src/sase/integrations/_usage_windows_models.py`

## Bead Changes

An integration that carries a person's changes into a bead says who each write comes
from, and can then ask how far a change got. What an agent has to read is described in
[Bead changes](../reference/work-units/bead-changes.md).

```python
from sase.bead.changes import bead_event_origin
from sase.bead.changes.followers import bead_readers
from sase.bead.cli_common import bead_store_mutation

with bead_store_mutation(cwd=checkout) as mutation:
    project = mutation.project
    fields = {**project.show(bead_id).task_type_fields, "report": new_text}
    with bead_event_origin("host"):
        project.update(bead_id, task_type_fields=fields)
    with bead_event_origin("bridge"):
        note_id = project.append_note(bead_id, "The report changed").notes[-1].id
    mutation.commit(f"chore(beads): update {bead_id}")
    beads_dir = project.beads_dir

readers = bead_readers(bead_id)
delivery = readers.deliveries(beads_dir, [note_id])[note_id]
```

A `host` write never reminds an agent, and a `bridge` write reminds it once. The example
therefore replaces the text and sends one reminder, in one commit. Only fields that the
task type marks [`mutable`](plugin-api.md#task-type-plugins) can change. With
`no_push=True`, push the store yourself and then call
`sase.bead.changes.signals.publish_changes(beads_dir, [bead_id])`, or a running agent
may not notice the change.

`bead_readers(bead_id)` includes every tracked owner and follower on this machine. Its
`records` are pairs of `(name, record)` sorted by name. Each `record.role` is `owner` or
`follower`. Older records count as owners. A follower only has to read changes made by
people, so it is not listed for a change that another agent made.

`deliveries()` takes bead event IDs, such as a new note's ID, and returns one
`ChangeDelivery` per ID.

| Field          | Description                                                                       |
| -------------- | --------------------------------------------------------------------------------- |
| `change_id`    | The ID you asked about                                                            |
| `saved`        | Whether this clone of the store has the change                                    |
| `agents`       | An `AgentDelivery` for each agent that has to read the change, sorted by name     |
| `started_with` | Names of agents that started after the change, so their bead already contained it |

Each `AgentDelivery` has the `agent` name, its `role`, a `step`, and `read_at`, the time
of the read when the step is `read`. The steps are `saved`, `shown`, `read`, and
`too_late`, with the meanings listed under
[Delivery steps](../reference/work-units/bead-changes.md#delivery-steps).

When reporting whether the owner read a change, count only owners in both `agents` and
`started_with`. Look up the names in `started_with` in `readers.records`. The older
plugin API `bead_followers(bead_id)` limits both lists to owners for you.

If `agents` and `started_with` are both empty, no agent on this machine has the change
to read. The records are local, so ask on the machine that runs the agent. A finished
agent stays listed. Unlike `sase bead show`, the call raises when the store or the
records cannot be read, so a failed look is never mistaken for an unread change.

To list who follows a bead and what each agent did, use the view behind
`sase bead show`:

```python
from sase.bead.followers import load_followers

view = load_followers(project.show(bead_id), viewer=None, beads_dir=beads_dir)
rows = view.to_wire()
```

`viewer=None` stands for a person and hides nothing. The rows have the fields listed
under [Followers](../reference/work-units/bead-cli-inspection.md#followers), and include
the contributions saved on the bead. This call does not raise for unreadable records: it
logs the problem and returns no rows.

Source: `src/sase/bead/changes/followers.py` and `src/sase/bead/followers.py`

## Swarm Owner Check

Plugins that record a task return or answer on a bead (such as `sase bob answer`) can
reuse SASE's recorded-owner guard through `sase.bead.swarm_owner.swarm_owner_refusal()`:

```python
from sase.bead.swarm_owner import swarm_owner_refusal

refusal = swarm_owner_refusal(bead_id)
if refusal is not None:
    raise RuntimeError(refusal)
```

The helper reads only the calling run's own `agent_meta.json` (resolved from
`artifacts_dir`, `SASE_CLOSE_RECOVERY_ARTIFACTS_DIR`, or `SASE_ARTIFACTS_DIR`). It
returns `None` when the caller is allowed — outside a run, without a recorded
`swarm_owner`, launched for a different bead, or running as the recorded owner
(including its later session turns and retries) — and returns the exact refusal sentence
naming the caller, bead, and owner otherwise.

Source: `src/sase/bead/swarm_owner.py`

## Durable Procs

Plugins and host integrations can submit supervised work through `sase.procs`. Use
`submit_proc()` for every new durable command submission. Pass `session_id=None` when no
interactive session should own the work:

```python
from pathlib import Path

from sase.procs import (
    COMMAND_PROC_KIND,
    read_procs,
    submit_proc,
)

proc = submit_proc(
    ["python", "-m", "my_plugin.worker"],
    label="Refresh external catalog",
    cwd=Path.cwd(),
    origin="my-plugin",
    project="sase",
    session_id=None,
    tags=("catalog", "refresh"),
)

assert proc.kind == COMMAND_PROC_KIND
assert proc.session_id is None
command_rows = read_procs(kind=COMMAND_PROC_KIND)
```

`submit_proc()` validates a non-empty argument vector and an existing working directory,
appends a durable `pending` row, then starts the supervisor. The supervisor owns the
child process group, captures combined stdout/stderr, and writes the terminal status.
`session_id=None` records an unattributed command row even when called from a live
sase's TUI process. That makes it visible in every session's default Procs scope and
adds the active proc to every live sase's TUI session's top-bar `bg:` count.

The legacy `submit_detached_proc()` compatibility wrapper is still importable for old
integrations, but new code should call `submit_proc(..., session_id=None)`. The wrapper
now writes an unattributed `command` row rather than a new `detached` row.

`read_procs()` and `filter_procs()` accept `kind=` as one string or a collection. Public
constants are `COMMAND_PROC_KIND`, `TUI_PROC_KIND`, `DETACHED_PROC_KIND`, and
`PROC_KINDS`; status filters have the same one-or-many shape. Use `wait_for_proc()` to
stream retained log lines and await completion, or `kill_proc()` to terminate the
supervised process group. Active `command` rows and historical `detached` rows with no
supervisor PID are allowed a 60-second startup grace period, then reconciled to `error`;
`tui` rows are owned by the mirroring TUI and are not treated as supervisor orphans.

A proc row can also carry an optional `service` block, exposed as `Proc.service` (a
`ProcServiceBlock`) when the row was started as a service run. The block records an
optional service `name`, a `mode` of `daemon` or `oneshot`, and a `source` of `builtin`,
`plugin`, `user`, or `transient`; the names `gateway` and `scheduler` are reserved for
built-in services. `Proc.is_service` and `Proc.service_name` are shorthand readers, and
the Admin Center Procs query accepts `service` and `svc:<name>`. Rows without the block
read as `service=None`, so existing consumers are unaffected.

The storage model, CLI inspection commands, retention, and sase's TUI rendering are
documented under [Durable Procs](../reference/tui/procs-tab.md#durable-procs).

Source: `src/sase/procs/__init__.py`, `src/sase/procs/runner.py`,
`src/sase/procs/store.py`

## Mobile Notification Bridge

`sase.integrations.mobile_notifications` is the stable host-side facade used by the Rust
mobile gateway to expose the local notification inbox to mobile clients. External
callers should import from this facade only; the
`sase.integrations._mobile_notification_*` modules hold the split implementation and are
internal.

```python
from sase.integrations.mobile_notifications import (
    build_mobile_attachment_manifests,
    execute_mobile_custom_gate_action,
    execute_mobile_hitl_action,
    execute_mobile_plan_action,
    execute_mobile_question_action,
    read_mobile_notification_snapshot,
    resolve_mobile_notification_detail,
)

snapshot = read_mobile_notification_snapshot(unread_only=True, limit=25)
if snapshot.rows:
    detail = resolve_mobile_notification_detail(snapshot.rows[0].id)
else:
    detail = None

if detail:
    attachments = build_mobile_attachment_manifests(detail)
    print(detail.action, detail.action_state, [item.display_name for item in attachments])

result = execute_mobile_plan_action("abcdef12", "approve", commit_plan=True, run_coder=False)
print(result.notification_id, result.response_file)

hitl_result = execute_mobile_hitl_action("12345678", "continue")
question_result = execute_mobile_question_action("87654321", "answer", custom_answer="Use the default.")
gate_result = execute_mobile_custom_gate_action(
    "c0ffee12",
    "proceed",
    extra_ids=("audit", "verify"),
    feedback="Approved from mobile",
)
print(hitl_result.message, question_result.message, gate_result.message)
```

Snapshot reads project notifications into mobile-safe rows with display paths, host
paths, action state, read/dismissed state, mute/snooze state, resurface time, and
priority counts. They are current-state reads: any due snooze is expired atomically
before projection, and the reported `expired_ids` name the rows that made the transition
on this read. Ordering, `limit`, and `newer_than` all use the `(activity_at, id)` cursor
described in the
[notifications reference](../reference/automation/notifications.md#activity-ordering),
so a resurfaced old notification appears on the first bounded page and crosses a
`newer_than` cursor taken before it resurfaced, while `timestamp` still reports the
original sent time. Detail reads include dismissed and silent rows so clients can
rebuild local state after an event-stream resync. Action helpers resolve exact IDs or
unique prefixes, write the corresponding response JSON once, and run best-effort host
side effects. The facade supports plan approvals, workflow human-in-the-loop actions,
user-question answers, and custom gates. Custom-gate details project each choice's id,
label, icon, feedback mode, and ordered add-ons; submissions carry only the choice id,
selected add-on ids, and feedback and then run through the same hash-verified executor
as sase's TUI and Telegram. Action failures raise `MobilePlanActionError` with
deterministic `code` and `target` fields for duplicate, stale, ambiguous, unsupported,
missing, and invalid requests.

Source: `src/sase/integrations/mobile_notifications.py`

## Notification Transport Registration

`sase.notifications.pending_actions` is the shared host store for actionable
notifications (plan and launch approvals, custom gates, human-in-the-loop, and user
questions). Notification transports such as the sase-telegram plugin register the
message they sent for an action so cross-surface cleanup can later dismiss it. After
delivering an actionable notification, a transport calls `merge_transport_record` to
attach its transport-owned data (e.g. `chat_id` and `message_id`) to the existing action
entry:

```python
from sase.notifications.pending_actions import merge_transport_record

merge_transport_record(
    notification.id,
    "telegram",
    {"chat_id": chat_id, "message_id": message_id},
)
```

The record is keyed by full notification id or unique prefix and replaces any prior
record for the same transport. When an action is resolved outside the transport — for
example an auto-approved `%auto` plan, or a plan handled in the TUI, CLI, or mobile
bridge — core marks the entry `already_handled`. Transports read the store with their
legacy records merged in and remove the inline keyboard for any handled, stale, or
missing-target action they still hold. The call is best-effort from the transport's
point of view: a failure must not block the legacy callback path.

Source: `src/sase/notifications/pending_actions.py`

## Mobile Agent And Helper Bridges

`sase.integrations.mobile_agents` and `sase.integrations.mobile_helpers` are stable
facades for the workstation-hosted mobile gateway bridge commands. The Rust gateway
invokes them through fixed JSON-over-stdin operations rather than exposing a generic
shell, cwd, environment, or filesystem API to mobile clients.

Agent bridge operations cover `list-agents`, `resume-options`, `launch-text`,
`launch-image`, `kill-agent`, and `retry-agent`. Launch requests may name a known SASE
project or use normal SASE prompt refs for VCS context; Android and other mobile clients
must not send host paths. Image launches store uploads under SASE-owned gateway state,
then inject the saved path into the agent prompt. Launch, kill, retry, upload, and
per-device project context metadata lives under `<sase_home>/mobile_gateway/`.

Helper bridge operations cover legacy-stable `changespec-tags`, `macro-catalog`,
`beads-list`, `beads-show`, `update-start`, and `update-status`. Patch, macro, and bead
helpers are read-only. The only mutating helper operation is `update-start`, which
starts the built-in SASE update worker and reports status through structured polling.
Bead helper reads are project-scoped rather than active-checkout-scoped: for each
requested project they read one canonical store, `sdd/beads/` in in-tree mode, the
primary workspace's `.sase/sdd/beads/` clone in local/legacy separate-repo mode, or the
root of the primary `--beads` clone for schema-3 split storage. Schema-2 split records
retain `beads/` in the primary `--plans` clone. Normal `sase bead` commands launched
from a numbered workspace can still write that workspace's own sidecar clone.
`events/**` is canonical and `issues.jsonl` is a compatibility projection; helper reads
do not merge numbered sibling workspaces or legacy bead stores. The structured macro
catalog includes `definition_path` when the source can be resolved to a real file, so
mobile and editor clients can offer jump-to-definition without reverse-engineering
display paths.

Both `beads-list` and `beads-show` payloads expose canonical `patch_name` and
`patch_bug_id` fields while dual-writing `changespec_name` and `changespec_bug_id` for
compatibility. New clients should prefer the Patch-named fields.

All-known helper reads are lifecycle-aware and enumerate enabled projects by default.
Disabled projects are left out of broad Patch tag, macro catalog, and bead lists.
Explicit Patch tag and macro catalog requests for an disabled project report warnings in
the structured `result.warnings` / `result.skipped` fields where the bridge can still
return a partial result. Explicit bead requests resolve the requested project's
canonical bead store directly; the lifecycle filter only applies to the all-known bead
list.

Bridge commands read a JSON object from stdin and write a compact JSON object to stdout:

```bash
printf '{"schema_version":1,"project":"sase","limit":20}\n' | sase mobile helper-bridge changespec-tags
printf '{"schema_version":1,"project":"sase","limit":20}\n' | sase mobile agent-bridge list-agents
```

External callers should import from these facade modules only. The `_mobile_agent_*` and
`_mobile_helper_*` modules are private split implementations kept small for testability
and should not be imported by plugins or clients. The public HTTP route contract is
documented in [`docs/contribute/mobile-gateway-api.md`](mobile-gateway-api.md).

Source: `src/sase/integrations/mobile_agents.py`,
`src/sase/integrations/mobile_helpers.py`

## Editor Helper Bridge

`sase.integrations.editor_helpers` exposes an editor-branded helper bridge over fixed
JSON catalog operations. The current surface is:

```bash
printf '{"schema_version":1,"project":"sase"}\n' | sase editor helper-bridge macro-catalog
printf '{"schema_version":1,"project":"sase"}\n' | sase editor helper-bridge snippet-catalog
printf '{"schema_version":1}\n' | sase editor helper-bridge agent-catalog
printf '{"schema_version":1}\n' | sase editor helper-bridge finalizer-catalog
printf '{"schema_version":1,"workflow":"gh","namespace":"sase-org"}\n' \
  | sase editor helper-bridge vcs-repo-catalog
```

The `macro-catalog` operation returns the structured macro catalog, including insertion
metadata, typed inputs, source display fields, and `definition_path` for entries backed
by a resolvable file. The `snippet-catalog` operation returns the composed sase's TUI
Snipstop registry from read-only macro snippets plus user Snipstop `snippets` and
`scopes.sase` definitions, including the generated initial-capital aliases (`demo` →
`Demo`) so the registry matches sase's TUI, editor completion, and the native LSP
fallback. The `agent-catalog` operation returns cross-project active/recent agent rows,
de-duplicated by name, and additive `session`, `clan`, and `tribe` rows derived from the
same artifact snapshot. Ordinary rows carry `kind: agent`, except monitors, which use
`kind: monitor`. Group rows include member counts, while clan rows also include
`status`, which follows the Agents-tab clan rule: the only stopped member's status, then
the only running member's status when no member needs input or has failed, otherwise the
aggregate. The 20 most recently active session rows are enriched, when resolvable, with
associated plan or bead kind, structure, and title in `detail`, plus Markdown
`documentation` for goal, phase, or task context. Older and unresolved sessions retain
their member-count detail, and enrichment failures degrade safely; see
[Editor Integration: Helper Bridge](../reference/integrations/editor.md#helper-bridge)
for the full fallback ladder. The `finalizer-catalog` operation returns configured
`%final` completion rows from effective finalizer configuration, fail-closed on
malformed config, without loading provider code. The `vcs-repo-catalog` operation
returns provider-backed repository candidates for one VCS workflow and namespace,
including structured failure fields and a stale-cache flag. Its entry `ref` is the full
value to insert, not just the repository-name suffix. Editor integrations should use
this bridge or `sase lsp` instead of importing private catalog modules directly.

Source: `src/sase/integrations/editor_helpers.py`,
`src/sase/integrations/_editor_helper_agents.py`,
`src/sase/integrations/_editor_helper_finalizers.py`,
`src/sase/integrations/macro_lsp.py`, `src/sase/macro/vcs_repo_completion.py`

## Chat Update Worker

Chat integrations that need to update a SASE install can call
`sase.integrations.chat_install.start_chat_install_worker()`. The helper starts a
detached worker process and returns a chat-safe result object instead of blocking the
chat request on the full update. Poll with `read_chat_install_status()` when
`start_chat_install_worker()` returns a `job_id`.

```python
from sase.integrations.chat_install import read_chat_install_status, start_chat_install_worker

result = start_chat_install_worker()
print(result.status, result.message)
if result.log_path:
    print(result.log_path)

if result.job_id:
    status = read_chat_install_status(result.job_id)
    print(status.status, status.message)
```

The worker sequence is:

1. Acquire `~/.sase/chat_install/install.lock`; if another worker owns it, return
   `already_running`.
2. Run `sase update --json` with `chat_install.timeout_seconds`.
3. Parse the update JSON best-effort for a completion message such as
   `Already up to date.` or a package summary.
4. If the scheduler is not running afterward, request its `scheduler` service proc start
   through the service host (starting the host itself when it is down) and poll its proc
   state up to `chat_install.restart_attempts` times. `sase update` already restarts a
   running scheduler, so this step only starts one that is not running.
5. Write the completion record for polling clients.

`start_chat_install_worker()` returns `ChatInstallLaunchResult` with one of these launch
statuses: `already_running`, `launched`, or `launch_failed`.
`read_chat_install_status()` returns `running`, `succeeded`, `failed`, or `not_found`.
Worker logs live under `~/.sase/chat_install/logs/`. Configuration fields are documented
in
[`docs/reference/config/integrations-behavior.md`](../reference/config/integrations-behavior.md#chatinstall).
The API, config key, and state paths keep the `chat_install` name for compatibility, but
chat integrations should present this workflow to users as an update.

Source: `src/sase/integrations/chat_install.py`
