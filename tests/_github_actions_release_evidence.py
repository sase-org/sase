"""Contract tests for exercise and qualification evidence in release.yml."""

from __future__ import annotations

from tests._github_actions_ci_helpers import job_run_text
from tests._github_actions_ci_helpers import load_release_workflow


def test_release_exercise_matrix_covers_os_and_artifact() -> None:
    workflow = load_release_workflow()
    legs = workflow["jobs"]["exercise-legs"]

    assert legs["runs-on"] == "${{ matrix.os }}"
    assert legs["strategy"]["fail-fast"] is False
    assert legs["strategy"]["matrix"] == {
        "os": ["ubuntu-latest", "macos-latest"],
        "artifact": ["wheel", "sdist"],
    }
    assert legs["env"] == {"UV_NO_CACHE": "1"}
    assert workflow["jobs"]["exercise"]["permissions"] == {"contents": "write"}


def test_release_exercise_refuses_probes_outside_rehearse() -> None:
    workflow = load_release_workflow()
    run_text = job_run_text(workflow["jobs"]["exercise-legs"])

    assert "is rehearse-only" in run_text
    assert "exit 1" in run_text


def test_release_exercise_verifies_digests_before_install() -> None:
    workflow = load_release_workflow()
    run_text = job_run_text(workflow["jobs"]["exercise-legs"])

    digest_at = run_text.index("digest mismatch")
    install_at = run_text.index("exercise_release run-leg")
    assert digest_at < install_at
    assert "sha256" in run_text


def test_release_exercise_isolates_the_leg_environment() -> None:
    workflow = load_release_workflow()
    run_text = job_run_text(workflow["jobs"]["exercise-legs"])

    for variable in (
        "HOME=$EX_HOME",
        "SASE_HOME=$EX_HOME",
        "XDG_CONFIG_HOME=",
        "XDG_DATA_HOME=",
        "XDG_CACHE_HOME=",
        "UV_TOOL_DIR=",
        "UV_TOOL_BIN_DIR=",
    ):
        assert variable in run_text


def test_release_exercise_resolver_uses_the_subcommand() -> None:
    workflow = load_release_workflow()
    legs = workflow["jobs"]["exercise-legs"]
    run_text = job_run_text(legs)

    assert "tools/exercise_release previous-version" in run_text
    assert "--candidate-version" in run_text
    assert "previous_version" in run_text
    assert "GITHUB_OUTPUT" in run_text
    assert "UPGRADE_NMINUS1_UNAVAILABLE" in run_text
    all_runs = "\n".join(
        job_run_text(job)
        for job in workflow["jobs"].values()
        if isinstance(job.get("steps"), list)
    )
    assert "--system" not in all_runs


def test_release_exercise_upgrades_from_previous_on_wheel_legs() -> None:
    workflow = load_release_workflow()
    legs = workflow["jobs"]["exercise-legs"]
    run_text = job_run_text(legs)

    assert "--previous-version" in run_text
    prev_steps = [step for step in legs["steps"] if step.get("id") == "prev"]
    assert len(prev_steps) == 1
    assert prev_steps[0]["if"] == "matrix.artifact == 'wheel'"


def test_release_exercise_leg_uploads_evidence() -> None:
    workflow = load_release_workflow()
    legs = workflow["jobs"]["exercise-legs"]
    uploads = [
        step
        for step in legs["steps"]
        if step.get("uses", "").startswith("actions/upload-artifact")
    ]

    assert len(uploads) == 1
    assert (
        uploads[0]["with"]["name"] == "exercise-${{ matrix.os }}-${{ matrix.artifact }}"
    )
    assert uploads[0]["if"] == "always()"


def test_release_exercise_summary_merges_legs_into_one_observation() -> None:
    workflow = load_release_workflow()
    summary = workflow["jobs"]["exercise"]
    run_text = job_run_text(summary)

    assert "exercise_release merge" in run_text
    assert "release_candidate observe" in run_text
    assert "--kind exercise" in run_text
    assert "exercise red" in run_text
    assert "exit 1" in run_text


