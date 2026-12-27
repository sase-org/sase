# sase task runner

venv_dir := ".venv"
venv_bin := venv_dir / "bin"
venv_dir_abs := if venv_dir =~ "^/" { venv_dir } else { justfile_directory() / venv_dir }
venv_bin_abs := venv_dir_abs / "bin"
format_venv_dir := env_var_or_default("SASE_FORMAT_VENV_DIR", ".venv-format")
format_venv_bin := format_venv_dir / "bin"
format_venv_dir_abs := if format_venv_dir =~ "^/" { format_venv_dir } else { justfile_directory() / format_venv_dir }
format_venv_bin_abs := format_venv_dir_abs / "bin"
demo_venv_dir := ".venv-demos"
demo_venv_bin := demo_venv_dir / "bin"
demo_venv_dir_abs := justfile_directory() / demo_venv_dir
keep_sorted_version := "v0.8.0"
format_tools_ruff_version := "0.17.3"
keep_sorted_bin := format_venv_bin / "keep-sorted"
prettier_bin := "node_modules/.bin/prettier"

# Linked Rust core repo. CI can override this with SASE_CORE_DIR after
# checking out sase-core inside the Actions workspace. SASE-launched agents
# provide workspace-matched linked checkouts via SASE_LINKED_REPO_SASE_CORE_DIR
# and primary host checkouts via SASE_LINKED_REPO_SASE_CORE_PRIMARY_DIR. Trust
# workspace-scoped env paths only when they point under this Justfile checkout;
# otherwise a shell inherited from another numbered workspace (or a sase
# checkout another project's agent opened) uses this checkout's own
# sase/repos/linked/sase-core, then the primary checkout, then ../sase-core.
# This is only the first choice: _setup and _install-venv pass it to
# tools/ensure_sase_core_checkout, which falls back to the other candidates or
# clones the checkout-local path when it does not contain
# sase-core-revision.txt.
workspace_sase_core_dir := "sase/repos/linked/sase-core"
justfile_directory_abs := clean(justfile_directory())
linked_sase_core_dir := env_var_or_default("SASE_LINKED_REPO_SASE_CORE_DIR", "")
linked_sase_core_dir_abs := if linked_sase_core_dir != "" { clean(absolute_path(linked_sase_core_dir)) } else { "" }
current_linked_sase_core_dir := if linked_sase_core_dir_abs != "" { if linked_sase_core_dir_abs =~ "^" + justfile_directory_abs + "(/|$)" { linked_sase_core_dir } else { "" } } else { "" }
sibling_sase_core_dir := env_var_or_default("SASE_SIBLING_REPO_SASE_CORE_DIR", "")
sibling_sase_core_dir_abs := if sibling_sase_core_dir != "" { clean(absolute_path(sibling_sase_core_dir)) } else { "" }
current_sibling_sase_core_dir := if sibling_sase_core_dir_abs != "" { if sibling_sase_core_dir_abs =~ "^" + justfile_directory_abs + "(/|$)" { sibling_sase_core_dir } else { "" } } else { "" }
legacy_sibling_core_dir := env_var_or_default("SASE_SIBLING_REPO_CORE_DIR", "")
legacy_sibling_core_dir_abs := if legacy_sibling_core_dir != "" { clean(absolute_path(legacy_sibling_core_dir)) } else { "" }
current_legacy_sibling_core_dir := if legacy_sibling_core_dir_abs != "" { if legacy_sibling_core_dir_abs =~ "^" + justfile_directory_abs + "(/|$)" { legacy_sibling_core_dir } else { "" } } else { "" }
linked_sase_core_primary_dir := env_var_or_default("SASE_LINKED_REPO_SASE_CORE_PRIMARY_DIR", "")
sibling_sase_core_primary_dir := env_var_or_default("SASE_SIBLING_REPO_SASE_CORE_PRIMARY_DIR", "")
legacy_sibling_core_primary_dir := env_var_or_default("SASE_SIBLING_REPO_CORE_PRIMARY_DIR", "")
sase_core_dir := env_var_or_default("SASE_CORE_DIR", if current_linked_sase_core_dir != "" { current_linked_sase_core_dir } else if current_sibling_sase_core_dir != "" { current_sibling_sase_core_dir } else if current_legacy_sibling_core_dir != "" { current_legacy_sibling_core_dir } else if path_exists(workspace_sase_core_dir) == "true" { workspace_sase_core_dir } else if linked_sase_core_primary_dir != "" { linked_sase_core_primary_dir } else if sibling_sase_core_primary_dir != "" { sibling_sase_core_primary_dir } else if legacy_sibling_core_primary_dir != "" { legacy_sibling_core_primary_dir } else { "../sase-core" })
# Fallbacks for tools/ensure_sase_core_checkout, in sase_core_dir's order, and
# the checkout-local path it clones sase-core into when no candidate contains
# sase-core-revision.txt.
sase_core_fallback_args := '--open-dir "' + workspace_sase_core_dir + '" --candidate "' + linked_sase_core_primary_dir + '" --candidate "' + sibling_sase_core_primary_dir + '" --candidate "' + legacy_sibling_core_primary_dir + '" --candidate "../sase-core"'

# Prefer the workspace-matched sase-github checkout for demo recordings. The
# PyPI package remains the fallback for source trees without a linked checkout.
workspace_sase_github_dir := "sase/repos/linked/sase-github"
fallback_sase_github_dir := if path_exists(workspace_sase_github_dir) == "true" { workspace_sase_github_dir } else { "../sase-github" }
sase_github_dir := env_var_or_default("SASE_GITHUB_DIR", env_var_or_default("SASE_LINKED_REPO_SASE_GITHUB_DIR", env_var_or_default("SASE_SIBLING_REPO_SASE_GITHUB_DIR", fallback_sase_github_dir)))

# Dev installs build sase_core_rs from the local checkout or install the
# SASE_CORE_WHEEL supplied by CI, so the published sase-core-rs exact pin
# in pyproject.toml must not constrain (or downgrade) that build during
# dependency resolution. In either case editable install-venv recipes pass a uv
# overrides file that lifts the pin.
core_overrides_file := venv_dir / "sase-core-rs-overrides.txt"

# The pinned renderer stack makes exact PNG equality the default in every
# visual-bearing lane. The SASE_VISUAL_PNG_* environment variables remain
# available as explicit escape hatches for renderer investigations and local
# iteration on non-canonical platforms.

default:
    @just --list

# Bootstrap .venv if it doesn't exist.
_venv:
    @[ -x {{ venv_bin }}/python ] || uv venv {{ venv_dir }}

# Ensure the application venv can import the installed sase distribution and
# PyYAML. `just fix` runs docs-gen, sync-footprint-catalog, and
# sync-completion-spec on every commit;
# depending on `_setup` would fetch sase-core and may rebuild sase_core_rs.
# Probe first so a provisioned checkout stays offline. The probe uses
# `python -I` because the repo-root `sase/` directory is a namespace package
# and an un-isolated `import sase` succeeds even when the venv is empty.
_setup-app-import: _venv
    @if ! "{{ venv_bin }}/python" -I -c "import importlib.metadata as m; m.distribution('sase'); import yaml" >/dev/null 2>&1; then \
        printf "[setup] App venv is missing sase; running full _setup.\n"; \
        just --set venv_dir "{{ venv_dir }}" --set sase_core_dir "{{ sase_core_dir }}" _setup; \
    fi

# Bootstrap the narrow formatter venv used by `just fix`, formatting checks,
# generated Markdown rendering, and keep-sorted. This intentionally does not
# install sase, plugins, or the Rust extension.
_format-venv:
    @[ -x {{ format_venv_bin }}/python ] || uv venv {{ format_venv_dir }}

_setup-format-tools: _format-venv
    @if [ ! -x "{{ format_venv_bin }}/ruff" ] || ! "{{ format_venv_bin }}/python" -c "import yaml" >/dev/null 2>&1 || [ "$("{{ format_venv_bin }}/ruff" --version 2>/dev/null)" != "ruff {{ format_tools_ruff_version }}" ]; then \
        printf "[setup-format] Installing formatter tools into {{ format_venv_dir }}.\n"; \
        uv pip install --python "{{ format_venv_bin }}/python" --project "{{ justfile_directory_abs }}" --group format-tools; \
    fi

# Print the `--overrides <file>` argument that lifts the published
# sase-core-rs exact pin for dev installs. Prints nothing when no
# buildable sase-core checkout, locally built extension (its rust-install
# source stamp), or explicit SASE_CORE_WHEEL exists, keeping the pyproject
# constraint authoritative for normal published-wheel resolution; the stamp
# keeps an editable reinstall from downgrading a local build to the wheel.
# Nested `just` re-evaluates variables from a fresh process, so every
# command-substitution of this recipe must forward `--set venv_dir` and
# `--set sase_core_dir` (bob-cli-di).
_core-overrides-arg:
    @if [ -n "${SASE_CORE_WHEEL:-}" ] || [ -f "{{ venv_dir }}/.sase-core-rs-source.json" ] || { [ -f "{{ sase_core_dir }}/Cargo.toml" ] && command -v cargo > /dev/null 2>&1; }; then \
        printf "sase-core-rs\n" > "{{ core_overrides_file }}"; \
        printf -- "--overrides {{ core_overrides_file }}"; \
    fi

# Bootstrap .venv and install editable dev dependencies. Build the local
# Rust extension first, because `sase[dev]` depends on the `sase-core-rs`
# distribution. tools/ensure_sase_core_checkout picks (refreshing or cloning
# as needed) a sase-core checkout at or past sase-core-revision.txt, or fails
# loudly; it never lets the published wheel stand in for a newer CI pin.
# validate_test_environment caches and dispatches validate_sase_core_rs_version,
# validate_sase_core_rs, validate_dependency_group, and validate_editable_metadata.
_setup: _venv
    @validation_status=0; \
    check_core=""; \
    core_dir="{{ sase_core_dir }}"; \
    if [ -n "${SASE_CORE_WHEEL:-}" ]; then \
        if [ ! -f "$SASE_CORE_WHEEL" ]; then \
            printf "error: SASE_CORE_WHEEL does not name a wheel file: %s\n" "$SASE_CORE_WHEEL" >&2; \
            exit 2; \
        fi; \
        printf "[setup] Installing prebuilt sase_core_rs wheel from %s.\n" "$SASE_CORE_WHEEL"; \
        uv pip install --python {{ venv_bin }}/python "$SASE_CORE_WHEEL"; \
    else \
        if [ -f "{{ sase_core_dir }}/Cargo.toml" ] && command -v cargo > /dev/null 2>&1; then \
            just --set venv_dir "{{ venv_dir }}" --set sase_core_dir "{{ sase_core_dir }}" _refresh-sase-core-checkout; \
        fi; \
        core_dir="$({{ venv_bin }}/python tools/ensure_sase_core_checkout --label setup --sase-core-dir "{{ sase_core_dir }}" {{ sase_core_fallback_args }})" || exit $?; \
        if [ -n "$core_dir" ] && { command -v cargo > /dev/null 2>&1 || [ "${SASE_ALLOW_STALE_CORE:-}" != "1" ]; }; then \
            check_core="--check-core"; \
        fi; \
    fi; \
    {{ venv_bin }}/python tools/validate_test_environment \
        --venv-dir "{{ venv_dir_abs }}" \
        --pyproject pyproject.toml \
        --uv-lock uv.lock \
        --sase-core-dir "${core_dir:-{{ sase_core_dir }}}" \
        $check_core --check-editable --group dev || validation_status=$?; \
    if [ "$validation_status" -ge 64 ]; then \
        exit "$validation_status"; \
    fi; \
    if [ $((validation_status & 16)) -ne 0 ]; then \
        if [ "${SASE_ALLOW_STALE_CORE:-}" = "1" ]; then \
            printf "[setup] WARNING: the sase-core checkout at %s is behind the sase-core-rs pin in pyproject.toml; proceeding because SASE_ALLOW_STALE_CORE=1.\n" "$core_dir"; \
        else \
            printf "[setup] ERROR: the sase-core checkout is behind the sase-core-rs pin in\npyproject.toml; the extension built from it will not satisfy sase's tests.\nIn a SASE workspace run 'sase repo open sase-core'; otherwise update the checkout\ndirectly. Then rerun 'just install-venv'.\nSet SASE_ALLOW_STALE_CORE=1 to proceed anyway (intentional bisects only).\n" >&2; \
            exit "$validation_status"; \
        fi; \
    fi; \
    if [ $((validation_status & 1)) -ne 0 ]; then \
        printf "[setup] Note: the sase-core checkout is ahead of the published sase-core-rs pin in pyproject.toml; dev installs build from %s regardless. This is normal — the release-branch reconciler ratchets the published pin at release time, so no action is needed here.\n" "$core_dir"; \
    fi; \
    if [ $((validation_status & 34)) -ne 0 ]; then \
        if [ $((validation_status & 32)) -ne 0 ]; then \
            printf "[setup] Rebuilding sase_core_rs: linked sase-core source changed since the extension was built.\n"; \
        else \
            printf "[setup] Rebuilding stale or missing sase_core_rs from %s before Python dependency resolution.\n" "$core_dir"; \
        fi; \
        just --set venv_dir "{{ venv_dir }}" --set sase_core_dir "$core_dir" rust-install "{{ venv_dir_abs }}" || exit $?; \
        {{ venv_bin }}/python tools/validate_sase_core_rs --sase-core-dir "$core_dir" || exit $?; \
    fi; \
    if [ $((validation_status & 12)) -ne 0 ]; then \
        uv pip install --python {{ venv_bin }}/python --no-sources $(just --set venv_dir "{{ venv_dir }}" --set sase_core_dir "$core_dir" _core-overrides-arg) --reinstall-package mypy -e ".[dev]"; \
    fi
    @just --set venv_dir "{{ venv_dir }}" _setup-required-plugins

