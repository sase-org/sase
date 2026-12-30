"""Tier-specific authoring guidance for ``sase plan validate --explain``."""

from __future__ import annotations


PLAN_DECISIONS_GUIDANCE = """A tale, epic, or legend may declare up to five Plan Decisions in a
`decisions:` frontmatter map; the reviewer answers them while approving the plan, and
the primary action always approves exactly the values on display. A decision with
`choices:` is a choice; one without is a toggle. Every decision needs an `ask` (one
line, at most 120 chars, phrased as a question where yes means do the work) and a
`default` (a YAML boolean for toggles, one choice key for choices). Choices need 2–5
entries with one-line consequence labels of at most 100 chars. Do not restate the
choice key, or a `Yes:`/`No:` prefix, at the start of its label; the label states the
consequence. Ids start with a lowercase letter, use only lowercase letters, digits, and underscores, and have at most
32 chars (choice keys at most 24); the YAML 1.1 words (`yes`, `no`, `on`, `off`,
`true`, `false`, `null`, and friends) and the reserved names (`approve`, `commit`,
`reject`, `feedback`, `coder_prompt`, `coder_model`, `wait`, `epic_launch_mode`,
`capacity`, `weight`) are rejected. An optional one-line `why` (at most 100 chars) explains an
ordinary decision's default. A toggle with `memory:` is a memory decision: a non-empty
list of memory selectors (`note.md`, `web`, or `web:keyword`) covering every memory
note the plan changes. A memory decision defaults to `true` only with one quote that
justifies it: `requested:` (3–300 chars) quotes the user's complete affirmative
request, or `corrects:` (3–300 chars) copies verbatim from the note's current text a
claim that is false or misleading, or that the plan's own work makes so. Otherwise it
defaults to `false`; never carry both. Memory decisions take no `choices:` and no
`why:`. Never author the system-written `answer:`, `decided_by:`, or `decided_via:`
fields. Mark the prose each
answer selects with `> [!decision] <id>`, `> [!decision] <id> = <key>`, or
`> [!decision] <id> = no` callouts. `phases[].when` is reserved and always an error.
Order decisions by importance with memory decisions last. Under `%auto`, embed only
memory decisions and make every other choice yourself."""

PLAN_HEADER_BLOCK_NOTE = """SASE owns the plan's provenance header block; do not author it. SASE writes and reconciles
the leading `PROMPT`, `PARENT`, `BEAD`, `AGENTS`, and `COMMITS` Markdown bullets itself, and `sase plan links refresh`
keeps them current. A hand-authored bullet that deviates from the canonical form is a validation error, not a style
choice: a link-shaped section (`PLAN`, `PROMPT`, `PARENT`, `BEAD`) must be a bolded key followed by exactly one
Markdown link and nothing else, and a list-shaped section (`AGENTS`, `ARTIFACTS`, `COMMITS`) must be a bare bolded key
whose entries are indented bullets.
In particular, name a parent plan through the `PARENT` bullet SASE writes, never through a `parent:` frontmatter
property: that property is deprecated and is migrated into the bullet."""

_PLAN_RESEARCH_GUIDANCE = """`research` is optional. When a report shaped the plan, name it: 1-5 entries, each with exactly `ref` and a one-line
`why` of at most 240 characters. `why` says what this plan takes from the report, not what the report is: "Sets the
takeover rules and the two refusals" is a good reason, and "Lead research report" is not. Leave the field out when no
report shaped the plan or you only checked a fact. A report written during the same effort is fine. Never name the same
report in a `links:` entry with `relation: derives-from`, and never name a private report in a public plans repository.
If the report belongs to another project, name it in the plan body with
`sase artifact read -p <project> <ref> "<why>"`."""

TALE_PLAN_EXPLANATION = (
    """A tale requires this frontmatter shape:

```yaml
---
tier: tale
title: Focused capability rollout
goal: Describe the outcome this plan will achieve.
size: medium
research:
  - ref: research:202612/rollout_options.md
    why: Sets the rollout order and the two cases it must refuse
---
# Plan: Descriptive title

Describe the implementation.
```

Every tale must declare `size: xsmall | small | medium`. Read `sase/memory/sase_sizes.md` with the `/sase_memory_read` skill before choosing it;
that note owns the size meanings, plan-first behavior, and model routing rules. `large` and `xlarge` are invalid tale sizes.

When the user asks for a stronger coder, a `large`/`xlarge` tale, a pool alias such as `"@large"`, `"@xlarge"`, or `"@xxlarge"` (quoted in YAML), or a concrete model such as `claude/opus@xhigh`, keep `size: xsmall | small | medium` and set top-level `model:`. Never copy the planner's own model onto `model:` unasked. `model:` accepts a single `@alias[@effort]` or `[provider/]model[@effort]` token, not inline `|` / `||` selectors.

The coder is expected to land a commit. Set the optional `expect_commit: false` only when the tale just runs commands
or verifies state, so finishing without a commit is its intended outcome, and say why in the plan body. Never use it to
excuse work that might turn out to be unnecessary: a coder that finds nothing to change reports that itself with a
typed `NO_COMMIT_REASON`.

"""
    + _PLAN_RESEARCH_GUIDANCE
    + "\n\n"
    + PLAN_HEADER_BLOCK_NOTE
    + "\n\n"
    + PLAN_DECISIONS_GUIDANCE
)

