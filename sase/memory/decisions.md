---
web: true
description:
  Architectural decision records — accepted choices, their rejected alternatives, and
  what would reopen them.
roster: list
roster_label: DECISIONS
strand_noun: decision
roster_loading: on_demand
roster_read_when:
  - before writing or revising a SASE plan; cite each governing decision as
    `decisions:<keyword>`
  - when performing research, to find decisions related to the question before
    recommending anything
  - before changing behavior a decision may govern when no plan already cites it
---

# Decisions

A decision record is not a design doc or a subsystem overview — those go stale as the
code changes underneath them. A record is immutable once accepted: if the project
changes course, a new record is written and the old one is marked superseded with a
`metadata.status` plus `superseded_by` mark and a `[[...]]` back-link, never edited in
place. Each record states the claim, why it was chosen over the credible alternatives,
what it costs, and the condition that would reopen it.

<!-- sase:strands -->

1. **A Gate Never Blocks An Agent** (`gates-never-block`)
   - _[partly superseded by `handoffs-end-through-host-completion`]_ Creating a gate
     from inside an agent ends that agent's turn; continuation is a gate shell's
     follow-up, never a wait.
2. **A Run Links To Its Bead** (`run-links-to-its-bead`)
   - A run that works on an existing bead is a separate bead that names it in works_on
     and blocks it, never a child of it.
3. **A Stop Needs A Request** (`stop-needs-a-request`)
   - SASE believes that an agent or watched command was stopped only when someone asked
     for it; an exit with no saved request counts as cut off, so it can come back.
4. **Adapters Normalize Harnesses** (`adapters-normalize-harnesses`)
   - Each provider adapter makes its CLI harness conform to the single-turn contract
     instead of the host modeling private wait semantics.
5. **Agents Are Single-Turn** (`single-turn-agents`)
   - _[partly superseded by `handoffs-end-through-host-completion`]_ A SASE agent run is
     one provider turn; continuation is always mechanical, never a promise to resume.
6. **Agents-Sync Is Publish-Only, The Import Leg Is Deleted**
   (`agents-sync-publish-only`) - Epic sase-ws deleted the entire agents-sync import leg
   (v1, v2, and the ACE incomplete-import UI); the module only publishes agent
   prompts/pages outward now, and one explicit purge command is the sole supported
   operation on leftover imported local state.
7. **Audit Rows Belong To The Reader** (`audit-rows-belong-to-the-reader`)
   - Every memory read is filed once in the reading agent's launch-project log and names
     any foreign target inline.
8. **Below-Floor Human Boundaries Escalate Before a Human** (`escalation-floors`)
   - _[partly superseded by `below-floor-strands-escalate`]_ Host-enforced capability
     floors route below-floor human boundaries through one durable, same-session
     successor before a human sees them.
9. **Below-Floor Strands Escalate** (`below-floor-strands-escalate`)
   - No agent turn below the strand floor leaves a bead stranded without one at-floor
     recovery attempt; the actual final agent turn is chosen by one sase-core ordering.
10. **Canceling A Bead Stops Its Agents** (`canceled-bead-stops-agents`)
    - When a person cancels a bead, every agent launched for it is stopped with its work
      saved, and nothing new starts for it.
11. **Check-Full Is Explicit-Only** (`check-full-is-explicit`)
    - just check is the only agent-initiated verification recipe; just check-full runs
      only when explicitly instructed, typically to repair a CI failure.
12. **CI Is Two-Speed** (`ci-two-speed-split`)
    - Master pushes run a per-SHA fast gate, while the exhaustive CI matrix runs off the
      push path on a schedule and remains a release prerequisite through ci_watch
      freshness checks.
13. **Completion Is Host-Owned** (`host-owned-completion`)
    - _[partly superseded by `handoffs-end-through-host-completion`]_ An agent never
      creates commits, branches, or PRs; it submits a declaration and host-owned
      finalizers act.
14. **Expensive Commands Are Recorded Before They Are Admitted** (`record-before-admit`)
    - _[partly superseded by `guarded-recipes`, `explicit-handoff-fails-closed`]_ The
      sase tool control plane lands its ToolRun record first; prediction and admission
      only ever consume a corpus that already exists.
15. **Explicit Handoff Fails Closed** (`explicit-handoff-fails-closed`)
    - Explicit sase tool run -H fails closed when its ToolRun reservation cannot commit;
      foreground and monitor-start recording stay fail-open.
16. **Global Install Is Human-Only** (`global-install-is-human-only`)
    - just install and just install-dev refuse inside SASE agents and monitors unless
      SASE_GLOBAL_INSTALL_BYPASS holds a reason; agents propose global reinstalls
      through /sase_gate.
17. **Goal Ledger** (`goal-ledger`)
    - A goal is its own Rust-owned domain, not a bead type. State is immutable events
      plus live markers through the hidden clone, with O(unsettled) hot reads and
      shown-never-promised freshness.
18. **Goals Host Binds** (`goals-host-binds`)
    - The host binds every LLM turn to exactly one goal before spawn; agents only name
      or adopt their own draft and claim or keep open; only a human settles.
19. **Guarded Recipes Refuse Raw Agent Runs** (`guarded-recipes`)
    - A SASE agent runs a guarded recipe only inside sase tool run for that project
      root, or with an explicit bypass; the guard refuses anything else.
20. **Handoffs End Through Host Completion** (`handoffs-end-through-host-completion`)
    - A turn-ending handoff is staged, the turn completes through host completion, and
      the host then adopts the handoff.
