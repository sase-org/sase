"""Tests for tools/_release_watch_facts.py and tools/_release_watch_transport.py."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests._release_candidate_tool_helpers import load_tool, seal_kwargs


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from _release_watch_facts import (  # noqa: E402
    ReleaseFactsError,
    ReleaseFactsReader,
    _candidate_cli,
    _check_facts,
    _select_core_smoke,
    parse_pypi_inventory,
)
from _release_watch_transport import (  # noqa: E402
    GithubTransport,
    ReleaseTransportError,
)

SHA = "4e5b7d2eb6c4a5b6c4a5b6c4a5b6c4a5b6c4a5b6"
VERSION = "0.18.0"
TAG = f"v{VERSION}"


class FakeGithub:
    def __init__(self, assets: dict[int, object] | None = None) -> None:
        self.assets = assets or {}

    def json(self, endpoint: str, *, params: dict[str, object] | None = None) -> object:
        del params
        if endpoint.endswith("contents/.github/workflows/release.yml"):
            return {"encoding": "base64", "content": "IyB3b3JrZmxvdwo="}
        raise AssertionError(f"unexpected GitHub endpoint: {endpoint}")

    def asset_json(self, asset_id: int, *, source: str) -> object:
        del source
        return self.assets[asset_id]


def _manifest() -> dict[str, Any]:
    tool = load_tool()
    args = seal_kwargs()
    args.update({"tag": f"refs/tags/{TAG}", "sha": SHA})
    return tool.seal_manifest(**args)


def _asset_rows(
    manifest: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows = [{"id": 1, "name": "candidate-manifest.json"}]
    for index, dist in enumerate(manifest["dists"], 2):
        name = Path(dist["asset"].split("/", 1)[1]).name
        rows.append({"id": index, "name": name})
    wire = [
        {
            "name": asset["name"],
            "kind": "manifest" if asset["id"] == 1 else "other",
            "generation": 0,
        }
        for asset in rows
    ]
    return rows, wire


def _pypi(manifest: dict[str, Any], *, conflict: bool = False) -> dict[str, Any]:
    files = []
    for index, dist in enumerate(manifest["dists"]):
        files.append(
            {
                "filename": dist["filename"],
                "version": VERSION,
                "sha256": ("f" * 64 if conflict and index == 0 else dist["sha256"]),
                "yanked": False,
            }
        )
    return {
        "sase": {"package": "sase", "files": files},
        "core": {"package": "sase-core-rs", "files": []},
    }


def _train_context(
    manifest: dict[str, Any],
    *,
    conflict: bool = False,
    extra_assets: list[dict[str, Any]] | None = None,
    wrong_head: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    asset_rows, asset_wires = _asset_rows(manifest)
    asset_payloads = {1: manifest}
    if extra_assets:
        asset_rows.extend(extra_assets)
        asset_wires.extend(
            {
                "name": row["name"],
                "kind": row.get("kind", "exercise"),
                "generation": row.get("generation", 2),
            }
            for row in extra_assets
        )
        asset_payloads.update({row["id"]: row["payload"] for row in extra_assets})
    for row in asset_rows[1:]:
        asset_payloads.setdefault(row["id"], {})
    github = FakeGithub(asset_payloads)
    reader = ReleaseFactsReader(github=github)
    release_wire = {
        "tag": TAG,
        "draft": True,
        "name": TAG,
        "url": f"https://github.com/sase-org/sase/releases/tag/{TAG}",
        "assets": asset_wires,
    }
    release_raw = {"assets": asset_rows}
    workflows = {
        "release_yml": [
            {
                "ref_name": TAG,
                "sha": "c" * 40 if wrong_head else SHA,
                "run_id": "17",
                "attempt": 1,
                "status": "completed",
                "jobs": [],
            }
        ],
        "publish_yml": [],
    }
    return reader._train_context(
        [{"name": TAG, "peeled_sha": SHA, "has_manifest": True}],
        [(release_wire, release_raw)],
        _pypi(manifest, conflict=conflict),
        workflows,
    )


def test_release_wire_emits_exact_asset_shape() -> None:
    reader = ReleaseFactsReader(github=FakeGithub({}))
    raw = {
        "tag_name": TAG,
        "draft": True,
        "name": TAG,
        "html_url": f"https://github.com/sase-org/sase/releases/tag/{TAG}",
        "created_at": "2026-11-12T20:42:00Z",
        "assets": [
            {"id": 1, "name": "candidate-manifest.json"},
            {
                "id": 2,
                "name": "candidate-gen1-qualification-run17-attempt1.json",
            },
            {"id": 3, "name": "notes.txt"},
        ],
    }
    wire, _created = reader._release_wire(raw)
    assert wire["tag"] == TAG
    assert len(wire["assets"]) == 3
    for asset in wire["assets"]:
        assert set(asset) == {"name", "kind", "generation"}
    by_name = {asset["name"]: asset for asset in wire["assets"]}
    assert by_name["candidate-manifest.json"]["kind"] == "manifest"
    assert by_name["candidate-gen1-qualification-run17-attempt1.json"]["kind"] == (
        "qualification"
    )
    assert (
        by_name["candidate-gen1-qualification-run17-attempt1.json"]["generation"] == 1
    )
    assert by_name["notes.txt"]["kind"] == "other"


def test_select_core_smoke_prefers_exact_pr_check_over_prefixed_qualify_ci() -> None:
    skipped = _check_facts(
        "qualify-ci / release-core-floor-smoke",
        "skipped",
        "https://example.test/qualify-smoke",
    )
    exact = _check_facts(
        "release-core-floor-smoke",
        "success",
        "https://example.test/pr-smoke",
    )
    # `_checks_for_head` returns checks sorted by name, so the prefixed
    # qualify-ci job sorts ahead of the PR smoke check.
    checks = sorted([skipped, exact], key=lambda item: item["name"])
    assert checks[0] is skipped
    assert _select_core_smoke(checks) is exact


def test_select_core_smoke_ignores_prefixed_job_when_exact_check_is_absent() -> None:
    skipped = _check_facts(
        "qualify-ci / release-core-floor-smoke",
        "skipped",
        "https://example.test/qualify-smoke",
    )
    assert _select_core_smoke([skipped]) is None


def test_github_transport_uses_pagination_timeout_and_plain_environment() -> None:
    seen: list[tuple[list[str], float, dict[str, str]]] = []

    def runner(
        argv: list[str], *, timeout: float, env: dict[str, str]
    ) -> subprocess.CompletedProcess[str]:
        seen.append((argv, timeout, env))
        return subprocess.CompletedProcess(
            argv, 0, json.dumps([[{"id": 1}], [{"id": 2}]]), ""
        )

    transport = GithubTransport("sase-org/sase", runner=runner)
    assert transport.pages("repos/sase-org/sase/releases") == [{"id": 1}, {"id": 2}]
    argv, timeout, env = seen[0]
    assert argv[:4] == ["gh", "api", "--paginate", "--slurp"]
    assert "page=1" in argv[-1] and "per_page=100" in argv[-1]
    assert timeout > 0
    assert env["GH_REPO"] == "sase-org/sase"
    assert env["GH_PROMPT_DISABLED"] == "1"
    assert env["GH_FORCE_TTY"] == "0"


def test_empty_paginated_read_is_distinct_from_failed_read() -> None:
    def empty_runner(
        argv: list[str], **_kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, "[[]]", "")

    def failed_runner(
        argv: list[str], **_kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 1, "", "HTTP 403")

    assert GithubTransport("sase-org/sase", runner=empty_runner).pages("releases") == []
    with pytest.raises(ReleaseTransportError, match="403"):
        GithubTransport("sase-org/sase", runner=failed_runner).pages("releases")


def test_github_transport_retries_transient_server_error_with_bounded_backoff() -> None:
    calls = 0
    delays: list[float] = []

    def runner(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal calls
        calls += 1
        if calls < 3:
            return subprocess.CompletedProcess(argv, 1, "", "HTTP 502 Bad Gateway")
        return subprocess.CompletedProcess(argv, 0, '{"ok": true}', "")

    result = GithubTransport("sase-org/sase", runner=runner, sleep=delays.append).json(
        "repos/sase-org/sase"
    )

    assert result == {"ok": True}
    assert calls == 3
    assert delays == [0.25, 0.5]


def test_github_transport_retries_timeout_and_reports_exhaustion() -> None:
    calls = 0
    delays: list[float] = []

    def runner(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal calls
        calls += 1
        raise subprocess.TimeoutExpired(argv, timeout=1)

    with pytest.raises(ReleaseTransportError, match="timed out after 3 attempts"):
        GithubTransport("sase-org/sase", runner=runner, sleep=delays.append).json(
            "repos/sase-org/sase"
        )

    assert calls == 3
    assert delays == [0.25, 0.5]


def test_github_transport_does_not_retry_non_server_errors() -> None:
    calls = 0

    def runner(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal calls
        calls += 1
        return subprocess.CompletedProcess(argv, 1, "", "HTTP 403 Forbidden")

    with pytest.raises(ReleaseTransportError, match="403"):
        GithubTransport("sase-org/sase", runner=runner, sleep=lambda _delay: None).json(
            "repos/sase-org/sase"
        )

    assert calls == 1


def test_pypi_inventory_keeps_yanks_and_digest_identity() -> None:
    payload = {
        "releases": {
            "1.0.0": [
                {
                    "filename": "pkg-1.0.0.whl",
                    "digests": {"sha256": "a" * 64},
                    "yanked": True,
                }
            ]
        }
    }
    assert parse_pypi_inventory("pkg", payload) == {
        "package": "pkg",
        "files": [
            {
                "filename": "pkg-1.0.0.whl",
                "version": "1.0.0",
                "sha256": "a" * 64,
                "yanked": True,
            }
        ],
    }
    payload["releases"]["1.0.0"][0]["digests"]["sha256"] = "bad"
    with pytest.raises(ReleaseFactsError, match="SHA-256"):
        parse_pypi_inventory("pkg", payload)


def test_candidate_cli_preserves_identity_clauses_and_missing_evidence_refusal() -> (
    None
):
    manifest = _manifest()
    report = _candidate_cli(manifest, [])
    assert report["candidate_id"] == manifest["candidate_id"]
    assert report["generation"] == manifest["generation"]
    assert report["version"] == VERSION
    assert report["publishable"] is False
    assert report["rerun_eligible"] is False
    assert {clause["name"] for clause in report["clauses"]} >= {
        "qualification",
        "exercise",
        "public_dependency_contract_satisfied",
    }
    assert report["evidence_mismatch"] is False


def test_candidate_evaluator_malformed_output_is_an_error() -> None:
    manifest = _manifest()

    def malformed_runner(
        argv: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        if "verify" in argv:
            return subprocess.CompletedProcess(
                argv, 0, f"OK {manifest['candidate_id']}\n", ""
            )
        return subprocess.CompletedProcess(argv, 2, "not json", "")

    with pytest.raises(ReleaseFactsError, match="malformed JSON"):
        _candidate_cli(manifest, [], runner=malformed_runner)


def test_train_reader_matches_and_rejects_conflicting_pypi_digests() -> None:
    manifest = _manifest()
    matching, matching_candidate = _train_context(manifest)
    assert matching_candidate is not None
    assert matching[0]["py_files_present"] == 2
    assert matching[0]["py_digest_conflict"] is False
    assert matching[0]["manifest_mismatch"] is False

    conflicting, _candidate = _train_context(manifest, conflict=True)
    assert conflicting[0]["py_digest_conflict"] is True


def test_tag_sha_and_observation_generation_mismatches_fail_closed() -> None:
    manifest = _manifest()
    manifest["sha"] = "c" * 40
    trains, _candidate = _train_context(manifest)
    assert trains[0]["manifest_mismatch"] is True

    manifest = _manifest()
    wrong_observation = {
        "id": 9,
        "name": "candidate-gen2-exercise-run7-attempt1.json",
        "payload": {
            "asset": "candidate-gen2-exercise-run7-attempt1.json",
            "kind": "exercise",
            "generation": 2,
            "run_id": 7,
            "attempt": 1,
            "candidate_id": manifest["candidate_id"],
            "verdict": "pass",
        },
    }
    trains, _candidate = _train_context(manifest, extra_assets=[wrong_observation])
    assert trains[0]["evidence_mismatch"] is True

    manifest = _manifest()
    trains, _candidate = _train_context(manifest, wrong_head=True)
    assert trains[0]["evidence_mismatch"] is True


def test_sealed_train_abandoned_and_veto_observations_ignore_release_run_attempts() -> (
    None
):
    manifest = _manifest()
    abandoned_name = "candidate-gen1-abandoned-run999-attempt1.json"
    abandoned_asset = {
        "id": 9,
        "name": abandoned_name,
        "kind": "abandoned",
        "generation": 1,
        "payload": {
            "asset": abandoned_name,
            "kind": "abandoned",
            "generation": 1,
            "run_id": 999,
            "attempt": 1,
            "candidate_id": manifest["candidate_id"],
            "verdict": "abandoned",
        },
    }
    trains, candidate = _train_context(manifest, extra_assets=[abandoned_asset])
    assert trains[0]["abandoned"] is True
    assert trains[0]["manifest_mismatch"] is False
    assert trains[0]["evidence_mismatch"] is False
    assert candidate is None

    veto_name = "candidate-gen1-veto-run888-attempt1.json"
    veto_asset = {
        "id": 10,
        "name": veto_name,
        "kind": "veto",
        "generation": 1,
        "payload": {
            "asset": veto_name,
            "kind": "veto",
            "generation": 1,
            "run_id": 888,
            "attempt": 1,
            "candidate_id": manifest["candidate_id"],
            "verdict": "veto",
        },
    }
    trains, candidate = _train_context(manifest, extra_assets=[veto_asset])
    assert trains[0]["abandoned"] is False
    assert trains[0]["evidence_mismatch"] is False
    assert candidate is not None
    veto_clause = next(
        clause
        for clause in candidate["clauses"]
        if clause["name"] == "no_confirmed_release_veto"
    )
    assert veto_clause["ok"] is False

    unknown_release_run = "candidate-gen1-exercise-run777-attempt1.json"
    exercise_asset = {
        "id": 11,
        "name": unknown_release_run,
        "kind": "exercise",
        "generation": 1,
        "payload": {
            "asset": unknown_release_run,
            "kind": "exercise",
            "generation": 1,
            "run_id": 777,
            "attempt": 1,
            "candidate_id": manifest["candidate_id"],
            "verdict": "pass",
        },
    }
    trains, _candidate = _train_context(manifest, extra_assets=[exercise_asset])
    assert trains[0]["evidence_mismatch"] is True


def test_candidate_attempt_gap_is_not_promoted_from_stale_evidence() -> None:
    tool = load_tool()
    manifest = _manifest()
    stale = tool.append_observation(
        manifest,
        kind="exercise",
        run_id=17,
        attempt=2,
        verdict="pass",
    )
    report = _candidate_cli(manifest, [stale])
    assert report["publishable"] is False
    assert report["evidence_mismatch"] is True
    exercise = next(
        clause for clause in report["clauses"] if clause["name"] == "exercise"
    )
    assert "omits one or more earlier attempts" in exercise["detail"]


PR_HEAD = "a" * 40
PR_MASTER = "b" * 40
PR_SOURCE_PIN = "c" * 40
PR_OTHER_SOURCE_PIN = "d" * 40
PR_MERGE_COMMIT = "e" * 40
PR_REQUIRED_CHECKS = (
    "Conventional PR title",
    "prepare",
    "release-core-floor-smoke",
)


def _pr_b64(text: str) -> dict[str, str]:
    raw = base64.b64encode(text.encode("utf-8")).decode("ascii")
    wrapped = "\n".join(raw[i : i + 60] for i in range(0, len(raw), 60))
    return {"encoding": "base64", "content": wrapped}


def _pr_pyproject(exact: str) -> str:
    return f'[project]\nname = "sase"\ndependencies = ["sase-core-rs=={exact}"]\n'


class FakePrGithub:
    """Scripted transport for the release-PR facts contract.

    Serves the pulls listing, the PR/master compare, the per-SHA
    ``sase-core-revision.txt`` and ``pyproject.toml`` contents, and the
    head commit's check runs plus commit status.
    """

    def __init__(
        self,
        *,
        pr_exact: str,
        master_exact: str,
        pr_source: str = PR_SOURCE_PIN,
        master_source: str = PR_SOURCE_PIN,
        compare: str = "behind",
        merged_at: str | None = None,
        merge_commit_sha: str | None = None,
    ) -> None:
        self.files = {
            ("sase-core-revision.txt", PR_HEAD): pr_source + "\n",
            ("pyproject.toml", PR_HEAD): _pr_pyproject(pr_exact),
            ("sase-core-revision.txt", PR_MASTER): master_source + "\n",
            ("pyproject.toml", PR_MASTER): _pr_pyproject(master_exact),
        }
        self.compare = compare
        self.merged_at = merged_at
        self.merge_commit_sha = merge_commit_sha

    def json(self, endpoint: str, *, params: dict[str, object] | None = None) -> object:
        prefix = "repos/sase-org/sase/contents/"
        if endpoint.startswith(prefix):
            ref = str((params or {}).get("ref", ""))
            return _pr_b64(self.files[(endpoint[len(prefix) :], ref)])
        if endpoint.startswith("repos/sase-org/sase/compare/"):
            return {"status": self.compare}
        if endpoint == f"repos/sase-org/sase/commits/{PR_HEAD}/status":
            return {"statuses": []}
        raise AssertionError(f"unexpected GitHub endpoint: {endpoint}")

    def pages(self, path: str, *, params: dict[str, object] | None = None) -> list[Any]:
        del params
        if path == "repos/sase-org/sase/pulls":
            return [
                {
                    "number": 322,
                    "state": "closed" if self.merged_at else "open",
                    "title": "chore(master): release 0.19.0",
                    "head": {"sha": PR_HEAD, "ref": "release-please--branches--master"},
                    "labels": [{"name": "autorelease: pending"}],
                    "html_url": "https://github.com/sase-org/sase/pull/322",
                    "merged_at": self.merged_at,
                    "merge_commit_sha": self.merge_commit_sha,
                }
            ]
        if path == f"repos/sase-org/sase/commits/{PR_HEAD}/check-runs":
            return [
                {
                    "check_runs": [
                        {
                            "id": index + 1,
                            "name": name,
                            "status": "completed",
                            "conclusion": "success",
                            "head_sha": PR_HEAD,
                            "completed_at": "2026-11-11T08:00:00Z",
                            "html_url": f"https://example.test/check/{index + 1}",
                        }
                        for index, name in enumerate(PR_REQUIRED_CHECKS)
                    ]
                }
            ]
        raise AssertionError(f"unexpected GitHub pages: {path}")


def _pr_master() -> dict[str, Any]:
    return {
        "sha": PR_MASTER,
        "expected_required_checks": [{"name": name} for name in PR_REQUIRED_CHECKS],
    }


def _pr_context(
    *,
    pr_exact: str,
    master_exact: str,
    pr_source: str = PR_SOURCE_PIN,
    master_source: str = PR_SOURCE_PIN,
    compare: str = "behind",
    merged_at: str | None = None,
    merge_commit_sha: str | None = None,
) -> dict[str, Any]:
    github = FakePrGithub(
        pr_exact=pr_exact,
        master_exact=master_exact,
        pr_source=pr_source,
        master_source=master_source,
        compare=compare,
        merged_at=merged_at,
        merge_commit_sha=merge_commit_sha,
    )
    reader = ReleaseFactsReader(github=github)
    pr, _ = reader._release_pr_context(_pr_master())
    assert pr is not None
    return pr


def test_release_pr_pin_changed_ignores_exact_core_pin() -> None:
    pr = _pr_context(pr_exact="0.44.2", master_exact="0.43.2")
    assert pr["exact_public_core_pin"] == "0.44.2"
    assert pr["pin_changed"] is False
    assert pr["stale_head"] is False


def test_release_pr_pin_changed_when_source_pins_differ() -> None:
    pr = _pr_context(
        pr_exact="0.44.2",
        master_exact="0.44.2",
        pr_source=PR_OTHER_SOURCE_PIN,
        master_source=PR_SOURCE_PIN,
    )
    assert pr["pin_changed"] is True
    assert pr["stale_head"] is False


def test_merged_release_pr_uses_merge_commit_sha_for_train_identity() -> None:
    pr = _pr_context(
        pr_exact="0.44.2",
        master_exact="0.44.2",
        merged_at="2026-11-11T08:30:00Z",
        merge_commit_sha=PR_MERGE_COMMIT,
    )

    assert pr["head_sha"] == PR_MERGE_COMMIT
    assert pr["merged"] is True
    assert pr["merge_history"] == [
        {
            "pr_number": 322,
            "head_sha": PR_MERGE_COMMIT,
            "merged_at": "2026-11-11T08:30:00Z",
            "candidate_id": None,
            "abandoned_after": False,
        }
    ]


@pytest.mark.parametrize("status", ["ahead", "diverged"])
def test_release_pr_stale_head_on_ahead_and_diverged(status: str) -> None:
    pr = _pr_context(pr_exact="0.44.2", master_exact="0.43.2", compare=status)
    assert pr["stale_head"] is True
    assert pr["pin_changed"] is False
