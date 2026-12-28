"""Configure and Review interaction coverage for the New Project wizard."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from textual.widgets import Button, Input, OptionList

from sase import workspace_provider
from sase.ace.testing.wait import wait_for
from sase.ace.tui.proc_observer import ObservedProc
from sase.core.time import local_now
from sase.ace.tui.modals.new_project_configure import NewProjectConfigure
from sase.ace.tui.modals.new_project_configure_model import (
    ConfigureDraft,
    IdentityCheck,
)
from sase.ace.tui.modals.new_project_modal import NewProjectModal
from sase.ace.tui.modals.new_project_review import (
    NewProjectReview,
    _check_argv,
    _run_check,
)
from sase.ace.tui.modals.new_project_review_model import apply_submission
from sase.ace.tui.modals.new_project_source import NewProjectSource
from tests.project_onboarding._apply_test_support import KEY, FakeGh, fake_gh
from tests.ace.tui.modals._new_project_source_helpers import (
    ModalApp,
    inputs,
    parsed,
    provider,
)


__all__ = ["fake_gh"]


class _WizardApp(ModalApp):
    CSS_PATH = Path(__file__).parents[4] / "src/sase/ace/tui/styles.tcss"

    def __init__(self) -> None:
        super().__init__()
        self.submit_calls: list[tuple[Any, dict[str, Any]]] = []
        self.submit_result: ObservedProc | None = ObservedProc(
            proc_id="add-1",
            proc_type="project.add",
            cl_name="",
            project_file="",
            status="running",
            message="running",
            started_at=local_now(),
        )

    def _submit_durable_proc(self, argv: Any, **kwargs: Any) -> ObservedProc | None:
        self.submit_calls.append((argv, kwargs))
        return self.submit_result


def _document(name: str = "new", *, blocked: bool = False) -> dict[str, Any]:
    document: dict[str, Any] = {
        "schema_version": 1,
        "kind": "project_onboarding_plan",
        "mode": "add",
        "status": "ready",
        "intent_fingerprint": "a" * 64,
        "provider": {"workflow_type": "gh", "display": "GitHub"},
        "target": {
            "ref": "sase-org/new",
            "identity_key": "github.com/sase-org/new",
            "checkout_dir": "/tmp/new",
            "visibility": "private",
        },
        "project": {"key": "gh_sase-org__new", "accent": "#B9589C"},
        "setup": {
            "enabled": True,
            "code": "unmanaged_can_push",
            "reason": "Recommended",
        },
        "steps": [
            {
                "id": "checkout",
                "operation": "create",
                "state": "pending",
                "label": "Clone and register",
                "detail": "/tmp/new",
            }
        ],
        "warnings": [],
        "blockers": [],
        "apply_argv": [
            "sase",
            "project",
            "add",
            "sase-org/new",
            "--name",
            name,
            "--yes",
            "--json",
        ],
    }
    if blocked:
        document["status"] = "blocked"
        document["blockers"] = [
            {"message": "Checkout is occupied", "hint": "Choose another path."}
        ]
    return document


def _select_suggested(modal: NewProjectModal) -> None:
    source = modal.query_one(NewProjectSource)
    row = next(row for row in source._rows.values() if row.group == "suggested")
    options = source.query_one(OptionList)
    index = next(
        index
        for index in range(options.option_count)
        if options.get_option_at_index(index).id == row.row_id
    )
    options.highlighted = index
    source.choose_highlighted()


async def _tab_to_review(pilot: Any, modal: NewProjectModal) -> None:
    button = modal.query_one("#new-project-configure-review", Button)
    for _ in range(12):
        if modal.screen.focused is button:
            break
        await pilot.press("tab")
    assert modal.screen.focused is button


def _patch_fast_preview(monkeypatch: pytest.MonkeyPatch) -> None:
    def preview(self: NewProjectModal) -> None:
        self._preview_generation += 1
        draft = self._state.draft
        assert draft is not None
        self._local_plan = _document(draft.name)
        self._local_plan_draft = draft
        self.query_one(NewProjectConfigure).apply_preview(
            self._local_plan, IdentityCheck("unique", "")
        )

    monkeypatch.setattr(NewProjectModal, "_schedule_local_preview", preview)


def _make_add_flow(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, NewProjectModal]:
    # Keep the simulated Add flow offline, including background discovery.
    monkeypatch.setattr(workspace_provider, "probe_repo", lambda *_: None)
    monkeypatch.setattr(workspace_provider, "describe_repo_creation", lambda *_: None)
    monkeypatch.setattr(
        workspace_provider,
        "parse_repo_ref",
        lambda workflow_type, ref: (
            parsed(workflow_type, ref) if ref == "sase-org/new" else None
        ),
    )
    _patch_fast_preview(monkeypatch)
    modal = NewProjectModal(
        provider_metadata=(provider("gh", "GitHub"),),
        candidate_inputs={"gh": inputs()},
    )
    app = _WizardApp()
    return app, modal


async def test_configure_keeps_draft_when_going_back_and_ignores_printable_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, modal = _make_add_flow(monkeypatch)
    async with app.run_test(size=(120, 40)) as pilot:
        app.push_screen(modal)
        await pilot.pause()
        _select_suggested(modal)
        await pilot.pause()
        assert modal._state.stage == "configure"
        configure = modal.query_one(NewProjectConfigure)
        name = configure.query_one("#new-project-configure-name", Input)
        name.value = "renamed"
        await wait_for(
            pilot,
            lambda: (
                modal._state.draft is not None
                and modal._state.draft.name == "renamed"
                and modal._local_plan_draft == modal._state.draft
                and not configure.query_one(
                    "#new-project-configure-review", Button
                ).disabled
            ),
        )
        assert modal._state.draft is not None
        assert modal._state.draft.name == "renamed"

        await pilot.press("b")
        await pilot.pause()
        assert modal._state.stage == "configure"
        assert name.value != "renamed"

        name.value = "renamed"
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert modal._state.stage == "configure"
        assert modal.screen.focused is not name
        await pilot.press("escape")
        await pilot.pause()
        assert modal._state.stage == "source"

        _select_suggested(modal)
        await pilot.pause()
        assert modal._state.stage == "configure"
        assert modal._state.draft is not None
        assert modal._state.draft.name == "renamed"


async def test_review_back_restores_draft_and_y_stores_model_submission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, modal = _make_add_flow(monkeypatch)
    monkeypatch.setattr(
        NewProjectReview,
        "start_check",
        lambda self, _document: self.show_document(_document),
    )
    async with app.run_test(size=(120, 40)) as pilot:
        app.push_screen(modal)
        await pilot.pause()
        _select_suggested(modal)
        await pilot.pause()
        configure = modal.query_one(NewProjectConfigure)
        name = configure.query_one("#new-project-configure-name", Input)
        name.value = "renamed"
        await wait_for(
            pilot,
            lambda: (
                modal._state.draft is not None
                and modal._state.draft.name == "renamed"
                and modal._local_plan_draft == modal._state.draft
                and not configure.query_one(
                    "#new-project-configure-review", Button
                ).disabled
            ),
        )
        review_button = configure.query_one("#new-project-configure-review", Button)
        assert not review_button.disabled
        await _tab_to_review(pilot, modal)
        await pilot.press("enter")
        await pilot.pause()
        assert modal._state.stage == "review"

        await pilot.press("b")
        await pilot.pause()
        assert modal._state.stage == "configure"
        assert modal._state.draft is not None
        assert modal._state.draft.name == "renamed"
        assert modal._local_plan
        assert modal._state.draft == modal._local_plan_draft
        assert not configure.query_one("#new-project-configure-review", Button).disabled

        await _tab_to_review(pilot, modal)
        await pilot.press("enter")
        await pilot.pause()
        assert modal._state.stage == "review"
        await pilot.press("y")
        await pilot.pause()
        assert modal._state.stage == "progress"
        assert modal._apply_submission == apply_submission(_document("renamed"))


async def test_blocked_review_cannot_confirm(monkeypatch: pytest.MonkeyPatch) -> None:
    app, modal = _make_add_flow(monkeypatch)
    monkeypatch.setattr(
        NewProjectReview,
        "start_check",
        lambda self, _plan: self.show_document(_document("new", blocked=True)),
    )
    async with app.run_test(size=(120, 40)) as pilot:
        app.push_screen(modal)
        await pilot.pause()
        _select_suggested(modal)
        await pilot.pause()
        await _tab_to_review(pilot, modal)
        await pilot.press("enter")
        await pilot.pause()
        review = modal.query_one(NewProjectReview)
        assert review.query_one("#new-project-review-confirm", Button).disabled
        assert (
            modal.query_one("#new-project-stages").current == "new-project-review-stage"
        )
        assert modal.screen.focused.id == "new-project-review-back"
        await pilot.press("y")
        await pilot.pause()
        assert modal._state.stage == "review"
        assert modal._apply_submission is None


async def test_local_preview_ignores_stale_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, modal = _make_add_flow(monkeypatch)
    monkeypatch.setattr(
        "sase.ace.tui.modals.new_project_configure_flow.plan_configure_display",
        lambda _target, draft, _facts: _document(draft.name),
    )
    async with app.run_test(size=(120, 40)) as pilot:
        app.push_screen(modal)
        await pilot.pause()
        _select_suggested(modal)
        await pilot.pause()
        row = modal._state.selected
        assert row is not None
        modal._preview_generation += 1
        newest_generation = modal._preview_generation
        newest = ConfigureDraft(name="latest")
        modal._state.set_draft(newest)
        configure = modal.query_one(NewProjectConfigure)
        configure.set_source(row, newest)
        workflow_type = modal._state.workflow_type
        facts = dict(modal._observed_facts)

        await modal._build_local_preview(
            newest_generation - 1,
            row.row_id,
            workflow_type,
            dict(modal._active_target),
            facts,
            ConfigureDraft(name="stale"),
        )
        assert modal._local_plan.get("apply_argv") == _document("new")["apply_argv"]

        await modal._build_local_preview(
            newest_generation,
            row.row_id,
            workflow_type,
            dict(modal._active_target),
            facts,
            newest,
        )
        assert modal._local_plan.get("apply_argv") == _document("latest")["apply_argv"]


def test_review_check_argv_and_return_code_one_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document = _document()
    argv = _check_argv(document)
    assert argv == [
        "sase",
        "project",
        "add",
        "sase-org/new",
        "--name",
        "new",
        "--check",
        "--json",
    ]

    class Reporter:
        def log(self, _message: str) -> None:
            pass

    captured: dict[str, Any] = {}

    def _fake_run(run_argv: Any, **kwargs: Any) -> Any:
        captured["argv"] = list(run_argv)
        captured["kwargs"] = kwargs
        return type(
            "Result",
            (),
            {"returncode": 1, "stdout": '{"status":"blocked"}', "stderr": ""},
        )()

    monkeypatch.setattr(
        "sase.ace.tui.modals.new_project_review.run_noninteractive",
        _fake_run,
    )
    result = _run_check(argv, "/tmp", 10, Reporter())  # type: ignore[arg-type]
    assert result.success
    assert result.payload == {"status": "blocked"}
    env = captured["kwargs"]["env"]
    assert env["GH_PROMPT_DISABLED"] == "1"
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert captured["kwargs"]["timeout"] == 10


async def test_configured_draft_through_review_and_durable_apply(
    fake_gh: FakeGh,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.config import core
    from sase.project_onboarding.configured import AddRepoResolver
    from sase.main import project_handler_add as add
    from sase.main.parser import create_parser
    from sase.ops.models import DurableOperationRequest
    from sase.main.project_handler import get_project_record

    monkeypatch.setattr(core, "CONFIG_DIR", tmp_path)
    fake_gh.sase_managed = True
    config = tmp_path / "sase.yml"
    config.write_text("projects: {fleet: {repo: 'sase-org/bob', aliases: [network]}}\n")
    candidates = inputs()
    candidates.remote[0].update(
        identity_key="github.com/sase-org/bob",
        ref="sase-org/bob",
        display="sase-org/bob",
        name="bob",
    )
    monkeypatch.setattr(workspace_provider, "describe_repo_creation", lambda *_: None)
    modal = NewProjectModal(
        provider_metadata=(provider("gh", "GitHub"),),
        candidate_inputs={"gh": candidates},
        add_resolver=AddRepoResolver.load(),
    )
    app = _WizardApp()
    async with app.run_test(size=(120, 40)) as pilot:
        app.push_screen(modal)
        await pilot.pause()
        _select_suggested(modal)
        await pilot.pause()
        await wait_for(pilot, lambda: bool(modal._local_plan))
        assert modal._state.draft == ConfigureDraft(name="fleet", aliases=("network",))
        document = modal._local_plan
        check_argv = _check_argv(document)
        parser = create_parser(only="project")
        check = parser.parse_args(check_argv[check_argv.index("project") :])
        request = add._request_from_args(check)
        reviewed = add.build_plan_document(request)
        submission = apply_submission(reviewed)
        assert request["requested"] == submission.request["requested"]
        assert (
            request["target"]["identity_key"]
            == submission.request["target"]["identity_key"]
        )
        config.write_text(
            "projects: {later: {repo: 'sase-org/bob', aliases: [unreviewed]}}\n"
        )
        monkeypatch.setattr(
            add, "resolve_request_path", lambda *a, **kw: tmp_path / "request"
        )
        monkeypatch.setattr(
            add,
            "load_request",
            lambda *a, **kw: DurableOperationRequest(
                operation="project.add",
                payload=submission.request,
            ),
        )
        durable = add._request_from_args(parser.parse_args(submission.argv[1:]))
        assert durable["requested"] == request["requested"]
        assert durable["requested"]["name"] == "fleet"
        assert durable["requested"]["aliases"] == ["network"]
    result = add.apply_plan(durable, plan=reviewed, emit=lambda _: None)
    assert result["status"] == "ok", result
    registered = get_project_record(KEY)
    assert registered.display_name == "fleet"
    assert registered.aliases == ["network"]
