"""An edge credential can only submit requested frames for its own camera."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from vi_api.app.cameras import CameraService
from vi_api.app.identity.sign_in import token_hash
from vi_api.app.inspection_programs.run_service import RunService
from vi_api.container import get_camera_service, get_run_service
from vi_api.interfaces.http.dependencies.identity import (
    BrowserOrigin,
    CurrentUserDependency,
    OrgMember,
)
from vi_api.interfaces.http.validation import read_jpeg

router = APIRouter(prefix="/api/v1/organisations/{org_id}/cameras", tags=["Cameras"])
Cameras = Annotated[CameraService, Depends(get_camera_service)]
Auth = Annotated[str, Header(alias="Authorization")]
NO_CACHE = {"Cache-Control": "private, no-store"}


class Registration(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    source: Literal["rtsp", "usb"]


class Settings(BaseModel):
    program_id: UUID | None = None
    revision: int | None = Field(None, ge=1)
    interval_s: int = Field(0, ge=0, le=86400)


def digest(auth: str):
    if not auth.startswith("Bearer ") or not 20 <= len(auth) <= 100:
        raise HTTPException(401, "Invalid camera credential")
    return token_hash(auth[7:])


@router.get("")
async def cameras(member: OrgMember, response: Response, service: Cameras):
    response.headers.update(NO_CACHE)
    return await service.list_for_org(member)


@router.post("", status_code=201)
async def register(
    data: Registration,
    member: OrgMember,
    user: CurrentUserDependency,
    _: BrowserOrigin,
    service: Cameras,
):
    return await service.register(member, user.id, data.name, data.source)


@router.delete("/{camera}")
async def remove(camera: UUID, member: OrgMember, _: BrowserOrigin, service: Cameras):
    await service.remove(member, camera)
    return {"removed": True}


@router.post("/{camera}/code")
async def issue(
    camera: UUID, member: OrgMember, user: CurrentUserDependency, _: BrowserOrigin, service: Cameras
):
    code = await service.issue(member, camera, user.id)
    return Response(code, media_type="text/plain", headers=NO_CACHE)


@router.post("/{camera}/pair")
async def pair(org_id: UUID, camera: UUID, auth: Auth, service: Cameras):
    result = await service.pair(org_id, camera, digest(auth))
    if not result:
        raise HTTPException(401, "Pairing code expired or invalid")
    return JSONResponse(result, headers=NO_CACHE)


@router.put("/{camera}")
async def configure(
    camera: UUID,
    data: Settings,
    member: OrgMember,
    user: CurrentUserDependency,
    _: BrowserOrigin,
    service: Cameras,
):
    return await service.configure(
        member, camera, user.id, data.program_id, data.revision, data.interval_s
    )


@router.post("/{camera}/capture")
async def capture(
    camera: UUID,
    inspect: bool,
    member: OrgMember,
    user: CurrentUserDependency,
    _: BrowserOrigin,
    service: Cameras,
):
    return await service.capture(member, camera, inspect, user.id)


@router.get("/{camera}/preview")
async def preview(camera: UUID, member: OrgMember, service: Cameras):
    image = await service.preview(member, camera)
    return Response(
        image,
        media_type="image/jpeg",
        headers={**NO_CACHE, "Content-Security-Policy": "default-src 'none'"},
    )


@router.post("/{camera}/heartbeat")
async def heartbeat(org_id: UUID, camera: UUID, ready: bool, auth: Auth, service: Cameras):
    result = await service.heartbeat(org_id, camera, digest(auth), ready)
    if result is None:
        raise HTTPException(401, "Camera access revoked")
    return result


@router.post("/{camera}/frames/{ticket}")
async def upload(
    org_id: UUID,
    camera: UUID,
    ticket: UUID,
    auth: Auth,
    request: Request,
    runs: Annotated[RunService, Depends(get_run_service)],
    service: Cameras,
):
    device = digest(auth)
    return await service.upload(org_id, camera, device, ticket, await read_jpeg(request), runs)