# Bootstrap keep-sorted into the formatter venv so lint/fix do not depend on a
# user-global Go bin directory or the application venv being present.
_setup-keep-sorted: _format-venv
    @if [ ! -x "{{ keep_sorted_bin }}" ]; then \
        if command -v keep-sorted > /dev/null 2>&1; then \
            printf "[setup] Linking keep-sorted from PATH into {{ keep_sorted_bin }}.\n"; \
            ln -sf "$(command -v keep-sorted)" "{{ keep_sorted_bin }}"; \
        elif command -v go > /dev/null 2>&1; then \
            printf "[setup] Installing keep-sorted {{ keep_sorted_version }} into {{ format_venv_bin }}.\n"; \
            GOBIN="{{ format_venv_bin_abs }}" CGO_ENABLED=0 go install github.com/google/keep-sorted@{{ keep_sorted_version }}; \
        else \
            printf "error: keep-sorted is required. Install it or install Go so this recipe can bootstrap github.com/google/keep-sorted@{{ keep_sorted_version }}.\n" >&2; \
            exit 127; \
        fi; \
    fi

# Bootstrap repo-local Prettier so Markdown formatting does not depend on a
# user-global or CI-global npm installation.
_setup-prettier:
    @if [ ! -x "{{ prettier_bin }}" ]; then \
        printf "[setup] Installing repo-local Prettier from package-lock.json.\n"; \
        npm ci --no-audit --no-fund; \
    fi

# Print a box header for a top-level command (private helper)
_header NAME:
    @printf "\n"
    @printf "┌───────────────────────────────────────────────────────┐\n"
    @printf "│                RUNNING: just %-25s│\n" "{{ NAME }}"
    @printf "└───────────────────────────────────────────────────────┘\n"

# ── Installing sase ───────────────────────────────────────────────────────────
#   just install       your `sase` command ← the latest PyPI release
#   just install-dev   your `sase` command ← this checkout + its paired sase-core
#   just install-venv  this checkout's .venv ← tests, lint, benchmarks (never your `sase`)

# Set up this checkout's .venv. Build and install `sase_core_rs` from a
# sase-core checkout at or past sase-core-revision.txt first, so the pyproject
# dependency on `sase-core-rs` is satisfied before editable resolution.
# tools/ensure_sase_core_checkout prefers the linked or sibling checkout,
# fast-forwards or clones one when it is behind or missing, and otherwise
# fails loudly (as it does without cargo); it never lets the published wheel
# stand in for a newer CI pin. Released `sase` wheels resolve the same
# dependency from the published `sase-core-rs` distribution instead.
_install-venv EXTRAS: _venv
    @core_dir="{{ sase_core_dir }}"; \
    if [ -n "${SASE_CORE_WHEEL:-}" ]; then \
        if [ ! -f "$SASE_CORE_WHEEL" ]; then \
            printf "error: SASE_CORE_WHEEL does not name a wheel file: %s\n" "$SASE_CORE_WHEEL" >&2; \
            exit 2; \
        fi; \
        printf "[install-venv] Installing prebuilt sase_core_rs wheel from %s.\n" "$SASE_CORE_WHEEL"; \
        uv pip install --python {{ venv_bin }}/python "$SASE_CORE_WHEEL"; \
    else \
        core_dir="$({{ venv_bin }}/python tools/ensure_sase_core_checkout --label install-venv --require-cargo --sase-core-dir "{{ sase_core_dir }}" {{ sase_core_fallback_args }})" || exit $?; \
        if [ -n "$core_dir" ]; then \
            printf "[install-venv] Installing local sase_core_rs from %s for local dev.\n" "$core_dir"; \
            just --set venv_dir "{{ venv_dir }}" --set sase_core_dir "$core_dir" rust-install "{{ venv_dir_abs }}" || exit $?; \
        fi; \
    fi; \
    uv pip install --python {{ venv_bin }}/python --no-sources $(just --set venv_dir "{{ venv_dir }}" --set sase_core_dir "$core_dir" _core-overrides-arg) -e ".[{{ EXTRAS }}]"
    @just --set venv_dir "{{ venv_dir }}" _setup-required-plugins

[group('install')]
[doc("Set up this checkout's .venv for tests, lint, and benchmarks")]
install-venv: (_install-venv "dev")

[group('install')]
[doc("Set up this checkout's .venv plus visual-snapshot test dependencies")]
install-venv-visual: (_install-venv "dev,visual")

[group('install')]
[doc("Set up this checkout's .venv plus real-terminal smoke-test dependencies")]
install-venv-terminal-smoke: (_install-venv "dev,terminal-smoke")

# The global PyPI installer runs through uv so it works on a machine that
# has only uv. Flag set (verified): `--no-project` skips project sync,
# `--quiet` keeps uv silent, `--python '>=3.12'` guarantees the engine's
# floor, `--` separates uv flags from the engine command, and
# `python -I -S` isolates the engine from an activated .venv and PYTHONPATH
# (`-I` drops PYTHONPATH/user-site; `-S` drops the reused .venv's
# site-packages, which `uv run` prefers when one exists — verified by
# probing `import sase` from this checkout) while staying offline when a
# suitable interpreter is cached.
[group('install')]
[doc('Install the latest sase release from PyPI as your `sase` command')]
[positional-arguments]
install *args:
    @if ! command -v uv >/dev/null 2>&1; then \
        printf "✗ just install needs uv: install it from https://docs.astral.sh/uv/getting-started/installation/\n" >&2; \
        exit 2; \
    fi; \
    uv run --no-project --quiet --python '>=3.12' -- python -I -S "{{ justfile_directory() }}/tools/sase_install" pypi "$@"

# The global dev installer runs through uv with the same verified flag set
# as `just install` above. It installs this checkout (editable) plus its
# pin-paired sase-core (editable) as your `sase` command, in exactly the
# shape `sase update` maintains. Refuses inside SASE agents and ephemeral
# workspaces; needs `uv`, `git`, and `cargo`.
[group('install')]
[doc('Install this checkout + its paired sase-core as your `sase` command')]
[positional-arguments]
install-dev *args:
    @if ! command -v uv >/dev/null 2>&1; then \
        printf "✗ just install-dev needs uv: install it from https://docs.astral.sh/uv/getting-started/installation/\n" >&2; \
        exit 2; \
    fi; \
    uv run --no-project --quiet --python '>=3.12' -- python -I -S "{{ justfile_directory() }}/tools/sase_install" dev "$@"

# Install this project's plugins.required into the active venv, verified.
# Reads plugins.required from sase/sase.yml (not a hard-coded name list) and
# resolves each entry from a linked/sibling checkout or PyPI, then imports
# it in the target interpreter to catch a dangling or stale install that uv's
# already-satisfied fast path would otherwise let slide. See its docstring.
_setup-required-plugins:
    {{ venv_bin }}/python tools/setup_required_plugins

# Bootstrap visual-test dependencies without making them part of the default
# development install.
_setup-visual: _setup
    @validation_status=0; \
    {{ venv_bin }}/python tools/validate_test_environment \
        --venv-dir "{{ venv_dir_abs }}" \
        --pyproject pyproject.toml \
        --uv-lock uv.lock \
        --sase-core-dir "{{ sase_core_dir }}" \
        --group visual || validation_status=$?; \
    if [ "$validation_status" -ge 64 ]; then \
        exit "$validation_status"; \
    fi; \
    if [ $((validation_status & 4)) -ne 0 ]; then \
        uv pip install --python {{ venv_bin }}/python --no-sources $(just --set venv_dir "{{ venv_dir }}" --set sase_core_dir "{{ sase_core_dir }}" _core-overrides-arg) -e ".[dev,visual]"; \
    fi

# The fan-out demo uses an isolated venv so its sase-github install cannot
# change provider discovery for the main test run. The main venv still installs
# plugins.required (see _setup-required-plugins) because memory init / validate
# fail closed without those distributions.
_setup-demos:
    @[ -x {{ demo_venv_bin }}/python ] || uv venv {{ demo_venv_dir }}
    @if [ -f "{{ sase_core_dir }}/Cargo.toml" ] && command -v cargo > /dev/null 2>&1; then \
        if ! {{ demo_venv_bin }}/python tools/validate_sase_core_rs; then \
            printf "[setup-demos] Rebuilding sase_core_rs from {{ sase_core_dir }} for the demo venv.\n"; \
            just --set venv_dir "{{ demo_venv_dir }}" --set sase_core_dir "{{ sase_core_dir }}" rust-install "{{ demo_venv_dir_abs }}"; \
            {{ demo_venv_bin }}/python tools/validate_sase_core_rs; \
        fi; \
    fi
    uv pip install --python {{ demo_venv_bin }}/python --no-sources $(just --set venv_dir "{{ demo_venv_dir }}" --set sase_core_dir "{{ sase_core_dir }}" _core-overrides-arg) -e .
    @if [ -f "{{ sase_github_dir }}/pyproject.toml" ]; then \
        printf "[setup-demos] Installing workspace-matched sase-github from %s.\n" "{{ sase_github_dir }}"; \
        uv pip install --python {{ demo_venv_bin }}/python --no-deps -e "{{ sase_github_dir }}"; \
    else \
        uv pip install --python {{ demo_venv_bin }}/python sase-github; \
    fi

# Bootstrap real-terminal smoke-test dependencies without making them part of
# the default development install.
_setup-terminal-smoke: _setup
    @validation_status=0; \
    {{ venv_bin }}/python tools/validate_test_environment \
        --venv-dir "{{ venv_dir_abs }}" \
        --pyproject pyproject.toml \
        --uv-lock uv.lock \
        --sase-core-dir "{{ sase_core_dir }}" \
        --group terminal-smoke || validation_status=$?; \
    if [ "$validation_status" -ge 64 ]; then \
        exit "$validation_status"; \
    fi; \
    if [ $((validation_status & 4)) -ne 0 ]; then \
        uv pip install --python {{ venv_bin }}/python --no-sources $(just --set venv_dir "{{ venv_dir }}" --set sase_core_dir "{{ sase_core_dir }}" _core-overrides-arg) -e ".[dev,terminal-smoke]"; \
    fi

# Run linters (ruff + mypy + feature flags + pyscripts + test waits + shared utilities + changelog + terminology audit + symvision + docs contract + Footprint catalog + completion spec + toobig + keep-sorted)
lint: _setup (_header "lint") lint-keep-sorted
    @printf "\n---------- Running ruff linter on Python files... ----------\n"
    @just _lint-ruff
    @printf "\n---------- Running mypy type checker... ----------\n"
    @just _lint-mypy
    @printf "\n---------- Checking feature flag registry integrity... ----------\n"
    @just _lint-flags
    @printf "\n---------- Validating scripts/tools directory structure... ----------\n"
    @just _lint-pyscripts
    @printf "\n---------- Checking retired test wait helpers... ----------\n"
    @just _lint-test-waits
    @printf "\n---------- Checking private copies of shared utilities... ----------\n"
    @just _lint-shared-utilities
    @printf "\n---------- Checking eager annotation evaluation (Python 3.12 floor)... ----------\n"
    @just _lint-eager-annotations
    @printf "\n---------- Validating generated changelog structure... ----------\n"
    @just _lint-changelog
    @printf "\n---------- Auditing Patch/stitch terminology... ----------\n"
    @just _lint-patch-stitch-terminology
    @printf "\n---------- Checking for unused Python definitions... ----------\n"
    @just _lint-symvision
    @printf "\n---------- Checking docs contract... ----------\n"
    @just docs-lint
    @printf "\n---------- Checking Footprint catalog is current... ----------\n"
    @just sync-footprint-catalog-check
    @printf "\n---------- Checking completion spec snapshot is current... ----------\n"
    @just sync-completion-spec-check
    @printf "\n---------- Checking Python file line counts... ----------\n"
    @just _lint-toobig

# Run ruff linter on Python files (private, extracted for per-stage wrapping)
_lint-ruff: _setup-format-tools
    {{ format_venv_bin }}/ruff check src/ tests/

# Run mypy type checker (private, extracted for per-stage wrapping)
_lint-mypy: _setup
    {{ venv_bin }}/mypy
    {{ venv_bin }}/python tools/typecheck_extensionless_tools --mypy {{ venv_bin }}/mypy

# Check feature-flag registry integrity and flag-bead status.
# A future `_lint-backcompat` recipe should register a second marker source on
# this same checker rather than ship another bead-aware expiry linter.
_lint-flags: _setup
    SASE_SYMVISION_BEAD_STATUS_ONLY=1 BD_COMMAND=tools/sase_bead {{ venv_bin }}/python tools/check_feature_flags
    {{ venv_bin }}/python tools/sync_macro_input_schemas --check

# Rewrite the generated feature_flags JSON Schema block from the registry.
sync-feature-flags-schema: _setup
    {{ venv_bin }}/python tools/sync_feature_flags_schema --write

# Rewrite generated macro input-type JSON Schema blocks from the catalog.
sync-macro-input-schemas: _setup
    {{ venv_bin }}/python tools/sync_macro_input_schemas --write

# Rewrite the checked-in structural completion spec snapshot from the argparse tree.
sync-completion-spec: _setup-app-import
    {{ venv_bin }}/python tools/sync_completion_spec --write

# Check the completion spec snapshot matches the argparse tree (CI mode, no writes).
sync-completion-spec-check: _setup-app-import
    {{ venv_bin }}/python tools/sync_completion_spec --check

# Compare legacy bead note blobs with the structured note projection.
check-bead-note-migration *args: _setup
    {{ venv_bin }}/python tools/check_bead_note_migration {{ args }}

# Isolated ToolRun binding round-trip and black-box harness foundation.
smoke-tool-runs: _setup
    {{ venv_bin }}/python tools/smoke_sase_core_rs_tool_runs
    {{ venv_bin }}/python tools/smoke_sase_tool_runs --sase {{ venv_bin }}/sase

# Report how often heavy `just check` runs are wrapped in `sase tool run`
tool-adoption *args:
    {{ venv_bin }}/python tools/tool_adoption_report {{ args }}

# Validate scripts/tools directory structure (private, extracted for per-stage wrapping)
_lint-pyscripts: _setup
    {{ venv_bin }}/python tools/pyscripts-260801

# Check that retired ad-hoc bounded-wait helpers stay retired.
_lint-test-waits: _setup
    {{ venv_bin }}/python tools/check_test_wait_helpers

# Check that consolidated helpers are not copied again under any name.
_lint-shared-utilities: _setup
    {{ venv_bin }}/python tools/check_shared_utilities

# Python 3.14 hides eager-annotation crashes that break the Python 3.12 floor.
_lint-eager-annotations: _setup
    {{ venv_bin }}/python tools/check_eager_annotations

# Check that CHANGELOG.md contains only release-please sections (private, extracted for per-stage wrapping)
_lint-changelog: _setup
    {{ venv_bin }}/python tools/validate_changelog

