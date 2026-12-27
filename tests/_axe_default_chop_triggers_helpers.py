"""Shared chop lookup and preflight helpers for the shipped chop default tests."""

from __future__ import annotations

from datetime import datetime

from sase.axe.chop_policy import (
    ChopPreflight,
    evaluate_chop_preflight,
    record_chop_checkpoint_event,
)
from sase.axe.config import ChopConfig, load_axe_config

# Every chop in the hooks lane that shares the Patch (ProjectSpec) fs trigger.
PATCH_GLOB_CHOPS = (
    "hook_checks",
    "mentor_checks",
    "workflow_checks",
    "comment_zombie_checks",
    "suffix_transforms",
    "orphan_cleanup",
)


def default_chop(lane: str, name: str) -> ChopConfig:
    """Return the real shipped ``ChopConfig`` for one ``default_config.yml`` chop."""
    cfg = load_axe_config()
    for chop in cfg.lumberjacks[lane].chops:
        if chop.name == name:
            return chop
    raise AssertionError(f"{name!r} not found in the shipped {lane!r} lane")


def tick(lane: str, chop: ChopConfig, *, now: datetime) -> ChopPreflight:
    return evaluate_chop_preflight(
        lumberjack_name=lane, chop=chop, context_file=None, scheduled=True, now=now
    )


def fire_and_record(lane: str, chop: ChopConfig, *, now: datetime) -> ChopPreflight:
    """Bootstrap a chop's fs checkpoint: the first-ever observation always fires."""
    preflight = tick(lane, chop, now=now)
    assert preflight.outcome == "fire", preflight.reason
    record_chop_checkpoint_event(lane, chop.name, preflight, "observed", now=now)
    return preflight
