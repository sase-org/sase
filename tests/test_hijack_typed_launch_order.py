"""Order regression for sase-1vj: hijack-recover state must not leak into typed launches.

The hijack-recover ``Flow`` fixture used to monkeypatch the shared
``paths.sase_subdir`` function. Any module that first imported
``from sase.core.paths import sase_subdir`` while that patch was active —
notably ``direct_typed_launch`` — bound the test lambda for the rest of the
worker's life, so a later typed-launch test in the same process resolved its
bundle under a dead tmp dir and failed with ``launch request is missing``.

``Flow`` now routes through a fixture-local ``SASE_HOME`` and the two
module-level importers resolve through the paths module at call time, so
import order no longer matters. This test runs the original failing pair in
the failing order in one subprocess and proves both sides pass.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest_plugins = ["pytester"]

_ROOT = Path(__file__).resolve().parents[1]

_HIJACK_NODE = (
    "tests/test_agent_hijack_recover_preparation.py"
    "::test_real_preview_and_continuation_are_prepared_before_cas"
)
_TYPED_NODE = (
    "tests/axe/test_axe_chop_batch_process_recovery.py"
    "::test_typed_clan_kill_after_pause_stays_cancelled"
)


def test_hijack_recover_before_typed_launch_passes_in_one_process(
    pytester: pytest.Pytester,
) -> None:
    """Run the sase-1vj pair in the once-failing order in a single process."""
    result = pytester.runpytest_subprocess(
        "-p",
        "no:randomly",
        "-c",
        str(_ROOT / "pyproject.toml"),
        "--rootdir",
        str(_ROOT),
        str(_ROOT / _HIJACK_NODE),
        str(_ROOT / _TYPED_NODE),
        timeout=300,
    )
    result.assert_outcomes(passed=3)
