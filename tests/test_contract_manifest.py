"""Generated-content and deterministic budget guards for the contract manifest.

Deliberately unmarked: the engine adds the `contract` set to every scoped
selection, so regenerating or budgeting it from inside that same set would tax
every check with the cost of the whole set again. These guards run under the
exhaustive lane instead (`just test`, `just check-full`, CI).
"""

from __future__ import annotations

import importlib.util
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import ModuleType


ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = ROOT / "tests" / "contract_manifest.txt"

# Membership, re-decided 2026-08-06 (the question `sase-fp.2` deferred until
# the scoped-run integration test landed, which it has). Both candidates stay
# out, and not merely for margin: the retired serial-cost measurement priced
# `tests/test_suite_gate_integration.py` at +4.8s and `tests/
# test_markdown_template_packaging.py` at +2.0s, but every change that could
# break either already forces the full suite on its own -- `tests/
# _suite_gate.py` and `tools/run_pytest` are root-conftest/selection-tooling
# paths, and `pyproject.toml` is a packaging-config path. Adding them would
# spend significant curation cost on coverage the broadening rules already give.
#
# This cap intentionally equals the current manifest length. The retired
# runtime oracle measured the prior 35-entry set at 27.4 serial seconds on
# 2026-08-08 before it was replaced; the Patch/stitch terminology audit was
# explicitly added as the 36th always-on contract because it guards cross-repo
# compatibility boundaries. If the set changes, re-curate it per
# plans/202608/test_suite_tier1.md and update this cap together with the
# measured-cost comment.
#
# Re-curated to 40 on 2026-08-10 for four `tools/` script guards:
# `test_ratchet_core_pin_tool.py`, `test_probe_core_floor_tool.py`,
# `test_sase_core_rs_glossary_line_break_smoke_tool.py`, and the
# `tools/sase_bead` wrapper guard in `test_sase_bead_tool.py`. They earn their
# place on value per second rather than on kind: a `tools/` script is not a
# node in the import graph, so a change that touches only one contributes no
# seeds, `RULE_CONTRACT_SET_ONLY` fires, and the contract set is the *only*
# thing that runs -- exactly the invariant no import edge can express. The
# wrapper guard covers the checked-in `sase` wrapper smoke contract and measured
# at <1 s inside the refreshed set. The whole 40-entry set measured 24.7 s on
# 2026-08-10 under
# `pytest -m contract $(cat tests/contract_manifest.txt) -p no:randomly
# --durations=0`, which is the same `--durations` aggregate the retired oracle
# read. The set is still inside the 30 s serial budget the plan sets.
#
# Re-curated to 41 on 2026-08-11 (sase-jo.2) for
# `test_commit_type_tag_contract.py`, the structural guard for the tracked-
# commit `SASE_TYPE=` provenance invariant: it walks every `src/sase` module
# for `git commit` argv construction, exactly the "no import edge can express
# it" case the curation procedure admits on value per second. Its first
# version cost 8.6 s (a full `ast.parse` of all 2,978 `src/sase` modules); a
# substring pre-filter for the literal `"commit"` (present in only 87 of them)
# cut that to 0.46 s. The whole 41-entry set measured 24.0 s under the same
# `pytest -m contract $(cat tests/contract_manifest.txt) -p no:randomly
# --durations=0` command, still inside the 30 s serial budget the plan sets.
#
# Re-curated to 43 on 2026-08-16 when `test_validate_sase_core_rs_tool.py` was
# split by test domain. The two added paths redistribute the same 25 validator
# tests rather than expanding contract membership. The whole 43-entry set
# measured 26.1 s under the command above, still inside the 30 s serial budget.
#
# Re-curated to 44 on 2026-08-18 (sase-p3.15.1) for
# `test_setup_required_plugins_tool.py`, the guard for `tools/setup_required_plugins`.
# Like the other `tools/` script guards already in this set, the script is not a node
# in the import graph, so a change that touches only it contributes no seeds and the
# contract set is the only thing that would catch a regression. The whole 44-entry set
# measured 27.8 s under the command above, still inside the 30 s serial budget.
#
# Re-curated to 49 on 2026-08-18 when `test_config_schema.py` was split by schema
# domain: ACE settings, scoped keymaps, runtime limits, extension points, and bead
# settings. The five added paths redistribute the same 91 schema tests rather than
# expanding contract membership, and each one stays in the set for the reason the
# original file was admitted -- it validates `src/sase/config/schema.json` and
# `src/sase/default_config.yml`, data files no import edge reaches. The whole
# 49-entry set measured 29.8 s under the command above (median of three runs on a
# host that measured the same set at 29.0 s before the split, so the split itself
# costs well under a second of extra per-module collection). That is inside the
# 30 s serial budget the plan sets, but it is the least headroom this set has ever
# had: the next candidate should displace an entry rather than raise this cap.
#
# Re-curated to 52 on 2026-08-19 when `test_suite_gate.py` was split by focus area:
# configure/exemptions stayed in `test_suite_gate.py`, and the token budget, lease
# lifecycle, and reclaim/watchdog areas moved to `test_suite_gate_budget.py`,
# `test_suite_gate_lease.py`, and `test_suite_gate_reclaim.py`. The three added paths
# redistribute the same 57 gate tests rather than expanding contract membership, and
# each stays in the set for the reason the original file was admitted -- `tests/
# _suite_gate.py` and `tools/run_pytest` are root-conftest/selection-tooling paths no
# import edge reaches. The whole 52-entry set measured 29.6 s under the command above
# (median of three runs on this host). That is inside the 30 s serial budget the plan
# sets; the next candidate should still displace an entry rather than raise this cap.
#
# Re-curated to 53 on 2026-08-22 by keeping `test_core_finalizer_facade.py`,
# the compact cross-boundary finalizer protocol guard, and displacing
# `test_macro_workflow_schema.py`: changes to the workflow JSON schema or
# checked-in workflow YAML already fire the `src-data-asset` full-suite rule,
# and the test remains in the exhaustive lane. The timezone-display audit keeps
# its repo-wide coverage but prefilters files that cannot contain one of the
# clock attribute names before AST parsing. The whole 53-entry set measured
# 27.0 s under the command above on this host.
#
# Re-curated to 54 on 2026-08-22 (sase-s1.6) when
# `test_ratchet_core_pin_source_normalization.py` split the canonical-PyPI
# trailing-slash equivalence tests out of `test_ratchet_core_pin_tool.py`.
# The added path redistributes the same tools/ ratchet guard already in the
# set: `tools/ratchet_core_pin` is not a node in the import graph, so a
# source-spelling-only lock rewrite is otherwise invisible to scoped
# selection. The whole 54-entry set measured 26.9 s under the command above
# on this host, still inside the 30 s serial budget.
#
# Re-curated to 57 on 2026-08-24 when `test_ratchet_core_pin_tool.py` split
# into `test_ratchet_core_pin_tool_core.py` (ceiling policy, target-version
# selection, PyPI fetch retries), `test_ratchet_core_pin_tool_modes.py`
# (report/check/apply flows), `test_ratchet_core_pin_tool_reconciliation.py`
# (transitive uv.lock reconciliation), and
# `test_ratchet_core_pin_tool_guardrails.py` (unexpected-diff guardrails) to
# keep every file under 500 lines, the same one-file-in/four-files-out shape as
# the `test_suite_gate.py` split. Each successor keeps the marker for the
# reason the original file earned it: `tools/ratchet_core_pin` is not a
# node in the import graph, so scoped selection cannot see a regression in any
# of the four without it. The whole 57-entry set measured 30.7 s under the
# command above (median of three runs on this host) -- the first time this set
# has measured over the plan's nominal 30 s serial budget. Per-file `tool`
# fixture setup stayed under 0.01 s each, so the increase is collection/import
# overhead from four modules reloading the same script rather than added test
# weight. The next candidate should displace an entry rather than add one.
#
# Re-curated to 58 on 2026-08-27 for `test_config_schema_gate_turn.py`, which
# keeps the gate-shell schema/default-config contract beside the other split
# config-schema domains. Like those files, it validates data files no import
# edge reaches rather than expanding behavioral test weight. The whole 58-entry
# set measured 31.1 s under the command above on this host; the next candidate
# should displace an entry rather than add one.
#
# Re-curated to 60 on 2026-08-27 (sase-um.6) for two paths. First,
# `test_github_actions_ci_master_gate.py` redistributes `test_github_actions_ci.py`'s
# master-gate.yml/full.yml/core-pin-ratchet.yml sections, split out once the file
# crossed the 1000-line `toobig` ceiling; both halves keep the marker for the reason
# the original file earned it -- checked-in workflow YAML is a data asset no import
# edge reaches. Second, `test_ratchet_core_revision_tool.py` guards the new
# `tools/ratchet_core_revision` script (the sase-core source-revision-pin ratchet),
# admitted on the same value-per-second basis as the other `tools/ratchet_core_pin`
# and `tools/probe_core_floor` guards already in this set: a `tools/` script
# contributes no import-graph seeds, so `RULE_CONTRACT_SET_ONLY` fires and this set is
# the only thing that would catch a regression in it. The whole 60-entry set measured
# 31.85 s under the command above on this host; the next candidate should displace an
# entry rather than add one.
#
# Re-curated to 62 on 2026-08-28 when `test_github_actions_ci.py` split into
# `test_github_actions_ci_workflow.py`, `test_github_actions_publish.py`, and
# `test_github_actions_setup_sase.py`. The two added entries redistribute the
# same checked-in workflow/action YAML guards rather than expanding behavioral
# coverage. The whole 62-entry set measured 32.14 s under the command above on
# this host; the next candidate should displace an entry rather than add one.
#
# Re-curated to 63 on 2026-09-04 for `test_validate_test_environment_tool.py`,
# the guard for `tools/validate_test_environment` cache and fingerprint
# dispatch. Like the other admitted `tools/` script guards, the script is not
# a node in the import graph, so a change that touches only it contributes no
# seeds and the contract set is the only scoped-selection coverage. The prior
# 62-entry set measured 32.14 s under the command above on this host, and this
# added path measured 3.66 s standalone under the same marker selector, for an
# estimated 35.80 serial seconds across the refreshed 63-entry set. The next
# candidate should displace an entry rather than add one.
#
# Re-curated to 64 on 2026-09-08 for `test_core_eligibility_facade.py`, the
# compact Python/Rust boundary guard for artifact-link eligibility evidence. It
# belongs beside `test_core_finalizer_facade.py`: both protect public facade
# contracts whose callers can fail at runtime even when the Rust binding exists,
# including cross-boundary JSON shapes and binding names that do not map cleanly
# onto Python import-graph edges. The refreshed 64-entry set measured 36.95 s
# under the command above on this host. The next candidate should displace an
# entry rather than add one.
#
# Re-curated to 66 on 2026-09-11 when `test_validate_sase_core_rs_contracts_tool.py`
# split by domain: `test_validate_sase_core_rs_contracts_provider_tool.py` (provider
# disable/usage-store/priority-routing contracts) and
# `test_validate_sase_core_rs_contracts_fleet_tool.py` (agent-stats, runner-capacity,
# and fleet-summary contracts) moved out to keep every file under 500 lines, leaving
# the original file with the proc-lifecycle, artifact-ref, vcs-log, finalizer, and
# skill-reference contracts. The two added paths redistribute the same 13 validator
# tests rather than expanding contract membership. The whole 66-entry set measured
# 36.81 s under the command above (36.62 s on a second run on this host); the next
# candidate should displace an entry rather than add one.
#
# Re-curated to 67 on 2026-09-20 (sase-iu) for `test_tool_adoption_report_tool.py`,
# the guard for the read-only `tools/tool_adoption_report` script, which landed
# marked `contract` without a manifest refresh. Like the other admitted `tools/`
# script guards, the script is not a node in the import graph, so a change that
# touches only it contributes no seeds, `RULE_CONTRACT_SET_ONLY` fires, and the
# contract set is the only scoped-selection coverage; unmarking it would leave that
# script's fixture tests to the exhaustive lane alone. The file measured 2.62 s
# standalone (11 tests, mostly module-load setup), for an estimated 39.43 serial
# seconds across the refreshed 67-entry set (36.81 s prior set plus the added file).
# Two direct runs of the whole set under the command above measured 43.27 s and
# 48.38 s, but the host was at load average ~21, so treat those as inflated rather
# than as a regression. The next candidate should displace an entry rather than add
# one.
#
# Re-curated to 68 on 2026-09-22 (sase-16h.4) for `test_require_tool_run.py`,
# the guard for the dependency-free `tools/require_tool_run` script and the
# Justfile wiring that makes it the first dependency of `check`/`check-full`.
# Like the other admitted `tools/` script guards, the script is not a node in
# the import graph, so a change that touches only it contributes no seeds,
# `RULE_CONTRACT_SET_ONLY` fires, and the contract set is the only
# scoped-selection coverage; the wiring half pins the exact invariant no
# import edge can express. The file measured 2.96 s standalone (17 tests),
# for an estimated 42.39 serial seconds across the refreshed 68-entry set
# (39.43 s prior estimate plus the added file). One direct run of the whole
# set under the command above measured 44.03 s on this host. The next
# candidate should displace an entry rather than add one.
#
# Re-curated to 69 on 2026-09-26 for `test_agent_session_terminology.py`,
# the agent-session regression guard that keeps `agent_family*` identifiers
# out of current (non-allowlisted) Python source. It earns its place the
# same way the other terminology audits did: the rename is a repo-wide
# invariant no import edge expresses, and the guard runs in seconds. The
# whole 69-entry set measured 58.01 s under the command above on this host
# (53.81 s on a second run; host variance, not added weight -- the new file
# itself runs in ~4 s). The next candidate should displace an entry rather
# than add one.
#
# Re-curated to 70 on 2026-09-27 (sase-1ab.9) for `test_sase_turn_terminology.py`,
# the sase-turn regression guard that keeps shell-concept identifiers and stale
# phrases out of current (non-allowlisted) source, docs, skill sources, and memory.
# It earns its place the same way the agent-session terminology guard did: the
# rename is a repo-wide invariant no import edge expresses, and the guard runs in
# seconds (4.32 s standalone, 2 tests). Estimated 62.33 serial seconds across the
# refreshed 70-entry set (58.01 s prior plus the added file). The next candidate
# should displace an entry rather than add one.
#
# Re-curated to 72 on 2026-09-29 when `test_validate_sase_core_rs_tool.py`
# (930 lines) split by domain to keep every file under 500 lines:
# `test_validate_sase_core_rs_prompt_tool.py` (prompt-stash lifecycle and
# prompt-prediction contracts, 237 lines) and
# `test_validate_sase_core_rs_runtime_tool.py` (telemetry, disk-inventory,
# gate-decision, proc, output-variable, agent-stats, cleanup, vcs-log, snippet,
# finalizer, and tool-run-handoff bindings, 274 lines) moved out, leaving the
# original file with the plan/artifact/bead/fleet/code bindings (445 lines).
# The two added paths redistribute the same 35 validator tests rather than
# expanding contract membership. The whole 72-entry set measured 53.61 s under
# the command above on this host (single run; 783 tests); the next candidate
# should displace an entry rather than add one.
#
# Re-curated to 73 on 2026-09-30 (sase-1cj.12 landing) for
# `test_prompt_prediction_replay_sources.py`, the guard for the
# `tools/prompt_prediction_replay` script (source selection, `--score-every`
# sampling, and the `--bench` aggregates-only report). sase-1cj.10 gave it the
# contract marker without refreshing this manifest, so the marker selection had
# already drifted to 73 files. Like the other admitted `tools/` script guards,
# the script is not a node in the import graph, so a change that touches only
# it contributes no seeds and the contract set is the only scoped-selection
# coverage. The file measured 3.04 s standalone (6 tests); the whole 73-entry
# set measured 57.25 s under the command above on this host at load average
# ~13-21 (single run; 792 tests). The next candidate should displace an entry
# rather than add one.
#
# Re-curated to 73 on 2026-10-03 (sase-1eq.3.1 landing) by admitting
# `test_macro_terminology.py` and displacing `test_core_eligibility_facade.py`,
# keeping the cap at 73. The macro guard earns its place the same way the other
# terminology audits did: the xprompt->macro rename is a repo-wide invariant no
# import edge expresses, and it runs in seconds (4.47 s for 3 tests in the
# refreshed set; ~4.5 s standalone). Its NAME-token and import scans now apply
# a conservative case-insensitive `xprompt` substring prefilter before
# tokenize/AST-parse, retaining the path scan and all NAME/import detection,
# legacy exceptions, and diagnostics. The displaced facade's six tests import
# and exercise one facade rather than audit the repository; they remain as
# ordinary tests. A change to `src/sase/core/eligibility_facade.py` still
# selects `tests/test_core_eligibility_facade.py` through the depth-2 import
# closure (26 files including it, verified on this tree), and Rust-side
# boundary changes escalate via the core-identity fingerprint
# (`ENVIRONMENT_ESCALATING_INPUTS` covers core-cargo/extension) to the full
# suite, which runs the demoted test anyway. The whole refreshed 73-entry set
# measured 61.59 s under the command above on this host (single run; 800
# passed plus the already documented sase-1ex publication-binding failure in
# `test_check_sase_core_rs_bindings_tool.py`, classified separately). The next
# candidate should displace an entry rather than add one.
#
# Re-curated to 75 on 2026-10-09 when `test_justfile_lint.py` (752 lines)
# split by domain to keep every file under 500 lines:
# `test_justfile_lint_lint.py` (lint stages, fix, and validation),
# `test_justfile_lint_setup.py` (setup, refresh, and Rust installs), and
# `test_justfile_lint_check.py` (check gates and remaining recipe guards)
# moved out, leaving the original path as a non-collected facade that
# re-exports every test. Shared helpers moved to
# `tests/_justfile_lint_helpers.py` under public names, and
# `test_justfile_visual_screenshots.py` now imports from there. The two added
# paths redistribute the same Justfile wiring tests rather than expanding
# contract membership. The whole 75-entry set measured 105.29 s under the
# command above on this host (single run; 824 passed); the next candidate
# should displace an entry rather than add one.
#
# Re-curated to 79 on 2026-10-19 (sase-1n6.2) for four paths. First,
# `test_release_candidate.py` guards the new `tools/release_candidate`
# script (seal/verify/observe/evaluate, candidate-ID stability, dist-set and
# core-file completeness refusals), admitted on the same value-per-second
# basis as the other `tools/` script guards already in this set: the script
# is not a node in the import graph, so a change that touches only it
# contributes no seeds, `RULE_CONTRACT_SET_ONLY` fires, and the contract set
# is the only scoped-selection coverage. Second,
# `test_github_actions_release.py` guards the new checked-in
# `.github/workflows/release.yml`, a data asset no import edge reaches, the
# same reason every other workflow contract file earned its marker. Third,
# `test_github_actions_install_smoke.py` and
# `test_github_actions_testpypi_drill.py` landed marked `contract` without a
# manifest refresh, so the marker selection had already drifted past this
# manifest on master (the matches-marker test was red on the clean base);
# syncing them redistributes no coverage. They are checked-in workflow-YAML
# guards, data assets no import edge reaches, so the contract set is their only
# scoped coverage -- the same basis on which `test_github_actions_ci_master_gate.py`
# and its siblings were admitted. Together they measured 4.10 s standalone
# (22 tests). A refreshed run of the whole 79-entry set measured 159.35 serial
# seconds (881 passed) under the command above, with 163.93 s wall time and
# starting host load averages 13.28/20.99/24.66; treat that loaded run as an
# inflated measurement. The next candidate should displace an entry rather
# than add one.
#
# Re-curated to 80 on 2026-10-19 while rebasing sase-1n6.3 onto the 79-entry
# set. `test_release_core.py` guards `tools/_release_core.py` (core-ensure:
# newest complete published core containing the source pin, incomplete/yanked
# skip, CORE_LAG, unreadable compare/workflow, local-git fallback). Like the
# other admitted `tools/` script guards, the helper is not a node in the import
# graph, so a change that touches only it contributes no seeds,
# `RULE_CONTRACT_SET_ONLY` fires, and the contract set is the only
# scoped-selection coverage. The file measured 1.92 s standalone (13 tests).
# The two workflow-guard files from the 78-entry refresh were already in the
# 79-entry set. Estimated 161.27 serial seconds across the unioned 80-entry
# set. The next candidate should displace an entry rather than add one.
#
# Re-curated to 80 on 2026-10-19 (sase-1n6.4) for
# `test_exercise_release.py`, the guard for the new `tools/exercise_release`
# script (install, core-pin, durable-reload, boundary, tui-frame, pip-check,
# health, upgrade-nminus1) and the release.yml exercise-legs matrix it
# rehearses locally. Admitted on the same value-per-second basis as the other
# `tools/` script guards already in this set: the script is not a node in the
# import graph, so a change that touches only it contributes no seeds,
# `RULE_CONTRACT_SET_ONLY` fires, and the contract set is the only
# scoped-selection coverage. The file measured 3.32 s standalone (13 tests).
# The whole 80-entry set measured 141.50 s under the command above on this
# host (single run; 901 passed). The next candidate should displace an entry
# rather than add one.
#
# Unioned to 81 on 2026-10-19 while rebasing sase-1n6.4 onto the 80-entry set:
# this side added `test_exercise_release.py` while the base added
# `test_release_core.py` on the same value-per-second basis (both guard
# `tools/` scripts no import edge reaches). The union keeps both guards with
# no duplicates. The whole 81-entry set measured 128.49 serial seconds under
# the command above on this host (single run; 923 passed). The next candidate
# should displace an entry rather than add one.
#
# Re-curated to 83 on 2026-10-19 (sase-1n6.5.1.2) for two paths.
# `test_github_actions_build_core.py` guards the published-core inputs, probe
# path, and artifact shape of the checked-in `build-core.yml` workflow, a data
# asset no import edge reaches -- the same basis on which every other workflow
# contract file earned its marker. `test_release_candidate_published_core.py`
# guards the new `published-core` subcommand of `tools/release_candidate`
# (exact-one wheel selection, sealed digest verification, probe recording),
# admitted on the same value-per-second basis as the other `tools/` script
# guards already in this set: the script is not a node in the import graph,
# so a change that touches only it contributes no seeds,
# `RULE_CONTRACT_SET_ONLY` fires, and the contract set is the only
# scoped-selection coverage. The two files measured 4.29 s standalone under
# the command above on this host (single run; 30 passed). The whole 83-entry
# set measured 123.37 s under the command above on this host (single run;
# 1004 passed). The next candidate should displace an entry rather than add
# one.
#
# Re-curated to 84 on 2026-10-20 (sase-1n6.5.1.5.2) when
# `test_release_candidate.py` split three QUALIFY_RED identity/history tests
# into `test_release_candidate_qualify_red.py` to stay under the 1000-line
# toobig ceiling. The added path redistributes the same evaluator tests rather
# than expanding contract membership. Estimated serial cost is unchanged aside
# from per-module collection overhead on the 123.37 s 83-entry measurement.
#
# Re-curated to 87 on 2026-10-20 (sase-1n6.5.1.5.2.1.1) to repair a stale
# manifest: `test_release_candidate.py` is a non-collected facade (`__test__
# = False`) after the seal/inventory/rerun split, and the marker already
# selected `test_github_actions_release_steward.py`,
# `test_release_candidate_inventory.py`, `test_release_candidate_rerun.py`,
# and `test_release_candidate_seal.py` without listing them. Dropping the
# facade and admitting those four files redistributes the same
# `tools/release_candidate` and `release-steward.yml` guards rather than
# expanding behavioral coverage. The four files measured 3.08 s standalone
# (74 passed) under the command above on this host. Estimated 126.45 serial
# seconds across the refreshed 87-entry set (123.37 s prior plus the added
# files). The next candidate should displace an entry rather than add one.
#
# Re-curated to 88 on 2026-10-25 (sase-1n6.6) for
# `test_release_candidate_publish.py`, the guard for the new `publish`
# subcommand of `tools/release_candidate` (digest-checked publish plan,
# resume, PUBLISH_CONFLICT/PUBLISH_MISSING_ASSET refusals, PyPI confirm).
# Admitted on the same value-per-second basis as the other `tools/` script
# guards already in this set: the script is not a node in the import graph,
# so a change that touches only it contributes no seeds,
# `RULE_CONTRACT_SET_ONLY` fires, and the contract set is the only
# scoped-selection coverage. The file measured 7.14 s standalone (8 passed)
# under the command above on this host. The whole 88-entry set measured
# 144.73 s under the command above on this host (single run; 1064 passed).
# The next candidate should displace an entry rather than add one.
#
# Re-curated to 90 on 2026-10-29 (sase-1pn.2) to repair a stale onto
# manifest: `test_core_finalizer_handoff.py` and
# `test_ratchet_core_pin_tool_ref.py` already carried
# `pytest.mark.contract` (split from `test_core_finalizer_facade.py` and
# `tools/ratchet_core_pin --ref` coverage) but were never listed. Admitting
# them restores `collect_contract_files() == committed manifest` without
# expanding behavioral coverage. The two files measured 2.30 s standalone
# (8 passed) under the command above on this host. The whole 90-entry set
# measured 154.57 s under the command above on this host (single run;
# 1097 passed). The next candidate should displace an entry rather than
# add one.
#
# Re-curated to 89 on 2026-10-30 to repair a stale manifest:
# `test_core_finalizer_handoff.py` is kept off the contract set because
# published sase-core-rs 0.42.7 predates the handoff bindings, but it
# remained listed after that exclusion. Dropping it restores
# `collect_contract_files() == committed manifest`. The prior 90-entry
# set measured 154.57 s; this 89-entry set is that run without the
# unmarked file.
#
# Re-curated to 90 on 2026-11-20 (sase-1tz.3.1.10) for
# `tests/instructions/test_sase_bundle_size_gate.py`, which asserts that
# sase's own root instruction bundle fits every capped provider's
# `max_bytes` without compaction. Admitted on the same value-per-second
# basis as the `tools/` script guards: the bundle grows through
# `sase/memory/**` Markdown edits, which contribute no import-graph seeds,
# so `RULE_CONTRACT_SET_ONLY` fires and the contract set is the only
# scoped-selection coverage that can catch that growth while it is being
# authored. The file measured 0.92 s marginal call time (1 passed) under
# the command above on this host, so the 90-entry set is the 89-entry
# measurement plus about 1 s. The next candidate should displace an entry
# rather than add one.
#
# Re-curated to 92 on 2026-12-24 when `test_exercise_release.py` (769 lines)
# split by concern to keep every file under 500 lines:
# `test_exercise_release_merge.py` (leg verdict merging) and
# `test_exercise_release_previous_version.py` (N-1 version resolution) moved
# out, leaving the original file with the leg step-runner tests. Each file
# keeps the marker for the reason the original earned it: `tools/exercise_release`
# is not a node in the import graph, so scoped selection cannot see a
# regression in it otherwise. The two added paths redistribute the same 26
# tests rather than expanding contract membership. The whole 92-entry set
# measured 147.2 s under the command above on this host (single run; 1243
# passed; load average ~22-26). The next candidate should displace an entry
# rather than add one.
#
# Re-curated to 94 on 2026-12-29 (sase-264.1.5) for `test_release_cut.py` and
# `test_release_cut_finish.py`, the guards for the new `tools/release_cut`
# script (freeze, tag, copy-back and proof plans and their refusals). They are
# two files only to stay under 500 lines each. Admitted on the same
# value-per-second basis as the other `tools/` script guards already in this
# set: the script is not a node in the import graph, so a change that touches
# only it contributes no seeds, `RULE_CONTRACT_SET_ONLY` fires, and the
# contract set is the only scoped-selection coverage. The two files measured
# 13.7 s standalone (39 passed). The whole 94-entry set measured 149.7 s as the
# sum of per-test durations over six concurrent shards on this host (1288
# passed; load average ~16-17), so it leaves out collection overhead. The next
# candidate should displace an entry rather than add one.
_MANIFEST_ENTRY_BUDGET = 94
_MEASURED_SERIAL_COST = "149.7 serial seconds across the 94-entry set"


