"""One-photo defect check: learn a good part from one photo, then PASS/FAIL new photos."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response

from vi_api.app.training.defect_check_service import DefectCheckService
from vi_api.container import get_defect_check_service
from vi_api.interfaces.http.dependencies.identity import BrowserOrigin, OrgMember
from vi_api.interfaces.http.schemas.defect_check import TeachDefectCheck
from vi_api.interfaces.http.validation import read_jpeg

router = APIRouter(
    prefix="/api/v1/organisations/{org_id}/training-datasets/{dataset_id}/defect-check",
    tags=["Defect check"],
)
Checks = Annotated[DefectCheckService, Depends(get_defect_check_service)]
NO_STORE = {"Cache-Control": "no-store"}


def json_response(content: bytes) -> Response:
    return Response(content, media_type="application/json", headers=NO_STORE)


@router.put("")
async def teach_defect_check(
    dataset_id: UUID, data: TeachDefectCheck, member: OrgMember, service: Checks, _: BrowserOrigin
) -> Response:
    """Teach from one photo of a GOOD part. Takes about 10-30 seconds per area."""
    areas = [area.model_dump() for area in data.areas]
    return json_response(await service.teach(member, dataset_id, data.photo_id, areas))


@router.get("")
async def defect_check_info(dataset_id: UUID, member: OrgMember, service: Checks) -> Response:
    content = await service.info(member, dataset_id)
    return json_response(content) if content is not None else json_response(b"null")


@router.post("/inspect")
async def inspect_photo(
    dataset_id: UUID,
    request: Request,
    member: OrgMember,
    service: Checks,
    _: BrowserOrigin,
    sensitivity: Annotated[float, Query(ge=0, le=1)] = 0.5,
) -> Response:
    """PASS/FAIL a new photo; FAIL lists each defect box and includes a heatmap."""
    image = await read_jpeg(request)
    return json_response(await service.inspect(member, dataset_id, image, sensitivity))
