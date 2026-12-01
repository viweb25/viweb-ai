"""ROI Studio data: a golden reference photo and its regions of interest."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

JsonObject = dict[str, Any]


@dataclass(frozen=True)
class RoiConfig:
    """Regions are JSON objects in 0-1 coordinates of the reference photo:

    ``{id, name, shape, geometry, role, rule: {kind, component, count, sensitivity,
    confidence}, mandatory}``; see ``policies`` for what each field means.
    """

    dataset_id: UUID
    reference_photo_id: UUID
    reference_width: int
    reference_height: int
    regions: list[JsonObject]
    revision: int
    updated_at: datetime | None = None
