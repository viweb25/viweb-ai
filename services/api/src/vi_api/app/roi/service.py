"""ROI Studio use cases: save a golden reference with regions, inspect new photos."""

import asyncio
from dataclasses import replace
from uuid import UUID

from vi_api.domain.errors import InvalidInput, NotFound
from vi_api.domain.identity.models import Membership
from vi_api.domain.roi import policies
from vi_api.domain.roi.models import JsonObject, RoiConfig
from vi_api.domain.roi.ports import RoiEngine, RoiRepository
from vi_api.domain.training import policies as training_policies
from vi_api.domain.training.ports import (
    DatasetRepository,
    DefectCheckEngine,
    TrainingFileStore,
    TrainingJobRepository,
)


class RoiService:
    def __init__(
        self,
        configs: RoiRepository,
        datasets: DatasetRepository,
        jobs: TrainingJobRepository,
        files: TrainingFileStore,
        engine: RoiEngine,
        defects: DefectCheckEngine,
    ):
        self.configs = configs
        self.datasets = datasets
        self.jobs = jobs
        self.files = files
        self.engine = engine
        self.defects = defects

    async def load(self, member: Membership, dataset_id: UUID) -> RoiConfig | None:
        await self._require_dataset(member, dataset_id)
        return await self.configs.load(member.org_id, dataset_id)

    async def save(
        self,
        member: Membership,
        dataset_id: UUID,
        reference_photo_id: UUID,
        regions: list[JsonObject],
        revision: int,
    ) -> RoiConfig:
        """Store the reference and regions; re-teach the defect check when its areas change."""
        training_policies.require_editor(member)
        photo = await self.datasets.find_photo(member.org_id, dataset_id, reference_photo_id)
        if photo is None:
            raise NotFound("Reference photo not found", "photo_not_found")
        path = await self.files.photo_path(member.org_id, dataset_id, photo)
        if path is None:
            raise NotFound("Reference photo file unavailable", "photo_file_unavailable")
        image = await asyncio.to_thread(path.read_bytes)
        size = await self.engine.save_roi_reference(
            member.org_id, dataset_id, image, photo.media_type
        )
        width, height = int(size["width"]), int(size["height"])
        policies.validate(regions, width, height)

        previous = await self.configs.load(member.org_id, dataset_id)
        areas = [
            dict(zip(("x1", "y1", "x2", "y2"), policies.bounds(region, width, height), strict=True))
            | {"name": region.get("name") or f"Region {index + 1}"}
            for index, region in enumerate(policies.defect_regions(regions))
        ]
        if areas and _defect_areas_changed(previous, reference_photo_id, regions):
            await self.defects.teach_defect_check(
                member.org_id, dataset_id, image, photo.media_type, areas
            )
        config = RoiConfig(
            dataset_id=dataset_id,
            reference_photo_id=reference_photo_id,
            reference_width=width,
            reference_height=height,
            regions=regions,
            revision=revision,
        )
        saved = await self.configs.save(member.org_id, config)
        return replace(config, revision=saved)

    async def inspect(self, member: Membership, dataset_id: UUID, image: bytes) -> JsonObject:
        config = await self.configs.load(member.org_id, dataset_id)
        if config is None:
            raise NotFound("Set up the golden reference first.", "roi_config_missing")
        if not any(region["role"] == "inspect" for region in config.regions):
            raise InvalidInput("Add at least one region to check.")
        job_id = None
        if policies.needs_detector(config.regions):
            completed = await self.jobs.completed(member.org_id, dataset_id)
            job_id = completed[0].id if completed else None
        checked = policies.defect_regions(config.regions)
        sensitivities = [
            float((region.get("rule") or {}).get("sensitivity", policies.DEFAULT_SENSITIVITY))
            for region in checked
        ]
        engine = await self.engine.inspect_roi(
            member.org_id, dataset_id, image, job_id, sensitivities or None, bool(checked)
        )
        verdict = policies.evaluate(
            config.regions,
            config.reference_width,
            config.reference_height,
            engine,
            model_ready=job_id is not None,
        )
        defects = engine.get("defects") or {}
        return {
            **verdict,
            "alignment": engine.get("alignment"),
            "aligned_image": engine.get("aligned_image"),
            "heatmap": defects.get("heatmap"),
            "detections": engine.get("detections") or [],
            "model_job_id": str(job_id) if job_id else None,
            "config_revision": config.revision,
        }

    async def _require_dataset(self, member: Membership, dataset_id: UUID) -> None:
        if await self.datasets.open(member.org_id, dataset_id) is None:
            raise NotFound("Dataset not found", "dataset_not_found")


def _defect_areas_changed(
    previous: RoiConfig | None, reference_photo_id: UUID, regions: list[JsonObject]
) -> bool:
    if previous is None or previous.reference_photo_id != reference_photo_id:
        return True

    def key(items):
        return [
            (region["shape"], region.get("geometry"), region["id"])
            for region in policies.defect_regions(items)
        ]

    return key(previous.regions) != key(regions)
