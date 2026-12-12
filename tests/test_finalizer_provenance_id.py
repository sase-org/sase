"""Finalizer provenance ids stay bounded however long the config path is (sase-1t4)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from sase.config.core import ConfigLayer
from sase.core.finalizer_facade import (
    finalizer_provenance_id,
    resolve_finalizer_plan,
    validate_finalizer_instance_spec,
)
from sase.finalizers.catalog import build_finalizer_completion_catalog
from sase.finalizers.config import (
    ConfiguredFinalizerInstance,
    FinalizerConfig,
    FinalizerFieldProvenance,
)
from sase.finalizers.controller import run_finalizers
from sase.finalizers.declaration import SASE_FINAL_TURN_NONCE_ENV
from sase.finalizers.plan import (
    FINALIZER_CONFIG_SNAPSHOT_KEY,
    FINALIZER_PLAN_AUTHORITY_FILENAME,
    SASE_FINALIZER_PLAN_DIGEST_ENV,
    FinalizerPlanIntegrityError,
    authenticate_resolved_finalizer_plan,
    resolve_and_persist_finalizer_plan,
)
from sase.llm_provider.commit_finalizer_types import DirtyState
from sase.llm_provider.types import InvokeResult
from sase.macro.directives import PromptDirectives

_MAX_BYTES = 160


def _sized_path(id_bytes: int, *, layer: str = "local") -> str:
    """Return an absolute config path whose ``<layer>:<path>`` is *id_bytes* long."""

    tail = "/sase.yml"
    head = id_bytes - len(f"{layer}:/{tail}".encode())
    path = f"/{'d' * head}{tail}"
    assert len(f"{layer}:{path}".encode()) == id_bytes
    return path


def _digest_id(layer: str, path: str) -> str:
    digest = hashlib.sha256(f"{layer}:{path}".encode()).hexdigest()
    return f"{layer}:sha256:{digest}"


def _config(path: str | None, *, layer: str = "local") -> FinalizerConfig:
    instance = ConfiguredFinalizerInstance(
        instance_id="local-check",
        provider_ref="builtin@command",
        config={"command": ["true"]},
        provenance={"use": FinalizerFieldProvenance(layer, path)},
    )
    return FinalizerConfig(
        defaults=("local-check",),
        required=(),
        instances={"local-check": instance},
        provenance={},
    )


def _use_config_path(monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    layer = ConfigLayer(
        name="local",
        path=path,
        exists=True,
        list_strategy="concatenate",
        data={
            "finalizers": {
                "defaults": ["local-check"],
                "required": ["local-check"],
                "instances": {
                    "local-check": {
                        "use": "builtin@command",
                        "config": {
                            "command": ["true"],
                            "cwd": "primary",
                            "timeout": "5s",
                            "submission": "none",
                        },
                    }
                },
            }
        },
    )
    monkeypatch.setattr("sase.finalizers.config.load_config_layers", lambda: [layer])


def _seal(artifacts: Path) -> None:
    artifacts.mkdir(parents=True, exist_ok=True)
    resolve_and_persist_finalizer_plan(PromptDirectives(), artifacts_dir=str(artifacts))


@pytest.fixture(autouse=True)
def _isolated_plan_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    """Undo the digest that sealing a plan exports into the process env."""

    monkeypatch.setenv(SASE_FINALIZER_PLAN_DIGEST_ENV, "")


@pytest.mark.parametrize("id_bytes", [_MAX_BYTES - 1, _MAX_BYTES])
def test_ids_that_fit_keep_the_readable_path(id_bytes: int) -> None:
    path = _sized_path(id_bytes)

    assert finalizer_provenance_id("local", path) == f"local:{path}"


def test_id_one_byte_over_the_limit_becomes_layer_and_digest() -> None:
    path = _sized_path(_MAX_BYTES + 1)

    assert finalizer_provenance_id("local", path) == _digest_id("local", path)


def test_layer_without_a_path_is_its_own_id() -> None:
    assert finalizer_provenance_id("default", None) == "default"


def test_limit_counts_bytes_not_characters() -> None:
    path = f"/{'é' * 80}/sase.yml"
    assert len(f"local:{path}") < _MAX_BYTES < len(f"local:{path}".encode())

    assert finalizer_provenance_id("local", path) == _digest_id("local", path)


def test_long_paths_that_share_a_prefix_get_different_ids() -> None:
    prefix = f"/{'d' * 300}"

    first = finalizer_provenance_id("local", f"{prefix}/a/sase.yml")
    second = finalizer_provenance_id("local", f"{prefix}/b/sase.yml")

    assert first != second


@pytest.mark.parametrize("path", [None, "/home/user/sase.yml"])
def test_long_layer_names_stay_bounded_and_distinct(path: str | None) -> None:
    prefix = f"overlay:{'é' * 200}"

    ids = {finalizer_provenance_id(f"{prefix}{tail}", path) for tail in ("a", "b")}

    assert len(ids) == 2
    for provenance_id in ids:
        assert provenance_id.startswith("overlay:é")
        assert len(provenance_id.encode()) <= _MAX_BYTES


def test_long_config_path_resolves_a_plan() -> None:
    path = _sized_path(400)
    config = _config(path)

    validate_finalizer_instance_spec(config.instances["local-check"].to_wire())
    plan = resolve_finalizer_plan(config.to_plan_input([]))

    assert plan.entries[0].provenance_id == _digest_id("local", path)


@pytest.mark.parametrize("id_bytes", [_MAX_BYTES, 400])
def test_catalog_shares_the_plan_id_and_shows_the_full_path(id_bytes: int) -> None:
    path = _sized_path(id_bytes)
    config = _config(path)

    entry = build_finalizer_completion_catalog(config=config).entries[0]

    assert (
        entry.provenance_id == config.instances["local-check"].to_wire().provenance_id
    )
    assert f"Configured from `local:{path}`." in entry.documentation


@pytest.mark.parametrize("id_bytes", [_MAX_BYTES, 400])
def test_sealed_plan_matches_its_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, id_bytes: int
) -> None:
    path = _sized_path(id_bytes)
    _use_config_path(monkeypatch, path)
    _seal(tmp_path)

    plan = authenticate_resolved_finalizer_plan(str(tmp_path))

    assert plan.entries[0].provenance_id == finalizer_provenance_id("local", path)


def test_snapshot_with_another_long_path_is_rejected_by_its_full_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_config_path(monkeypatch, _sized_path(400))
    _seal(tmp_path)
    authority_path = tmp_path / FINALIZER_PLAN_AUTHORITY_FILENAME
    payload = json.loads(authority_path.read_text(encoding="utf-8"))
    tampered = _sized_path(401)
    snapshot = payload[FINALIZER_CONFIG_SNAPSHOT_KEY]["config"]
    snapshot["instances"]["local-check"]["provenance"]["use"]["path"] = tampered
    authority_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(FinalizerPlanIntegrityError, match="provenance_id") as excinfo:
        authenticate_resolved_finalizer_plan(str(tmp_path))

    assert f"local:{tampered}" in str(excinfo.value)


def test_finalizer_from_a_long_config_path_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    monkeypatch.setenv("SASE_AGENT_TIMESTAMP", "run-1")
    monkeypatch.setenv("SASE_AGENT_NAME", "agent-1")
    monkeypatch.setenv(SASE_FINAL_TURN_NONCE_ENV, "nonce-1")
    monkeypatch.setenv("CODEX_PROJECT_DIR", str(artifacts))
    monkeypatch.setattr(
        "sase.finalizers._declaration_context._collect_dirty_state",
        lambda _root: DirtyState(project_dir=".", repos=(), details=""),
    )
    _use_config_path(monkeypatch, _sized_path(400))
    _seal(artifacts)

    run_finalizers(
        provider=MagicMock(),
        original_prompt="do work",
        invoke_result=InvokeResult(content="done"),
        model_tier="small",
        suppress_output=True,
        model_override=None,
        artifacts_dir=str(artifacts),
    )

    result = json.loads(
        (artifacts / "finalizer_result.json").read_text(encoding="utf-8")
    )
    assert result["status"] == "success"
    assert [item["status"] for item in result["instances"]] == ["success"]
