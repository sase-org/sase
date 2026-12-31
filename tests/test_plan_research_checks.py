"""Research checks on tales and epics, against real project and Git state."""

from __future__ import annotations

from collections.abc import Iterator
import json
from pathlib import Path
import shutil

import pytest

from sase.ace.tui.modals.plan_approval_legend import resolve_research_preview_payload
from sase.artifact_cli.read import handle_read
from sase.bead.attachments.remote_visibility import set_remote_visibility_prober
from sase.core.paths import sase_projects_dir
from sase.linked_repos import hidden_sidecar_clone_dir, sidecar_repo_clone_dir
from sase.main import plan_command_handler
from sase.main._plan_propose_validation import (
    formatted_plan_failure,
    validate_plan_text,
)
from sase.main.plan_validate_handler import handle_plan_validate_command
from sase.sdd.plan_validate import PlanDiagnostic, PlanValidationResult
from sase.sdd.store import write_sdd_store_record
from tests._plan_validate_helpers import VALID_EPIC, VALID_TALE
from tests.main.parser_cli_helpers import parse_sase_args
from tests.main.test_artifact_project_query import (
    _ATLAS,
    _ORBIT,
    _REF,
    _args,
    _project,
    _report,
)
from tests._conftest_environment import redirect_sase_home
from tests.plan_command_handler_helpers import clear_bead_work_association_env
from tests.plan_validation_helpers import VALID_LEGEND_PLAN

_WHY = "Sets the takeover rules"
_TIERS = {"tale": VALID_TALE, "epic": VALID_EPIC}
_GONE = "research:202608/gone.md"


def _plan(tier: str, *refs: str) -> str:
    entries = "".join(f"  - ref: {ref}\n    why: {_WHY}\n" for ref in refs)
    return _TIERS[tier].replace("goal:", f"research:\n{entries}goal:", 1)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """One agent's workspace of atlas, whose report is only on the remote."""
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    clear_bead_work_association_env(monkeypatch)
    primary = _project(tmp_path, "atlas", _ATLAS)
    _use_remotes(tmp_path, primary, plans=tmp_path / "plans.git")
    root = tmp_path / "atlas_2"
    marker = root / ".sase" / "checkout.json"
    marker.parent.mkdir(parents=True)
    marker.write_text(
        json.dumps(
            {
                "project_name": "atlas",
                "project_key": _ATLAS,
                "workspace_num": 2,
                "primary_workspace_dir": str(primary),
            }
        ),
        encoding="utf-8",
    )
    artifacts = sase_projects_dir() / _ATLAS / "artifacts" / "ace-run" / "20261230"
    artifacts.mkdir(parents=True)
    monkeypatch.chdir(root)
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setenv("SASE_AGENT_WORKSPACE_NUM", "2")
    monkeypatch.setenv("SASE_AGENT_NAME", "planner")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    set_remote_visibility_prober(lambda _url: "public")
    yield root
    set_remote_visibility_prober(None)


def _use_remotes(tmp_path: Path, primary: Path, *, plans: Path) -> None:
    write_sdd_store_record(
        primary,
        {
            "schema_version": 2,
            "storage": "sidecar_repos",
            "provider": "github",
            "sidecars": {
                role: {"repo": f"example/atlas--{role}", "remote_url": str(remote)}
                for role, remote in {
                    "plans": plans,
                    "research": tmp_path / "atlas.git",
                }.items()
            },
        },
    )


def _artifacts_dir() -> str:
    import os

    return os.environ["SASE_ARTIFACTS_DIR"]


def _check(tier: str, *refs: str) -> PlanValidationResult:
    return validate_plan_text(_plan(tier, *refs), tier, _artifacts_dir())


def _only(result: PlanValidationResult) -> PlanDiagnostic:
    [diagnostic] = result.diagnostics
    return diagnostic


def _probe(plans: str, research: str) -> None:
    set_remote_visibility_prober(
        lambda url: plans if url.endswith("plans.git") else research
    )


@pytest.mark.parametrize("tier", _TIERS)
def test_read_report_in_the_hidden_clone_passes(project: Path, tier: str) -> None:
    assert handle_read(_args()) == 0
    assert not Path(sidecar_repo_clone_dir(project, "research")).exists()

    result = _check(tier, _REF)

    assert result.ok and result.diagnostics == ()
    assert result.plan is not None
    assert result.plan.research == (_REF,)
    assert result.plan.research_entries == ((_REF, _WHY),)


