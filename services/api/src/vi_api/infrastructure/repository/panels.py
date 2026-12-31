"""A panel document and its zones change together under optimistic concurrency."""

import json
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from vi_api.domain.errors import Conflict, NotFound


async def lock_projects(session, org, document):
    """Keep referenced projects available through the template or scan write."""
    projects = {UUID(z["training"]["dataset"]) for z in document["zones"] if z.get("training")}
    if not projects:
        return
    rows = await session.scalars(text("""
        SELECT id FROM training_datasets
        WHERE org_id=:org AND archived_at IS NULL AND id = ANY(CAST(:ids AS uuid[]))
        ORDER BY id FOR SHARE
    """), {"org": org, "ids": list(projects)})
    if set(rows) != projects:
        raise NotFound("Training project unavailable. Check the linked zones.")


# A passing report belongs to the exact saved version that was inspected.
TESTED = """
    EXISTS (
        SELECT 1 FROM panel_scans s
        WHERE s.org_id=p.org_id AND s.panel_id=p.id AND s.decision='PASS'
          AND s.template->>'version'=CAST(p.version AS text)
    )
"""


RESOLUTION = """
    id, zone_id, component_id, original_status, original_result, disposition, reason,
    final_decision, reviewer_id, reviewer_name, reviewer_role, created_at
"""


async def read_scan(session, org, panel, scan, lock=""):
    result = await session.execute(text(f"""
        SELECT id, serial, template, results, started_at, finished_at, decision
        FROM panel_scans WHERE org_id=:org AND panel_id=:panel AND id=:scan {lock}
    """), dict(org=org, panel=panel, scan=scan))
    row = result.mappings().first()
    if not row:
        raise NotFound("Inspection not found")
    history = await session.execute(text(f"""
        SELECT {RESOLUTION} FROM panel_scan_resolutions WHERE scan_id=:scan ORDER BY id
    """), dict(scan=scan))
    return {**row, "resolutions": [dict(item) for item in history.mappings()]}


class PostgresPanels:
    def __init__(self, sessions: async_sessionmaker):
        self.sessions = sessions

    async def summaries(self, org: UUID) -> list[dict]:
        async with self.sessions() as session:
            rows = await session.execute(text(f"""
                SELECT id, updated_at, {TESTED} AS tested,
                       COALESCE((document->>'active')::boolean, false) AS active,
                       (SELECT count(*) FROM jsonb_array_elements(document->'zones') z
                        WHERE EXISTS (
                            SELECT FROM jsonb_array_elements(z->'components') c
                            WHERE (c->>'required')::boolean
                        ) AND NOT EXISTS (
                            SELECT FROM jsonb_array_elements(z->'components') c
                            WHERE (c->>'required')::boolean AND (c->>'quantity')::int != 1
                        )) AS marked,
                       (SELECT count(*) FROM jsonb_array_elements(document->'zones') z
                        WHERE z->'training'->>'job' IS NOT NULL
                           OR (z->>'reference_only')::boolean) AS configured,
                       (SELECT jsonb_agg(z->'training'->>'dataset')
                        FROM jsonb_array_elements(document->'zones') z
                        WHERE z->'training'->>'dataset' IS NOT NULL) AS datasets,
                       document->>'name' AS name,
                       document->>'customer' AS customer, document->>'model' AS model,
                       document->>'revision' AS revision, document->>'overview' AS overview,
                       jsonb_array_length(document->'zones') AS zones,
                       (SELECT count(*) FROM jsonb_array_elements(document->'zones') z
                        WHERE z->>'photo' IS NOT NULL) AS captured
                FROM panel_templates p WHERE org_id=:org ORDER BY updated_at DESC
            """), {"org": org})
            return [dict(row) for row in rows.mappings()]

    async def training_links(self, org: UUID, dataset: UUID) -> list[dict]:
        async with self.sessions() as session:
            rows = await session.execute(text("""
                SELECT p.id AS panel, p.document->>'name' AS name,
                       z->>'id' AS zone, z->>'name' AS zone_name
                FROM panel_templates p, jsonb_array_elements(p.document->'zones') z
                WHERE p.org_id=:org AND z->'training'->>'dataset'=:dataset
                ORDER BY p.updated_at DESC, zone_name
            """), {"org": org, "dataset": str(dataset)})
            return [dict(row) for row in rows.mappings()]

    async def load(self, org: UUID, panel: UUID) -> dict:
        async with self.sessions() as session:
            result = await session.execute(text(f"""
                SELECT version, document, {TESTED} AS tested
                FROM panel_templates p WHERE org_id=:org AND id=:id
            """), {"org": org, "id": panel})
            row = result.first()
            if row is None:
                raise NotFound("Panel not found")
            return {**row.document, "version": row.version, "tested": row.tested}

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
            await lock_projects(session, org, document)
            saved = await session.scalar(text(query), {
                "org": org, "id": panel, "doc": json.dumps(document), "version": version,
            })
            if saved is None:
                raise Conflict("This panel has changed. Reload before editing.", "stale_panel")
            return saved

    async def start_scan(self, org, panel, serial, template):
        async with self.sessions.begin() as session:
            await lock_projects(session, org, template)
            return await session.scalar(text("""
                INSERT INTO panel_scans (org_id,panel_id,serial,template)
                VALUES (:org,:panel,:serial,CAST(:template AS jsonb)) RETURNING id
            """), dict(org=org, panel=panel, serial=serial, template=json.dumps(template)))

    async def history(self, org, panel):
        async with self.sessions() as session:
            result = await session.execute(text("""
                SELECT id, serial, started_at, finished_at, decision,
                       template->>'revision' AS revision,
                       COALESCE((SELECT r.final_decision FROM panel_scan_resolutions r
                                 WHERE r.scan_id=s.id ORDER BY r.id DESC LIMIT 1),
                                decision) AS final_decision
                FROM panel_scans s WHERE org_id=:org AND panel_id=:panel
                ORDER BY started_at DESC LIMIT 100
            """), dict(org=org, panel=panel))
            return [dict(row) for row in result.mappings()]

    async def scan(self, org, panel, scan):
        async with self.sessions() as session:
            return await read_scan(session, org, panel, scan)

    async def resolve(self, org, panel, scan, decide):
        """Append the entry built by `decide` while the inspection is locked."""
        async with self.sessions.begin() as session:
            entry = decide(await read_scan(session, org, panel, scan, "FOR UPDATE"))
            values = {**entry, "original_result": json.dumps(entry["original_result"])}
            result = await session.execute(text(f"""
                INSERT INTO panel_scan_resolutions (
                    org_id, panel_id, scan_id, zone_id, component_id, original_status,
                    original_result, disposition, reason, final_decision,
                    reviewer_id, reviewer_name, reviewer_role
                ) VALUES (
                    :org, :panel, :scan, :zone_id, :component_id, :original_status,
                    CAST(:original_result AS jsonb), :disposition, :reason, :final_decision,
                    :reviewer_id, :reviewer_name, :reviewer_role
                ) RETURNING {RESOLUTION}
            """), dict(values, org=org, panel=panel, scan=scan))
            return dict(result.mappings().one())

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