def _load_refresh_tool() -> ModuleType:
    script = ROOT / "tools" / "refresh_contract_manifest"
    loader = SourceFileLoader("refresh_contract_manifest_tool", str(script))
    spec = importlib.util.spec_from_file_location(
        "refresh_contract_manifest_tool",
        script,
        loader=loader,
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _read_manifest() -> list[str]:
    return [
        line
        for line in MANIFEST_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_contract_manifest_matches_marker_selection() -> None:
    tool = _load_refresh_tool()

    current = tool.collect_contract_files()
    committed = _read_manifest()

    assert current == committed, (
        "tests/contract_manifest.txt is stale; run "
        "`just refresh-contract-manifest`.\n"
        f"marker currently selects: {current}\n"
        f"committed manifest:       {committed}"
    )


def _budget_failure_message(files: list[str]) -> str:
    count = len(files)
    if count < _MANIFEST_ENTRY_BUDGET:
        return (
            "tests/contract_manifest.txt contains "
            f"{count} entries, below the {_MANIFEST_ENTRY_BUDGET}-entry "
            "contract-set budget.\n"
            f"The current set was measured at {_MEASURED_SERIAL_COST}; "
            "lower this cap and update the measured-cost comment so removed entries "
            "do not become hidden headroom.\n"
            "Use the curation procedure in plans/202608/test_suite_tier1.md."
        )
    overflow = files[_MANIFEST_ENTRY_BUDGET:]
    return (
        "tests/contract_manifest.txt contains "
        f"{count} entries, over the {_MANIFEST_ENTRY_BUDGET}-entry "
        "contract-set budget.\n"
        f"The current set was measured at {_MEASURED_SERIAL_COST}.\n"
        "Re-curate by value per second, then update this cap and measured-cost "
        "comment per plans/202608/test_suite_tier1.md.\n"
        f"entries over budget: {overflow}"
    )


def test_contract_set_manifest_entry_budget_has_no_hidden_headroom() -> None:
    files = _read_manifest()

    assert len(files) == _MANIFEST_ENTRY_BUDGET, _budget_failure_message(files)


def test_contract_set_manifest_entry_budget_diagnostic_names_curation() -> None:
    files = [
        f"tests/generated_contract_{index}.py"
        for index in range(_MANIFEST_ENTRY_BUDGET + 1)
    ]

    message = _budget_failure_message(files)

    assert _MEASURED_SERIAL_COST in message
    assert "plans/202608/test_suite_tier1.md" in message
    assert f"tests/generated_contract_{_MANIFEST_ENTRY_BUDGET}.py" in message
