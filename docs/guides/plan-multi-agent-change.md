---
title: Plan a multi-agent change
description: Turn a large change into a reviewed plan whose phases agents work through.
---

# Plan a multi-agent change

This guide turns a change that is too large for one agent into a reviewed plan with
ordered phases. It assumes the goal is clear but the decomposition is not; if the work
fits one agent, run it directly instead.

## Before you start

You need a checkout where `sase` runs and a project with plan storage configured. No
running agent is required.

## 1. Write the plan file and validate it

Save the plan as `sase_plan_feature.md`. Follow the
[epic example](../reference/work-units/plan-format.md#epic-example) for the frontmatter.
Set `tier: epic`, give the plan a title and goal, and list the phases in dependency
order. Describe the work for each phase in the body.

Check the file before review.

```bash
sase plan validate sase_plan_feature.md
```

Fix any errors the validator reports and run it again until validation passes.

## 2. Review and launch the plan {#2-propose-the-plan-and-get-it-approved}

Preview the launch without creating beads or starting agents.

```bash
sase bead work sase_plan_feature.md --dry-run
```

Review the plan and preview together. Check that phases in the same wave can run
independently. Add missing dependencies to `depends_on` and preview again. Launch after
approval. `--yes` skips the launch prompt.

```bash
sase bead work sase_plan_feature.md --yes
```

Copy the ID from the final `Epic:` line of the launch output.

## 3. Follow the phases through

Find the epic in the list. Replace `<epic-id>` with its ID and keep both dots to show
its phases.

```bash
sase bead list
sase bead show "<epic-id>.."
```

The land agent finishes the epic once phase agents succeed and phase beads close.

## If it goes wrong

If the launch fails, use the resume command in the error output when available. For a
phase that never starts, see [Unstick a queued agent](unstick-queued-agent.md).

## Related

- [Spec-driven development](../reference/work-units/plans.md) — plan tiers, storage, and
  the approval flow.
- [Beads](../reference/work-units/beads.md) — phases, dependencies, and tracking
  commands.
- [Work units](../concepts/work-units.md) — when to use a plan over a goal or a Patch.
