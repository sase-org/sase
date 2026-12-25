"""Model, identity, and clan summary tests for prompt directive edits.

Split from ``tests.test_directive_edit``; the original module re-exports
these tests so its import path keeps working.
"""

from __future__ import annotations

import pytest

from sase.macro.directive_edit import (
    demote_prompt_clan_declaration,
    format_model_directive,
    prompt_declares_clan,
    rewrite_prompt_clan_member_name,
    set_prompt_clan_summary_script,
    set_prompt_clan_tribe,
    set_prompt_model,
    set_prompt_name,
    set_prompt_tribe,
)
from sase.macro._exceptions import DirectiveError
from sase.macro.directives import extract_prompt_directives

__all__ = [
    "test_alt_branch_directives_are_not_rewritten",
    "test_demote_prompt_clan_declaration_leaves_joiner_unchanged",
    "test_demote_prompt_clan_declaration_removes_eol_shorthand_summary",
    "test_demote_prompt_clan_declaration_removes_multiline_summary_arg",
    "test_demote_prompt_clan_declaration_removes_shorthand_summary",
    "test_demote_prompt_clan_declaration_rewrites_id_and_drops_tribe",
    "test_demote_prompt_clan_template_declaration_preserves_template",
    "test_disabled_region_directives_are_not_rewritten",
    "test_fenced_directives_are_not_rewritten",
    "test_format_model_directive_quotes_delimiter_and_whitespace_values",
    "test_insert_after_frontmatter",
    "test_prompt_declares_clan_ignores_joiner_and_protected_examples",
    "test_rewrite_prompt_clan_member_name_removes_shorthand_summary",
    "test_rewrite_prompt_clan_member_name_resolves_template",
    "test_set_prompt_clan_summary_script_keeps_an_authored_script",
    "test_set_prompt_clan_summary_script_keeps_invalid_combinations_invalid",
    "test_set_prompt_clan_summary_script_preserves_ignored_regions",
    "test_set_prompt_clan_summary_script_refuses_unusable_input",
    "test_set_prompt_clan_summary_script_replaces_literal_summaries",
    "test_set_prompt_clan_tribe_adds_replaces_and_removes_keyword",
    "test_set_prompt_clan_tribe_preserves_ignored_regions",
    "test_set_prompt_clan_tribe_preserves_shorthand_summary",
    "test_set_prompt_clan_tribe_preserves_summary_arguments_verbatim",
    "test_set_prompt_clan_tribe_round_trips_epic_declaration",
    "test_set_prompt_clan_tribe_validates_summary_keyword_contract",
    "test_set_prompt_model_quotes_values_with_spaces",
    "test_set_prompt_model_replaces_model_only",
    "test_set_prompt_model_with_effort_removes_standalone_effort",
    "test_set_prompt_name_inserts_when_absent",
    "test_set_prompt_name_replaces_alias_without_touching_tribe",
    "test_set_prompt_name_replaces_long_form",
    "test_set_prompt_tribe_migrates_removed_group_spellings",
    "test_set_prompt_tribe_routes_clan_launches_to_clan_keyword",
    "test_set_prompt_tribe_set_and_unset_alias",
    "test_set_prompt_tribe_updates_existing_id_keyword",
]


def test_set_prompt_model_replaces_model_only() -> None:
    prompt = "%model:sonnet\n%effort:low\nDo work"
    assert set_prompt_model(prompt, "opus") == "%model:opus\n%effort:low\nDo work"


def test_set_prompt_model_with_effort_removes_standalone_effort() -> None:
    prompt = "%model:sonnet\n%effort:low\nDo work"
    assert set_prompt_model(prompt, "opus@high") == "%model:opus@high\nDo work"


def test_set_prompt_model_quotes_values_with_spaces() -> None:
    assert set_prompt_model("Do work", "my model") == '%model("my model")\nDo work'


def test_format_model_directive_quotes_delimiter_and_whitespace_values() -> None:
    assert format_model_directive("opus") == "%model:opus"
    assert format_model_directive("@xlarge@high") == "%model:@xlarge@high"
    assert format_model_directive("my model") == '%model("my model")'
    assert format_model_directive("a,b") == '%model("a,b")'
    assert format_model_directive("foo(bar)") == '%model("foo(bar)")'
    assert format_model_directive("a=b") == '%model("a=b")'
    assert format_model_directive("my model", short=True) == '%m("my model")'
    assert format_model_directive("@small", short=True) == "%m:@small"


def test_set_prompt_name_inserts_when_absent() -> None:
    assert set_prompt_name("Do work", "reviewer") == "%id:reviewer\nDo work"


def test_set_prompt_name_replaces_long_form() -> None:
    assert set_prompt_name("%id:old\nDo work", "new") == "%id:new\nDo work"


