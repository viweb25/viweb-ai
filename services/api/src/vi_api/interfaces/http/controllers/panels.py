from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from vi_api.app.panels import PanelService
from vi_api.app.training.part_suggestion_service import PartSuggestionService
from vi_api.container import get_panel_service, get_part_suggestion_service
from vi_api.interfaces.http.dependencies.identity import (
    BrowserOrigin,
    CurrentUserDependency,
    OrgMember,
)
from vi_api.interfaces.http.validation import read_jpeg

router = APIRouter(prefix="/api/v1/organisations/{org_id}/panels", tags=["Panels"])
Panels = Annotated[PanelService, Depends(get_panel_service)]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Name = Annotated[str, Field(min_length=1, max_length=100)]
Coordinate = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
NO_STORE = {"Cache-Control": "no-store"}


class Rectangle(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    id: UUID
    name: Name
    x: Coordinate
    y: Coordinate
    w: Coordinate
    h: Coordinate

    @model_validator(mode="after")
    def inside_map(self):
        if min(self.w, self.h) < 0.01 or max(self.x + self.w, self.y + self.h) > 1.0000001:
            raise ValueError("Keep boxes inside the reference photo")
        return self


class Component(Rectangle):
    quantity: int = Field(default=1, ge=1, le=999, strict=True)
    required: bool = Field(default=True, strict=True)


class ZoneTraining(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset: UUID
    job: UUID | None = None
    confidence: float = Field(default=0.5, ge=0.01, le=1, allow_inf_nan=False)


class Zone(Rectangle):
    reference_only: bool = False
    training: ZoneTraining | None = None
    photo: Digest | None = None
    components: list[Component] = Field(default_factory=list, max_length=200)

    @model_validator(mode="after")
    def unique_components(self):
        if len({part.id for part in self.components}) != len(self.components):
            raise ValueError("Each component box needs a distinct ID")
        return self


class Panel(BaseModel):
    active: bool = False
    tested: bool = False
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    version: int = Field(ge=0, le=2147483646)
    name: Name
    customer: str = Field(default="", max_length=100)
    model: Name
    revision: Name
    description: str = Field(default="", max_length=1000)
    overview: Digest
    zones: list[Zone] = Field(max_length=100)

    @model_validator(mode="after")
    def unique_zones(self):
        if sum(len(z.components) for z in self.zones) > 4000:
            raise ValueError("A panel can have up to 4000 component boxes")
        count = len(self.zones)
        if len({z.id for z in self.zones}) != count or len(
            {z.name.casefold() for z in self.zones}
        ) != count:
            raise ValueError("Zone IDs and names must be unique")
        return self


@router.get("")
async def list_panels(member: OrgMember, service: Panels, response: Response) -> list[dict]:
    response.headers.update(NO_STORE)
    return await service.summaries(member)


@router.get("/training-links/{dataset_id}")
async def training_links(
    dataset_id: UUID, member: OrgMember, service: Panels, response: Response
) -> list[dict]:
    response.headers.update(NO_STORE)
    return await service.training_links(member, dataset_id)


@router.get("/{panel_id}")
async def load_panel(
    panel_id: UUID, member: OrgMember, service: Panels, response: Response
) -> Panel:
    response.headers.update(NO_STORE)
    return await service.load(member, panel_id)


@router.put("/{panel_id}")
async def save_panel(
    panel_id: UUID, data: Panel, member: OrgMember, service: Panels, _: BrowserOrigin
):
    document = data.model_dump(mode="json", exclude={"version", "active", "tested"})
    return {"version": await service.save(member, panel_id, data.version, document)}


@router.post("/{panel_id}/activate")
async def activate(
    panel_id: UUID, version: int, member: OrgMember, service: Panels, _: BrowserOrigin
):
    return {"version": await service.activate(member, panel_id, version)}


@router.post("/{panel_id}/photos")
async def upload_photo(
    panel_id: UUID, request: Request, member: OrgMember, service: Panels, _: BrowserOrigin
):
    return {"digest": await service.upload(member, panel_id, await read_jpeg(request))}


@router.get("/{panel_id}/photos/{digest}")
async def panel_photo(panel_id: UUID, digest: Digest, member: OrgMember, service: Panels):
    path = await service.photo(member, panel_id, digest)
    return FileResponse(path, media_type="image/jpeg", headers=NO_STORE)


@router.post("/part-suggestions")
async def suggest_components(
    member: OrgMember,
    request: Request,
    service: Annotated[PartSuggestionService, Depends(get_part_suggestion_service)],
    _: BrowserOrigin,
) -> Response:
    """Suggest components on a zone crop or close-up without creating a training dataset."""
    content = await service.suggest_image(member, await read_jpeg(request))
    return Response(content, media_type="application/json", headers=NO_STORE)


class StartScan(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    serial: Name


@router.post("/{panel_id}/scans")
async def start_scan(
    panel_id: UUID, data: StartScan, member: OrgMember, service: Panels, _: BrowserOrigin
):
    return {"id": await service.start(member, panel_id, data.serial)}


@router.get("/{panel_id}/scans")
async def history(panel_id: UUID, member: OrgMember, service: Panels, response: Response):
    response.headers.update(NO_STORE)
    return await service.history(member, panel_id)


@router.get("/{panel_id}/scans/{scan_id}")
async def scan(
    panel_id: UUID, scan_id: UUID, member: OrgMember, service: Panels, response: Response,
):
    response.headers.update(NO_STORE)
    return await service.scan(member, panel_id, scan_id)


@router.post("/{panel_id}/scans/{scan_id}/frames")
async def frame(
    panel_id: UUID, scan_id: UUID, request: Request, member: OrgMember, service: Panels,
    _: BrowserOrigin, retake: UUID | None = None,
):
    return await service.frame(member, panel_id, scan_id, await read_jpeg(request), retake)


@router.post("/{panel_id}/scans/{scan_id}/finish")
async def finish(
    panel_id: UUID, scan_id: UUID, member: OrgMember, service: Panels, _: BrowserOrigin
):
    return await service.finish(member, panel_id, scan_id)


class Resolution(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    zone_id: UUID
    component_id: UUID | None = None
    disposition: Literal["PASS", "FAIL"]
    reason: str = Field(min_length=3, max_length=1000)


@router.post("/{panel_id}/scans/{scan_id}/resolutions", status_code=201)
async def resolve_review(
    panel_id: UUID, scan_id: UUID, data: Resolution, member: OrgMember,
    user: CurrentUserDependency, service: Panels, _: BrowserOrigin,
):
    """Record an engineer's decision on one REVIEW result. It cannot be edited or deleted."""
    return await service.resolve(member, user, panel_id, scan_id, data.model_dump())


@router.get("/{panel_id}/scans/{scan_id}/resolutions")
async def resolutions(
    panel_id: UUID, scan_id: UUID, member: OrgMember, service: Panels, response: Response,
):
    response.headers.update(NO_STORE)
    return await service.resolutions(member, panel_id, scan_id)


@router.get("/{panel_id}/scans/{scan_id}/photos/{digest}")
async def evidence(
    panel_id: UUID, scan_id: UUID, digest: Digest, member: OrgMember, service: Panels,
):
    path = await service.evidence(member, panel_id, scan_id, digest)
    return FileResponse(path, media_type="image/jpeg", headers=NO_STORE)
