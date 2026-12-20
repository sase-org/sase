"""Local content-addressed store for bead attachment bytes.

Note: :mod:`sase.attachments` (top level) is unrelated — it serves agent
file attachments for prompts. This package is the ``~/.sase/attachments``
content-addressed store from the bead-note-attachments epic.
"""

from sase.bead.attachments.audience import audience_metadata_path
from sase.bead.attachments.blob_store import BlobStore, BlobStoreError, ProgressCallback
from sase.bead.attachments.git_store import GitAttachmentStore
from sase.bead.attachments.remote_visibility import set_remote_visibility_prober
from sase.bead.attachments.images import ImageDims, probe_image
from sase.bead.attachments.rclone_store import RcloneAttachmentStore, rclone_binary
from sase.bead.attachments.ingest import (
    IngestedBlob,
    IngestError,
    ingest_path,
    ingest_stream,
)
from sase.bead.attachments.store import (
    LocalAttachmentStore,
    default_store_root,
    validate_sha256,
)
from sase.bead.attachments.task_import import (
    DestinationKind,
    DestinationProjectInfo,
    PreparedTaskAttachmentImport,
    PreparedTaskImageImport,
    TaskAttachmentSourceProvenance,
    TaskImageImportError,
    TaskImagePolicyError,
    TaskImageSourceProvenance,
    TaskImageStoreError,
    TaskImageUploadError,
    TaskImageValidationError,
    UploadedTaskAttachmentImport,
    UploadedTaskImageImport,
    confirm_prepared_task_attachment,
    confirm_prepared_task_image,
    import_task_image,
    prepare_agent_task_attachment_import,
    prepare_agent_task_image_import,
    prepare_task_attachment_import,
    prepare_task_image_import,
    resolve_destination_project,
    upload_prepared_task_attachment,
    upload_prepared_task_image,
)

__all__ = [
    "BlobStore",
    "BlobStoreError",
    "DestinationKind",
    "DestinationProjectInfo",
    "GitAttachmentStore",
    "ImageDims",
    "IngestedBlob",
    "IngestError",
    "LocalAttachmentStore",
    "PreparedTaskAttachmentImport",
    "PreparedTaskImageImport",
    "ProgressCallback",
    "RcloneAttachmentStore",
    "TaskAttachmentSourceProvenance",
    "TaskImageImportError",
    "TaskImagePolicyError",
    "TaskImageSourceProvenance",
    "TaskImageStoreError",
    "TaskImageUploadError",
    "TaskImageValidationError",
    "UploadedTaskAttachmentImport",
    "UploadedTaskImageImport",
    "audience_metadata_path",
    "confirm_prepared_task_attachment",
    "confirm_prepared_task_image",
    "default_store_root",
    "import_task_image",
    "ingest_path",
    "ingest_stream",
    "prepare_agent_task_attachment_import",
    "prepare_agent_task_image_import",
    "prepare_task_attachment_import",
    "prepare_task_image_import",
    "probe_image",
    "rclone_binary",
    "resolve_destination_project",
    "set_remote_visibility_prober",
    "upload_prepared_task_attachment",
    "upload_prepared_task_image",
    "validate_sha256",
]