21. **Hold Admission Uses Pull Evaluation With Fail-Open TTL** (`hold-pull-fail-open`)
    - Holds are one durable record per armer evaluated by each candidate at admission
      (pull), with optional TTL (default 2h, cap 12h), fail-open store reads, and
      release scoped to the armer session or shell end.
22. **Instructions Are Rendered Per Invocation And Delivered By Adapters**
    (`instructions-per-invocation`) - _[partly superseded by `readable-agents-md`]_ Each
    SASE root invocation gets one memory-built instruction bundle through an
    adapter-owned explicit channel, with SASE-owned native files suppressed.
23. **Legacy V1 Agent Transport Is Read-Only History, Not An Import Source**
    (`v1-import-retired`) - _[superseded by `agents-sync-publish-only`]_ The legacy v1
    agents-sync import leg is sunset behind v1_import_retired; v1 payloads stay readable
    as v2-adoption matcher evidence but are never materialized as new imported
    artifacts.
24. **Machine Artifact-Link Writes Stay Off the Primary**
    (`machine-link-writes-off-primary`) - Machine artifact-link mutations never target
    the sidecar clones nested under a project's primary checkout; the machine write lane
    is the hidden host-owned clone, and the primary converges only through pull-based
    auto-sync.
25. **Memory Links Are Authored** (`memory-links-are-authored`)
    - A memory file declares how its links are detected and rendered, and authors links
      inline as `[[target]]` / `![[target]]`.
26. **Memory Webs** (`memory-webs`)
    - _[partly superseded by `webs-render-in-their-own-section`,
      `memory-links-are-authored`]_ A keyed memory collection is a flat descriptor note
      plus a sibling strand directory, addressed web:keyword.
27. **Memory Webs Render In Their Own Section** (`webs-render-in-their-own-section`)
    - _[partly superseded by `rosters-load-on-demand`]_ A memory web's placement in
      generated agent instructions follows from its kind, not from a `type:` declaration
      on its descriptor.
28. **Native Helpers Return; Only Roots Declare** (`helpers-return-roots-declare`)
    - Only the host-launched root agent submits final declarations and runs turn-ending
      operations; native helpers and forks return their results to their parent.
29. **No Retrieval Mechanism Before Its Corpus** (`corpus-before-mechanism`)
    - SASE does not build memory retrieval or linking machinery ahead of a corpus that
      demonstrably needs it.
30. **One Telegram Bot Per Machine** (`one-telegram-bot-per-machine`)
    - _[partly superseded by `all-tag-read-only-commands`]_ Each machine runs its own
      Telegram bot in one shared private group, and every bot applies the same rules so
      that exactly one machine acts on a message.
31. **Plugins May Mount Top-Level Commands** (`plugin-commands`)
    - Plugins may mount top-level `sase <name>` commands through `sase_commands`;
      listen's standalone-only stance is superseded.
32. **Projects Are Shown By Name, Never By Directory Key** (`project-labels-never-keys`)
    - Project surfaces show PROJECT_NAME through the display snapshot; the directory key
      and spec filename are identity only, and long-lived processes revalidate at
      refresh boundaries.
33. **Receipts Prove Before They Skip** (`receipts-prove-before-they-skip`)
    - Verdict receipts are proof for host completion, never execution skip or reuse;
      reuse waits for measured content-equivalent repeat opportunity plus a hermeticity
      proof.
34. **Releases Ship A Frozen Commit** (`frozen-commit-releases`)
    - A sase release tests and publishes one frozen commit, and only its version bump is
      copied back to master.
35. **Rosters Load On Demand** (`rosters-load-on-demand`)
    - A web descriptor can replace its generated roster with an audited read pointer and
      declare when agents must read that roster.
36. **Running Agents Follow The Live Bead** (`live-bead-not-snapshot`)
    - _[partly superseded by `canceled-bead-stops-agents`]_ A running agent is judged
      against its bead as it is now, not as it was at launch; it must read each change
      before it finishes.
37. **Size Aliases Descend The Effort Ladder** (`size-alias-effort-ladder`)
    - Built-in size aliases run a model at xhigh on its first appearance from @xlarge
      down and one rung lower on each reappearance; every alias should span more than
      one provider.
38. **The @all Tag Takes Read-Only Commands** (`all-tag-read-only-commands`)
    - Telegram's @all tag lets the owner compare machines with explicitly listed
      read-only commands.
39. **The Committed AGENTS.md Stays A Readable Projection** (`readable-agents-md`)
    - The repo commits the full runtime AGENTS.md projection plus a CLAUDE.md copy,
      checked by CI; SASE runs still get per-invocation bundles, and agy, Qwen, and
      OpenCode stay on native AGENTS.md discovery.
40. **The Rust Core Is Required** (`rust-core-required`)
    - Shared backend behavior lives in sase-core with no Python fallback and no env-var
      backend switch.
41. **Triage Annotates; It Never Changes an Exit Code**
    (`triage-annotates-does-not-change-exit-codes`) - KNOWN needs an independent
    witness; triage classifies failure evidence without changing command outcomes.
42. **Usage Pacing Lets Smaller Tasks Borrow a Large Model** (`usage-pacing`)
    - With pacing enabled, spare weekly allowance lets @medium and @small borrow an
      @large entry at its configured effort when the agent starts.
43. **Verification Is Two-Speed** (`two-speed-verification`)
    - _[superseded by `check-full-is-explicit`]_ just check is the agent default and
      just check-full gates landing, because host capacity is the constraint, not test
      speed.

<!-- /sase:strands -->
