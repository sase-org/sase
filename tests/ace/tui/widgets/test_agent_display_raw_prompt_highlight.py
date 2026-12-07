"""Tests for terminal agent raw_prompt syntax highlighting and caching."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from rich.text import Text

from sase import _project_display_labels as pdn
from sase.ace.tui.util.artifact_ref_syntax import artifact_ref_style_palette_from_theme
from sase.ace.tui.util.macro_syntax import MACRO_TOKEN_STYLES

from tests.ace.tui.widgets._agent_display_helpers import (
    FakePromptPanel,
    make_artifact_agent,
    plain_of,
)
from tests.ace.tui.widgets._agent_display_raw_prompt_helpers import (
    _header_text,
    _last_style_at,
    _styles_at,
)


class TestAgentRawPromptHighlighting:
    def test_raw_prompt_inlays_bare_wait_target_and_preserves_highlight_spans(
        self,
        tmp_path: Path,
    ) -> None:
        from sase.core.agent_scan_wire_markers_wait_identity import BareWaitWire

        panel = FakePromptPanel()
        agent = make_artifact_agent(
            tmp_path,
            status="DONE",
            raw_prompt="%w\nDo work",
        )
        agent.waiting_for = ["1ks"]
        agent.bare_wait = BareWaitWire(rule="latest_named", name="1ks")

        panel.update_display(agent)

        header = _header_text(panel.captured[-1])
        assert "%w → 1ks\nDo work" in header.plain
        assert "dim #AF87FF" in _styles_at(header, "→")
        label_position = header.plain.rindex("1ks")
        label_styles = {
            str(span.style)
            for span in header.spans
            if span.start <= label_position < span.end and span.style is not None
        }
        assert any("italic" in style and "#FF87D7" in style for style in label_styles)

    def test_raw_prompt_inlay_skips_fenced_and_disabled_wait_tokens(
        self,
        tmp_path: Path,
    ) -> None:
        from sase.core.agent_scan_wire_markers_wait_identity import BareWaitWire

        panel = FakePromptPanel()
        agent = make_artifact_agent(
            tmp_path,
            status="DONE",
            raw_prompt=(
                "```text\n%w\n```\n%macros_enabled:false\n%w\n%macros_enabled:true\n"
            ),
        )
        agent.waiting_for = ["1ks"]
        agent.bare_wait = BareWaitWire(rule="latest_named", name="1ks")

        panel.update_display(agent)

        assert "→ 1ks" not in plain_of(panel.captured[-1])

    def test_raw_prompt_inlay_lands_after_bare_wait_when_refs_humanized(
        self,
        tmp_path: Path,
        monkeypatch,
    ) -> None:
        from sase.core.agent_scan_wire_markers_wait_identity import BareWaitWire

        monkeypatch.setattr("sase.project_aliases._vcs_workflow_names", lambda: {"gh"})
        monkeypatch.setattr(
            pdn,
            "cached_project_display_snapshot",
            lambda *_args, **_kwargs: {"gh_acme__widgets": "widgets"},
        )
        panel = FakePromptPanel()
        agent = make_artifact_agent(
            tmp_path,
            status="DONE",
            raw_prompt="#gh:gh_acme__widgets %w Can you help me",
        )
        agent.waiting_for = ["1ks"]
        agent.bare_wait = BareWaitWire(rule="latest_named", name="1ks")

        panel.update_display(agent)

        assert "%w → 1ks Can you help me" in plain_of(panel.captured[-1])

    def test_raw_prompt_inlay_uses_live_label_for_identity_only_wait(
        self,
        tmp_path: Path,
    ) -> None:
        from datetime import datetime

        from sase.ace.tui.widgets.prompt_panel._agent_display_header import (
            build_header_text,
        )
        from sase.ace.tui.widgets.prompt_panel._agent_display_macro import (
            attach_memoized_raw_prompt,
        )
        from sase.ace.tui.widgets.prompt_panel._identity_header import (
            find_identity_header,
        )
        from sase.core.agent_scan_wire_markers_wait_identity import (
            BareWaitWire,
            WaitIdentityTargetWire,
        )
        from tests.ace.tui.widgets._agent_display_helpers import make_agent

        target_dir = "/tmp/tailnet/artifacts/ace-run/2026/12/06/20261206205348"
        now = datetime(2026, 12, 6, 20, 54, 20)
        waiter = make_agent(
            agent_name="1kt",
            cl_name="waiter",
            status="WAITING",
            project_file="/tmp/tailnet/tailnet.sase",
            raw_suffix="20261206205420",
            artifacts_dir="/tmp/tailnet/artifacts/ace-run/2026/12/06/20261206205420",
            wait_identity_targets=[
                WaitIdentityTargetWire(
                    artifact_dir=target_dir,
                    project_name="tailnet",
                    timestamp="261206_205348",
                )
            ],
            bare_wait=BareWaitWire(
                rule="previous_prompt",
                artifact_dir=target_dir,
            ),
            start_time=now,
        )
        target = make_agent(
            agent_name="1ks",
            cl_name="target",
            status="RUNNING",
            project_file="/tmp/tailnet/tailnet.sase",
            raw_suffix="20261206205348",
            artifacts_dir=target_dir,
            start_time=datetime(2026, 12, 6, 20, 53, 48),
        )
        waiter_artifacts = tmp_path / "waiter-artifacts"
        waiter_artifacts.mkdir()
        (waiter_artifacts / "raw_prompt.md").write_text("%w help me", encoding="utf-8")
        (waiter_artifacts / "01_prompt.md").write_text(
            "Expanded prompt body\n", encoding="utf-8"
        )
        (waiter_artifacts / "response.md").write_text(
            "Final response body\n", encoding="utf-8"
        )
        waiter.artifacts_dir = str(waiter_artifacts)

        panel = FakePromptPanel()
        panel.app = SimpleNamespace(_agents=[waiter, target])
        panel.detaches_raw_prompt = True  # type: ignore[attr-defined]

        panel.update_display(waiter)

        assert "%w → 1ks" in plain_of(panel.captured[-1])

        document, _ = build_header_text(waiter, detach_identity=True)
        attach_memoized_raw_prompt(panel, waiter, document, attempt_pinned=False)
        identity = find_identity_header(document)
        assert identity is not None
        assert identity.raw_prompt is not None
        assert "%w → 1ks" in identity.raw_prompt.plain

    def test_agent_raw_prompt_body_uses_logical_project_name(
        self,
        tmp_path: Path,
        monkeypatch,
    ) -> None:
        monkeypatch.setattr("sase.project_aliases._vcs_workflow_names", lambda: {"gh"})
        monkeypatch.setattr(
            pdn,
            "cached_project_display_snapshot",
            lambda *_args, **_kwargs: {"gh_acme__widgets": "widgets"},
        )
        panel = FakePromptPanel()
        agent = make_artifact_agent(
            tmp_path,
            status="DONE",
            raw_prompt=(
                "#gh:gh_acme__widgets fix\n"
                "#gh(gh_acme__widgets) inspect\n"
                "path: /tmp/gh_acme__widgets/file"
            ),
        )
        agent.project_file = "/tmp/projects/gh_acme__widgets/gh_acme__widgets.sase"
        agent.project_display_name = "widgets"

        panel.update_display(agent)

        plain = plain_of(panel.captured[-1])
        assert "#gh:widgets fix" in plain
        assert "#gh(widgets) inspect" in plain
        assert "path: /tmp/gh_acme__widgets/file" in plain
        assert "#gh:gh_acme__widgets fix" not in plain

        header = _header_text(panel.captured[-1])
        assert MACRO_TOKEN_STYLES["invocation"] in _styles_at(
            header,
            "#gh:widgets",
        )

    def test_agent_raw_prompt_body_renders_project_tags_with_accents(
        self,
        tmp_path: Path,
        monkeypatch,
    ) -> None:
        from sase.project_tags.catalog import ProjectTagCatalog, ProjectTagTarget

        monkeypatch.setattr("sase.project_aliases._vcs_workflow_names", lambda: {"gh"})
        monkeypatch.setattr(
            pdn,
            "cached_project_display_snapshot",
            lambda *_args, **_kwargs: {"gh_acme__widgets": "widgets"},
        )
        monkeypatch.setattr(
            "sase.project_tags.catalog.peek_project_tag_catalog",
            lambda: ProjectTagCatalog(
                targets=(
                    ProjectTagTarget(
                        key="gh_acme__widgets",
                        name="widgets",
                        tag="+widgets",
                        workflow_type="gh",
                        accent="#C75A31",
                    ),
                ),
                accent_palette=(),
                signature="tag-test",
            ),
        )
        panel = FakePromptPanel()
        agent = make_artifact_agent(
            tmp_path,
            status="DONE",
            raw_prompt="#gh:gh_acme__widgets fix the bug",
        )
        agent.project_file = "/tmp/projects/gh_acme__widgets/gh_acme__widgets.sase"
        agent.project_display_name = "widgets"

        panel.update_display(agent)

        plain = plain_of(panel.captured[-1])
        assert "+widgets fix the bug" in plain
        assert "#gh:gh_acme__widgets" not in plain

        header = _header_text(panel.captured[-1])
        assert "dim #C75A31" in _styles_at(header, "+widgets")
        assert "bold #C75A31" in _styles_at(header, "widgets")

    def test_agent_raw_prompt_highlights_warm_catalog_skills(
        self,
        tmp_path: Path,
    ) -> None:
        calls: list[tuple[str | None, bool]] = []

        def _entries(
            project: str | None,
            *,
            schedule: bool,
        ) -> list[SimpleNamespace]:
            calls.append((project, schedule))
            return [
                SimpleNamespace(
                    name="skill/sase_plan",
                    skill_name="sase_plan",
                    is_skill=True,
                )
            ]

        panel = FakePromptPanel()
        panel.app = SimpleNamespace(get_prompt_catalog_assist_entries=_entries)
        agent = make_artifact_agent(
            tmp_path,
            status="DONE",
            raw_prompt="#git:sase Use /sase_plan",
        )

        panel.update_display(agent)

        header = _header_text(panel.captured[-1])
        assert MACRO_TOKEN_STYLES["skill"] in _styles_at(header, "/sase_plan")
        assert calls == [("sase", True)]

    def test_agent_raw_prompt_highlights_inline_code_after_humanizing(
        self,
        tmp_path: Path,
        monkeypatch,
    ) -> None:
        monkeypatch.setattr("sase.project_aliases._vcs_workflow_names", lambda: {"gh"})
        monkeypatch.setattr(
            pdn,
            "cached_project_display_snapshot",
            lambda *_args, **_kwargs: {"gh_acme__widgets": "widgets"},
        )
        panel = FakePromptPanel()
        agent = make_artifact_agent(
            tmp_path,
            status="DONE",
            raw_prompt="#gh:gh_acme__widgets Run `pytest`",
        )
        agent.project_file = "/tmp/projects/gh_acme__widgets/gh_acme__widgets.sase"
        agent.project_display_name = "widgets"

        panel.update_display(agent)

        header = _header_text(panel.captured[-1])
        assert "AGENT RAW PROMPT\n#gh:widgets Run `pytest`" in header.plain
        assert any("#e6db74" in style for style in _styles_at(header, "pytest"))

    def test_agent_raw_prompt_highlights_artifact_refs_after_raw_prompt_args(
        self,
        tmp_path: Path,
    ) -> None:
        panel = FakePromptPanel()
        agent = make_artifact_agent(
            tmp_path,
            status="DONE",
            raw_prompt=("#work(@plans:202608/design.md#L12) and `@plans:literal.md`"),
        )

        panel.update_display(agent)

        header = _header_text(panel.captured[-1])
        palette = artifact_ref_style_palette_from_theme(None)
        assert MACRO_TOKEN_STYLES["invocation"] in _styles_at(header, "#work")
        assert _last_style_at(header, "plans") == str(palette.style_for_key("kind"))
        assert _last_style_at(header, "202608/design.md") == str(
            palette.style_for_key("payload")
        )
        assert _last_style_at(header, "#L12") == str(palette.style_for_key("fragment"))
        literal_offset = header.plain.index("literal")
        assert str(palette.style_for_key("payload")) not in {
            str(span.style)
            for span in header.spans
            if span.start <= literal_offset < span.end and span.style is not None
        }

    def test_raw_prompt_highlight_cache_invalidates_when_ref_theme_changes(
        self,
        tmp_path: Path,
        monkeypatch,
    ) -> None:
        from sase.ace.tui.widgets.prompt_panel import _agent_display_prompt_render

        original = _agent_display_prompt_render.highlight_prompt_text
        calls = 0

        def _counted(
            text: str,
            *,
            known_skills: frozenset[str] = frozenset(),
            **kwargs: object,
        ) -> Text:
            nonlocal calls
            calls += 1
            return original(text, known_skills=known_skills, **kwargs)

        panel = FakePromptPanel()
        panel.app = SimpleNamespace(
            current_theme=SimpleNamespace(
                secondary="#335577",
                success="#00aa66",
                accent="#9955cc",
                error="#cc3344",
                foreground="#ffffff",
                background="#000000",
            )
        )
        monkeypatch.setattr(
            _agent_display_prompt_render,
            "highlight_prompt_text",
            _counted,
        )
        agent = make_artifact_agent(
            tmp_path,
            status="DONE",
            raw_prompt="@plans:202608/design.md",
        )

        panel.update_display(agent)
        panel.update_display(agent)
        assert calls == 1

        panel.app.current_theme = SimpleNamespace(
            secondary="#335577",
            success="#00aa66",
            accent="#9955cc",
            error="#cc3344",
            foreground="#000000",
            background="#ffffff",
        )
        panel.update_display(agent)
        assert calls == 2

    def test_raw_prompt_highlight_cache_reuses_content_and_resets_for_new_agent(
        self,
        tmp_path: Path,
        monkeypatch,
    ) -> None:
        from sase.ace.tui.widgets.prompt_panel import _agent_display_prompt_render

        original = _agent_display_prompt_render.highlight_prompt_text
        calls = 0

        def _counted(
            text: str,
            *,
            known_skills: frozenset[str] = frozenset(),
            **kwargs: object,
        ) -> Text:
            nonlocal calls
            calls += 1
            return original(text, known_skills=known_skills, **kwargs)

        monkeypatch.setattr(
            _agent_display_prompt_render,
            "highlight_prompt_text",
            _counted,
        )
        panel = FakePromptPanel()
        agent = make_artifact_agent(
            tmp_path,
            status="DONE",
            raw_prompt="#foo %auto",
        )

        panel.update_display(agent)
        panel.update_display(agent)
        assert calls == 1

        agent.cl_name = "new-agent-identity"
        panel.update_display(agent)
        assert calls == 2
