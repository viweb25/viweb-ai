"""ROI Studio request and response contracts."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

Unit = Annotated[float, Field(ge=0, le=1)]
Name = Annotated[str, Field(max_length=80)]


class RectGeometry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: Unit
    y: Unit
    w: Annotated[float, Field(gt=0, le=1)]
    h: Annotated[float, Field(gt=0, le=1)]


class RotatedGeometry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cx: Unit
    cy: Unit
    w: Annotated[float, Field(gt=0, le=1.5)]
    h: Annotated[float, Field(gt=0, le=1.5)]
    angle: Annotated[float, Field(ge=-180, le=180)] = 0


class PolygonGeometry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    points: list[tuple[Unit, Unit]] = Field(min_length=3, max_length=64)


class CircleGeometry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cx: Unit
    cy: Unit
    rx: Annotated[float, Field(gt=0, le=1)]
    ry: Annotated[float, Field(gt=0, le=1)]


GEOMETRY = {
    "rect": RectGeometry,
    "rotated_rect": RotatedGeometry,
    "polygon": PolygonGeometry,
    "circle": CircleGeometry,
}


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["present", "count", "defect"]
    component: Name | None = None
    count: Annotated[int, Field(ge=0, le=500)] | None = None
    sensitivity: Annotated[float, Field(ge=0, le=1)] = 0.5
    confidence: Annotated[float, Field(ge=0.05, le=0.99)] = 0.5


class Region(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Annotated[str, Field(min_length=1, max_length=64)]
    name: Name = ""
    shape: Literal["rect", "rotated_rect", "polygon", "circle", "full"]
    geometry: dict = Field(default_factory=dict)
    role: Literal["inspect", "ignore"] = "inspect"
    rule: Rule | None = None
    mandatory: bool = True

    @model_validator(mode="after")
    def check(self):
        model = GEOMETRY.get(self.shape)
        self.geometry = model.model_validate(self.geometry).model_dump() if model else {}
        if self.role == "inspect" and self.rule is None:
            raise ValueError(f"{self.name or 'Region'}: choose what to check")
        return self


class SaveRoiConfig(BaseModel):
    reference_photo_id: UUID
    regions: list[Region] = Field(max_length=64)
    revision: int = Field(ge=0)


class RoiConfigResponse(BaseModel):
    dataset_id: UUID
    reference_photo_id: UUID
    reference_width: int
    reference_height: int
    regions: list[Region]
    revision: int
    updated_at: datetime | None = None