# Check canonical Patch/stitch terminology (private, extracted for per-stage wrapping)
_lint-patch-stitch-terminology: _setup
    {{ venv_bin }}/python tools/audit_patch_stitch_terminology --repo-root . --allow-missing-linked-repos

# Check for unused Python definitions (private, extracted for per-stage wrapping).
# Epic-symbol entries are self-cleaning: each entry goes away with the phase
# that first consumes its symbols (sase-17x.9 consumed ensure_command_line_spec
# and CompletionSpecCacheError; sase-18g.3 consumed the agent-header preview
# symbols keyed to the sase-18g epic). sase-18j.7 consumed the triage
# wrappers and sase-18j.8 consumed tool_run_failures. sase-19f.6 consumed
# the queue multiplier seams (format_queue_capacity_multiplier,
# resolve_queue_capacity_multiplier, parse_queue_capacity_value) in its display
# surfaces. sase-19x.3 consumed
# the card-block seams (BlockMeta, card_block_id) in its session Reply builder,
# and sase-19x.4 consumed the reply-block seams (phase_card_block,
# block_meta_for_session_shell, session_reply_heading) in the legacy
# followup_agents Reply path.
# sase-19x.5 consumed the block-cursor seams (BlockCursor, arrived_ids,
# decide_block_mode, reconcile_cursor, select_cursor, step_cursor) in its
# block-paged projection; sase-19x.6 consumed cycle_block_id,
# derive_spread_block and land_cursor in its block-spread navigation.
# sase-19x.9 owns the still-unconsumed seams its goldens/bench/flag-removal
# sase-1c1.9 consumed the tool-run view-model seams (ToolRunBriefs,
# ToolRunDetailStage, ToolRunDetailStageCounts, ToolRunDetailTriageItem,
# ToolRunExpectedStage, ToolRunGlanceStage, ToolRunLiveGlance,
# ToolRunLogMetadata, ToolRunNodeSummaries, ToolRunVerdictSummary) by
# splitting them into sase.core.tool_run_views behind the sase.core.tool_run
# re-export facade.
# sase-1cj.12.2 consumed the next-word prediction seams (ArchivePredictionTarget,
# PromptPredictionSourceShares, the in-file-only wire helpers, and
# PromptPredictionReplaySweepPoint) by privatizing them and covering the replay
# tool imports with symvision pragmas.
# sase-1eg retired its PagerViewHost seam by privatizing the protocol, whose
# only consumer is PagerView.pager_host in the same file.
# sase-1fv.6 consumed snippet_existing_entries by wiring it into
# SnippetLocationFlow; drop --epic-symbol rows once a phase lands a real
# consumer (or re-key them onto a still-open bead).
# sase-1h7.8 consumed describe_epic_follow for the TUI lanes and toast, so its
# --epic-symbol row is dropped; sase-1h7.9 reuses the same strings for
# CLI/Telegram parity through the real TUI consumer.
# sase-1i4.3 (scope-reaper phase) consumed the scope_sweep selection seams
# (plan/execute with protect_root=None, member reads, runner detection, and
# their dataclasses) through reap_orphaned_agent_scopes, so its rows are
# dropped.
# sase-1jm.5 (Restore, fork, and copy) landed the restored-row overlay
# caller: run_archive_restore marks rows through mark_archive_row_restored,
# which the Archive list renders as "⌂ restored".
# sase-1j6.4 (witness-scan) consumes the update-skew failure-facts prefilter
# as the W3 file-proof gate in witness collection, so the sase-1j6 epic-symbol
# row for facts_look_like_update_skew is dropped. If a later phase needs the
# symbol allow-listed again, re-add a row re-keyed onto a still-open bead.
# sase-1oh.5.1.2/.3 consumed the scan/record/retry and payload-verification
# seams; sase-1oh.5.1.4 (rejection-recovery) consumed the push-rejection
# classification pair by wiring it into every agents-sidecar push path
# through agents_sync.publication_recovery, so those rows are dropped.
# sase-1jw.2 wires the machine-local plan project readers into approval; the
# original symbol allowlist rows are now consumed and have been removed.
# sase-1jx.10.1.4 (Apply, progress, Ready, and Failed) consumes
# run_project_init, NewProjectSelection, and record_owner_selection through
# the durable apply flow and shared init hand-off.
# sase-1jx.12.1.3 (create-execution) consumes record_visibility_selection
# through the durable create success path, including dismissed-modal completion.
# sase-1jm.9.4 (arrivals-finish) exported reveal_filtered_loaded_agent for the
# link-follow filtered reveal; sase-1jm.9.5 (archive-restore-run) consumed it
# for the restore-and-show filtered-target rule, so its row was dropped.
# sase-1jx.13.6.4 (source-stage) consumed fit_hint_segments for the Source
# stage's width-aware hints through source_hint_line, so its row is dropped.
# sase-1kj.7 (startup-telemetry) consumed patch_relation_index_real_build_count
# by reading it onto tui_startup rows, so its row is dropped.
# sase-1o5.3 (presenter) consumed the question-round projection seams it
# renders (NumberedQuestionRound, QuestionEntryView, QuestionPolicyView,
# QuestionRoundView, load_question_round, plus phase 2's
# project_question_round binding) through the GATE-section swap, and
# sase-1o5.5 (context-section) consumed the multi-round entry points and
# stub seams by mounting them on the Context card. The sase-1o5 landing
# retired the rest: the presenter's typed helpers name the remaining view
# dataclasses, parse_question_round_wire went private, and the heading
# protocol was replaced by QuestionRoundStub.
# sase-1ko.5 (delivery-plan) exported current_instruction_delivery for adapters;
# sase-1ko.7 (claude) is its first consumer.
# sase-1nf.10.1.1 (retry-policy) exported failure-accounting and drain-selection
# facades; sase-1nf.10.1.3 (drain-accounting) consumes them in commit drains
# through the typed selection and accounting facades, so these rows are
# dropped.
# sase-1no.2 exported STRANDED_LEAF_STYLE / STRANDED_BREADCRUMB_STYLE as
# module constants (not public defs, so they cannot be --epic-symbol rows)
# for sase-1no.3; sase-1no.4 consumed blocked_sentence, so its row is dropped.
# sase-1pj.1.1.1 exported staged-handoff storage/receipt helpers; later
# phases consume them (adoption 1.1.2, proposal-command 1.1.4).
# Proposal-command now consumes the remaining helpers in plan_propose_handler.py;
# its --epic-symbol rows are removed.
# sase-1pj.4.1.5 exported the host-owned workflow completion seam; sase-1pj.4.1.6
# consumes it by routing agent, bash, and Python HITL reviews through staging.
# The sase-1pj.4.1 land deleted the unused compatibility wrapper, privatized the
# in-file error type, and typed WorkflowSuspended with the prepared review, so
# its rows are dropped.
# sase-1pj.3 (questions-pipe) made StagedAdoptionOutcome private after the
# questions and pipe adopters used it in-file as _StagedAdoptionOutcome.
# sase-1pj.5.1.4 consumed the staged-monitor transaction. Its implementation
# details and payload readers are private; prepared-reservation state is
# inspected directly by focused tests rather than through a public reader.
# sase-1q4 exported the wait_target facade and consumed it from wait runtime,
# the editor suggestion path, and sase agent wait. The land deleted the unused
# Python wait_targets_with_descriptions facade, so no sase-1q4 rows remain.
# Recovery-service phase sase-1pj.6.1.6 consumed the detached successor delivery
# API through the host recovery service, so its rows are dropped.
# sase-1qz.6.1.4.1.4 (bootstrap-ack) exported the child-side bootstrap gate;
# sase-1qz.6.1.4.1.5 (settlement) observes the versioned ack through
# read_recovery_ack instead of parent-side synthesis. The bare ack
# constructor is private to recovery_successor (require/enforce own the
# only production construction paths), and the sase-1qz.6.1.4.1 land
# privatized the in-file-only observation shape and typed bootstrap failure,
# so no sase-1qz.6.1.4.1 rows remain.
# sase-1pj.7.1.1 exported the shared workspace-retention adapter; sase-1pj.7.1.2
# (monitor-retention) consumed settle_stranded_workspace and its request
# types by routing every monitor terminal claim disposal through the adapter,
# so those rows are dropped. sase-1pj.7.1.5.1 privatized the in-file-only
# settlement result, so its parent-scoped row is dropped.
# sase-1r5.1.3 consumed CredentialRetry in the SDD store clone and sase-1r5.1.4
# consumed CredentialRetryBudget in network git and the lease fetch, so the rows
# sase-1r5.1.2 added for the adopters are dropped.
# sase-1rd.2 exported the ACE-run trash facade, review snapshots, and the review
# payload; sase-1rd.3 (preview notification) consumes the snapshot writer, the
# payload encoder, and the snapshot dir through the chop. sase-1rd.4 (review
# modal) now consumes the payload parser, review dataclasses, and snapshot item
# through the modal and its snapshot consistency check, so those phase rows were
# dropped after landing.
# sase-1qz.7 (start-over and leave recovery) consumed AgentHijackConfig
# (validated config annotation in the release preview path),
# strip_hijack_launch_directives (Edit replacement-prompt sanitization), so
# those rows were dropped after landing. sase-1qz.9 now consumes
# normalize_hijack_rung for the recovery panel's displayed model rung; its
# temporary whitelist entry is removed here.
# lookup-core exported the targeted artifact lookup facade and compact
# hit/target wires; the named-cutover phase consumed them by switching
# public named/dismissed lookups onto lookup_agent_artifacts, so no
# allowlist rows remain.
# sase-1tb.4 (video-frame-cache) landed the ffmpeg frame service in
# _viewer_video_frames.py, which consumes the ffprobe metadata surface, so
# those rows are dropped. sase-1tb.5 (inspect-scrubber) consumes the
# frame-cache public surface in the inspect view, plus the metadata summary
# for the media label, so those --epic-symbol rows are dropped.
# sase-1t3.10.1.2 (scalar-row-adapters) exports the compact list facade and
# ordinary-row constructors; sase-1t3.10.1.3 (workflow-list-cutover) consumes
# them by switching TUI acquisition to the compact APIs. Drop each row once
# that phase lands its production consumer.
# sase-1t3.10.1.4 (bounded-retention) exports the selected-detail owner
# seams; the child-epic land agent owns them while it verifies ownership
# behavior and wires any explicit deselection hooks the soak requires.
# sase-1tz.2.1.2 (digest_render) consumes the axe error-signature grouping
# surface exported by sase-1tz.2.1.1, so those --epic-symbol rows are dropped.
# sase-1vd.3 (copy-panel) landed the production consumer of the question-copy
# display API: the question panel annotates QuestionCopyDisplay, types snapshots
# with QuestionCopyItem, and calls display_question_copy_items from the copying
# mixin and the qa_markdown TUI flag, so those rows were dropped after landing.
# sase-1vn.4.1.5 wired activation inspection and the stable recovery submission
# path into epic_liveness; the sase-1vn.4.1 land agent deleted the test-only
# in-store submission entry and privatized the in-file request builders, so no
# recovery rows remain.
# sase-1w1.6.1.3 (inbox_policy) added a shared notification projection adapter.
# It consumes the module-private _InventoryEntry and has only same-module callers,
# so it remains private; project_followed_attention_notifications is the caller API.
# sase-1wd.2 (identity) exports the shared Textual-free model formatters;
# sase-1wd.3 (inspector) consumes compact_model_token for the unified
# Model/Role cells and recorded_model_value_text for the detail strip, and
# sase-1wd.4 (load) consumes compact_model_token for the CLI MODEL column
# and the cap-chip tooltip. Drop each row once that phase lands its
# production consumer.
# sase-1x4.3 exports the escalation facts and core facade consumed by
# question-escalation in sase-1x4.4; drop these guards when that phase lands.
# The escalation lineage reader is already consumed by hijack ranking.
# sase-1yx.2.1.1.1.1 (core-reducer) exported the epic re-arm facade; the
# crash-notices phase (sase-1yx.2.1.1.1.4) consumes the crashed slot, so no
# re-arm rows remain.
# sase-1yx.6.1.6 (sase-admission) exports the bridge-facing approved-launch
# setters; sase-bob consumes report_source (the per-tick intake/backlog report),
# reservation (harvest launch proofs), and launch_proc_status (bridge startup
# proc evidence), tracked by URI pragmas on the APIs.
# Check the turn-binding pragmas against this workspace's sase-bob when open.
# Symvision otherwise looks for siblings and misses nested linked checkouts.
# sase-21s.5 (research sidecar) consumes the gh: mirror serve and gate API, and
# sase-21s.6 (evict) inventories both cache roots, so no git-mirror rows remain.
# sase-252.1.2 (rules) exports the machine-restart facade. sase-252.1.5 (waiters)
# consumes the rule for after a restart, and sase-252.1.8 (reboot) consumes the
# preview and opens planned records. sase-252.1.5.1.3 (store) exports RebootStore,
# whose first caller is sase-252.1.5.1.4 (inventory). sase-252.1.5.1.1 (capture)
# exports the reader of start files, which sase-252.1.5.1.4 (inventory) consumes, and
# the relaunch from one, which sase-252.1.5.1.6 (replay) consumes. Each phase drops its
# rows.
# Never put a comment
# line inside the continued command below: just joins the lines, so the comment
# would swallow every later argument.
_lint-symvision *args: _setup
    @{{ venv_bin }}/python tools/check_epic_symbol_freshness
    SASE_SYMVISION_BEAD_STATUS_ONLY=1 BD_COMMAND=tools/sase_bead {{ venv_bin }}/symvision src/sase \
        --exclude-decorator gate_command_entrypoint \
        --exclude-decorator builtin_chop \
        --external-repo-path sase/repos/linked/sase-bob \
        --epic-symbol 'sase-252.1.5(judge_after_restart)' \
        --epic-symbol 'sase-252.1.5.1.4(RebootStore)' \
        --epic-symbol 'sase-252.1.5.1.4(RunnerStartRead)' \
        --epic-symbol 'sase-252.1.5.1.4(read_runner_start)' \
        --epic-symbol 'sase-252.1.5.1.6(RunnerRelaunch)' \
        --epic-symbol 'sase-252.1.5.1.6(RunnerRelaunchError)' \
        --epic-symbol 'sase-252.1.5.1.6(prepare_runner_relaunch)' \
        --epic-symbol 'sase-252.1.8(begin_planned_restart)' \
        --epic-symbol 'sase-252.1.8(judge_before_restart)' \
        {{ args }}