EPIC_PLAN_EXPLANATION = (
    """An epic requires a title and a non-empty ordered phase list:

```yaml
---
tier: epic
title: Workspace GC rewrite
goal: >
  Stale workspace checkouts are garbage-collected safely, and reclaim progress is visible.
research:
  - ref: research:202612/workspace_gc.md
    why: Sets which checkouts are safe to delete and the order to check them
phases:
  - id: core
    title: GC planner and safety checks
    depends_on: []
    size: medium
    description: "core: implement workspace selection and safety guards."
  - id: cli
    title: sase workspace gc command
    depends_on: [core]
    size: small
    description: "cli: add the CLI flow and progress reporting."
  - id: smoke
    title: End-to-end GC smoke exercises
    depends_on: [cli]
    size: xsmall
    description: "smoke: exercise successful and guarded cleanup."
---
# Plan: Descriptive title

Describe the implementation.
```

Phase IDs must be unique slugs. Dependencies may only name earlier-listed phases; do not use self, duplicate, unknown,
or forward references. Give every phase a `description` that starts with that phase's own `id` followed by `: `, then
briefly summarizes the phase's section of the plan body. Do not quote or repeat the section title — the phase's `title`
already names that section — and do not reference the plan file itself because `sase bead read` already displays it.
Every phase must declare `size: xsmall | small | medium | large | xlarge`. Choose it after reading
`sase/memory/sase_sizes.md` with the `/sase_memory_read` skill; that note owns the size meanings, plan-first behavior,
and model routing rules.

A phase's `model` is optional. Set it explicitly only when the user's prompt requested a specific model. For a phase
with no requested model, omit it so size-derived routing can choose the default. The optional top-level `model` selects
the tale follow-up or the epic's land agent.

Every `xsmall`, `small`, and `medium` phase agent is expected to land a commit. `large` and `xlarge` phases launch with
`#plan` to propose a tale or child epic and are not stamped for commits; each proposed tale or child epic carries its
own expectations. Set a phase's optional `expect_commit: false` only on an `xsmall`, `small`, or `medium` phase when
that phase just runs commands or verifies state, so finishing without a commit is its intended outcome, and say why in its
`description`. Never use it to excuse work that might turn out to be unnecessary: a phase agent that finds nothing
to change reports that itself with a typed `NO_COMMIT_REASON`. The field is per phase; an epic has no top-level
`expect_commit`.

"""
    + _PLAN_RESEARCH_GUIDANCE
    + "\n\n"
    + PLAN_HEADER_BLOCK_NOTE
    + "\n\n"
    + PLAN_DECISIONS_GUIDANCE
)

LEGEND_PLAN_EXPLANATION = (
    """A legend coordinates a multi-epic program backed by pre-existing research:

```yaml
---
tier: legend
title: Multi-epic platform program
goal: >
  Deliver the cross-cutting platform upgrade across coordinated child epics.
research: research:202612/platform_program.md
phases:
  - id: core
    title: Core platform runtime
    depends_on: []
    size: xlarge
    description: "core: design and land the core runtime child epic."
  - id: surface
    title: CLI and TUI surface integration
    depends_on: [core]
    size: xlarge
    description: "surface: wire CLI and TUI surfaces as a downstream child epic."
  - id: smoke
    title: End-to-end integration verification
    depends_on: [surface]
    size: small
    description: "smoke: verify the integrated program end to end."
---
# Plan: Descriptive title

Describe the program architecture and phase coordination.
```

A legend requires:
- `research`: a non-empty string scalar or a list of 1–5 unique entries, each a string or a `ref` with a one-line `why`,
  pointing to pre-existing, non-plan research (canonical non-plan artifact refs such as `research:202612/report.md` or clean repo-relative file paths;
  URLs, `plan:` refs, placeholders, and `..` / absolute paths are rejected). Never create or modify the research
  artifact during the planning turn, and read any artifact ref via `sase artifact read <ref> "<reason>"` before
  proposing.
- `phases`: at least 2 phases declaring `size: xlarge` (each `xlarge` phase commissions a child epic; smaller phases
  handle supporting prep, pilot, or integration work). Every phase must declare a non-empty `description` starting
  with `<id>: `.
- Top-level `size` and `expect_commit` are forbidden on legends; phase dependency, model, and per-phase
  `expect_commit` / `NO_COMMIT_REASON` rules match `epic`.
- Legends always require human review (never auto-approved) and escalate below-`@xlarge` planners to `@xlarge`.

"""
    + PLAN_HEADER_BLOCK_NOTE
    + "\n\n"
    + PLAN_DECISIONS_GUIDANCE
)

INVALID_PLAN_TIER_HINT = "Set a valid `tier: tale`, `tier: epic`, or `tier: legend` property in the plan frontmatter."

_PLAN_EXPLANATIONS = {
    "tale": TALE_PLAN_EXPLANATION,
    "epic": EPIC_PLAN_EXPLANATION,
    "legend": LEGEND_PLAN_EXPLANATION,
}


def plan_explanation(tier: str) -> str:
    """Return authoring guidance for one supported plan tier."""
    try:
        return _PLAN_EXPLANATIONS[tier]
    except KeyError as exc:
        raise ValueError(f"unsupported plan tier: {tier}") from exc


__all__ = [
    "EPIC_PLAN_EXPLANATION",
    "INVALID_PLAN_TIER_HINT",
    "LEGEND_PLAN_EXPLANATION",
    "PLAN_DECISIONS_GUIDANCE",
    "TALE_PLAN_EXPLANATION",
    "plan_explanation",
]
