from __future__ import annotations

import json
import os
import re
import runpy
import subprocess
from itertools import product
from pathlib import Path
from typing import Any

import pytest

from tests._github_actions_ci_helpers import REPO_ROOT
from tests._github_actions_ci_helpers import expression_holds
from tests._github_actions_ci_helpers import job_run_text
from tests._github_actions_ci_helpers import load_release_workflow
from tests._github_actions_ci_helpers import workflow_triggers
from tests._github_actions_ci_helpers import write_executable


pytestmark = pytest.mark.contract


def _named_step(job: dict[str, Any], name: str) -> dict[str, Any]:
    for step in job["steps"]:
        if step.get("name") == name:
            return step
    raise AssertionError(f"missing step {name!r}")


def test_release_dispatch_modes_and_no_push_or_schedule() -> None:
    workflow = load_release_workflow()
    triggers = workflow_triggers(workflow)

    assert "push" not in triggers
    assert "schedule" not in triggers
    assert set(triggers) == {"workflow_dispatch"}
    inputs = triggers["workflow_dispatch"]["inputs"]
    assert inputs["mode"] == {
        "description": "Train mode",
        "type": "choice",
        "required": True,
        "default": "rehearse",
        "options": ["release", "resume", "rehearse"],
    }
    assert inputs["core_version"]["required"] is False
    assert inputs["rebuild"] == {
        "description": "Allow a second sealed generation at the same tag",
        "type": "boolean",
        "required": False,
        "default": False,
    }
    assert inputs["probe"] == {
        "description": "Rehearse-only fault injection for the exercise legs",
        "type": "choice",
        "required": False,
        "default": "none",
        "options": ["none", "break-macos"],
    }
    assert inputs["probe_core_version"] == {
        "description": "Rehearse-only probe core version, tested but never sealed",
        "type": "string",
        "required": False,
        "default": "",
    }


def test_release_concurrency_never_cancels() -> None:
    workflow = load_release_workflow()

    assert workflow["concurrency"] == {
        "group": "release-${{ github.ref }}",
        "cancel-in-progress": False,
    }


def test_release_job_graph_and_mode_gates() -> None:
    workflow = load_release_workflow()
    jobs = workflow["jobs"]

    assert set(jobs) == {
        "identity",
        "build",
        "stash",
        "exercise-legs",
        "exercise",
        "qualify-prepare",
        "qualify-ci",
        "qualify",
        "publish",
        "confirm-install",
        "confirm",
    }
    assert jobs["build"]["needs"] == "identity"
    assert jobs["stash"]["needs"] == ["identity", "build"]
    assert jobs["stash"]["if"] == "${{ inputs.mode == 'release' }}"
    assert jobs["exercise-legs"]["needs"] == ["identity", "build"]
    assert (
        jobs["exercise-legs"]["if"]
        == "${{ inputs.mode == 'release' || inputs.mode == 'rehearse' }}"
    )
    assert jobs["exercise"]["needs"] == ["identity", "exercise-legs"]
    qualify_gate = "${{ inputs.mode == 'release' || inputs.mode == 'rehearse' }}"
    assert jobs["qualify-prepare"]["needs"] == ["identity", "build"]
    assert jobs["qualify-prepare"]["if"] == qualify_gate
    assert jobs["qualify-ci"]["needs"] == "qualify-prepare"
    assert jobs["qualify-ci"]["if"] == qualify_gate
    assert jobs["qualify"]["needs"] == ["qualify-prepare", "qualify-ci"]
    assert (
        jobs["qualify"]["if"]
        == "${{ always() && (inputs.mode == 'release' || inputs.mode == 'rehearse') }}"
    )
    # Qualification never waits for the exercise legs: the qualifier reads
    # completed jobs and the publish gate joins both verdicts later.
    assert "exercise" not in jobs["qualify"]["needs"]
    assert "exercise-legs" not in jobs["qualify"]["needs"]
    assert jobs["publish"]["needs"] == [
        "identity",
        "build",
        "stash",
        "qualify",
        "exercise",
    ]
    assert jobs["publish"]["if"] == (
        "${{ always() && (inputs.mode == 'release' || inputs.mode == 'resume' "
        "|| inputs.mode == 'rehearse') && (inputs.mode != 'release' "
        "|| needs.stash.result == 'success') }}"
    )
    assert jobs["confirm-install"]["needs"] == ["identity", "publish"]
    assert jobs["confirm"]["needs"] == ["identity", "publish", "confirm-install"]