@pytest.mark.parametrize("inside", [True, False])
def test_reviewer_can_preview_a_report_that_no_checkout_has(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, inside: bool
) -> None:
    if not inside:
        monkeypatch.chdir(tmp_path)

    payload = resolve_research_preview_payload(
        _REF,
        plan_file=str(tmp_path / "gate" / "plan.md"),
        action_data={
            "agent_project_file": str(sase_projects_dir() / _ATLAS / f"{_ATLAS}.sase")
        },
    )

    assert payload is not None
    assert payload.reference == _REF
    assert payload.content.startswith("# atlas")
    assert not Path(sidecar_repo_clone_dir(project, "research")).exists()


@pytest.mark.parametrize("tier", _TIERS)
def test_unread_report_warns_and_keeps_the_plan(project: Path, tier: str) -> None:
    result = _check(tier, _REF)

    assert result.ok and result.plan is not None
    diagnostic = _only(result)
    assert diagnostic.code == "research-unread" and not diagnostic.is_error
    assert f'sase artifact read {_REF} "<why>"' in diagnostic.message


@pytest.mark.parametrize("tier", _TIERS)
def test_missing_report_names_the_fix_and_its_line(project: Path, tier: str) -> None:
    assert handle_read(_args()) == 0
    result = _check(tier, _REF, _GONE)

    assert not result.ok and result.plan is None
    diagnostic = _only(result)
    assert (diagnostic.code, diagnostic.field_path) == (
        "research-missing",
        "research[1]",
    )
    assert "Correct the path or remove the entry" in diagnostic.message
    assert f"sase artifact read -p <project> {_GONE}" in diagnostic.message
    assert diagnostic.line is not None
    source = _plan(tier, _REF, _GONE).splitlines()
    assert source[diagnostic.line - 1] == f"  - ref: {_GONE}"


@pytest.mark.parametrize("tier", _TIERS)
def test_another_projects_report_names_that_project(
    project: Path, tmp_path: Path, tier: str
) -> None:
    _project(tmp_path, "orbit", _ORBIT)
    ref = "research:202608/orbit_only.md"
    # Orbit's report has a path that atlas doesn't have.
    hidden = Path(hidden_sidecar_clone_dir(_ORBIT, "research"))
    assert handle_read(_args("orbit")) == 0
    shutil.copy(hidden / "202608/report.md", hidden / "202608/orbit_only.md")
    assert handle_read(_args("orbit", ref)) == 0

    diagnostic = _only(_check(tier, ref))

    assert diagnostic.code == "research-missing" and diagnostic.is_error
    assert "belongs to project orbit" in diagnostic.message
    assert f'`sase artifact read -p orbit {ref} "<why>"`' in diagnostic.message


@pytest.mark.parametrize("tier", _TIERS)
@pytest.mark.parametrize("ref", [_REF, _GONE])
def test_private_report_in_a_public_plan_is_refused_without_its_name(
    project: Path, tier: str, ref: str
) -> None:
    _probe(plans="public", research="private")

    result = _check(tier, ref)

    assert not result.ok
    diagnostic = _only(result)
    assert diagnostic.code == "research-private" and diagnostic.is_error
    assert Path(ref).name not in diagnostic.message


@pytest.mark.parametrize("tier", _TIERS)
@pytest.mark.parametrize(
    ("plans", "research", "codes"),
    [
        ("private", "private", []),
        ("private", "unknown", []),
        ("unknown", "public", []),
        ("unknown", "private", ["research-unchecked"]),
        ("public", "unknown", ["research-unchecked"]),
    ],
)
def test_unverified_visibility_warns(
    project: Path, tier: str, plans: str, research: str, codes: list[str]
) -> None:
    assert handle_read(_args()) == 0
    _probe(plans, research)

    result = _check(tier, _REF)

    assert result.ok
    assert [diagnostic.code for diagnostic in result.diagnostics] == codes


