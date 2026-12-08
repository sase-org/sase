"""Pluggy hook specifications for LLM provider plugins."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pluggy

from .types import InvokeResult, LLMInvocationOptions, ModelTier

if TYPE_CHECKING:
    from .retry_config import ProviderRetryConfig
    from .usage.types import UsageProbeContext
    from .usage_limit_config import ProviderUsageLimitConfig

hookspec = pluggy.HookspecMarker("sase_llm")
hookimpl = pluggy.HookimplMarker("sase_llm")


class LLMHookSpec:
    """Hook specifications mirroring :class:`LLMProvider` methods.

    Every method uses ``firstresult=True`` so pluggy returns the first
    non-``None`` result from the registered plugins.  Method names are
    prefixed with ``llm_`` to namespace them within the pluggy project.

    Metadata hooks (everything below ``--- Identity ---``) are called
    directly on each registered plugin instance by the registry module
    rather than through the pluggy hook-dispatch machinery — aggregating
    across plugins requires knowing which plugin produced each value, so
    callers iterate ``pm.list_name_plugin()`` and call the decorated
    methods on the instance.  The ``@hookspec`` decorator here documents
    the contract; ``@hookimpl`` on providers marks the implementing
    methods.
    """

    # --- Core dispatch ---

    @hookspec(firstresult=True)
    def llm_invoke(
        self,
        prompt: str,
        model_tier: ModelTier,
        suppress_output: bool,
        model_override: str | None,
        options: LLMInvocationOptions | None,
    ) -> InvokeResult: ...

    @hookspec(firstresult=True)
    def llm_resolve_model_name(self, model_tier: ModelTier) -> str: ...

    @hookspec(firstresult=True)
    def llm_instruction_delivery(self) -> dict[str, object] | None:
        """Return this provider's instruction-delivery plan, or omit for legacy.

        The mapping is ``{"root": SLOT, "subagent": SLOT}``. Each SLOT is
        ``{"status", "channel"?, "max_bytes"?, "reason"?}``. ``status`` is
        one of ``explicit``, ``inherits_native``, ``inherits_root``, or
        ``none``. The root slot may only be ``explicit`` or
        ``inherits_native``. A missing hook, a hook error, or an invalid
        return resolves to native discovery (legacy) for that invocation.
        """
        ...

    # --- Identity ---

    @hookspec(firstresult=True)
    def llm_provider_name(self) -> str: ...

    @hookspec(firstresult=True)
    def llm_provider_short_name(self) -> str:
        """Short label used in spawned-agent name suffixes (e.g. ``foo.cld``).

        Should be unique across providers. When omitted, the registry
        falls back to the provider entry-point name (``llm_provider_name``).
        """
        ...

    # --- Metadata ---

    @hookspec(firstresult=True)
    def llm_known_model_names(self) -> list[str]: ...

    @hookspec(firstresult=True)
    def llm_model_short_aliases(self) -> dict[str, str]: ...

    @hookspec(firstresult=True)
    def llm_supported_reasoning_efforts(self) -> list[str]:
        """Return the reasoning-effort levels this provider can apply.

        Omitting this optional hook means support is unknown, so consumers
        preserve recorded effort rather than assuming it was ignored.
        """
        ...

    @hookspec(firstresult=True)
    def llm_skill_template_context(self) -> dict[str, str]: ...

    @hookspec(firstresult=True)
    def llm_skill_deploy_subpath(self) -> str | None: ...

    @hookspec(firstresult=True)
    def llm_additional_skill_deploy_subpaths(self) -> list[str] | None: ...

    @hookspec(firstresult=True)
    def llm_cli_status_color(self) -> str | None: ...

    @hookspec(firstresult=True)
    def llm_autodetect_priority(self) -> int | None: ...

    @hookspec(firstresult=True)
    def llm_autodetect_cli_name(self) -> str | None: ...

    @hookspec(firstresult=True)
    def llm_auth_evidence(self) -> dict[str, object] | None:
        """Offline auth evidence for doctor checks.

        ``credential_paths`` are file or directory paths whose presence suggests
        local provider auth has been configured. ``api_key_env_vars`` are env
        var names that can carry provider credentials. Values must not contain
        secrets; doctor only reports names and path existence. Providers that
        need no authentication may set ``auth_not_required`` to ``True``.
        """
        ...

    @hookspec(firstresult=True)
    def llm_install_metadata(self) -> dict[str, object] | None:
        """Provider CLI install and update metadata.

        ``manager`` names the external package manager needed to install this
        provider CLI, such as ``npm``. ``package`` names the npm package
        ``sase agent-cli install`` runs ``npm install -g`` against when
        ``manager`` is ``npm``, and ``scope`` is an optional descriptive field
        used in diagnostic output. Providers may also
        declare ``display_name``, ``docs_url``, ``vendor`` (a secondary label
        such as ``"Anthropic"``, ``"OpenAI"``, ``"Google"``, ``"Alibaba"``,
        ``"SST"``, ``"xAI"``, or ``"Meta"``), ``self_update_argv``,
        ``version_argv`` (default ``["--version"]``), ``version_regex``,
        ``latest_version_package``, and ``brew_package``.

        CLIs distributed by a version channel rather than a package registry
        may declare ``latest_version_url`` (an HTTPS JSON endpoint) with
        ``latest_version_json_field`` (default ``version``), and
        ``version_compare`` as ``"pep440"`` (default), ``"natural"`` for
        orderable non-PEP 440 release ids, or ``"exact"`` for unorderable
        ids. ``self_update_env``, ``install_env``, and ``version_env`` are
        env overlays applied to the update command, the install command, and
        version probes, and
        ``manager: "script"`` with ``install_script_url`` marks a CLI that
        ``sase agent-cli install`` can fetch and run; ``install_dir`` and
        ``install_dir_env`` name where that installer writes the binary so
        SASE can report whether it landed on ``PATH``. Values must not contain
        secrets. Consumers must treat every field as optional so third-party
        providers remain compatible.
        """
        ...

    @hookspec(firstresult=True)
    def llm_interactive_cli(self) -> dict[str, object] | None:
        """How this provider's CLI is launched interactively, in a terminal.

        All keys are optional so third-party providers stay compatible:

        ``argv``        base argv; defaults to ``[llm_autodetect_cli_name()]``.
        ``args``        always-on interactive args.
        ``bypass_args`` args that skip this CLI's approval prompts.
        ``model_args``  argv fragment selecting a model; the literal ``{model}``
                        token is replaced with the configured model exactly once.
        ``env``         environment the CLI needs in interactive mode.
        ``menu_key``    preferred single-character shortcut.
        ``supported``   ``False`` marks a provider with no interactive CLI, which
                        excludes it from the tmux Agent launcher.

        Omitting the hook entirely means "launchable as the bare CLI name with no
        extra flags", so a new provider is usable the moment it declares a CLI.
        """
        ...

    @hookspec(firstresult=True)
    def llm_model_advisories(self) -> dict[str, dict[str, str]] | None:
        """Per-model advisories surfaced in model-selection UI.

        Maps a model id to ``{"severity": "warn"|"info", "label": <short>,
        "detail": <sentence>}``. ``label`` is a few words rendered inline next
        to the model; ``detail`` is the full sentence shown as secondary text.
        Use this for terms a user should see *at selection time* — discounted
        tiers that train on their inputs, preview models with no stability
        guarantee, free tiers with unusual retention.

        Omitting the hook means no advisories, and non-conforming entries are
        dropped rather than raising, so third-party providers stay compatible.
        """
        ...

    @hookspec(firstresult=True)
    def llm_default_retry_config(self) -> ProviderRetryConfig | None: ...

    @hookspec(firstresult=True)
    def llm_default_usage_limit_config(self) -> ProviderUsageLimitConfig | None:
        """Built-in usage-limit detection patterns for this provider.

        Omitting the hook means no built-in usage-limit detection for this
        provider, so third-party provider plugins stay compatible without
        implementing it. See ``usage_limit_config.py`` for the merge
        semantics applied on top of this built-in.
        """
        ...

    @hookspec(firstresult=True)
    def llm_hidden_from_model_pickers(self) -> bool | None:
        """Whether this provider should be hidden from model-selection UI.

        Providers that exist only for testing (e.g. ``fakey``) return
        ``True``. Hiding affects user-facing model selection surfaces only —
        the ACE model picker and ``%model`` completion catalog — and never
        changes routing, resolution, autodetect, or doctor output. Omitting
        this hook means "not hidden", so third-party providers stay
        compatible without implementing it.
        """
        ...

    @hookspec(firstresult=True)
    def llm_hidden_from_agent_cli_management(self) -> bool | None:
        """Whether this provider should be hidden from agent-CLI management.

        Internal or otherwise non-independently manageable providers return
        ``True`` to opt out of ``sase agent-cli`` inventory/update operations
        and the Admin Center's Updates → Agent CLIs surface. Hiding here does
        not affect routing, model resolution, autodetection, direct provider
        invocation, or doctor diagnostics. Omitting this hook means "visible",
        so third-party providers stay compatible without implementing it.
        """
        ...

    @hookspec(firstresult=True)
    def llm_usage_capabilities(self) -> dict[str, object] | None:
        """Static subscription-usage capability. Must do no I/O.

        Return ``{"probe": True}`` when ``llm_usage_probe`` is implemented,
        and ``{"passive_events": True}`` when the provider can emit fenced
        stream observations. ``min_probe_interval_seconds`` declares the
        fastest automatic re-probe cadence in seconds (finite, 60..=86400;
        out-of-range values are dropped). Omitting the hook means
        unsupported. The registry may cache this result; it must never
        include live observations.
        """
        ...

    @hookspec(firstresult=True)
    def llm_sync_ceiling_seconds(self) -> int | None:
        """Hard per-command synchronous kill ceiling, in seconds.

        The most time one synchronous command can run in the caller's
        provider harness before the harness kills it. ``None`` (or omitting
        the hook) means the provider declares no ceiling, so third-party
        providers stay compatible without implementing it.
        """
        ...

    @hookspec(firstresult=True)
    def llm_usage_probe(self, context: UsageProbeContext) -> dict[str, object] | None:
        """Collect a subscription-usage observation for *context*.

        Return a provider-usage observation dict, or ``None`` when this
        plugin does not collect usage. Unexpected exceptions are caught at
        the probe-runtime boundary. Observations must not be cached as
        provider metadata. Omitting the hook means unsupported.
        """
        ...
