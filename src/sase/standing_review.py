"""The plugin hook behind ``runs.review: each``: a person reviews every run.

SASE decides when a standing task needs a run. With ``review: each`` it launches
no agents itself. It asks the installed review plugin for a task that a person
reviews, and that plugin starts the work and owns the run's bead.
"""

from __future__ import annotations

import importlib.metadata
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import pluggy

from sase.main.plugin_discovery import is_plugin_disabled

STANDING_REVIEW_ENTRY_POINT_GROUP = "sase_standing_review"

_hookspec = pluggy.HookspecMarker(STANDING_REVIEW_ENTRY_POINT_GROUP)
hookimpl = pluggy.HookimplMarker(STANDING_REVIEW_ENTRY_POINT_GROUP)


class StandingReviewError(Exception):
    """No reviewed task could be made or found, so nothing may start."""


@dataclass(frozen=True)
class _ReviewTask:
    """The task in which a person reviews the run."""

    task: str
    """Where the person finds it, in the plugin's own words."""

    created: bool
    """False for a task that existed already, also one still in review."""


class _StandingReviewHookSpec:
    """Hook specification for review plugins."""

    @_hookspec(firstresult=True)
    def standing_review_run(
        self,
        # Hook argument names are a cross-repo compatibility boundary.
        standing_id: str,
        title: str,
        evidence: str,
        recipe: str,
    ) -> Mapping[str, Any] | None:
        """Make the reviewed task for one run, or find the unfinished one.

        Return ``{"task": <where it is>, "created": <bool>}``. A task counts as
        unfinished until the person is done with its review. The run's bead has
        to name *standing_id* in ``works_on`` with ``close: never``. *recipe* is
        the agent's prompt, and *evidence* is data from the job's check. Raise
        an exception that says what is wrong if neither is possible.
        """
        ...


def review_plugins() -> pluggy.PluginManager:
    """Return the installed review plugins, or raise if there is none to ask."""
    group = STANDING_REVIEW_ENTRY_POINT_GROUP
    manager = pluggy.PluginManager(group)
    manager.add_hookspecs(_StandingReviewHookSpec)
    if not is_plugin_disabled(group.removeprefix("sase_")):
        for entry in sorted(
            importlib.metadata.entry_points(group=group), key=lambda entry: entry.name
        ):
            try:
                loaded = entry.load()
                plugin = loaded() if isinstance(loaded, type) else loaded
                manager.register(plugin, name=entry.name)
            except Exception as exc:
                raise StandingReviewError(
                    f"the review plugin {entry.name} could not be loaded: {exc}"
                ) from exc
    if not manager.hook.standing_review_run.get_hookimpls():
        raise StandingReviewError(
            "runs.review is each, and no plugin here can review a run"
        )
    return manager


def request_review(
    plugins: pluggy.PluginManager,
    *,
    standing_id: str,
    title: str,
    evidence: str,
    recipe: str,
) -> _ReviewTask:
    """Return the task that a plugin made or found for one run."""
    try:
        answer = plugins.hook.standing_review_run(
            standing_id=standing_id, title=title, evidence=evidence, recipe=recipe
        )
    except Exception as exc:
        raise StandingReviewError(f"no review task could be made: {exc}") from exc
    if answer is None:
        raise StandingReviewError(f"no review plugin took the run on {standing_id}")
    task = answer.get("task") if isinstance(answer, Mapping) else None
    created = answer.get("created") if isinstance(answer, Mapping) else None
    if not isinstance(task, str) or not task or not isinstance(created, bool):
        raise StandingReviewError("the review plugin did not say which task it made")
    return _ReviewTask(task, created)


__all__ = [
    "STANDING_REVIEW_ENTRY_POINT_GROUP",
    "StandingReviewError",
    "hookimpl",
    "request_review",
    "review_plugins",
]
