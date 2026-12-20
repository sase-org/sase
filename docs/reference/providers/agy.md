---
title: Antigravity provider
description:
  Antigravity CLI command construction, model mapping, and provider-specific behavior.
---

# Antigravity provider

This page describes how SASE integrates Antigravity CLI for agent invocations.

## Antigravity (`agy`) Integration

The `AgyProvider` invokes Google's Antigravity CLI (`agy`), the replacement for the
retired consumer Gemini CLI. With agy 1.1.15 or newer, SASE requests the `stream-json`
output format and parses its event stream. Older parseable versions use the legacy
plain-stdout path and guarded local trajectory extraction.

### Command Construction {#command-construction-1}

```
agy --print-timeout <duration> --model <model> --dangerously-skip-permissions --add-dir <workspace> [--output-format stream-json] --print <prompt>
```

The output-format option is used when agy is at least 1.1.15 or its version is unknown;
a known older version keeps the plain-stdout path. The 1.1.15 floor avoids non-ASCII
delta corruption in earlier stream-json releases.

The prompt is passed as the value of `--print` (not on stdin) as a single argv element,
so prompts containing quotes, newlines, or shell metacharacters are never
shell-interpolated. `--print-timeout` defaults to `24h` (Antigravity's own `5m` default
is too short for long agentic runs) and is a Go duration string.

SASE pins Antigravity to the agent workspace in two ways: it launches the subprocess
with `cwd=<workspace>` and passes `--add-dir <workspace>` to the CLI. The workspace is
resolved from `SASE_ACTIVE_PROJECT_DIR`, then provider project and workspace env vars,
and finally the current working directory.

Because the current Antigravity CLI does not document a stable stdin or prompt-file
contract for print mode, SASE cannot fall back to streaming the prompt when that single
argv element becomes too large for the OS. `AgyProvider` therefore rejects prompts above
a conservative 120 KiB UTF-8 guard before spawning `agy`, with an error that names the
upstream argv transport limitation and asks the user to reduce the prompt or use a
stdin-capable provider.

Before invoking `agy --print`, SASE wraps the user prompt with a compact print-mode
directive. It tells the model that tool approval has already been granted by
`--dangerously-skip-permissions`, commands must run synchronously, background tasks
should not be used because print mode has no event loop for later notifications, and the
final answer must be written directly to stdout.

### Print-Mode No-Progress Recovery

Antigravity's `run_command` tool can dispatch long-running commands as background tasks.
In an interactive Antigravity session, the UI can deliver the later completion
notification and the model can continue. In `agy --print`, SASE starts a single
non-interactive process and reads stdout; there is no follow-up event loop. Some models
therefore end the print turn with prose such as "I will wait to be notified" or "please
approve the command" even though the subprocess exits `0`.

`AgyProvider` treats those replies as no-progress, not success. When the supported
trajectory extractor is available, SASE first checks the structural diff: zero tool-use
steps or a final pending/backgrounded `run_command` step triggers recovery. With
stream-json, a tool still pending at EOF (`stream_pending_run_command`) triggers the
same recovery, while text mode falls back to a conservative planning-only/waiting
heuristic. SASE then restarts `agy --print` with accumulated context and a
provider-local continuation nudge that asks the model to run tools synchronously and
output the final answer. If the reply still makes no progress after the bounded
continuation budget, `invoke()` raises `LLMInvocationError` so the run fails loudly
instead of writing a false-success answer.

A no-progress reply does not always retry. When the cycle ends with a durable staged
handoff or a new `final_submission.json` acceptance, the turn returns that reply through
the normal result path — even with a zero or exhausted continuation budget — and the
host owns validation, finalizers, and any declaration recovery. A malformed staged
record still fails loudly instead of preparing a second handoff. An unchanged
pre-existing submission, a rejected attempt, or a missing artifacts directory does not
suppress the bounded retry.

### Model Mapping {#model-mapping-1}

`agy` stable model slugs are used verbatim, matching `agy models` output. The tier
defaults are:

<!-- BEGIN GENERATED: model-tiers-agy -->

| Tier    | Model                    |
| ------- | ------------------------ |
| `large` | `gemini-4-hydrogen-high` |
| `small` | `gemini-4-hydrogen-low`  |

<!-- END GENERATED: model-tiers-agy -->

