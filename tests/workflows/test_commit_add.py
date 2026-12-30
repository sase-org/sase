"""Tests for adding and modifying commit entries."""

import os
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from sase.ace.patch import DeltaEntry, DeltaLineStats
from sase.ace.deltas.persistence import update_patch_deltas_field
from sase.workflows.commit_utils import (
    add_commit_entry,
    add_commit_entry_with_id,
    add_proposed_commit_entry,
    get_next_commit_number,
    save_diff,
)
from sase.workflows.commit_utils.entries import (
    _get_next_proposal_letter,
)


# Tests for get_next_commit_number
def test_get_next_commit_number_wrong_patch() -> None:
    """Test getting next history number for non-existent patch."""
    lines = [
        "NAME: other_cl\n",
        "DESCRIPTION:\n",
        "  Test\n",
        "STATUS: Ready\n",
        "COMMITS:\n",
        "  (1) First commit\n",
    ]
    next_num = get_next_commit_number(lines, "test_cl")
    assert next_num == 1


def test_commit_number_scanners_stop_at_deltas_boundary() -> None:
    lines = [
        "NAME: test_cl\n",
        "STATUS: Ready\n",
        "COMMITS:\n",
        "  (1) First commit\n",
        "DELTAS:\n",
        "  (99) Numeric-looking delta payload\n",
        "  (1z) Proposal-looking delta payload\n",
    ]

    assert get_next_commit_number(lines, "test_cl") == 2
    assert _get_next_proposal_letter(lines, "test_cl", 1) == "a"


# Tests for add_commit_entry
def test_add_commit_entry_new_history_field(tmp_path: Path) -> None:
    """Test adding history entry when no history field exists."""
    with tempfile.NamedTemporaryFile(
        dir=tmp_path, mode="w", suffix=".sase", delete=False
    ) as f:
        f.write("NAME: test_cl\n")
        f.write("DESCRIPTION:\n")
        f.write("  Test description\n")
        f.write("STATUS: Ready\n")
        temp_path = f.name

    try:
        result = add_commit_entry(
            project_file=temp_path,
            cl_name="test_cl",
            note="Initial Commit",
            diff_path="~/.sase/diffs/test.diff",
            chat_path="~/.sase/chats/test.md",
        )
        assert result is True

        # Verify the file contents
        with open(temp_path) as f:
            content = f.read()
        assert "STITCHES:" in content
        assert "  (1) Initial Commit" in content
        assert "      | CHAT: ~/.sase/chats/test.md" in content
        assert "      | DIFF: ~/.sase/diffs/test.diff" in content
    finally:
        os.unlink(temp_path)


def test_add_commit_entry_existing_history_field(tmp_path: Path) -> None:
    """Test adding history entry when COMMITS field already exists."""
    with tempfile.NamedTemporaryFile(
        dir=tmp_path, mode="w", suffix=".sase", delete=False
    ) as f:
        f.write("NAME: test_cl\n")
        f.write("DESCRIPTION:\n")
        f.write("  Test description\n")
        f.write("STATUS: Ready\n")
        f.write("COMMITS:\n")
        f.write("  (1) First commit\n")
        f.write("      | DIFF: ~/.sase/diffs/first.diff\n")
        temp_path = f.name

    try:
        result = add_commit_entry(
            project_file=temp_path,
            cl_name="test_cl",
            note="Second commit",
            diff_path="~/.sase/diffs/second.diff",
        )
        assert result is True

        # Verify the file contents
        with open(temp_path) as f:
            content = f.read()
        assert "  (1) First commit" in content
        assert "  (2) Second commit" in content
        assert "      | DIFF: ~/.sase/diffs/second.diff" in content
    finally:
        os.unlink(temp_path)


