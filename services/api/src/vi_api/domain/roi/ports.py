from typing import Protocol
from uuid import UUID

from vi_api.domain.roi.models import JsonObject, RoiConfig


class RoiRepository(Protocol):
    async def load(self, org_id: UUID, dataset_id: UUID) -> RoiConfig | None: ...

    async def save(self, org_id: UUID, config: RoiConfig) -> int:
        """Store the config if ``config.revision`` matches; return the new revision."""


class RoiEngine(Protocol):
    async def save_roi_reference(
        self, org_id: UUID, model_id: UUID, image: bytes, media_type: str
    ) -> JsonObject:
        """Store the golden reference; return its {width, height}."""

    async def inspect_roi(
        self,
        org_id: UUID,
        model_id: UUID,
        image: bytes,
        job_id: UUID | None,
        sensitivities: list[float] | None,
        defects: bool,
    ) -> JsonObject:
        """Align the photo and run the models; return the engine result JSON."""
