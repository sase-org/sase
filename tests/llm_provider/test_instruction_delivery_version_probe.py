"""Version-probe env overlay for instruction-delivery CLI fingerprinting."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.llm_provider import instruction_delivery as delivery


class _Provider:
    def provider_name(self) -> str:
        return "muse"


class _Probe:
    version = "1.4.28-R10562.1"
    error = None


def test_probe_provider_cli_version_passes_string_version_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "muse"
    executable.write_text("", encoding="utf-8")
    executable.chmod(0o755)
    seen: dict[str, object] = {}

    def fake_probe(_executable: str, **kwargs: object) -> _Probe:
        seen["kwargs"] = kwargs
        return _Probe()

    monkeypatch.setattr(
        "sase.llm_provider.registry.get_llm_metadata_payload",
        lambda: {
            "providers": {
                "muse": {
                    "autodetect_cli_name": "muse",
                    "install": {
                        "version_argv": ["--version"],
                        "version_env": {
                            "MUSE_NO_AUTO_UPDATE": "1",
                            1: "dropped",
                            "DROP": 1,
                        },
                    },
                }
            }
        },
    )
    monkeypatch.setattr(
        "sase.agent_clis.detect.resolve_executable",
        lambda _name, **_kwargs: str(executable),
    )
    monkeypatch.setattr("sase.agent_clis.detect.probe_version", fake_probe)
    delivery._VERSION_CACHE.clear()

    version = delivery.probe_provider_cli_version(_Provider())

    assert version == "1.4.28-R10562.1"
    kwargs = seen["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["env_overlay"] == {"MUSE_NO_AUTO_UPDATE": "1"}
