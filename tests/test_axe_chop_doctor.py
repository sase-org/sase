"""Keep AXE job doctor tests importable from their original module."""

from __future__ import annotations

from tests.test_axe_chop_doctor_checks import (
    test_build_chop_checks_errors_on_missing_configured_chop,
    test_build_chop_checks_errors_on_unknown_trigger_project,
    test_build_chop_checks_errors_on_unreadable_fs_trigger_path,
    test_build_chop_doctor_report_no_error_when_all_resolve,
    test_build_chop_doctor_report_surfaces_config_validation_errors,
    test_render_chop_doctor_has_sections_and_no_traceback,
    test_sase_doctor_axe_jobs_does_not_rewrite_exact_values,
)
from tests.test_axe_chop_doctor_cli import (
    test_handle_axe_chop_doctor_exit_one_on_error,
    test_handle_axe_chop_doctor_exit_zero_when_clean,
    test_handle_axe_chop_list_json_has_schema_version,
    test_handle_axe_chop_list_json_keeps_per_lumberjack_rows,
    test_handle_axe_job_doctor_json_preserves_exact_legacy_script_path,
    test_handle_axe_job_doctor_json_uses_public_contract,
    test_handle_axe_job_list_json_uses_public_contract,
)
from tests.test_axe_chop_doctor_telegram import (
    test_build_chop_checks_accepts_canonical_telegram_job_entrypoint,
    test_build_chop_checks_accepts_telegram_chop_env,
    test_build_chop_checks_accepts_telegram_token_file,
    test_build_chop_checks_accepts_telegram_token_from_chop_env,
    test_build_chop_checks_dedupes_telegram_job_and_legacy_aliases,
    test_build_chop_checks_errors_when_enabled_configured_and_token_missing,
    test_build_chop_checks_knows_the_telegram_group,
    test_build_chop_checks_warns_on_unconfigured_telegram,
)

# Pytest collects each test in its defining module.
__test__ = False

__all__ = [
    "test_build_chop_checks_accepts_canonical_telegram_job_entrypoint",
    "test_build_chop_checks_accepts_telegram_chop_env",
    "test_build_chop_checks_accepts_telegram_token_file",
    "test_build_chop_checks_accepts_telegram_token_from_chop_env",
    "test_build_chop_checks_dedupes_telegram_job_and_legacy_aliases",
    "test_build_chop_checks_errors_on_missing_configured_chop",
    "test_build_chop_checks_errors_on_unknown_trigger_project",
    "test_build_chop_checks_errors_on_unreadable_fs_trigger_path",
    "test_build_chop_checks_errors_when_enabled_configured_and_token_missing",
    "test_build_chop_checks_knows_the_telegram_group",
    "test_build_chop_checks_warns_on_unconfigured_telegram",
    "test_build_chop_doctor_report_no_error_when_all_resolve",
    "test_build_chop_doctor_report_surfaces_config_validation_errors",
    "test_handle_axe_chop_doctor_exit_one_on_error",
    "test_handle_axe_chop_doctor_exit_zero_when_clean",
    "test_handle_axe_chop_list_json_has_schema_version",
    "test_handle_axe_chop_list_json_keeps_per_lumberjack_rows",
    "test_handle_axe_job_doctor_json_preserves_exact_legacy_script_path",
    "test_handle_axe_job_doctor_json_uses_public_contract",
    "test_handle_axe_job_list_json_uses_public_contract",
    "test_render_chop_doctor_has_sections_and_no_traceback",
    "test_sase_doctor_axe_jobs_does_not_rewrite_exact_values",
]
