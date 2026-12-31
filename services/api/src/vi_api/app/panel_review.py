"""Engineer decisions on REVIEW results. The automated result is never changed."""
from vi_api.domain.errors import Conflict, InvalidInput, NotFound


def verdict(statuses):
    if "FAIL" in statuses:
        return "FAIL"
    if statuses and all(s == "PASS" for s in statuses):
        return "PASS"
    return "REVIEW"


def final_decision(scan: dict) -> str | None:
    """Combine the automated results with the latest manual decision on each REVIEW."""
    if not scan["decision"]:
        return None
    if scan["decision"] == "FAIL":
        return "FAIL"
    # Resolutions are in recorded order, so a later decision replaces an earlier one.
    manual = {(str(r["zone_id"]), str(r["component_id"] or "")): r["disposition"]
              for r in scan["resolutions"]}
    statuses = []
    for zone in scan["template"]["zones"]:
        record = scan["results"].get(zone["id"])
        if record is None:
            statuses.append("REVIEW")
        elif record["checks"]:
            statuses.extend(
                manual.get((zone["id"], check["id"]), "REVIEW")
                if check["status"] == "REVIEW" else check["status"]
                for check in record["checks"]
            )
        else:
            automated = record["status"]
            statuses.append(
                manual.get((zone["id"], ""), "REVIEW") if automated == "REVIEW" else automated
            )
    return verdict(statuses)


def resolve(scan: dict, request: dict) -> dict:
    """Validate one manual decision and return the values to append to the history."""
    if not scan["decision"]:
        raise Conflict("Finish the inspection before resolving its reviews.", "scan_unfinished")
    zone, component = str(request["zone_id"]), request["component_id"]
    if zone not in {z["id"] for z in scan["template"]["zones"]}:
        raise NotFound("Inspection area not found")
    record = scan["results"].get(zone)
    if record is None:
        raise InvalidInput("This area was not photographed. Inspect it again.", "area_not_scanned")
    if component is None:
        if record["checks"]:
            raise InvalidInput("Choose the part to resolve.", "component_required")
        original = {k: v for k, v in record.items() if k != "checks"}
    else:
        original = next((c for c in record["checks"] if c["id"] == str(component)), None)
        if original is None:
            raise NotFound("Part result not found")
        original = {**original, "image": record["image"], "captured": record["captured"]}
    if original["status"] != "REVIEW":
        raise Conflict("Only REVIEW results can be resolved.", "not_reviewable")
    earlier = [r["disposition"] for r in scan["resolutions"]
               if str(r["zone_id"]) == zone
               and str(r["component_id"] or "") == str(component or "")]
    if "FAIL" in earlier:
        raise Conflict("A manual FAIL is final. Inspect the panel again.", "resolution_final")
    if earlier and request["disposition"] == "PASS":
        raise Conflict("This result is already resolved.", "already_resolved")
    entry = {**request, "original_status": original["status"], "original_result": original}
    resolved = {**scan, "resolutions": [*scan["resolutions"], entry]}
    return {**entry, "final_decision": final_decision(resolved)}
