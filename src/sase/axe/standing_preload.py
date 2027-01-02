"""Load everything a standing task needs before the jobs of a tick run in threads.

The standing modules load on first use, to stay out of the TUI's startup. Their
imports form a cycle, so two threads that load them at the same time deadlock,
and Python ends one of the imports with an error. One thread must do it first.
"""

from __future__ import annotations

from .source_skew import import_best_effort

#: What the threads of a tick import, and then every ``sase`` module that a
#: ``standing_*`` module imports inside a function. A test compares the latter.
STANDING_PRELOAD_MODULES = (
    "sase.axe.standing_backfill",
    "sase.axe.standing_launch",
    "sase.axe.standing_settle",
    "sase.axe.standing_observe",
    "sase.axe.standing_refusal",
    "sase.agent._user_kill_intent",
    "sase.agent._user_kill_types",
    "sase.agent.bead_stop.commits",
    "sase.agent.bead_stop.discovery",
    "sase.agent.bead_stop.launches",
    "sase.agent.bead_stop.report",
    "sase.agent.bead_stop.scope",
    "sase.agent.bead_stop.turn_facts",
    "sase.agent.cut_off",
    "sase.agent.ending_error",
    "sase.agent.ending_marker",
    "sase.assigned_bead",
    "sase.axe._chop_batch_recovery_shared",
    "sase.axe.chop_batch_recovery",
    "sase.axe.chop_batch_store",
    "sase.axe.chop_policy_snapshots",
    "sase.axe.chop_runner",
    "sase.axe.chop_runner_context",
    "sase.axe.standing_agents",
    "sase.axe.standing_causes",
    "sase.axe.standing_endings",
    "sase.bead._store_contention",
    "sase.bead._sync_git_write",
    "sase.bead.background_store",
    "sase.bead.changes.followers",
    "sase.bead.changes.origin",
    "sase.bead.changes.session",
    "sase.bead.contribution_draft",
    "sase.bead.cross_project",
    "sase.bead.followers",
    "sase.bead.model",
    "sase.bead.runs",
    "sase.bead.store_locator",
    "sase.bead.sync",
    "sase.core.bead_mutation_facade",
    "sase.core.bead_read_facade",
    "sase.plan_chain",
    "sase.reboot.claims",
)


def preload_standing_modules() -> None:
    """Import the modules one after the other. One that fails is skipped."""
    for name in STANDING_PRELOAD_MODULES:
        import_best_effort(name)


__all__ = ["STANDING_PRELOAD_MODULES", "preload_standing_modules"]
