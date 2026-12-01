"""Pure ROI rules: region shapes, and judging each region on an aligned photo.

Shapes (``geometry`` in 0-1 coordinates of the reference photo):
  rect          {x, y, w, h}
  rotated_rect  {cx, cy, w, h, angle}   angle in degrees, turned in pixel space
  polygon       {points: [[x, y], ...]}
  circle        {cx, cy, rx, ry}        rx/ry as shares of width/height
  full          {}                      the whole photo

Roles: ``inspect`` regions carry a rule; ``ignore`` regions hide parts and defects whose
centre falls inside them (moving cables, labels that change, the conveyor).

Rules: ``present`` (at least one ``component``), ``count`` (exactly ``count``), ``defect``
(nothing looks different from the reference inside the region).
"""

import math
from collections.abc import Iterable

from vi_api.domain.errors import InvalidInput
from vi_api.domain.roi.models import JsonObject

SHAPES = frozenset({"rect", "rotated_rect", "polygon", "circle", "full"})
RULES = frozenset({"present", "count", "defect"})
MAX_REGIONS = 64
DEFAULT_CONFIDENCE = 0.5
DEFAULT_SENSITIVITY = 0.5


def outline(region: JsonObject, width: int, height: int) -> list[tuple[float, float]] | None:
    """Corner points in pixels, or None for circles and the full photo."""
    shape, g = region["shape"], region.get("geometry") or {}
    if shape == "rect":
        x, y, w, h = g["x"] * width, g["y"] * height, g["w"] * width, g["h"] * height
        return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    if shape == "rotated_rect":
        cx, cy = g["cx"] * width, g["cy"] * height
        hw, hh = g["w"] * width / 2, g["h"] * height / 2
        turn = math.radians(g.get("angle", 0))
        cos, sin = math.cos(turn), math.sin(turn)
        return [
            (cx + dx * cos - dy * sin, cy + dx * sin + dy * cos)
            for dx, dy in ((-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh))
        ]
    if shape == "polygon":
        return [(x * width, y * height) for x, y in g["points"]]
    return None


def contains(region: JsonObject, x: float, y: float, width: int, height: int) -> bool:
    """Is the pixel point (x, y) inside the region?"""
    shape, g = region["shape"], region.get("geometry") or {}
    if shape == "full":
        return 0 <= x <= width and 0 <= y <= height
    if shape == "circle":
        rx, ry = g["rx"] * width, g["ry"] * height
        if rx <= 0 or ry <= 0:
            return False
        return ((x - g["cx"] * width) / rx) ** 2 + ((y - g["cy"] * height) / ry) ** 2 <= 1
    points = outline(region, width, height) or []
    inside = False
    for (x1, y1), (x2, y2) in zip(points, points[1:] + points[:1], strict=True):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def bounds(region: JsonObject, width: int, height: int) -> tuple[float, float, float, float]:
    """0-1 bounding box, clipped to the photo."""
    shape, g = region["shape"], region.get("geometry") or {}
    if shape == "full":
        return 0.0, 0.0, 1.0, 1.0
    if shape == "circle":
        box = (g["cx"] - g["rx"], g["cy"] - g["ry"], g["cx"] + g["rx"], g["cy"] + g["ry"])
    else:
        points = outline(region, width, height) or []
        xs, ys = [p[0] / width for p in points], [p[1] / height for p in points]
        box = (min(xs), min(ys), max(xs), max(ys))
    return (max(0.0, box[0]), max(0.0, box[1]), min(1.0, box[2]), min(1.0, box[3]))


def validate(regions: list[JsonObject], width: int, height: int) -> None:
    if len(regions) > MAX_REGIONS:
        raise InvalidInput(f"Use at most {MAX_REGIONS} regions.")
    if len({region["id"] for region in regions}) != len(regions):
        raise InvalidInput("Each region needs its own id.")
    for region in regions:
        name = region.get("name") or "A region"
        if region["shape"] not in SHAPES:
            raise InvalidInput(f"{name}: unknown shape.")
        x1, y1, x2, y2 = bounds(region, width, height)
        if (x2 - x1) * width < 8 or (y2 - y1) * height < 8:
            raise InvalidInput(f"{name} is too small or outside the photo.")
        if region["role"] == "ignore":
            continue
        rule = region.get("rule") or {}
        kind = rule.get("kind")
        if kind not in RULES:
            raise InvalidInput(f"{name}: choose what to check.")
        if kind in {"present", "count"} and not rule.get("component"):
            raise InvalidInput(f"{name}: choose the part to look for.")
        if kind == "count" and not (isinstance(rule.get("count"), int) and rule["count"] >= 0):
            raise InvalidInput(f"{name}: enter how many parts must be there.")


