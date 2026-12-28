from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tests._github_actions_ci_helpers import CORE_ARTIFACT_CONSUMER_JOBS
from tests._github_actions_ci_helpers import REPO_ROOT
from tests._github_actions_ci_helpers import expression_holds
from tests._github_actions_ci_helpers import job_run_text
from tests._github_actions_ci_helpers import load_ci_workflow
from tests._github_actions_ci_helpers import load_telemetry_workflow
from tests._test_selection_contexts import ARTIFACT_PREFIX
from tests._test_shards import FULL_CI_SHARD_COUNTS
from tests._test_shards import SHARD_TIMINGS_ARTIFACT_NAME

pytestmark = pytest.mark.contract

_CALLERS = ("", "qualify-ci", "full")


def test_redundant_lanes_are_consolidated_without_dropping_commands() -> None:
    workflow = load_ci_workflow()
    jobs = workflow["jobs"]

    assert {
        "fmt-md-check",
        "build",
        "bead-backend",
        "phase7-perf-floor",
        "launch-perf-floor",
        "view-hints-perf-floor",
        "install-smoke",
    }.isdisjoint(jobs)

    lint_steps = jobs["lint"]["steps"]
    assert any(step.get("run") == "just fmt-md-check" for step in lint_steps)
    assert any(step.get("run") == "just build-check" for step in lint_steps)
    assert any(
        step.get("uses") == "actions/cache@v4"
        and step.get("with", {}).get("path") == "node_modules"
        and "hashFiles('package-lock.json')" in step.get("with", {}).get("key", "")
        for step in lint_steps
    )

    perf_steps = jobs["perf-floors"]["steps"]
    commands = {
        step.get("run") for step in perf_steps if isinstance(step.get("run"), str)
    }
    assert {
        ".venv/bin/sase core health --json",
        "just phase7-perf-check",
        "just launch-perf-check",
        "just view-hints-perf-check",
        "just bead-perf-smoke",
    } <= commands
    floor_steps = [
        step for step in perf_steps if step.get("run", "").startswith("just ")
    ]
    assert all(step.get("if") == "always()" for step in floor_steps)
    artifact_names = {
        step.get("with", {}).get("name")
        for step in perf_steps
        if step.get("uses") == "actions/upload-artifact@v4"
    }
    assert {
        "phase7-perf-floor-report",
        "launch-perf-floor-report",
        "view-hints-perf-floor-report",
        "bead-perf-smoke",
    } <= artifact_names


def test_test_job_timeout_allows_slow_3_12_leg() -> None:
    """Only unsharded release coverage gets the extra half hour."""
    job = load_ci_workflow()["jobs"]["test"]
    assert job["timeout-minutes"] == (
        "${{ inputs.caller-job == 'qualify-ci' && matrix.python-version == '3.12' "
        "&& 150 || 120 }}"
    )


def test_test_job_only_collects_coverage_on_3_12_leg() -> None:
    workflow = load_ci_workflow()
    steps = workflow["jobs"]["test"]["steps"]

    coverage_step = next(
        step for step in steps if step.get("name") == "Run tests (coverage leg)"
    )
    assert coverage_step["if"] == (
        "inputs.caller-job != 'full' && matrix.python-version == '3.12'"
    )
    assert coverage_step["run"] == "just test-cov"

    plain_step = next(
        step
        for step in steps
        if step.get("name") == "Run tests" and step.get("run") == "just test"
    )
    assert plain_step["if"] == (
        "inputs.caller-job != 'full' && (matrix.python-version == '3.13' "
        "|| matrix.python-version == '3.14')"
    )
    assert not any("test-cost" in str(step.get("run", "")) for step in steps)


