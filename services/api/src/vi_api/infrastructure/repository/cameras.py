"""Camera storage. Ticket creation and frame claims are atomic database operations."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker


class PostgresCameras:
    def __init__(self, sessions: async_sessionmaker):
        self.sessions = sessions

    async def _one(self, query, **params):
        async with self.sessions.begin() as db:
            return (await db.execute(text(query), params)).mappings().first()

    async def list_for_org(self, org):
        async with self.sessions() as db:
            rows = await db.execute(
                text("""
                SELECT id, name, source, program_id, revision, interval_s, seen_at,
                    device_hash IS NOT NULL AS paired, captured_at, last_run, message,
                    COALESCE(deadline > now(), false) AS busy,
                    CASE WHEN device_hash IS NULL THEN 'Unpaired'
                         WHEN seen_at IS NULL OR seen_at < now()-interval '30 seconds'
                            THEN 'Offline'
                         WHEN ready THEN 'Online' ELSE 'Camera unavailable' END AS status
                FROM edge_cameras WHERE org_id=:org ORDER BY name
            """),
                {"org": org},
            )
            return [dict(row) for row in rows.mappings()]

    async def register(self, org, user, name, source):
        return await self._one(
            """
            INSERT INTO edge_cameras (org_id,owner_id,name,source)
            VALUES (:org,:user,:name,:source) ON CONFLICT DO NOTHING RETURNING id
        """,
            org=org,
            user=user,
            name=name,
            source=source,
        )

    async def remove(self, org, cam):
        return await self._one(
            """
            DELETE FROM edge_cameras WHERE org_id=:org AND id=:cam RETURNING id
        """,
            org=org,
            cam=cam,
        )

    async def issue(self, org, cam, user, code):
        return await self._one(
            """
            UPDATE edge_cameras SET pair_hash=:code, pair_until=now()+interval '10 minutes',
                owner_id=:user, device_hash=NULL, ready=false, seen_at=NULL, ticket=NULL,
                deadline=NULL, interval_s=0, preview=NULL, captured_at=NULL, message=NULL
            WHERE org_id=:org AND id=:cam RETURNING id
        """,
            org=org,
            cam=cam,
            user=user,
            code=code,
        )

    async def pair(self, org, cam, code, device):
        return await self._one(
            """
            UPDATE edge_cameras SET device_hash=:device, pair_hash=NULL, pair_until=NULL
            WHERE org_id=:org AND id=:cam AND pair_hash=:code AND pair_until>now()
            RETURNING source
        """,
            org=org,
            cam=cam,
            code=code,
            device=device,
        )

    async def published(self, org, program, rev):
        return await self._one(
            """
            SELECT p.id FROM inspection_programs p JOIN training_datasets d ON p.dataset_id=d.id
            WHERE p.org_id=:org AND p.id=:program AND p.published_revision=:rev
            AND p.archived_at IS NULL AND d.archived_at IS NULL
        """,
            org=org,
            program=program,
            rev=rev,
        )

    async def configure(self, org, cam, program, rev, user, seconds):
        return await self._one(
            """
            UPDATE edge_cameras SET program_id=:program, revision=:rev, interval_s=:seconds,
                owner_id=:user, next_due=now(), ticket=NULL, deadline=NULL, message=NULL
            WHERE org_id=:org AND id=:cam RETURNING id
        """,
            org=org,
            cam=cam,
            program=program,
            rev=rev,
            user=user,
            seconds=seconds,
        )

    async def capture(self, org, cam, run, user):
        return await self._one(
            """
            UPDATE edge_cameras SET ticket=gen_random_uuid(), deadline=now()+interval '20 seconds',
                inspect=:run, requested_by=:user, message=NULL
            WHERE org_id=:org AND id=:cam AND ready AND seen_at>now()-interval '30 seconds'
                AND (deadline IS NULL OR deadline<now()) AND (NOT :run OR program_id IS NOT NULL)
            RETURNING id
        """,
            org=org,
            cam=cam,
            run=run,
            user=user,
        )

    async def preview(self, org, cam):
        return await self._one(
            """
            SELECT preview FROM edge_cameras WHERE org_id=:org AND id=:cam
        """,
            org=org,
            cam=cam,
        )

    async def claim(self, org, cam, device, jpeg, ticket):
        return await self._one(
            """
            UPDATE edge_cameras SET ticket=NULL, preview=:jpeg, captured_at=now(), message=NULL,
                deadline=CASE WHEN inspect THEN now()+interval '120 seconds' END,
                next_due=CASE WHEN inspect THEN now()+interval_s*interval '1 second'
                              ELSE next_due END
            WHERE org_id=:org AND id=:cam AND device_hash=:device
              AND ticket=:ticket AND deadline>now()
            RETURNING name, inspect, requested_by, program_id, revision, deadline
        """,
            org=org,
            cam=cam,
            device=device,
            jpeg=jpeg,
            ticket=ticket,
        )

    async def active_member(self, user, org):
        return await self._one(
            """
            SELECT m.role FROM identity.memberships m JOIN identity.users u ON u.id=m.user_id
            WHERE m.user_id=:user AND m.org_id=:org AND m.status='active' AND u.status='active'
        """,
            user=user,
            org=org,
        )

    async def complete(self, org, cam, device, message, run, ok, deadline):
        return await self._one(
            """
            UPDATE edge_cameras SET deadline=NULL, message=:message,
                last_run=COALESCE(:run,last_run),
                interval_s=CASE WHEN :ok THEN interval_s ELSE 0 END
            WHERE id=:cam AND org_id=:org AND device_hash=:device AND deadline=:deadline
            RETURNING id
        """,
            org=org,
            cam=cam,
            device=device,
            message=message,
            run=run,
            ok=ok,
            deadline=deadline,
        )

    async def heartbeat(self, org, camera, device, ready):
        params = {"org": org, "cam": camera, "device": device}
        async with self.sessions.begin() as db:
            result = await db.execute(
                text("""
                UPDATE edge_cameras SET seen_at=now(), ready=:ready,
                    message=CASE WHEN deadline<now() THEN 'Capture timed out' ELSE message END,
                    ticket=CASE WHEN deadline>now() THEN ticket END
                WHERE id=:cam AND org_id=:org AND device_hash=:device
                RETURNING ticket, deadline>now() AS busy,
                    interval_s>0 AND next_due<=now() AND program_id IS NOT NULL AS due
            """),
                {**params, "ready": ready},
            )
            row = result.mappings().first()
            if not row:
                return None
            ticket = row.ticket
            if ready and row.due and not row.busy:
                ticket = await db.scalar(
                    text("""
                    UPDATE edge_cameras SET ticket=gen_random_uuid(), inspect=true,
                        requested_by=owner_id, deadline=now()+interval '20 seconds'
                    WHERE id=:cam AND org_id=:org AND device_hash=:device RETURNING ticket
                """),
                    params,
                )
        return {"ticket": ticket if ready else None}
