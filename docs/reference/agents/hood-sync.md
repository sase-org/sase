---
title: Agent hood synchronization
description: Look up shared hood privacy, layouts, publication, browsing, and recovery.
---

# Agent hood synchronization

This page describes the shared hood format and the user-facing synchronization behavior.

SASE publishes deterministic project-scoped agent-hood snapshots and canonical prompt
archives through each managed project's hidden `agents` sidecar. The machine-level clone
lives under `~/.sase/projects/<project-key>/repos/agents`; it is never exposed to
launched agents or copied into numbered workspaces.

## Privacy and configuration

One publication includes every locally owned active, waiting, terminal, failed, and
dismissed run in the committing agent's publication hood, which is its top-level hood. A
research swarm named after its bead, such as `sase-25a`, therefore publishes together
with the epic below that bead. Older swarms named `research.<swarm>` are the exception:
each publishes as its own shard (for example, `research.9o`). Active prompts can
therefore appear before a transcript exists; later syncs can refresh the stable run with
terminal state, commits, or a readable chat. Portable metadata and session/clan
relationships are included as well. Creating or pushing the sidecar publishes that data
to everyone who can read the configured remote.

Before running `sase repo init`, set the intrinsic `agents` sidecar's
`visibility: private` when that scope must remain restricted. Set `disabled: true` to
opt out entirely. Synchronization never creates a remote and cannot bypass the explicit
consent requested by repository initialization.

Scaffolds and root indexes use the same static infographic. `sase repo init` owns
`assets/agents-directory-map.png`: rerunning it creates or repairs the image without
replacing a populated sidecar's derived `README.md`. Agent synchronization owns only the
dynamic publication paths.

