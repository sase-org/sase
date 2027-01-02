---
title: Plan commands
description: The SASE CLI commands and bead integration for saved plans.
---

# Plan commands

This page describes how SASE commands and beads work with saved plans.

## CLI

The `repo` and `plan` command groups manage SDD storage and plans. The `bead` group
launches work from saved plans.

| Command                              | Purpose                                                                                                |
| ------------------------------------ | ------------------------------------------------------------------------------------------------------ |
| `sase repo init`                     | Initialize configured sidecars, generated guides, config, and the repository ignore rule               |
| `sase init repo`                     | Alias for `sase repo init`                                                                             |
| `sase repo path REPO`                | Print a primary or sidecar path; `-e/--ensure` materializes the selected sidecar                       |
| `sase plan links [list]`             | Print each prompt/plan artifact link and whether its reverse link is intact                            |
| `sase plan links refresh`            | Preview header-block reconciliation; `-w/--write` applies, `-P/--plan REF` scopes, `-j/--json` reports |
| `sase plan links repair`             | Preview canonical link migration; add `-w/--write` to update unambiguous pairs                         |
| `sase plan links validate`           | Validate links; `-j/--json`, `-q/--quiet`, and `-W/--show-warnings` tune output                        |
| `sase plan search`                   | Search or browse tale, epic, legend, prompt, and document-sidecar (for example research) artifacts     |
| `sase plan show [TARGET]`            | Resolve any plan reference form and render it; `-f/--format` picks full/compact/json/raw               |
| `sase plan validate`                 | Validate by authored tier; `-e/--explain`, `-j/--json`, and `-q/--quiet` tune output                   |
| `sase plan propose PLAN_FILE`        | Submit an agent-authored Markdown plan for approval                                                    |
| `sase bead work TARGET [TARGET ...]` | Launch plan files, epic beads, or tasks in order. `-n/--dry-run` previews the launch                   |

