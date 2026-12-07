"""Public import facade for the split ``tools/blog_import`` tests."""

from __future__ import annotations

import importlib

from tests._blog_import_helpers import FIXTURE_NOTE, ROOT, TOOL_PATH

_TEST_MODULES = {
    "test_tool_script_is_executable": "tests.test_blog_import_content",
    "test_passthrough_frontmatter_and_dropped_bob_keys": "tests.test_blog_import_content",
    "test_unknown_frontmatter_key_is_structural": "tests.test_blog_import_content",
    "test_missing_title_and_slug_are_content_gates": "tests.test_blog_import_content",
    "test_section_numbers_stripped": "tests.test_blog_import_content",
    "test_section_number_grammar_matches_bob_prose": "tests.test_blog_import_content",
    "test_zettel_arrows_dropped": "tests.test_blog_import_content",
    "test_comments_and_block_ids_stripped": "tests.test_blog_import_content",
    "test_markdown_footnotes_pass_through": "tests.test_blog_import_content",
    "test_unmatched_footnote_is_structural": "tests.test_blog_import_content",
    "test_todo_verify_next_are_content_gates": "tests.test_blog_import_content",
    "test_pseudo_footnotes_match_real_note_shapes": "tests.test_blog_import_content",
    "test_remaining_wikilink_is_structural": "tests.test_blog_import_content",
    "test_relative_link_is_structural": "tests.test_blog_import_content",
    "test_absolute_https_link_kept": "tests.test_blog_import_content",
    "test_callout_and_collapsible_convert": "tests.test_blog_import_content",
    "test_unknown_and_summary_callouts_are_structural": "tests.test_blog_import_content",
    "test_highlight_inline_field_mermaid_html_are_structural": "tests.test_blog_import_content",
    "test_code_is_not_scanned_for_content_gates": "tests.test_blog_import_content",
    "test_local_image_is_copied_and_png_dimensions_set": "tests.test_blog_import_images",
    "test_non_png_image_omits_dimensions": "tests.test_blog_import_images",
    "test_missing_image_and_empty_alt_and_remote_image": "tests.test_blog_import_images",
    "test_excerpt_inserted_before_first_h2": "tests.test_blog_import_output",
    "test_existing_more_marker_kept": "tests.test_blog_import_output",
    "test_date_preserved_on_reimport": "tests.test_blog_import_output",
    "test_idempotent_reimport": "tests.test_blog_import_output",
    "test_word_token_invariant_holds_for_scaffolding": "tests.test_blog_import_output",
    "test_word_token_invariant_detects_divergence": "tests.test_blog_import_output",
    "test_draft_writes_with_content_gates_publish_does_not": "tests.test_blog_import_output",
    "test_cli_draft_exits_zero_with_content_blockers": "tests.test_blog_import_output",
    "test_fixture_note_converts_cleanly": "tests.test_blog_import_output",
    "test_preview_build_only_leaves_repo_clean": "tests.test_blog_import_output",
    "test_verify_built_post_accepts_good_page_and_index_link": "tests.test_blog_import_output",
    "test_verify_built_post_rejects_two_h1_elements": "tests.test_blog_import_output",
    "test_verify_built_post_rejects_empty_article_author": "tests.test_blog_import_output",
    "test_verify_built_post_rejects_missing_article_author": "tests.test_blog_import_output",
    "test_verify_built_post_rejects_missing_image_alt": "tests.test_blog_import_output",
    "test_verify_built_post_rejects_missing_index_link": "tests.test_blog_import_output",
    "test_title_card_fallback_when_note_has_no_image": "tests.test_blog_import_images",
    "test_title_card_bytes_are_deterministic": "tests.test_blog_import_images",
    "test_note_supplied_image_wins_over_title_card": "tests.test_blog_import_images",
    "test_portable_variant_shape": "tests.test_blog_import_images",
    "test_portable_variant_written_to_dist": "tests.test_blog_import_images",
    "test_portable_variant_with_title_card_fallback": "tests.test_blog_import_images",
}
__all__ = [*_TEST_MODULES, "FIXTURE_NOTE", "ROOT", "TOOL_PATH"]


def __getattr__(name: str) -> object:
    module_name = _TEST_MODULES.get(name)
    if module_name is not None:
        return getattr(importlib.import_module(module_name), name)
    if name in {"FIXTURE_NOTE", "ROOT", "TOOL_PATH"}:
        return globals()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted([*globals(), *_TEST_MODULES])
