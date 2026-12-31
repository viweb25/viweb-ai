"""A panel document and its zones change together under optimistic concurrency."""

import json
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from vi_api.domain.errors import Conflict, NotFound


class PostgresPanels:
    def __init__(self, sessions: async_sessionmaker):
        self.sessions = sessions

    async def summaries(self, org: UUID) -> list[dict]:
        async with self.sessions() as session:
            rows = await session.execute(text("""
                SELECT id, updated_at, document->>'name' AS name,
                       document->>'customer' AS customer, document->>'model' AS model,
                       document->>'revision' AS revision, document->>'overview' AS overview,
                       jsonb_array_length(document->'zones') AS zones,
                       (SELECT count(*) FROM jsonb_array_elements(document->'zones') z
                        WHERE z->>'photo' IS NOT NULL) AS captured
                FROM panel_templates WHERE org_id=:org ORDER BY updated_at DESC
            """), {"org": org})
            return [dict(row) for row in rows.mappings()]

    async def load(self, org: UUID, panel: UUID) -> dict:
        async with self.sessions() as session:
            result = await session.execute(text("""
                SELECT version, document FROM panel_templates WHERE org_id=:org AND id=:id
            """), {"org": org, "id": panel})
            row = result.first()
            if row is None:
                raise NotFound("Panel not found")
            return {**row.document, "version": row.version}

    async def save(self, org: UUID, panel: UUID, version: int, document: dict) -> int:
        if version == 0:
            query = """
                INSERT INTO panel_templates (org_id, id, document)
                VALUES (:org, :id, CAST(:doc AS jsonb))
                ON CONFLICT DO NOTHING RETURNING version
            """
        else:
            query = """
                UPDATE panel_templates SET document=CAST(:doc AS jsonb),
                    version=version+1, updated_at=now()
                WHERE org_id=:org AND id=:id AND version=:version RETURNING version
            """
        async with self.sessions.begin() as session:
            saved = await session.scalar(text(query), {
                "org": org, "id": panel, "doc": json.dumps(document), "version": version,
            })
            if saved is None:
                raise Conflict("This panel has changed. Reload before editing.", "stale_panel")
            return saved

    async def start_scan(self, org, panel, serial, template):
        async with self.sessions.begin() as session:
            return await session.scalar(text("""
                INSERT INTO panel_scans (org_id,panel_id,serial,template)
                VALUES (:org,:panel,:serial,CAST(:template AS jsonb)) RETURNING id
            """), dict(org=org, panel=panel, serial=serial, template=json.dumps(template)))

    async def history(self, org, panel):
        async with self.sessions() as session:
            result = await session.execute(text("""
                SELECT id, serial, started_at, finished_at, decision,
                       template->>'revision' AS revision FROM panel_scans
                WHERE org_id=:org AND panel_id=:panel ORDER BY started_at DESC LIMIT 100
            """), dict(org=org, panel=panel))
            return [dict(row) for row in result.mappings()]

    async def scan(self, org, panel, scan):
        async with self.sessions() as session:
            result = await session.execute(text("""
                SELECT id, serial, template, results, started_at, finished_at, decision
                FROM panel_scans WHERE org_id=:org AND panel_id=:panel AND id=:scan
            """), dict(org=org, panel=panel, scan=scan))
            row = result.mappings().first()
            if not row:
                raise NotFound("Inspection not found")
            return dict(row)

    async def update_scan(self, org, panel, scan, prior, results, decision=None):
        async with self.sessions.begin() as session:
            updated = await session.scalar(text("""
                UPDATE panel_scans SET results=CAST(:results AS jsonb), decision=:decision,
                  finished_at=CASE WHEN CAST(:decision AS text) IS NULL THEN NULL ELSE now() END
                WHERE org_id=:org AND panel_id=:panel AND id=:scan AND decision IS NULL
                  AND results=CAST(:prior AS jsonb) RETURNING id
            """), dict(org=org, panel=panel, scan=scan, results=json.dumps(results),
                       prior=json.dumps(prior), decision=decision))
            if not updated:
                raise Conflict("Inspection changed. Reload before continuing.")
