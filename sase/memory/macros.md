---
type: reference
parent: AGENTS.md
description:
  Read before macros, prompt directives, or launching agents with git/gh VCS workflow
  blocks.
---

# Macros, Directives, and Launch VCS

## Invoke

- `#name` expands inline macros/workflows with `prompt_part`; `#!name` launches
  standalone YAML workflows. Marker starts the string or follows whitespace/`([{"'`;
  `# Heading` is ignored.
- Args: `#name(a, b)`, `#name(k=v)` (positional first), quoted comma/special values,
  `[[ ... ]]` multi-line text. A `[[` block closes at the first `]]` followed (after
  optional whitespace) by `,`, `)`, `}`, `|`, or the end of the args; any other `]]` is
  content. Quote the value when a literal `]]` must precede one of those terminators.
- Shorthands: `#name:arg`, `#name:a,b`, `` #name:`arg with spaces` ``, `#name+` =
  `#name:true`; line `#name: text` captures to blank line, `#name:: text` to next
  line-boundary directive. Line shorthands (`#name: text`, `#name:: text`,
  `#name(args): text`) bind their payload structurally and are never re-lexed as
  `[[...]]`, so commas, `]]`, `+`, and unbalanced parens in prose stay literal. `+`
  means a space only in the bare unquoted `#name:a,b` colon form.
- Names: `#ns/name`; `__` -> `/`; aliases `#c` -> `#commit`, `#p` -> `#propose`.
- Literal zones: fenced code and `%macros_enabled:false ... :true`. `$(cmd)` in args
  runs shell substitution. Bodies recurse.
- Memory: every flat, non-README `sase/memory/<stem>.md` (or home equivalent) with
  `type: core|reference` auto-expands as `#memory/<stem>` (no opt-in, no bare-name
  alias); project shadows home. Legacy `type: short|long` still parse as
  `core|reference`. No args, frontmatter stripped, no `## Children`, no
  `sase memory read` audit event. Ordinary macros/config/workflows cannot claim
  `memory/`.

## Directives

`%` directives are stripped before the model sees the prompt and use macro arg grammar.

| Directive                           | Alias  | Effect                                                                                                                                                                                                                                                                       |
| ----------------------------------- | ------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `%model:<m>`                        | `%m`   | Provider/model; aliases resolve provider; `@effort` ok; quote spaces with `%m("...")`                                                                                                                                                                                        |
| `%effort:<lvl>`                     | `%e`   | `none/minimal/low/medium/high/xhigh/max`                                                                                                                                                                                                                                     |
| `%id:<n>`                           | `%i`   | Agent ID; bare auto-name; `%id(<suffix>, session=<parent>)` session child                                                                                                                                                                                                    |
| `%clan:<name>`                      | `%c`   | Rootless parallel clan; member names must be inside `<clan>.` hood                                                                                                                                                                                                           |
| `%wait:<n>`                         | `%w`   | Dependency; bare = last named; `%wait(time=5m)` / `#t:5m` time floor; `%wait(agent, target=session\|turn)` pins session or current turn                                                                                                                                      |
| `%queue:<n>`                        | `%q`   | Runner-queue admission: positional `capacity` (`N`, `<M>x`, or `A/B`); `(capacity=, priority=/p=, weight=/w=, role=)`; `role=<name>` saves the fields for the session's turns of that role, such as a planner's coder                                                        |
| `%hold:<sel>` / `%hold()`           |        | Reverse-`%wait` admission hold on other queued agents and undispatched procs; running work immune                                                                                                                                                                            |
| `%proc:<cmd>` / `%proc::`           |        | Beta stand-alone process unit; `%queue` fields gate dispatch only, never held after dispatch                                                                                                                                                                                 |
| `%dispatch:<alias>`                 |        | Remote launch on an enrolled machine; exactly one selector, `local` reserved; details: [[dispatch.md]]                                                                                                                                                                       |
| `%tab:<name>`                       |        | Places the launch's presentation root; `%tab:main` is the default and is stored as absent; `%t` remains the retired tribe migration                                                                                                                                          |
| `%role:<name>`                      |        | Agent role (`default`, `planner`, `researcher`, `worker`, or one from `roles` config): sets default weight and capacity; repeats are fine, two different names fail; a coder is always `worker`                                                                              |
| `%final[:ops]`                      |        | Repeatable host-owned finalizer selectors; omit = defaults; no keywords                                                                                                                                                                                                      |
| `%repeat:<k>`                       | `%r`   | k serial, auto-wait-chained runs                                                                                                                                                                                                                                             |
| `%auto[:plan/tale/epic/manual/off]` | `%a`   | Auto-resolves plan and epic gates; bare approves and archives tales and launches epics; `:tale`/`:plan` and `:epic` limit which plan tier auto-resolves (the other tier asks); questions always wait for a human; `:manual`/`:off` turn auto off; other forms fail at launch |
| `%hide`                             | `%h`   | Hidden row                                                                                                                                                                                                                                                                   |
| `%{a \| b}`                         | `%alt` | Branch fan-out; `id=value` ids become suffixes; `%alt(...)` also works                                                                                                                                                                                                       |

