---
title: Bead pages
description: The generated pages that present bead records and their relationships.
---

# Bead pages

This page describes how SASE presents bead records in generated pages.

## Bead Pages {#bead-pages-1}

Projects with a hosted beads sidecar can publish one Markdown page per bead. Pages live
in the `--beads` repository under `pages/<root>/`, where `<root>` is the bead ID segment
before the first dot. The root bead renders as `pages/<root>/README.md`; descendants
render as `pages/<root>/<bead-id>.md`.

An [artifact reference](../artifact-references.md#project-context) such as
`@bead:<bead-id>` addresses the generated page. In prompts and `sase artifact show`, a
full ID determines the path in the selected project's beads sidecar. A short ID first
has to identify one bead in that project's store. Both forms need the page to exist
locally and reject `#L`, `#page=`, and `#t=` fragments.

Hosted links use a different lookup. [Links tables](../artifact-links.md#rendering) and
[evidence lookup](../artifact-references.md#evidence-lookup) can point to another
project's hosted page when the full ID's prefix identifies a single owner. A hosted URL
can exist before the page has been published.

A new bead's first page is part of the commit that creates it. The hosted page becomes
available after that commit is pushed. `sase bead pages refresh --write` can backfill or
repair pages for beads that predate seeding.

Pages are generated projections, not hand-maintained state. They are rebuilt from the
canonical bead event store plus the primary repository's commit history, and they link
to the bead's plan, artifact references, parent and child beads, dependencies,
associated agents, and commits. Current commits use a structured `SASE_BEAD=<id>` footer
tag instead of a subject-line parenthetical; historical commits with trailing
`(<bead-id>)` subjects are still recognized when the ID exists in the store. Published
agent and session pages in the agents sidecar link back to the bead they worked, so the
bead↔agent relationship is navigable in both directions.

Each page's identity block also renders the bead's creator as `**Created by:** <name>`,
between `**Owner:**` and `**Assignee:**`. It links to the creator's hosted
agents-sidecar page when one resolves and otherwise renders as inline code with no link;
a bead with no recorded creator omits the fact entirely.

When a task type declares
[section fields](../../contribute/plugin-api.md#task-type-plugins), the page shows each
one under its own heading above `## Description`. Long values are truncated like other
page prose.

When agents that follow a bead have saved contributions, the page lists them under
`## Contributions`: each agent's outcome, model, summary, and references. They can
appear after the bead has closed.

A bead with [runs](beads.md#runs-on-a-bead) has a `## Runs` list with each run's state,
and a run's identity block has `**For:** <bead>`. When a run's lineage is refreshed, the
page of the bead it works on is refreshed too.

```bash
sase bead pages refresh                 # dry run; writes nothing
sase bead pages refresh --write         # write changed pages and commit one beads-sidecar batch
sase bead pages refresh --bead beads-1  # refresh one lineage
sase bead pages refresh --json          # machine-readable report
sase bead pages url beads-1.2           # print the hosted URL for one bead
```

A seed page is rendered from the bead store alone: it carries the bead's identity,
prose, links, lineage, and dependencies, but no associated agents or commits. Seeding
never overwrites an existing page. Agent, commit, and phase associations are filled in
by the first `SASE_BEAD=` commit for that lineage or by
`sase bead pages refresh --write`. Per-commit publication refreshes the committed bead's
lineage after a `create_commit` or `create_pull_request` workflow that carries
`SASE_BEAD=`. A seeded page keeps the bead's birth-time status until one of those
refreshes it. The shared `pages/README.md` roster is owned by `sase bead pages refresh`,
so neither seeding nor regular commits rewrite a file every active agent could touch.
`sase bead show <id>` prints a `PAGE` section when the local sidecar remote and branch
resolve to a hosted URL; `--format json` includes `page_url` in the same case. Its
`CREATED BY` section similarly links agent-created beads to the corresponding hosted
agents-sidecar page. An epic agent clan's summary panel also shows its epic bead's
hosted page URL when one resolves; run `sase plan links refresh` to repair a plan whose
`BEAD` bullet predates hosted links. Epic clan summaries place the label and complete
URL on one logical line, with no SASE-authored break or whitespace inside the address. A
panel too narrow for the composed row moves the whole address to the next row
flush-left, so terminal URL matchers and copy/paste always see the complete target.

## Related

- [Bead storage](bead-storage.md)