@pytest.mark.parametrize("caller", _CALLERS)
@pytest.mark.parametrize("version", sorted(FULL_CI_SHARD_COUNTS))
def test_each_caller_runs_the_suite_once_per_version(caller: str, version: str) -> None:
    """Unsharded in `test`, or sharded and merged: never both, never neither."""
    jobs = load_ci_workflow()["jobs"]
    context: dict[str, object] = {
        "inputs.caller-job": caller,
        "matrix.python-version": version,
        "always()": True,
    }

    def commands(job_name: str) -> list[str]:
        return [
            step["run"]
            for step in jobs[job_name]["steps"]
            if str(step.get("run", "")).startswith("just test")
            and expression_holds(step["if"], context)
        ]

    recipe = "just test-cov" if version == "3.12" else "just test"
    sharded = expression_holds(jobs["test-shard"]["if"], context)
    merges = [
        step
        for step in jobs["test"]["steps"]
        if step.get("name") in {"Download shard reports", "Merge shard reports"}
        and expression_holds(step["if"], context)
    ]
    assert sharded is (caller == "full")
    assert commands("test") == ([] if sharded else [recipe])
    assert commands("test-shard") == [recipe]
    assert len(merges) == (2 if sharded else 0)


@pytest.mark.parametrize(
    ("caller", "prepare", "build", "shards", "cancelled", "runs"),
    [
        # Every caller but Full CI skips the matrix and needs only its setup.
        ("", "success", "success", "skipped", False, True),
        ("qualify-ci", "success", "success", "skipped", False, True),
        ("", "failure", "skipped", "skipped", False, False),
        ("qualify-ci", "success", "failure", "skipped", False, False),
        # Full CI always reaches the merge, which is what turns a failed or
        # skipped matrix into a red verdict instead of a skipped one.
        ("full", "success", "success", "success", False, True),
        ("full", "success", "success", "failure", False, True),
        ("full", "success", "failure", "skipped", False, True),
        # A cancelled run stays cancelled whoever called it.
        ("", "success", "success", "skipped", True, False),
        ("full", "success", "success", "cancelled", True, False),
    ],
)
def test_test_job_handles_the_skipped_shard_matrix(
    caller: str, prepare: str, build: str, shards: str, cancelled: bool, runs: bool
) -> None:
    job = load_ci_workflow()["jobs"]["test"]

    assert job["needs"] == ["prepare", "build-core", "test-shard"]
    context: dict[str, object] = {
        "inputs.caller-job": caller,
        "needs.prepare.result": prepare,
        "needs.build-core.result": build,
        "needs.test-shard.result": shards,
        "cancelled()": cancelled,
    }
    assert expression_holds(job["if"], context) is runs


def test_shard_matrix_matches_the_planned_widths() -> None:
    job = load_ci_workflow()["jobs"]["test-shard"]

    assert job["timeout-minutes"] == 75
    assert job["strategy"]["fail-fast"] is False
    assert job["strategy"]["matrix"] == {
        "include": [
            {"python-version": version, "shard": index, "shards": count}
            for version, count in sorted(FULL_CI_SHARD_COUNTS.items())
            for index in range(1, count + 1)
        ]
    }
    # No `name`: `test-shard (3.12, 1, 4)` can never match `test (3.12)`.
    assert "name" not in job
    # Reusable workflows reject the runner context at job level.
    assert "env" not in job


