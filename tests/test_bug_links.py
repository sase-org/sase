"""Tests for external bug reference normalization."""

from sase.bug_links import normalize_external_ref


def test_normalize_external_ref_accepts_aliases_urls_and_shorthand(monkeypatch) -> None:
    alias_map = {
        "sase-display": "gh_sase-org__sase",
        "sase": "gh_sase-org__sase",
        "linked-github": "sase-github",
    }
    monkeypatch.setattr(
        "sase.project_aliases.resolve_project_alias_ref",
        lambda ref: alias_map.get(ref, ref),
    )

    assert normalize_external_ref(42, project="sase-display") == (
        "bug:gh_sase-org__sase#42"
    )
    assert normalize_external_ref("#42", project="sase") == ("bug:gh_sase-org__sase#42")
    assert normalize_external_ref("bug:linked-github#42", project="sase") == (
        "bug:sase-github#42"
    )
    assert (
        normalize_external_ref(
            "https://github.com/sase-org/sase/issues/42?view=1",
            project="linked-github",
        )
        == "bug:gh_sase-org__sase#42"
    )


def test_normalize_external_ref_rejects_blank_and_malformed_inputs() -> None:
    assert normalize_external_ref("", project="sase") == ""
    assert normalize_external_ref("42", project="") == ""
    assert normalize_external_ref("bug:sase#", project="sase") == ""
    assert normalize_external_ref("bug:sase org#42", project="sase") == ""
    assert normalize_external_ref("sase#not/a/number", project="sase") == ""


def test_normalize_external_ref_only_parses_web_urls(monkeypatch) -> None:
    monkeypatch.setattr(
        "sase.project_aliases.resolve_project_alias_ref", lambda ref: ref
    )

    assert (
        normalize_external_ref(
            "https://github.com/sase-org/sase/issues/42", project="other"
        )
        == "bug:gh_sase-org__sase#42"
    )
    assert (
        normalize_external_ref("HTTPS://github.com/sase-org/sase/pull/7", project="x")
        == "bug:gh_sase-org__sase#7"
    )
    assert normalize_external_ref("http://b/12345678", project="sase") == (
        "bug:sase#12345678"
    )
    assert normalize_external_ref("bug:sase#42", project="other") == "bug:sase#42"
    assert normalize_external_ref("sase-org/sase#42", project="other") == (
        "bug:gh_sase-org__sase#42"
    )


def test_normalize_external_ref_rejects_foreign_schemes(monkeypatch) -> None:
    monkeypatch.setattr(
        "sase.project_aliases.resolve_project_alias_ref", lambda ref: ref
    )

    for value in (
        "bob:bob.md#^alt-f",
        "bob:req:0123456789ab",
        "BOB:bob.md#^alt-f",
        "bug:bob:bob.md#^alt-f",
        "file:///tmp/bugs/42",
        "mailto:someone@example.test",
        "sase:42",
        "http:",
    ):
        assert normalize_external_ref(value, project="sase") == "", value
