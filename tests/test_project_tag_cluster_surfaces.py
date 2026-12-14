"""History rows, chips, replay, and completion for side-by-side project tags."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

import sase.project_tags.catalog as tag_catalog_module
from sase.history.prompt_metadata import (
    known_workflow_names,
    summarize_prompt_for_list,
    summarize_prompt_for_preview,
)
from sase.project_tags import ProjectTagCatalog, find_project_tag_clusters
from tests._project_fanout_helpers import patch_fanout_catalog
from tests.ace.tui.modals.prompt_history_modal_test_helpers import _item


@pytest.fixture(name="catalog", autouse=True)
def _catalog(monkeypatch: pytest.MonkeyPatch) -> ProjectTagCatalog:
    patch_fanout_catalog(monkeypatch)
    catalog = tag_catalog_module.load_project_tag_catalog()
    monkeypatch.setattr(tag_catalog_module, "_CATALOG_CACHE", ("test", catalog))
    known_workflow_names.cache_clear()
    return catalog


def _accent(catalog: ProjectTagCatalog, name: str) -> str:
    accent = next(target.accent for target in catalog.targets if target.name == name)
    assert accent is not None
    return accent


def test_row_names_every_project() -> None:
    """Names, never directory keys or the alias that was typed."""
    summary = summarize_prompt_for_list("%auto +bob +sase do x")
    assert summary.project_tags == ("+bob-cli", "+sase")
    assert summary.project_ref_display == "+bob-cli +sase"
    assert summary.project_prefix == ""

    preview = summarize_prompt_for_preview("%auto +bob +sase do x")
    assert preview.vcs_tag == "+bob-cli +sase"


def test_single_tag_row_shows_the_project_name_not_its_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase._project_display_labels._display_names",
        lambda *_args: {"gh_bobs-org__bob-cli": "bob-cli"},
    )
    summary = summarize_prompt_for_list("+bob-cli do x")
    assert (summary.project_prefix, summary.project_ref_display) == ("gh:", "bob-cli")
    assert summary.project_tags == ()


def test_row_column_shows_each_tag_in_its_accent(catalog: ProjectTagCatalog) -> None:
    from sase.ace.tui.modals._prompt_history_rows import (
        _PROJECT_COL_WIDTH,
        create_prompt_history_label,
    )

    label = create_prompt_history_label(_item(text="+bob-cli +sase do x"))
    plain = create_prompt_history_label(_item(text="do x"))

    assert "+bob-cli +sase" in label.plain
    styles = {
        label.plain[span.start : span.end]: str(span.style) for span in label.spans
    }
    assert styles["+bob-cli"] == _accent(catalog, "bob-cli")
    assert styles["+sase"] == _accent(catalog, "sase")
    # The grid holds: the prompt column starts where it does for any other row.
    assert label.plain.index("+bob-cli +sase do x") == plain.plain.index("do x")

    crowded = create_prompt_history_label(_item(text="+bob-cli +sase +widgets do x"))
    start = label.plain.index("+bob-cli +sase")
    column = crowded.plain[start : start + _PROJECT_COL_WIDTH]
    assert column == "+bob-cli +2   "

    long_name = create_prompt_history_label(_item(text="+research-artifacts +sase do"))
    assert long_name.plain[start : start + _PROJECT_COL_WIDTH] == "+research-a..."


def test_cancelled_row_keeps_tags_dim() -> None:
    from sase.ace.tui.modals._prompt_history_rows import create_prompt_history_label

    label = create_prompt_history_label(
        _item(text="+bob-cli +sase do x", cancelled=True)
    )
    start = label.plain.index("+bob-cli")
    assert [str(s.style) for s in label.spans if s.start == start] == ["dim italic"]


def test_prompt_list_shows_a_chip_per_project(catalog: ProjectTagCatalog) -> None:
    from sase.history.prompt_catalog import PromptHistoryRecord
    from sase.prompt.cli_list import _hints_text

    record = PromptHistoryRecord(
        id="ph_test",
        text_sha256="",
        text="+bob-cli +sase do x",
        timestamp="260603_000000",
        last_used="260603_000000",
        cancelled=False,
    )
    chips = _hints_text(record)
    assert chips.plain == "+bob-cli +sase"
    assert [str(span.style) for span in chips.spans] == [
        _accent(catalog, "bob-cli"),
        _accent(catalog, "sase"),
    ]


def test_completion_root_is_the_first_project(tmp_path: Path) -> None:
    from sase.ace.tui.widgets.prompt_completion_root import (
        resolve_prompt_completion_base_dir,
    )

    workspaces = {name: tmp_path / name for name in ("gh_bobs-org__bob-cli", "sase")}
    for workspace in workspaces.values():
        workspace.mkdir()
    with (
        patch(
            "sase.macro.loader.get_known_project_workspaces",
            lambda include_states=("enabled",): workspaces,
        ),
        patch("sase.workspace_provider.peek_ref", return_value=None),
    ):
        base_dir = resolve_prompt_completion_base_dir("+bob-cli +sase docs/")
    assert base_dir == str(workspaces["gh_bobs-org__bob-cli"])


def test_monitor_follow_up_keeps_tags_in_the_next_action_inert() -> None:
    """The follow-up's own ref never joins a tag the next action mentions."""
    from sase.macro import find_vcs_workflow_tag_span
    from sase.monitor.followup_prompt import compose_followup_prompt
    from sase.project_tags import find_project_tags
    from tests.monitor._followup_prompt_fixtures import _COMMON

    fields = {**_COMMON, "next_action": "+bob-cli +sase fix the rest"}
    prompt = "#gh:sase\n" + compose_followup_prompt(
        starter_name=None,
        monitor_state="completed",
        exit_code=0,
        elapsed_seconds=97.0,
        timeout_seconds=2700.0,
        **fields,
    )
    assert "+bob-cli +sase fix the rest" in prompt
    assert find_project_tags(prompt) == []
    assert find_project_tag_clusters(prompt) == ()
    assert find_vcs_workflow_tag_span(prompt) == (0, len("#gh:sase"))