# Check Python file line counts (private, extracted for per-stage wrapping)
_lint-toobig *args:
    {{ venv_bin }}/toobig src {{ if args == "" { "1000 850 700" } else { args } }}
    {{ venv_bin }}/toobig tests {{ if args == "" { "1000 850 700" } else { args } }}

# Auto-fix all code (format + keep-sorted + docs budget ratchet)
fix: (_header "fix") fmt-py fmt-docs docs-gen fmt-md fix-keep-sorted fix-docs-budgets sync-footprint-catalog sync-completion-spec

# Auto-format all code
fmt: (_header "fmt") fmt-py fmt-docs docs-gen fmt-md

# Auto-format Python code
fmt-py: _setup-format-tools
    @printf "\n---------- Formatting Python with ruff... ----------\n"
    {{ format_venv_bin }}/ruff format src/ tests/
    @printf "\n---------- Fixing Python with ruff... ----------\n"
    {{ format_venv_bin }}/ruff check --fix src/ tests/

# Auto-format Markdown files
fmt-md: _setup-prettier
    @printf "\n---------- Formatting Markdown with prettier... ----------\n"
    {{ prettier_bin }} --write "**/*.md"

# Renderer registry sources: tools/render_model_docs, tools/render_config,
# tools/render_applicability, tools/render_install_command, tools/render_moves,
# and tools/render_docs_map.
# Shared modules: tools/docs_moves.py and tools/docs_render_utils.py.
# Section-move operator: tools/docs_split.
# Render generated Markdown blocks. The glossary and design-decision renderers
# pipe through the repo Prettier, so it must exist before rendering.
fmt-docs: _setup-format-tools _setup-prettier
    @printf "\n---------- Rendering generated docs... ----------\n"
    {{ format_venv_bin }}/python tools/render_docs --format-only

# Render generated docs whose sources import the sase package.
docs-gen: _setup-app-import
    @printf "\n---------- Rendering sase-backed docs... ----------\n"
    {{ venv_bin }}/python tools/render_docs --sase-only

# Auto-fix keep-sorted blocks in YAML files
fix-keep-sorted: _setup-keep-sorted
    @printf "\n---------- Fixing keep-sorted blocks in YAML files... ----------\n"
    git ls-files -z '*.yml' '*.yaml' | xargs -0 -r sh -c 'for path do [ ! -e "$path" ] || printf "%s\0" "$path"; done' sh | xargs -0 -r {{ keep_sorted_bin }}

# Lint keep-sorted blocks in YAML files (CI mode)
lint-keep-sorted: _setup-keep-sorted
    @printf "\n---------- Checking keep-sorted blocks in YAML files... ----------\n"
    git ls-files -z '*.yml' '*.yaml' | xargs -0 -r sh -c 'for path do [ ! -e "$path" ] || printf "%s\0" "$path"; done' sh | xargs -0 -r {{ keep_sorted_bin }} --mode lint

# Check all formatting (CI mode)
fmt-check: (_header "fmt-check") fmt-py-check fmt-md-check fmt-docs-check docs-gen-check

# Check generated Markdown blocks are current (CI mode, no writes)
fmt-docs-check: _setup-format-tools _setup-prettier
    @printf "\n---------- Checking generated docs... ----------\n"
    {{ format_venv_bin }}/python tools/render_docs --format-only --check

# Check generated docs whose sources import the sase package.
docs-gen-check: _setup-app-import
    @printf "\n---------- Checking sase-backed docs... ----------\n"
    {{ venv_bin }}/python tools/render_docs --sase-only --check

# Regenerate the checked-in Footprint catalog from every sase registry.
sync-footprint-catalog: _setup-app-import
    {{ venv_bin }}/python tools/sync_footprint_catalog --write

# Check the Footprint catalog matches the registries (CI mode, no writes).
sync-footprint-catalog-check: _setup-app-import
    {{ venv_bin }}/python tools/sync_footprint_catalog --check

# Check the bundled size-alias policy from models.yml (CI mode, no writes).
# Fails with fix-it diagnostics when the shipped catalog, tier defaults, or
# alias pools violate policy; run `just fix` after editing models.yml.
model-policy-check: _setup
    @printf "\n---------- Checking shipped model policy... ----------\n"
    {{ venv_bin }}/python -m sase.llm_provider.model_policy --check

# Check Python formatting (CI mode)
fmt-py-check: _setup-format-tools
    @printf "\n---------- Checking Python formatting with ruff... ----------\n"
    {{ format_venv_bin }}/ruff format --check src/ tests/

# Check Markdown formatting (CI mode)
fmt-md-check: _setup-prettier
    @printf "\n---------- Checking Markdown formatting with prettier... ----------\n"
    {{ prettier_bin }} --check "**/*.md"

# Fast parallel test run, no coverage (use test-cov to enforce coverage gate).
# Excludes the slow and PNG visual snapshot suites; use
# `just fix-tui-screenshots --check` (or the `test-visual` alias) for those.
# The runner ignores visual test directories before collection, so this lane
# does not need the pinned visual renderer stack.
[positional-arguments]
test *args: _setup (_header "test")
    @printf "\n---------- Running pytest (parallel, no coverage)... ----------\n"
    @SASE_JUST_INVOCATION_DIR="{{ invocation_directory() }}" {{ venv_bin }}/python tools/run_pytest fast "$@"

# Run the default fast suite with opt-in cost attribution, then print the
# latest attribution report. This loads the heavier cost plugin only for this
# lane; ordinary fast/cov/scoped runs keep the cheap timing recorder.
[positional-arguments]
test-cost *args: _setup (_header "test-cost")
    @printf "\n---------- Running pytest cost attribution lane... ----------\n"
    @SASE_JUST_INVOCATION_DIR="{{ invocation_directory() }}" {{ venv_bin }}/python tools/run_pytest cost "$@"
    @{{ venv_bin }}/python tools/test_cost_report
    @{{ venv_bin }}/python tools/check_test_cost_budgets

# Check the latest test-cost recording against committed suite-cost budgets.
[positional-arguments]
test-cost-budget *args: _setup
    @printf "\n---------- Checking pytest cost budgets... ----------\n"
    @{{ venv_bin }}/python tools/check_test_cost_budgets "$@"

# Run every test module migrated to AcePageGroup with forced fresh AcePage
# instances. This keeps the shared-page optimization honest without recording
# timings or selection-health evidence.
test-ace-page-group-isolated: _setup (_header "test-ace-page-group-isolated")
    @printf "\n---------- Running ACE shared-page forced-isolation lane... ----------\n"
    @SASE_JUST_INVOCATION_DIR="{{ invocation_directory() }}" {{ venv_bin }}/python tools/run_pytest ace-page-group-isolated

# Diff-scoped test lane: selects tests from the change set, runs them serially
# without taking a suite-gate lease, and escalates to the governed full lane
# when the selection is too large or a broadening rule fires.
#
# The middle gear is the one exception to the serial no-lease shape: a
# selection only the serial-runtime budget rejected asks the gate once for a
# small bundle of worker tokens and runs at the granted width instead of
# escalating. It never queues for one — a refused grant escalates.
#
# Depends on `_setup`, not `_setup-visual`, because the selector excludes
# `tests/ace/tui/visual/**` unconditionally, so nothing collected here imports
# Pillow. If that exclusion is ever removed, this recipe must go back to
# `_setup-visual`.
[positional-arguments]
test-scoped *args: _setup (_header "test-scoped")
    @printf "\n---------- Running diff-scoped pytest selection... ----------\n"
    @SASE_JUST_INVOCATION_DIR="{{ invocation_directory() }}" {{ venv_bin }}/python tools/run_pytest scoped "$@"

# Run slow tests (excluded from the default `just test` run)
[positional-arguments]
test-slow *args: _setup (_header "test-slow")
    @printf "\n---------- Running slow pytest subset... ----------\n"
    @SASE_JUST_INVOCATION_DIR="{{ invocation_directory() }}" {{ venv_bin }}/python tools/run_pytest slow "$@"

# Run the Get started tutorial suite against fakey in a temporary HOME.
# Slow by design: the `slow` marker keeps it out of `just test`, and the
# scheduled Full CI lane (the tutorial-tests job in ci.yml) runs this recipe.
[positional-arguments]
test-tutorials *args: _setup (_header "test-tutorials")
    @printf "\n---------- Running tutorial tests (fakey, temporary HOME)... ----------\n"
    @SASE_JUST_INVOCATION_DIR="{{ invocation_directory() }}" {{ venv_bin }}/python -m pytest tests/test_tutorials.py -m "not visual" "$@"

# Capture, compare, and apply ACE and pager TUI screenshot goldens.
# Update mode salvages per node and per golden: failed nodes are retried
# (bounded), trusted captures are applied, and the rest are skipped with
# warnings under status `partial` — the run still exits 0. A full inventory
# applies created and updated candidates; stale removals need complete
# evidence and are otherwise skipped with a warning. Pass --check for the
# strict CI form, which fails on drift without writing goldens.
# Arguments after `--` are pytest selectors (paths, node IDs, `-k`);
# `-n N` is accepted and translated to the governed worker request.
# Local `just check-full` runs the update form; CI uses `--check`.
# `just` may normalize a non-zero child code to 1. Automation that needs
# the distinction should read the run manifest or invoke
# tools/fix_tui_screenshots directly.
[positional-arguments]
fix-tui-screenshots *args: _setup-visual (_header "fix-tui-screenshots")
    @printf "\n---------- Running TUI screenshot maintenance... ----------\n"
    @SASE_JUST_INVOCATION_DIR="{{ invocation_directory() }}" {{ venv_bin }}/python tools/fix_tui_screenshots "$@"

# Check ACE and pager TUI screenshot goldens without writing. Supported
# alias of `just fix-tui-screenshots --check`.
[positional-arguments]
test-visual *args: _setup-visual (_header "test-visual")
    @printf "\n---------- Checking TUI screenshot goldens... ----------\n"
    @SASE_JUST_INVOCATION_DIR="{{ invocation_directory() }}" {{ venv_bin }}/python tools/fix_tui_screenshots --check "$@"

# Reproduce visual convergence flakes by running a fixed 24-worker pool on two
# CPUs (12x oversubscription). The default is 24 because this is an exact request
# on the shared pytest pool: it must fit a host's `tool_runs.max_test_workers`,
# and athena's is 24. The dated baselines below were measured with 26 workers.
#
# Pre-fix baseline, measured 2026-07-27:
# 116 failed, 246 passed, 1 skipped in 567.51s, including one convergence timeout.
# Convergence-only fix (sase-9y.2): 15 failed, 347 passed, 1 skipped in
# 566.68s, with no convergence timeout. Final exact-frame fix (sase-9y.3):
# 363 passed, 1 skipped in 9m37s under the same 26-worker/two-CPU contention,
# retaining exact PNG equality without regenerating goldens.
# Baseline refresh (sase-e9.3), measured 2026-08-02: 405 passed, 1 skipped in
# 605.72s (0:10:05) under the same 26-worker/two-CPU contention path, retaining
# exact PNG equality without regenerating goldens. The local run disabled only
# suite-gate admission because sibling workspaces were holding the shared pool.
# Override the CPU list or worker count with SASE_VISUAL_CONTENTION_CPUS and
# SASE_VISUAL_CONTENTION_WORKERS.
[positional-arguments]
test-visual-contention *args: _setup-visual (_header "test-visual-contention")
    @printf "\n---------- Running visual pytest contention harness... ----------\n"
    @command -v taskset >/dev/null || { printf "test-visual-contention requires taskset\\n" >&2; exit 1; }
    @taskset -c "${SASE_VISUAL_CONTENTION_CPUS:-0,1}" env SASE_PYTEST_WORKERS="${SASE_VISUAL_CONTENTION_WORKERS:-24}" SASE_JUST_INVOCATION_DIR="{{ invocation_directory() }}" {{ venv_bin }}/python tools/run_pytest visual "$@"

# Reproduce the default (non-visual) lane's timing flakes, the same way
# `test-visual-contention` reproduces the PNG lane's: a fixed worker pool pinned
# to two CPUs. This lane defaults to 26 workers (13x oversubscription) rather
# than that recipe's 24, because it takes no lease from the shared pytest pool.
# It repeats N times, with a per-node failure tally at the end. One pass is not
# evidence about a class whose base rate is under one node per run; the tally is
# what makes a fix falsifiable.
#
# This lane is an opt-in diagnostic. It takes no suite-gate lease and records
# nothing in the durable selection-health store, and it is deliberately
# unreachable from `just check` and `just check-full`. It starves the host on
# purpose, so other agents' runs on this machine will slow down while it runs.
#
# Pass paths or node IDs to restrict the soak -- a full-suite repeat is far too
# slow to iterate a fix against:
#   just test-contention -- tests/ace/tui/test_stall_watchdog_telemetry.py
#
# Pre-fix baseline (sase-h8.1), measured 2026-08-07 at 7bbd82a47 on the
# 64-core host: 26 workers on two CPUs, 4 repeats of 188 items drawn from 19
# files that own known reproducible-flake nodes, 480.4s total. 4 red repeats,
# 4 distinct nodes:
#   4/4  tests/test_contract_manifest.py::test_contract_set_serial_runtime_stays_within_budget
#   3/4  tests/ace/tui/test_agent_metadata_search.py::test_inline_metadata_search_commit_repeat_q_and_passthrough
#   3/4  tests/ace/tui/test_agent_metadata_search.py::test_inline_metadata_search_reverse_key_override
#   1/4  tests/ace/tui/util/test_stall_watchdog.py::test_watchdog_records_one_stall_with_stack_and_context
# The same selection is green unpinned (measured 12.6x faster), which is the
# point: the pinning, not the selection, is what makes the class deterministic.
# The contract-set runtime node named above was retired in favor of a
# deterministic manifest-entry guard; keep the line as historical baseline.
#
# Override the CPU list, worker count, or repeat count with
# SASE_CONTENTION_CPUS, SASE_CONTENTION_WORKERS, and SASE_CONTENTION_REPEAT.
#
# A whole-suite soak (no paths or node IDs) shards collection: each worker
# collects and runs only its own share of the test files
# (tests/_contention_shards.py). Whole collection on every worker needed about
# 1 GB per worker and OOM-killed the 16 GB CI runner mid-collection. Explicit
# paths or an explicit SASE_PYTEST_DIST keep whole collection on every worker.
#
# Every soak also runs a diagnostic sampler (tests/_contention_sampler.py) off
# the pinned CPUs: each SASE_CONTENTION_SAMPLE_SECONDS (default 15) it prints a
# `[contention-diag]` line -- soak RSS/PSS by role, host and cgroup memory, PSI,
# OOM counters, scratch, /tmp, and workspace headroom, collection and test progress --
# and records the sender of any SIGTERM/SIGINT/SIGHUP that reaches the soak.
# Records land in .pytest_cache/sase-contention/diagnostics/.
[positional-arguments]
test-contention *args: _setup (_header "test-contention")
    @printf "\n---------- Running default-lane pytest contention harness... ----------\n"
    @command -v taskset >/dev/null || { printf "test-contention requires taskset\\n" >&2; exit 1; }
    @taskset -c "${SASE_CONTENTION_CPUS:-0,1}" env SASE_JUST_INVOCATION_DIR="{{ invocation_directory() }}" {{ venv_bin }}/python tools/run_pytest contention "$@"