def defect_regions(regions: Iterable[JsonObject]) -> list[JsonObject]:
    """Regions checked by the one-photo defect model, in the order its areas are taught."""
    return [
        region
        for region in regions
        if region["role"] == "inspect" and (region.get("rule") or {}).get("kind") == "defect"
    ]


def needs_detector(regions: Iterable[JsonObject]) -> bool:
    return any(
        region["role"] == "inspect"
        and (region.get("rule") or {}).get("kind") in {"present", "count"}
        for region in regions
    )


def _centre(item: JsonObject, width: int, height: int) -> tuple[float, float]:
    return (item["x1"] + item["x2"]) / 2 * width, (item["y1"] + item["y2"]) / 2 * height


def evaluate(
    regions: list[JsonObject],
    width: int,
    height: int,
    engine: JsonObject,
    model_ready: bool,
) -> JsonObject:
    """Judge every region. Never PASS a mandatory region that could not be checked.

    ``engine`` is the inference result: ``{alignment, detections | None, defects | None}``.
    Overall: any mandatory FAIL -> FAIL; else any mandatory ERROR -> ERROR; else any
    optional problem -> REVIEW; else PASS.
    """
    alignment = engine.get("alignment") or {}
    inspected = [region for region in regions if region["role"] == "inspect"]
    if not alignment.get("ok"):
        reason = alignment.get("reason") or "The photo could not be aligned to the reference."
        results = [_result(region, "ERROR", reason) for region in inspected]
        return {"decision": "ERROR", "reason": reason, "regions": results}

    ignored = [region for region in regions if region["role"] == "ignore"]

    def kept(items):
        return [
            item
            for item in items
            if not any(
                contains(zone, *_centre(item, width, height), width, height) for zone in ignored
            )
        ]

    detections = kept(engine["detections"]) if engine.get("detections") is not None else None
    defect_result = engine.get("defects")
    defects = kept(defect_result["defects"]) if defect_result else None
    area_of = {region["id"]: index for index, region in enumerate(defect_regions(regions))}

    results = []
    for region in inspected:
        rule = region.get("rule") or {}
        kind = rule.get("kind")
        if kind in {"present", "count"}:
            if detections is None or not model_ready:
                results.append(
                    _result(
                        region, "ERROR", "No trained model yet. Train the project to find parts."
                    )
                )
                continue
            component = rule["component"]
            floor = rule.get("confidence", DEFAULT_CONFIDENCE)
            found = [
                item
                for item in detections
                if item["label"] == component
                and item["confidence"] >= floor
                and contains(region, *_centre(item, width, height), width, height)
            ]
            expected = 1 if kind == "present" else rule["count"]
            ok = len(found) >= 1 if kind == "present" else len(found) == expected
            message = (
                f"{component} present"
                if kind == "present" and ok
                else f"{component} missing"
                if kind == "present"
                else f"{len(found)} of {expected} {component} found"
            )
            results.append(
                _result(
                    region,
                    "PASS" if ok else "FAIL",
                    message,
                    found=len(found),
                    expected=expected,
                    detections=found,
                )
            )
        else:
            if defects is None or region["id"] not in area_of:
                results.append(
                    _result(
                        region, "ERROR", "The defect check is not taught. Save the regions again."
                    )
                )
                continue
            index = area_of[region["id"]]
            inside = [
                item
                for item in defects
                if item["area"] == index
                and contains(region, *_centre(item, width, height), width, height)
            ]
            areas = defect_result.get("areas") or []
            score = next((area["score"] for area in areas if area["area"] == index), None)
            results.append(
                _result(
                    region,
                    "FAIL" if inside else "PASS",
                    f"{len(inside)} {'defect' if len(inside) == 1 else 'defects'} found"
                    if inside
                    else "Looks like the reference",
                    score=score,
                    defects=inside,
                )
            )

    mandatory = [result for result in results if result["mandatory"]]
    if any(result["status"] == "FAIL" for result in mandatory):
        decision = "FAIL"
    elif any(result["status"] == "ERROR" for result in mandatory):
        decision = "ERROR"
    elif any(result["status"] != "PASS" for result in results):
        decision = "REVIEW"
    else:
        decision = "PASS" if results else "ERROR"
    reason = "" if results else "Add at least one region to check."
    return {"decision": decision, "reason": reason, "regions": results}


def _result(region: JsonObject, status: str, message: str, **extra) -> JsonObject:
    return {
        "id": region["id"],
        "name": region.get("name") or "",
        "kind": (region.get("rule") or {}).get("kind"),
        "mandatory": bool(region.get("mandatory", True)),
        "status": status,
        "message": message,
        "found": extra.get("found"),
        "expected": extra.get("expected"),
        "score": extra.get("score"),
        "detections": extra.get("detections", []),
        "defects": extra.get("defects", []),
    }
