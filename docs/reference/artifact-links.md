---
title: "Artifact Links"
description: "Typed relationships between durable SASE artifacts."
---

# Artifact Links

Artifact links are typed relationships between SASE artifacts. They answer "why are
these durable records connected?" without overloading prompt citations, bead
dependencies, or free-text notes.

An **artifact** is any durable record addressable by an artifact reference: a plan,
research report, bead, completed agent, Patch, stitch, or indexed file. Each artifact
has a canonical `<kind>:<argument>` identity. An **artifact markdown file** is the
Markdown document or generated page where SASE renders that artifact's typed links.

## Relation Registry

The registry is closed. Use one of these slugs exactly:

| Relation       | Inverse          | Directed | Written by                                                           |
| -------------- | ---------------- | -------- | -------------------------------------------------------------------- |
| `cites`        | `cited-by`       | yes      | prompt references and structured header derivation                   |
| `read`         | `read-by`        | yes      | `sase artifact read`                                                 |
| `related`      | `related`        | no       | CLI / plan inlet; `RELATED:` migration                               |
| `supersedes`   | `superseded-by`  | yes      | CLI / plan inlet                                                     |
| `implements`   | `implemented-by` | yes      | CLI / plan inlet; plan, agent, and stitch projections                |
| `derives-from` | `derived-into`   | yes      | CLI / plan inlet; plan `research:` and research lineage derivation   |
| `produced-by`  | `produced`       | yes      | projected from a stitch's recorded agent or an epic's creating agent |
| `launched`     | `launched-by`    | yes      | projected from a configured job and its published agents             |
| `awaits`       | `awaited-by`     | yes      | projected from a published agent's `wait_for_beads`                  |

`blocks` and `depends-on` are reserved. Use `sase bead dep` for scheduling and blocking
relationships instead of storing those as artifact links.

Run `sase artifact link relation list` to inspect the closed registry, or
`sase artifact link relation show <slug>` for one relation's direction, positive and
negative examples, and recommended endpoint kinds. Both forms accept `-j/--json`.
Direction matters: the replacement **supersedes** the old artifact, a plan or agent
**implements** a bead, a stitch is **produced-by** an agent, a job **launched** an
agent, a waiting agent **awaits** a bead, and a derived report **derives-from** its
source. `related` is undirected. Only `related`, `supersedes`, `implements`, and
`derives-from` are writable by the CLI; `cites` and `read` are observational rows, while
`produced-by`, `launched`, and `awaits` are read-only projections from other durable
evidence.

## Commands

Create or update a deliberate link:

```bash
sase artifact link add <source-ref> <relation> <target-ref> "<why>"
```

The source is always explicit; it never defaults to the current agent. References may
include their prompt-only leading `@`. `<why>` must be one non-empty line of at most 240
characters. Repeating an identical edge is an `unchanged` success rather than a second
row.

List one artifact's neighborhood, or the current project's recent links:

```bash
sase artifact link list <ref> -d both
sase artifact link list -l 20 -R related
```

Without a reference, `list` shows the current project's newest 50 rows. With one, it
shows that artifact's neighborhood. `-d in|out|both`, `-R/--relation`, and `-o/--origin`
(`manual`, `migrated`, `prompt_ref`, `prompt_prose`, `read`, `derived`, or `projected`)
narrow it; `-l 0` is unlimited and `-j` emits a stable JSON array. The default
`--source index` reads the rebuildable machine-local aggregate and includes computed
projections. `--source store` recomputes rows from durable document and bead truth plus
pending event outbox entries, and excludes computed projections. Before the legacy
cutover is complete, that durable truth also includes the frozen document-sidecar
`links/` indexes; after cutover it comes from immutable events and bead records.

Ask SASE for write-free, hard-evidence suggestions before adding a deliberate edge:

```bash
sase artifact link suggest
sase artifact link suggest plan:202608/example.md -l 20
```

Suggestions come only from deterministic filename lineage, a shared bead or epic,
overlapping audited-read sets, or an audited read-log candidate. Existing persisted
links are excluded (`related` is compared in either direction). Each row names its
signal and evidence. This command never writes graph rows, companion files, or commits;
review a suggestion and use `link add` yourself when it expresses the intended meaning.

Remove links between a pair:

```bash
sase artifact link rm <source-ref> <target-ref>
sase artifact link rm <source-ref> <target-ref> -R implements
```

