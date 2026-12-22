"""Public import facade for task-image import tests.

Pytest collects the focused modules directly; this facade preserves the original
module path for callers that import the public test functions.
"""

from __future__ import annotations

from tests.test_bead.test_task_image_import_agent import (
    test_agent_import_missing_or_disabled_private_store_fails,
    test_agent_import_refuses_non_private_audience_before_cas,
    test_agent_import_refuses_non_private_destination,
    test_agent_private_import_succeeds_under_agent_marker,
    test_agent_reimport_preserves_publish_refusal,
    test_agent_upload_rejects_local_only_without_remote_confirmation,
    test_agent_validation_rejects_non_image_or_corrupt_streams,
)
from tests.test_bead.test_task_image_import_confirmation import (
    test_confirm_prepared_task_image_checks_store_and_tier,
    test_upload_requires_remote_confirmation_and_rejects_local_only,
)
from tests.test_bead.test_task_image_import_refusals import (
    test_policy_refusals_never_widen_or_leak_paths_or_bytes,
    test_store_misconfigurations_fail_loud_without_fallback,
    test_validation_rejects_non_image_or_corrupt_streams_cleanly,
)
from tests.test_bead.test_task_image_import_routing import (
    test_collisions_and_repeated_uploads,
    test_private_import_never_routes_to_public_store,
    test_public_import_from_wrong_cwd_uploads_and_reads_fresh,
    test_wrong_extension_is_normalized_to_magic_mime,
)

__test__ = False

__all__ = [
    "test_agent_import_missing_or_disabled_private_store_fails",
    "test_agent_import_refuses_non_private_audience_before_cas",
    "test_agent_import_refuses_non_private_destination",
    "test_agent_private_import_succeeds_under_agent_marker",
    "test_agent_reimport_preserves_publish_refusal",
    "test_agent_upload_rejects_local_only_without_remote_confirmation",
    "test_agent_validation_rejects_non_image_or_corrupt_streams",
    "test_collisions_and_repeated_uploads",
    "test_confirm_prepared_task_image_checks_store_and_tier",
    "test_policy_refusals_never_widen_or_leak_paths_or_bytes",
    "test_private_import_never_routes_to_public_store",
    "test_public_import_from_wrong_cwd_uploads_and_reads_fresh",
    "test_store_misconfigurations_fail_loud_without_fallback",
    "test_upload_requires_remote_confirmation_and_rejects_local_only",
    "test_validation_rejects_non_image_or_corrupt_streams_cleanly",
    "test_wrong_extension_is_normalized_to_magic_mime",
]