def test_shard_job_sets_up_runs_and_reports_one_shard() -> None:
    job = load_ci_workflow()["jobs"]["test-shard"]
    steps = {step.get("name", step.get("uses")): step for step in job["steps"]}

    setup = steps["Install dependencies"]["with"]
    assert setup["python-version"] == "${{ matrix.python-version }}"
    assert "sys.version_info" in steps["Verify Python interpreter"]["run"]

    session = (
        "${{ runner.temp }}/full-ci-session-"
        "${{ matrix.python-version }}-${{ matrix.shard }}.json"
    )
    common = {
        "PYTEST_ADDOPTS": "-p tests._pytest_qualify_evidence",
        "SASE_FULL_CI_SHARD_DIR": "${{ runner.temp }}/full-ci-shard",
        "SASE_QUALIFY_EVIDENCE_PATH": session,
        "SASE_TEST_SHARD": "${{ matrix.shard }}/${{ matrix.shards }}",
    }
    assert steps["Run test shard (coverage leg)"]["env"] == common
    assert steps["Run test shard"]["env"] == {
        **common,
        "SASE_TEST_SELECTION_TIMINGS_DIR": "${{ runner.temp }}/full-ci-timings",
    }

    # A red shard still reports, from the system Python if setup failed.
    stage = steps["Stage shard report"]
    assert stage["if"] == "always()"
    assert "python3 tools/full_ci_shards stage" in stage["run"]
    assert "steps.tests-cov.outcome" in stage["env"]["OUTCOME"]
    assert "steps.tests.outcome" in stage["env"]["OUTCOME"]
    upload = steps["Upload shard report"]
    assert upload["if"] == "always()"
    assert upload["with"]["if-no-files-found"] == "error"
    assert "continue-on-error" not in upload
    assert not any("continue-on-error" in step for step in job["steps"])


def test_merge_reads_only_this_attempts_artifacts_for_its_version() -> None:
    jobs = load_ci_workflow()["jobs"]
    upload = next(
        step
        for step in jobs["test-shard"]["steps"]
        if step.get("name") == "Upload shard report"
    )
    steps = {step.get("name"): step for step in jobs["test"]["steps"]}
    download = steps["Download shard reports"]["with"]

    name = upload["with"]["name"]
    assert name == (
        "full-ci-shard-${{ matrix.python-version }}-${{ matrix.shard }}"
        "-attempt-${{ github.run_attempt }}"
    )
    # The release collector claims everything under `qualify-evidence-*`.
    assert not name.startswith("qualify-evidence-")
    assert download["pattern"] == name.replace("${{ matrix.shard }}", "*")
    assert "merge-multiple" not in download

    merge = steps["Merge shard reports"]
    assert "continue-on-error" not in merge
    assert "tools/full_ci_shards merge" in merge["run"]
    assert '--session-out "$RUNNER_TEMP/qualify-session.json"' in merge["run"]
    evidence = steps["Write qualification evidence"]["run"]
    assert "qualify-invalid-reason.txt" in merge["run"]
    assert '--invalid-reason "$(cat "$RUNNER_TEMP/qualify-invalid-reason.txt"' in (
        evidence
    )


def test_coverage_uploads_once_after_a_green_leg() -> None:
    jobs = load_ci_workflow()["jobs"]
    uploads = [
        (job_name, step)
        for job_name, job in jobs.items()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith("codecov/")
    ]

    assert [job_name for job_name, _ in uploads] == ["test"]
    step = uploads[0][1]
    assert step["if"] == "matrix.python-version == '3.12'"
    assert step["with"] == {"files": "coverage.xml", "fail_ci_if_error": False}


def test_test_job_publishes_shard_timings_from_the_master_fast_leg() -> None:
    """The master gate's balance table has to come from CI, not a laptop.

    Full CI's 3.14 legs run the command the gate shards, so their per-file
    recordings are the right source. Master-only because a per-PR table would
    jitter the split on every push; `always()` so a red suite still publishes.
    In Full CI the merge writes the table, and only from a complete shard set.
    """
    steps = load_ci_workflow()["jobs"]["test"]["steps"]
    master_fast = (
        "always() && matrix.python-version == '3.14' "
        "&& github.ref == 'refs/heads/master'"
    )

    build_step = next(
        step for step in steps if step.get("name") == "Build shard timings table"
    )
    assert build_step["if"] == master_fast.replace(
        "always() &&", "always() && inputs.caller-job != 'full' &&"
    )
    assert "tools/refresh_shard_timings" in build_step["run"]
    assert "--output" in build_step["run"]

    merge_step = next(
        step for step in steps if step.get("name") == "Merge shard reports"
    )
    assert '[ "$GITHUB_REF" = "refs/heads/master" ]' in merge_step["run"]
    assert (
        '--timings-out "$RUNNER_TEMP/shard-timings/shard_timings.json"'
        in merge_step["run"]
    )

    upload_step = next(
        step for step in steps if step.get("name") == "Upload shard timings"
    )
    assert upload_step["if"] == master_fast
    assert upload_step["uses"] == "actions/upload-artifact@v4"
    assert upload_step["with"]["name"] == SHARD_TIMINGS_ARTIFACT_NAME
    assert upload_step["with"]["path"] == (
        "${{ runner.temp }}/shard-timings/shard_timings.json"
    )
    assert upload_step["with"]["retention-days"] == 14


