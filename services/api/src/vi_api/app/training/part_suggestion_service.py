"""Suggest a box for every part on a project photo, so operators only name them."""

import asyncio
from uuid import UUID

from vi_api.domain.errors import NotFound
from vi_api.domain.identity.models import Membership
from vi_api.domain.training import policies
from vi_api.domain.training.ports import DatasetRepository, PartSuggester, TrainingFileStore


class PartSuggestionService:
    def __init__(
        self, datasets: DatasetRepository, files: TrainingFileStore, suggester: PartSuggester
    ):
        self.datasets = datasets
        self.files = files
        self.suggester = suggester

    async def suggest_image(self, member: Membership, image: bytes) -> bytes:
        policies.require_editor(member)
        return await self.suggester.suggest_parts(image, "image/jpeg")

    async def suggest(
        self,
        member: Membership,
        dataset_id: UUID,
        photo_id: UUID,
        names: list[str] | None = None,
    ) -> bytes:
        policies.require_editor(member)
        photo = await self.datasets.find_photo(member.org_id, dataset_id, photo_id)
        if photo is None:
            raise NotFound("Photo not found", "photo_not_found")
        path = await self.files.photo_path(member.org_id, dataset_id, photo)
        if path is None:
            raise NotFound("Photo file unavailable", "photo_file_unavailable")
        image = await asyncio.to_thread(path.read_bytes)
        return await self.suggester.suggest_parts(image, photo.media_type, names or None)
