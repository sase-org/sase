"""Plan builders shared by the plan model validation tests."""

from __future__ import annotations

from tests.plan_validation_helpers import VALID_EPIC_PLAN, VALID_TALE_PLAN


def tale_with_model(model: str) -> str:
    return VALID_TALE_PLAN.replace("size: small\n", f"size: medium\nmodel: {model}\n")


def epic_with_land_model(model: str) -> str:
    return VALID_EPIC_PLAN.replace(
        "title: Approved implementation\n",
        f"title: Approved implementation\nmodel: {model}\n",
    )