def test_contexts_job_publishes_the_per_test_database_on_master_only() -> None:
    """The scoped lane's ground-truth source only exists if CI publishes it.

    Master-only because baselines are resolved as ancestors of an agent's
    ``HEAD``: a per-PR database is one nobody would ever look up. The artifact
    name carries the commit SHA because the local cache is keyed by it, and
    asserting the prefix against the consumer's own constant keeps the producer
    and consumer from drifting apart silently. The job lives in the scheduled
    CI Telemetry workflow, not ci.yml: it is a measurement lane, not a
    correctness gate, so it must not be able to block a release on its own.
    """
    job = load_telemetry_workflow()["jobs"]["coverage-contexts"]
    fetcher_text = (REPO_ROOT / "tools" / "fetch_coverage_contexts").read_text(
        encoding="utf-8"
    )

    assert job["if"] == "github.ref == 'refs/heads/master'"
    assert any(step.get("run") == "just test-contexts" for step in job["steps"])
    assert 'WORKFLOW = "telemetry.yml"' in fetcher_text

    step = next(
        step
        for step in job["steps"]
        if step.get("name") == "Upload coverage contexts database"
    )
    assert step["uses"] == "actions/upload-artifact@v4"
    assert step["with"]["name"] == f"{ARTIFACT_PREFIX}-${{{{ github.sha }}}}"
    assert step["with"]["path"] == ".coverage"
    # `always()` so a red suite still publishes: contexts are unioned into the
    # selection, so partial ground truth is strictly better than none.
    assert step["if"] == "always()"


def test_contexts_job_does_not_slow_the_per_pr_coverage_leg() -> None:
    """Contexts cost 68s and 889 MB when folded into the branch-coverage leg."""
    steps = load_ci_workflow()["jobs"]["test"]["steps"]

    assert not any(
        "contexts" in str(step.get("with", {}).get("name", "")) for step in steps
    )
    assert not any("test-contexts" in str(step.get("run", "")) for step in steps)


def test_contexts_databases_are_portable_between_machines() -> None:
    """The artifact is read on a different checkout than the one that wrote it."""
    config = (REPO_ROOT / "coverage_contexts.toml").read_text()

    assert "relative_files = true" in config
    # Branch coverage times per-test contexts is the 906 MB artifact.
    assert "branch = false" in config


