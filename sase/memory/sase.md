---
type: core
parent: AGENTS.md
priority: 10
---

# SASE = Structured Agentic Software Engineering

## SASE Memory

SASE memory is this project's durable agent context: Markdown notes under `sase/memory/`
that render into your agent instructions (this project's `AGENTS.md` and each SASE
agent's per-invocation bundle). A note's kind — flat note or memory web — and a flat
note's `type:` frontmatter decide how it reaches you.

- **Core memory** (`type: core`) is inlined into your agent instructions (this project's
  `AGENTS.md` and each SASE agent's per-invocation bundle), so it is always in your
  context and is paid for on every turn.
- **Reference memory** (`type: reference`) is not inlined. Only its one-line description
  is listed in your agent instructions; read the body on demand with your
  `/sase_memory_read` skill, never by opening the file directly.
- **Memory webs** are keyed collections: a flat descriptor note (`sase/memory/<web>.md`)
  plus a sibling directory of strand files (`sase/memory/<web>/<slug>.md`). A web's
  descriptor is always inlined into your agent instructions; its roster is too unless
  the web loads its roster on demand (read with `sase memory read roster:<web>`); a
  strand body never is — read strands on demand with your `/sase_memory_read` skill
  (`sase memory read <web>:<keyword>`, for example `glossary:stitch`).

Memory files are not ordinary files: before you create, edit, or delete any of them — or
propose a plan that would — use your `/sase_memory_write` skill.

## Ephemeral `sase_<N>` Workspace Directories

SASE runs agents (like you) from ephemeral workspace directories, which are full clones
of the sase repo. These directories are named `sase_<N>` where `<N>` is some integer.
You need to be mindful not to run commands outside of these workspace directories.

IMPORTANT: Do NOT mention your workspace directory (or any sibling workspace directory)
in any plan files that you generate using your `/sase_plan` skill. The agent(s) that
implement the plan might not run in the same workspace directory as you!

## Repositories

Configured linked and sidecar repositories associated with this project:

- `sase-github`: GitHub VCS and workspace provider plugin for repository, issue, and PR
  workflows.
- `sase-telegram`: Telegram integration plugin for chat-driven SASE workflows and
  notifications.
- `sase-nvim`: Neovim integration plugin for SASE syntax, completion, and editor
  support.
- `sase-research-artifacts`: Installable artifact-reference plugin that provides the
  `@research` document provider, `research-highlights` file-hook template, and
  `#research*` macros.
- `sase-listen`: Standalone text-to-speech CLI for turning Markdown into chaptered,
  loudness-normalized MP3 audio editions and publishing private podcast feeds.
- `sase-bob`: Bob integration plugin that provides `sase bob` and coordinates task
  dispatch and result collection.
- `sase--research`: Durable SASE research reports and generated media used by research
  workflows.

When you need to read or modify files in any repository other than your own workspace
checkout, agents MUST use your `/sase_repo` skill first. This includes configured linked
repos and sidecars, another SASE project's repo, and any GitHub repo not linked to the
current project. Open different-project and unlinked GitHub repos as external repos
through the skill. Use the path it prints as the only path for reads and writes.

This rule applies regardless of transport. Fetching a repository's files or history over
the web — github.com file/blob/raw URLs, raw.githubusercontent.com, repo tarballs, or
GitHub-API/`gh` file-content reads — counts as reading that repo: open it with
`/sase_repo` (unlinked GitHub repos open as external repos) and read the local checkout
instead. Web tools remain appropriate only for content a checkout does not contain, such
as blog posts, docs sites, and GitHub issue/PR discussions.

**IMPORTANT**: The `sase artifact read <ref> "<reason>"` command MUST be used to read
artifacts (so the reads are audited) from sidecar repos. Do NOT read sidecar artifact
files directly or locate, clone, or web-fetch another repo's contents any other way than
by using `/sase_repo` or `sase artifact read`!

## SASE Final Declaration

Only the root SASE agent — the provider turn SASE launched — submits the final
declaration; if you were spawned or forked as a helper (a native subagent), return your
result to your parent instead. Before any normal response that ends this SASE provider
turn, use your `/sase_final` skill as the last action. This includes a final answer and
an incomplete-status response; an unfinished turn still declares so its work is
committed. Never end a turn to wait for a command or to resume later: nothing can wake
you, so hand long commands to `/sase_monitor` before starting them. Every root turn ends
through `/sase_final`, including handoff turns: a staged handoff is adopted by the host
after finalizers settle.