Read an artifact as context with an audited reason:

```bash
sase artifact read <ref> "<why you need this context>"
```

`read` strips leading frontmatter plus managed Links and Referenced By blocks before
printing Markdown. Inside a SASE agent run with an agent identity, it also records a
`read` edge from the agent to the artifact. Outside an agent run it still prints the
artifact and writes the audit row, but warns that no graph edge was recorded. A read of
another project's artifact (`-p <project>`) is audited without an edge too. `show`,
`path`, and `open` remain silent reads.

After the body, `read` prints a `Links:` footer to stderr with up to five one-hop
neighbors, semantic links first, followed by `(+N more)` when needed. Reading an
artifact that is the target of `supersedes` also emits a direct warning naming its
replacement.

`link add`, `link rm`, and `migrate-notes --apply` publish immutable operations. A
removal is a tombstone over the active operation IDs the command observed; it does not
delete history. The shared Rust reducer folds those operations into the current graph
rows that `link list` displays.

## Projected relationships

Some relationships are computed into the machine-local read model instead of being
stored as link sidecars:

- a published agent's `bead_id`, `epic_bead_id`, or `phase_bead_id` projects
  `agent:<name> implements bead:<id>`;
- a primary-repository commit with a `SASE_BEAD` trailer projects
  `stitch:<sha> implements bead:<id>`;
- a commit with a `SASE_AGENT` trailer (or legacy `AGENT`) projects
  `stitch:<sha> produced-by agent:<name>`; and
- a published agent's `created_epic_ids` (recorded by `sase bead work`) projects
  `bead:<epic> produced-by agent:<name>`, and an epic-tier plan bead whose `created_by`
  names an agent projects the same edge, so unpublished planners get the edge too; and
- a published job-agent name that resolves against the live AXE configuration projects
  `job:<routine>/<job> launched agent:<name>`; and
- a published agent's `wait_for_beads` (from `%wait(bead=<id>)`) projects
  `agent:<name> awaits bead:<id>`.

Projected rows carry `origin: projected` and a `created_by: projection:<rule>` marker.
They appear in `sase artifact link list`, `sase artifact doctor`, and sase's TUI
alongside durable links, but they are recomputed read-model data: `link rm` and sase's
TUI remove action cannot delete them. Change the durable source evidence instead, then
refresh or repair the aggregate. The health check compares the aggregate against both
durable sidecar truth and these expected projections.

## Rendering

SASE renders deliberate manual and migrated links near the top of the artifact markdown
file in a managed `## Links` table. Automatic prompt citations and audited reads render
at the bottom in `## Referenced By`.

When a prompt expands a document artifact reference, SASE may append up to five one-hop,
directed semantic neighbors as `(linked: …)`. Only `implements`, `derives-from`, and
`supersedes` participate; the expansion is never transitive, and it omits the broad
`related` relation plus observational `cites` / `read` rows.

Markdown document artifacts are their own artifact markdown file. Non-Markdown files use
a sibling `<stem>.md` companion created lazily on the first link. Beads, agents, and
Patches use generated pages, so agents should update their underlying stores with SASE
commands and never hand-edit those generated pages. Stitches have no page of their own;
links to a stitch render on the other artifact.