def test_release_branch_core_floor_lane_uses_published_floor() -> None:
    workflow = load_ci_workflow()
    job = workflow["jobs"]["release-core-floor-smoke"]

    assert job["if"] == (
        "github.event_name == 'pull_request' && "
        "github.event.pull_request.head.ref == "
        "'release-please--branches--master'"
    )
    assert "needs" not in job
    assert job["timeout-minutes"] == 30
    assert not any(
        step.get("uses") == "./.github/actions/setup-sase" for step in job["steps"]
    )
    assert not any(
        step.get("with", {}).get("name") == "sase-core-wheel"
        for step in job["steps"]
        if step.get("uses") == "actions/download-artifact@v4"
    )

    install_just_index = next(
        index
        for index, step in enumerate(job["steps"])
        if step.get("name") == "Install just"
    )
    contract_index = next(
        index
        for index, step in enumerate(job["steps"])
        if step.get("name") == "Run contract set"
    )
    assert install_just_index < contract_index

    run_text = job_run_text(job)
    assert "just-1.50.0-x86_64-unknown-linux-musl.tar.gz" in run_text
    assert (
        "27e011cd6328fadd632e59233d2cf5f18460b8a8c4269acd324c1a8669f34db0" in run_text
    )
    assert "sudo install -m 0755 /tmp/just /usr/local/bin/just" in run_text
    assert "just --version" in run_text
    assert (
        "tools/smoke_sase_core_rs_telemetry --print-minimum pyproject.toml" in run_text
    )
    assert '"sase-core-rs==${core_minimum}"' in run_text
    assert 'importlib.metadata.version("sase-core-rs")' in run_text
    assert "actual != expected" in run_text
    assert "tools/check_sase_core_rs_bindings" in run_text
    assert "tools/validate_sase_core_rs" in run_text
    assert "tools/smoke_sase_core_rs_telemetry" in run_text
    assert "tools/smoke_sase_core_rs_at_reference_file_gate" in run_text
    assert "tools/smoke_sase_core_rs_bead_resolution" in run_text
    assert "tools/smoke_sase_core_rs_feature_flag_state" in run_text
    assert "tools/smoke_sase_core_rs_plan_header" in run_text
    assert "tools/smoke_sase_core_rs_glossary_line_break" in run_text
    assert "mapfile -t contract_files < tests/contract_manifest.txt" in run_text
    assert "python -m pytest -m contract" in run_text


def test_ci_does_not_invoke_plugin_release_dependency_floor() -> None:
    """sase's release PR keeps release-core-floor-smoke.

    Family plugins call tools/check_release_dependency_floor through the
    shared reusable workflow; this check must not grow onto sase CI.
    """
    raw = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    assert "tools/check_release_dependency_floor" not in raw
    assert "release-dependency-floor.yml" not in raw
    assert "release-core-floor-smoke" in raw


def test_ci_and_publish_never_invoke_the_testpypi_drill() -> None:
    """The yank-and-fix-forward drill is manual-only rehearsal.

    tools/check_testpypi_drill runs only from the workflow_dispatch
    testpypi-drill.yml against TestPyPI; it must never grow onto sase CI or
    the real PyPI publish path.
    """
    for workflow_name in ("ci.yml", "publish.yml"):
        raw = (REPO_ROOT / ".github" / "workflows" / workflow_name).read_text(
            encoding="utf-8"
        )

        assert "tools/check_testpypi_drill" not in raw
        assert "testpypi-drill.yml" not in raw


def test_ci_and_master_gate_never_run_the_diff_scoped_test_lane() -> None:
    """Both gates always exercise exhaustive lanes; the scoped lane is a local, agent-only fast path.

    A diff-scoped selection is a heuristic backstopped by CI (and now the
    master gate) running everything on every push; neither gate may be the
    thing that skips tests.
    """
    for workflow_name in (
        "ci.yml",
        "master-gate.yml",
        "full.yml",
        "build-core.yml",
        "telemetry.yml",
    ):
        workflow_text = (
            REPO_ROOT / ".github" / "workflows" / workflow_name
        ).read_text()

        assert "test-scoped" not in workflow_text
        assert "run_pytest scoped" not in workflow_text
        assert "just check\n" not in workflow_text


