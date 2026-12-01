"""Request contracts for the one-photo defect check."""

from uuid import UUID

from pydantic import BaseModel, Field, model_validator


class CheckArea(BaseModel):
    """An area to check for defects, in 0-1 photo coordinates."""

    x1: float = Field(ge=0, le=1)
    y1: float = Field(ge=0, le=1)
    x2: float = Field(ge=0, le=1)
    y2: float = Field(ge=0, le=1)
    name: str = Field(default="", max_length=80)

    @model_validator(mode="after")
    def has_size(self):
        if abs(self.x2 - self.x1) < 0.02 or abs(self.y2 - self.y1) < 0.02:
            raise ValueError("Draw a larger area to check")
        return self


class TeachDefectCheck(BaseModel):
    photo_id: UUID = Field(description="A project photo that shows a GOOD part")
    areas: list[CheckArea] = Field(min_length=1, max_length=8)
