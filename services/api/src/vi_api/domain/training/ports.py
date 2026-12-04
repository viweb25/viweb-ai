from collections.abc import Callable
from pathlib import Path
from typing import Literal, Protocol
from uuid import UUID

from vi_api.domain.training.models import (
    DatasetDraft,
    DatasetSummary,
    DatasetWithPhotos,
    JobRecord,
    JsonObject,
    PhotoFile,
    StartedJob,
    TrainingProgress,
    TrainingSource,
)

SnapshotBuilder = Callable[[TrainingSource, list[JsonObject]], JsonObject]
CheckpointVariant = Literal["best", "last"]


class DatasetRepository(Protocol):
    async def list_for_org(self, org_id: UUID) -> list[DatasetSummary]: ...

    async def open(self, org_id: UUID, dataset_id: UUID) -> DatasetWithPhotos | None: ...

    async def save(self, org_id: UUID, dataset_id: UUID, draft: DatasetDraft) -> int:
        """Store the draft and return the new revision.

        Raises NotFound or Conflict when the revision is stale.
        """

    async def archive_idle(self, org_id: UUID, dataset_id: UUID) -> list[UUID]:
        """Archive a dataset without active jobs and return the IDs of its training jobs."""

    async def find_photo(
        self, org_id: UUID, dataset_id: UUID, photo_id: UUID
    ) -> PhotoFile | None: ...

    async def accepts_uploads(self, org_id: UUID, dataset_id: UUID) -> bool:
        """True for an active dataset of this organisation or an unused ID for a new draft."""


class TrainingJobRepository(Protocol):
    async def start(
        self, org_id: UUID, dataset_id: UUID, revision: int, build_snapshot: SnapshotBuilder,
        max_active: int | None = None,
    ) -> StartedJob:
        """Lock the dataset, reuse an active job or insert a new one atomically.

        Raises Conflict when the organisation already has max_active queued or running jobs.
        """

    async def cancel(self, org_id: UUID, dataset_id: UUID, job_id: UUID) -> bool: ...

    async def latest(self, org_id: UUID, dataset_id: UUID) -> JobRecord | None: ...

    async def completed(self, org_id: UUID, dataset_id: UUID) -> list[JobRecord]: ...

    async def completed_snapshot(
        self, org_id: UUID, dataset_id: UUID, job_id: UUID
    ) -> JsonObject | None: ...


class TrainingFileStore(Protocol):
    """Photo files and the trainer's run directory."""

    async def write_photo(
        self, org_id: UUID, dataset_id: UUID, photo: PhotoFile, image: bytes
    ) -> None: ...

    async def photo_path(
        self, org_id: UUID, dataset_id: UUID, photo: PhotoFile
    ) -> Path | None:
        """Return the stored file, or None when it is missing."""

    async def all_photos_exist(
        self, org_id: UUID, dataset_id: UUID, photos: list[PhotoFile]
    ) -> bool: ...

    async def remove_dataset(self, org_id: UUID, dataset_id: UUID, job_ids: list[UUID]) -> None: ...

    async def org_usage(self, org_id: UUID) -> int:
        """Bytes of photos stored for the organisation."""

    async def read_progress(
        self, org_id: UUID, job_id: UUID, epochs: int | None
    ) -> TrainingProgress: ...

    async def read_evaluation(self, org_id: UUID, job_id: UUID) -> dict[str, float] | None: ...

    async def read_dataset_report(self, org_id: UUID, job_id: UUID) -> JsonObject | None: ...

    async def checkpoint(
        self, org_id: UUID, job_id: UUID, variant: CheckpointVariant
    ) -> Path | None: ...


class TrainedModelPreview(Protocol):
    async def preview(
        self, org_id: UUID, job_id: UUID, image: bytes, confidence: float
    ) -> bytes:
        """Return the inference service's JSON detections."""


class DefectCheckEngine(Protocol):
    """The inference service's one-photo defect check (learns a good part, finds changes)."""

    async def teach_defect_check(
        self, org_id: UUID, model_id: UUID, image: bytes, media_type: str, areas: list[JsonObject]
    ) -> bytes:
        """Teach from one good photo; return the model info JSON."""

    async def defect_check_info(self, org_id: UUID, model_id: UUID) -> bytes | None:
        """Return the model info JSON, or None when nothing was taught yet."""

    async def inspect_defects(
        self, org_id: UUID, model_id: UUID, image: bytes, sensitivity: float
    ) -> bytes:
        """Return the inspection JSON (decision, areas, defects, heatmap)."""


class PartSuggester(Protocol):
    async def suggest_parts(
        self, image: bytes, media_type: str, names: list[str] | None = None
    ) -> bytes:
        """Return the inference service's suggested part boxes as JSON.

        With ``names`` the parts matching a name are also found by name and labelled."""
