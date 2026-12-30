"""An edge credential can only submit requested frames for its own camera."""

from secrets import token_urlsafe
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import text

from vi_api.app.identity.sign_in import token_hash
from vi_api.app.inspection_programs.run_service import RunService
from vi_api.container import get_run_service
from vi_api.domain.errors import Conflict, DomainError, InvalidInput, NotFound, PermissionDenied
from vi_api.domain.identity.models import Membership
from vi_api.infrastructure.database.session import Session
from vi_api.interfaces.http.dependencies.identity import BrowserOrigin, CurrentUserDependency, OrgMember
from vi_api.interfaces.http.validation import read_jpeg

router = APIRouter(prefix="/api/v1/organisations/{org_id}/cameras", tags=["Cameras"])
Auth = Annotated[str, Header(alias="Authorization")]
NO_CACHE = {"Cache-Control": "private, no-store"}


class Registration(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    source: Literal["rtsp", "usb"]


class Settings(BaseModel):
    program_id: UUID | None = None
    revision: int | None = Field(None, ge=1)
    interval_s: int = Field(0, ge=0, le=86400)


def manage(member: Membership):
    if member.role not in {"owner", "admin"}:
        raise PermissionDenied("A workspace administrator is required.")


def digest(auth: str):
    if not auth.startswith("Bearer ") or not 20 <= len(auth) <= 100:
        raise HTTPException(401, "Invalid camera credential")
    return token_hash(auth[7:])


async def one(query, **params):
    async with Session.begin() as db:
        return (await db.execute(text(query), params)).mappings().first()


@router.get("")
async def cameras(member: OrgMember, response: Response):
    response.headers.update(NO_CACHE)
    async with Session() as db:
        rows = await db.execute(text("""
            SELECT id, name, source, program_id, revision, interval_s, seen_at,
                device_hash IS NOT NULL AS paired, captured_at, last_run, message,
                COALESCE(deadline > now(), false) AS busy,
                CASE WHEN device_hash IS NULL THEN 'Unpaired'
                     WHEN seen_at IS NULL OR seen_at < now()-interval '30 seconds' THEN 'Offline'
                     WHEN ready THEN 'Online' ELSE 'Camera unavailable' END AS status
            FROM edge_cameras WHERE org_id=:org ORDER BY name
        """), {"org": member.org_id})
        return [dict(row) for row in rows.mappings()]


@router.post("", status_code=201)
async def register(data: Registration, member: OrgMember, user: CurrentUserDependency, _: BrowserOrigin):
    manage(member)
    if not data.name.strip():
        raise InvalidInput("Enter a camera name.")
    row = await one("""
        INSERT INTO edge_cameras (org_id,owner_id,name,source)
        VALUES (:org,:user,:name,:source) ON CONFLICT DO NOTHING RETURNING id
    """, org=member.org_id, user=user.id, name=data.name.strip(), source=data.source)
    if not row:
        raise Conflict("Choose a different camera name.")
    return dict(row)


@router.delete("/{camera}")
async def remove(camera: UUID, member: OrgMember, _: BrowserOrigin):
    manage(member)
    await one("DELETE FROM edge_cameras WHERE org_id=:org AND id=:cam RETURNING id",
              org=member.org_id, cam=camera)
    return {"removed": True}


@router.post("/{camera}/code")
async def issue(camera: UUID, member: OrgMember, user: CurrentUserDependency, _: BrowserOrigin):
    manage(member)
    code = token_urlsafe(24)
    row = await one("""
        UPDATE edge_cameras SET pair_hash=:code, pair_until=now()+interval '10 minutes',
            owner_id=:user, device_hash=NULL, ready=false, seen_at=NULL, ticket=NULL,
            deadline=NULL, interval_s=0, preview=NULL, captured_at=NULL, message=NULL
        WHERE org_id=:org AND id=:cam RETURNING id
    """, org=member.org_id, cam=camera, user=user.id, code=token_hash(code))
    if not row:
        raise NotFound("Camera not found.")
    return Response(code, media_type="text/plain", headers=NO_CACHE)


@router.post("/{camera}/pair")
async def pair(org_id: UUID, camera: UUID, auth: Auth):
    token = token_urlsafe(32)
    row = await one("""
        UPDATE edge_cameras SET device_hash=:device, pair_hash=NULL, pair_until=NULL
        WHERE org_id=:org AND id=:cam AND pair_hash=:code AND pair_until>now()
        RETURNING source
    """, org=org_id, cam=camera, code=digest(auth), device=token_hash(token))
    if not row:
        raise HTTPException(401, "Pairing code expired or invalid")
    from fastapi.responses import JSONResponse
    return JSONResponse({"token": token, "source": row.source}, headers=NO_CACHE)


@router.put("/{camera}")
async def configure(camera: UUID, data: Settings, member: OrgMember, user: CurrentUserDependency,
                    _: BrowserOrigin):
    manage(member)
    if data.interval_s and (data.interval_s < 10 or not data.program_id):
        raise InvalidInput("Select a published inspection and an interval of at least 10 seconds.")
    if data.program_id:
        valid = await one("""
            SELECT p.id FROM inspection_programs p JOIN training_datasets d ON p.dataset_id=d.id
            WHERE p.org_id=:org AND p.id=:program AND p.published_revision=:rev
            AND p.archived_at IS NULL AND d.archived_at IS NULL
        """, org=member.org_id, program=data.program_id, rev=data.revision)
        if not valid:
            raise Conflict("Refresh and select a published inspection.")
    row = await one("""
        UPDATE edge_cameras SET program_id=:program, revision=:rev, interval_s=:seconds,
            owner_id=:user, next_due=now(), ticket=NULL, deadline=NULL, message=NULL
        WHERE org_id=:org AND id=:cam RETURNING id
    """, org=member.org_id, cam=camera, program=data.program_id, rev=data.revision,
        user=user.id, seconds=data.interval_s)
    if not row:
        raise NotFound("Camera not found.")
    return dict(row)


@router.post("/{camera}/capture")
async def capture(camera: UUID, inspect: bool, member: OrgMember, user: CurrentUserDependency,
                  _: BrowserOrigin):
    if member.role not in {"owner", "admin", "operator"}:
        raise PermissionDenied("Read-only workspace access.")
    row = await one("""
        UPDATE edge_cameras SET ticket=gen_random_uuid(), deadline=now()+interval '20 seconds',
            inspect=:run, requested_by=:user, message=NULL
        WHERE org_id=:org AND id=:cam AND ready AND seen_at>now()-interval '30 seconds'
            AND (deadline IS NULL OR deadline<now()) AND (NOT :run OR program_id IS NOT NULL)
        RETURNING id
    """, org=member.org_id, cam=camera, run=inspect, user=user.id)
    if not row:
        raise Conflict("Check the connection, inspection assignment and pending capture.")
    return dict(row)


@router.get("/{camera}/preview")
async def preview(camera: UUID, member: OrgMember):
    row = await one("SELECT preview FROM edge_cameras WHERE org_id=:org AND id=:cam",
                    org=member.org_id, cam=camera)
    if not row or not row.preview:
        raise NotFound("No snapshot yet.")
    return Response(bytes(row.preview), media_type="image/jpeg",
                    headers={**NO_CACHE, "Content-Security-Policy": "default-src 'none'"})


@router.post("/{camera}/heartbeat")
async def heartbeat(org_id: UUID, camera: UUID, ready: bool, auth: Auth):
    params = {"org": org_id, "cam": camera, "device": digest(auth)}
    async with Session.begin() as db:
        row = (await db.execute(text("""
            UPDATE edge_cameras SET seen_at=now(), ready=:ready,
                message=CASE WHEN deadline<now() THEN 'Capture timed out' ELSE message END,
                ticket=CASE WHEN deadline>now() THEN ticket END
            WHERE id=:cam AND org_id=:org AND device_hash=:device
            RETURNING ticket, interval_s>0 AND next_due<=now() AND program_id IS NOT NULL AS due,
                      deadline>now() AS busy
        """), {**params, "ready": ready})).mappings().first()
        if not row:
            raise HTTPException(401, "Camera access revoked")
        ticket = row.ticket
        if ready and row.due and not row.busy:
            ticket = await db.scalar(text("""
                UPDATE edge_cameras SET ticket=gen_random_uuid(), inspect=true,
                    requested_by=owner_id, deadline=now()+interval '20 seconds'
                WHERE id=:cam RETURNING ticket
            """), {"cam": camera})
    return {"ticket": ticket if ready else None}


@router.post("/{camera}/frames/{ticket}")
async def upload(org_id: UUID, camera: UUID, ticket: UUID, auth: Auth, request: Request,
                 runs: Annotated[RunService, Depends(get_run_service)]):
    params = {"org": org_id, "cam": camera, "device": digest(auth)}
    image = await read_jpeg(request)
    # Claim once, before inference. An interrupted upload cannot repeat a logged inspection.
    row = await one("""
        UPDATE edge_cameras SET ticket=NULL, preview=:jpeg, captured_at=now(), message=NULL,
            deadline=CASE WHEN inspect THEN now()+interval '120 seconds' END,
            next_due=CASE WHEN inspect THEN now()+interval_s*interval '1 second' ELSE next_due END
        WHERE org_id=:org AND id=:cam AND device_hash=:device AND ticket=:ticket AND deadline>now()
        RETURNING name, inspect, requested_by, program_id, revision, deadline
    """, **params, jpeg=image, ticket=ticket)
    if not row:
        raise Conflict("Expired or already processed capture.")
    if not row.inspect:
        return {"status": "captured"}
    run = None
    try:
        member = await one("""
            SELECT m.role FROM identity.memberships m JOIN identity.users u ON u.id=m.user_id
            WHERE m.user_id=:user AND m.org_id=:org AND m.status='active' AND u.status='active'
        """, user=row.requested_by, org=org_id)
        if not member or not row.program_id or not row.revision:
            raise PermissionDenied("Check workspace access and published inspection.")
        run = await runs.inspect(
            Membership(org_id, "", member.role), row.requested_by, row.program_id, image,
            expected_revision=row.revision, camera=(camera, row.name),
        )
    except DomainError as exc:
        message = exc.message
    except Exception:
        import logging
        logging.getLogger("vi_api").exception("Camera inspection failed")
        message = "Inspection unavailable. Check the server before restarting."
    else:
        message = None
    await one("""
        UPDATE edge_cameras SET deadline=NULL, message=:message,
            last_run=COALESCE(:run,last_run),
            interval_s=CASE WHEN :ok THEN interval_s ELSE 0 END
        WHERE id=:cam AND org_id=:org AND device_hash=:device AND deadline=:deadline
        RETURNING id
    """, **params, message=message, run=run.id if run else None, ok=bool(run), deadline=row.deadline)
    return {"status": run.decision if run else "HOLD", "run": run.id if run else None}
