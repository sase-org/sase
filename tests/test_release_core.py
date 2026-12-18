"""Core release checks and curated release-watch fact-reader cases.

The imported cases cover tools/_release_watch_facts.py and
tools/_release_watch_transport.py, which are outside the test import graph.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import urllib.error
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from tests._release_watch_facts_contract_cases import (
    test_candidate_attempt_gap_is_not_promoted_from_stale_evidence,
    test_candidate_cli_preserves_identity_clauses_and_missing_evidence_refusal,
    test_candidate_evaluator_malformed_output_is_an_error,
    test_empty_paginated_read_is_distinct_from_failed_read,
    test_github_transport_does_not_retry_non_server_errors,
    test_github_transport_retries_timeout_and_reports_exhaustion,
    test_github_transport_retries_transient_server_error_with_bounded_backoff,
    test_github_transport_uses_pagination_timeout_and_plain_environment,
    test_pypi_inventory_keeps_yanks_and_digest_identity,
    test_release_wire_emits_exact_asset_shape,
    test_sealed_train_abandoned_and_veto_observations_ignore_release_run_attempts,
    test_tag_sha_and_observation_generation_mismatches_fail_closed,
    test_train_reader_matches_and_rejects_conflicting_pypi_digests,
)  # noqa: F401

from tests._release_watch_merge_gate_cases import (
    test_master_records_local_inventory_without_branch_protection,
    test_missing_or_malformed_inventory_is_unreadable,
)  # noqa: F401


pytestmark = pytest.mark.contract

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "_release_core.py"
PIN = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"

WORKFLOW = """\
name: Release-plz
env:
  EXPECTED_DIST_SUFFIXES: |
    manylinux_2_28_x86_64.whl
    manylinux_2_28_aarch64.whl
    universal2.whl
    win_amd64.whl
    .tar.gz
