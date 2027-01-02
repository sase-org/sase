"""Shared types and pattern constants for prompt directive parsing.

Split out from :mod:`sase.macro.directives` so the alt/multi-model
splitter and the main extractor can share regex patterns and alias
tables without a circular import.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sase.macro.code_value import CodeValue

# A keyed `{@<id>}` / `{@<id>!}` agent-name marker. Colon arguments admit this
# as an indivisible unit rather than adding `{}` to their character classes: a
# loose `}` would let `%m:#codex}` swallow the closing brace of the enclosing
# `%{a | b}` fan-out group.
KEY_MARKER_PATTERN = r"\{@[A-Za-z0-9]+(?:\.[A-Za-z0-9]+)*!?\}"

# Pattern to match directive references: %id, %id(, %id:arg, %id:`arg`, %id+
# Mirrors _MACRO_PATTERN from processor.py but with % prefix.
# The colon-arg character class is expanded to include # (for macro refs in args).
_DIRECTIVE_PATTERN = (
    r"(?:^|(?<=\s)|(?<=[(\[{\"']))"  # Must be at start, after whitespace, or after ([{"'
    r"%([a-zA-Z_][a-zA-Z0-9_]*)"  # Group 1: directive name
    r"(?:(\()|:(`[^`]*`|"  # Group 2: paren OR Group 3: colon arg
    rf"(?:{KEY_MARKER_PATTERN}|[!a-zA-Z0-9_#/.,()@=-])*"  # arg body
    rf"(?:{KEY_MARKER_PATTERN}|[a-zA-Z0-9_#/,()@=-])"  # arg must not end in . or !
    r")|(\+))?"  # Group 4: plus
)

# Known directive names
_KNOWN_DIRECTIVES = frozenset(
    {
        "auto",
        "clan",
        "effort",
        "final",
        "hide",
        "hold",
        "model",
        "id",
        "dispatch",
        "repeat",
        "queue",
        "wait",
        "if",
        "proc",
        "tab",
        "role",
        "urgency",
    }
)

# Directives that allow multiple occurrences (values are collected into a list)
_MULTI_VALUE_DIRECTIVES = frozenset({"final", "wait"})

# Default for `%wait(..., for_epic=)`. User-authored agent targets follow
# the epics they launch unless explicitly opted out with `for_epic=false`;
# `--plan` rows never follow.
WAIT_FOR_EPIC_DEFAULT = True

# Validated argument vocabulary for the %auto/%a directive. The parser
# enforces this closed grammar and raises DirectiveError for anything else;
# gate adapters keep their own strict allowlists for hand-built specs.
AUTO_COMPATIBILITY_ARGUMENT_SUGGESTIONS: tuple[str, ...] = (
    "plan",
    "tale",
    "epic",
    "manual",
    "off",
)

# Removed directive spellings that should raise targeted migration errors when
# they reach the runtime parser. ``%edit`` became an editor-only ` @` review
# marker; see ``strip_editor_review_markers``. ``%e`` is no longer an ``%edit``
# alias — it now resolves to ``%effort`` (see ``_DIRECTIVE_ALIASES`` below).
_DEPRECATED_DIRECTIVE_MESSAGES: dict[str, str] = {
    "name": (
        "The '%name'/'%n' directive has been renamed; use %id/%i, and "
        "%id(<id>, clan=<clan>) to join a clan."
    ),
    "time": (
        "The '%time' directive has been removed; use #t:<time> "
        "or %wait(time=<time>) instead."
    ),
    "edit": (
        "The '%edit' directive has been removed; from an editor, put ' @' at "
        "the end of any line to reload the prompt for review."
    ),
    "tribe": (
        "The '%tribe'/'%t' directive has been removed; use "
        "%id(tribe=<tribe>) or the #tribe macro for an auto-named agent, "
        "%id(<id>, tribe=<tribe>) for an explicitly named agent, or "
        "%clan(<clan>, tribe=<tribe>) for a clan."
    ),
}
_DEPRECATED_DIRECTIVES = frozenset(_DEPRECATED_DIRECTIVE_MESSAGES)

# Short aliases for directives (alias -> canonical name). ``%auto`` is the
# unified plan auto-approval directive; ``%a`` is its advertised alias. ``%e``
# is the advertised alias for ``%effort``: it sets ``reasoning_effort`` exactly
# like ``%effort`` and is canonicalized to ``effort`` for duplicate/conflict
# validation, prompt cleanup, and completion. (``%edit`` remains the migration
# surface for old editor buffers; it is still in ``_DEPRECATED_DIRECTIVES``.)
_DIRECTIVE_ALIASES: dict[str, str] = {
    "a": "auto",
    "c": "clan",
    "e": "effort",
    "h": "hide",
    "i": "id",
    "m": "model",
    "n": "name",
    "q": "queue",
    "r": "repeat",
    "t": "tribe",
    "u": "urgency",
    "w": "wait",
}


@dataclass
class PromptDirectives:
    """Parsed prompt directives that modify runner behavior.

    Attributes:
        model: Model override string, or None to use the default.
        model_alias: Bare model alias name when the ``%model`` argument was
            written with the ``@`` alias prefix, and None otherwise.
        model_alias_overrides: Agent-session-scoped model alias targets from
            keyword arguments on the ``%model`` directive.
        reasoning_effort: Reasoning-effort level requested via the ``%effort``
            directive or a ``%model:<model>@<effort>`` suffix, or None when
            none was given. The public directive/suffix spell it ``effort``;
            the stored/threaded field is ``reasoning_effort`` everywhere.
        name: Agent name assigned via the %id directive, or None. The field
            remains ``name`` because it stores the resulting full agent name.
        bead_id: Bead associated with this generic launch via ``%id(bead=...)``,
            or None.
        clan: Clan name or name template requested via ``%clan``/``%c`` or
            the ``clan=`` keyword on ``%id``, or None when no clan membership
            was requested.
        clan_declared: Whether clan membership came from an explicit
            ``%clan`` declaration rather than the ``clan=`` join form.
        clan_tribe: Tribe declared through ``%clan(..., tribe=...)``, or None.
        clan_summary: Rich-markup summary declared through
            ``%clan(..., summary=...)`` or the ``::`` shorthand, or None.
        clan_summary_script: Executable summary producer declared through
            ``%clan(..., summary_script=...)``, or None.
        tribe: Standalone tribe declared through the ``tribe=`` keyword on
            ``%id``, or None.
        wait: List of agent names to wait for via positional %wait arguments.
        wait_units: Logical launch unit IDs from %wait(unit=...) keywords.
        wait_procs: Proc IDs or proc names from %wait(proc=...) keywords.
        wait_beads: Ordered, deduplicated bead IDs from %wait(bead=...) keywords.
        wait_hoods: Ordered, deduplicated hood names from %wait(hood=...) keywords.
        wait_duration: Duration in seconds from the %wait(time=...) keyword.
        wait_until: Absolute target datetime from the %wait(time=...) keyword.
        queue_capacity: Authored ``%queue(capacity=...)`` budget. Writers
            persist this as ``queue_capacity``; ``wait_runners`` remains the
            read alias at marker boundaries.
        queue_capacity_multiplier: Authored multiplier or fraction of the
            effective machine limit, resolved at admission.
        wait_runners: Legacy alias of ``queue_capacity`` kept for existing
            launch/wait metadata readers.
        wait_priority: Runner-slot queue priority from the
            %queue(priority=...) keyword. Lower values start first.
        queue_weight: Runner-slot capacity weight from the %queue(weight=...)
            keyword, or None when omitted.
        queue_weight_explicit: Whether `queue_weight` came from an authored
            directive rather than the default effective capacity weight.
        queue_roles: Queue fields from ``%queue(..., role=...)`` lines, by role
            name. They apply to every turn of that role in the session.
        hold: Canonical fields parsed from repeatable ``%hold`` directives,
            or None when no enabled hold directive was authored.
        if_code: Structured `%if::` fence body when typed launch units are on.
        proc_code: Structured `%proc` body when typed launch units are on.
        proc_options: Optional `%proc` kwargs (timeout, cwd, workspace, label).
        final: Ordered raw selector operations from repeatable ``%final``
            directives. Resolution is owned by the finalizer launch gate.
        auto_mode: Validated ``%auto`` mode from the closed grammar
            (``plan``, ``tale``, or ``epic``); bare ``%auto`` is ``"plan"``,
            and absence or ``:manual``/``:off`` is None.
        auto_enabled: Whether ``%auto``/``%a`` enables automatic approval.
            ``:manual``/``:off`` report False, exactly as if no ``%auto``
            were present.
        auto_argument: The validated ``%auto`` argument (``plan``,
            ``tale``, or ``epic``), or None for bare ``%auto`` and for
            the manual spellings. Unknown spellings never reach here:
            extraction raises ``DirectiveError`` at launch.
        auto_present: Whether an ``%auto``/``%a`` directive was authored,
            including explicit ``:manual``/``:off``. Absence is False;
            explicit manual spellings report True with ``auto_enabled``
            False so host-composed inheritance can narrow to manual.
        dispatch: Remote machine alias requested via the %dispatch directive,
            or None for a local launch.
        agent_tab: Canonical stored tab name from ``%tab``, or None for the
            default tab (absent or explicit ``%tab:main``).
        agent_tab_explicit_default: True only for an explicit ``%tab:main``.
        agent_role: Role name from ``%role``, or None. The launch checks it
            against the project's roles, and a role that the host sets wins.
        urgency_level: Level number from ``%urgency``/``%u``, or None. The launch
            checks it against this machine's ``urgency.levels``.
    """

    auto_mode: str | None = None
    auto_enabled: bool = False
    auto_argument: str | None = None
    auto_present: bool = False
    hide: bool = False
    model: str | None = None
    model_alias: str | None = None
    model_alias_overrides: Mapping[str, str] = field(
        default_factory=lambda: MappingProxyType({})
    )
    reasoning_effort: str | None = None
    name: str | None = None
    bead_id: str | None = None
    name_explicit: bool = False
    name_force_reuse: bool = False
    clan: str | None = None
    clan_declared: bool = False
    clan_tribe: str | None = None
    clan_summary: str | None = None
    clan_summary_script: str | None = None
    agent_session_attach_parent: str | None = None
    agent_session_attach_suffix: str | None = None
    name_template: str | None = None
    name_template_base: str | None = None
    name_indexed_template: bool = False
    name_indexed_base: str | None = None
    repeat_count: int | None = None
    tribe: str | None = None
    wait: list[str] = field(default_factory=list)
    wait_for_epics_of: list[str] = field(default_factory=list)
    wait_targets: Mapping[str, str] = field(
        default_factory=lambda: MappingProxyType({})
    )
    wait_units: list[str] = field(default_factory=list)
    wait_procs: list[str] = field(default_factory=list)
    wait_beads: list[str] = field(default_factory=list)
    wait_hoods: list[str] = field(default_factory=list)
    wait_duration: float | None = None
    wait_until: str | None = None
    queue_capacity: int | None = None
    queue_capacity_multiplier: float | None = None
    wait_runners: int | None = None
    wait_priority: int | None = None
    queue_weight: float | None = None
    queue_weight_explicit: bool = False
    queue_roles: Mapping[str, Mapping[str, Any]] = field(
        default_factory=lambda: MappingProxyType({})
    )
    hold: Mapping[str, Any] | None = None
    dispatch: str | None = None
    agent_tab: str | None = None
    agent_tab_explicit_default: bool = False
    agent_role: str | None = None
    urgency_level: int | None = None
    final: list[str] = field(default_factory=list)
    if_code: CodeValue | None = None
    proc_code: CodeValue | None = None
    proc_options: Mapping[str, str] = field(
        default_factory=lambda: MappingProxyType({})
    )

    def __post_init__(self) -> None:
        self.model_alias_overrides = MappingProxyType(dict(self.model_alias_overrides))
        self.proc_options = MappingProxyType(dict(self.proc_options))
        self.wait_targets = MappingProxyType(dict(self.wait_targets))
        self.queue_roles = MappingProxyType(dict(self.queue_roles))
        if self.hold is not None:
            self.hold = MappingProxyType(dict(self.hold))
        if self.queue_capacity is None:
            self.queue_capacity = self.wait_runners
        if self.wait_runners is None:
            self.wait_runners = self.queue_capacity