def test_set_prompt_name_replaces_alias_without_touching_tribe() -> None:
    prompt = "%i(old, tribe=batch)\nDo work"
    assert set_prompt_name(prompt, "new") == "%id(new, tribe=batch)\nDo work"


def test_demote_prompt_clan_declaration_rewrites_id_and_drops_tribe() -> None:
    prompt = "%id:!research.worker.r0\n%clan(research, tribe=review)\nDo work"

    assert demote_prompt_clan_declaration(prompt) == (
        "%id(!worker.r0, clan=research)\nDo work"
    )


def test_demote_prompt_clan_declaration_leaves_joiner_unchanged() -> None:
    prompt = "%id(worker, clan=research)\nDo work"
    assert demote_prompt_clan_declaration(prompt) == prompt


def test_demote_prompt_clan_template_declaration_preserves_template() -> None:
    prompt = "%id:research.@.lead\n%clan(research.@, tribe=review)\nDo work"

    assert demote_prompt_clan_declaration(prompt) == (
        "%id(lead, clan=research.@)\nDo work"
    )


def test_demote_prompt_clan_declaration_removes_shorthand_summary() -> None:
    prompt = (
        "%id:research.worker\n"
        "%clan:research:: [bold]Research[/bold]\n"
        "Second paragraph\n\n"
        "%model:opus\n"
        "Do work"
    )

    assert demote_prompt_clan_declaration(prompt) == (
        "%id(worker, clan=research)\n%model:opus\nDo work"
    )


def test_demote_prompt_clan_declaration_removes_multiline_summary_arg() -> None:
    prompt = (
        "%id:research.worker\n"
        "%clan(research, summary=[[\n"
        "  [bold]Research[/bold]\n"
        "  Second line\n"
        "]])\n"
        "Do work"
    )

    assert demote_prompt_clan_declaration(prompt) == (
        "%id(worker, clan=research)\nDo work"
    )


def test_rewrite_prompt_clan_member_name_resolves_template() -> None:
    prompt = "%id(worker, clan=research.@)\nDo work"

    assert (
        rewrite_prompt_clan_member_name(
            prompt,
            "research.2.worker.r0",
            current_agent_name="research.2.worker",
        )
        == "%id(worker.r0, clan=research.2)\nDo work"
    )


def test_rewrite_prompt_clan_member_name_removes_shorthand_summary() -> None:
    prompt = (
        "%id:research.worker\n"
        "%clan(research, tribe=study):: First line\n"
        "Second line\n"
        "#next\n"
        "Do work"
    )

    assert rewrite_prompt_clan_member_name(prompt, "research.worker.r0") == (
        "%id(worker.r0, clan=research)\n#next\nDo work"
    )


def test_prompt_declares_clan_ignores_joiner_and_protected_examples() -> None:
    assert prompt_declares_clan("%clan:research\nDo work") is True
    assert prompt_declares_clan("%id(worker, clan=research)\nDo work") is False
    assert prompt_declares_clan("```text\n%clan:example\n```\nDo work") is False


def test_set_prompt_tribe_set_and_unset_alias() -> None:
    assert set_prompt_tribe("%t:old\nDo work", "triage") == (
        "%id(tribe=triage)\nDo work"
    )
    assert set_prompt_tribe("%id(tribe=triage)\nDo work", None) == "Do work"


def test_set_prompt_tribe_updates_existing_id_keyword() -> None:
    assert set_prompt_tribe("%id:worker\nDo work", "triage") == (
        "%id(worker, tribe=triage)\nDo work"
    )
    assert set_prompt_tribe("%i(worker, tribe=old)\nDo work", "triage") == (
        "%id(worker, tribe=triage)\nDo work"
    )
    assert set_prompt_tribe("%id(worker, tribe=triage)\nDo work", None) == (
        "%id:worker\nDo work"
    )


def test_set_prompt_tribe_migrates_removed_group_spellings() -> None:
    prompt = "%group:old\n%g:older\nDo work"
    assert set_prompt_tribe(prompt, "triage") == "%id(tribe=triage)\nDo work"


def test_set_prompt_clan_tribe_adds_replaces_and_removes_keyword() -> None:
    assert set_prompt_clan_tribe("%clan:review\nDo work", "quality") == (
        "%clan(review, tribe=quality)\nDo work"
    )
    assert (
        set_prompt_clan_tribe("%c(review, tribe=old)\nDo work", "quality")
        == "%clan(review, tribe=quality)\nDo work"
    )
    assert (
        set_prompt_clan_tribe("%clan(review, tribe=quality)\nDo work", None)
        == "%clan(review)\nDo work"
    )