def test_release_confirmation_requires_success_even_on_resume() -> None:
    jobs = load_release_workflow()["jobs"]
    results = ("success", "failure", "skipped", "cancelled")
    for mode, cancelled, publish, install in product(
        ("release", "resume", "rehearse"), (True, False), results, results
    ):
        context: dict[str, object] = {
            "inputs.mode": mode,
            "cancelled()": cancelled,
            "needs.publish.result": publish,
            "needs.confirm-install.result": install,
        }
        run_install = (
            not cancelled and mode in ("release", "resume") and publish == "success"
        )
        run_confirm = run_install and install == "success"
        assert (
            expression_holds(jobs["confirm-install"]["if"], context) is run_install
        ), context
        assert expression_holds(jobs["confirm"]["if"], context) is run_confirm, context


def test_release_resume_never_rebuilds_or_requalifies() -> None:
    workflow = load_release_workflow()
    jobs = workflow["jobs"]

    for name in ("qualify-prepare", "qualify-ci"):
        gate = jobs[name]["if"]
        assert "resume" not in gate
        assert "rehearse" in gate
    assert "resume" not in jobs["qualify"]["if"]
    assert "rehearse" in jobs["qualify"]["if"]
    assert "resume" in jobs["publish"]["if"]
    assert "resume" in jobs["confirm-install"]["if"]
    assert "resume" in jobs["confirm"]["if"]
    assert "rehearse" not in jobs["confirm-install"]["if"]
    assert "rehearse" not in jobs["confirm"]["if"]
    publish_text = job_run_text(jobs["publish"])
    assert "resume requires passing qualification and exercise evidence" in publish_text


def test_release_identity_asserts_source_and_version_match() -> None:
    workflow = load_release_workflow()
    run_text = job_run_text(workflow["jobs"]["identity"])

    assert "refs/tags/v*" in run_text
    assert "rehearse mode requires a branch ref" in run_text
    assert "peels to" in run_text
    assert "pyproject.toml" in run_text
    assert "__version__" in run_text
    assert "GITHUB_OUTPUT" in run_text
    version_command = re.search(
        r'''py_version="\$\(python3 -c '([^']+)'\)"''', run_text
    )
    assert version_command is not None
    compile(version_command.group(1), "release identity version command", "exec")


def test_release_build_checks_dist_set_and_seals() -> None:
    workflow = load_release_workflow()
    run_text = job_run_text(workflow["jobs"]["build"])

    assert "uv build" in run_text
    assert "twine check" in run_text
    assert "exactly one wheel plus one sdist" in run_text
    assert "release_candidate core-files" in run_text
    assert "release_candidate core-suffixes" in run_text
    assert "release_candidate containment" in run_text
    assert "release_candidate seal" in run_text
    assert "release_candidate verify" in run_text
    assert "core_version override is rehearse-only" in run_text
    assert "sase-core-revision.txt" in run_text
    assert run_text.index("release_candidate containment") < run_text.index(
        "release_candidate seal"
    )
    assert "--pin-file sase-core-revision.txt" in run_text
    assert "--core-containment core-containment.json" in run_text
    assert (
        "grep -Eo 'sase-core-rs" not in run_text.split("release_candidate seal", 1)[1]
    )


def test_release_stash_refuses_without_draft_or_rebuild() -> None:
    workflow = load_release_workflow()
    run_text = job_run_text(workflow["jobs"]["stash"])

    assert "is missing or is not a draft" in run_text
    assert "already has a sealed generation" in run_text
    assert "rebuild: true" in run_text
    assert "exactly one wheel plus one sdist" in run_text
    assert "candidate/dist/*.whl" in run_text
    assert "candidate/dist/*.tar.gz" in run_text
    assert "candidate/candidate-manifest.json" in run_text
    assert "candidate/core-files.json" in run_text
    assert "candidate/* --clobber" not in run_text
    assert run_text.index("exactly one wheel plus one sdist") < run_text.index(
        "gh release upload"
    )


def test_release_publish_skips_empty_upload_dir() -> None:
    workflow = load_release_workflow()
    publish = workflow["jobs"]["publish"]
    copy = _named_step(publish, "Copy only the planned uploads")
    upload = _named_step(publish, "Publish the missing files to PyPI")

    assert copy["id"] == "copy"
    assert 'echo "has_uploads=false" >> "$GITHUB_OUTPUT"' in copy["run"]
    assert 'echo "has_uploads=true" >> "$GITHUB_OUTPUT"' in copy["run"]
    assert upload["if"] == (
        "${{ (inputs.mode == 'release' || inputs.mode == 'resume') "
        "&& steps.copy.outputs.has_uploads == 'true' }}"
    )


def test_release_publish_runs_the_promotion_predicate() -> None:
    workflow = load_release_workflow()
    run_text = job_run_text(workflow["jobs"]["publish"])

    assert "release_candidate evaluate" in run_text
    assert "--observations publish-work/observations.json" in run_text
    assert "PUBLISH_MISSING_ASSET" in run_text
    assert "PUBLISH_STASH_MISMATCH" in run_text
    assert "staged digests match the sealed manifest" in run_text