# Update ACE and pager TUI screenshot goldens. Supported alias of
# `just fix-tui-screenshots`. Like the canonical command, it exits 0 with
# status `partial` when some goldens are left untouched behind warnings.
# The maintenance runner refuses updates outside
# the pinned renderer environment, off Linux, or in real CI (`GITHUB_ACTIONS`,
# or `CI` without `SASE_AGENT` / `SASE_MONITOR_ID`).
[positional-arguments]
update-visual-snapshots *args: _setup-visual (_header "update-visual-snapshots")
    @printf "\n---------- Updating TUI screenshot goldens... ----------\n"
    @SASE_JUST_INVOCATION_DIR="{{ invocation_directory() }}" {{ venv_bin }}/python tools/fix_tui_screenshots "$@"

# Run optional real-terminal ACE smoke coverage. This launches the TUI in a
# PTY, so keep it separate from the default and visual snapshot lanes.
[positional-arguments]
test-terminal-smoke *args: _setup-terminal-smoke (_header "test-terminal-smoke")
    @printf "\n---------- Running terminal smoke pytest subset... ----------\n"
    @SASE_JUST_INVOCATION_DIR="{{ invocation_directory() }}" {{ venv_bin }}/python tools/run_pytest terminal-smoke tests/ace/tui/terminal_smoke "$@"

# Parallel test run with coverage reports + 50% gate (used by CI). Excludes
# the visual snapshot suite before collection.
[positional-arguments]
test-cov *args: _setup (_header "test-cov")
    @printf "\n---------- Running pytest with coverage... ----------\n"
    @SASE_JUST_INVOCATION_DIR="{{ invocation_directory() }}" {{ venv_bin }}/python tools/run_pytest cov "$@"

# Record the per-test coverage baseline the diff-scoped selector consumes, and
# cache it host-locally so this host stops depending on the CI artifact alone.
# Line coverage only, no gate, no reports: `coverage_contexts.toml` explains
# why branch coverage is off here (906 MB of artifact against 49 MB, for an
# answer selection never asks). CI Telemetry runs this on scheduled master
# runs and publishes `.coverage` as `sase-coverage-contexts-<sha>`; `just
# refresh-contexts-baseline` is how an agent gets that artifact instead. Set
# `SASE_TEST_SELECTION_INSTALL_CONTEXTS=0` to record without caching.
[positional-arguments]
test-contexts *args: _setup (_header "test-contexts")
    @printf "\n---------- Recording per-test coverage contexts... ----------\n"
    @SASE_JUST_INVOCATION_DIR="{{ invocation_directory() }}" {{ venv_bin }}/python tools/run_pytest cov-contexts "$@"
    @{{ venv_bin }}/python tools/install_coverage_contexts --if-enabled

# Run the default test suite and fail if it mutates the production sidecar
# bead store.
[positional-arguments]
test-bead-store-soak *args: _setup (_header "test-bead-store-soak")
    @printf "\n---------- Running bead-store soak check... ----------\n"
    @SASE_JUST_INVOCATION_DIR="{{ invocation_directory() }}" {{ venv_bin }}/python tools/check_bead_store_soak -- {{ venv_bin }}/python tools/run_pytest fast "$@"

# Run tests across all Python versions
test-tox: _setup
    {{ venv_bin }}/tox

# Run tests for a specific Python version (e.g., just test-py 312)
test-py VER: _setup
    {{ venv_bin }}/tox -e py{{ VER }}

# Regenerate the committed contract-set manifest (tests/contract_manifest.txt)
# from the `contract` pytest marker. Run this after adding or removing
# `@pytest.mark.contract` from a test module.
refresh-contract-manifest: _setup
    @printf "\n---------- Regenerating contract test manifest... ----------\n"
    {{ venv_bin }}/python tools/refresh_contract_manifest

# Refresh the committed whole-suite shard timing table
# (tests/shard_timings.json) from this host's local per-test-file duration
# recordings, used to balance the master gate's SASE_TEST_SHARD split. Pass
# --check to verify without writing, or --print-plan N to preview an N-shard
# split.
[positional-arguments]
refresh-shard-timings *args: _setup
    @printf "\n---------- Refreshing shard timing table... ----------\n"
    {{ venv_bin }}/python tools/refresh_shard_timings "$@"

ratchet-core-pin *args: _venv
    @{{ venv_bin }}/python tools/ratchet_core_pin {{ args }}

# Propose moving sase-core-revision.txt (the pinned Rust core revision CI
# builds from) forward to sase-core's current remote HEAD. Pass --check to
# verify without writing, or --report-only to preview the pin change.
ratchet-core-revision *args: _venv
    @{{ venv_bin }}/python tools/ratchet_core_revision {{ args }}

audit-patch-stitch-terminology: _setup
    @printf "\n---------- Auditing Patch/stitch terminology... ----------\n"
    {{ venv_bin }}/python tools/audit_patch_stitch_terminology --repo-root .

# Download the newest per-test coverage-contexts baseline published by CI
# Telemetry's coverage-contexts job into the host-local cache. Selection itself
# never touches the network: it reads whatever this recipe last cached, and
# falls back to the static import closure when the cache is empty.
[positional-arguments]
refresh-contexts-baseline *args: _setup (_header "refresh-contexts-baseline")
    @{{ venv_bin }}/python tools/fetch_coverage_contexts "$@"

# Summarize diff-scoped selection health from the durable, host-local record
# store: coverage, escalation rate, worker-seconds avoided, the broadening-rule
# histogram, and every false negative (a test that failed in a full run after a
# scoped run over an ancestor commit excluded it). Pass --json for the same
# numbers machine-readably.
[positional-arguments]
selection-health *args: _setup (_header "selection-health")
    @{{ venv_bin }}/python tools/selection_health "$@"

# Measure diff-scoped selection recall against per-test coverage ground truth by
# replaying real history: each of the last N commits is checked out into a
# throwaway detached worktree, its own diff against its parent becomes the
# change set, and the selection that produces is compared against the test files
# coverage recorded as executing those lines. Reports recall twice — closure
# only, and closure plus contexts — because the gap between them is exactly the
# exposure a workspace with no cached baseline runs with.
#
# This is a measurement tool, not a gate: it is deliberately absent from `check`
# and `check-full`, and `--execute` (which really runs the missed tests) is
# opt-in and must stay that way.
[positional-arguments]
selection-backtest *args: _setup (_header "selection-backtest")
    @{{ venv_bin }}/python tools/selection_backtest "$@"

# Replay retained ToolRun logs through the pure triage bindings. Read-only
# with respect to the ledger: it writes only `report.json` and an `audit.md`
# worksheet under `--out-dir`. A measurement tool, not a gate.
[positional-arguments]
tool-triage-backtest *args: _setup (_header "tool-triage-backtest")
    @{{ venv_bin }}/python tools/tool_triage_backtest "$@"

# Agent default: whole-repo lint gates plus a diff-scoped test lane that never
# queues behind another agent's run — it is serial and takes no suite-gate
# lease, except for the middle gear's small non-blocking one (see
# `test-scoped`). `just check-full` is exhaustive and is not an agent default;
# agents run it only when explicitly instructed (typically a CI failure).
#
# The `toobig` line-count gate is deliberately not a `check`/`check-full`
# stage: an agent can rarely act on it (the toobig_split routine owns those
# splits). It still runs in `just lint`, which CI's lint and master-gate jobs
# run, and on demand via `just toobig`.
#
# `tools/run_silent` discards the scoped stage's captured output on success,
# so `print_scoped_summary` runs as a separate step right after it returns —
# outside that captured region — and reads the selection manifest `test-scoped`
# just finished writing to show what the run decided either way.
#
# Agents must run guarded tools through `sase tool run` (docs/reference/automation/tools.md).
# The guard is the first dependency, ahead of `_setup`, so a refusal costs
# milliseconds rather than a dependency sync.
_require-tool-run name:
    @tools/require_tool_run {{ name }}

check: (_require-tool-run "check") _setup
    @tools/run_silent "epic-symbol freshness" {{ venv_bin }}/python tools/check_epic_symbol_freshness
    @tools/run_silent "fmt (python)"       just fmt-py-check
    @tools/run_silent "fmt (markdown)"     just fmt-md-check
    @tools/run_silent "fmt (generated docs)" just fmt-docs-check
    @tools/run_silent "fmt (sase-backed docs)" just docs-gen-check
    @tools/run_silent "model policy" just model-policy-check
    @tools/run_silent "lint (keep-sorted)" just lint-keep-sorted
    @tools/run_silent "lint (ruff)"        just _lint-ruff
    @tools/run_silent "lint (mypy)"        just _lint-mypy
    @tools/run_silent "lint (feature flags)" just _lint-flags
    @tools/run_silent "lint (pyscripts)"   just _lint-pyscripts
    @tools/run_silent "lint (test waits)"  just _lint-test-waits
    @tools/run_silent "lint (shared utilities)" just _lint-shared-utilities
    @tools/run_silent "lint (eager annotations)" just _lint-eager-annotations
    @tools/run_silent "lint (changelog)"   just _lint-changelog
    @tools/run_silent "lint (patch/stitch terminology)" just _lint-patch-stitch-terminology
    @tools/run_silent "lint (symvision)"   just _lint-symvision
    @tools/run_silent "lint (docs contract)" just docs-lint
    @tools/run_silent "SASE validation"     just validate
    @{{ venv_bin }}/python tools/probe_core_floor --advisory --sase-core-dir "{{ sase_core_dir }}"
    @tools/run_silent "committed plans"      just validate-committed-plans
    @docs_scope="$(tools/docs_changed)"; \
    if [ "$docs_scope" = run ]; then \
        tools/run_silent "docs (build + links)" just docs-check; \
    else \
        printf "[check] Skipping docs build; no docs inputs changed.\n"; \
    fi
    @tools/run_silent "test (scoped)"      just test-scoped
    @{{ venv_bin }}/python tools/print_scoped_summary
    @tools/run_silent --finish

# Exhaustive verification: every whole-repo lint gate except `toobig` plus the
# full test suite, then a local TUI screenshot update. This is not an agent default;
# agents run it only when explicitly instructed (typically a CI failure). The
# screenshot stage is outside `tools/run_silent` so its compact report stays
# visible. CI does not run this recipe; the dedicated visual-test job uses
# `just fix-tui-screenshots --check`. A direct CI invocation refuses at the
# update stage. The screenshot stage applies what it can prove and exits 0
# with status `partial` when goldens are left untouched; read its WARNING
# block — those goldens are not known to be current.
check-full: (_require-tool-run "check-full") _setup
    @tools/run_silent "epic-symbol freshness" {{ venv_bin }}/python tools/check_epic_symbol_freshness
    @tools/run_silent "fmt (python)"       just fmt-py-check
    @tools/run_silent "fmt (markdown)"     just fmt-md-check
    @tools/run_silent "fmt (generated docs)" just fmt-docs-check
    @tools/run_silent "fmt (sase-backed docs)" just docs-gen-check
    @tools/run_silent "model policy" just model-policy-check
    @tools/run_silent "lint (keep-sorted)" just lint-keep-sorted
    @tools/run_silent "lint (ruff)"        just _lint-ruff
    @tools/run_silent "lint (mypy)"        just _lint-mypy
    @tools/run_silent "lint (feature flags)" just _lint-flags
    @tools/run_silent "lint (pyscripts)"   just _lint-pyscripts
    @tools/run_silent "lint (test waits)"  just _lint-test-waits
    @tools/run_silent "lint (shared utilities)" just _lint-shared-utilities
    @tools/run_silent "lint (eager annotations)" just _lint-eager-annotations
    @tools/run_silent "lint (changelog)"   just _lint-changelog
    @tools/run_silent "lint (patch/stitch terminology)" just _lint-patch-stitch-terminology
    @tools/run_silent "lint (symvision)"   just _lint-symvision
    @tools/run_silent "lint (docs contract)" just docs-lint
    @tools/run_silent "SASE validation"     just validate
    @{{ venv_bin }}/python tools/probe_core_floor --advisory --sase-core-dir "{{ sase_core_dir }}"
    @tools/run_silent "committed plans"      just validate-committed-plans
    @tools/run_silent "test cost"          just test-cost
    @{{ venv_bin }}/python tools/check_test_cost_budgets --report-advisories
    @tools/run_silent "flake baseline"     just selection-health --fail-on-new-flake
    @just fix-tui-screenshots
    @tools/run_silent --finish