@pytest.mark.parametrize(
    "summary_arg",
    [
        'summary="[bold]Review, findings[/bold]"',
        "summary=[[ [bold]Review[/bold] ]]",
        "summary=[[\n    [bold]Review[/bold]\n      Nested detail\n]]",
        "summary_script=sase_clan_summary_epic",
    ],
)
def test_set_prompt_clan_tribe_preserves_summary_arguments_verbatim(
    summary_arg: str,
) -> None:
    without_tribe = f"%clan(review, {summary_arg})\nDo work"
    with_old_tribe = f"%clan(review, tribe=old, {summary_arg})\nDo work"

    added = set_prompt_clan_tribe(without_tribe, "quality")
    replaced = set_prompt_clan_tribe(with_old_tribe, "quality")
    removed = set_prompt_clan_tribe(replaced, None)

    assert added == f"%clan(review, tribe=quality, {summary_arg})\nDo work"
    assert replaced == added
    assert removed == without_tribe

    _, original_directives = extract_prompt_directives(without_tribe)
    for rewritten in (added, replaced, removed):
        _, directives = extract_prompt_directives(rewritten)
        assert directives.clan_summary == original_directives.clan_summary
        assert directives.clan_summary_script == original_directives.clan_summary_script


def test_set_prompt_clan_tribe_round_trips_epic_declaration() -> None:
    prompt = (
        "%clan(sase-7r, tribe=epic, summary_script=sase_clan_summary_epic)\nDo work"
    )

    assert set_prompt_clan_tribe(prompt, "landed") == (
        "%clan(sase-7r, tribe=landed, summary_script=sase_clan_summary_epic)\nDo work"
    )


def test_set_prompt_clan_tribe_validates_summary_keyword_contract() -> None:
    with pytest.raises(ValueError, match="unsupported keyword.*mystery="):
        set_prompt_clan_tribe("%clan(review, mystery=value)", "quality")
    with pytest.raises(ValueError, match="Duplicate keyword argument 'summary'"):
        set_prompt_clan_tribe(
            "%clan(review, summary=one, summary=two)",
            "quality",
        )
    with pytest.raises(ValueError, match="summary= and summary_script=.*exclusive"):
        set_prompt_clan_tribe(
            "%clan(review, summary=one, summary_script=build)",
            "quality",
        )


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        (
            "%c:review:: [bold]Review[/bold]\nSecond line",
            "%clan(review, tribe=quality):: [bold]Review[/bold]\nSecond line",
        ),
        (
            "%c(review, tribe=old):: [bold]Review[/bold]\nSecond line",
            "%clan(review, tribe=quality):: [bold]Review[/bold]\nSecond line",
        ),
    ],
)
def test_set_prompt_clan_tribe_preserves_shorthand_summary(
    prompt: str,
    expected: str,
) -> None:
    _, original_directives = extract_prompt_directives(prompt)

    rewritten = set_prompt_clan_tribe(prompt, "quality")

    assert rewritten == expected
    _, directives = extract_prompt_directives(rewritten)
    assert directives.clan_summary == original_directives.clan_summary


_TASK_SCRIPT = "sase_clan_summary_task dev-1t"
_SCRIPT_ARG = f"summary_script=[[{_TASK_SCRIPT}]]"


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        (
            "%clan(review, tribe=research, summary=[[old]])\nDo work",
            f"%clan(review, tribe=research, {_SCRIPT_ARG})\nDo work",
        ),
        (
            "%c(review, summary=[[one, ]] two )\n#plan]], tribe=research) %id:review.x",
            f"%c(review, {_SCRIPT_ARG}, tribe=research) %id:review.x",
        ),
        (
            "%clan(review, tribe=research)\nDo work",
            f"%clan(review, tribe=research, {_SCRIPT_ARG})\nDo work",
        ),
        ("%clan:review\nDo work", f"%clan(review, {_SCRIPT_ARG})\nDo work"),
        ("%c:`review`\nDo work", f"%c(review, {_SCRIPT_ARG})\nDo work"),
        (
            "%clan(review, tribe=research):: one\n\ntwo\n%wait:review.a\nDo work",
            f"%clan(review, tribe=research, {_SCRIPT_ARG})\n%wait:review.a\nDo work",
        ),
        (
            "%c:review:: one\n```\n%wait:fenced\n```\ntwo\n#release_work",
            f"%c(review, {_SCRIPT_ARG})\n#release_work",
        ),
        ("%clan:review::\nto the end", f"%clan(review, {_SCRIPT_ARG})"),
    ],
    ids=[
        "summary",
        "alias-hostile-summary",
        "no-summary",
        "colon",
        "alias-quoted-colon",
        "shorthand-before-directive",
        "colon-shorthand-before-macro",
        "shorthand-to-the-end",
    ],
)
def test_set_prompt_clan_summary_script_replaces_literal_summaries(
    prompt: str, expected: str
) -> None:
    original_body, original = extract_prompt_directives(prompt)

    rewritten = set_prompt_clan_summary_script(prompt, _TASK_SCRIPT)

    assert rewritten == expected
    body, directives = extract_prompt_directives(rewritten)
    assert directives.clan_summary is None
    assert directives.clan_summary_script == _TASK_SCRIPT
    assert body == original_body
    assert (directives.clan, directives.clan_tribe, directives.wait) == (
        original.clan,
        original.clan_tribe,
        original.wait,
    )


