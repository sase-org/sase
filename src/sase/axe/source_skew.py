"""Survive a ``sase dev update`` that swaps editable source under a live runner.

An agent runner can stay alive for hours while ``~/.local/bin/sase`` resolves to
an editable install whose ``.pth`` points at a working checkout. When that
checkout fast-forwards mid-run, every module already in ``sys.modules`` stays at
the old revision while every *deferred* import reads the new source, so a lazy
``from sase.x import y`` can fail against a stale cached module.

Two halves live here:

*Prevention* -- :func:`preload_post_gate_modules` imports the post-gate surface
once, while the agent CLI is still booting, so the later path has nothing left
to import lazily. It also snapshots the workspace, VCS, and LLM plugin set so
a mid-run install swap cannot hide those entry points from this process.

*Honesty* -- :func:`snapshot_source_revision` records the revision the process
booted against and :func:`code_swap_explanation` labels an import failure that
followed a swap as exactly that, instead of blaming the SDD store.

Preloading cannot cover everything: plugin distributions are separate editable
checkouts that ``sase dev update`` swaps too. That is why the classifier exists.
"""

from __future__ import annotations

import importlib
import logging
import os
import pkgutil
import time
from pathlib import Path

from sase.axe.runner_failure_facts import is_argument_error
from sase.plugins.entry_point_snapshot import record_entry_point_snapshot

logger = logging.getLogger(__name__)

DISABLE_IMPORT_PRELOAD_ENV = "SASE_DISABLE_IMPORT_PRELOAD"

# Packages walked in full. Walking beats an allowlist here: there is no list to
# keep in sync, and the deferred SDD/bead imports that the accepted-plan and
# commit paths reach are covered by construction. ``sase.finalizers`` is the
# host completion surface a turn ends through, so a swap during the turn
# cannot tear a finalizer's deferred import.
_HOST_COMPLETION_PACKAGES = ("sase.finalizers",)
# Every way a turn can end in a handoff. The host adopts a staged handoff after
# the finalizers settle, which is hours after boot, so everything that starts a
# monitor, gate, plan, question, or successor must already be loaded then.
_HANDOFF_PACKAGES = (
    "sase.memory",
    "sase.procs",
    "sase.monitor",
    "sase.turns",
    "sase.continuation_capture",
    "sase.gate_turn",
    "sase.plan_gate_turn",
    "sase.question_gate_turn",
)
_PRELOAD_PACKAGES = (
    "sase.sdd",
    "sase.bead",
    *_HOST_COMPLETION_PACKAGES,
    *_HANDOFF_PACKAGES,
)

# ``(package, name prefix)`` pairs for a module family inside a package that is
# too broad to walk in full.
_PRELOAD_MODULE_PREFIXES = (
    ("sase.axe", "run_agent"),
    ("sase.axe", "_run_agent"),
)

# Entry files of detached supervisors. Both install process-wide signal
# handlers when imported, so a runner must never load them.
_NEVER_PRELOAD_MODULES = frozenset(
    {
        "sase.monitor.supervisor_bootstrap",
        "sase.procs.supervisor_bootstrap",
    }
)

# Modules outside those packages that post-gate paths import lazily.
# ``sase_core_rs`` is the native binding: once imported, a swap that deletes or
# is still copying the extension cannot take it away from this process, so a
# finalizer never meets a missing binding mid-swap.
_NATIVE_BINDING_MODULES = ("sase_core_rs",)
_PRELOAD_MODULES = (
    *_NATIVE_BINDING_MODULES,
    "sase._plan_gate_command",
    "sase._plan_gate_envelope",
    "sase._plan_gate_metadata",
    "sase.agent._agent_session_promotion",
    "sase.agent._staged_handoff_approval",
    "sase.agent._staged_handoff_inactive",
    "sase.agent.escalation_adopt",
    "sase.agent.hijack.runner_boundaries",
    "sase.agent.hijack.spawn_guard",
    "sase.agents_sync.prompt_archive",
    "sase.history.chat_links",
    "sase.llm_provider._plan_utils",
    "sase.main.plan_approve_handler",
    "sase.notifications.senders",
    "sase.plan_gate",
    "sase.plan_gate_decisions",
    "sase.plan_gate_stamp",
    "sase.tool.join_worker",
    "sase.vcs_provider.plugins._git_commit_dispatch",
    "sase.wait_spec",
)