# Render the scripted ACE demo videos (GIF + MP4), stamp
# demos/out/last_generated_date.txt, and offer to commit the results.
# Pass -y/--yes to skip the commit confirmation prompt.
[positional-arguments]
demos *args: _setup-visual _setup-demos
    #!/usr/bin/env bash
    set -euo pipefail

    auto_yes=false
    for arg in "$@"; do
        case "$arg" in
            -y|--yes) auto_yes=true ;;
            *) printf 'error: unknown argument: %s\n' "$arg" >&2; exit 2 ;;
        esac
    done

    vhs demos/tapes/sase_ace_prompt_input.tape
    vhs demos/tapes/sase_ace_agents_observability.tape
    vhs demos/tapes/sase_ace_prompt_history_stash.tape
    vhs demos/tapes/sase_ace_prs_pipeline.tape
    vhs demos/tapes/sase_ace_multi_model_fanout.tape
    just --justfile demos/Justfile postprocess
    just --justfile demos/Justfile check
    date +%Y-%m-%dT%H:%M:%S > demos/out/last_generated_date.txt

    if ! git status --porcelain -- demos/out | grep -q .; then
        printf '[demos] demos/out is unchanged; nothing to commit.\n'
        exit 0
    fi

    git status --short -- demos/out
    if [ "$auto_yes" = true ]; then
        reply=y
    elif [ -t 0 ]; then
        read -r -p "Commit regenerated demos/out artifacts? [y/N] " reply
    else
        reply=n
    fi

    case "$reply" in
        y|Y)
            git add -A -- demos/out
            git commit -m "doc: Regenerate ACE demo artifacts" -- demos/out
            ;;
        *) printf '[demos] Skipping commit; demos/out changes left in the working tree.\n' ;;
    esac

# Run the PyPI release smoke harness in a fresh Docker Compose environment.
pypi_smoke_compose := "docker compose --project-directory smoke/pypi -f smoke/pypi/docker-compose.yml"

pypi-smoke:
    {{ pypi_smoke_compose }} run --build --rm smoke check

pypi-smoke-shell:
    {{ pypi_smoke_compose }} run --build --rm smoke shell

pypi-smoke-clean:
    {{ pypi_smoke_compose }} down -v --rmi all --remove-orphans

# Enforce the sase.sh documentation contract: directory typing, frontmatter,
# word budgets, Guide and Reference hygiene, test-pin and portability rules
# (tools/check_docs, run in the format venv).
docs-lint: _setup-format-tools
    {{ format_venv_bin }}/python tools/check_docs

# Lower docs page ceilings that shrank; never raises one. Remove ceilings for
# missing pages and generated stubs.
fix-docs-budgets: _setup-format-tools
    {{ format_venv_bin }}/python tools/check_docs --fix

# Build the MkDocs Material site with strict warnings-as-errors behavior.
# This target installs only docs tooling, because the docs build does not
# import the Python package and should not need the Rust core checkout.
docs-check: _venv
    uv pip install --python {{ venv_bin }}/python --no-sources "mkdocs-material>=9.7,<10" "mkdocs-redirects>=1.2,<2" "mkdocs-rss-plugin>=1.18,<2"
    {{ venv_bin }}/mkdocs build --strict
    tools/check_docs_urls site
    {{ venv_bin }}/python tools/blog_import fixture-check

# Convert a vault note in draft mode into a temp copy of the site. Prints the
# publish-blockers report, then serves on 0.0.0.0:8000 so the post can be read
# on a phone over the tailnet. --build-only runs a strict build in the temp
# tree and writes nothing into the repo.
[positional-arguments]
blog-preview *args: _venv _setup-prettier
    uv pip install --python {{ venv_bin }}/python --no-sources "mkdocs-material>=9.7,<10" "mkdocs-redirects>=1.2,<2" "mkdocs-rss-plugin>=1.18,<2" "pyyaml" "pillow"
    {{ venv_bin }}/python tools/blog_import preview "$@"

# Fail-closed import into the repo tree. Writes the post and assets, then
# prettier, tools/check_docs, the terminology tests' blog scope, a strict
# build, and the deploy-artifact helper (skipping the PDF handbook).
[positional-arguments]
blog-publish *args: _setup _setup-prettier
    uv pip install --python {{ venv_bin }}/python --no-sources "mkdocs-material>=9.7,<10" "mkdocs-redirects>=1.2,<2" "mkdocs-rss-plugin>=1.18,<2" "pyyaml" "pillow"
    {{ venv_bin }}/python tools/blog_import publish "$@"

# Live check for a published post slug (stdlib only, hits https://sase.sh).
# Reports pass, fail, or warn per check; the beacon check warns only.
[positional-arguments]
blog-verify-live *args: _venv
    {{ venv_bin }}/python tools/blog_verify_live "$@"

# Convert the committed fixture note into a temp copy of the site and build
# it strictly. Exercises footnotes, excerpt, byline, a callout, a collapsible
# block, an image, and an absolute sase.sh link while zero posts are live.
blog-fixture-check: _venv _setup-prettier
    uv pip install --python {{ venv_bin }}/python --no-sources "mkdocs-material>=9.7,<10" "mkdocs-redirects>=1.2,<2" "mkdocs-rss-plugin>=1.18,<2" "pyyaml" "pillow"
    {{ venv_bin }}/python tools/blog_import fixture-check

# Render the committed 1200x627 social card. Visual changes need a new
# filename (update docs/overrides/main.html, both rss `image:` entries,
# and the test to match) because crawlers cache images by URL.
docs-social-card: _venv
    uv pip install --python {{ venv_bin }}/python --no-sources "pillow"
    {{ venv_bin }}/python tools/render_social_card docs/images/sase_social_card.png

# Build and validate the downloadable PDF handbook. This target installs only
# docs/PDF tooling, because docs-only CI does not check out or build the Rust
# core package required by editable `sase` installs. Keep versions in sync with
# the `docs-pdf` optional dependency group in pyproject.toml.
docs-pdf-check: _venv
    uv pip install --python {{ venv_bin }}/python --no-sources "mkdocs-material>=9.7,<10" "mkdocs-redirects>=1.2,<2" "mkdocs-rss-plugin>=1.18,<2" "mkdocs-exporter>=6.2,<7" "pillow" "pypdf>=5,<7"
    @if [ "${CI:-}" = "true" ]; then \
        {{ venv_bin }}/python -m playwright install --with-deps chromium; \
    else \
        {{ venv_bin }}/python -m playwright install chromium; \
    fi
    @set -e; \
    pdf_site_dir="$(mktemp -d)"; \
    pdf_config="$(mktemp "$PWD/mkdocs-pdf.XXXXXX")"; \
    trap 'rm -rf "$pdf_site_dir" "$pdf_config"' EXIT; \
    {{ venv_bin }}/python tools/curate_docs_pdf_nav --output "$pdf_config"; \
    SASE_PDF_BUILD_DATE="$(date -u +%Y-%m-%d)" {{ venv_bin }}/mkdocs build --strict -f "$pdf_config" --site-dir "$pdf_site_dir"; \
    {{ venv_bin }}/python tools/postprocess_docs_pdf --site-dir "$pdf_site_dir"; \
    {{ venv_bin }}/python tools/validate_docs_pdf --site-dir "$pdf_site_dir"; \
    mkdir -p site/downloads; \
    cp "$pdf_site_dir/downloads/sase-handbook.pdf" site/downloads/sase-handbook.pdf

# Verify the generated docs deploy artifact contains the normal site plus PDF.
# The post set comes from docs/blog/posts frontmatter; see the helper.
docs-deploy-artifact-check: _venv
    uv pip install --python {{ venv_bin }}/python --no-sources "pyyaml"
    {{ venv_bin }}/python tools/check_docs_deploy_artifact

# Validate SASE initialization and SDD prompt/plan frontmatter links.
validate: _setup
    {{ venv_bin }}/python tools/validate_sase_core_rs_version --pyproject pyproject.toml --published-minimum
    {{ venv_bin }}/python tools/check_feature_flags --static
    {{ venv_bin }}/python tools/sync_macro_input_schemas --check
    {{ venv_bin }}/sase validate

# Validate committed plans with the month-based schema cutover policy.
validate-committed-plans: _setup
    {{ venv_bin }}/python -m sase.scripts.validate_committed_plans

# Report the status of the last fully-completed GitHub Actions workflow set.
[positional-arguments]
workflow-status *args:
    @tools/last_workflow_set_status "$@"

# Fix code, run linters, and run tests.
all: fix lint test

# Find unused Python function/class definitions
symvision *args: (_header "symvision")
    @just _lint-symvision {{ args }}

# Check Python file line counts
toobig *args: (_header "toobig")
    @just _lint-toobig {{ args }}