# Keep the contract marker, pytest node IDs, collection order and assertion details.
pytest.register_assert_rewrite("tests._github_actions_release_evidence")
from tests._github_actions_release_evidence import (  # noqa: E402
    test_release_exercise_matrix_covers_os_and_artifact,
    test_release_exercise_refuses_probes_outside_rehearse,
    test_release_exercise_verifies_digests_before_install,
    test_release_exercise_isolates_the_leg_environment,
    test_release_exercise_resolver_uses_the_subcommand,
    test_release_exercise_upgrades_from_previous_on_wheel_legs,
    test_release_exercise_leg_uploads_evidence,
    test_release_exercise_summary_merges_legs_into_one_observation,
    test_release_qualify_prepare_binds_the_sealed_manifest,
    test_release_qualify_ci_calls_published_core,
    test_release_qualify_fetches_scoped_attempt_aware_facts,
    test_release_qualify_treats_fetch_failures_as_typed_red,
    test_release_qualify_persists_red_observations_before_failing,
    test_release_qualify_uploads_the_canonical_asset_filename,
    test_release_qualify_probe_never_qualifies,
    test_release_qualify_exposes_verdict_and_locator,
    test_release_qualify_permissions_scope_the_draft_attach,
    test_release_qualify_mounts_the_sealed_candidate,
)


def test_release_publish_serializes_resumes_and_plans_uploads() -> None:
    workflow = load_release_workflow()
    jobs = workflow["jobs"]
    publish = jobs["publish"]

    assert publish["concurrency"] == {
        "group": "publish-${{ github.ref }}",
        "cancel-in-progress": False,
    }
    assert publish["permissions"] == {"contents": "write", "id-token": "write"}
    assert publish["environment"] == "${{ inputs.mode != 'rehearse' && 'pypi' || '' }}"
    run_text = job_run_text(publish)
    assert "release_candidate publish-plan" in run_text
    assert "release_candidate observe" in run_text
    assert "--kind publication" in run_text
    assert "PUBLISH_CONFLICT" in run_text
    assert "pypa/gh-action-pypi-publish@release/v1" in str(publish["steps"])
    pypi_step = next(
        step
        for step in publish["steps"]
        if step.get("uses", "").startswith("pypa/gh-action-pypi-publish")
    )
    assert pypi_step["with"]["skip-existing"] is False
    assert "attestations" not in str(pypi_step["with"])
    assert "packages-dir" in str(pypi_step["with"])
    assert "verify-only plan" in run_text
    assert "already present on PyPI" in run_text
    assert "publication-observation-run-" in str(publish["steps"])


def test_release_confirm_matrix_proves_the_exact_install() -> None:
    workflow = load_release_workflow()
    jobs = workflow["jobs"]
    legs = jobs["confirm-install"]
    assert legs["permissions"] == {"contents": "write"}

    assert legs["runs-on"] == "${{ matrix.os }}"
    assert legs["strategy"]["fail-fast"] is False
    assert legs["strategy"]["matrix"] == {"os": ["ubuntu-latest", "macos-latest"]}
    run_text = job_run_text(legs)
    assert "sase==${version}" in run_text
    assert "UV_TOOL_DIR=" in run_text
    assert "UV_TOOL_BIN_DIR=" in run_text
    assert "manifest core" in run_text
    assert "sase core health --json" in run_text
    assert "confirm-install-${{ matrix.os }}" in str(legs["steps"])


def _confirm_install_env(tmp_path: Path) -> dict[str, str]:
    work = tmp_path / "confirm-work"
    work.mkdir()
    (work / "candidate-manifest.json").write_text(
        '{"version": "0.18.1", "core_version": "0.42.6"}'
    )
    return {
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_ENV": str(tmp_path / "github-env"),
        "GITHUB_PATH": str(tmp_path / "github-path"),
    }


def test_release_confirm_isolates_uv_and_later_steps(tmp_path: Path) -> None:
    job = load_release_workflow()["jobs"]["confirm-install"]
    install = _named_step(job, "Install the released version from public PyPI")
    write_executable(tmp_path / "uv", "#!/bin/sh\nenv\n")
    result = subprocess.run(
        ["bash", "-c", install["run"]],
        cwd=tmp_path,
        env=_confirm_install_env(tmp_path),
        capture_output=True,
        text=True,
        check=True,
    )
    home = tmp_path / "confirm-home"
    expected = {
        f"HOME={home}",
        f"SASE_HOME={home}",
        f"XDG_CONFIG_HOME={home}/.config",
        f"XDG_DATA_HOME={home}/.local/share",
        f"XDG_CACHE_HOME={home}/.cache",
        f"UV_TOOL_DIR={tmp_path}/confirm-tool-dir",
        f"UV_TOOL_BIN_DIR={tmp_path}/confirm-tool-bin",
        "UV_NO_CACHE=1",
    }
    assert expected.issubset(result.stdout.splitlines())
    assert expected.issubset((tmp_path / "github-env").read_text().splitlines())
    added_path = (tmp_path / "github-path").read_text().strip()
    assert added_path == str(tmp_path / "confirm-tool-bin")