def test_visual_suite_runs_only_in_dedicated_job() -> None:
    workflow = load_ci_workflow()
    jobs = workflow["jobs"]

    assert not any(
        "VISUAL" in name
        for step in jobs["test"]["steps"]
        for name in step.get("env", {})
    )
    assert not any(
        "sase-visual" in step.get("with", {}).get("path", "")
        for step in jobs["test"]["steps"]
    )
    visual_runs = [
        step.get("run", "") for step in jobs["visual-test"]["steps"] if "run" in step
    ]
    assert any(run == "just fix-tui-screenshots --check" for run in visual_runs)
    check_step = next(
        step
        for step in jobs["visual-test"]["steps"]
        if step.get("run") == "just fix-tui-screenshots --check"
    )
    assert (
        check_step.get("env", {}).get("SASE_VISUAL_RECAPTURE_BUDGET_SECONDS") == "600"
    )
    assert all("just test-visual" not in run for run in visual_runs)
    assert all("just check-full" not in run for run in visual_runs)
    assert all("just fix-tui-screenshots\n" not in run for run in visual_runs)
    workflow_text = "\n".join(visual_runs)
    assert "latest-report.json" in workflow_text
    assert "--manifest" in workflow_text
    assert "do not accept goldens from this run" in workflow_text
    assert "SASE_VISUAL_REPORT_STATUS=" in workflow_text
    assert "unstable_count" in workflow_text
    assert any(
        "first-attempt-diffs" in str(step.get("with", {}).get("path", ""))
        for step in jobs["visual-test"]["steps"]
    )
    locate = next(
        step
        for step in jobs["visual-test"]["steps"]
        if step.get("id") == "visual_report"
    )
    assert locate["if"] == "always()"
    assert any(
        step.get("name") == "Publish unstable recapture summary"
        for step in jobs["visual-test"]["steps"]
    )


def test_ace_page_group_isolation_job_runs_dedicated_lane() -> None:
    steps = load_ci_workflow()["jobs"]["ace-page-group-isolation"]["steps"]

    assert any(step.get("run") == "just test-ace-page-group-isolated" for step in steps)


def test_perf_floors_job_runs_slow_lane() -> None:
    workflow = load_ci_workflow()
    steps = workflow["jobs"]["perf-floors"]["steps"]

    slow_step = next(step for step in steps if step.get("run") == "just test-slow")
    assert slow_step["if"] == "always()"


def test_docs_build_once_per_event_and_deploys_are_serialized() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    ci = load_ci_workflow()
    docs_build = ci["jobs"]["docs-build"]
    assert docs_build["if"] == (
        "github.event_name == 'pull_request' && "
        "github.event.pull_request.head.ref != "
        "'release-please--branches--master'"
    )
    assert any(
        step.get("uses") == "actions/cache@v4"
        and step.get("with", {}).get("path") == "~/.cache/ms-playwright"
        for step in docs_build["steps"]
    )

    deploy_path = repo_root / ".github" / "workflows" / "docs-deploy.yml"
    deploy = yaml.safe_load(deploy_path.read_text())
    assert deploy["concurrency"] == {
        "group": "docs-deploy",
        "cancel-in-progress": False,
    }
    assert any(
        step.get("uses") == "actions/cache@v4"
        and step.get("with", {}).get("path") == "~/.cache/ms-playwright"
        for step in deploy["jobs"]["deploy"]["steps"]
    )


def test_ci_workflow_no_longer_contains_the_telemetry_lanes() -> None:
    """The three measurement/soak lanes moved to telemetry.yml.

    ``ci_watch`` only reads Full CI's own run, which is ``ci.yml`` reused
    through ``full.yml``; a lane that never runs inside ``ci.yml`` can never
    time out that run, regardless of what telemetry.yml does on its own
    schedule.
    """
    jobs = load_ci_workflow()["jobs"]

    assert "coverage-contexts" not in jobs
    assert "contention-test" not in jobs
    assert "test-cost" not in jobs
    assert not any(
        "test-cost" in str(step.get("run", "")) for step in jobs["test"]["steps"]
    )


def test_core_artifact_consumer_jobs_run_just_recipes_after_setup() -> None:
    """The export matters only because later steps re-enter `_setup`."""
    jobs = load_ci_workflow()["jobs"]

    for job_name in CORE_ARTIFACT_CONSUMER_JOBS:
        steps = jobs[job_name]["steps"]
        setup_index = next(
            index
            for index, step in enumerate(steps)
            if step.get("uses") == "./.github/actions/setup-sase"
        )
        assert any(
            "just " in step.get("run", "") for step in steps[setup_index + 1 :]
        ), f"{job_name} runs no just recipe after setup-sase"