"""

PLATFORMS = (
    "macosx_10_12_x86_64.macosx_11_0_arm64.macosx_10_12_universal2",
    "manylinux_2_28_aarch64",
    "manylinux_2_28_x86_64",
    "win_amd64",
)


def _load_tool() -> ModuleType:
    loader = SourceFileLoader("release_core_tool", str(SCRIPT))
    spec = importlib.util.spec_from_file_location(
        "release_core_tool",
        SCRIPT,
        loader=loader,
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses (3.14) resolve annotations via sys.modules[cls.__module__].
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def tool() -> ModuleType:
    return _load_tool()


def test_parse_expected_suffixes_reads_workflow_and_nested_blocks(
    tool: ModuleType,
) -> None:
    assert tool.parse_expected_suffixes(WORKFLOW) == (
        "manylinux_2_28_x86_64.whl",
        "manylinux_2_28_aarch64.whl",
        "universal2.whl",
        "win_amd64.whl",
        ".tar.gz",
    )
    nested = (
        "jobs:\n  publish:\n    env:\n      EXPECTED_DIST_SUFFIXES: |\n"
        "        manylinux_2_28_x86_64.whl\n        .tar.gz\n"
    )
    assert tool.parse_expected_suffixes(nested) == (
        "manylinux_2_28_x86_64.whl",
        ".tar.gz",
    )


def test_parse_expected_suffixes_refuses_missing_empty_and_duplicate(
    tool: ModuleType,
) -> None:
    with pytest.raises(
        tool.CoreEnsureError, match="cannot find EXPECTED_DIST_SUFFIXES"
    ):
        tool.parse_expected_suffixes("name: Release-plz\n")
    with pytest.raises(tool.CoreEnsureError, match="is empty"):
        tool.parse_expected_suffixes(
            "jobs:\n  x:\n    env:\n      EXPECTED_DIST_SUFFIXES: |\n"
        )
    with pytest.raises(tool.CoreEnsureError, match="duplicate"):
        tool.parse_expected_suffixes(
            "jobs:\n  x:\n    env:\n      EXPECTED_DIST_SUFFIXES: |\n"
            "        .tar.gz\n        .tar.gz\n"
        )


def _sdist(version: str, *, yanked: bool = False) -> dict[str, object]:
    return {
        "filename": f"sase_core_rs-{version}.tar.gz",
        "packagetype": "sdist",
        "yanked": yanked,
    }


def _wheel(version: str, platform: str, *, yanked: bool = False) -> dict[str, object]:
    return {
        "filename": f"sase_core_rs-{version}-cp312-abi3-{platform}.whl",
        "packagetype": "bdist_wheel",
        "yanked": yanked,
    }


def _complete_files(version: str, *, yanked: bool = False) -> list[dict[str, object]]:
    return [_sdist(version, yanked=yanked)] + [
        _wheel(version, platform, yanked=yanked) for platform in PLATFORMS
    ]


MACOS_0_43_0 = "macosx_10_12_x86_64.macosx_11_0_arm64.macosx_10_12_universal2"
MACOS_0_43_1 = "macosx_10_12_universal2.macosx_10_12_x86_64.macosx_11_0_arm64"
MACOS_ARM64_ONLY = "macosx_11_0_arm64"
UNIVERSAL2 = "universal2.whl"
COMPLETE_SUFFIXES = (
    "manylinux_2_28_x86_64.whl",
    "manylinux_2_28_aarch64.whl",
    UNIVERSAL2,
    "win_amd64.whl",
    ".tar.gz",
)


def _complete_files_with_macos(
    version: str, macos_platform: str, *, yanked_macos: bool = False
) -> list[dict[str, object]]:
    files = [_sdist(version)]
    for platform in PLATFORMS:
        if platform == MACOS_0_43_0:
            files.append(_wheel(version, macos_platform, yanked=yanked_macos))
        else:
            files.append(_wheel(version, platform))
    return files


def _metadata(releases: dict[str, list[dict[str, object]]]) -> dict[str, object]:
    return {"releases": releases}


def _ensure(
    tool: ModuleType,
    metadata: dict[str, object],
    *,
    pin: str = PIN,
    compare: dict[str, str] | None = None,
    workflow: str | Exception = WORKFLOW,
    default_status: str = "ahead",
) -> object:
    compare_map = compare or {}

    def _compare(candidate_pin: str, version: str) -> str:
        assert candidate_pin == pin
        return compare_map.get(version, default_status)

    def _workflow(version: str) -> str:
        del version
        if isinstance(workflow, Exception):
            raise workflow
        return workflow

    return tool.ensure_core(
        pin,
        pypi_metadata=metadata,
        compare_fn=_compare,
        workflow_fn=_workflow,
    )


class _Response:
    def __init__(self, payload: dict[str, object]) -> None:
        self._payload = payload

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def read(self) -> bytes:
        return json.dumps(self._payload).encode("utf-8")


def test_pypi_fetch_retries_transient_failures(tool: ModuleType) -> None:
    seen: list[tuple[str, float]] = []
    sleeps: list[float] = []
    payload = _metadata({"0.21.3": _complete_files("0.21.3")})

    def _urlopen(url: str, *, timeout: float) -> _Response:
        seen.append((url, timeout))
        if len(seen) < 3:
            raise urllib.error.URLError("temporary failure")
        return _Response(payload)

    assert (
        tool.fetch_pypi_metadata(
            urlopen_fn=_urlopen,
            sleep_fn=sleeps.append,
            attempts=3,
        )
        == payload
    )
    assert seen == [
        (tool.PYPI_URL, tool.PYPI_TIMEOUT_SECONDS),
        (tool.PYPI_URL, tool.PYPI_TIMEOUT_SECONDS),
        (tool.PYPI_URL, tool.PYPI_TIMEOUT_SECONDS),
    ]
    assert sleeps == [0.5, 1.0]


def test_ensure_core_picks_newest_complete_version_containing_pin(
    tool: ModuleType,
) -> None:
    metadata = _metadata(
        {
            "0.10.0": _complete_files("0.10.0"),
            "0.11.0": _complete_files("0.11.0"),
            "0.12.0": _complete_files("0.12.0"),
        }
    )

    result = _ensure(
        tool,
        metadata,
        compare={"0.12.0": "behind", "0.11.0": "ahead", "0.10.0": "identical"},
    )

    assert isinstance(result, tool.Pinned)
    assert result.version == "0.11.0"
    assert result.typed().startswith("PINNED(0.11.0, files=")
    assert any(name.endswith(".tar.gz") for name in result.files)


def test_ensure_core_skips_incomplete_newest_version(tool: ModuleType) -> None:
    incomplete = _complete_files("0.12.0")[:-1]
    metadata = _metadata(
        {
            "0.11.0": _complete_files("0.11.0"),
            "0.12.0": incomplete,
        }
    )

    result = _ensure(tool, metadata, default_status="ahead")

    assert isinstance(result, tool.Pinned)
    assert result.version == "0.11.0"


def test_ensure_core_treats_yanked_file_as_incomplete(tool: ModuleType) -> None:
    yanked_newest = _complete_files("0.12.0")
    yanked_newest[0] = _sdist("0.12.0", yanked=True)
    metadata = _metadata(
        {
            "0.11.0": _complete_files("0.11.0"),
            "0.12.0": yanked_newest,
        }
    )

    result = _ensure(tool, metadata, default_status="ahead")

    assert isinstance(result, tool.Pinned)
    assert result.version == "0.11.0"


def test_ensure_core_skips_tags_without_suffix_block(
    tool: ModuleType,
) -> None:
    metadata = _metadata(
        {
            "0.10.0": _complete_files("0.10.0"),
            "0.11.0": _complete_files("0.11.0"),
        }
    )

    def _workflow(version: str) -> str:
        if version == "0.10.0":
            return "name: Release-plz\n"
        return WORKFLOW

    result = tool.ensure_core(
        PIN,
        pypi_metadata=metadata,
        compare_fn=lambda _pin, _version: "behind",
        workflow_fn=_workflow,
    )

    assert isinstance(result, tool.CoreLag)
    assert result.newest_complete == "0.11.0"


def test_ensure_core_returns_core_lag_when_no_containing_version(
    tool: ModuleType,
) -> None:
    metadata = _metadata(
        {
            "0.10.0": _complete_files("0.10.0"),
            "0.11.0": _complete_files("0.11.0"),
        }
    )

    result = _ensure(tool, metadata, default_status="behind")

    assert isinstance(result, tool.CoreLag)
    assert result.pin == PIN
    assert result.newest_complete == "0.11.0"
    assert result.typed() == f"CORE_LAG(pin={PIN}, newest_complete=0.11.0)"


def test_ensure_core_raises_on_unreadable_compare(tool: ModuleType) -> None:
    metadata = _metadata({"0.11.0": _complete_files("0.11.0")})

    def _compare(_pin: str, _version: str) -> str:
        raise tool.CoreEnsureError("unreadable compare boom")

    with pytest.raises(tool.CoreEnsureError, match="unreadable compare boom"):
        tool.ensure_core(
            PIN,
            pypi_metadata=metadata,
            compare_fn=_compare,
            workflow_fn=lambda _version: WORKFLOW,
        )


def test_ensure_core_raises_on_unreadable_workflow(tool: ModuleType) -> None:
    metadata = _metadata({"0.11.0": _complete_files("0.11.0")})

    def _workflow(_version: str) -> str:
        raise tool.CoreEnsureError("missing workflow")

    with pytest.raises(tool.CoreEnsureError, match="missing workflow"):
        tool.ensure_core(
            PIN,
            pypi_metadata=metadata,
            compare_fn=lambda _pin, _version: "ahead",
            workflow_fn=_workflow,
        )


def test_ensure_core_raises_on_unknown_compare_status(tool: ModuleType) -> None:
    metadata = _metadata({"0.11.0": _complete_files("0.11.0")})

    with pytest.raises(tool.CoreEnsureError, match="unknown status"):
        _ensure(tool, metadata, default_status="sideways")


def test_ensure_core_raises_on_unreadable_source_pin(tool: ModuleType) -> None:
    with pytest.raises(tool.CoreEnsureError, match="unreadable source pin"):
        tool.ensure_core(
            "not-a-sha",
            pypi_metadata=_metadata({"0.11.0": _complete_files("0.11.0")}),
        )


def test_ensure_core_falls_back_to_local_git(tool: ModuleType, tmp_path: Path) -> None:
    repo = tmp_path / "sase-core"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "SASE Test"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    tracked = repo / "README"
    tracked.write_text("one\n", encoding="utf-8")
    subprocess.run(["git", "add", "README"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "first"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    pin = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=repo, text=True
    ).strip()
    tracked.write_text("two\n", encoding="utf-8")
    subprocess.run(
        ["git", "commit", "-am", "second"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(["git", "tag", "v0.11.0"], cwd=repo, check=True, capture_output=True)

    def _compare(_pin: str, _version: str) -> str:
        raise tool.CoreEnsureNetworkError("github down")

    result = tool.ensure_core(
        pin,
        pypi_metadata=_metadata({"0.11.0": _complete_files("0.11.0")}),
        compare_fn=_compare,
        workflow_fn=lambda _version: WORKFLOW,
        git_dir=repo,
    )

    assert isinstance(result, tool.Pinned)
    assert result.version == "0.11.0"


def test_read_source_pin_rejects_empty_file(tool: ModuleType, tmp_path: Path) -> None:
    path = tmp_path / "sase-core-revision.txt"
    path.write_text("\n", encoding="utf-8")
    with pytest.raises(tool.CoreEnsureError, match="unreadable source pin"):
        tool.read_source_pin(path)


def test_matches_suffix_accepts_live_compressed_macos_tag_orders(
    tool: ModuleType,
) -> None:
    name_0430 = _wheel("0.43.0", MACOS_0_43_0)["filename"]
    name_0431 = _wheel("0.43.1", MACOS_0_43_1)["filename"]
    assert name_0430.endswith(
        "macosx_10_12_x86_64.macosx_11_0_arm64.macosx_10_12_universal2.whl"
    )
    assert name_0431.endswith(
        "macosx_10_12_universal2.macosx_10_12_x86_64.macosx_11_0_arm64.whl"
    )
    assert tool.matches_suffix(str(name_0430), "0.43.0", UNIVERSAL2)
    assert tool.matches_suffix(str(name_0431), "0.43.1", UNIVERSAL2)


def test_matches_suffix_rejects_arm64_only_wrong_version_and_project(
    tool: ModuleType,
) -> None:
    arm64 = str(_wheel("0.43.1", MACOS_ARM64_ONLY)["filename"])
    other_version = str(_wheel("0.43.0", MACOS_0_43_1)["filename"])
    other_project = str(arm64).replace("sase_core_rs", "other_core_rs", 1)
    assert not tool.matches_suffix(arm64, "0.43.1", UNIVERSAL2)
    assert not tool.matches_suffix(other_version, "0.43.1", UNIVERSAL2)
    assert not tool.matches_suffix(other_project, "0.43.1", UNIVERSAL2)


def test_matches_suffix_requires_exact_sdist_name(tool: ModuleType) -> None:
    assert tool.matches_suffix("sase_core_rs-0.43.1.tar.gz", "0.43.1", ".tar.gz")
    assert not tool.matches_suffix(
        "sase_core_rs-0.43.1-extra.tar.gz", "0.43.1", ".tar.gz"
    )
    assert not tool.matches_suffix("sase_core_rs-0.43.10.tar.gz", "0.43.1", ".tar.gz")


def test_complete_files_for_version_accepts_both_macos_tag_orders(
    tool: ModuleType,
) -> None:
    files_0430 = _complete_files_with_macos("0.43.0", MACOS_0_43_0)
    files_0431 = _complete_files_with_macos("0.43.1", MACOS_0_43_1)
    matched_0430 = tool.complete_files_for_version(
        "0.43.0", files_0430, COMPLETE_SUFFIXES
    )
    matched_0431 = tool.complete_files_for_version(
        "0.43.1", files_0431, COMPLETE_SUFFIXES
    )
    assert matched_0430 is not None
    assert matched_0431 is not None
    assert any(name.endswith(f"{MACOS_0_43_0}.whl") for name in matched_0430)
    assert any(name.endswith(f"{MACOS_0_43_1}.whl") for name in matched_0431)


def test_complete_files_for_version_rejects_arm64_only_and_yanked_compressed_macos(
    tool: ModuleType,
) -> None:
    arm64_only = _complete_files_with_macos("0.43.1", MACOS_ARM64_ONLY)
    yanked = _complete_files_with_macos("0.43.1", MACOS_0_43_1, yanked_macos=True)
    assert (
        tool.complete_files_for_version("0.43.1", arm64_only, COMPLETE_SUFFIXES) is None
    )
    assert tool.complete_files_for_version("0.43.1", yanked, COMPLETE_SUFFIXES) is None


def test_parse_json_object_strips_ansi_color(tool: ModuleType) -> None:
    colored = '\x1b[1;37m{\x1b[m\n  \x1b[1;34m"status"\x1b[m: \x1b[32m"ahead"\x1b[m\n}'
    assert tool._parse_json_object(colored) == {"status": "ahead"}
    assert tool._parse_json_object("") is None
    assert tool._parse_json_object("[1]") is None


def _prove(
    tool: ModuleType,
    *,
    pin: str = PIN,
    version: str = "0.42.0",
    status: str = "ahead",
    tag_sha: str = "b" * 40,
    compare_error: Exception | None = None,
    git_dir: Path | None = None,
) -> Any:
    def _compare(_pin: str, _version: str) -> str:
        if compare_error is not None:
            raise compare_error
        return status

    return tool.prove_containment(
        pin,
        version,
        compare_fn=_compare,
        tag_sha_fn=lambda _version: tag_sha,
        git_dir=git_dir,
    )


def test_prove_containment_writes_ahead_and_identical_records(
    tool: ModuleType,
) -> None:
    ahead = _prove(tool, status="ahead")
    assert ahead.as_dict() == {
        "pin": PIN,
        "core_version": "0.42.0",
        "tag": "v0.42.0",
        "compare_status": "ahead",
        "tag_sha": "b" * 40,
    }
    identical = _prove(tool, status="identical", tag_sha=PIN)
    assert identical.compare_status == "identical"
    assert identical.tag_sha == PIN


def test_prove_containment_non_containing_status_is_core_lag(
    tool: ModuleType,
) -> None:
    with pytest.raises(tool.ContainmentLag, match=r"CORE_LAG\(pin="):
        _prove(tool, status="behind")
    with pytest.raises(tool.ContainmentLag, match=r"CORE_LAG\(pin="):
        _prove(tool, status="diverged")


def test_prove_containment_unreadable_compare_raises(tool: ModuleType) -> None:
    with pytest.raises(tool.CoreEnsureError, match="unreadable compare"):
        _prove(tool, compare_error=tool.CoreEnsureError("unreadable compare"))
    with pytest.raises(tool.CoreEnsureError, match="unknown status"):
        _prove(tool, status="sideways")
    with pytest.raises(tool.CoreEnsureError, match="unreadable source pin"):
        _prove(tool, pin="not-a-source-commit")


def test_prove_containment_falls_back_to_local_git(
    tool: ModuleType, tmp_path: Path
) -> None:
    repo = tmp_path / "sase-core"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "SASE Test"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    tracked = repo / "README"
    tracked.write_text("one\n", encoding="utf-8")
    subprocess.run(["git", "add", "README"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "first"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    pin = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=repo, text=True
    ).strip()
    tracked.write_text("two\n", encoding="utf-8")
    subprocess.run(
        ["git", "commit", "-am", "second"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(["git", "tag", "v0.42.0"], cwd=repo, check=True, capture_output=True)
    tag_sha = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=repo, text=True
    ).strip()

    record = _prove(
        tool,
        pin=pin,
        compare_error=tool.CoreEnsureNetworkError("github down"),
        git_dir=repo,
    )
    assert record.compare_status == "ahead"
    assert record.tag_sha == tag_sha
    assert record.pin == pin


def test_parse_containment_record_and_proof(tool: ModuleType) -> None:
    payload = {
        "pin": PIN,
        "core_version": "0.42.0",
        "tag": "v0.42.0",
        "compare_status": "Ahead",
        "tag_sha": "B" * 40,
    }
    record = tool.parse_containment_record(payload)
    assert record.compare_status == "ahead"
    assert record.tag_sha == "b" * 40
    assert tool.record_proves_pin(record, PIN, "0.42.0")
    assert not tool.record_proves_pin(record, PIN, "0.41.0")
    behind = tool.parse_containment_record({**payload, "compare_status": "behind"})
    assert not tool.record_proves_pin(behind, PIN, "0.42.0")
    with pytest.raises(tool.CoreEnsureError, match="not an object"):
        tool.parse_containment_record("nope")