@pytest.mark.parametrize("core", ["0.42.6", "0.42.5", None])
def test_release_confirm_checks_installed_core(
    tmp_path: Path, core: str | None
) -> None:
    job = load_release_workflow()["jobs"]["confirm-install"]
    proof = _named_step(job, "Prove the exact install reports the manifest core")
    # Reduced from the public 0.18.1 wheel's `sase version -j` output.
    packages = [{"name": "sase", "distribution_version": "0.18.1"}]
    if core is not None:
        packages.append({"name": "sase-core-rs", "distribution_version": core})
    payload = json.dumps({"packages": packages, "schema_version": 1})
    write_executable(
        tmp_path / "sase",
        "#!/bin/sh\n"
        'case "$*" in\n'
        f"  'version -j') echo '{payload}' ;;\n"
        "  'core health --json') echo '{}' ;;\n"
        "  *) exit 2 ;;\n"
        "esac\n",
    )
    result = subprocess.run(
        ["bash", "-c", proof["run"]],
        cwd=tmp_path,
        env=_confirm_install_env(tmp_path),
        capture_output=True,
        text=True,
    )
    if core == "0.42.6":
        assert result.returncode == 0, result.stderr
        assert "exact install reports the manifest core 0.42.6" in result.stdout
    else:
        assert result.returncode == 1, result.stderr
        assert f"installed core {core!r} != manifest core '0.42.6'" in result.stdout


def test_release_confirm_installs_the_family_plugins() -> None:
    job = load_release_workflow()["jobs"]["confirm"]
    canary = _named_step(job, "Run the family canary with the exact rule")
    script = canary["run"].replace("\\\n", " ")
    install = next(line for line in script.splitlines() if "uv tool install" in line)
    helper = runpy.run_path(str(REPO_ROOT / "tools" / "check_family_install"))
    assert "sase==${version}" in install
    assert set(re.findall(r"--with (\S+)", install)) == set(
        helper["LOAD_PROOF_PLUGINS"]
    )


def test_release_confirm_never_undrafts_before_every_check() -> None:
    workflow = load_release_workflow()
    jobs = workflow["jobs"]
    confirm = jobs["confirm"]

    assert confirm["concurrency"] == {
        "group": "publish-${{ github.ref }}",
        "cancel-in-progress": False,
    }
    assert confirm["permissions"] == {"contents": "write"}
    run_text = job_run_text(confirm)
    undraft_at = run_text.index('gh release edit "${TAG}" --draft=false --latest')
    assert run_text.index("release_candidate confirm") < undraft_at
    assert run_text.index("check_family_install") < undraft_at
    assert run_text.index("--mode exact") < undraft_at
    assert "confirm-install-" in str(confirm["steps"])
    download = next(
        step
        for step in confirm["steps"]
        if "confirm-install-" in str(step.get("with", ""))
    )
    assert "Poll PyPI until every file confirms" in str(
        [step.get("name", "") for step in confirm["steps"]]
    )
    assert download["name"] == "Require the Linux and macOS install evidence"
    assert "PUBLISH_PARTIAL" in run_text
    assert "PUBLISH_CONFLICT: refusing without un-drafting" in run_text
    assert "bounded wait" in run_text or "CDN lag" in run_text
    assert "--kind confirmation" in run_text
    assert "candidate-gen${generation}-confirmation-run" in run_text
    assert "draft tag" in run_text and "refusing to un-draft" in run_text


def test_release_every_uv_job_installs_uv_first() -> None:
    workflow = load_release_workflow()
    jobs = workflow["jobs"]

    offenders = []
    for name, job in jobs.items():
        if not isinstance(job, dict) or not isinstance(job.get("steps"), list):
            continue
        uv_index = None
        setup_index = None
        for index, step in enumerate(job["steps"]):
            if not isinstance(step, dict):
                continue
            if step.get("uses", "").startswith("astral-sh/setup-uv"):
                setup_index = index if setup_index is None else setup_index
            run = step.get("run")
            if isinstance(run, str) and re.search(r"(?<![\w-])uvx? ", run):
                uv_index = index if uv_index is None else uv_index
        if uv_index is not None and setup_index is None:
            offenders.append(name)
        elif (
            uv_index is not None and setup_index is not None and setup_index > uv_index
        ):
            offenders.append(name)
    assert offenders == [], f"release.yml jobs invoke uv without setup-uv: {offenders}"