# Plugin entry-point groups whose distributions are loaded lazily on first use.
_PRELOAD_ENTRY_POINT_GROUPS = ("sase_workspace", "sase_vcs", "sase_llm")
# Monitor supervisors settle host completion; they need the VCS plugins that
# commit finalizers resolve, without importing the workspace and LLM groups.
_HOST_COMPLETION_ENTRY_POINT_GROUPS = ("sase_vcs",)

_startup_revision: str | None = None
_startup_revision_taken = False


def _source_checkout() -> Path | None:
    """Return the git checkout ``sase`` was imported from, if it is one."""
    import sase

    source_file = getattr(sase, "__file__", None)
    if not source_file:
        return None
    try:
        root = Path(source_file).resolve().parents[2]
    except IndexError:
        return None
    return root if (root / ".git").exists() else None


def _revision_at(checkout: Path) -> str | None:
    """Return *checkout*'s current HEAD SHA, or ``None`` when unavailable."""
    from sase.version._git import probe_git_metadata_at_ref

    try:
        result = probe_git_metadata_at_ref(checkout, "HEAD")
    except Exception:
        return None
    return result.metadata.commit if result.metadata is not None else None


def snapshot_source_revision() -> str | None:
    """Record the source revision this process booted against, once.

    Returns the snapshotted revision, or ``None`` when ``sase`` was not imported
    from a git checkout. Repeat calls return the first snapshot so a later swap
    can never overwrite the boot-time value.
    """
    global _startup_revision, _startup_revision_taken  # noqa: PLW0603

    if _startup_revision_taken:
        return _startup_revision
    checkout = _source_checkout()
    _startup_revision = None if checkout is None else _revision_at(checkout)
    _startup_revision_taken = True
    return _startup_revision


def _source_revision_changed() -> tuple[str, str] | None:
    """Return ``(startup_revision, current_revision)`` when the source moved."""
    startup = snapshot_source_revision()
    if startup is None:
        return None
    checkout = _source_checkout()
    if checkout is None:
        return None
    current = _revision_at(checkout)
    if current is None or current == startup:
        return None
    return startup, current


def _describe_source_swap(checkout: Path | None, startup: str, current: str) -> str:
    """Render a human description of a mid-run editable source swap."""
    where = f" at {checkout}" if checkout is not None else ""
    return (
        f"the sase source checkout{where} moved from {startup} to {current} "
        "while this runner was live (`sase dev update`), so a deferred import "
        "resolved new source against modules cached from the old revision"
    )


