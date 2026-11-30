"""One-photo defect check: teach a good part from a project photo, then inspect new photos."""

import asyncio
from uuid import UUID

from vi_api.domain.errors import InvalidInput, NotFound
from vi_api.domain.identity.models import Membership
from vi_api.domain.training import policies
from vi_api.domain.training.models import JsonObject
from vi_api.domain.training.ports import DatasetRepository, DefectCheckEngine, TrainingFileStore

MAX_AREAS = 8


class DefectCheckService:
    """Each project (training dataset) has at most one defect check, keyed by its ID."""

    def __init__(
        self, datasets: DatasetRepository, files: TrainingFileStore, engine: DefectCheckEngine
    ):
        self.datasets = datasets
        self.files = files
        self.engine = engine

    async def teach(
        self, member: Membership, dataset_id: UUID, photo_id: UUID, areas: list[JsonObject]
    ) -> bytes:
        policies.require_editor(member)
        if not 1 <= len(areas) <= MAX_AREAS:
            raise InvalidInput(f"Mark 1 to {MAX_AREAS} areas to check.")
        photo = await self.datasets.find_photo(member.org_id, dataset_id, photo_id)
        if photo is None:
            raise NotFound("Photo not found", "photo_not_found")
        path = await self.files.photo_path(member.org_id, dataset_id, photo)
        if path is None:
            raise NotFound("Photo file unavailable", "photo_file_unavailable")
        image = await asyncio.to_thread(path.read_bytes)
        return await self.engine.teach_defect_check(
            member.org_id, dataset_id, image, photo.media_type, areas
        )

    async def info(self, member: Membership, dataset_id: UUID) -> bytes | None:
        await self._require_dataset(member, dataset_id)
        return await self.engine.defect_check_info(member.org_id, dataset_id)

    async def inspect(
        self, member: Membership, dataset_id: UUID, image: bytes, sensitivity: float
    ) -> bytes:
        await self._require_dataset(member, dataset_id)
        return await self.engine.inspect_defects(member.org_id, dataset_id, image, sensitivity)

    async def _require_dataset(self, member: Membership, dataset_id: UUID) -> None:
        if await self.datasets.open(member.org_id, dataset_id) is None:
            raise NotFound("Dataset not found", "dataset_not_found")