All other `agy models` slugs remain reachable through the model picker, configured
aliases, and provider/model directives such as `%m:agy/gemini-4-hydrogen-high`. Whether
a shipped size alias currently routes to an Antigravity member is visible in the
generated [shipped size-alias defaults](models.md#implicit-role-aliases).

Gemini 4 Neon is catalogued as `gemini-4-neon-xhigh`, `gemini-4-neon-high`,
`gemini-4-neon-medium`, and `gemini-4-neon-low`; effort is chosen by the slug variant.
Antigravity serves it to Google AI Pro (paid plans, or on trial with eligible premium
devices), Google AI Ultra, and eligible Gemini Enterprise accounts, and `agy` fails the
run when the signed-in account lacks access.

Gemini 4 Carbon is catalogued as `gemini-4-carbon-high`, `gemini-4-carbon-medium`, and
`gemini-4-carbon-low`; effort is chosen by the slug variant. Antigravity serves it to
paid Google AI Pro plans, Google AI Ultra, and eligible Gemini Enterprise accounts, and
`agy` fails the run when the signed-in account lacks access. Carbon has no `-xhigh`
variant.

Gemini 4 Argon is catalogued as `gemini-4-argon-high`, `gemini-4-argon-medium`, and
`gemini-4-argon-low`; effort is chosen by the slug variant. Antigravity serves it only
on Gemini Enterprise subscriptions, and `agy` fails the run when the signed-in account
lacks access.

Gemini 4 Hydrogen is catalogued as `gemini-4-hydrogen-xhigh`, `gemini-4-hydrogen-high`,
`gemini-4-hydrogen-medium`, and `gemini-4-hydrogen-low`; effort is chosen by the slug
variant. Hydrogen works on every plan and carries no access advisory. Neon and Hydrogen
are the only agy families with an `-xhigh` rung.

For that reason the agy tier defaults stay on Gemini 4 Hydrogen — `large` on
`gemini-4-hydrogen-high` and `small` on `gemini-4-hydrogen-low` — while Gemini 3.8 Flash
and Gemini 4 Argon are now Enterprise-only.

The five shipped size aliases now route Gemini through Carbon as the `@xlarge` fallback,
Neon xhigh on `@large`, and Hydrogen on `@medium`, `@small`, and `@xsmall`. Flash is no
longer a shipped pool member. See the generated
[shipped size-alias defaults](models.md#implicit-role-aliases) for the current
selectors.

A Neon or Carbon access error at invocation does **not** fall through to the next
fallback candidate. Alias routing only checks whether the `agy` Alias routing only
checks whether the `agy` executable is present; it cannot establish plan entitlement,
and `agy models` is a separate discovery step. If a paid member fails at invoke time,
override that size with an explicit Hydrogen target such as:

```yaml
llm_provider:
  model_aliases:
    builtin:
      large:
        "claude/opus@high | codex/gpt-6.3-astra@xhigh | agy/gemini-4-hydrogen-xhigh"
```

Antigravity has no `@effort` suffix. Effort is the last token of the slug (`-xhigh`,
`-high`, `-medium`, `-low`). Attaching `@high` to an `agy/` member raises
`LLMInvocationError` at invoke time. `%effort:high` and `%model:@xlarge@medium` are
explicit overlays: they fail on an Antigravity pick for the same reason. Prefer the
Hydrogen slug above, or a concrete non-agy model, until a shared pre-consumption guard
rejects incompatible overlays.

### Environment Variables {#environment-variables-1}

| Variable                                 | Description                                                        |
| ---------------------------------------- | ------------------------------------------------------------------ |
| `SASE_AGY_PATH`                          | Path to the Antigravity CLI binary (default: `"agy"`).             |
| `SASE_AGY_PRINT_TIMEOUT`                 | Override the `agy --print-timeout` Go duration (default: `"24h"`). |
| `SASE_AGY_MAX_NO_PROGRESS_CONTINUATIONS` | Override the no-progress continuation cap (default: `2`).          |
| `SASE_AGY_LARGE_ARGS`                    | Extra args for the `large` tier (after `SASE_LLM_LARGE_ARGS`).     |
| `SASE_AGY_SMALL_ARGS`                    | Extra args for the `small` tier (after `SASE_LLM_SMALL_ARGS`).     |

### Skill Deployment

`sase skill init -p agy` writes generated SASE skills to
`~/.gemini/antigravity-cli/skills/`, the documented Antigravity global skill path. The
leading `.gemini` here is an Antigravity-owned path, not a Gemini CLI path.

### Structured Artifacts {#structured-artifacts-parity-gap}

For agy 1.1.15 and newer, SASE parses `--output-format stream-json` and writes these
artifacts as events arrive:

- **Live reply:** assistant response deltas append to `live_reply.md`, with chunk
  timestamps in `live_reply_timestamps.jsonl`.
- **Tool-call timeline:** tool events append normalized rows to `tool_calls.jsonl` with
  `runtime="agy"` and `source="stream"`. A `step_update` with `state: ACTIVE` opens the
  tool, while `DONE` and `ERROR` both settle it; either terminal state without a prior
  `ACTIVE` still writes its `ToolUse` row first. `ERROR` always records a `failure`
  result, even without populated error detail, and clears the tool from pending work so
  EOF does not add a second `interrupted` row. Tools left without a terminal event keep
  the existing `interrupted` row at stream close. The older plain-stdout fallback may
  append `source="trajectory"` rows when the guarded local trajectory extractor is
  enabled for that agy version. The TUI shows these in the
  [Agents Tab LLM Calls Panel](../tui/agents-deck-panels.md#agents-tab-llm-calls-panel).
- **Usage:** result token counters populate `InvokeResult.usage` and `usage.json`, using
  the shared `input_tokens`, `output_tokens`, `cache_read_input_tokens`, and
  `cache_creation_input_tokens` fields. Usage from continuation cycles is accumulated.
- **Run metadata:** `run_metadata.json` records `runtime="agy"` and, when present,
  `agy_conversation_id` and `model_id`.

The stream does not include thinking summaries. SASE reads them separately from agy's
local `brain/<conversation_id>/.system_generated/logs/transcript.jsonl` file. The
display-only tail fails soft: a missing or unreadable transcript does not affect the
reply stream. Each eligible summary appears as a plain timestamped chunk in
`live_reply.md` (with no `> ` blockquote prefix); the displayed text is capped at about
900 characters, while the full text and timestamp are appended to
`codex_thinking.jsonl`. Thinking summaries never enter the returned answer,
`response.md`, usage, or no-progress classification.

Below agy 1.1.15, the legacy plain-stdout path continues to write live reply artifacts
and may use the guarded trajectory extractor. It does not provide stream-derived usage
or the transcript thinking tail.

### Timer Display {#timer-display-1}

While waiting for a response, a `Waiting for Antigravity` spinner is shown (unless
`suppress_output` is `True`).

## Related

- [Providers and models](index.md) — the provider integration overview.
- [Models and aliases](models.md) — model names and tier defaults.