def _has_import_error_cause(exc: BaseException) -> bool:
    """Whether *exc* or anything it chains from is an import/attribute error."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, (ImportError, AttributeError)):
            return True
        current = current.__cause__ or current.__context__
    return False


def code_swap_explanation(exc: BaseException) -> str | None:
    """Describe *exc* as a mid-run code swap, or ``None`` when it is not one.

    The failure must indicate an import or call mismatch and the source must have moved
    since this process started. Either one alone is ordinary breakage.
    """
    arguments_changed = is_argument_error(exc)
    if not arguments_changed and not _has_import_error_cause(exc):
        return None
    revisions = _source_revision_changed()
    if revisions is None:
        return None
    startup, current = revisions
    explanation = _describe_source_swap(_source_checkout(), startup, current)
    if arguments_changed:
        return (
            f"{explanation}. The update likely changed the arguments a function accepts"
        )
    return explanation


def _import_best_effort(module_name: str) -> bool:
    """Import *module_name*, swallowing any failure. Returns success."""
    try:
        importlib.import_module(module_name)
    except Exception as exc:  # noqa: BLE001 - one bad module must not fail a run
        logger.debug("Import preload skipped %s: %s", module_name, exc)
        return False
    return True


def _walk_package(package_name: str) -> list[str]:
    """Return every importable module name under *package_name*."""
    if not _import_best_effort(package_name):
        return []
    package = importlib.import_module(package_name)
    package_path = getattr(package, "__path__", None)
    if package_path is None:
        return [package_name]
    names = [package_name]
    try:
        for module in pkgutil.walk_packages(
            package_path,
            prefix=f"{package_name}.",
            onerror=lambda _: None,
        ):
            names.append(module.name)
    except Exception as exc:  # noqa: BLE001 - discovery is best-effort too
        logger.debug("Import preload could not walk %s: %s", package_name, exc)
    return names


def _modules_with_prefix(package_name: str, prefix: str) -> list[str]:
    """Return the direct children of *package_name* whose name has *prefix*."""
    if not _import_best_effort(package_name):
        return []
    package_path = getattr(importlib.import_module(package_name), "__path__", None)
    if package_path is None:
        return []
    try:
        return [
            f"{package_name}.{module.name}"
            for module in pkgutil.iter_modules(package_path)
            if module.name.startswith(prefix)
        ]
    except Exception as exc:  # noqa: BLE001 - discovery is best-effort too
        logger.debug("Import preload could not list %s: %s", package_name, exc)
        return []


def _preload_entry_point_groups(groups: tuple[str, ...]) -> int:
    """Snapshot and import every plugin distribution in *groups*."""
    loaded = 0
    for group in groups:
        try:
            loaded += record_entry_point_snapshot(group)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Import preload could not list group %s: %s", group, exc)
    return loaded


def preload_post_gate_modules() -> int:
    """Import the post-gate surface up front so no later import is deferred.

    Covers the accepted-plan and commit paths, the finalizers, and everything
    that adopts, holds, or cleans up a staged handoff once they have settled.

    Best-effort per module: a broken import is logged at debug level and never
    raised. Set ``SASE_DISABLE_IMPORT_PRELOAD=1`` to skip the preload entirely,
    including plugin snapshots. Returns the number of modules successfully
    imported.
    """
    return _preload(
        _PRELOAD_PACKAGES,
        _PRELOAD_MODULES,
        module_prefixes=_PRELOAD_MODULE_PREFIXES,
        entry_point_groups=_PRELOAD_ENTRY_POINT_GROUPS,
    )


def preload_host_completion_modules() -> int:
    """Import the host completion finalizers and the native binding up front.

    For a long-lived process that settles a turn through host completion
    after work that may span a code swap (a monitor supervisor). It is much
    narrower than :func:`preload_post_gate_modules`: it imports the finalizers
    and native binding, and snapshots the ``sase_vcs`` plugin set so commit
    finalizers can still resolve a VCS provider. The same kill switch applies.
    Returns the number of modules successfully imported.
    """
    return _preload(
        _HOST_COMPLETION_PACKAGES,
        _NATIVE_BINDING_MODULES,
        entry_point_groups=_HOST_COMPLETION_ENTRY_POINT_GROUPS,
    )


def _preload(
    packages: tuple[str, ...],
    modules: tuple[str, ...],
    *,
    module_prefixes: tuple[tuple[str, str], ...] = (),
    entry_point_groups: tuple[str, ...] = (),
) -> int:
    if os.environ.get(DISABLE_IMPORT_PRELOAD_ENV) == "1":
        logger.debug("Import preload disabled by %s", DISABLE_IMPORT_PRELOAD_ENV)
        return 0

    started = time.monotonic()
    names: list[str] = []
    for package_name in packages:
        names.extend(_walk_package(package_name))
    for package_name, prefix in module_prefixes:
        names.extend(_modules_with_prefix(package_name, prefix))
    names.extend(modules)
    names = [name for name in names if name not in _NEVER_PRELOAD_MODULES]

    loaded = sum(1 for name in names if _import_best_effort(name))
    if entry_point_groups:
        loaded += _preload_entry_point_groups(entry_point_groups)

    elapsed_ms = (time.monotonic() - started) * 1000
    logger.debug(
        "Import preload imported %d/%d modules in %.0fms",
        loaded,
        len(names),
        elapsed_ms,
    )
    return loaded
