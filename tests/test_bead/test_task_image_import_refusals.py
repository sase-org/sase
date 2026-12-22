"""Task-image imports refuse bad policy, bad images, and bad stores."""

from __future__ import annotations

import io
import os
import shutil
from pathlib import Path

import pytest
from PIL import Image

from sase.bead.attachments import (
    TaskImagePolicyError,
    TaskImageStoreError,
    TaskImageValidationError,
    import_task_image,
    prepare_task_image_import,
    set_remote_visibility_prober,
)
from tests.test_bead._task_image_import_helpers import (
    isolated_attachment_caches,  # noqa: F401 (registers the autouse fixture)
    png_bytes,
    provenance,
    remote_ls_tree,
    run_git,
    setup_destination_project,
)


def test_policy_refusals_never_widen_or_leak_paths_or_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup = setup_destination_project(
        tmp_path,
        public_max_bytes=200,
        sensitive_patterns=("secret-*.png",),
    )
    large_buf = io.BytesIO()
    raw_pixels = os.urandom(64 * 64 * 3)
    Image.frombytes("RGB", (64, 64), raw_pixels).save(large_buf, format="PNG")
    large_png = large_buf.getvalue()
    assert len(large_png) > 200
    small_png = png_bytes(2, 2)
    assert len(small_png) < 200

    # Agent caller is refused even with owner authorization.
    with pytest.raises(TaskImagePolicyError) as exc_info:
        prepare_task_image_import(
            setup["origin"],
            provenance(caller="agent", destination="public"),
            io.BytesIO(small_png),
        )
    assert exc_info.value.rule == "agent_caller"

    # Ambient agent marker also refuses host spoofing.
    monkeypatch.setenv("SASE_AGENT", "1")
    with pytest.raises(TaskImagePolicyError) as exc_info:
        prepare_task_image_import(
            setup["origin"],
            provenance(caller="host", destination="public"),
            io.BytesIO(small_png),
        )
    assert exc_info.value.rule == "agent_caller"
    monkeypatch.delenv("SASE_AGENT", raising=False)

    # Missing writer or authorization fails.
    with pytest.raises(TaskImagePolicyError) as exc_info:
        prepare_task_image_import(
            setup["origin"],
            provenance(writer="  ", destination="public"),
            io.BytesIO(small_png),
        )
    assert exc_info.value.rule == "missing_writer"

    with pytest.raises(TaskImagePolicyError) as exc_info:
        prepare_task_image_import(
            setup["origin"],
            provenance(owner_authorized=False, destination="private"),
            io.BytesIO(small_png),
        )
    assert exc_info.value.rule == "missing_authorization"

    # Sensitive path refuses without echoing the secret path or filename.
    secret_path = "/tmp/bob-vault/secret-api-token-filename.png"
    with pytest.raises(TaskImagePolicyError) as exc_info:
        prepare_task_image_import(
            setup["origin"],
            provenance(
                destination="public",
                source_path=secret_path,
                candidate_name="secret-api-token-filename.png",
            ),
            io.BytesIO(small_png),
        )
    assert exc_info.value.rule == "sensitive_path"
    assert "secret-api-token-filename" not in str(exc_info.value)
    assert "/tmp/bob-vault" not in str(exc_info.value)

    # Over-cap public image refuses and never falls back to private store.
    with pytest.raises(TaskImagePolicyError) as exc_info:
        import_task_image(
            setup["origin"],
            provenance(destination="public", candidate_name="huge.png"),
            io.BytesIO(large_png),
        )
    assert exc_info.value.rule == "over_cap"
    assert remote_ls_tree(setup["public_remote"]) == []
    assert remote_ls_tree(setup["private_remote"]) == []

    # Secret scanner hit refuses without echoing bytes.
    monkeypatch.setattr(
        "sase.bead.attachments._task_import_staging.scan_cas_object",
        lambda *_a, **_kw: {
            "outcome": "hit",
            "bytes_scanned": 16,
            "rules_version": 2,
            "rule": "private_key",
        },
    )
    with pytest.raises(TaskImagePolicyError) as exc_info:
        prepare_task_image_import(
            setup["origin"],
            provenance(destination="public"),
            io.BytesIO(small_png),
        )
    assert exc_info.value.rule == "scan_hit"


@pytest.mark.parametrize(
    ("candidate_name", "payload"),
    [
        ("disguised.png", b"not actually a png image at all"),
        ("vector.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>'),
        ("corrupt.png", b"\x89PNG\r\n\x1a\n" + b"truncated-garbage"),
        ("empty.png", b""),
    ],
)
def test_validation_rejects_non_image_or_corrupt_streams_cleanly(
    tmp_path: Path,
    candidate_name: str,
    payload: bytes,
) -> None:
    setup = setup_destination_project(tmp_path)
    with pytest.raises(TaskImageValidationError) as exc_info:
        prepare_task_image_import(
            setup["origin"],
            provenance(destination="public", candidate_name=candidate_name),
            io.BytesIO(payload),
        )
    assert candidate_name not in str(exc_info.value)
    assert "truncated-garbage" not in str(exc_info.value)
    assert remote_ls_tree(setup["public_remote"]) == []


def test_store_misconfigurations_fail_loud_without_fallback(tmp_path: Path) -> None:
    # 1. Disabled public role refuses explicit public request (no private fallback).
    disabled_setup = setup_destination_project(
        tmp_path / "disabled", project_name="disabledproj", public_disabled=True
    )
    with pytest.raises(TaskImageStoreError):
        prepare_task_image_import(
            disabled_setup["origin"],
            provenance(destination="public"),
            io.BytesIO(png_bytes(4, 4)),
        )

    # 2. Public clone remote misconfigured to beads remote refuses.
    wrong_remote_setup = setup_destination_project(
        tmp_path / "wrong_remote", project_name="wrongremoteproj"
    )
    pub_clone = wrong_remote_setup["proj_dir"] / "repos" / "attachments"
    run_git(
        pub_clone,
        "remote",
        "set-url",
        "origin",
        f"file://{wrong_remote_setup['beads_remote']}",
    )
    with pytest.raises(TaskImageStoreError):
        prepare_task_image_import(
            wrong_remote_setup["origin"],
            provenance(destination="public"),
            io.BytesIO(png_bytes(4, 4)),
        )

    # 3. Public clone remote returning private visibility refuses.
    vis_setup = setup_destination_project(tmp_path / "vis", project_name="visproj")
    set_remote_visibility_prober(lambda _url: "private")
    with pytest.raises(TaskImageStoreError):
        prepare_task_image_import(
            vis_setup["origin"],
            provenance(destination="public"),
            io.BytesIO(png_bytes(4, 4)),
        )

    # 4. Private clone remote returning public visibility refuses.
    set_remote_visibility_prober(lambda _url: "public")
    with pytest.raises(TaskImageStoreError):
        prepare_task_image_import(
            vis_setup["origin"],
            provenance(destination="private"),
            io.BytesIO(png_bytes(4, 4)),
        )

    # 5. Non-bare or replaced clone directory refuses.
    non_bare_setup = setup_destination_project(
        tmp_path / "non_bare", project_name="nonbareproj"
    )
    bad_clone = non_bare_setup["proj_dir"] / "repos" / "attachments"
    shutil.rmtree(bad_clone)
    bad_clone.mkdir(parents=True)
    with pytest.raises(TaskImageStoreError):
        prepare_task_image_import(
            non_bare_setup["origin"],
            provenance(destination="public"),
            io.BytesIO(png_bytes(4, 4)),
        )
