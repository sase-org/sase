"""Tests for the panel-local annotated hint document cache."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from sase.ace.tui.models._agent_tree import project_clan_tree
from sase.ace.tui.models.fold_state import FoldLevel
from sase.ace.tui.util.lazy_syntax import CachedRenderable
from sase.ace.tui.widgets.prompt_panel._agent_display_header_summary import (
    cache_detail_header_summary,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_state import (
    DetailHeaderSummary,
)
from sase.ace.tui.widgets.prompt_panel._artifact_files import ArtifactFilePath

from ._agent_display_clan_helpers import make_clan_agent
from ._agent_display_clan_hints_shared import fold_app
from ._agent_display_helpers import (
    FakePromptPanel,
    make_agent,
    make_artifact_agent,
    plain_of,
)


def test_repeat_hint_render_reuses_result_and_renderable(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    agent = make_artifact_agent(
        tmp_path,
        status="DONE",
        workspace_dir=str(workspace),
    )
    Path(agent.response_path or "").write_text(
        "Open src/reused.py\n",
        encoding="utf-8",
    )
    panel = FakePromptPanel()
    cache_detail_header_summary(panel, agent, DetailHeaderSummary())

    first = panel.update_display_with_hints(agent)
    first_renderable = panel.captured[-1]
    second = panel.update_display_with_hints(agent)

    assert first is second
    assert panel.captured[-1] is first_renderable
    from rich.console import Group
    from sase.ace.tui.widgets.decks.card_part import CardPart

    assert isinstance(first_renderable, Group)
    assert any(isinstance(c, CardPart) for c in first_renderable.renderables)
    assert first.file_hints == {
        1: str(workspace / "src/raw.py"),
        2: str(workspace / "src/reused.py"),
    }
    assert panel.hint_document_is_current(agent)


def test_equal_header_enrichment_keeps_hint_document_current(tmp_path: Path) -> None:
    agent = make_artifact_agent(tmp_path, status="DONE")
    panel = FakePromptPanel()
    cache_detail_header_summary(panel, agent, DetailHeaderSummary())
    panel.update_display_with_hints(agent)

    cache_detail_header_summary(panel, agent, DetailHeaderSummary())

    assert panel.hint_document_is_current(agent)


def test_changed_header_enrichment_invalidates_hint_document(tmp_path: Path) -> None:
    agent = make_artifact_agent(tmp_path, status="DONE")
    panel = FakePromptPanel()
    cache_detail_header_summary(panel, agent, DetailHeaderSummary())
    panel.update_display_with_hints(agent)

    cache_detail_header_summary(
        panel,
        agent,
        DetailHeaderSummary(
            artifact_file_paths=[
                ArtifactFilePath("new-artifact.txt", "/tmp/new-artifact.txt")
            ]
        ),
    )

    assert not panel.hint_document_is_current(agent)


def test_changed_reply_invalidates_hint_document_and_mappings(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    agent = make_artifact_agent(
        tmp_path,
        status="DONE",
        workspace_dir=str(workspace),
    )
    response_path = Path(agent.response_path or "")
    response_path.write_text("Open src/first.py\n", encoding="utf-8")
    panel = FakePromptPanel()
    cache_detail_header_summary(panel, agent, DetailHeaderSummary())

    first = panel.update_display_with_hints(agent)
    first_renderable = panel.captured[-1]
    response_path.write_text(
        "Open src/second-and-longer.py\n",
        encoding="utf-8",
    )
    second = panel.update_display_with_hints(agent)

    assert second is not first
    assert panel.captured[-1] is not first_renderable
    assert str(workspace / "src/first.py") not in second.file_hints.values()
    assert str(workspace / "src/second-and-longer.py") in second.file_hints.values()
    assert "[2] src/second-and-longer.py" in plain_of(panel.captured[-1])


def test_attempt_pinned_number_isolated_in_hint_cache(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    agent = make_artifact_agent(
        tmp_path,
        status="DONE",
        workspace_dir=str(workspace),
    )
    panel = FakePromptPanel()
    cache_detail_header_summary(panel, agent, DetailHeaderSummary())

    panel.attempt_pinned_number = None
    unpinned = panel.update_display_with_hints(agent)
    unpinned_renderable = panel.captured[-1]
    panel.attempt_pinned_number = 1
    pinned = panel.update_display_with_hints(agent)

    assert pinned is not unpinned
    assert panel.captured[-1] is not unpinned_renderable


def test_identity_header_hints_flip_invalidates_hint_cache(tmp_path: Path) -> None:
    from sase.ace.tui.widgets.prompt_panel._agent_display_hint_cache import (
        agent_hint_render_cache_key,
    )

    agent = make_artifact_agent(tmp_path, status="DONE")
    panel = FakePromptPanel()
    cache_detail_header_summary(panel, agent, DetailHeaderSummary())
    first = panel.update_display_with_hints(agent)
    assert panel.hint_document_is_current(agent)

    enabled_key = agent_hint_render_cache_key(panel, agent)
    assert enabled_key.identity_header_hints is True
    panel.identity_header_hints_enabled = False  # type: ignore[attr-defined]
    disabled_key = agent_hint_render_cache_key(panel, agent)
    assert disabled_key.identity_header_hints is False
    assert disabled_key != enabled_key
    assert not panel.hint_document_is_current(agent)

    second = panel.update_display_with_hints(agent)
    assert second is not first
    assert panel.hint_document_is_current(agent)


@pytest.mark.parametrize("nested", [False, True])
def test_member_limit_change_replaces_the_cached_clan_member_list(
    nested: bool,
) -> None:
    root = make_clan_agent(
        "research.one", status="QUEUED", start=datetime(2026, 12, 30, 12, 0)
    )
    rows = [root]
    member = root
    if nested:
        root.agent_session = "research.one"
        root.agent_session_role = "root"
        member = make_clan_agent(
            "research.one--code",
            status="QUEUED",
            start=datetime(2026, 12, 30, 12, 1),
            parent_timestamp=root.raw_suffix,
            agent_session="research.one",
        )
        root.runtime_children = [member]
        rows.append(member)
    member.queue_capacity_multiplier = 0.6
    member.queue_capacity_explicit = True
    member.runner_effective_limit = 20.0
    container = project_clan_tree(rows)[0]
    assert container.is_clan_container
    panel = FakePromptPanel()
    panel.app = fold_app(FoldLevel.FULLY_EXPANDED)

    panel.update_display_with_hints(container)
    assert "c12*" in plain_of(panel.captured[-1])
    assert panel.hint_document_is_current(container)

    member.runner_effective_limit = 10.0
    assert not panel.hint_document_is_current(container)
    panel.update_display_with_hints(container)
    updated = plain_of(panel.captured[-1])
    assert "c6*" in updated
    assert "c12*" not in updated


def test_sibling_turn_limit_change_replaces_the_cached_session_list() -> None:
    root = make_agent(
        agent_name="demo",
        agent_session="demo",
        agent_session_role="root",
        raw_suffix="20261230120000",
        status="DONE",
    )
    turns = [
        make_agent(
            agent_name=f"demo--{role}",
            agent_session="demo",
            agent_session_role=role,
            raw_suffix=f"2026123012010{index}",
            parent_timestamp=root.raw_suffix,
            status=status,
        )
        for index, (role, status) in enumerate((("plan", "DONE"), ("code", "QUEUED")))
    ]
    selected, sibling = turns
    root.followup_agents = list(turns)
    root.runtime_children = list(turns)
    for turn in turns:
        turn.agent_session_container = root
    sibling.queue_capacity_multiplier = 0.6
    sibling.queue_capacity_explicit = True
    sibling.runner_effective_limit = 20.0
    panel = FakePromptPanel()
    panel.app = fold_app(FoldLevel.EXPANDED)
    for row in (root, selected):
        cache_detail_header_summary(panel, row, DetailHeaderSummary())

    panel.update_display_with_hints(selected)
    assert "c12*" in plain_of(panel.captured[-1])
    sibling.runner_effective_limit = 10.0
    assert not panel.hint_document_is_current(selected)
    panel.update_display_with_hints(selected)
    assert "c6*" in plain_of(panel.captured[-1])


def test_a_share_that_rounds_the_same_still_replaces_the_cached_explanation() -> None:
    agent = make_agent(
        agent_name="demo",
        status="WAITING",
        queue_capacity_multiplier=1 / 999,
        runner_effective_limit=32.0,
    )
    panel = FakePromptPanel()
    panel.app = fold_app(FoldLevel.EXPANDED)
    cache_detail_header_summary(panel, agent, DetailHeaderSummary())
    panel.update_display_with_hints(agent)
    assert "0.03* = 1/999 of" in plain_of(panel.captured[-1])

    agent.queue_capacity_multiplier = 1 / 1000
    assert not panel.hint_document_is_current(agent)
    panel.update_display_with_hints(agent)
    assert "0.03* = 1/1000 of" in plain_of(panel.captured[-1])