@pytest.mark.parametrize("tier", _TIERS)
def test_offline_clone_warns_instead_of_calling_it_missing(
    project: Path, tmp_path: Path, tier: str
) -> None:
    (tmp_path / "atlas.git").rename(tmp_path / "offline.git")

    result = _check(tier, _REF)

    assert result.ok
    diagnostic = _only(result)
    assert diagnostic.code == "research-unchecked" and not diagnostic.is_error
    assert "could not check that research[0] exists" in diagnostic.message


@pytest.mark.parametrize("tier", _TIERS)
def test_report_written_in_this_effort_needs_no_read(project: Path, tier: str) -> None:
    from tests.sdd_store._helpers import git

    clone = Path(sidecar_repo_clone_dir(project, "research"))
    clone.mkdir(parents=True)
    git(["init", "-q"], clone)
    _report(clone, "draft")

    assert _check(tier, _REF).diagnostics == ()


@pytest.mark.parametrize("tier", _TIERS)
def test_repo_relative_file_must_exist(project: Path, tier: str) -> None:
    (project / "notes.md").write_text("# Notes\n", encoding="utf-8")
    _probe(plans="private", research="private")

    assert _check(tier, "notes.md").diagnostics == ()
    assert _only(_check(tier, "gone.md")).code == "research-missing"


def test_legend_finds_hidden_reports_and_keeps_its_strict_codes(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "sase.sdd._plan_research_legend._is_registered_kind", lambda _kind, _root: True
    )

    def codes(ref: str) -> list[str]:
        text = VALID_LEGEND_PLAN
        old = next(li for li in text.splitlines() if li.startswith("research:"))
        text = text.replace(old, f"research: {ref}")
        result = validate_plan_text(text, "legend", _artifacts_dir())
        assert result.ok is not bool(result.diagnostics)
        return [diagnostic.code for diagnostic in result.diagnostics]

    assert codes(_REF) == ["legend-research-unread"]
    assert codes(_GONE) == ["legend-research-unresolved"]
    assert handle_read(_args()) == 0
    # Only tales and epics check who can see the report.
    _probe(plans="public", research="private")
    assert codes(_REF) == []


def _validate(path: Path, *flags: str) -> int:
    args = parse_sase_args(["plan", "validate", str(path), *flags])
    with pytest.raises(SystemExit) as excinfo:
        handle_plan_validate_command(args)
    return int(excinfo.value.code or 0)