def test_add_commit_entry_refreshes_deltas_with_line_counts_after_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_file = tmp_path / "test.sase"
    project_file.write_text(
        "NAME: test_cl\nDESCRIPTION:\n  Test description\nSTATUS: Ready\n"
    )

    def fake_refresh(path: str, cl_name: str, workspace_dir: str | None = None) -> bool:
        del workspace_dir
        assert path == str(project_file)
        assert cl_name == "test_cl"
        assert "  (1) Initial Commit\n" in project_file.read_text()
        return update_patch_deltas_field(
            path,
            cl_name,
            [
                DeltaEntry(
                    path="src/new.py",
                    change_type="A",
                    line_stats=DeltaLineStats(added=3),
                )
            ],
        )

    monkeypatch.setattr(
        "sase.ace.deltas.refresh_deltas_after_commits_change",
        fake_refresh,
    )

    result = add_commit_entry(
        project_file=str(project_file),
        cl_name="test_cl",
        note="Initial Commit",
    )

    assert result is True
    content = project_file.read_text()
    assert "STITCHES:\n  (1) Initial Commit\n" in content
    assert "DELTAS:\n  + src/new.py\n      | LINES: +3\n" in content


def test_add_commit_entry_nonexistent_file() -> None:
    """Test adding history entry to non-existent file."""
    result = add_commit_entry(
        project_file="/nonexistent/file.sase",
        cl_name="test_cl",
        note="Test",
    )
    assert result is False


# Tests for save_diff
@patch("sase.workflows.commit_utils.workspace.get_vcs_provider")
def test_save_diff_no_changes(mock_get_provider: MagicMock, tmp_path: Path) -> None:
    """Test save_diff when there are no changes (returns None)."""
    mock_provider = MagicMock()
    mock_provider.add_remove.return_value = (True, None)
    mock_provider.diff.return_value = (True, None)
    mock_get_provider.return_value = mock_provider

    result = save_diff("test_cl", str(tmp_path))
    assert result is None


