# Installing SASE

The recommended way to install SASE is as a [uv](https://docs.astral.sh/uv/)-managed
tool:

```bash
uv tool install "sase>=0.18"
```

Then verify the install:

```bash
sase version       # inspect the exact SASE packages loaded by this environment
sase doctor        # readiness gate: install, config, provider, and state report
sase core health   # confirm the required Rust core extension loaded
sase agent-cli     # inventory supported provider CLIs and their install/update state
```

The `uv tool install sase` path is more than a convenience: `sase update`,
`sase plugin install`, and the SASE Admin Center **Updates** tab all manage the install
through `uv tool` and its `uv-receipt.toml`. Installs made with pip or pipx cannot use
those update workflows (they fail fast with an actionable message), so treat
`pip install sase` as an escape hatch for non-managed or library-style environments
only.

Then set up `<TAB>` completion, which is worth the one command it takes:

```bash
sase completion install   # detect the shell, write the loader, verify it registers
```

It supports zsh, bash, and fish, never edits an rc file, and tells you exactly what to
add if the loader lands somewhere your shell does not already scan. A fresh shell asks
the active `sase` executable for the current cached grammar, so external upgrades are
picked up without re-exporting a static script. Open a new shell afterward. See the
[Shell Completion guide](https://sase.sh/reference/integrations/completion/) for the
full behavior, including `sase completion list` and the `sase doctor` checks.

## What you need before installing

These must be available for `uv tool install sase` to succeed:

| Requirement           | Notes                                                                                                                                                                              |
| --------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `uv`                  | Install per the [uv docs](https://docs.astral.sh/uv/getting-started/installation/).                                                                                                |
| Python 3.12+          | SASE requires Python 3.12 or newer. `uv` resolves this automatically and can download a managed CPython when the system Python is too old; pass `--python 3.12` to pin explicitly. |
| A supported platform  | Prebuilt `sase-core-rs` wheels ship for CPython 3.12+ on Linux x86_64, Linux aarch64, and macOS. SASE itself targets POSIX systems (Linux and macOS).                              |
| Rust toolchain (rare) | Only needed when no prebuilt `sase-core-rs` wheel exists for your platform, in which case `cargo` must be on `PATH` so the extension can build from source.                        |

No other build tooling is required — `sase` and its Python dependencies install as
wheels, and the required Rust core (`sase-core-rs`) is a hard dependency that is pulled
automatically. There is no pure-Python fallback for ported core operations, which is why
`sase core health` is the canonical install check.

## Installing from a checkout

If you have a `sase` checkout (typically to contribute or to run unreleased code), three
commands cover the three destinations. `uv tool install sase` above stays the primary
path for everyone who does not have a checkout.

```text
just install       your `sase` command ← the latest PyPI release
just install-dev   your `sase` command ← this checkout + its paired sase-core
just install-venv  this checkout's .venv ← tests, lint, benchmarks (never your `sase`)
```

|                     | `just install`                               | `just install-dev`                                    | `just install-venv`                    |
| ------------------- | -------------------------------------------- | ----------------------------------------------------- | -------------------------------------- |
| Touches             | the `uv tool` env (`sase`)                   | the `uv tool` env (`sase`)                            | this checkout's `./.venv` only         |
| `sase` comes from   | latest PyPI release (`--version X` pins one) | this checkout, editable, as on disk                   | this checkout, editable, with dev deps |
| `sase-core-rs` from | the release's wheel dependency               | `$SASE_CORE_DIR` or `../sase-core`, editable          | `SASE_CORE_WHEEL` or the local build   |
| Plugins             | receipt set, moved to PyPI where published   | receipt set, current source kept where it still works | `plugins.required`, unchanged          |

Under `just install-dev`, the uv receipt decides which plugins are installed, and each
plugin keeps the source it has today when that source still works. A durable editable
checkout stays editable, and an explicit git, URL, or non-editable path source is kept
as-is (the plan shows `kept source`); none of them is retargeted to a sibling checkout
or rewritten to a PyPI requirement. A plugin installed from PyPI moves to a durable
`<sase checkout>/../<plugin>` checkout when one exists and otherwise stays on PyPI. An
editable or path source that is missing or lives in an ephemeral agent workspace is
resolved the same way, with a warning, because uv cannot reinstall from it.
`--keep-plugin-sources` also keeps PyPI-installed plugins where they are. `just install`
moves every published plugin to PyPI regardless of its current source.

Prerequisites: `uv` for all three; `just install-dev` additionally needs `git` and
`cargo`, because it pairs this checkout with its sase-core checkout and builds the Rust
extension from source. `SASE_CORE_DIR` pins which sase-core checkout `install-dev` pairs
with; unset, it uses `<sase checkout>/../sase-core` — the same checkout `sase update`
rebuilds from, so the two agree by construction.

Relation to `sase update`: `just install` and `just install-dev` bootstrap and repair
your `sase` command (fresh machine, switching between release and checkout, recovering a
broken tool env). Day-to-day updates once installed belong to `sase update` (see
[Keeping SASE up to date](#keeping-sase-up-to-date)), which maintains the install in
exactly the shape `install-dev` creates. Preview any global install first with `-n`
(`just install-dev -n`); repeat runs are no-ops when the install is already current.
Without a terminal (a script, cron job, or gate command), every run except `-n` needs
`-y`. This is true even when the run would be a no-op, because the refusal comes before
the no-op shortcut.

`just install` and `just install-dev` are human-only: they refuse inside a SASE agent or
monitor (exit 2), because they replace the global `sase` every agent and the scheduler
run. Contributors working in a checkout almost always want `just install-venv` instead —
see
[Your `sase` versus this checkout's `.venv`](docs/contribute/development.md#your-sase-versus-this-checkouts-venv).

## Installing plugins

Plugins (for example `sase-github` for GitHub PR workflows, or `sase-telegram` for
chat-driven notifications and remote control) must live in the **same** `uv tool`
environment as `sase` so their entry points are discovered.

### Recommended: the SASE Admin Center Updates tab

If SASE is already installed, install plugins interactively from the TUI:

1. Run `sase tui`.
2. Press `#` to open the **SASE Admin Center**.
3. Switch to the **Updates** tab (press `8` or select it in the numbered tab strip).
4. Highlight the plugin (`j` / `k`, or `/` to filter the list).
5. Press `i` to install and confirm the preview modal. The preview shows the exact `uv`
   command and the resolved package set before anything runs.

The install runs as a tracked proc (watch it on the **Procs** tab). When the install
actually changes the package set, SASE automatically restarts the scheduler service proc
(and shows a post-restart toast in sase's TUI) so the plugin's entry points are picked
up immediately. The same tab uninstalls plugins with `x`.

The CLI equivalents are `sase plugin list`, `sase plugin show <plugin>`,
`sase plugin install <plugin>`, and `sase plugin uninstall <plugin>` — see
[docs/reference/integrations/plugins.md](docs/reference/integrations/plugins.md). Note
that browsing the plugin catalog (in the Updates tab or via `sase plugin list`) requires
an authenticated GitHub CLI (`gh`), since the catalog is fetched from the GitHub
`sase--plugin` repository topic.

### Alternative: install SASE and plugins in one command

To install SASE together with one or more plugins from the start, add `--with`:

```bash
# SASE + GitHub PR support
uv tool install "sase>=0.18" --with sase-github

# SASE + GitHub + Telegram
uv tool install "sase>=0.18" --with sase-github --with sase-telegram
```

Add `--force` to replace an existing tool install. Be aware that uv's `--with`
**replaces** the injected plugin set rather than appending to it — to add a plugin to an
existing install, prefer the Updates tab or `sase plugin install`, which reconstruct the
full plugin set from uv's receipt for you.

`sase-nvim` is the exception: it is a Neovim plugin, installed through your Neovim
plugin manager (lazy.nvim, packer, vim-plug) rather than into the Python environment.
See the [sase-nvim README](https://github.com/sase-org/sase-nvim).

## Keeping SASE up to date

### Recommended: the SASE Admin Center Updates tab

The **Updates** tab is also the recommended way to keep SASE current. In `sase tui`,
press `#` to open Admin Center **home**, then `8` to enter Updates. For a faster
snapshot-only update of SASE, providers, and agents without opening Admin Center, press
`,U` in sase's TUI to open the
[Update panel](https://sase.sh/reference/tui/updates-tab/). Plugin install and uninstall
still live on this Updates tab (`i` / `x`), not on `,U`.

- The tab lists every SASE core package, plugin, and supported agent CLI as a row. Its
  **SASE** section shows the installed and latest versions of the `sase` and `sase-core`
  (distribution `sase-core-rs`) packages, with an `↑` marker when a newer version is
  available. sase's TUI also surfaces startup and top-bar update signals when SASE or an
  installed plugin is behind.
- Press `u` to update SASE core **plus every installed plugin together** (the TUI analog
  of `sase update`, which delegates to `uv tool upgrade sase`).
- Press `U` to update only the highlighted installed plugin when its row shows an update
  available (SASE core stays pinned).
- Press `r` to refresh the catalog and latest-version data, and `o` to toggle offline
  (cache-only) mode.
- Press `m` to switch the install mode between managed PyPI wheels and dev (editable)
  checkouts — the TUI analog of `sase update --to dev|pypi`.
- For provider CLIs, press `A` (from any row) to update the update-marked CLIs, or every
  safely updatable one when none are marked, and press `i` on a missing CLI in the
  **Agent CLIs** section (or with CLIs marked via `Space`) to install it — the TUI
  analogs of `sase agent-cli update` and `sase agent-cli install`.
- Every mutation previews first: the confirm modal shows the exact `uv` command (or the
  git fast-forward plan for editable dev checkouts) before anything changes. The
  confirmation _is_ the dry run.
- A successful update that changed code automatically restarts sase's TUI and the
  scheduler service proc so running surfaces pick up the new code; no-op and failed
  updates leave everything running.

### CLI equivalent

```bash
sase update            # update sase + all installed plugins together
sase update -n         # dry run: preview the exact plan, change nothing
sase update -t dev     # switch the install to dev (editable) checkouts
sase update -t pypi    # switch the install back to managed PyPI wheels
sase plugin update -a  # upgrade every installed plugin, leaving sase core pinned
```

Both paths require the canonical `uv tool install sase` install method. See
[docs/reference/integrations/plugins-update.md](docs/reference/integrations/plugins-update.md#updating-sase-and-plugins-sase-update)
for details, including how editable / dev checkouts are updated and how install-mode
switching works.

## System commands SASE uses at runtime

`sase doctor` audits the required commands and `sase doctor -D` (deep mode) reports the
optional ones, so the doctor output is always the authoritative check for your machine.
The lists below describe what each command is for.

### Required

| Command              | Used for                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| -------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `git`                | All core VCS operations: workspace clones, status/diff/commit flows, bead sync, and updates. `sase doctor` also verifies your `user.name` / `user.email` identity is configured.                                                                                                                                                                                                                                                                                                                                          |
| One coding-agent CLI | SASE orchestrates an existing provider CLI. At least one of `claude` (Claude Code), `codex` (Codex), `agy` (Antigravity CLI), `qwen` (Qwen Code), `opencode` (OpenCode), `muse` (Muse Code; never auto-detected — select it with a provider/model directive, though shipped size aliases may route to it), or `grok` (Grok Build; never auto-detected — select it with a provider/model directive, though shipped size aliases may route to it) must be installed **and authenticated**. `sase doctor` reports readiness. |
| A text editor        | Commit-message editing uses `$EDITOR`, falling back to `nvim`, then `vim`.                                                                                                                                                                                                                                                                                                                                                                                                                                                |

For per-provider install and authentication commands, see
[Installing & Authenticating Agent Providers](https://sase.sh/reference/providers/agent-clis/).
SASE can install most built-in providers itself with `sase agent-cli install <name>`:
the npm-packaged CLIs (Claude Code, Codex, OpenCode, Qwen Code, Grok Build) through the
exact `npm install -g <package>` command, and Muse Code from its HTTPS-fetched install
script. Preview the plan (command, target, and for Muse the script URL and digest) with
`sase agent-cli install <name> --dry-run`, then run it without `--dry-run` and confirm.
The Antigravity CLI keeps its vendor installation flow.

### Recommended / optional

Missing tools degrade the specific feature listed; everything else keeps working.
`sase doctor -D` reports exactly which of these are missing on your machine.

| Command                                       | Feature that needs it                                                                                                                |
| --------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------ |
| `gh` (authenticated)                          | The plugin catalog (Updates tab and `sase plugin list`), GitHub PR operations via the `sase-github` plugin, and mentor/PR workflows. |
| `tmux`                                        | sase's TUI tmux windows and artifact panes.                                                                                          |
| `bat`                                         | Syntax-highlighted file previews (falls back to plain output).                                                                       |
| `dict`                                        | Prompt word definitions when pressing `K` on a plain word.                                                                           |
| `aspell`                                      | Prompt spellcheck fixes when pressing `K` on a misspelled word. Debian also needs `aspell-en`; Homebrew bundles English.             |
| `fzf`                                         | Interactive prompt-history browsing and selection.                                                                                   |
| `rg` (ripgrep)                                | Fast file-reference search in prompt and commit workflows.                                                                           |
| `delta`                                       | Syntax-highlighted diffs in commit/accept workflows.                                                                                 |
| `pandoc`                                      | Markdown-to-PDF artifact rendering.                                                                                                  |
| One of `wkhtmltopdf` / `xelatex` / `pdflatex` | PDF rendering from Markdown and macro catalogs.                                                                                      |
| `pdftoppm` (poppler)                          | PDF and Markdown artifact paging in the TUI.                                                                                         |
| `kitten` (kitty)                              | Terminal image artifact display.                                                                                                     |
| `prettier`                                    | Prompt and generated-Markdown formatting.                                                                                            |
| A clipboard helper                            | Copy actions in sase's TUI: `pbcopy` (macOS, preinstalled), `wl-copy` (Wayland), or `xclip` / `xsel` (X11).                          |
| `pass`                                        | Only for the `sase-telegram` plugin's bot-token retrieval.                                                                           |
| `node` / `npm`                                | Only to install npm-distributed provider CLIs (Claude Code, Codex, OpenCode, Qwen Code, Grok Build).                                 |

## Uninstalling

```bash
uv tool uninstall sase
```

This removes SASE and every plugin injected into its tool environment. Durable state
(projects, Patches, prompt history, beads) lives under `~/.sase/` and platform state
directories and is not removed.