# Remove build artifacts
clean:
    rm -rf build/ dist/ site/ *.egg-info src/*.egg-info .tox/ .mypy_cache/ .ruff_cache/ .pytest_cache/ htmlcov/ .coverage

# Build wheel and sdist
build: _setup
    {{ venv_bin }}/python -m build

# Build and verify package (CI mode)
build-check: build
    {{ venv_bin }}/twine check dist/*

# Activate venv in subshell
dev-shell:
    @echo "Entering dev shell... (exit to return)"
    @VIRTUAL_ENV="$(pwd)/.venv" PATH="$(pwd)/.venv/bin:$$PATH" $SHELL

# Fast-forward a clean sase-core checkout that is strictly behind origin.
# Used by `_setup` and `rust-install` so a stale auto-cloned workspace
# checkout does not rebuild missing bindings from outdated source.
# No-op when SASE_ALLOW_STALE_CORE=1 (intentional bisects).
_refresh-sase-core-checkout:
    @if [ "${SASE_ALLOW_STALE_CORE:-}" = "1" ]; then \
        exit 0; \
    fi; \
    if [ ! -x "{{ venv_bin }}/python" ]; then \
        exit 0; \
    fi; \
    "{{ venv_bin }}/python" "{{ justfile_directory() }}/tools/refresh_linked_checkout" "{{ sase_core_dir }}" || true

# --- Optional Rust backend (../sase-core) ---
# Rust-only helper targets are no-ops when the configured sase-core
# checkout is absent.

# `rust-install` builds the optional `sase_core_rs` PyO3 extension into a
# venv (defaults to the repo `.venv`). It requires `cargo` and installs
# `maturin` into the target venv on demand. Pass an explicit venv path to
# install into any other venv (e.g. `just rust-install /path/to/venv`);
# see also `rust-install-uv-tool` for the uv-tool case.

[group('rust')]
[doc("Build and install sase_core_rs into a venv (defaults to the repo .venv)")]
rust-install VENV=venv_dir_abs: _venv
    @if [ ! -d "{{ sase_core_dir }}" ]; then \
        printf "[rust-install] %s not found; skipping (Rust backend is optional).\n" "{{ sase_core_dir }}"; \
        exit 0; \
    fi
    @if ! command -v cargo > /dev/null 2>&1; then \
        printf "[rust-install] cargo not on PATH; install rustup to build the Rust backend.\n"; \
        exit 1; \
    fi
    @if [ ! -x "{{ VENV }}/bin/python" ]; then \
        printf "[rust-install] target venv %s has no bin/python; aborting.\n" "{{ VENV }}"; \
        exit 1; \
    fi
    @if [ "${SASE_ALLOW_STALE_CORE:-}" != "1" ]; then \
        just --set venv_dir "{{ venv_dir }}" --set sase_core_dir "{{ sase_core_dir }}" _refresh-sase-core-checkout; \
    fi
    # Refuse a checkout whose HEAD lacks sase-core-revision.txt (the CI pin);
    # the published-pin check below guards a different, older floor.
    @"{{ VENV }}/bin/python" "{{ justfile_directory() }}/tools/ensure_sase_core_checkout" --label rust-install --strict --sase-core-dir "{{ sase_core_dir }}" > /dev/null
    @status=0; \
    "{{ VENV }}/bin/python" tools/validate_sase_core_rs_version --sase-core-dir "{{ sase_core_dir }}" --pyproject pyproject.toml || status=$?; \
    if [ "$status" -eq 3 ]; then \
        if [ "${SASE_ALLOW_STALE_CORE:-}" = "1" ]; then \
            printf "[rust-install] WARNING: the sase-core checkout at {{ sase_core_dir }} is behind the sase-core-rs pin in pyproject.toml; proceeding because SASE_ALLOW_STALE_CORE=1.\n"; \
        else \
            printf "[rust-install] ERROR: the sase-core checkout is behind the sase-core-rs pin in\npyproject.toml; the extension built from it will not satisfy sase's tests.\nIn a SASE workspace run 'sase repo open sase-core'; otherwise update the checkout\ndirectly. Then rerun `just install-venv` (this checkout's .venv) or `sase update` (your installed `sase`).\nSet SASE_ALLOW_STALE_CORE=1 to proceed anyway (intentional bisects only).\n" >&2; \
            exit 1; \
        fi; \
    elif [ "$status" -ne 0 ]; then \
        printf "[rust-install] Note: the sase-core checkout is ahead of the published sase-core-rs pin in pyproject.toml; dev builds from {{ sase_core_dir }} ignore it. This is normal — the release-branch reconciler ratchets the published pin at release time, so no action is needed here.\n"; \
    fi
    # Harden cargo crate downloads against transient crates.io flakiness.
    # CI has hit `curl ... [16] Error in the HTTP2 framing layer` while
    # maturin's `cargo metadata` fetches deps; disabling HTTP/2 multiplexing
    # and raising the retry count makes the download resilient. Both are
    # overridable from the environment.
    # Capture the source identity after the checkout refresh above and before
    # the build below. It is written to the venv only after a successful
    # install (wheel-cache hit or source build alike), so an edit made
    # during the build still reads as stale on the next check.
    @source_identity="$("{{ VENV }}/bin/python" "{{ justfile_directory() }}/tools/_sase_core_source_identity.py" --sase-core-dir "{{ sase_core_dir }}")"; \
    cache_tool="{{ justfile_directory() }}/tools/sase_core_wheel_cache"; \
    cached_wheel="$("{{ VENV }}/bin/python" "$cache_tool" lookup --sase-core-dir "{{ sase_core_dir }}" --python "{{ VENV }}/bin/python" || true)"; \
    if [ -z "$cached_wheel" ]; then \
        "{{ VENV }}/bin/maturin" --version > /dev/null 2>&1 || uv pip install --python "{{ VENV }}/bin/python" maturin; \
        cached_wheel="$("{{ VENV }}/bin/python" "$cache_tool" store --sase-core-dir "{{ sase_core_dir }}" --python "{{ VENV }}/bin/python" --maturin "{{ VENV }}/bin/maturin" || true)"; \
    fi; \
    if [ -n "$cached_wheel" ]; then \
        printf "[rust-install] Installing cached sase_core_rs wheel from %s.\n" "$cached_wheel"; \
        uv pip install --python "{{ VENV }}/bin/python" --reinstall-package sase-core-rs "$cached_wheel"; \
    else \
        "{{ VENV }}/bin/maturin" --version > /dev/null 2>&1 || uv pip install --python "{{ VENV }}/bin/python" maturin; \
        marker="$(mktemp)"; \
        trap 'rm -f "$marker"' EXIT; \
        touch "$marker"; \
        VIRTUAL_ENV="{{ VENV }}" \
            PYO3_USE_ABI3_FORWARD_COMPATIBILITY=1 \
            CARGO_NET_RETRY="${CARGO_NET_RETRY:-10}" \
            CARGO_HTTP_MULTIPLEXING="${CARGO_HTTP_MULTIPLEXING:-false}" \
            "{{ VENV }}/bin/python" "{{ justfile_directory() }}/tools/dev_install_sase_core_rs" --sase-core-dir "{{ sase_core_dir }}" --maturin "{{ VENV }}/bin/maturin" --profile release && \
        "{{ VENV }}/bin/python" "{{ justfile_directory() }}/tools/purge_sase_core_rs_extensions" --exclude-newer-than "$marker"; \
        build_status=$?; \
        if [ "$build_status" -ne 0 ]; then \
            exit "$build_status"; \
        fi; \
        "{{ VENV }}/bin/python" "{{ justfile_directory() }}/tools/sase_core_wheel_cache" store --sase-core-dir "{{ sase_core_dir }}" --python "{{ VENV }}/bin/python" --maturin "{{ VENV }}/bin/maturin" || true; \
    fi; \
    if [ -n "$source_identity" ]; then \
        printf "%s\n" "$source_identity" > "{{ VENV }}/.sase-core-rs-source.json"; \
    fi
    # Keep the LSP server in lockstep with the extension: both are built
    # from the same sase-core checkout, and the ACE/LSP parity tests
    # compare their directive contracts.
    @just --set venv_dir "{{ venv_dir }}" --set sase_core_dir "{{ sase_core_dir }}" rust-lsp-install "{{ VENV }}"

# `rust-install-uv-tool` targets the uv-tool venv for `sase` (typically
# ~/.local/share/uv/tools/sase). Use this when you installed sase via
# `uv tool install` and want `sase ...` to work outside this repo's
# `.venv` against a local sase-core checkout.

[group('rust')]
[doc("Install sase_core_rs into the uv-tool venv for sase")]
rust-install-uv-tool:
    @if ! command -v uv > /dev/null 2>&1; then \
        printf "[rust-install-uv-tool] uv not on PATH; install uv to use this target.\n"; \
        exit 1; \
    fi
    @TOOL_VENV="$(uv tool dir)/sase"; \
     if [ ! -x "$TOOL_VENV/bin/python" ]; then \
         printf "[rust-install-uv-tool] no uv-tool venv for sase at %s; run 'uv tool install sase' first.\n" "$TOOL_VENV"; \
         exit 1; \
     fi; \
     if [ -z "${SASE_AGENT:-}" ] && [ -z "${SASE_AGENT_NAME:-}" ] && [ -z "${SASE_MONITOR_ID:-}" ]; then \
         export SASE_RUSTC_PRIORITY="${SASE_RUSTC_PRIORITY:-high}"; \
     fi; \
     just rust-install "$TOOL_VENV"

# `rust-dev-install` builds the local `sase_core_rs` extension and
# `sase-macro-lsp` with the dev-update Cargo profile and target-isolated
# caches, then installs both into a venv. It also writes the core source
# stamp, like `rust-install`.

[group('rust')]
[doc("Build dev-profile Rust artifacts (extension + LSP) into a venv")]
rust-dev-install VENV=venv_dir_abs: _venv
    @if [ ! -d "{{ sase_core_dir }}" ]; then \
        printf "[rust-dev-install] %s not found; skipping (Rust backend is optional).\n" "{{ sase_core_dir }}"; \
        exit 0; \
    fi
    @if ! command -v cargo > /dev/null 2>&1; then \
        printf "[rust-dev-install] cargo not on PATH; install rustup to build the Rust backend.\n"; \
        exit 1; \
    fi
    @if [ ! -x "{{ VENV }}/bin/python" ]; then \
        printf "[rust-dev-install] target venv %s has no bin/python; aborting.\n" "{{ VENV }}"; \
        exit 1; \
    fi
    @if [ "${SASE_ALLOW_STALE_CORE:-}" != "1" ]; then \
        just --set venv_dir "{{ venv_dir }}" --set sase_core_dir "{{ sase_core_dir }}" _refresh-sase-core-checkout; \
    fi
    @status=0; \
    "{{ VENV }}/bin/python" tools/validate_sase_core_rs_version --sase-core-dir "{{ sase_core_dir }}" --pyproject pyproject.toml || status=$?; \
    if [ "$status" -eq 3 ]; then \
        if [ "${SASE_ALLOW_STALE_CORE:-}" = "1" ]; then \
            printf "[rust-dev-install] WARNING: the sase-core checkout at {{ sase_core_dir }} is behind the sase-core-rs pin in pyproject.toml; proceeding because SASE_ALLOW_STALE_CORE=1.\n"; \
        else \
            printf "[rust-dev-install] ERROR: the sase-core checkout is behind the sase-core-rs pin in\npyproject.toml; the extension built from it will not satisfy sase's tests.\nIn a SASE workspace run 'sase repo open sase-core'; otherwise update the checkout\ndirectly. Then rerun `just install-venv` (this checkout's .venv) or `sase update` (your installed `sase`).\nSet SASE_ALLOW_STALE_CORE=1 to proceed anyway (intentional bisects only).\n" >&2; \
            exit 1; \
        fi; \
    elif [ "$status" -ne 0 ]; then \
        printf "[rust-dev-install] Note: the sase-core checkout is ahead of the published sase-core-rs pin in pyproject.toml; dev builds from {{ sase_core_dir }} ignore it. This is normal — the release-branch reconciler ratchets the published pin at release time, so no action is needed here.\n"; \
    fi
    # Capture the source identity after the checkout refresh above and before
    # the build below. It is staged to a pending file and moved into place
    # only after both the extension and the LSP install succeed (final step
    # below), so an edit made during the build still reads as stale.
    @rm -f "{{ VENV }}/.sase-core-rs-source.json.pending"; \
    "{{ VENV }}/bin/python" "{{ justfile_directory() }}/tools/_sase_core_source_identity.py" --sase-core-dir "{{ sase_core_dir }}" > "{{ VENV }}/.sase-core-rs-source.json.pending"
    @"{{ VENV }}/bin/maturin" --version > /dev/null 2>&1 || uv pip install --python "{{ VENV }}/bin/python" maturin
    # Harden cargo crate downloads against transient crates.io flakiness.
    # CI has hit `curl ... [16] Error in the HTTP2 framing layer` while
    # maturin's `cargo metadata` fetches deps; disabling HTTP/2 multiplexing
    # and raising the retry count makes the download resilient. Both are
    # overridable from the environment.
    # The install tool builds to a staging directory and renames the finished
    # extension into place. `maturin develop` deletes and recopies the live
    # file instead, which crashes any process importing it meanwhile.
    @sase_core_abs="$(cd "{{ sase_core_dir }}" && pwd -P)"; \
    py_target_dir="$sase_core_abs/target/uv-tool-py"; \
    profile="${SASE_RUST_DEV_PROFILE:-dev-update}"; \
    marker="$(mktemp)"; \
    trap 'rm -f "$marker"' EXIT; \
    touch "$marker"; \
    VIRTUAL_ENV="{{ VENV }}" \
        PYO3_USE_ABI3_FORWARD_COMPATIBILITY=1 \
        CARGO_TARGET_DIR="$py_target_dir" \
        CARGO_BUILD_BUILD_DIR="$py_target_dir/build" \
        CARGO_INCREMENTAL=0 \
        CARGO_NET_RETRY="${CARGO_NET_RETRY:-10}" \
        CARGO_HTTP_MULTIPLEXING="${CARGO_HTTP_MULTIPLEXING:-false}" \
        "{{ VENV }}/bin/python" "{{ justfile_directory() }}/tools/dev_install_sase_core_rs" --sase-core-dir "$sase_core_abs" --maturin "{{ VENV }}/bin/maturin" --profile "$profile" && \
    "{{ VENV }}/bin/python" "{{ justfile_directory() }}/tools/purge_sase_core_rs_extensions" --exclude-newer-than "$marker" && \
    rm -rf "$py_target_dir/build/$profile/incremental" "$py_target_dir/$profile/incremental"
    @sase_core_abs="$(cd "{{ sase_core_dir }}" && pwd -P)"; \
    lsp_target_dir="$sase_core_abs/target/uv-tool-lsp"; \
    profile="${SASE_RUST_DEV_PROFILE:-dev-update}"; \
    lsp_pkg="sase_macro_lsp"; \
    cd "$sase_core_abs" && \
        CARGO_TARGET_DIR="$lsp_target_dir" \
        CARGO_BUILD_BUILD_DIR="$lsp_target_dir/build" \
        CARGO_INCREMENTAL=0 \
        CARGO_NET_RETRY="${CARGO_NET_RETRY:-10}" \
        CARGO_HTTP_MULTIPLEXING="${CARGO_HTTP_MULTIPLEXING:-false}" \
        cargo build --profile "$profile" -p "$lsp_pkg" && \
    rm -rf "$lsp_target_dir/build/$profile/incremental" "$lsp_target_dir/$profile/incremental"
    @sase_core_abs="$(cd "{{ sase_core_dir }}" && pwd -P)"; \
    profile="${SASE_RUST_DEV_PROFILE:-dev-update}"; \
    lsp_bin="sase-macro-lsp"; \
    dest="{{ VENV }}/bin/$lsp_bin"; \
    src="$sase_core_abs/target/uv-tool-lsp/$profile/$lsp_bin"; \
    tmp="$dest.tmp.$$"; \
    trap 'rm -f "$tmp"' EXIT; \
    cp "$src" "$tmp"; \
    chmod +x "$tmp"; \
    mv -f "$tmp" "$dest"; \
    printf "[rust-dev-install] installed %s\n" "$dest"; \
    pending="{{ VENV }}/.sase-core-rs-source.json.pending"; \
    if [ -s "$pending" ]; then \
        mv -f "$pending" "{{ VENV }}/.sase-core-rs-source.json"; \
    else \
        rm -f "$pending"; \
    fi

# `rust-dev-install-uv-tool` installs the target-isolated Rust dev
# artifacts into the uv-tool venv for `sase` (typically
# ~/.local/share/uv/tools/sase).

[group('rust')]
[doc("Install dev-profile Rust artifacts into the uv-tool venv for sase")]
rust-dev-install-uv-tool:
    @if ! command -v uv > /dev/null 2>&1; then \
        printf "[rust-dev-install-uv-tool] uv not on PATH; install uv to use this target.\n"; \
        exit 1; \
    fi
    @TOOL_VENV="$(uv tool dir)/sase"; \
     if [ ! -x "$TOOL_VENV/bin/python" ]; then \
         printf "[rust-dev-install-uv-tool] no uv-tool venv for sase at %s; run 'uv tool install sase' first.\n" "$TOOL_VENV"; \
         exit 1; \
     fi; \
     if [ -z "${SASE_AGENT:-}" ] && [ -z "${SASE_AGENT_NAME:-}" ] && [ -z "${SASE_MONITOR_ID:-}" ]; then \
         export SASE_RUSTC_PRIORITY="${SASE_RUSTC_PRIORITY:-high}"; \
     fi; \
     just rust-dev-install "$TOOL_VENV"

# `rust-lsp-install` builds the macro LSP server into a venv (defaults
# to the repo `.venv`). The binary is copied into the target venv's bin
# directory so `sase lsp` can prefer the update-managed server over stale
# PATH copies.

[group('rust')]
[doc("Build and install the sase-macro-lsp server into a venv")]
rust-lsp-install VENV=venv_dir_abs: _venv
    @if [ ! -d "{{ sase_core_dir }}" ]; then \
        printf "[rust-lsp-install] %s not found; skipping (macro LSP is optional).\n" "{{ sase_core_dir }}"; \
        exit 0; \
    fi
    @if ! command -v cargo > /dev/null 2>&1; then \
        printf "[rust-lsp-install] cargo not on PATH; install rustup to build the macro LSP server.\n"; \
        exit 1; \
    fi
    @if [ ! -x "{{ VENV }}/bin/python" ]; then \
        printf "[rust-lsp-install] target venv %s has no bin/python; aborting.\n" "{{ VENV }}"; \
        exit 1; \
    fi
    @sase_core_abs="$(cd "{{ sase_core_dir }}" && pwd -P)"; \
    lsp_target_dir="$sase_core_abs/target/uv-tool-lsp"; \
    profile="${SASE_RUST_DEV_PROFILE:-dev-update}"; \
    cache_tool="{{ justfile_directory() }}/tools/sase_core_wheel_cache"; \
    cached_lsp="$("{{ VENV }}/bin/python" "$cache_tool" lookup --kind lsp --profile "$profile" --sase-core-dir "{{ sase_core_dir }}" --python "{{ VENV }}/bin/python" || true)"; \
    if [ -z "$cached_lsp" ]; then \
        cached_lsp="$("{{ VENV }}/bin/python" "$cache_tool" store --kind lsp --profile "$profile" --sase-core-dir "{{ sase_core_dir }}" --python "{{ VENV }}/bin/python" --cargo-target-dir "$lsp_target_dir" || true)"; \
    fi; \
    lsp_pkg="sase_macro_lsp"; \
    if [ -n "$cached_lsp" ]; then \
        src="$cached_lsp"; \
        printf "[rust-lsp-install] Installing cached LSP binary from %s.\n" "$src"; \
    else \
        cd "$sase_core_abs" && \
            CARGO_TARGET_DIR="$lsp_target_dir" \
            CARGO_BUILD_BUILD_DIR="$lsp_target_dir/build" \
            CARGO_INCREMENTAL=0 \
            CARGO_NET_RETRY="${CARGO_NET_RETRY:-10}" \
            CARGO_HTTP_MULTIPLEXING="${CARGO_HTTP_MULTIPLEXING:-false}" \
            cargo build --profile "$profile" -p "$lsp_pkg" && \
        rm -rf "$lsp_target_dir/build/$profile/incremental" "$lsp_target_dir/$profile/incremental"; \
        src="$lsp_target_dir/$profile/sase-macro-lsp"; \
    fi; \
    lsp_bin="$(basename "$src")"; \
    dest="{{ VENV }}/bin/$lsp_bin"; \
    tmp="$dest.tmp.$$"; \
    trap 'rm -f "$tmp"' EXIT; \
    cp "$src" "$tmp"; \
    chmod +x "$tmp"; \
    mv -f "$tmp" "$dest"; \
    printf "[rust-lsp-install] installed %s\n" "$dest"

# `rust-lsp-install-uv-tool` targets the uv-tool venv for `sase`
# (typically ~/.local/share/uv/tools/sase).

[group('rust')]
[doc("Install sase-macro-lsp into the uv-tool venv for sase")]
rust-lsp-install-uv-tool:
    @if ! command -v uv > /dev/null 2>&1; then \
        printf "[rust-lsp-install-uv-tool] uv not on PATH; install uv to use this target.\n"; \
        exit 1; \
    fi
    @TOOL_VENV="$(uv tool dir)/sase"; \
     if [ ! -x "$TOOL_VENV/bin/python" ]; then \
         printf "[rust-lsp-install-uv-tool] no uv-tool venv for sase at %s; run 'uv tool install sase' first.\n" "$TOOL_VENV"; \
         exit 1; \
     fi; \
     if [ -z "${SASE_AGENT:-}" ] && [ -z "${SASE_AGENT_NAME:-}" ] && [ -z "${SASE_MONITOR_ID:-}" ]; then \
         export SASE_RUSTC_PRIORITY="${SASE_RUSTC_PRIORITY:-high}"; \
     fi; \
     just rust-lsp-install "$TOOL_VENV"

# `rust-test` runs `cargo test --workspace` in ../sase-core.

[group('rust')]
[doc("Run cargo test across the sase-core workspace")]
rust-test: _venv
    @if [ ! -d "{{ sase_core_dir }}" ]; then \
        printf "[rust-test] %s not found; skipping.\n" "{{ sase_core_dir }}"; \
        exit 0; \
    fi
    PY_LIBDIR="$({{ venv_bin_abs }}/python -c 'import sysconfig; print(sysconfig.get_config_var("LIBDIR") or "")')"; \
    cd {{ sase_core_dir }} && \
        VIRTUAL_ENV={{ venv_dir_abs }} \
        LD_LIBRARY_PATH="$PY_LIBDIR:${LD_LIBRARY_PATH:-}" \
        PYO3_PYTHON={{ venv_bin_abs }}/python \
        cargo test --workspace

# `rust-fmt` auto-formats Rust sources in ../sase-core.

[group('rust')]
[doc("Format Rust sources in sase-core")]
rust-fmt:
    @if [ ! -d "{{ sase_core_dir }}" ]; then \
        printf "[rust-fmt] %s not found; skipping.\n" "{{ sase_core_dir }}"; \
        exit 0; \
    fi
    cd {{ sase_core_dir }} && cargo fmt --all

# `rust-fmt-check` verifies Rust sources are formatted (CI mode).

[group('rust')]
[doc("Check Rust formatting in sase-core")]
rust-fmt-check:
    @if [ ! -d "{{ sase_core_dir }}" ]; then \
        printf "[rust-fmt-check] %s not found; skipping.\n" "{{ sase_core_dir }}"; \
        exit 0; \
    fi
    cd {{ sase_core_dir }} && cargo fmt --all -- --check

# `rust-clippy` runs clippy with warnings-as-errors in ../sase-core.

[group('rust')]
[doc("Run clippy with warnings-as-errors in sase-core")]
rust-clippy: _venv
    @if [ ! -d "{{ sase_core_dir }}" ]; then \
        printf "[rust-clippy] %s not found; skipping.\n" "{{ sase_core_dir }}"; \
        exit 0; \
    fi
    cd {{ sase_core_dir }} && \
        VIRTUAL_ENV={{ venv_dir_abs }} \
        PYO3_PYTHON={{ venv_bin_abs }}/python \
        cargo clippy --workspace --all-targets -- -D warnings

# `rust-bench` runs the Rust direct-parser benchmark (no Python in the loop).

[group('rust')]
[doc("Run the Rust direct-parser benchmark")]
rust-bench *args:
    @if [ ! -d "{{ sase_core_dir }}" ]; then \
        printf "[rust-bench] %s not found; skipping.\n" "{{ sase_core_dir }}"; \
        exit 0; \
    fi
    cd {{ sase_core_dir }} && cargo run --release --example bench_parse -- {{ args }}

# `rust-check` is the combined Rust check (fmt-check + clippy + tests).
# No-op when the linked repo is absent.

[group('rust')]
[doc("Run Rust fmt-check, clippy, and tests")]
rust-check: rust-fmt-check rust-clippy rust-test

# Run the Python parse_project_bytes benchmark against the Rust facade
# (the only path that ships post-Phase-8). Historical Python/dual-run
# rows have been removed.
bench-core *args: _setup
    {{ venv_bin }}/python tests/perf/bench_core_parse.py {{ args }}

# Benchmark the goal ledger hot path (epic sase-1bu acceptance).
bench-goals *args: _setup
    {{ venv_bin }}/python tools/goal_ledger_bench {{ args }}

# Run the Python query parse/evaluate benchmark. Times parse-only and
# parse+evaluate at 100/1k/10k specs through the optimized facade path
# so Phase 2F has a baseline to compare a future Rust query backend
# against.
bench-query *args: _setup
    {{ venv_bin }}/python tests/perf/bench_core_query.py {{ args }}

# Run the Python agent-artifact scan benchmark. Times the new scan
# facade against the existing direct loaders (find_named_agent,
# list_running_agents, list_all_agents, TUI artifact/workflow
# loaders) so Phase 3 has a baseline to compare a future Rust scan
# backend against.
bench-agent-scan *args: _setup
    {{ venv_bin }}/python tests/perf/bench_agent_scan.py {{ args }}

# Run the Agents-tab load-tiering oracle and archive-scale benchmark.
bench-agent-load-tiering *args: _setup
    {{ venv_bin }}/python tests/perf/bench_agent_load_tiering.py {{ args }}

# Run the Python agent-launch benchmark. Uses fake subprocesses and temp
# ProjectSpec files so launch planning/spawn baselines do not start LLM CLIs.
bench-agent-launch *args: _setup
    {{ venv_bin }}/python tests/perf/bench_agent_launch.py {{ args }}

# Run the synthetic epic-launch benchmark. Uses generated SASE_HOME state,
# local fake launchers, and real bead-work cleanup/registry orchestration.
bench-epic-launch *args: _setup
    {{ venv_bin }}/python tests/perf/bench_epic_launch.py {{ args }}

# Run the fresh-process prompt-search benchmark on disposable synthetic stores.
bench-prompt-search *args: _setup
    {{ venv_bin }}/python tests/perf/bench_prompt_search.py {{ args }}

# Run the Rust-backed agent-launch regression check against the Phase 1 baseline.
launch-perf-check *args: _setup
    @printf "\n---------- Agent launch regression floor (sase-1r.9) ----------\n"
    {{ venv_bin }}/python tests/perf/check_agent_launch_regression.py {{ args }}

# Run the Agents-tab view-hints regression floor against the committed baseline.
view-hints-perf-check *args: _setup
    @printf "\n---------- Agents view-hints regression floor (sase-a5.6) ----------\n"
    {{ venv_bin }}/python tests/perf/check_view_hints_regression.py {{ args }}

# Run the Agents-tab disk-load operation-count regression floor.
agent-disk-load-ops-check *args: _setup
    @printf "\n---------- Agents disk-load operation-count floor (sase-n7.5) ----------\n"
    {{ venv_bin }}/python tests/perf/check_agent_disk_load_ops_regression.py {{ args }}

# Run the Updates > Plugins catalog-scale regression floor (sase-qn.5).
plugin-catalog-scale-check *args: _setup
    @printf "\n---------- Plugins catalog scale regression floor (sase-qn.5) ----------\n"
    {{ venv_bin }}/python tests/perf/check_plugin_catalog_scale_regression.py {{ args }}

# Run a tiny bead benchmark as a CI smoke. This records the Rust-backed
# shell/facade/work-plan path without enforcing workstation-sensitive latency
# thresholds.
bead-perf-smoke *args: _setup
    @printf "\n---------- Bead backend performance smoke (sase-1u) ----------\n"
    mkdir -p sdd/plans/202605/perf_artifacts
    {{ venv_bin }}/python tests/perf/bench_bead.py \
        --runs 1 \
        --issues 50 \
        --dependencies 25 \
        --output sdd/plans/202605/perf_artifacts/bead_perf_smoke.json \
        {{ args }}

# Run the scale-aware bead benchmark over synthetic corpora (sase-1h8.1).
# Slow: generates 1/2/4/8x corpora under /tmp and records binding, CLI,
# mutation, and TUI timings. Record-only by default; append --check-gate
# for the strict all-criteria A1 enforcement (sase-1h8.14).
bead-perf-scale *args: _setup
    @printf "\n---------- Scaled-corpus bead benchmark (sase-1h8.1) ----------\n"
    mkdir -p sdd/plans/202610/perf_artifacts
    {{ venv_bin }}/python tests/perf/bench_bead_scale.py \
        --scale 1 --scale 2 --scale 4 --scale 8 \
        --remote \
        --output sdd/plans/202610/perf_artifacts/bead_perf_scale.json \
        {{ args }}

# Copy a real bead store (read-only) into a scratch directory, optionally
# as prefix-renamed k× copies, for ad-hoc scale benchmarking (sase-1h8.1).
# The destination must not exist yet and must not sit inside a sidecar clone.
bead-scale-copy source dest copies="2" *args: _setup
    @printf "\n---------- Scaled bead-store copy (sase-1h8.1) ----------\n"
    {{ venv_bin }}/python tools/bead_scale_corpus \
        --source {{ source }} \
        --dest {{ dest }} \
        --copies {{ copies }} \
        {{ args }}

# Record-only 4x scaled-corpus run for CI (sase-1h8.1). Trims the op set to
# the binding reads so the job stays within a few minutes; no thresholds.
bead-perf-scale-record *args: _setup
    @printf "\n---------- Scaled-corpus record-only 4x (sase-1h8.1) ----------\n"
    mkdir -p sdd/plans/202605/perf_artifacts
    {{ venv_bin }}/python tests/perf/bench_bead_scale.py \
        --scale 4 \
        --runs 2 \
        --only show_detail_open,show_detail_closed,ready,blocked,list_default,list_closed_20,stats,search \
        --output sdd/plans/202605/perf_artifacts/bead_perf_scale4.json \
        {{ args }}

# A1 history-independence gate over generated corpora (sase-1h8.14). Runs
# 1x+4x with the gate op set. Blocking: nothing — every A1 criterion runs
# as a recorded known miss (sase-1io.7.6.1; ratio:ready owned by sase-1j5),
# because shared-runner wall clocks are contention-sensitive and the
# misses below are real scaling gaps with follow-ups, not noise (see
# docs/contribute/perf-runbook.md "Bead history-independence gate"). Tolerance 0.5 is
# the runner-noise calibration; the strict all-criteria <10% check lives in
# `just bead-perf-scale --check-gate` locally. --gate-allow names known
# misses (each is owned by a follow-up task listed in
# docs/contribute/perf-runbook.md: sase-1j5, sase-1iu, sase-1iv, sase-1iw, sase-1ix);
# they are measured and reported, never skipped. Drop ids off this list as
# follow-ups land.
bead-perf-scale-gate *args: _setup
    @printf "\n---------- Bead history-independence gate (sase-1h8.14) ----------\n"
    mkdir -p sdd/plans/202605/perf_artifacts
    {{ venv_bin }}/python tests/perf/bench_bead_scale.py \
        --scale 1 --scale 4 \
        --runs 3 \
        --only show_detail_open,ready,list_active_page,note_append,update,tui_cached \
        --check-gate \
        --gate-tolerance 0.5 \
        --gate-allow ratio:ready,ratio:list,ratio:detail,ratio:note,ratio:update,abs:point-read,abs:active-list,abs:tui-nochange \
        --output sdd/plans/202605/perf_artifacts/bead_perf_gate4.json \
        {{ args }}

# Run the Python status state machine benchmark. Times the pure
# line-based helpers (read_status_from_lines, apply_status_update,
# is_valid_transition, remove_workspace_suffix) and the
# transition_changespec_status orchestrator so Phase 4A can decide
# whether the status state machine is worth porting to Rust.
bench-status-state-machine *args: _setup
    {{ venv_bin }}/python tests/perf/bench_status_state_machine.py {{ args }}

# Plugins catalog scale bench (sase-qn.1 / sase-qn.5). Records p50/p95/max
# at 10/250/1000/2000 entries and enforces filter/j p95 plus the
# fetch/enrich operation-count curves (O(installed) eager fetches,
# sub-quadratic scan work, no silent 1000-result truncation).
bench-plugin-catalog-scale *args: _setup
    @printf "\n---------- Plugins catalog scale (sase-qn.5) ----------\n"
    {{ venv_bin }}/pytest -s -m slow \
        tests/perf/bench_plugin_catalog_scale.py \
        tests/ace/tui/bench_plugins_catalog_scale.py \
        {{ args }}

# Run the Git query-op parsers benchmark. Times parse_git_name_status_z
# on synthetic NUL streams (small/medium/large), the smaller normalizers
# (branch name, workspace name, conflicted files, local changes), and
# real `git diff --name-status -z` invocations so Phase 5A can compare
# parse cost to subprocess fork+exec cost.
bench-git-query-ops *args: _setup
    {{ venv_bin }}/python tests/perf/bench_git_query_ops.py {{ args }}

# Run the pager benchmark (sase-1es.1). Each case runs in a fresh
# subprocess with a per-case timeout; see tests/perf/README.md ("Pager").
bench-pager *args: _setup
    {{ venv_bin }}/python tests/perf/bench_pager.py {{ args }}

# Phase 7E regression floor (sase-1e.5). Runs the stable subset of
# Phase 7B core-operation benchmarks against the recorded ceiling and
# fails on regression. The JSON report lands at
# `sdd/plans/202604/perf_artifacts/rust_backend_phase7_floor_check.json`
# so CI can upload it on failure.
phase7-perf-check *args: _setup
    @printf "\n---------- Phase 7E regression floor (sase-1e.5) ----------\n"
    {{ venv_bin }}/python tests/perf/phase7_check_regression.py {{ args }}