`sase plan propose` runs inside a SASE agent. It saves the proposal and returns
`Staged`; the approval gate is published after host completion. The root agent finishes
through `/sase_final`. See
[Handoff completion](../agents/agent-sessions.md#handoff-completion).

The link subcommands accept `-p/--path`, which may point at an SDD root or a project
root. Bare `sase plan links` defaults to `sase plan links list`. Validation does not
check that a plan has a paired prompt file or that a `PROMPT` bullet's target exists —
prompts live in the agents-sidecar archive and are validated separately by
`sase agent prompts validate`. For all three tiers, `sase plan links validate` checks
that the frontmatter parses and any `PROMPT` bullet uses the correct link kind and
placement. For tales and epics it also checks the tier, the header block format
(`header-invalid`), and the target of a `PARENT` link. These checks report errors unless
explicitly allowlisted for existing data.

The `PARENT` check is scoped to what the current workspace owns. Plans are published to
the store asynchronously, so a phase plan can land before the epic plan its `PARENT`
points at, and every workspace holding that snapshot would otherwise fail on a file none
of its agents wrote or can produce. An unresolvable `PARENT` is therefore a
`parent-missing-target` error only when the plans checkout reports local changes to the
referencing plan — the case the current agent can actually fix — and a
`parent-unpublished` warning when that plan is already published and merely waiting on
its parent to land. A plan tree that is not a usable git checkout stays strict, and
`sase plan links repair` reports both codes so the condition is never silent.

`sase plan links validate` hides warning-severity issues from its text output by default
— the summary line still reports the warning count and appends
`(use --show-warnings to display)` so they remain discoverable without scrolling through
noise on the happy path. Pass `-W/--show-warnings` to print each warning. JSON mode
(`-j/--json`) and exit codes are unaffected by `-W`.

For a repository whose own `sase/sase.yml` sets `repo_type` or `is_sase_managed: true`,
the `sase repo init` command materializes the provider-selected store. On GitHub it
finds or creates every enabled configured sidecar, deriving `<owner>/<repo>--<role>` for
unpinned roles such as plans and research and honoring explicit repository pins. It
writes each repository's deterministic README and infographic asset, pushes generated
drift, and only then records the split store. Provider errors fail setup instead of
falling back to local storage. Missing or false markers make the command and `--check`
successful no-ops before provider work; invalid local configuration fails safely.
`sase init repo` exposes the same flow and the same `-c/--check`, `-d/--diff`, and
`-C/--no-commit` flags; both act on the repository containing the current directory.

Before explicit initialization creates a missing GitHub sidecar, it asks a default-no
question naming the role, repository, visibility, and host. Only `y` or `yes` approves.
Blank input, any other answer, EOF, interruption, and non-interactive stdin cancel with
a nonzero exit before repository or local-state mutations. An existing remote sidecar
connects without this creation prompt. `--check` remains offline and non-interactive,
and neither bare `sase init --yes` nor its generic initializer approval authorizes
repository creation.

Keep conceptual details here in `docs/reference/work-units/plans.md`; generated guides
are safe to overwrite, so do not put hand-maintained conceptual prose in those README
files. Reserved roles and the shipped `research` presentation preset pair their
generated README with an illustrated directory map, while other document sidecars
receive only their deterministic description-based README.

Bare-git projects normally do not need a manual `sase repo init`: SASE runs the same
generated-file refresh during repository setup, workspace materialization, and the first
in-tree SDD write. The explicit command remains useful for manual refreshes and
`--check` drift audits.

## Bead Integration

For an epic or legend, `sase bead work <plan-file>` initializes the
[bead issue tracker](beads.md) automatically when its resolved store does not have one
yet:

- **In-tree mode**: Beads are stored in `sdd/beads/` at the project root.
- **Local mode**: Beads are stored in `.sase/sdd/beads/`; `.sase/sdd/` is a standalone
  git repo.
- **Separate-repo mode**: Beads are stored in `.sase/sdd/beads/` inside the sidecar
  checkout.
- **Split sidecar mode**: Schema-3 projects store beads at the root of the active
  workspace's `--beads` repository, materialized on demand. Schema-2 projects retain
  `beads/` in the `--plans` clone.

Plan-like beads carry a `tier` value:

- `plan` for ordinary non-epic implementation plans.
- `epic` for executable multi-phase plans.

Standalone tasks have no bead tier and need no plan file to launch. See the
[standalone task workflow](bead-triage.md#standalone-task-workflow) for creation and
triage and [task launches](bead-work.md#task-launches) for the worker and swarm rules.

A legend is a plan tier. Both `tier: epic` and `tier: legend` use the `epic` bead tier.
On the first launch, `sase bead work <plan-file>` validates and archives the file,
creates the epic and phase beads, records dependencies, then saves the epic ID in
`bead_id` before launching the agents. Reruns resume the linked epic. If the linked bead
is missing from an existing store or belongs to another plan, SASE warns and creates a
replacement. A missing store or a link to a non-epic bead stops the launch. See
[plan-file launches](bead-work.md#plan-file-launches).

A `tier: tale` file creates no bead. `sase bead work <tale>` starts its coder on the
task bead that the tale names. See [tale plan files](bead-work-tales.md).

Phase commits carry a `SASE_BEAD=<id>` footer linking them to the phase bead.

For smaller plans, commit messages include a `SASE_PLAN=<path>` tag pointing back to the
plan file. The path is relative to the repository that owns the plan:
`sdd/plans/<YYYYMM>/<name>.md` for in-tree storage and `plans/<YYYYMM>/<name>.md` for
local or separate-repo stores. In a split `--plans` repository, it is
`<YYYYMM>/<name>.md`. Agents can also build paths from the kind-specific root, for
example `$SASE_SDD_PLANS_DIR/{YYYYMM}/{name}.md`.

## SDD repository and plan commands

SDD initialization/path resolution lives under `sase repo`; artifact browsing and
prompt/plan link maintenance live under `sase plan`. Link commands accept `-p/--path`,
which may point at an SDD root or a project root. Bare `sase plan links` defaults to its
`list` child.

<a id="cli-options-30"></a> Moved to [sase plan](../cli/plan.md#sase-plan-links).

## `sase plan`

With no subcommand, `sase plan` defaults to the `sase plan list` dashboard.

<a id="cli-options-46"></a> Moved to [sase plan](plan-cli.md#sase-plan).

<a id="command-behavior-30"></a> Moved to
[Plan commands](plan-cli.md#command-behavior-30).

## Command behavior {#command-behavior-30}

`sase plan list` prints a Rich dashboard by default and emits a stable JSON projection
with `summary`, `proposed`, `approved`, and `rejected` keys when `-j/--json` is set.
Repeat `-s/--status` with `approved`, `proposed`, or `rejected` to render or serialize
only those sections; unrequested JSON section keys are omitted, while summary counts
continue to describe the full collected view. `-n/--limit` controls the maximum rows in
each Approved and Rejected history section (default `10`, with `0` meaning unlimited).
Proposed rows are always shown in full, leading with the plan `name` (shortest unique
form, dim `id_prefix` below) and a ready-to-paste approve/reject hint line. `-t/--tier`
composes with both filters. Proposed `--json` rows carry the same `name` field alongside
`id_prefix`. The JSON summary includes `status_filter`, `tier_filter`, and a non-default
`limit` when applicable, plus `approved_scan_truncated` if a finite artifact scan may
have omitted older approvals.

Use the Proposed row's plan name as the selector for `sase plan approve` or
`sase plan reject` (the row's `id_prefix` still works); omitting the selector is valid
only when exactly one pending proposal exists. The Rejected rows are inferred from
archived proposal files that are not represented by current proposed or approved state,
so they are historical records only.

### Approval kinds

For a pending proposal, `sase plan approve <name>` answers the plan's review request
(its gate). The plan's `tier` determines which choices the gate accepts.

| Pending tier | CLI choice                                                | Result                                        |
| ------------ | --------------------------------------------------------- | --------------------------------------------- |
| `tale`       | Omit `--kind`, use `--kind tale`, or use `--kind approve` | Commit the tale to SDD, then launch its coder |
| `tale`       | `--kind commit`                                           | Commit the tale without starting a coder      |
| `epic`       | `--kind epic` or `--kind approve`                         | Launch bead work for the epic                 |
| `legend`     | `--kind legend` or `--kind approve`                       | Launch bead work for the legend               |

A pending epic or legend requires an explicit kind. The gate keeps its authored tier.
For a tale, the [review modal](../tui/agent-workflows.md#plan-workflows) also lets the
reviewer launch just the coder by clearing the commit checkbox.

**Without a live gate**, `sase bead work <plan-file>` launches an epic or legend, or the
coder of a [tale with a task bead](bead-work-tales.md). Direct
`sase plan approve <file>` validates the file as a tale. Here `--kind approve` runs only
the coder, `--kind commit` saves only the tale, and `--kind tale` does both. An epic or
legend file requires an explicit kind even for this single-tale route.

`-m/--model` selects the coder model and `-p/--prompt` adds coder instructions.
`-w/--wait` accepts comma-separated agent names, `turn=<agent>`, `bead=<id>`, and
`hood=<name>` to hold the coder or the initial wave of phases. `sase plan reject`
records the rejection first, then attempts to dismiss the matching planner and stop it
if it is still running.

### Search and validation

`sase plan search [query]` scans plans in the resolved SDD store (the `repo` source) and
the machine-local `~/.sase/plans/` archive. The query matches a literal substring,
ignoring case. Omit it to browse.

| Option               | Effect                                                                                                                                                                                         |
| -------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--source`           | Search `all` (default), `repo`, or `local`.                                                                                                                                                    |
| `--kind`             | Filter only the repo results by `tale`, `epic`, `legend`, `prompt`, or a configured document role such as `research`. Repeat for multiple kinds. An unknown kind prints the available choices. |
| `--status`           | Match frontmatter status `wip` or `done`. Repeat to include both.                                                                                                                              |
| `--since`, `--until` | Bound the creation date, inclusively. Use `YYYY-MM-DD`, `YYYY-MM`, `YYYYMM`, or a relative duration such as `14d`.                                                                             |
| `--sort`             | Order by `relevance` (default with a query), `recent` (default without one), or `title`.                                                                                                       |
| `--limit`            | Show up to 20 matches by default. Use `0` for all matches.                                                                                                                                     |
| `--format`           | Choose `compact` (default), `full`, `json`, or `markdown`.                                                                                                                                     |

`sase plan validate <plan_file>` infers the validation schema from the authored `tier`;
it no longer accepts `-t/--tier`. `--explain` prints tier-specific authoring guidance
before human results or adds it to the JSON envelope, while `--quiet` suppresses only
the successful human summary and the
[research reminder](plan-format.md#research-reminder). See
[Plan Frontmatter Schema and Validation](plan-format.md#plan-frontmatter-schema-and-validation)
for diagnostics and exit codes.

## Related

- [Plans](plans.md)
- [Plan format](plan-format.md)
- [Starting bead work](bead-work.md)
