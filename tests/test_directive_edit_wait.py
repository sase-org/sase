"""Wait, queue, and auto-mode tests for prompt directive edits.

Split from ``tests.test_directive_edit``; the original module re-exports
these tests so its import path keeps working.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from sase.macro.directive_edit import (
    PromptWaitDirective,
    set_prompt_auto_mode,
    set_prompt_queue,
    set_prompt_queue_capacity,
    set_prompt_wait,
    set_prompt_wait_and_queue,
)
from sase.macro.directives import DirectiveError, extract_prompt_directives
from sase.macro.queue_directive import QueueCapacityMultiplier

__all__ = [
    "test_set_prompt_auto_mode_canonical_forms",
    "test_set_prompt_auto_mode_replaces_manual_spellings",
    "test_set_prompt_queue_preserves_existing_wait",
    "test_set_prompt_queue_preserves_existing_weight",
    "test_set_prompt_queue_preserves_zero_weight",
    "test_set_prompt_queue_preserves_zero_weight_combined",
    "test_set_prompt_wait_and_queue_clear_preserves_weight_only_queue",
    "test_set_prompt_wait_and_queue_preserves_existing_weight",
    "test_set_prompt_wait_and_queue_preserves_existing_zero_weight",
    "test_set_prompt_wait_and_queue_preserves_zero_weight_only_queue",
    "test_set_prompt_wait_and_queue_splits_fields",
    "test_set_prompt_wait_clears_wait_directives",
    "test_set_prompt_wait_formats_and_round_trips_bead_only_conditions",
    "test_set_prompt_wait_formats_and_round_trips_hood_only_conditions",
    "test_set_prompt_wait_formats_mixed_conditions_and_ignores_queue_fields",
    "test_set_prompt_wait_ignores_queue_priority",
    "test_set_prompt_wait_ignores_runner_threshold",
    "test_set_prompt_wait_preserves_existing_queue",
    "test_set_prompt_wait_replaces_alias_and_time_forms",
    "test_set_prompt_wait_replaces_inline_wait_and_time_forms",
    "test_set_prompt_wait_round_trips_tribe_reference",
]


def test_set_prompt_auto_mode_canonical_forms() -> None:
    assert set_prompt_auto_mode("%a:tale\nDo work", "plan") == "%auto\nDo work"
    assert set_prompt_auto_mode("%auto\nDo work", "epic") == "%auto:epic\nDo work"
    assert set_prompt_auto_mode("%auto:epic\nDo work", None) == "Do work"


def test_set_prompt_auto_mode_replaces_manual_spellings() -> None:
    """Rewriting over %auto:manual/%auto:off replaces rather than duplicates."""
    assert (
        set_prompt_auto_mode("%auto:manual\nDo work", "tale") == "%auto:tale\nDo work"
    )
    assert set_prompt_auto_mode("%auto:off\nDo work", "plan") == "%auto\nDo work"
    assert set_prompt_auto_mode("%a:off\nDo work", None) == "Do work"


def test_set_prompt_wait_replaces_alias_and_time_forms() -> None:
    prompt = "%w:old\n#t:5m\n%time:1h\nDo work"
    rewritten = set_prompt_wait(
        prompt,
        PromptWaitDirective(agents=("dep",), time_token="10m"),
    )
    assert rewritten == "%wait(dep, time=10m)\nDo work"
    with patch("sase.agent.names.is_agent_name_template", return_value=False):
        _, directives = extract_prompt_directives(rewritten)
    assert directives.wait == ["dep"]
    assert directives.wait_duration == 600.0


def test_set_prompt_wait_replaces_inline_wait_and_time_forms() -> None:
    prompt = "%w:old #t:5m %time:1430 Do work"
    rewritten = set_prompt_wait(
        prompt,
        PromptWaitDirective(agents=("dep",), time_token="10m"),
    )

    assert rewritten == "%wait(dep, time=10m)\nDo work"


def test_set_prompt_wait_clears_wait_directives() -> None:
    assert set_prompt_wait("%wait(dep, time=5m)\nDo work", None) == "Do work"


def test_set_prompt_wait_ignores_runner_threshold() -> None:
    rewritten = set_prompt_wait(
        "Do work",
        PromptWaitDirective(agents=("dep",), time_token="5m", capacity=1),
    )

    assert rewritten == "%wait(dep, time=5m)\nDo work"


def test_set_prompt_wait_ignores_queue_priority() -> None:
    rewritten = set_prompt_wait(
        "Do work",
        PromptWaitDirective(agents=("dep",), capacity=1, priority=20),
    )

    assert rewritten == "%wait(dep)\nDo work"
    _, directives = extract_prompt_directives(rewritten)
    assert directives.wait == ["dep"]
    assert directives.wait_runners is None
    assert directives.wait_priority is None


def test_set_prompt_wait_formats_and_round_trips_bead_only_conditions() -> None:
    rewritten = set_prompt_wait(
        "Do work",
        PromptWaitDirective(beads=("sase-87.1", "sase-87.2")),
    )

    assert rewritten == ("%wait(bead=sase-87.1)\n%wait(bead=sase-87.2)\nDo work")
    _, directives = extract_prompt_directives(rewritten)
    assert directives.wait == []
    assert directives.wait_beads == ["sase-87.1", "sase-87.2"]


def test_set_prompt_wait_formats_and_round_trips_hood_only_conditions() -> None:
    rewritten = set_prompt_wait(
        "Do work",
        PromptWaitDirective(hoods=("sase-11l", "ship")),
    )

    assert rewritten == ("%wait(hood=sase-11l)\n%wait(hood=ship)\nDo work")
    _, directives = extract_prompt_directives(rewritten)
    assert directives.wait == []
    assert directives.wait_hoods == ["sase-11l", "ship"]


def test_set_prompt_wait_formats_mixed_conditions_and_ignores_queue_fields() -> None:
    rewritten = set_prompt_wait(
        "%w(bead=old)\nDo work",
        PromptWaitDirective(
            agents=("dep",),
            time_token="5m",
            capacity=1,
            beads=("sase-87.1", "sase-87.2"),
            hoods=("sase-11l",),
        ),
    )

    assert rewritten == (
        "%wait(dep, time=5m)\n"
        "%wait(bead=sase-87.1)\n"
        "%wait(bead=sase-87.2)\n"
        "%wait(hood=sase-11l)\n"
        "Do work"
    )
    _, directives = extract_prompt_directives(rewritten)
    assert directives.wait == ["dep"]
    assert directives.wait_beads == ["sase-87.1", "sase-87.2"]
    assert directives.wait_hoods == ["sase-11l"]
    assert directives.wait_duration == 300.0
    assert directives.wait_runners is None


def test_set_prompt_wait_round_trips_tribe_reference() -> None:
    rewritten = set_prompt_wait(
        "%w:old\nDo work",
        PromptWaitDirective(agents=("@epic", "builder")),
    )

    assert rewritten == "%wait(@epic, builder)\nDo work"
    _, directives = extract_prompt_directives(rewritten)
    assert directives.wait == ["@epic", "builder"]


def test_set_prompt_wait_and_queue_splits_fields() -> None:
    rewritten = set_prompt_wait_and_queue(
        "%w(old, runners=9, priority=3)\nDo work",
        PromptWaitDirective(
            agents=("dep",),
            time_token="5m",
            capacity=1,
            priority=20,
        ),
    )
    _, directives = extract_prompt_directives(rewritten)

    assert rewritten == "%wait(dep, time=5m)\n%queue(capacity=1, priority=20)\nDo work"
    assert directives.wait == ["dep"]
    assert directives.wait_duration == 300.0
    assert directives.wait_runners == 1
    assert directives.wait_priority == 20


def test_set_prompt_wait_preserves_existing_queue() -> None:
    rewritten = set_prompt_wait(
        "%queue(capacity=2, priority=3)\n%wait:old\nDo work",
        PromptWaitDirective(agents=("dep",)),
    )

    assert rewritten == "%wait(dep)\n%queue(capacity=2, priority=3)\nDo work"


@pytest.mark.parametrize("existing", ["%q:7", "%q(1.5x)"])
def test_multiplier_replaces_the_budget_and_keeps_other_fields(existing: str) -> None:
    rewritten = set_prompt_queue_capacity(
        f"{existing} %q(p=20, w=9)\nDo work", QueueCapacityMultiplier(0.6)
    )
    assert rewritten == "%queue(capacity=0.6x, priority=20, weight=9)\nDo work"


@pytest.mark.parametrize("existing", ["", "%q:7\n", "%queue(capacity=1.5x)\n"])
def test_set_prompt_queue_capacity_replaces_only_live_budget(existing: str) -> None:
    body = (
        "Do work\n```\n%q:9\n```\n%macros_enabled:false\n%q(p=5)\n%macros_enabled:true"
    )
    assert (
        set_prompt_queue_capacity(existing + body, 3) == f"%queue(capacity=3)\n{body}"
    )


@pytest.mark.parametrize(
    ("authored", "expected"),
    [
        ("%q:4 %q(p=20, w=1.25)", "capacity=1, priority=20, weight=1.25"),
        ("%q(p=0, w=0)", "capacity=1, priority=0, weight=0"),
        ("%q(p=0)", "capacity=3, priority=0"),
    ],
)
def test_set_prompt_queue_capacity_respects_authored_fields(
    authored: str, expected: str
) -> None:
    rewritten = set_prompt_queue_capacity(f"{authored}\nDo work", 1, inherited_weight=3)
    assert rewritten == f"%queue({expected})\nDo work"


@pytest.mark.parametrize(
    "invalid", ["%q(p=1) %queue(priority=2)", "%q(w=-1)", "%q:0", "%q(w=4294967296)"]
)
def test_set_prompt_queue_capacity_rejects_invalid_queue(invalid: str) -> None:
    with pytest.raises(DirectiveError):
        set_prompt_queue_capacity(invalid, 1)


def test_set_prompt_queue_preserves_existing_wait() -> None:
    rewritten = set_prompt_queue(
        "%wait(dep, time=5m)\n%q:2\nDo work",
        capacity=3,
        priority=1,
    )
    _, directives = extract_prompt_directives(rewritten)

    assert rewritten == "%queue(capacity=3, priority=1)\n%wait(dep, time=5m)\nDo work"
    assert directives.wait == ["dep"]
    assert directives.wait_runners == 3
    assert directives.wait_priority == 1


def test_set_prompt_wait_and_queue_preserves_existing_weight() -> None:
    rewritten = set_prompt_wait_and_queue(
        "%queue(weight=0.25)\n%wait:old\nDo work",
        PromptWaitDirective(agents=("dep",), priority=20),
    )
    _, directives = extract_prompt_directives(rewritten)

    assert rewritten == "%wait(dep)\n%queue(priority=20, weight=0.25)\nDo work"
    assert directives.wait == ["dep"]
    assert directives.wait_priority == 20
    assert directives.queue_weight == 0.25
    assert directives.queue_weight_explicit is True


def test_set_prompt_wait_and_queue_clear_preserves_weight_only_queue() -> None:
    rewritten = set_prompt_wait_and_queue("%q(w=2)\n%wait:old\nDo work", None)
    _, directives = extract_prompt_directives(rewritten)

    assert rewritten == "%queue(weight=2)\nDo work"
    assert directives.wait == []
    assert directives.queue_weight == 2.0
    assert directives.queue_weight_explicit is True


def test_set_prompt_queue_preserves_existing_weight() -> None:
    rewritten = set_prompt_queue(
        "%wait(dep)\n%q(w=1.0)\nDo work",
        capacity=3,
        priority=1,
    )
    _, directives = extract_prompt_directives(rewritten)

    assert rewritten == "%queue(capacity=3, priority=1, weight=1)\n%wait(dep)\nDo work"
    assert directives.wait == ["dep"]
    assert directives.wait_runners == 3
    assert directives.wait_priority == 1
    assert directives.queue_weight == 1.0
    assert directives.queue_weight_explicit is True


def test_set_prompt_queue_preserves_zero_weight() -> None:
    rewritten = set_prompt_queue("%q(w=0)\nDo work", capacity=None, priority=None)
    _, directives = extract_prompt_directives(rewritten)

    assert rewritten == "%queue(weight=0)\nDo work"
    assert directives.queue_weight == 0.0
    assert directives.queue_weight_explicit is True


def test_set_prompt_queue_preserves_zero_weight_combined() -> None:
    rewritten = set_prompt_queue(
        "%wait(dep)\n%q(w=0)\nDo work",
        capacity=3,
        priority=1,
    )
    _, directives = extract_prompt_directives(rewritten)

    assert rewritten == "%queue(capacity=3, priority=1, weight=0)\n%wait(dep)\nDo work"
    assert directives.wait == ["dep"]
    assert directives.wait_runners == 3
    assert directives.wait_priority == 1
    assert directives.queue_weight == 0.0
    assert directives.queue_weight_explicit is True


def test_set_prompt_wait_and_queue_preserves_zero_weight_only_queue() -> None:
    rewritten = set_prompt_wait_and_queue("%q(w=0)\n%wait:old\nDo work", None)
    _, directives = extract_prompt_directives(rewritten)

    assert rewritten == "%queue(weight=0)\nDo work"
    assert directives.wait == []
    assert directives.queue_weight == 0.0
    assert directives.queue_weight_explicit is True


def test_set_prompt_wait_and_queue_preserves_existing_zero_weight() -> None:
    rewritten = set_prompt_wait_and_queue(
        "%queue(weight=0)\n%wait:old\nDo work",
        PromptWaitDirective(agents=("dep",), priority=20),
    )
    _, directives = extract_prompt_directives(rewritten)

    assert rewritten == "%wait(dep)\n%queue(priority=20, weight=0)\nDo work"
    assert directives.wait == ["dep"]
    assert directives.wait_priority == 20
    assert directives.queue_weight == 0.0
    assert directives.queue_weight_explicit is True


def test_blank_approval_preserves_the_prompt_byte_for_byte() -> None:
    prompt = "  %q(1.50x,p=2,w=0)  \nbody\n"
    assert (
        set_prompt_queue_capacity(prompt, None, weight=None, inherited_weight=4)
        == prompt
    )