`%model` is single-value; fan out models with `%{%m:opus | %m:sonnet}`.

`%wait` supports a `target=session|turn` keyword in parenthesized syntax. `session`
waits for the whole agent session; `turn` binds the session's current turn when the wait
is created. `%wait` also covers time floors; `runners=`/`priority=` permanently moved to
`%queue`/`%q` and raise a migration error on `%wait`. Authored `runners=` on `%queue` is
also a migration error naming `capacity=`. `%queue`/`%q` accept a positive `capacity`
(positional, colon or parenthesized) plus parenthesized
`capacity=`/`priority=`/`p=`/`weight=`/`w=`; `p` canonicalizes to `priority` and `w` to
`weight`. Capacity accepts fixed positive units `N` (whole numbers), a positive `<M>x`
multiplier with up to two decimal places, or a fraction `A/B` (both parts 1 to 1000, no
spaces). Each poll applies the exact share to the live `max_running_agents` limit, then
rounds up to a whole unit. Shares read back as trimmed multipliers when exact (`3/4`
becomes `0.75x`), otherwise as reduced fractions (`20/32` becomes `5/8`). A fixed `N`
replaces the global limit for this launch. Admission raises a smaller budget to the
launch's weight. Occupied load plus that weight must fit within that effective limit.
`%q:1` waits for zero occupied load for weights of at least 1 (smaller weights can share
it); authored `capacity=0` is rejected. Each canonical field may occur once per launch
unit across occurrences/aliases; disjoint fields compose, e.g.
`%w(builder, time=5m) %q(1, p=20)`. With `role=<name>`, each field may occur once per
role, as in `%q:10 %q(20, role=worker)`: 10 for this launch, 20 for its workers. The
line applies to the role a turn was given, never to one it asked for, and a plain
`%queue` in the turn's own prompt wins. Bare/empty `%q` never acquires `%wait`'s
previous-agent meaning.

`%hold` is the reverse of `%wait`: instead of making a new launch wait for other work,
it makes matching _other_ work wait. While a hold is active, every agent it matches
stays `QUEUED` at the runner-admission gate even when capacity is free, and every
matching `%proc` unit not yet dispatched stays pending; work already running is never
paused or stopped. Selectors union across occurrences: exact names, `@tribe`/`tribe=`,
`hood=`, plus `pending` (agents WAITING/QUEUED when armed, frozen at arm time) and
`future` (launches submitted after arming). `scope=project` (default) limits the hold to
the armer's project; `scope=host` covers the machine. `ttl=` is optional: without it the
hold uses the configured default (`2h`), and no hold outlives the cap (`12h`). A hold
ends on explicit release, when the armer's session settles (agent) or shell exits, or at
TTL expiry; a broken hold store fails open so admission never strands a waiter. Bare
`%hold` is a directive error (a hold needs at least one selector); there is no `%h`
alias (`%h` stays `%hide`), and `%hold` cannot combine with `%repeat` or `%dispatch`.
Imperative form: `sase agent hold create|run|list|show|release`. Full contract:
`docs/reference/macros/directive-launch.md` Hold Directive,
`docs/reference/agents/agent-holds.md`, and the generated
`docs/reference/cli/agent.md#sase-agent-hold` command reference.

Beta `%proc` units (`%proc("cmd")`, `%proc(...)::` code form) dispatch natively without
an agent runner slot. `%queue`/`%q` fields on a proc gate _dispatch_ only: the unit
waits for a runner-capacity check under the same budget/priority rules as an agent
launch, an omitted weight counts as `0`, and once dispatched the proc holds no runner
capacity and never delays later launches.

