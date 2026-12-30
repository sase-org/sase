"""The model, provider and effort one turn's ``agent_meta.json`` recorded."""

from __future__ import annotations

from dataclasses import dataclass

from sase.axe.run_agent_exec_finalize_chat import (
    metadata_str,
    read_transcript_agent_meta,
)


@dataclass(frozen=True, slots=True)
class _RecordedTurnModel:
    """One turn's model facts, always taken together from a single source."""

    model: str | None = None
    llm_provider: str | None = None
    reasoning_effort: str | None = None

    def action_data(self) -> dict[str, str]:
        """Return the known facts as notification ``action_data`` fields."""
        fields = {
            "model": self.model,
            "llm_provider": self.llm_provider,
            "reasoning_effort": self.reasoning_effort,
        }
        return {key: value for key, value in fields.items() if value}


def read_recorded_turn_model(
    artifacts_dir: str | None,
    *,
    fallback_model: str | None = None,
    fallback_llm_provider: str | None = None,
) -> _RecordedTurnModel:
    """Return what *artifacts_dir* recorded, or the caller's pair without effort.

    The runner's in-memory model can be out of date, so the record wins. An
    effort is only returned with the model it was recorded for.
    """
    meta = read_transcript_agent_meta(artifacts_dir) if artifacts_dir else {}
    model = metadata_str(meta, "model")
    if model is None:
        return _RecordedTurnModel(
            model=fallback_model, llm_provider=fallback_llm_provider
        )

    provider = metadata_str(meta, "llm_provider")
    if provider is None and model == fallback_model:
        provider = fallback_llm_provider

    from sase.llm_provider.registry import honoured_reasoning_effort

    return _RecordedTurnModel(
        model=model,
        llm_provider=provider,
        reasoning_effort=honoured_reasoning_effort(
            provider, metadata_str(meta, "reasoning_effort"), model=model
        ),
    )
