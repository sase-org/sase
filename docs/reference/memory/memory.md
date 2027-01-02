---
title: "Memory"
description: "How SASE stores, composes, audits, and links durable memory context."
---

# Memory

SASE memory is durable context that survives individual agent chats. Project notes live
as Markdown files directly under `sase/memory/`; home notes live under `~/sase/memory/`.
Each non-README flat note declares its type in YAML frontmatter:

- **Core memory** uses `type: core`. It is always-loaded instruction context:
  `sase memory init` inlines each core note into the `## Core Memory` block of the
  managed `AGENTS.md`; generated section numbers span the whole document (e.g.
  `### 1.1 SASE = Structured Agentic Software Engineering (sase)` and
  `#### 1.1.1 SASE Memory`) when the root opts in with project-local `repo_type` or
  `is_sase_managed: true`. A core note may set `priority:` to a non-negative integer;
  the default is `20`, lower values render earlier, and ties break by path. The
  generated `sase/memory/sase.md` note uses `priority: 10`. `memory.h1_title` optionally
  customizes the generated title. On a chezmoi home source root, machine overlays that
  declare `memory.h1_title` make `sase memory init` emit `AGENTS.md.tmpl` whose H1
  switches on `.chezmoi.hostname` (see
  [memory.h1_title](../config/core-behavior.md#memoryh1title)). The retired
  `memory.enabled` key does not authorize management.
- **Reference memory** uses `type: reference`. It is reference context, requires
  `description` frontmatter, and can set `parent: sase/memory/<note>.md` to appear under
  another reference note's `## Children` section. A reference note description may be a
  Markdown block authored as a YAML literal block scalar. The managed
  `## Reference Memory` list collapses descriptions to one paragraph and rejects
  multi-block descriptions, while a parent note's `## Children` section on an audited
  read still renders child descriptions verbatim.
- **Audited memory operations** live under the project state directory and record agent
  reads.

The frontmatter values `type: short` and `type: long` are accepted aliases for
`type: core` and `type: reference` respectively.

Use [initialization](../agents/memory-initialization.md#memory-initialization-1) to
create or refresh the files. Use
[`sase instructions list`](../agents/initialization.md#agent-documents) to inspect
`AGENTS.md` and provider instruction file status. Initialization always generates the
core `sase/memory/sase.md` workspace note — workspace naming, linked repositories, and
the `/sase_final` terminal-action contract. For SASE-managed project repositories it
additionally generates the core `sase/memory/task_types.md` catalog note
(agent-creatable types, their `when_to_use` text, and field names),
`sase/memory/sase_artifacts.md` for artifact-reference and indexed-file workflows,
`sase/memory/sase_beads.md` for bead workflows, and `sase/memory/sase_sizes.md`
size-scale guidance nested under `sase_beads.md` and surfaced through that note's
`## Children` section on an audited read. The top-level reference notes are listed in
the `## Reference Memory` section of managed agent instructions. The project-root
task-type note and `sase/task_types.json` snapshot render from the committed catalog
(builtins, `plugins.required` types, and `bead.task_types`). Day to day, the usual order
is: inspect loaded context with `sase memory list`, have agents use `sase memory read`
for audited reference reads, have agents route every memory write through
`/sase_memory_write`.

sase's TUI **Memory panel** is the interactive surface for browsing memory across every
memory-bearing project plus Home. It can add/edit/delete flat-note metadata and
add/delete web strands; note bodies, existing strand bodies, and web descriptors open in
`$EDITOR`. From a prompt, press `gm` or `Ctrl+G m`; see
[Memory panel](../tui/prompt-completion-panels.md#memory-panel). It is a human surface
only: it never edits `AGENTS.md` or the provider shims directly — only
`sase memory init` (run from the panel's publish flow, or by hand) does that.

## Macro Inclusion

Every valid ordinary flat note that declares `type: core` or `type: reference` is also
available as an explicit `#memory/<stem>` macro reference:
`sase/memory/sase_artifacts.md` expands with `#memory/sase_artifacts`, and
`sase/memory/sase_beads.md` expands with `#memory/sase_beads`. The `memory/` prefix is
required — there is no bare `#<stem>` alias, and an ordinary macro cannot claim the
`memory/` namespace. A selected project's note shadows a same-stem home note using the
same first-wins precedence described in [Audited Reads](#audited-reads) below. A
type-free memory-web descriptor is not a macro catalog entry: its body is already
inlined into the generated `## Memory Webs` instruction section. Strand bodies stay on
demand; read them with `sase memory read <web>:<keyword>`, covered in
[Memory Webs](#memory-webs) below.

This is explicit, launch-time prompt composition, not an audited lookup: expanding
`#memory/<stem>` strips frontmatter and inlines the note body but does not append the
`## Children` section, and never writes a `sase memory read` audit event. Use
`sase memory read` (below) when an already-running agent needs to consult reference
memory on its own and have that access recorded. It is not a restoration of the retired
dynamic-memory runtime — there is no keyword matching, prompt scanning, or automatic
context injection. See [Memory Field](../macros/fields.md#memory-field) for the full
expansion contract and [Memory Order](../upgrading/content-layout.md#memory-order) for
source precedence.

## Inspect Context

`sase memory` and `sase memory list` render the memory files visible from the current
directory:

```bash
sase memory
sase memory list
```

The dashboard separates:

- `loaded` files reached by transitive `@...` references from `AGENTS.md` in the project
  or home context. Provider instruction files (`CLAUDE.md`, and leftover `GEMINI.md` /
  `QWEN.md` / `OPENCODE.md`) are full copies of `AGENTS.md`; they are reported as
  instruction roots but are not separate traversal roots for this dashboard.
- `referenced` files mentioned by plain `sase/memory/...` text or by audited
  `sase memory read` instructions, but not loaded.
- `available` files present under project or home `sase/memory/` but unreachable from
  the current launch context.
- `missing` referenced files that do not exist.

Approximate token counts are included so large instruction surfaces are visible before
an agent launch.

## Show a Note

`sase memory show <memory-relative-path>` resolves and prints a reference memory note
the same way `sase memory read` does, minus the audit event:

```bash
sase memory show generated_skills.md
sase memory show sase_beads.md -f rich
sase memory show cli_rules.md -f json
```

Path resolution is identical to `read`: project `sase/memory/` first, then
`~/sase/memory/`, and only `type: reference` notes are accepted. Leading YAML
frontmatter is stripped, and a `## Children` section (or, in `rich`, a `Children` block)
is appended when the note has nested reference children, followed by a
`## Linked References` section (or, in `rich`, a `Linked References` block) when the
note authors any `[[target]]` reference links — see [Memory Links](#memory-links) below.
`-f/--format` selects `markdown` (the default, byte-identical to `read`'s stdout for the
same note), `rich` (a styled terminal view), or `json` (a structured payload with
`project`, `origin`, `note`, `children`, and `linked_references`). `-p/--project REF`
reads another project's memory instead; `read` accepts the same flag, and
[Another Project's Memory](#another-projects-memory) covers it. No audit event is
written and no agent identity is required.

## Another Project's Memory

`sase memory read -p <project>` and `sase memory show -p <project>` read memory that
another project owns:

```bash
sase memory read -p bob-cli AGENTS.md -r "Change the capture queue"
sase memory read -p bob-cli docs.md -r "The change edits its docs"
sase memory show -p +bob-cli roster:decisions
```

`REF` may start with `+` and resolves in this order:

1. The project the agent was launched for behaves as if `-p` were left out: its running
   checkout is read, wherever the agent's current directory is.
2. A repo this run opened with `sase repo open`, by the name it was opened under or by
   any name or alias of its project. The opened checkout is read. A checkout opened from
   another workspace counts only when the run has none of its own, and several such
   checkouts are an error that lists their paths.
3. Any other enabled project, from its registered checkout.

A linked repo that the run has not opened fails with the `sase repo open` command to run
first. A [configured project](../config/repositories.md#projects) that is not set up on
this machine fails with the `sase project add` command to run first.

Pass `AGENTS.md` with `-p` to read an audited, trimmed view of another project's rules:
its linked repos, authored core notes in full, reference-note index, memory webs as its
own agents receive them, and custom task types, omitting generated SASE notes and
standard task types by origin. Repos without `sase/memory/` (such as `sase-core`) print
their `AGENTS.md` unchanged. In the trimmed view of another project, the
`sase memory read` and `sase memory show` commands its authors wrote gain the same `-p`
as the suggested ones, unless they already name a project or read home memory.
`AGENTS.md` batches with any other selector, records `kind: "note"` and
`canonical_path: "AGENTS.md"` with blob OIDs for the file and every printed note, and is
refused by `read` for your own project (`show` still prints it).

The first output line names the project and says which checkout was used; `json` output
carries the same facts under `target`. Another project's `type: core` notes can be read
by name, because the reader does not have them in context. Its suggested commands, such
as the ones under `## Children` and `## Linked References`, include `-p` and work when
pasted unchanged.

`-p` does not fall back to home memory. A home note or web named with `-p` is refused
with the command that reads it, and a link to home memory is listed with that command
instead of being expanded.

Both `read` and `show` accept any target `-p` resolves, including opened linked or
external repositories that are not registered SASE projects. An audited read of another
project's memory is filed once in the reading agent's launch-project log and records
`target_project`, `target_kind`, and `target_root` so the owner's Memory panel and
`sase memory log` still count it without creating a log folder for an unregistered repo.
When an agent opens a repo that has authored memory or an `AGENTS.md`, `sase repo open`
prints the single `sase memory read -p <target> AGENTS.md -r "<why>"` command on stderr
and records the prompt in the open marker so the TUI `WORKSPACES` lane can show
`memory read HH:MM` or `memory not read` (amber only when the run also changed that
repo).

## Memory History

Every committed version of every memory note, web, strand, and agent instruction file
can be browsed in the pager — a time axis over the same files this guide describes. See
[Memory History](history.md): subjects and versions, the time band, keys (`(`, `)`, `=`,
`@`, `[`, `]`), the glyph table, the `sase memory history` CLI (with `--format json` for
agents), what is and is not tracked, and the performance budgets. In the Memory panel,
`H` opens the selected note, web, or strand in the pager at the card's exact version and
view; the card itself is time-aware (pinned head with the pager's pill and a two-row
time strip, `(`/`)`/`{`/`}` stepping, `=` diff, `@` Timeline lens, `C` Changes lens with
a review watermark, an `INSTRUCTIONS` group, and a recency glance on every rail row --
see [Memory panel](../tui/prompt-completion-panels.md#memory-panel)). Viewing history
never writes an audited read.

## Audited Reads

Agents should read reference memory through `sase memory read` so the access is
attributable:

```bash
sase memory read generated_skills.md --reason "Need generated skill context"
sase memory log
sase memory log --path generated_skills.md
sase memory log --agent agent-a
sase memory log --id <read-id>
```

The read argument remains relative to the selected project or home memory root, so
callers pass `generated_skills.md`, not `sase/memory/generated_skills.md`. It accepts
reference notes (`type: reference`). The project's own core notes are excluded because
they are intended to arrive through instruction loading rather than ad hoc reads. The
command strips one leading YAML frontmatter block from stdout and appends a
`## Children` section when the note has nested reference children. The audit event
records metadata such as path, agent name, timestamp, cwd, byte count, reason, and
content hashes in Git's SHA-1 blob format (**blob OIDs**). An OID identifies content,
not the commit that contained it, and does not require that content to be committed. For
a flat note, the hash covers the UTF-8 text including frontmatter, with line endings
normalized by the text reader. For a strand, it covers the UTF-8 body without
frontmatter, so it is not the blob OID of the complete strand file.

A single flat-note read records `blob_oid`. A batch (including a strand or web read, or
a note with inline references) records target/hash pairs in `included_blob_oids`: flat
notes use canonical paths, and strands use `web:keyword` selectors.
`sase memory log --id <read-id>` always shows **Blob OID**, and shows **Blob OIDs** as
`target=oid` pairs when present. The single-OID field is normally `none` for a batch.
Older rows without these fields still load; failed hash capture does not block a read.

Agent launch also attempts to record evidence in `agent_meta.json`; capture failure does
not block launch. `workspace_head` is the workspace Git `HEAD`, when available.
`instruction_snapshot` inventories readable root `AGENTS.md` and `CLAUDE.md` in the
workspace, plus the first readable home instruction file in this order: `AGENTS.md`,
`CLAUDE.md`, `GEMINI.md`, `QWEN.md`, `OPENCODE.md` (home has four provider copies). This
is a launch-time file inventory, not proof that a provider loaded every listed file;
nested instruction files are not included.

Each entry has `path`, `repo` (`project`, `none`, or `chezmoi`), `blob_oid`, and
`tracked`. These hashes cover the files' actual bytes. Workspace entries use `project`
when an owning Git repository is found, otherwise `none`. Home entries use `chezmoi`
when that integration is enabled, otherwise `none`, and always report `tracked: false`.
Bytes absent from an identified workspace repository are copied to
`~/.sase/instruction_snapshots/<oid>`; home bytes are also copied when no repository is
found. A workspace file without an owning repository gets an OID but no byte snapshot.
Snapshot writes are best effort.

Every read requires a non-empty reason via `-r` or `--reason` and agent attribution from
`SASE_AGENT_NAME`, `SASE_AGENT`, or `SASE_ARTIFACTS_DIR/agent_meta.json` (`name`,
`workflow_name`, or `agent_name`). Unattributed reads fail instead of writing the log.
Each read is filed once under the project the reading agent was launched for — never
under the current directory or the target project — before anything is printed; if the
row cannot be written, nothing is printed. Flat notes and strands both record
`scope_origin` so reads of home memory are credited to `home`, while reads of another
project's memory carry `target_project`, `target_kind`, and `target_root` (omitted when
unset). Agents should always use `read`, not `show`, when consulting memory to
accomplish a task. [`sase memory show`](#show-a-note) is the supported way for a human
shell to view a note.

`sase memory log` summarizes the project's read log by memory file and by agent;
`--path`, `--agent`, and `--id` narrow it to matching read events, and `--json` emits a
deterministic machine-readable payload. A batched read (one `sase memory read` with
several selectors) is recorded as one event, but the summaries credit every file or
strand the batch requested, and `--path` matches any of them — for example
`--path glossary:stitch` finds a batch that also read other strands. Strands pulled in
only by link or mention closure count as context, not as requested reads. The same
per-file counting drives the `SASE CONTEXT` / `MEMORY` lane of the
[agent Main deck](../tui/agents-main-deck.md#agents-tab-main-deck-1), including clan
aggregates.

The log covers every read of one project's memory, whichever project's agent made it.
`-p <project>` selects the project by name, alias, or key; `-p home` selects home
memory; without `-p`, the current directory decides. When agents of other projects read
the memory, a **From other projects** column counts their reads per project. When the
project's own agents read memory it does not own, a second table, **Reads of other
projects**, lists those files with their owner. `--id` finds an event in either table.
In the JSON payload, `summary` holds the first table and `other_projects` the second.

A numbered `v` hint on a single-note read opens that note. On a batch read, the hint
opens each requested note or strand file as its own pager section, in the order the read
printed them. `@` opens them in `$EDITOR` and `%` copies their paths. Link or mention
context is not opened. When the read cannot be resolved, the hint pages a generated
report with the recorded metadata instead. Reads that captured a blob OID carry a
version chip (`≡ now`, `vK ⟲ N newer`, `◌ uncommitted at read`), and their hint opens
the pager pinned to the version read (see [Memory History](history.md#in-the-tui)).

## Memory Webs

A memory web is a third kind of memory alongside flat notes: a project- or home-owned
catalog of small, keyword-addressed entries called strands. Kind (note, web, or strand)
decides placement, not a rendering declaration: a web descriptor must not set `type:` or
`parent:` (both are ignored if present and stripped by `sase memory init`), and its body
always renders in its own subsection of the generated `## Memory Webs` section — never
in Core Memory or Reference Memory. A strand's body is never inlined into `AGENTS.md`,
no matter what its web's descriptor looks like.

A web lives as one flat descriptor note plus a sibling strand directory: the descriptor
`sase/memory/<web>.md` describes the collection, and `sase/memory/<web>/<strand>.md`
files are its strands. The bundled `glossary` web ships this way:
`sase/memory/glossary.md` is the descriptor, and each term is a strand file under
`sase/memory/glossary/`. `sase memory init` always inlines a web's descriptor body into
its Memory Webs subsection. For an always-loaded roster (the default), that subsection
also carries the managed roster — for a web that opts into an inline roster, as
`glossary` does, a single semicolon-separated `**GLOSSARY TERMS:**` line naming every
strand keyword and alias. The on-disk descriptor always keeps that full managed region.
The descriptor note is listed by `sase memory list` and is not a `#memory/<stem>` macro
catalog entry because it declares no flat-note `type:`. `sase memory read glossary.md`
also fails because `read` rejects an always-loaded memory web descriptor the same way it
rejects core notes as already-loaded context; read its strand bodies with
`glossary:<keyword>` selectors instead.

A descriptor may set `roster_loading: always` (the default) or `on_demand`,
independently of `roster: inline | list`. An on-demand web also declares
`roster_read_when:` as a list of the situations in which agents MUST read the roster.
Instruction projections — committed `AGENTS.md` and per-invocation bundles — then
replace the managed roster region with a generated pointer that names
`sase memory read roster:<web>` and lists those triggers. The pointer uses the web's
`roster_label`, `strand_noun`, and slug; no code special-cases a particular web. The
on-disk descriptor is unchanged. An older sase that does not know the new keys still
reads the descriptor as `always`.

### Inspecting webs

```bash
sase memory web list
sase memory web list -f json
sase memory web show glossary
sase memory web show glossary stitch
sase memory web show glossary -b -f json
```

`sase memory web list` prints every discovered web: slug, scope (`project`/`home`),
strand count, roster (`list`, `inline`, or `list · on demand`), and description. JSON
output adds `roster` and `roster_loading` beside the existing keys. `-f/--format`
selects `table` (the default), `names`, or `json`.

`sase memory web show WEB [PATTERN]` prints one web's filterable strand _index_ —
keyword, slug, aliases, mention-reference count, and a one-line summary — never a
strand's body. `PATTERN` is an optional case-insensitive substring match against
keywords and aliases; `-b/--bodies` extends the match into strand bodies. `-f/--format`
selects `table` (the default), `names`, or `json`. Both subcommands accept
`-p/--project REF` the same way `sase repo`, `sase workspace`, and `sase memory` infer a
project from the current directory when `-p` is omitted. An on-demand web's table title
notes `roster on demand`. For the audited catalog read behind the index, use
`sase memory read roster:<web> -r "<why>"` (see [Reading strands](#reading-strands)).

### Reading strands

`sase memory read` and `sase memory show` accept four selector shapes in one variadic
batch, and the whole batch resolves before anything is printed or logged:

- a flat note name, e.g. `generated_skills.md`
- a bare web name, e.g. `glossary`, which reads every strand in that web
- a `web:keyword` strand reference, e.g. `glossary:stitch`, resolved by canonical
  keyword, alias, or an unambiguous prefix
- a `roster:<web>` catalog read, e.g. `roster:glossary`, which reads the web's titles
  and summaries with no bodies

```bash
sase memory read glossary:stitch -r "Need the stitch/patch vocabulary"
sase memory read glossary:stitch glossary:patch "Agent Hood" -r "Need the patch/stitch/hood vocabulary"
sase memory read glossary -r "Need the whole glossary"
sase memory read roster:glossary -r "Need the glossary catalog"
sase memory read roster:glossary glossary:stitch -r "Need the catalog plus one term"
sase memory show glossary:stitch
sase memory show glossary:stitch -d 0 -f markdown
sase memory show roster:glossary
```

A `roster:<web>` read prints one `MEMORY ROSTER` section: a count-and-description line,
the web's managed roster exactly as `sase memory web show` indexes it (summaries and
supersession markers included), and a footer naming the `web:<keyword>` read for one
entry. Strand bodies never appear, and no `## Linked References` section is emitted. It
works for `always` webs too, prints through the same Markdown, rich (a `MEMORY ROSTER`
grid with a `count · always|on demand` chip, the dim description, the roster as
Markdown, and the dim footer), and JSON shapes (`read`/`show -f json` carry a top-level
`rosters` list with `web`, `label`, `strand_noun`, `count`, `roster`, `roster_loading`,
`read_when`, per-entry `number`/`keyword`/`slug`/`summary`/ `supersession`, and the
exact roster `markdown`), and records one audited event before printing like any other
read.

A bare web selector for a web whose roster loads on demand is refused before anything is
printed or logged — a bare read of such a web would print every strand body by accident:

```text
sase memory read: decisions loads its roster on demand, so a bare `decisions` read would print all 31 decision bodies.
  roster:     sase memory read roster:decisions -r "<why>"
  one entry:  sase memory read decisions:<keyword> -r "<why>"
  every body: add -a/--all-strands
```

Pass `-a/--all-strands` to let a bare web selector print every strand body anyway. The
guard lives only in the `read`/`show` CLI path: plan memory decisions, TUI re-reports of
a historical bare read, and the Memory panel's strand preview keep resolving bare webs
without it. A historical bare read still reproduces because the generated memory-read
report adds `-a` to its `sase memory show` command whenever a selector is a bare web
name.

`web:keyword` is an explicit read-time addressing alias, not a runtime trigger: nothing
scans a prompt for glossary phrases at read time, and nothing auto-injects context. Pass
every strand you need in one command: shared related strands print once, and a batch
that names an unknown strand reports every unresolved reference at once, prints nothing,
and exits 1.

Markdown output labels every flat note in a multi-note or mixed batch as
`---------- MEMORY FILE: <canonical-path>` and every web section as
`---------- MEMORY WEB: <slug>`. Each of those headers starts on a new line after one
blank line, including the first header in the command output, so file boundaries remain
unambiguous when several bodies are concatenated. The exact one-note case stays
header-free for backward compatibility and appends that note's nested `## Children`
section. Multi-note and mixed Markdown batches currently omit the per-note children
sections; read a parent note by itself when you need its child list.

A web whose effective `link_reference` is `implicit` — `glossary` is one — additionally
walks the recursive closure of strands each requested strand's body mentions by phrase,
merged with any authored `[[...]]` / `![[...]]` links; see [Memory Links](#memory-links)
below for the frontmatter that controls this and for inline versus reference link
rendering. Every related strand shows why it appeared: which requesting strand's body
mentioned or linked it, and the matched phrase or link. `-d/--depth N` caps the
recursion (`-d 0` prints only the requested strands and lists every link as a reference;
the default is unlimited). `-f/--format` selects `markdown` (the default for
`read`/`show`), `rich` (a styled terminal view), or `json` (the closure with full
provenance). This is not an audited read when used with `show`; agents must use `read`.

Every audited read requires a non-empty reason via `-r`/`--reason` and agent attribution
the same way as [Audited Reads](#audited-reads) above, and the event records the
requested selectors, every related strand the closure added, the depth limit, and the
total bytes served. A `glossary:<keyword>` read also appears in the `GLOSSARY` lane of
the agent Main deck in [sase's TUI](../tui/agents-main-deck.md#agents-tab-main-deck-1)
alongside events created before the migration; selecting that lane's numbered hint pages
a generated report of the read's output.

`sase memory log --include glossary` folds in audit events recorded under the retired
pre-web `sase glossary read` command, so historical reads stay visible. Its parser lives
under `sase.memory`; the package has no `sase.glossary` module.

### Browsing and editing strands

sase's TUI [Memory panel](../tui/prompt-completion-panels.md#memory-panel) is the
browse-and-edit surface for webs and strands alongside flat notes: expand a web row to
walk its strands, follow the same relation chips `read`'s closure walks, and use `a`/`d`
to add or delete a strand — `a` on a web row opens an add-strand form, `d` on a strand
row confirms a delete after showing its aliases, body, source path, and reverse mention
references. There is no CLI write path for strand content. Add/delete uses the panel's
tracked mutation engine, which validates frontmatter, checks catalog ambiguity and
digest conflicts, and updates the descriptor roster. To change an existing strand body
or web descriptor, press `o` in the panel and edit its source in `$EDITOR`. Publish
either route through the panel's normal `sase memory init` flow described in
[Memory panel](../tui/prompt-completion-panels.md#memory-panel).

### Strand supersession

A strand may declare that it was superseded inside its free-form `metadata` mapping —
there is no separate top-level frontmatter key:

```yaml
metadata:
  status: superseded-in-part
  superseded_by:
    - decisions/webs-render-in-their-own-section
    - decisions/memory-links-are-authored
```

`status` recognizes only `superseded` (the whole record) and `superseded-in-part` (some
of it). Every other value, including `accepted`, is left alone. `superseded_by` is one
non-empty target or a list of them, in any form `[[...]]` accepts. The scope of a
partial supersession lives in the strand body next to the retired passage, carried by an
authored `[[...]]` back-link on the older record; do not reword or delete the accepted
body beyond adding that mark.

The roster shows the mark (`_[superseded by ...]_` or `_[partly superseded by ...]_` on
a list roster; a bare `[superseded]` / `[partly superseded]` suffix on an inline roster)
and `sase memory read`/`show` print a status line after the strand's provenance.
Annotation never hides a strand. `sase doctor` and `sase memory init` report
disagreements between the declaration and the body as warnings, not blockers.

## Memory Links

A flat note, a memory-web descriptor, and a strand can each declare how the links in
their body are detected and rendered:

- `link_reference: explicit | implicit | none` (default `explicit`) controls detection.
  `explicit` honors only authored `[[target]]` / `![[target]]` links. `implicit` keeps
  those and adds phrase-matched mentions the way `glossary` always has. `none` disables
  both — authored `[[...]]` renders as plain text with no Linked References section, the
  escape hatch for a note that discusses the syntax itself.
- `link_rendering: reference | inline` (default `reference`) controls how a detected
  link renders: as a listing in a `## Linked References` section, or expanded inline in
  the read output. Flat-note inline links append the target note body at the bottom of
  the note read, while strand inline links expand through the web-section renderer the
  way `glossary` mentions are today. `![[target]]` always forces that one link inline
  regardless of the strategy; `[[target]]` defers to `link_rendering`.

A strand's own frontmatter overrides its web descriptor's, which overrides the built-in
default; a flat note uses its own frontmatter or the default. The web-descriptor key
`closure: mentions` is still accepted as an alias for `link_reference: implicit`, and
`closure: none` for `link_reference: none`; declaring both `closure:` and
`link_reference:` on one descriptor is a validation error.

Author a link as `[[target]]` or `![[target]]` in the note body (never in frontmatter),
resolved in this order:

1. `web:keyword` — a strand reference, resolved the same way `sase memory read` resolves
   a `web:keyword` selector (canonical keyword, alias, or unambiguous prefix).
2. `web/slug` — a strand reference by file slug.
3. `note.md` — a flat note.
4. A bare token — resolved against the linking strand's own web first, then a flat
   note's file stem, then a web's slug.

Links inside fenced or inline code are never scanned. A link to the note or strand that
contains it is dropped. A target that fails to resolve renders on an `Unresolved:` line
at the end of the Linked References section rather than failing the read; `sase doctor`
reports unresolved links and invalid `link_reference` / `link_rendering` values as
warnings, not blockers.

`sase memory show`/`read` append a numbered `## Linked References` section (or, in
`rich`, a `Linked References` block) after any `## Children` section, one entry per
resolved reference-rendering link, each showing the target's selector, label, and
summary or description. A target that is always-loaded context — a `type: core` note or
a web descriptor — is marked `(always-loaded core memory — already in your context)`
instead of a read suggestion, because `sase memory read` refuses those targets. A target
the same unit already prints — the requested note or strand itself, a flat child note
rendered inline, or a strand an inline link expanded into the section — is never listed,
so a back-link between rendered targets adds no entry. The `json` format carries the
same data as `linked_references` on the note or web-section payload, plus per-note and
per-node `links` lists distinguishing `inline` from `reference` targets. A unit with no
reference-rendering links emits no section.

## Related

- [Memory](index.md) — the memory reference hub.
- [Memory history](history.md) — browse changes to memory records.
- [Instruction bundles](instruction-bundles.md) — inspect generated instructions.

## `sase memory`

With no subcommand, `sase memory` defaults to `sase memory list`.

<a id="cli-options-22"></a> Moved to [sase memory](memory.md#sase-memory).

<a id="command-behavior-14"></a> Moved to [Memory](memory.md#command-behavior-14).

## Command behavior {#command-behavior-14}

`read` and `show` resolve each selector from the project's `sase/memory/` first and fall
back to `~/sase/memory/`, except that [`-p`](#another-projects-memory) never leaves the
named project. The whole batch is resolved before anything is printed or logged, so one
unknown selector fails the request. `-f/--format` accepts `markdown` (the default),
`rich`, or `json`. `-d/--depth N` caps link and mention closure recursion (unlimited by
default); `-d 0` prints only the requested selectors and lists every link as a
reference. See [Memory](#audited-reads) for attribution and log details.

Examples:

```bash
# read requires SASE agent identity
sase memory read generated_skills.md --reason "Need generated skill context"
sase memory read glossary:stitch glossary:patch -r "Need the terms"
sase memory show generated_skills.md -f rich
sase memory web show glossary agent
sase memory log
sase memory log --path generated_skills.md
sase memory log --id <read-id>
```