@patch("sase.workflows.commit_utils.workspace.get_vcs_provider")
def test_save_diff_same_second_gives_each_save_its_own_file(
    mock_get_provider: MagicMock,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """First save keeps the base name; same-second saves get unique suffixes."""
    sase_home = tmp_path / ".sase"
    monkeypatch.setenv("SASE_HOME", str(sase_home))

    mock_provider = MagicMock()
    mock_provider.add_remove.return_value = (True, None)
    mock_provider.diff.side_effect = [
        (True, "diff --git a/a.py b/a.py\n+first"),
        (True, "diff --git a/b.py b/b.py\n+second"),
        (True, "diff --git a/c.py b/c.py\n+third\n"),
    ]
    mock_get_provider.return_value = mock_provider

    ts = "261230_162425"
    first = save_diff("test_cl", str(tmp_path), timestamp=ts)
    second = save_diff("test_cl", str(tmp_path), timestamp=ts)

    assert first is not None
    assert second is not None
    first_path = Path(first).expanduser()
    second_path = Path(second).expanduser()
    assert first_path.name == f"test_cl-{ts}.diff"
    assert second_path.parent == first_path.parent
    assert second_path.parent.name == "202612"
    assert second_path != first_path
    assert second_path.name.startswith(f"test_cl-{ts}-")
    assert second_path.name.endswith(".diff")

    # Even if a random suffix collides with the existing suffixed file, retry wins.
    taken_token = second_path.stem.removeprefix(f"test_cl-{ts}-")
    tokens = iter([taken_token, "beef01"])
    monkeypatch.setattr(
        "sase.workflows.commit_utils.workspace.secrets.token_hex",
        lambda _n: next(tokens),
    )
    third = save_diff("test_cl", str(tmp_path), timestamp=ts)
    assert third is not None
    third_path = Path(third).expanduser()
    assert third_path.name == f"test_cl-{ts}-beef01.diff"

    assert (
        first_path.read_text(encoding="utf-8") == "diff --git a/a.py b/a.py\n+first\n"
    )
    assert (
        second_path.read_text(encoding="utf-8") == "diff --git a/b.py b/b.py\n+second\n"
    )
    assert (
        third_path.read_text(encoding="utf-8") == "diff --git a/c.py b/c.py\n+third\n"
    )


# Tests for _get_last_regular_commit_number
# Tests for _get_next_proposal_letter
def test_get_next_proposal_letter_fills_gap() -> None:
    """Test that next letter fills gaps."""
    lines = [
        "NAME: test_cl\n",
        "STATUS: Ready\n",
        "COMMITS:\n",
        "  (2) Second commit\n",
        "  (2a) First proposal\n",
        "  (2c) Third proposal\n",  # 'b' is missing
    ]
    letter = _get_next_proposal_letter(lines, "test_cl", 2)
    assert letter == "b"


# Tests for add_proposed_commit_entry
def test_add_proposed_commit_entry_new_history(tmp_path: Path) -> None:
    """Test adding proposed entry when no history section exists."""
    with tempfile.NamedTemporaryFile(
        dir=tmp_path, mode="w", suffix=".sase", delete=False
    ) as f:
        f.write("NAME: test_cl\n")
        f.write("STATUS: Ready\n")
        temp_path = f.name

    try:
        success, entry_id = add_proposed_commit_entry(
            project_file=temp_path,
            cl_name="test_cl",
            note="Proposed change",
            diff_path="~/.sase/diffs/test.diff",
        )
        assert success is True
        assert entry_id == "0a"  # No prior entries, base is 0

        with open(temp_path) as f:
            content = f.read()
        assert "STITCHES:" in content
        assert "(0a) Proposed change" in content
        assert "| DIFF: ~/.sase/diffs/test.diff" in content
    finally:
        os.unlink(temp_path)


def test_add_proposed_commit_entry_existing_history(tmp_path: Path) -> None:
    """Test adding proposed entry to existing COMMITS."""
    with tempfile.NamedTemporaryFile(
        dir=tmp_path, mode="w", suffix=".sase", delete=False
    ) as f:
        f.write("NAME: test_cl\n")
        f.write("STATUS: Ready\n")
        f.write("COMMITS:\n")
        f.write("  (1) First commit\n")
        f.write("      | DIFF: ~/.sase/diffs/first.diff\n")
        temp_path = f.name

    try:
        success, entry_id = add_proposed_commit_entry(
            project_file=temp_path,
            cl_name="test_cl",
            note="Proposed change",
            diff_path="~/.sase/diffs/proposed.diff",
            chat_path="~/.sase/chats/proposed.md",
        )
        assert success is True
        assert entry_id == "1a"

        with open(temp_path) as f:
            content = f.read()
        assert "(1) First commit" in content
        assert "(1a) Proposed change" in content
        assert "| CHAT: ~/.sase/chats/proposed.md" in content
        assert "| DIFF: ~/.sase/diffs/proposed.diff" in content
    finally:
        os.unlink(temp_path)


def test_add_proposed_commit_entry_nonexistent_file() -> None:
    """Test adding proposed entry to non-existent file."""
    success, entry_id = add_proposed_commit_entry(
        project_file="/nonexistent/file.sase",
        cl_name="test_cl",
        note="Test",
    )
    assert success is False
    assert entry_id is None


# Tests for add_commit_entry_with_id
def test_add_commit_entry_with_id_returns_entry_id(tmp_path: Path) -> None:
    """Test that add_commit_entry_with_id returns the entry ID."""
    with tempfile.NamedTemporaryFile(
        dir=tmp_path, mode="w", suffix=".sase", delete=False
    ) as f:
        f.write("NAME: test_cl\n")
        f.write("STATUS: Ready\n")
        temp_path = f.name

    try:
        ok, entry_id = add_commit_entry_with_id(
            project_file=temp_path,
            cl_name="test_cl",
            note="First commit",
        )
        assert ok is True
        assert entry_id == "1"

        # Second entry should get ID "2"
        ok2, entry_id2 = add_commit_entry_with_id(
            project_file=temp_path,
            cl_name="test_cl",
            note="Second commit",
        )
        assert ok2 is True
        assert entry_id2 == "2"
    finally:
        os.unlink(temp_path)


def test_add_commit_entry_with_id_nonexistent_file() -> None:
    """Test that add_commit_entry_with_id returns (False, None) for missing file."""
    ok, entry_id = add_commit_entry_with_id(
        project_file="/nonexistent/file.sase",
        cl_name="test_cl",
        note="Test",
    )
    assert ok is False
    assert entry_id is None


def test_add_commit_entry_with_plan_path(tmp_path: Path) -> None:
    """Test that add_commit_entry_with_id emits | PLAN: when given a plan_path."""
    with tempfile.NamedTemporaryFile(
        dir=tmp_path, mode="w", suffix=".sase", delete=False
    ) as f:
        f.write("NAME: test_cl\n")
        f.write("STATUS: Ready\n")
        temp_path = f.name

    try:
        ok, entry_id = add_commit_entry_with_id(
            project_file=temp_path,
            cl_name="test_cl",
            note="Implement plan",
            diff_path="~/.sase/diffs/test.diff",
            plan_path="~/.sase/plans/plan_foo.md",
        )
        assert ok is True
        assert entry_id == "1"

        with open(temp_path) as f:
            content = f.read()
        assert "      | DIFF: ~/.sase/diffs/test.diff" in content
        assert "      | PLAN: ~/.sase/plans/plan_foo.md" in content
    finally:
        os.unlink(temp_path)


def test_add_commit_entry_with_id_creates_timestamps(tmp_path: Path) -> None:
    """add_commit_entry_with_id creates a TIMESTAMPS section with a COMMIT entry."""
    with tempfile.NamedTemporaryFile(
        dir=tmp_path, mode="w", suffix=".sase", delete=False
    ) as f:
        f.write("NAME: test_cl\n")
        f.write("STATUS: Ready\n")
        temp_path = f.name

    try:
        ok, entry_id = add_commit_entry_with_id(
            project_file=temp_path,
            cl_name="test_cl",
            note="First commit",
        )
        assert ok is True
        assert entry_id == "1"

        with open(temp_path) as f:
            content = f.read()
        assert "TIMESTAMPS:" in content
        assert "COMMIT " in content
        assert "(1)" in content
    finally:
        os.unlink(temp_path)


def test_add_proposed_commit_entry_with_plan_path(tmp_path: Path) -> None:
    """Test that add_proposed_commit_entry emits | PLAN: when given a plan_path."""
    with tempfile.NamedTemporaryFile(
        dir=tmp_path, mode="w", suffix=".sase", delete=False
    ) as f:
        f.write("NAME: test_cl\n")
        f.write("STATUS: Ready\n")
        f.write("COMMITS:\n")
        f.write("  (1) First commit\n")
        temp_path = f.name

    try:
        success, entry_id = add_proposed_commit_entry(
            project_file=temp_path,
            cl_name="test_cl",
            note="Proposed with plan",
            plan_path="~/.sase/plans/plan_bar.md",
        )
        assert success is True
        assert entry_id == "1a"

        with open(temp_path) as f:
            content = f.read()
        assert "      | PLAN: ~/.sase/plans/plan_bar.md" in content
    finally:
        os.unlink(temp_path)


@pytest.mark.parametrize("last_field", ["STATUS: WIP", "PR: 12"])
def test_add_commit_entry_keeps_a_last_line_without_newline(
    tmp_path: Path, last_field: str
) -> None:
    project_file = tmp_path / "proj.sase"
    project_file.write_text(f"NAME: feature\nDESCRIPTION:\n  Hello\n{last_field}")

    assert add_commit_entry(str(project_file), "feature", "fix: do the work")

    lines = project_file.read_text().splitlines()
    assert last_field in lines
    assert {"STITCHES:", "  (1) fix: do the work", "TIMESTAMPS:"} <= set(lines)
