"""Custom TextArea with multiline support and vim/readline keybindings."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sase.ace.tui.widgets._alt_syntax_highlight import AltSyntaxHighlightMixin
from sase.ace.tui.widgets._artifact_ref_highlight import ArtifactRefHighlightMixin
from sase.ace.tui.widgets._artifact_ref_sync import ArtifactRefSyncMixin
from sase.ace.tui.widgets._bullet_highlight import BulletHighlightMixin
from sase.ace.tui.widgets._codeblock_syntax_highlight import (
    CodeBlockHighlightMixin,
)
from sase.ace.tui.widgets._file_completion import FileCompletionMixin
from sase.ace.tui.widgets._highlight_batch import HighlightBatchMixin
from sase.ace.tui.widgets._jinja_diagnostics import JinjaDiagnosticsMixin
from sase.ace.tui.widgets._jinja_highlight import JinjaHighlightMixin
from sase.ace.tui.widgets._misspelling_highlight import MisspellingHighlightMixin
from sase.ace.tui.widgets._placeholder_highlight import PlaceholderHighlightMixin
from sase.ace.tui.widgets._prompt_bead_mentions import PromptBeadMentionMixin
from sase.ace.tui.widgets._prompt_bead_preview import PromptBeadPreviewMixin
from sase.ace.tui.widgets._prompt_glossary import PromptGlossaryMixin
from sase.ace.tui.widgets._prompt_next_word import PromptNextWordMixin
from sase.ace.tui.widgets._prompt_repo_mentions import PromptRepoMentionMixin
from sase.ace.tui.widgets._prompt_soft_completion import PromptSoftCompletionMixin
from sase.ace.tui.widgets._prompt_text_area_actions import (
    PromptTextAreaActionsMixin,
)
from sase.ace.tui.widgets._prompt_text_area_key_handling import (
    PromptTextAreaKeyHandlingMixin,
)
from sase.ace.tui.widgets._prompt_search import PromptSearchMixin
from sase.ace.tui.widgets._prompt_search_operator import PromptSearchOperatorMixin
from sase.ace.tui.widgets._prompt_jump import PromptJumpMixin
from sase.ace.tui.widgets._prompt_preview import PromptPreviewMixin
from sase.ace.tui.widgets._prompt_word_lookup import PromptWordLookupMixin
from sase.ace.tui.widgets._prompt_format import PromptFormatMixin
from sase.ace.tui.widgets._search_highlight import SearchHighlightMixin
from sase.ace.tui.widgets._todo_highlight import TodoHighlightMixin
from sase.ace.tui.widgets._snippets import SnippetExpansionMixin
from sase.core.snippet_session_facade import (
    SnippetSessionState,
    empty_snippet_session,
)
from sase.ace.tui.widgets._vcs_mru_cycling import (
    VcsMruCyclingMixin,
)
from sase.ace.tui.widgets._macro_arg_hints import MacroArgHintMixin
from sase.ace.tui.widgets._macro_syntax_highlight import (
    MacroSyntaxHighlightMixin,
)
from sase.ace.tui.widgets._yank_highlight import YankHighlightMixin
from sase.ace.tui.widgets.vim_text_area import VimTextArea
from sase.ace.tui.widgets.file_completion import (
    CompletionCandidate,
)
from sase.ace.tui.widgets.prompt_completion import PromptSoftCompletion
from sase.ace.tui.widgets.prompt_path_inventory import PromptPathSnapshot
from sase.ace.tui.widgets.prompt_commit_inventory import PromptCommitSnapshot
from sase.macro.vcs_repo_completion import VcsRepoFetchResult
from sase.ace.tui.widgets.macro_arg_assist import (
    ActiveMacroArgHint,
    PendingMacroCompletionSpacer,
    MacroAssistEntry,
    build_macro_assist_entries,
)
from sase.macro._parsing import (
    extract_project_from_vcs_tag,
    extract_vcs_workflow_tag,
)

if TYPE_CHECKING:
    from ..app import AceApp
    from sase.ace.tui.agent_completion import AgentCompletionCandidate


__all__ = [
    "PromptTextArea",
    "build_macro_assist_entries",
    "extract_project_from_vcs_tag",
    "extract_vcs_workflow_tag",
]


class PromptTextArea(
    HighlightBatchMixin,
    PromptNextWordMixin,
    PromptTextAreaKeyHandlingMixin,
    PromptTextAreaActionsMixin,
    JinjaDiagnosticsMixin,
    YankHighlightMixin,
    SearchHighlightMixin,
    TodoHighlightMixin,
    AltSyntaxHighlightMixin,
    ArtifactRefHighlightMixin,
    ArtifactRefSyncMixin,
    MacroSyntaxHighlightMixin,
    BulletHighlightMixin,
    PromptSearchOperatorMixin,
    PromptSearchMixin,
    PromptFormatMixin,
    PromptPreviewMixin,
    PromptBeadPreviewMixin,
    PromptWordLookupMixin,
    PromptJumpMixin,
    CodeBlockHighlightMixin,
    PlaceholderHighlightMixin,
    PromptBeadMentionMixin,
    PromptGlossaryMixin,
    PromptRepoMentionMixin,
    MisspellingHighlightMixin,
    JinjaHighlightMixin,
    FileCompletionMixin,
    PromptSoftCompletionMixin,
    MacroArgHintMixin,
    SnippetExpansionMixin,
    VcsMruCyclingMixin,
    VimTextArea,
):
    """Prompt-bar TextArea: the shared vim/readline layer plus prompt features.

    Builds on :class:`~sase.ace.tui.widgets.vim_text_area.VimTextArea` (vim
    normal/visual modes, motions, operators, readline insert keys) and adds the
    prompt-only surfaces -- completions, macro hints, snippets, search, and
    the ``PromptInputBar`` integration -- by overriding the base's host hooks.

    Enter submits the prompt, or opens the submit chooser for prompt stacks.
    Ctrl+J continues a containing hyphen bullet, and exits from a marker's
    content column when the line above is already part of the bullet.
    Line numbers appear automatically when there's more than one line.
    """

    BINDINGS = [
        ("enter", "submit_prompt", "Submit"),
        ("ctrl+j", "insert_newline", "New line"),
        ("ctrl+y", "open_workflow_editor", "Workflow YAML"),
    ]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        inherited_placeholder_labels = kwargs.pop(
            "inherited_placeholder_labels", frozenset()
        )
        self._inherited_placeholder_labels = frozenset(inherited_placeholder_labels)
        super().__init__(*args, **kwargs)
        self._insert_g_prefix_pending: bool = False
        self._normal_g_prefix_pending: bool = False
        self._snippet_session: SnippetSessionState = empty_snippet_session()
        self._file_completion_candidates: list[CompletionCandidate] = []
        self._file_completion_index: int = 0
        self._file_completion_active: bool = False
        self._completion_kind: str = "file"
        self._completion_selection_moved: bool = False
        self._artifact_ref_completion_force: bool = False
        self._artifact_ref_completion_stats: tuple[int, int, int] = (0, 0, 0)
        self._artifact_ref_files_revealed: bool = False
        self._artifact_ref_files_suppressed: bool = False
        self._placeholder_completion_trigger: str | None = None
        self._macro_arg_completion_trigger: str | None = None
        self._agent_completion_candidates: list[AgentCompletionCandidate] | None = None
        self._vcs_project_catalog_warmed: bool = False
        self._vcs_ref_completion_has_namespaces: bool = False
        self._vcs_repo_completion_key: tuple[str, str] | None = None
        self._vcs_repo_completion_result: VcsRepoFetchResult | None = None
        self._vcs_repo_completion_inflight: set[tuple[str, str]] = set()
        self._prompt_path_snapshots: dict[str, PromptPathSnapshot] = {}
        self._prompt_path_inflight: set[str] = set()
        self._prompt_path_completion_directory_key: str | None = None
        self._prompt_commit_snapshots: dict[str | None, PromptCommitSnapshot] = {}
        self._prompt_commit_inflight: set[str | None] = set()
        self._prompt_commit_worker_projects: dict[str, str | None] = {}
        self._wait_bead_inventory: tuple[dict[str, str], ...] | None = None
        self._wait_bead_available: bool = False
        self._wait_bead_project: str | None = None
        self._wait_bead_inflight: set[str] = set()
        self._finalizer_inventory: tuple[dict[str, object], ...] | None = None
        self._finalizer_available: bool = False
        self._finalizer_inflight: bool = False
        self._machine_inventory: tuple[dict[str, str], ...] | None = None
        self._machine_available: bool = False
        self._machine_inflight: bool = False
        self._model_completion_catalog_loaded: bool = False
        self._model_completion_catalog_available: bool = False
        self._model_completion_catalog_inflight: bool = False
        self._model_completion_catalog_request: (
            tuple[str, str | None, str, int, str] | None
        ) = None
        self._model_menu_entries: tuple[Any, ...] | None = None
        self._active_macro_arg_hint: ActiveMacroArgHint | None = None
        self._pending_macro_completion_spacer: PendingMacroCompletionSpacer | None = (
            None
        )
        self._auto_closed_pairs = ()
        self._macro_arg_assist_entries_by_project: dict[
            str | None, list[MacroAssistEntry]
        ] = {}
        self._macro_highlight_skill_entries: list[MacroAssistEntry] | None = None
        self._macro_highlight_skill_names: frozenset[str] = frozenset()
        self._macro_arg_assist_warming_projects: set[str | None] = set()
        self._macro_arg_assist_worker_projects: dict[str, str | None] = {}
        self._vcs_mru_index: int | None = None
        self._vcs_mru_ring: tuple[str, ...] | None = None
        self._vcs_mru_ring_generation: int | None = None
        self._prompt_completion_generation: int = 0
        self._prompt_completion_task: Any | None = None
        self._prompt_completion_timer: Any | None = None
        self._soft_completion: PromptSoftCompletion | None = None
        self._next_word_chain = None
        self._next_word_ghost = None
        self._next_word_peek = None
        self._next_word_hint = None
        self._next_word_reveal_timer = None
        self._next_word_reveal_generation = 0
        self._prompt_preview_request_id: int = 0
        self._prompt_jump_request_id: int = 0
        self._prompt_format_request_id: int = 0

    @property
    def _ace_app(self) -> AceApp:
        """Get the app as AceApp type."""
        from ..app import AceApp

        assert isinstance(self.app, AceApp)
        return self.app
