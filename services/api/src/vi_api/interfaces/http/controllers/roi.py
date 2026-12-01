"""ROI Studio: golden reference, regions with rules, and per-region inspection."""

from dataclasses import asdict
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse

from vi_api.app.roi.service import RoiService
from vi_api.container import get_roi_service
from vi_api.interfaces.http.dependencies.identity import BrowserOrigin, OrgMember
from vi_api.interfaces.http.schemas.roi import RoiConfigResponse, SaveRoiConfig
from vi_api.interfaces.http.validation import read_jpeg

router = APIRouter(
    prefix="/api/v1/organisations/{org_id}/training-datasets/{dataset_id}/roi-config",
    tags=["ROI Studio"],
)
Roi = Annotated[RoiService, Depends(get_roi_service)]
NO_STORE = {"Cache-Control": "no-store"}


@router.get("")
async def load_config(
    dataset_id: UUID, member: OrgMember, service: Roi, response: Response
) -> RoiConfigResponse | None:
    response.headers.update(NO_STORE)
    config = await service.load(member, dataset_id)
    return RoiConfigResponse.model_validate(asdict(config)) if config else None


@router.put("")
async def save_config(
    dataset_id: UUID, data: SaveRoiConfig, member: OrgMember, service: Roi, _: BrowserOrigin
) -> RoiConfigResponse:
    """Save the golden reference and regions. Teaching defect regions takes ~10-30 s each."""
    config = await service.save(
        member,
        dataset_id,
        data.reference_photo_id,
        [region.model_dump() for region in data.regions],
        data.revision,
    )
    return RoiConfigResponse.model_validate(asdict(config))


@router.post("/inspect")
async def inspect_photo(
    dataset_id: UUID, request: Request, member: OrgMember, service: Roi, _: BrowserOrigin
) -> JSONResponse:
    """Align the photo to the golden reference and judge every region."""
    image = await read_jpeg(request)
    return JSONResponse(await service.inspect(member, dataset_id, image), headers=NO_STORE)
