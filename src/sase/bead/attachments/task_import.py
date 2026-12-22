"""Task import adapters for verified mirrors and the strict image-only APIs.

Core decides audience before local CAS ingest. Callers upload synchronously
outside any bead lock and confirm arrival in the intended destination store.
"""

from __future__ import annotations

from sase.bead.attachments._task_import_image import (
    import_task_image,
    prepare_agent_task_image_import,
    prepare_task_image_import,
)
from sase.bead.attachments._task_import_mirror import (
    prepare_agent_task_attachment_import,
    prepare_task_attachment_import,
)
from sase.bead.attachments._task_import_models import (
    TaskAttachmentSourceProvenance,
    TaskImageSourceProvenance,
)
from sase.bead.attachments._task_import_stores import (
    DestinationKind,
    DestinationProjectInfo,
    TaskImageImportError,
    TaskImagePolicyError,
    TaskImageStoreError,
    TaskImageUploadError,
    TaskImageValidationError,
    resolve_destination_project,
)
from sase.bead.attachments._task_import_upload import (
    PreparedTaskAttachmentImport,
    PreparedTaskImageImport,
    UploadedTaskAttachmentImport,
    UploadedTaskImageImport,
    confirm_prepared_task_attachment,
    confirm_prepared_task_image,
    upload_prepared_task_attachment,
    upload_prepared_task_image,
)

__all__ = [
    "DestinationKind",
    "DestinationProjectInfo",
    "PreparedTaskAttachmentImport",
    "PreparedTaskImageImport",
    "TaskAttachmentSourceProvenance",
    "TaskImageImportError",
    "TaskImagePolicyError",
    "TaskImageSourceProvenance",
    "TaskImageStoreError",
    "TaskImageUploadError",
    "TaskImageValidationError",
    "UploadedTaskAttachmentImport",
    "UploadedTaskImageImport",
    "confirm_prepared_task_attachment",
    "confirm_prepared_task_image",
    "import_task_image",
    "prepare_agent_task_attachment_import",
    "prepare_agent_task_image_import",
    "prepare_task_attachment_import",
    "prepare_task_image_import",
    "resolve_destination_project",
    "upload_prepared_task_attachment",
    "upload_prepared_task_image",
]