The Artifact cell of every Links and Referenced By row links to the artifact's hosted
page when one exists: plans, research and other sidecar documents, beads, agents
(including agents another machine owns), and stitches, which link to their commit in the
stitch's own repository. Sidecar document links use the sidecar's recorded remote and
its default branch, so a row renders the same link from every workspace and machine,
whether or not that workspace cloned the sidecar. A bead that belongs to another project
links to its page in that project's beads repository; it stays plain text when no
enabled project owns its prefix or the owner has no hosted beads repository. `file:`,
Patch, goal, and job refs have no hosted page and stay plain text.
`sase artifact doctor --fix` re-renders existing Links tables with these links (see
[Health and recovery](#health-and-recovery)).

<a id="browsing-links-in-ace"></a>

## Browsing links in sase's TUI

When the selected Agent, Artifact, or AXE job has links, sase's TUI shows a contextual
link rail. Press `$` to arm it, then `$` again for the first link, `1`-`9` for a
numbered link, or `0` for the complete links panel. A projected group may occupy one
rail entry; choosing it opens a panel scoped to that group instead of guessing which
member to follow.

The panel explains relation direction, provenance, rationale, and missing targets, and
warns when the aggregate is stale. `a`-`z` follow the first 26 rows directly, Enter
follows the highlighted row, and arrows or `Ctrl+N`/`Ctrl+P` move the highlight. `-`
removes a writable durable link; projected rows are read-only. Cross-tab follows record
a 32-hop trail: `Ctrl+O` walks backward and `Ctrl+Shift+O` walks forward, restoring the
prior tab, pane, project scope, query, selection, and supported fold state. Ordinary
navigation starts a new trail.

## Authoring links in a proposed plan

An agent may attach deliberate links while authoring a plan by adding a transient
`links:` list to its YAML frontmatter:

```yaml
---
tier: tale
title: Implement the artifact browser
goal: Make historical artifacts searchable
size: small
links:
  - ref: bead:sase-<id>
    relation: implements
    description: This plan implements the accepted task
---
```

Each entry requires string `ref`, `relation`, and `description` values.
`sase plan propose` validates the entire list before mutating the proposal, restricts it
to the four CLI-writable relations, and enforces the registry's recommended direction
and endpoint kinds. It then removes `links:` from the archived plan, persists the rows
with `manual` origin, and refreshes the managed `## Links` block. The list is an
authoring inlet, not retained plan metadata.

## Automatic derivation and repair

SASE durably derives only relationships backed by deterministic structured evidence:

- `plan:<path> implements bead:<id>` from a plan's `bead_id:` frontmatter, when the bead
  is known to the readable store.
- An approved tale's `bead:` or an approved epic or legend's `parent_bead:` also
  produces `implements` for a task in the same project. A detached worker checks the
  sponsor against the approval commit at the exact path in the shared plans archive. It
  leaves manual links intact. A public or possibly public bead can name only a verified
  public plan. Proposals and archive repairs alone never qualify.
- `agent:<name> cites plan:<path>` by following a plan's canonical `PROMPT` header to
  the archived prompt's canonical `AGENTS` entries, after the agent page is published.
- `plan:<path> derives-from <report>` from each artifact ref in a plan's
  [`research:` frontmatter](work-units/plan-format.md#plan-research). The entry's `why`
  becomes the link's reason.
- A research lead `derives-from` its on-disk `__a` and `__b` research-swarm siblings.

Derivation runs on relevant plan/archive and sidecar-commit paths. The built-in hourly
AXE `artifact_link_backfill` job covers older documents in bounded, checkpointed
batches. It retries missed approvals and checks the incoming link on the task. Link
health counts these approvals separately from `bead_id:` links. The job also drains
queued read rows for agents that have since published, parks operations whose bead
endpoints are removed, absent, or foreign so they leave the retry loop, recomputes
projected relationships, reconciles the machine-local aggregate, and repairs dangling
references from Git rename history. Appending an outbox event is a no-op when the same
operation id and identical payload are already queued or parked. Parked counts by reason
appear on `sase doctor -C project.artifact_links_aggregate`. A hard bead projection
failure marks the job `check_error` with reason `bead_projection_failed`; parked
operations alone are not an error. See
[Default routines](automation/scheduler-housekeeping.md#housekeeping-1-hour-interval).

## Beads

Use artifact links for relationship context between beads:

```bash
sase artifact link add bead:<new-task-id> related bead:<other-bead-id> "<why>"
```

Link a bead to the research report that led to it:

```bash
sase artifact link add bead:<id> derives-from research:<path> "<what this work takes from it>"
```

The bead shows the report in its
[`RESEARCH` section](work-units/bead-cli-inspection.md#sase-bead-show-id-id2). For this
kind of link, SASE first checks that the report exists, starting with the open checkout,
so a report you haven't committed yet counts. SASE refuses the link if the bead's
repository is public or unverified and the report isn't verified as public. If an
approved plan already names the report in `research:`, you don't need the link.

Use bead dependencies only for scheduling:

```bash
sase bead dep add <blocked-bead-id> <blocking-bead-id>
```

Historical `RELATED:` notes remain in bead history. `sase artifact link migrate-notes`
dry-runs the conversion, and `--apply` writes typed `related` edges plus `MIGRATED:`
notes without deleting the original text.

## Legacy index cutover

Existing installations may still have mutable per-artifact indexes under document
sidecar `links/` trees. Upgrade every SASE machine that can write those sidecars, then
preview the one-time import:

```bash
sase artifact link import-indexes
```

The preview requires clean Git document sidecars, freezes each current `HEAD` and
`links/` tree digest, and reports the unique and duplicate rows, legacy or invalid
queued outbox entries, deterministic baseline-event path, enrolled machine names, and a
capability attestation. Review that fleet list before applying: the marker fences
current binaries only, and older binaries do not understand it.

Apply with the exact token printed by the preview:

```bash
sase artifact link import-indexes --apply <attestation>
```

Apply first commits a `link-events/STORE.json` fence to every document sidecar, converts
legacy outbox rows, publishes the same deterministic baseline event to every sidecar,
marks the import complete, and rebuilds the aggregate. The operation is idempotent and
resumable: rerunning preview and apply with the reported token completes an interrupted
import rather than creating a second baseline. Once every marker says `imported`,
current readers ignore the frozen `links/` indexes. Do not edit or delete that legacy
tree by hand; `sase doctor` reports post-import stragglers.

## After a repository rename

A project's key comes from `owner/repo`, so renaming the repository gives the project a
new key. Stored link events keep the key they were written under, and SASE never
rewrites them. Until the former key is adopted, link commands and `sase artifact doctor`
stop with a message like this one:

```text
154 event(s) under project key 'gh_owner__old-name' are not accepted for
'gh_owner__new-name'; if the project was renamed, preview
`sase artifact link adopt-project gh_owner__old-name`
```

A different key can also mean the wrong store, so SASE never adopts one by itself. If
the project really was renamed, preview the adoption from a checkout of the renamed
project:

```bash
sase artifact link adopt-project gh_owner__old-name
```

The preview writes nothing and does not pull. It shows each document sidecar's head,
event tree and event counts by project key, plus the local, queued and parked events the
former project left on this machine. It stops if the former project is still enabled or
is not registered here, if a third project's events are present, or if the combined
store would not read cleanly. Apply with the exact token it prints:

```bash
sase artifact link adopt-project gh_owner__old-name --apply <token>
```

Apply pushes at most one commit to each document sidecar. That commit adds or updates
only `link-events/PROJECT.json`, the shared record that names the project's current key
and its former keys. Every machine that pulls the record can then read the shared
events. If apply is interrupted or another writer gets there first, preview again and
apply the new token.

The shared record gives no machine access to another project's private files. Repeat the
preview and apply on each machine that still has link state under the former key. When
the record is already published, this pushes nothing and only confirms the former key on
that machine. After that, the hourly `artifact_link_backfill` job also drains the queue
the former project left there.

Keep the former project registered and disabled, and keep its
`~/.sase/projects/<former-key>/` directory. Its local events, queue and parked ledger
are read in place and are not copied anywhere. If the former project is enabled again,
SASE stops reading them.

## Health and recovery

`sase artifact doctor` reports link health alongside the file index: dangling or
unpublished agent references, stale rendered tables, missing or orphaned companions,
aggregate drift from the expected durable-plus-projected rows, audited reads versus
durable `read` rows, immutable-event validation or reduction failures, orphaned
tombstones, pending-event age, publication retries, cutover state, queued and dropped
outbox rows, derived-link coverage, and counts by origin and relation. When drift
exists, the report breaks out missing and extra rows by relation, origin, and endpoint.
It exits 1 for unhealthy state; unpublished agent references are informational because a
queued publication may still resolve them.

A bead reference is checked against the store of the project that owns its prefix.
Another project's bead is dangling only when that project's store is readable here and
does not hold it; a bead whose owner is unknown, disabled, or unreadable on this machine
is skipped.

An orphaned tombstone can arrive before the event version it removes. The reducer keeps
that tombstone, suppresses a matching stale legacy row, and continues serving unrelated
durable links; the warning converges away when the predecessor event arrives. The
current top-level doctor report still counts an orphaned tombstone as unhealthy and
exits 1 while it is present.

`sase artifact doctor --fix` rebuilds the aggregate and managed projections from durable
truth (re-rendering existing Links tables, hyperlinks included, without adding a
Referenced By block to a document that lacks one), repairs references whose files can be
followed through Git rename history, and performs the ordinary artifact-index enrichment
pass. It does not infer graph state by parsing hand-authored Markdown, run the
legacy-index import, or fabricate missing events.

The project-level `sase doctor -C project.artifact_link_cutover` check reports
incomplete or inconsistent cutover markers and any post-import `links/` tree changes.
Resume an incomplete import with the attested `import-indexes --apply` command printed
by the diagnostic.

`sase doctor -C project.primary_sidecar_link_dirt` flags uncommitted `links/` dirt in
sidecar clones nested under a project's primary (human) checkout. That dirt blocks
pull-based sidecar auto-sync. `sase doctor -R` / `--fix-primary-sidecar-links` restores
stranded canonical link-index deletions rather than committing them: durable deletions
must land via the machine write lane (hidden host-owned sidecar clones) and reach the
primary through auto-sync.

## Storage lifecycle

Artifact-link truth lives in several places with different durability:

| Path                                                         | Role                                                                                                                                                                                                                           | Versioned?                                                         |
| ------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------ |
| Sidecar `link-events/v1/<shard>/<digest>.json`               | Content-addressed immutable operation objects; the reducer derives the current graph from their union.                                                                                                                         | Yes. Each owning document sidecar commits the exact event bytes.   |
| Sidecar `link-events/STORE.json`                             | Fleet-safety fence and legacy-import progress marker (`fenced` or `imported`).                                                                                                                                                 | Yes. One canonical marker in every document sidecar.               |
| Sidecar `link-events/PROJECT.json`                           | The project's current key and the former keys whose events it accepts. Present only after a rename was adopted.                                                                                                                | Yes. One canonical record in every document sidecar.               |
| Sidecar `links/**/*.json`                                    | Frozen legacy schema-v2 indexes, read only before cutover and ignored after every marker is imported.                                                                                                                          | Historical compatibility data only; never a current write target.  |
| `~/.sase/projects/<key>/link-events/v1/...`                  | Immutable local receipt history for an event with no document owner, including bead-only events.                                                                                                                               | No. Machine-local SASE state.                                      |
| `~/.sase/projects/<key>/artifact-link-project-identity.json` | This machine's confirmation that a disabled former project's link state belongs to this project.                                                                                                                               | No. Machine-local SASE state.                                      |
| `~/.sase/projects/<key>/artifact-links.json`                 | Rebuildable aggregate of reduced store rows plus projected relationships, with its lock.                                                                                                                                       | No. Machine-local SASE state.                                      |
| `~/.sase/projects/<key>/artifact-link-outbox.jsonl`          | Replay queue of canonical event payloads awaiting all required durability receipts.                                                                                                                                            | No. Machine-local; retried by publication and hourly housekeeping. |
| `~/.sase/projects/<key>/artifact-link-outbox-parked.jsonl`   | Replayable ledger of operations whose bead endpoints are removed, absent, or foreign. Re-checked at most once every 24 hours; an entry whose endpoints become local and resolvable returns to the active queue. Never dropped. | No. Machine-local.                                                 |
| `~/.sase/projects/<key>/artifact-link-outbox-dropped.jsonl`  | Audit trail for stale terminal-agent observations that could not become publishable.                                                                                                                                           | No. Machine-local.                                                 |

`sase artifact link add` publishes an `edge-put`; `rm` publishes an `edge-remove`
tombstone. One canonical event is installed in every document sidecar that owns either
endpoint, and one command creates at most one
`chore(artifact-links): persist link events` commit per affected repository. Bead
ownership is acknowledged through the bead event store. Events with neither a document
nor bead owner use the machine-local event root as their durability receipt; bead-only
events are installed there as immutable history before their bead receipt is accepted.
SASE updates the aggregate only after the operation has every required durability
receipt, so an ephemeral checkout cannot report success while holding the only copy. An
unchanged put or a removal with no active edge writes no new event, but still verifies
that every document-owner sidecar is durably published. The no-op retry therefore fails
when a required owner root is unresolved or its event commits have not reached the
configured remote.

An audited agent `read` updates the local reduced view and appends a replayable event to
the outbox until the agent's published identity can satisfy document ownership. The
commit workflow and hourly backfill retry those events. Rows for terminal agents that
remain unpublished for 90 days leave the live queue and enter the dropped audit. The
backfill checks for such rows at most once per day per project, so a drop can land up to
a day after that mark. Publication commits isolate only canonical event and marker
paths, leaving unrelated or pre-existing sidecar dirt for the normal declaration
workflow.

## Related

- [Artifact references](artifact-references.md) — citations in launch prompts.
- [Work units](work-units/index.md) — plans, beads, goals, and Patches.
