"""Reconcile model detections and reference checks in the aligned zone image."""


def overlap(part, box):
    """Intersection over union in normalized coordinates."""
    left, top = part["x"], part["y"]
    right, bottom = left + part["w"], top + part["h"]
    width = max(0, min(right, box["x2"]) - max(left, box["x1"]))
    height = max(0, min(bottom, box["y2"]) - max(top, box["y1"]))
    area = (box["x2"] - box["x1"]) * (box["y2"] - box["y1"])
    intersection = width * height
    return intersection / (part["w"] * part["h"] + area - intersection)


def combine_checks(components, checks, detections):
    """A model can flag a disagreement, never clear a reference failure."""
    parts = {p["id"]: p for p in components if p["required"]}
    labels = {p["name"] for p in parts.values()}
    candidates = {key: [] for key in parts}
    ambiguous = set()
    extra = set()
    for index, box in enumerate(detections):
        if box["label"] not in labels:
            continue
        matches = [
            key for key, part in parts.items()
            if part["name"] == box["label"] and overlap(part, box) >= 0.5
        ]
        if not matches:
            # Reference-only boxes of the same class are allowed.
            if not any(not p["required"] and p["name"] == box["label"]
                       and overlap(p, box) >= 0.5 for p in components):
                extra.add(box["label"])
        elif len(matches) > 1:
            ambiguous.update(matches)
        else:
            candidates[matches[0]].append(index)

    combined = []
    for check in checks:
        key = check["id"]
        indexes = candidates[key]
        if key in ambiguous or len(indexes) > 1:
            reason = "Ambiguous detections. Verify the component manually."
        elif not indexes:
            reason = "No matching detection at this location."
        elif parts[key]["name"] in extra:
            reason = "Additional detection outside the marked locations."
        else:
            reason = ""
        item = {**check, "reference_status": check["status"]}
        if reason:
            if check["status"] != "FAIL":
                item["status"] = "REVIEW"
            item["reason"] = reason + " " + check["reason"]
        else:
            item["detection"] = indexes[0]
            score = detections[indexes[0]]["confidence"]
            item["reason"] = f"Detected at {score:.0%} confidence. " + check["reason"]
        combined.append(item)
    return combined