@pytest.mark.parametrize("tier", _TIERS)
def test_validate_checks_research_only_inside_an_agent(
    project: Path,
    tier: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    unread, missing = project / "unread.md", project / "missing.md"
    unread.write_text(_plan(tier, _REF), encoding="utf-8")
    missing.write_text(_plan(tier, _GONE), encoding="utf-8")

    assert _validate(unread, "--json") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    [diagnostic] = payload["diagnostics"]
    assert (diagnostic["severity"], diagnostic["code"]) == (
        "warning",
        "research-unread",
    )
    assert _validate(missing) == 1
    assert "research-missing" in capsys.readouterr().err

    monkeypatch.delenv("SASE_AGENT")
    monkeypatch.delenv("SASE_ARTIFACTS_DIR")
    assert _validate(missing) == 0


def _reminder(
    path: Path, content: str, capsys: pytest.CaptureFixture[str], *flags: str
) -> str:
    """Validate *content* and return the printed reminder, or an empty string."""
    path.write_text(content, encoding="utf-8")
    capsys.readouterr()
    assert _validate(path, *flags) == 0
    _result, found, reminder = capsys.readouterr().out.partition("RESEARCH · ")
    return found + reminder


@pytest.mark.parametrize("tier", _TIERS)
def test_validate_reminds_a_planner_who_read_a_report(
    project: Path, tier: str, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = project / "plan.md"
    assert _reminder(plan, _TIERS[tier], capsys) == ""
    assert handle_read(_args()) == 0

    assert _reminder(plan, _TIERS[tier], capsys) == (
        "RESEARCH · none named in this plan\n"
        "  You read 1 report this session. If it shaped the plan, add:\n"
        "\n"
        "    research:\n"
        f"      - ref: {_REF}\n"
        "        why: <what this plan takes from it>\n"
        "\n"
        "  Leave it out if you only checked a fact.\n"
    )
    assert _reminder(plan, _plan(tier, _REF), capsys) == ""
    assert _reminder(plan, _TIERS[tier], capsys, "--quiet") == ""


def test_reminder_is_part_of_the_one_json_document(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = project / "plan.md"
    plan.write_text(VALID_TALE, encoding="utf-8")
    assert _validate(plan, "--json") == 0
    assert "research_reminder" not in json.loads(capsys.readouterr().out)
    assert handle_read(_args()) == 0
    capsys.readouterr()

    assert _validate(plan, "--json") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["diagnostics"] == []
    assert payload["research_reminder"]["reports"] == [_REF]
    assert payload["research_reminder"]["text"].startswith("RESEARCH · none named")

    assert _validate(plan, "--json", "--quiet") == 0
    assert "research_reminder" not in json.loads(capsys.readouterr().out)


def test_reminder_keeps_a_failed_validation_failing(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert handle_read(_args()) == 0
    plan = project / "plan.md"
    plan.write_text(VALID_TALE.replace("size: small\n", ""), encoding="utf-8")
    capsys.readouterr()

    assert _validate(plan) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and "RESEARCH · none named" in captured.err


def test_reminder_finds_reports_named_in_the_body(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = project / "plan.md"
    named = _reminder(plan, f"{VALID_TALE}\nSee `{_REF}` and `{_GONE}`.\n", capsys)

    assert "This plan's body names 1 report. If it shaped the plan, add:" in named
    assert _REF in named and _GONE not in named


def test_reminder_lists_at_most_five_reports(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clone = Path(sidecar_repo_clone_dir(project, "research"))
    refs = [f"research:202608/r{index}.md" for index in range(6)]
    for ref in refs:
        path = clone / ref.removeprefix("research:")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# Report\n", encoding="utf-8")
    assert handle_read(_args(ref=refs[0])) == 0

    text = _reminder(project / "plan.md", VALID_TALE + "\n".join(refs), capsys)

    assert "You read 1 report this session, and this plan's body names 5 more" in text
    assert "(showing 5 of 6)" in text
    assert [line.split()[-1] for line in text.splitlines() if "- ref:" in line] == (
        refs[:5]
    )


def test_reminder_skips_reports_the_plan_cannot_or_need_not_name(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = project / "plan.md"
    _project(tmp_path, "orbit", _ORBIT)
    assert handle_read(_args("orbit")) == 0
    assert _reminder(plan, VALID_TALE, capsys) == ""

    assert handle_read(_args()) == 0
    link = (
        f"links:\n  - ref: {_REF}\n    relation: derives-from\n    description: Why\n"
    )
    linked = VALID_TALE.replace("size:", f"{link}size:", 1)
    assert _reminder(plan, linked, capsys) == ""

    _probe(plans="public", research="private")
    assert _reminder(plan, VALID_TALE, capsys) == ""
    _probe(plans="public", research="public")
    assert _reminder(plan, VALID_TALE, capsys) != ""

    monkeypatch.setenv("SASE_AGENT_NAME", "someone-else")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", f"{_artifacts_dir()}1")
    assert _reminder(plan, VALID_TALE, capsys) == ""

    monkeypatch.setenv("SASE_AGENT_NAME", "planner")
    assert _reminder(plan, VALID_TALE, capsys) != ""
    monkeypatch.delenv("SASE_AGENT")
    monkeypatch.delenv("SASE_ARTIFACTS_DIR")
    assert _reminder(plan, VALID_TALE, capsys) == ""


def test_propose_prints_warnings_and_still_stages(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        "sase.file_references.format_with_prettier", lambda content: content
    )
    draft = project / "draft.md"
    draft.write_text(_plan("tale", _REF), encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        plan_command_handler.handle_plan_propose_command(str(draft))

    captured = capsys.readouterr()
    assert excinfo.value.code == 0, captured.err
    assert "Staged plan proposal" in captured.out
    assert "warning [research-unread]" in captured.err


def test_formatting_may_not_change_the_research() -> None:
    authored = validate_plan_text(_plan("tale", _REF), "tale", "", check_research=False)
    changed = _plan("tale", _REF).replace(_WHY, "Something else")

    assert formatted_plan_failure(authored, _plan("tale", _REF), "tale", "") is None
    failure = formatted_plan_failure(authored, changed, "tale", "")
    assert failure is not None and "research entries changed" in failure