Every publisher needs a complete selected `id.username` / `id.machine_name` owner
identity. Local artifacts keep bare semantic names such as `foo.bar--code`; v2 transport
uses the canonical global name `<username>.<machine_name>.foo.bar--code`. The exact
owner manifest is the only shared authority file that publisher mutates. Run
`sase config init` to create or migrate the identity; see
[owner identity and machine overlays](../config/files-and-merging.md#owner-identity).

## Strict v2 layout

```text
README.md
schema.json
assets/
  agents-directory-map.png
users/<username>/README.md
users/<username>/machines/<machine>/README.md
users/<username>/machines/<machine>/manifest.json
users/<username>/machines/<machine>/hoods/<hood>/README.md
users/<username>/machines/<machine>/hoods/<hood>/snapshot.json
agents/<global-name>/
  README.md
  meta.json
  state.json
  prompt.md
  commits.json
  chat.md                 # only when readable
sessions/<global-session>.md
families/<global-session>.md   # permanent redirect stub for historical footer links
prompts/<YYYYMM>/<name>.md
prompts/<YYYYMM>/README.md
files/objects/sha256/<hex-prefix>/<sha256>
```

An artifact reference such as `@agent:foo` or `@agent:<username>.<machine>.foo`
addresses `agents/<global-name>/README.md` in the selected project's agents sidecar.
Local semantic names are accepted in the current owner's context and canonicalized to
the durable global name; published prompts, plans, and bead descriptions should prefer
the global spelling. Agent references do not accept `#L`, `#page=`, or `#t=` fragments.
If the page has not been published yet, run `sase agent sync` for the project before
sharing the `@agent:` reference.

When a single agent becomes a [session](agent-sessions.md#sequential-agent-sessions),
older commit footers can still point to its original agent page. On publication, SASE
leaves a **Moved to** page at that address with links to the session and, when known,
its first turn. A page owned by an unrelated run stays intact.

Owner manifests map each hood to its snapshot digest plus run and session counts. The
snapshot itself lists every referenced file with its size and SHA-256 digest, so the
manifest does not need to repeat that file set. Every manifest write (a fresh
publication or either repair command below) omits the per-hood `files` list, which keeps
an owner manifest small even for owners with thousands of hoods. Readers always accept a
missing `files` list. When a list is present, two exact sorted unique sets are accepted.
The current set names the hood snapshot and hood README, each run's agent README and
recorded file paths, and, for every session or family container, both
`sessions/<global>.md` and `families/<global>.md`. Clan containers add no pages. The
legacy set is that same list with every `sessions/` path removed, so it still includes
the `families/` redirect stubs. It is a second accepted shape only when the current set
contains `sessions/` paths. A hood with no session or family container has one set, and
that set is current. Any other list is a mismatch. A matching list does not skip the
other checks: a changed snapshot digest or a changed referenced file still fails
publication. Owner manifests enforce a 16 MiB and 16,384-hood read cap and fail before
writing when exceeded. SASE versions predating slim manifests skip owners without the
legacy explicit list when rebuilding indexes, and versions predating research sharding
would recreate a monolithic `research` hood, so coordinate upgrades across every writer
machine publishing for the same owner before or alongside the split.

When publishing a `research.<swarm>` shard for an owner whose monolithic `research`
snapshot still exists on disk, the planner performs an owner-local split across
`research.<swarm>` destination shards (retaining `research` only for fallback runs that
route there, otherwise removing it) and refreshes the owner manifest; it rejects if a
destination shard already exists or holds misrouted runs. Reading legacy snapshots
allows up to 16 MiB so oversized roots can be parsed and split, whereas every serialized
hood snapshot write stays bounded at 4 MiB. Targeted commit-drain applies also enforce a
128 MiB combined payload cap; if splitting a legacy `research` snapshot would exceed it,
the targeted drain refuses with a repository-scoped error naming
`sase agent sync -p <project>`, which applies bounded full reconciliation across
multi-batch payloads.

Snapshot and per-run JSON is strictly versioned, canonically encoded, size/count
bounded, and content-addressed with SHA-256. Single-component paths and Rust-facade
identity batches are validated before writes; unchanged hoods still have their manifest
digest and identity checked without re-reading every referenced file.

The allowlist excludes PIDs, workspace numbers, credentials, absolute paths, checkout
paths, and other host-local execution state. A publication is fully built and validated
before rollback-safe atomic writes begin, so malformed input cannot leave a
half-rendered hood.

## Prompt and artifact archive

The agents sidecar is also the canonical home for prompts published by agent-backed
commits and approved planner runs. After the primary commit succeeds,
`sase stitch create` publishes the committing run's prompt to
`prompts/<YYYYMM>/<name>.md` inline, before returning. Approving a planner's tale or
epic publishes a separate, plan-named entry before SASE continues with the plan write or
epic handoff. Plan-backed entries use the plan slug as the filename; entries without a
plan use the publishing agent's global sase-agent name. Each prompt document has the
same header-block grammar as plans:

- `PLAN` links back to the plans sidecar when the run has a plan.
- `AGENTS` links to the published agent page for the run.
- `ARTIFACTS` links to the prompt references SASE could make durable.

The default, primary body depends on how the entry was published:

- A normal commit publication uses `raw_macros.md`: SASE has resolved project and
  configured macro aliases, but has not expanded the macros. Reusable `#...` references
  therefore remain visible.
- An approved planner publication uses the plan snapshot: macros and workflow
  `prompt_part` content are dry-expanded and prompt directives are removed, without
  running workflow pre- or post-steps.

In both cases, staged `@...` references in the primary body become durable links when
possible.

Launch-time staging records prompt references in the workspace-local
`.sase/artifacts/prompt-artifacts.jsonl` manifest. When a prompt archive is published,
external files that [may be published](../artifact-references.md#what-may-be-published)
are copied from `.sase/artifacts/pool/` into the agents sidecar under
`files/objects/sha256/<hex-prefix>/<sha256>`. Other files stay local and unlinked. The
path is derived from the file's SHA-256 digest, so identical bytes publish once and
differing bytes do not overwrite each other. Clean tracked files inside known
repositories are not duplicated; their prompt links point to hosted source blobs at the
recorded revision. Non-file references such as `@agent:`, `@patch:`, and `@stitch:`
remain links without copied bytes.

Objects are committed in the same commit as the prompt that links them. `files/objects`
is append-only: a pool copy lives in an ephemeral workspace, so a discarded object
cannot be regenerated, and the cleanup that resets `prompts/` before each publication
never resets, restores, or deletes under it. Before every `git pull --rebase`,
publication also sweeps untracked paths under `files/objects` while holding the sidecar
lock. Each one whose path is canonical (`files/objects/sha256/<xx>/<sha256>`, a regular
file, prefix matching, and bytes hashing to its name) must pass the same rule again.
Passing objects are committed as
`chore(agents): publish pending prompt-archive objects`, which also publishes objects
left behind by an interrupted publication or an older SASE. The rest are copied to
`~/.sase/private/agents-publication-recovery/` and stay uncommitted. An object the
sidecar's upstream branch already tracks passes that rule: it exposes nothing new, and
committing it first lets it rebase cleanly. Any invalid file is moved, never deleted, to
`<git-dir>/sase-quarantine/objects/<utc-timestamp>/` and logged, so it can never wedge
the worktree.

Prompt-archive publication is not a separate durable queue. The outbox request enqueued
for a commit's hood also owns its prompt. The inline commit path publishes the archive
directly; when the background path is selected, the publisher regenerates it from the
local artifact pool inside the same bounded transaction that publishes the hood. A
request is acknowledged only once both halves reached the sidecar. Restore failures
remain queued until recovery succeeds or the
[unrecoverable-prompt policy](#unrecoverable-prompt-archives) retires the request.

An approved planner's archive is plan-named and carries the plan snapshot, which the
outbox row does not. Before enqueueing, plan approval writes
`prompt_archive_inputs.json` into the planner's artifacts directory (the directory the
row already names). It is a versioned, local-only record of the plan reference, archive
name, month, and exact plan snapshot, keyed to the row's `primary_revision`. A deferred
restore reads it back, so an archive restored after lock contention lands at the same
`prompts/<YYYYMM>/<plan>.md` with its `PLAN` link and snapshot body. A row without a
matching, readable record keeps the default restore under the agent's name from the
run's recorded prompt.

Document back-references are separate. After verified prompt-archive publication that
contains a provider-document reference, SASE records the citation. The inline commit
path tries to publish it before returning; the background publisher drains it after the
archive is published. That attempt cannot delay or roll back the prompt publication that
already completed.

In an unfenced project the citation is a row in
`~/.sase/projects/<project-key>/referenced-by-outbox.json`. The drain pulls the cited
artifact sidecar, updates its managed `Referenced By` table, and acknowledges the
request after a successful local refresh. A later detached push failure is recorded in
the managed SDD sync log rather than restored to this outbox. Refresh failures charge
attempts and quarantine at the publication threshold. Queued requests use the same
retry, quarantine, and retired-entry operator controls as hood publication.

In a fenced (link-v2) project SASE never takes that sidecar lock or pulls for Referenced
By, and never enqueues a new outbox row. Planned `cites` rows are appended as
artifact-link outbox events and published by the existing link-outbox drain. On the
commit path those events use the committing run's identity so the same pass publishes
them; the approved-planner archive uses a trusted machine lane. Active legacy outbox
rows are replayed once as equivalent `migrated` cites events and then acknowledged. See
[Artifact Reference Publication](../artifact-references.md#publication) for the complete
ordering and recovery boundary.

Use `sase agent prompts list` to browse the archive. `sase agent prompts show <prompt>`
prints the archived Markdown document. `sase agent prompts validate` verifies headers,
legacy artifact links, and content-addressed `files/objects/` links. It reports missing,
untracked, and digest-mismatched objects as errors, and tracked objects no prompt links
as warnings, alongside local manifests and plan cross-links.
`sase agent prompts migrate` reports historical plans-sidecar prompts by default and
moves them to this archive only with `--write`.

Existing top-level v1 `manifest.json` and `agents/<machine-qualified-name>` bundles are
left untouched. Sync reads those records for compatibility and does not create, refresh,
import, or retire v1 transport data. Historical local imports can be swept entirely
(every transport, every machine) with `sase agent names purge-local-state`.

## Browsing page anatomy

Root, user, machine, and hood pages stay focused on indexes. Agent and session pages
carry the detailed artifact view for one run or lane, and their optional sections keep a
deterministic order so stable inputs produce byte-identical Markdown.

An agent page uses this anatomy:

- Breadcrumb: root, user, machine, hood, optional session, and the current agent.
- Summary: bead and epic links when the run is associated with a bead, above model,
  provider, timing, commit count, and variable count when variables were published.
  Non-zero counts link to their page sections.
- Files: links to the published prompt and chat when each file exists.
- Commits: the run's commit table, when any commits were attributed to the run.
- Variables: sanitized output variables, when the run published any.
- Neighbors: individual agents and sessions in the direct hood, plus one row for each
  higher hood. Research individuals stay within the same swarm; the `research.` parent
  row links to the machine hood index because research is published in shards.

A session page keeps the `Lineage` diagram and accessible member table first, then uses
the same optional artifact order: `Commits`, `Variables`, and `Neighbors`. Session
commit and variable tables include the member role so each row can be traced back to a
member. Session neighbor rows describe the session itself and never list its own
members, which are already present in the member table.

The session page is the durable home of a session's commits. Because a commit footer
names the sase agent rather than the member, session commit history is owned by the
session container itself and is carried in the published snapshot alongside the
per-member rows. The `Commits` table unions both sources: rows recovered from a member's
own artifact keep that member's role, and sase-agent-level rows — including commits
whose member artifact has since been cleaned up — render with a `—` role. Rows are
deduplicated by SHA with the member-attributed row winning, then sorted and capped like
every other commit table. Clan containers never accumulate commits this way; only
sessions do.

When any member is associated with a bead, the session header line also names the
distinct bead ids across the session's members after `Members:` — one as `Bead: <link>`,
several as `Beads: <link>, <link>` capped at five with a trailing `… +N more`, and none
leaves the header line as it is today.

Commit cells link to hosted commit pages only when the project primary repository has a
recognized GitHub remote. If the primary remote is missing, not GitHub, or cannot be
read, pages still render the same commit rows with plain short SHAs. The sidecar wire
does not store commit URL bases.

Bead links resolve similarly, but from two sources with different trust. A bead id
recorded in the run's metadata is trusted lexically and always renders; it links
whenever the beads sidecar resolves to a hosted URL and otherwise degrades to a plain
bead id instead of a broken link. A bead id inferred from the agent's name is a guess
and only renders once it is confirmed against the local bead store. The sidecar wire
stores bead ids, not bead page URLs.

Published variables are the sanitized `sase var set KEY=VALUE` values stored in
`agent_meta.json["output_variables"]`. Variable names must match SASE's output-variable
identifier rule, while values may be any supported JSON scalar, list, or map. Nested map
keys are rendered in sorted order and list order is preserved. Table cells show bounded
inline previews; lists and maps also receive fenced YAML-shaped detail blocks below the
table. Values still use SASE's shared structural limits, including 8,192 UTF-8 bytes per
string leaf, depth and node caps, and a 65,536-byte encoded-value cap. They are visible
to anyone who can read the agents sidecar, so do not use output variables for secrets,
credentials, private tokens, or other sensitive values.

Neighbor rows are sase-agent-scoped and owner-scoped. A sequential session is one sase
agent, and each session member page renders that session's rows. The rows show matching
ancestors, matching descendants, then individual agents and sessions from the direct
hood. Individual groups are capped at 50 rows and link to the hood roster when more rows
remain. Higher hoods appear once each, nearest first, with state `—`; they do not expand
into individual members. A higher hood inside the publication hood links to its
enclosing roster and names that roster. For sharded research, the `research.` parent row
links to the machine hood index, while individual research neighbors stay in their
swarm. Session rows describe the session itself and never list its own members, which
are already present in the member table. Cross-owner and cross-machine relationships are
intentionally excluded.

Compatibility note: snapshots published with `output_variables` metadata require readers
from this version or newer. Readers that understand the metadata key but predate
structured values may omit or reject non-string values; older strict v2 readers that do
not allow the metadata key fail loudly with `AgentsSyncFormatError` until they are
upgraded.

### Historical-name tolerance

Published history is treated as durable input, even when it contains an agent name that
current creation-time validation would reject. Read-side identity classification
therefore interprets `--<role>` as a session role only when it occurs in the final
dot-separated segment. For example, `4x--epic.f-0` is a solo name in hood `4x`, while
`fi--code.f0--code` is the `code` member of session `fi--code.f0` in hood `fi`.

Classification of a non-empty, path-safe historical name is best effort and must not
abort an inventory scan or hood publication. A record that is genuinely unsafe or cannot
be contained is excluded with its artifact path and reason in the publication
diagnostics. Historical records that share an old timestamp-derived run ID are assigned
distinct, deterministic IDs and reported instead of invalidating the hood. Stale session
metadata is likewise diagnosed and reconciled to the canonical name-derived
classification. If a linked primary commit for a _solo_ sase agent remains after its
local artifact has been cleaned up, publication synthesizes a minimal completed run from
the commit association so its `SASE_AGENT` page does not become a permanent dead link. A
session is never synthesized into a run: doing so would invent an
`agents/<session>/README.md` page next to the real session page, so those commits reach
the sidecar through the session container instead. When a session has commits that no
published container can carry, the history is reported in the publication diagnostics
rather than dropped silently. This read tolerance does not relax write validation: newly
generated solo, session, and clan names must still satisfy the current strict naming
rules.

## Commands and status

`sase agent sync` has separate mutating publication and read-only status modes.

Run a network publication reconciliation for all enabled projects:

```bash
sase agent sync
sase agent sync -p project-alias -p another-project
```

The repository transaction locks the sidecar, rebases on upstream, publishes eligible
locally owned hoods, restores deferred prompt archives, rebuilds deterministic indexes,
commits with owner identity, pushes, and drains queued Referenced By work. Unfenced
projects refresh cited artifact sidecars; fenced projects emit link events instead.
Inline commit mode publishes the prompt archive and records citations before draining
agent-hood work, whereas background mode lets the queued hood request carry the prompt
and drains citations once `done.json` exists or after ten minutes; prompt publication
always finishes before back-reference drains begin.

Full reconciliation selects hoods with primary-repo commit history plus queued
`scope: linked` hoods with local runs (normalizing legacy `research` rows to their
target `research.<swarm>`), without blanket-publishing unrequested commit-free swarms.
`sase agent sync` is both the explicit recovery command for unresolved or oversized
(>128 MiB) targeted migrations (applying bounded multi-batch payloads when invoked as
`sase agent sync -p <project>`) and the full-reconciliation path for commit-free hoods.
See
[agent sidecar synchronization internals](../../contribute/agents-sidecar-sync.md#scope-and-reconciliation)
for worker boundaries. A non-fast-forward rejection triggers one pull/recompute/retry
cycle; conflicts outside regenerable browsing/index pages require manual recovery after
preserving HEAD in a recovery ref. Project failures are isolated. In the TUI, Admin
Center's Updates `a` action runs unscoped sync.

Use `--json` to audit the complete schema-version-2 result. Each project reports the
legacy publication counters (`exported`, `export_refreshed`) plus v2 publication counts
(`hoods_published`, `hoods_refreshed`, `hoods_unchanged`, `agent_sessions_published`,
`runs_published`), push/commit state, and diagnostics. The default table is compact:
`V1` is the changed legacy-v1 publication count, and `HOODS` / `RUNS` report v2
publication totals.

Commit-triggered agent-hood publication uses a durable outbox at
`~/.sase/projects/<project-key>/agents-publication-outbox.json`, keyed by
`(global_agent, primary_revision)`. `primary_revision` is the commit the agent created
(the post-commit HEAD), not the workspace HEAD from before dispatch. A request for a
linked (non-primary) repository commit also records `scope: linked`; fulfillment then
requires only the agent's required publication page, because linked-repo SHAs never
appear in the run's primary `commit_shas`. Approved-planner prompt-archive rows also use
page-only (`linked`) fulfillment: the planner's pre-plan `HEAD` is only the row's anchor
and key, the planner does not own that commit, and `acknowledge_completed` already gates
the archive. Enqueue merges keep `revision` when either the stored row or the incoming
row has it, so a planner enqueue cannot weaken a commit row that shares the same
`(global_agent, SHA)` key. Each request records its attempt count, most recent
attributable error, and quarantine or retirement state. A refused request names the
completion gate's real reason, for example
`agent publication for 'X' not acknowledged: <reason> (page <required page>, scope <scope>, revision <sha12>)`.
Rows rekeyed by the stale-revision repair keep their original requested revision in
`requested_revision` while `primary_revision` names the fulfilling commit; rows never
repaired omit it, and the original stays visible in doctor output and JSON.
`publish_committed_agent_hood` is the inline compatibility path: it enqueues the
committing hood's request and immediately drains every active request for the project
under the bounded agents lock. The default `commit.publication.mode: background` instead
uses the enqueue-only path when axe is running and the publisher heartbeat is no older
than 15 minutes. It keeps bead-page rendering, plan-header refresh, release evidence,
and the durable enqueue on the commit path, then the finalizer rings the publisher after
writing `done.json`. If axe or the publisher is unavailable, the commit uses the inline
path. Setting `commit.publication.mode` to `inline` always selects it. A failed durable
enqueue keeps `sase stitch create --resume` available. In either mode, every drain and
full sync rebuilds the archives owed by the requests it is about to acknowledge. A
hood-specific preparation failure increments only requests for that hood;
repository-wide failures such as lock contention, pull failure, or push failure remain
retryable without consuming unrelated per-item quarantine budgets. A repeatable failure
that proves the requested hood can never be published retires that request after one
confirming retry instead of quarantining it. Successful requests are acknowledged only
after their sidecar work is committed and safely pushed, or after the prepared payload
is already current.

The host-owned `publication` scheduler routine also drains active outbox requests. A
project doorbell under `~/.sase/projects/<project-key>/agent_publication/` starts the
fast path; a five-minute backstop catches a lost doorbell or hint. Hints prioritize
matching hood requests and name agents whose artifact-link rows should be drained in one
pass, while the durable outboxes remain the source of truth. Each pass has a four-minute
budget and writes queue counts and oldest request age to
`~/.sase/agent_publication/heartbeat.json`. A completed artifact-link drain releases its
hint even when rows remain unpublished; those rows stay durable for the hourly
`artifact_link_backfill` routine, and the retained count appears in the project's last
heartbeat outcome. The publisher keeps a hint and rings again when a link drain is
deferred or fails. It also rings for publishable hood work, active Referenced By
requests, lock contention, and deferred work. `sase agent sync` remains the explicit
full reconciliation path.

### Chats provenance versus publication

Chats calls a local transcript `shared` only when its `agents/<global-name>/chat.md`
path exists in the agents sidecar's committed tree. Dirty or partially prepared worktree
files do not count. Publication state is a separate dimension. Chats reports the outbox
disposition alongside provenance: a queued request is pending publication, a quarantined
request is paused but retryable, and a retired request is terminally unpublishable. A
chat can therefore be `shared` while a later revision is still queued or quarantined.
Retired requests remain in the outbox for review until they are explicitly dropped, but
they are neither pending nor quarantined.

Repeated hood-specific failures are quarantined after a bounded number of attempts.
Quarantined requests remain in the outbox, appear in sync/status `diagnostics` and
`quarantine_diagnostics`, and are skipped by ordinary drains. After fixing the reported
cause, explicitly reset and retry them:

```bash
sase agent sync --retry-quarantined -p project-alias
```

Do not delete or hand-edit either publication outbox. `--retry-quarantined` clears the
quarantine flag for both hood and Referenced By requests and gives them a fresh retry
budget before running the normal full reconciliation. It never revives terminal rows.

### Unrecoverable prompt archives

Prompt restores get 30 minutes after enqueue before retirement. They probe the row and
inventory-run artifact directories plus a monitor member's starter directory, accepting
legacy prompt filenames. If no source or sidecar archive exists, a request at its retry
limit or already quarantined retires as `prompt_archive_unrecoverable`; missing
timestamps count as past grace. One record in
`~/.sase/agent_publication/terminal_obligations.jsonl` captures the project, agent,
revision, run id, artifacts dir, and probes. Terminal rows stop retries, release that
revision's staging-pool protection, are skipped by `--retry-quarantined`, and never
count as published. A source reappearing first restores normally.

Dismissing or killing defers artifact deletion while a non-terminal, non-quarantined
publication request needs that directory as a prompt source. Loader self-heal deletes it
after acknowledgment, retirement, or quarantine.

Publisher passes re-check up to 25 quarantined prompt rows per project, retiring
unrecoverable ones without charging or erroring. Rows with a source stay quarantined and
are re-checked hourly.

### Withheld publication

Publication protection can withhold a run or hood when its content is blocked or cannot
be verified. The request stays in the outbox with a parked reason, timestamps, and
scanner-rules version. Background processing temporarily skips parked requests without
consuming retry attempts. A request becomes eligible for another background check one
hour after its last check or when the scanner-rules version changes; enqueueing fresh
work for that request also clears the park. Explicit `sase agent sync` bypasses this
delay. Eligibility permits another check, not automatic publication of blocked content.
Other eligible publication work continues. Publication requires a complete, clean scan
of the bytes being copied. A protection state with only stale blocks (no enforced
blocks, nothing unverified) is reported by
`sase doctor -C state.agent_publication_protection` as OK with the stale count as
information, since stale blocks no longer withhold anything.

### Outbox diagnostics

`sase doctor -C state.agent_publication_outbox -j` reports one issue per
`(project, signature)` cause instead of one per row: quarantined, parked, and stalled
rows that share a normalized error signature fold into a single group carrying its
request count, total attempts, and first/last times, so the issue count stays flat while
the state is unchanged. Each group carries its live standing-alert row (`attempts`,
`first_seen`, `last_seen`, `next_attempt_at`) when the publisher has one, and the
payload lists every open standing alert in `standing_alerts`. An alert matching no row
group (say `target_unavailable`) is its own issue in `standing_issues`, showing kind,
attempts, first/last seen, and backoff. Rows retired as `prompt_archive_unrecoverable`
are reported as settled and audited — counted in `settled_request_count` with a pointer
at `terminal_obligations.jsonl`, never as issues. The payload also reports a
`last_error_histogram` that groups requests by stable failure class (`timeout`,
`lock_busy`, `index_lock`, `unstaged_changes`, `rebase_conflict`, `manifest_mismatch`,
`other`, `unknown`), the oldest active request's age in `oldest_active_age_seconds`, a
`stale_requested_revision_count` of revision-scope rows whose requested revision is
absent from their published run's commits, and per-project hidden-clone state in
`sidecar_states` (commits ahead of/behind upstream, rebase in progress, untracked
`files/objects`, dirty `prompts/`/`artifacts/`). Every commit-triggered drain also
appends one structured timing line to `~/.sase/logs/agent_publication_drains.jsonl` with
per-stage durations, inventory counters, and a `cleanup_result` of `completed`,
`deferred`, or `failed`. The drain alarm fires early enough to leave a cleanup reserve
inside the overall timeout so exception cleanup can finish; a deferred cleanup is
completed by the next pass's payload clean (`deferred_cleanup_completed`). Cleanup
trouble stays diagnostic and never replaces the original drain error. Payload clean
restores regenerable families from git, then removes root-level `.sase-v2-stage-*` and
`.sase-v2-backup-*` directories left by an interrupted apply. A failed drain names the
sync-lock holder (pid, operation, agent, age) recorded beside the lock file. Profile a
representative drain read-only with `tools/agents_publication_profile --project <key>`;
see the [publication internals](../../contribute/agents-sidecar-sync.md) for profiling
and repair procedures.

### Standing alerts

A repeated publication failure is reported once as a standing alert keyed by
`(project, signature)` instead of once per tick. The store
(`~/.sase/agent_publication/standing_alerts.json`) keeps the true attempt count and
first/last-seen times; the scheduler error count and the chop `reason` name only
reported transitions (`opened`, `changed`, `escalated` once after 24 h, `cleared`); only
a new failure kind or error class is `changed`. Machine-wide failures are alerts on the
`*publisher*` pseudo-project. A tick whose only outcomes are unchanged standing alerts
returns `ok` with a `standing=<n>` summary count. Project-scoped failures back off (1
minute doubling to a 30 minute cap): while an alert backs off, its project's drain and
doorbell stay skipped and queued hints stay queued. One notification per alert is filed
with sender `agent-publication`. Row-scoped failures (charged hood items) take no extra
backoff: attempts, quarantine, and parking already govern them. The publisher
heartbeat's per-project stats carry `standing_open`, `standing_signatures`, and
`standing_next_attempt_at` for live counts.

Retired agent-publication requests stay stopped until an explicit recovery. After a
publisher fix makes terminal work publishable, revive that project's retired hood
requests once with:

```bash
sase agent sync --retry-retired -p project-alias   # -t
```

`--retry-retired` requires `--project`, reports the selected count and prior failure
classes, and may be combined with `--retry-quarantined`. It does not touch the
Referenced By terminal queue, other projects, or requests that fail again during the
same command. It is rejected with `--check`, `--drop-retired`, and repair-only modes.

Use a bounded retry when you want to recover only a limited number of hood requests:

```bash
sase agent sync --retry-quarantined --retry-limit 10 -p project-alias
sase agent sync --retry-retired --retry-limit 5 --retry-error-class timeout -p project-alias
sase agent sync --retry-quarantined --retry-limit 1 --retry-error-class timeout \
  --retry-key 'alice.athena.worker@<full-sha>' -p project-alias
```

`--retry-limit N` requires either retry flag and exactly one `--project`. Add the
repeatable `--retry-error-class CLASS` filter to limit stopped requests to `timeout`,
`lock_busy`, `index_lock`, `unstaged_changes`, `rebase_conflict`, `manifest_mismatch`,
`unknown`, or `other`. A class filter requires `--retry-limit`. `--retry-key KEY` (`-k`)
retries exactly one request identified as `GLOBAL_AGENT@REVISION` with the full outbox
SHA; it requires `--retry-limit 1`, exactly one `--project`, and a retry lifecycle flag.
Inspect the current row before invoking. Missing, concurrently acknowledged or rekeyed,
or ineligible keys are bounded no-ops and never substitute another request. Commands
without `--retry-key` resume active requests first and keep their attempt counts;
remaining slots go to eligible retired requests before quarantined requests, oldest
first within each group. Only selected stopped requests receive a fresh attempt budget.
The limit counts requests, while each selected request publishes its complete hood.
Bounded retries do not reconcile other hoods, touch other projects, or drain the
Referenced By queue. After an interruption, selected requests stay active and are
prioritized on the next bounded invocation. The result reports selected, resumed,
revived, completed, and remaining request counts, and names the exact key when
`--retry-key` is set. Bounded retry cannot be combined with `--check`, `--refresh`,
`--drop-retired`, or either repair mode.

A retired request whose source still cannot be reconstructed should be dropped after
review, not revived. Drop only retired entries with:

```bash
sase agent sync --drop-retired -p project-alias
```

The command reports every removed hood or Referenced By request and its terminal reason,
then continues the normal full sync for the selected projects. `--drop-retired`,
`--retry-quarantined`, and `--retry-retired` mutate the outbox and are rejected with
`--check`.

Five repair modes replace the normal sync. Each reports what it changed:

```bash
sase agent sync --repair-digests -p project-alias   # -g
sase agent sync --repair-manifest -p project-alias  # -m
sase agent sync --repair-planner-scopes -p project-alias # -P
sase agent sync --repair-revisions -p project-alias # -R
sase agent sync --repair-states -p project-alias --state-limit 100 --json
```

Digest and manifest repair run under the same bounded lock and pull/commit/push
transaction and touch only the current owner's `users/<username>/machines/<machine>/`
files. Revision and planner-scope repairs run under the same bounded lock, operate on
exactly one project per call, report by default, and write only with `--apply`.

- `--repair-digests` trusts out-of-band edited files (such as `chat.md`) and re-signs
  their snapshot references and owner-manifest digest
  (`state.agent_publication_digest`).
- `--repair-manifest` restores owner-manifest entries for on-disk hood directories,
  verifies identity/path/digest safety, upgrades stale explicit file lists to slim
  entries while preserving supported sets, and touches only the owner's subtree.
  Publication refuses to start from a missing manifest when owner hoods exist on disk.
- `--repair-revisions` re-keys stale pre-commit `revision` rows as `unchanged`,
  `linked`, `repaired` (recording `requested_revision`), or `unresolved`, merges key
  collisions deterministically without resetting lifecycle/attempts, and logs applies to
  `agents-publication-repair-audit.jsonl`.
- `--repair-planner-scopes` (`-P`) switches evidence-proven planner rows (matching
  approved `--plan` `workspace_head` or archive commit within 10 s) from `revision` to
  `linked`, preserving keys/attempts/lifecycle and logging applies to
  `agents-publication-planner-scope-repair-audit.jsonl`.
- `--repair-states` converges published runs to terminal state without new commits:
  preview uses cached snapshots with no side effects, while apply refreshes upstream and
  republishes changed hoods (100-run/5-hood default window, `--state-limit` 1–500,
  `--state-after` cursor). Scheduled daily via
  [`agent_state_refresh`](../automation/scheduler-default-routines.md#published-agent-state-refresh).

CLI status checks maintain `~/.sase/agents_sync/status_snapshot.json`:

```bash
sase agent sync --check
sase agent sync --check --refresh
sase agent sync --check --json
```

Neither check mode imports agent history, publishes local hoods, changes the sidecar
worktree, commits, or pushes. Without `--refresh`, `--check` does not run Git or scan
local agent artifacts: it rewrites cached project status with publication outbox
diagnostics and carries forward recorded Git ahead/behind counts. Those counts can
therefore be absent or stale.

`--check --refresh` fetches remote refs and recomputes ahead and behind counts without
checking out remote content. `--refresh` is rejected unless `--check` is also present.
Use `--json` to inspect project state, cached ahead/behind counts, last fetch time,
errors, details, and publication `quarantine_diagnostics`.

## sase's TUI integration

sase's TUI does not detect, display, preview, or apply incoming agent imports. The
comprehensive `,U` Update panel covers SASE/core/plugins and providers only.

For an explicit full network publication/reconciliation, open SASE Admin Center's
Updates pane and press `a` (**Sync agents**). That tracked action covers every enabled
project, drains retryable agent-hood publication work, continues after project-local
failures, and refreshes the Agents view when it completes. It is equivalent to unscoped
`sase agent sync`. All Git, validation, publication, and full-sync work runs outside the
Textual event loop.

## Recovery

- A busy lock is a benign skip; retry after the active sync finishes.
- For an agent-hood outbox diagnostic, run `sase agent sync --check --json` and inspect
  the selected project's `quarantine_diagnostics`. The durable outbox file can also be
  read to correlate a request's `global_agent`, `primary_revision`, `attempts`, and
  `last_error`, but it must not be edited manually. Referenced By failures are reported
  by the mutating `sase agent sync` that tries to drain them; their durable
  `referenced-by-outbox.json` may likewise be inspected but not edited. If the local
  Referenced By commit succeeded and its detached push later failed, there is no
  remaining outbox entry; inspect the managed SDD sync log instead.
- A missing sidecar reports `not_created`; run `sase repo init` interactively if you
  intend to publish this scope.
- A malformed published v2 owner manifest, snapshot, or referenced digest is ignored
  while deterministic indexes are rebuilt; publication still validates the current
  owner's authority files before committing.
- If a published file differs from its recorded digest, run
  `sase agent sync --repair-digests -p <project>`. If publication reports on-disk hoods
  that the owner manifest omits, run `sase agent sync --repair-manifest -p <project>`.
- A queued agent-hood publication failure leaves the primary commit successful, with a
  warning naming the recovery command, and a durable retry request under the project's
  SASE state. Fix credentials/connectivity, then run `sase agent sync -p <project>` for
  an explicit drain, or make another commit — its inline drain retries every outstanding
  request for the project, not just its own. Repeating the original commit workflow does
  not create another primary commit.
- If an ordinary retry reports a quarantined publication request, fix the item-specific
  cause and run `sase agent sync --retry-quarantined -p <project>`. For a hood request,
  rerun `sase agent sync --check --json` afterward and confirm that no
  `quarantine_diagnostics` entry remains; for a Referenced By request, confirm that the
  mutating sync reports no remaining referenced-by diagnostic.
- A post-publication Referenced By failure currently reuses the generic warning that
  says prompt-archive publication was deferred. In this case that wording is misleading:
  the prompt archive was already pushed. Inspect the Referenced By diagnostic and outbox
  rather than republishing the primary commit.
- If a request is reported as retired after a publisher or validator fix, revive that
  project's retired hood requests with `sase agent sync --retry-retired -p <project>`
  (`-t`). Combine `--retry-quarantined` when quarantined work should move in the same
  pass. If the source truly cannot be reconstructed, review the terminal reason and run
  `sase agent sync --drop-retired -p <project>`. Retired requests are not reset by
  `--retry-quarantined` alone.
- A general push or fetch failure leaves local agent history intact. Fix
  credentials/connectivity and retry.
- A rebase conflict that cannot be resolved from regenerable pages is aborted and
  reported with its conflicted paths. Background publication parks the unchanged local
  HEAD/upstream pair (the local and tracked remote commits) for up to one hour and emits
  a recovery notification. A changed pair clears the park; expiration allows another
  attempt without resolving the conflict itself. For an unpublished replay commit
  against an advanced upstream, the
  [stale-replay recovery runbook](../../contribute/agents-sidecar-sync.md#stale-replay-recovery)
  describes the required preflight, backup, and explicit apply procedure. Other
  conflicts need review before retrying publication.

## Related

- [Agents and workspaces](index.md) — the section hub.
