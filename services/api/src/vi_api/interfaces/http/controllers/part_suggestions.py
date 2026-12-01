"""Suggest a box for every part on a project photo ("Find parts automatically")."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from vi_api.app.training.part_suggestion_service import PartSuggestionService
from vi_api.container import get_part_suggestion_service
from vi_api.interfaces.http.dependencies.identity import BrowserOrigin, OrgMember

router = APIRouter(
    prefix="/api/v1/organisations/{org_id}/training-datasets/{dataset_id}/photos/{photo_id}",
    tags=["Part suggestions"],
)
Suggestions = Annotated[PartSuggestionService, Depends(get_part_suggestion_service)]


Names = Annotated[list[Annotated[str, Query(max_length=80)]], Query(max_length=20)]


@router.post("/part-suggestions")
async def suggest_parts(
    dataset_id: UUID,
    photo_id: UUID,
    member: OrgMember,
    service: Suggestions,
    _: BrowserOrigin,
    names: Names = [],  # noqa: B006
) -> Response:
    """Box every separate part; parts that look alike share a group number.

    With ``names`` (``?names=bolt&names=fan``) parts matching a name are found whole and
    come back labelled. That takes about 30 s on a server without a graphics card.
    """
    wanted = [" ".join(name.split()) for name in names if name.strip()]
    content = await service.suggest(member, dataset_id, photo_id, wanted)
    return Response(content, media_type="application/json", headers={"Cache-Control": "no-store"})