def test_release_qualify_prepare_binds_the_sealed_manifest() -> None:
    workflow = load_release_workflow()
    prepare = workflow["jobs"]["qualify-prepare"]
    run_text = job_run_text(prepare)

    assert "candidate-manifest.json is missing from candidate-build" in run_text
    assert "write_qualification_evidence" in run_text
    assert "--bind-manifest" in run_text
    assert "sealed sha" in run_text
    assert "sealed repository" in run_text
    assert "sealed manifest carries no core_version" in run_text
    assert "release-qualification.json" in run_text
    assert "probe_core_version is rehearse-only" in run_text
    for output in (
        "sha",
        "candidate-id",
        "generation",
        "core-version",
        "tested-core-version",
        "inventory-digest",
        "probe-core-version",
    ):
        assert output in prepare["outputs"]
    assert "needs.identity.outputs.sha" in str(prepare["steps"])
    bind = next(step for step in prepare["steps"] if step.get("id") == "bind")
    assert bind["env"]["IDENTITY_SHA"] == "${{ needs.identity.outputs.sha }}"


def test_release_qualify_ci_calls_published_core() -> None:
    workflow = load_release_workflow()
    qualify_ci = workflow["jobs"]["qualify-ci"]

    assert qualify_ci["uses"] == "./.github/workflows/ci.yml"
    assert qualify_ci["with"] == {
        "ref": "${{ needs.qualify-prepare.outputs.sha }}",
        "core-source": "published",
        "core-version": "${{ needs.qualify-prepare.outputs.core-version }}",
        "manifest-artifact": "candidate-build",
        "probe-core-version": "${{ needs.qualify-prepare.outputs.probe-core-version }}",
        "caller-job": "qualify-ci",
    }
    assert qualify_ci["secrets"] == "inherit"
    assert qualify_ci["permissions"] == {"contents": "read", "actions": "read"}
    assert "runs-on" not in qualify_ci


def test_release_qualify_fetches_scoped_attempt_aware_facts() -> None:
    workflow = load_release_workflow()
    qualify = workflow["jobs"]["qualify"]
    run_text = job_run_text(qualify)

    assert "collect_qualification_jobs fetch-evidence" in run_text
    assert '--attempts "$attempt"' in run_text
    assert "--jobs-dir jobs-pages" in run_text
    assert '--artifacts-file "artifacts-pages/run.json"' in run_text
    assert "attempts/${n}/artifacts" not in run_text
    assert "tools/collect_qualification_jobs" in run_text
    assert "--caller-job qualify-ci" in run_text
    assert "--attempt-jobs" in run_text
    assert "--attempt-artifacts" in run_text
    assert "--evidence-root evidence" in run_text
    assert "release_candidate qualify" in run_text
    assert "--manifest candidate/candidate-manifest.json" in run_text
    assert "--jobs qualify-work/jobs.json" in run_text
    assert "--evidence-dir evidence" in run_text
    assert '--run-id "$run"' in run_text
    assert '--attempt "$attempt"' in run_text
    assert '--out "$asset"' in run_text
    assert "candidate-gen${generation}-qualification-run" in run_text
    assert "disagrees with its canonical filename" in run_text


def test_release_qualify_treats_fetch_failures_as_typed_red() -> None:
    workflow = load_release_workflow()
    run_text = job_run_text(workflow["jobs"]["qualify"])

    assert "failed to fetch qualify-ci facts" in run_text
    assert "qualification fact fetch failed" in run_text
    assert "collect_qualification_jobs refused" in run_text