def test_set_prompt_clan_summary_script_keeps_an_authored_script() -> None:
    prompt = "%clan(review,  summary_script=[[./describe  'a b']], tribe=x)\nDo work"

    assert set_prompt_clan_summary_script(prompt, _TASK_SCRIPT) == prompt


@pytest.mark.parametrize(
    "prompt",
    [
        "%clan(review, summary=[[a]]):: b\nDo work",
        "%clan(review, summary_script=./a):: b\nDo work",
        "%clan(review, summary=[[a]], summary_script=./a)\nDo work",
    ],
)
def test_set_prompt_clan_summary_script_keeps_invalid_combinations_invalid(
    prompt: str,
) -> None:
    rewritten = set_prompt_clan_summary_script(prompt, _TASK_SCRIPT)

    assert rewritten == prompt
    with pytest.raises(DirectiveError):
        extract_prompt_directives(rewritten)


@pytest.mark.parametrize(
    ("prompt", "script", "message"),
    [
        ("Do work", _TASK_SCRIPT, "no %clan"),
        ("%clan(review, summary=[[a]]", _TASK_SCRIPT, "malformed"),
        ("%clan:review\nDo work", "run ']])'", "must not contain"),
    ],
)
def test_set_prompt_clan_summary_script_refuses_unusable_input(
    prompt: str, script: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        set_prompt_clan_summary_script(prompt, script)


def test_set_prompt_clan_summary_script_preserves_ignored_regions() -> None:
    prompt = (
        "%clan(review, summary=[[old]])\n"
        "```text\n%clan(example, summary=[[literal]])\n```\n"
        "%macros_enabled:false\n%clan(disabled, summary=[[off]])\n"
        "%macros_enabled:true\n"
        "Do work"
    )

    rewritten = set_prompt_clan_summary_script(prompt, _TASK_SCRIPT)

    assert rewritten == prompt.replace("summary=[[old]]", _SCRIPT_ARG, 1)


def test_set_prompt_clan_tribe_preserves_ignored_regions() -> None:
    prompt = (
        "%clan:review\n"
        "```text\n%clan(example, tribe=literal)\n```\n"
        "%xprompts_enabled:false\n%clan:disabled\n%xprompts_enabled:true\n"
        "Do work"
    )

    assert set_prompt_clan_tribe(prompt, "quality") == prompt.replace(
        "%clan:review", "%clan(review, tribe=quality)", 1
    )


def test_set_prompt_tribe_routes_clan_launches_to_clan_keyword() -> None:
    assert set_prompt_tribe("%clan:review\nDo work", "quality") == (
        "%clan(review, tribe=quality)\nDo work"
    )
    assert (
        set_prompt_tribe(
            "%tribe:legacy\n%clan:review\nDo work",
            "quality",
        )
        == "%clan(review, tribe=quality)\nDo work"
    )


def test_insert_after_frontmatter() -> None:
    prompt = "---\ntitle: demo\n---\nDo work"
    assert set_prompt_name(prompt, "agent") == (
        "---\ntitle: demo\n---\n%id:agent\nDo work"
    )


def test_fenced_directives_are_not_rewritten() -> None:
    prompt = "Before\n```text\n%id:example\n```\nDo work"
    assert set_prompt_name(prompt, "real") == (
        "%id:real\nBefore\n```text\n%id:example\n```\nDo work"
    )


def test_disabled_region_directives_are_not_rewritten() -> None:
    prompt = "%xprompts_enabled:false\n%tribe:old\n%xprompts_enabled:true\nDo work"
    assert set_prompt_tribe(prompt, "new") == (
        "%id(tribe=new)\n"
        "%xprompts_enabled:false\n"
        "%tribe:old\n"
        "%xprompts_enabled:true\n"
        "Do work"
    )


def test_alt_branch_directives_are_not_rewritten() -> None:
    prompt = "%alt(%id:a | %id:b)\nDo work"
    assert set_prompt_name(prompt, "real") == ("%id:real\n%alt(%id:a | %id:b)\nDo work")


def test_demote_prompt_clan_declaration_removes_eol_shorthand_summary() -> None:
    from sase.macro.directive_edit import demote_prompt_clan_declaration

    prompt = (
        "%id:research.worker\n"
        "%clan(research, tribe=study)::\n"
        "Body here\n"
        "%model:opus\n"
        "Do work"
    )
    assert demote_prompt_clan_declaration(prompt) == (
        "%id(worker, clan=research)\n%model:opus\nDo work"
    )