`%final` is repeatable. Colon and parenthesized forms accept only selector operations:
lowercase instance slugs add, `!name` removes, and `none` clears removable defaults.
Comma-separated and repeated operations replay left to right on top of configured
defaults, then the host orders the selected set by each instance's configured `after`
dependencies. Required instances cannot be removed by `none` or `!name`. Bare `%final`
is an empty selector and fails at launch. Prompt text can only select configured
instances.

Assign a tribe with `%id(tribe=<tribe>)` or `#tribe:<tribe>` for an auto-named agent,
`%id(<id>, tribe=<tribe>)` for an explicitly named agent, or
`%clan(<clan>, tribe=<tribe>)` for a clan.

## Define

- **`.md`:** one `prompt_part`; frontmatter
  `name/description/input/tags/snippet/skill/macros` (`_` local helpers). Body is Jinja2
  or `{0}`; `@{{ file }}` inlines a file.
- **Inputs:** `type` names the value — scalars
  (word/line/text/path/int/float/bool/code), `enum` + `choices`, builtin
  `agent`/`model`/`effort`/`wait_target` (`session` or `turn`), plugin `<dist>@<id>`;
  defaultless means required. `keyword_only: true` requires `name=value` in
  parenthesized or line-form arguments; it does not bind positionally or through colon
  shorthand and cannot be repeatable.
- **`.yml`:** workflow `steps`: `prompt_part/python/bash/agent/use: shared/...`;
  supports `input/output/environment/if/repeat/finally/hidden/tags`.
- **Discovery, first wins:** project `sase/macros/` -> legacy project `.xprompts/`,
  `xprompts/` -> home `~/sase/macros/` -> legacy home `~/.xprompts/`, `~/xprompts/` ->
  project-specific home `~/sase/macros/<project>/` -> legacy
  `~/.config/sase/xprompts/<project>/` -> project/user config -> plugins -> package
  defaults/built-ins. Writers use canonical `sase/` paths only; config/memory collisions
  error while macro duplicates shadow lower-priority definitions.
- **Swarm:** top-level `---` outside fences fans out one agent per segment; use `#name`
  for markdown swarms. Embedded swarms put the first segment at the call site, append
  the rest, and inherit leading workspace refs.

## Project-Task Launches

Start project work with a [[glossary:project-tag]] (`+sase`) or a workspace ref; bare
prompts normalize to `#git:home`.

| Ref          | Runs in                                          |
| ------------ | ------------------------------------------------ |
| `+<project>` | Known project by key, name, or alias (default)   |
| `#gh:<ref>`  | GitHub project, Patch, `owner/repo`, or `@agent` |
| `#git:<ref>` | Bare-git workspace                               |

Append a rollover macro for code-changing tasks; each sets `SASE_COMMIT_METHOD` and
injects the no-direct-commit rule.

| Macro        | Result                                                   |
| ------------ | -------------------------------------------------------- |
| `#commit`    | Commit on current branch and push; tracked as STITCHES   |
| `#propose`   | Saved diff under `~/.sase/diffs/`, workspace cleaned     |
| `#pr:<name>` | New branch + GitHub PR; Patch status defaults to `draft` |

`#pr(name, status=ready, bug_id=123)` accepts named args, auto-detects PARENT from the
current branch's Patch, and suffixes duplicates with `_<N>`. `#sync` syncs/rebases and
launches conflict help; `#git:<ref>` checks out a ref and reports the diff.

**Rule:** Agents never create git commits, branches, or PRs directly. Host-owned
finalizers run after the model returns. A turn-ending command that reports `Staged`
leaves the root agent running; finish through `/sase_final`, which reads
`sase final context` and submits one `sase final submit` manifest when a payload is
required. Stage before declaring, do not mutate after a successful declaration, and
never wait for your own staged handoff. If a command does not report `Staged`, it did
not hand off — read the output and continue or retry. Native helpers return to the root
agent and never declare. A declaration covers every repository the agent changed during
the turn, including linked, sidecar, or external repos opened through `/sase_repo`; it
is not narrowed by the launch ref or by a host prompt scoped to one repository. The
default `builtin@commit` instance dispatches accepted decisions through
`sase stitch create`, honoring `SASE_COMMIT_METHOD`, `SASE_PR_NAME`, `SASE_PR_STATUS`,
and `SASE_BUG_ID`. Use `gh` only for GitHub API/PR reads when needed.

Typical project-task prompt: `+sase %auto #pr:my_change <task text>`.