def test_release_qualify_persists_red_observations_before_failing() -> None:
    workflow = load_release_workflow()
    qualify = workflow["jobs"]["qualify"]
    run_text = job_run_text(qualify)
    by_name = {step["name"]: step for step in qualify["steps"] if "name" in step}

    assert "exit 0" in run_text
    assert by_name["Upload the qualification observation"]["if"] == (
        "${{ always() && inputs.mode == 'rehearse' }}"
    )
    assert by_name["Attach the qualification observation to the draft"]["if"] == (
        "${{ always() && inputs.mode == 'release' }}"
    )
    assert "qualification observation was not written" in run_text
    assert "conflicting qualification observation" in run_text
    assert "identical qualification observation is already attached" in run_text
    assert by_name["Fail the verdict when qualification is red"]["if"] == "always()"
    assert "exit 1" in run_text
    assert "steps.evaluate.outputs" in str(qualify["outputs"])


def test_release_qualify_uploads_the_canonical_asset_filename() -> None:
    workflow = load_release_workflow()
    qualify = workflow["jobs"]["qualify"]
    by_name = {step["name"]: step for step in qualify["steps"] if "name" in step}

    upload = by_name["Upload the qualification observation"]
    assert upload["with"]["path"] == "${{ steps.evaluate.outputs.observation }}"
    assert upload["with"]["name"] == (
        "qualification-observation-run-${{ steps.evaluate.outputs.run-id }}"
        "-attempt-${{ steps.evaluate.outputs.attempt }}"
    )
    attach = by_name["Attach the qualification observation to the draft"]
    assert attach["env"]["ASSET"] == "${{ steps.evaluate.outputs.observation }}"
    assert 'gh release upload "${TAG}" "$ASSET"' in attach["run"]


def test_release_qualify_probe_never_qualifies() -> None:
    workflow = load_release_workflow()
    qualify = workflow["jobs"]["qualify"]
    run_text = job_run_text(qualify)
    steps_text = str(qualify["steps"])

    assert "probe core" in run_text
    assert "never qualifies the intended" in run_text
    assert "Intended core" in run_text
    assert "tested core" in run_text
    assert "needs.qualify-prepare.outputs.probe-core-version" in steps_text
    assert "needs.qualify-prepare.outputs.tested-core-version" in steps_text
    assert "needs.qualify-prepare.outputs.core-version" in steps_text
    evaluate = next(step for step in qualify["steps"] if step.get("id") == "evaluate")
    assert (
        evaluate["env"]["TESTED_CORE"]
        == "${{ needs.qualify-prepare.outputs.tested-core-version }}"
    )


def test_release_qualify_exposes_verdict_and_locator() -> None:
    workflow = load_release_workflow()
    qualify = workflow["jobs"]["qualify"]

    assert qualify["outputs"] == {
        "verdict": "${{ steps.evaluate.outputs.verdict }}",
        "observation": "${{ steps.evaluate.outputs.observation }}",
        "token": "${{ steps.evaluate.outputs.token }}",
        "run-id": "${{ steps.evaluate.outputs.run-id }}",
        "attempt": "${{ steps.evaluate.outputs.attempt }}",
        "candidate-id": "${{ steps.evaluate.outputs.candidate-id }}",
        "generation": "${{ steps.evaluate.outputs.generation }}",
        "intended-core-version": "${{ steps.evaluate.outputs.intended-core-version }}",
        "tested-core-version": "${{ steps.evaluate.outputs.tested-core-version }}",
    }


def test_release_qualify_permissions_scope_the_draft_attach() -> None:
    workflow = load_release_workflow()
    jobs = workflow["jobs"]

    assert jobs["qualify-prepare"]["permissions"] == {
        "contents": "read",
        "actions": "read",
    }
    assert jobs["qualify"]["permissions"] == {
        "contents": "write",
        "actions": "read",
    }


def test_release_qualify_mounts_the_sealed_candidate() -> None:
    workflow = load_release_workflow()
    qualify = workflow["jobs"]["qualify"]
    run_text = job_run_text(qualify)

    assert "needs.qualify-prepare.outputs.sha" in str(qualify["steps"])
    assert "candidate-build" in str(qualify["steps"])
    assert "candidate/candidate-manifest.json" in run_text
