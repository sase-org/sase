---
keyword: Audit Rows Belong To The Reader
aliases:
  - audit-rows-belong-to-the-reader
  - reader-owned audit rows
  - reader log
summary: >-
  Every memory read is filed once in the reading agent's launch-project log and names
  any foreign target inline.
---

**Claim.** Every audited `sase memory read` is written once, into the log of the project
the reading agent was launched for — never under the current directory and never under
the target project. Reads of another project's memory record `target_project`,
`target_kind`, and `target_root` on that row (left out of the JSON when unset), and flat
notes and strands both record `scope_origin` so reads of home memory are credited to
`home`. Opened linked and external repositories that are not registered SASE projects
need no log directory of their own.

**Why.** Filing reads under the owning project hid cross-project reads from the agent
that made them and created stray log folders whenever an agent ran from another checkout
or from `$HOME`. Rejected alternatives:

- **Target's log plus a reader index.** Keeps the canonical row under the memory's owner
  and maintains a secondary index for the reader. Rejected because it duplicates state,
  adds drift and cross-file locking failure modes, and still has nowhere to file reads
  of opened linked or external repos that are not registered SASE projects.
- **Two rows (reader log and owner log).** Writes the same read twice so each side can
  scan only its own log. Rejected because two-file writes break single-writer atomicity
  (a partial failure leaves the two logs disagreeing), double-count reads unless every
  consumer deduplicates across files, and again leaves unregistered repos without a
  target log.

One row under the reader matches `artifact_reads.jsonl`'s `target_project` pattern and
keeps the hot per-agent TUI read path scoped to one log.

**Cost.** Finding every read of one project's memory (for the Memory panel,
`sase memory log`, and home-note attribution) requires scanning other projects' logs in
`sase-core` ([[rust-core-required]]), guarded by a raw-byte prefilter so unrelated logs
skip JSON parsing. Historical rows written before this change remain in their original
project logs without migration, so owners keep seeing them while older agent runs do
not.

**Reopens when.** Scanning all project logs for owner-side views becomes measurably slow
even with raw-byte prefiltering as project or log counts grow, justifying a derived
cache or index while keeping the single canonical row in the reader's log.
