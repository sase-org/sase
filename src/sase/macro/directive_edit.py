"""Pure text helpers for rewriting launch-property macro directives."""

from __future__ import annotations

from ._directive_edit_identity import (
    demote_prompt_clan_declaration,
    join_prompt_clan,
    prompt_declares_clan,
    prompt_id_arguments,
    rewrite_prompt_clan_member_name,
    rewrite_prompt_agent_session_member_name,
    set_prompt_bead,
    set_prompt_clan_summary_script,
    set_prompt_clan_tribe,
    set_prompt_name,
    set_prompt_tribe,
)
from ._tab_inheritance import (
    SASE_AGENT_TAB_ENV,
    TabDirectiveScan,
    apply_inherited_agent_tab,
    inherited_agent_tab,
    scan_tab_directive,
    set_agent_tab_directive,
)
from ._directive_edit_model import format_model_directive, set_prompt_model
from ._directive_edit_wait import (
    AutoMode,
    PromptWaitDirective,
    prompt_queue_weight,
    set_prompt_auto_mode,
    set_prompt_queue,
    pick_prompt_urgency,
    set_prompt_queue_capacity,
    set_prompt_wait,
    set_prompt_wait_and_queue,
)

__all__ = [
    "AutoMode",
    "PromptWaitDirective",
    "SASE_AGENT_TAB_ENV",
    "TabDirectiveScan",
    "apply_inherited_agent_tab",
    "demote_prompt_clan_declaration",
    "format_model_directive",
    "inherited_agent_tab",
    "join_prompt_clan",
    "prompt_declares_clan",
    "prompt_id_arguments",
    "prompt_queue_weight",
    "rewrite_prompt_clan_member_name",
    "rewrite_prompt_agent_session_member_name",
    "scan_tab_directive",
    "set_agent_tab_directive",
    "set_prompt_auto_mode",
    "set_prompt_bead",
    "set_prompt_clan_summary_script",
    "set_prompt_clan_tribe",
    "set_prompt_model",
    "set_prompt_name",
    "set_prompt_queue",
    "set_prompt_queue_capacity",
    "set_prompt_tribe",
    "pick_prompt_urgency",
    "set_prompt_wait",
    "set_prompt_wait_and_queue",
]
