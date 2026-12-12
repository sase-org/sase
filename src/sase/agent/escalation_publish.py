"""Exactly-once withheld-boundary publisher for failed escalation incidents."""

from __future__ import annotations

from sase.agent import _escalation_publish_fallback as _fallback
from sase.agent import _escalation_publish_orchestrator as _orchestrator
from sase.agent import _escalation_publish_types as _types

PublishedBoundary = _types.PublishedBoundary
publish_withheld_boundary = _orchestrator.publish_withheld_boundary
read_escalation_fallback = _fallback.read_escalation_fallback

__all__ = [
    "PublishedBoundary",
    "publish_withheld_boundary",
    "read_escalation_fallback",
]
