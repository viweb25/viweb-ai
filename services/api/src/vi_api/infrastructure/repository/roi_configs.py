"""PostgreSQL storage for ROI Studio configs (one per project), scoped by ``org_id``."""

import json
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from vi_api.domain.errors import Conflict, NotFound
from vi_api.domain.roi.models import RoiConfig

STALE = "Someone else changed these regions. Reload to see their changes."


class PostgresRoiRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]):
        self.sessions = sessions

    async def load(self, org_id: UUID, dataset_id: UUID) -> RoiConfig | None:
        async with self.sessions() as session:
            row = (
                (
                    await session.execute(
                        text("""
                    SELECT c.dataset_id, c.reference_photo_id, c.reference_width,
                           c.reference_height, c.regions, c.revision, c.updated_at
                    FROM roi_configs c JOIN training_datasets d ON d.id = c.dataset_id
                    WHERE c.dataset_id = :id AND c.org_id = :org AND d.archived_at IS NULL
                """),
                        {"id": dataset_id, "org": org_id},
                    )
                )
                .mappings()
                .first()
            )
        return RoiConfig(**row) if row else None

    async def save(self, org_id: UUID, config: RoiConfig) -> int:
        params = {
            "id": config.dataset_id,
            "org": org_id,
            "photo": config.reference_photo_id,
            "width": config.reference_width,
            "height": config.reference_height,
            "regions": json.dumps(config.regions),
            "revision": config.revision,
        }
        async with self.sessions.begin() as session:
            if config.revision == 0:
                saved = await session.scalar(
                    text("""
                        INSERT INTO roi_configs (dataset_id, org_id, reference_photo_id,
                            reference_width, reference_height, regions)
                        SELECT d.id, d.org_id, :photo, :width, :height, CAST(:regions AS jsonb)
                        FROM training_datasets d
                        WHERE d.id = :id AND d.org_id = :org AND d.archived_at IS NULL
                        ON CONFLICT (dataset_id) DO NOTHING
                        RETURNING revision
                    """),
                    params,
                )
            else:
                saved = await session.scalar(
                    text("""
                        UPDATE roi_configs SET reference_photo_id = :photo,
                            reference_width = :width, reference_height = :height,
                            regions = CAST(:regions AS jsonb), revision = revision + 1,
                            updated_at = now()
                        WHERE dataset_id = :id AND org_id = :org AND revision = :revision
                        RETURNING revision
                    """),
                    params,
                )
            if saved is None:
                await self._explain(session, org_id, config.dataset_id)
            return saved

    async def _explain(self, session: AsyncSession, org_id: UUID, dataset_id: UUID) -> None:
        exists = await session.scalar(
            text("""
                SELECT 1 FROM training_datasets
                WHERE id = :id AND org_id = :org AND archived_at IS NULL
            """),
            {"id": dataset_id, "org": org_id},
        )
        if not exists:
            raise NotFound("Dataset not found", "dataset_not_found")
        raise Conflict(STALE, "stale_revision")
