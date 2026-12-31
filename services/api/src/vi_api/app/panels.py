import base64
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from vi_api.domain.errors import Conflict, InvalidInput, NotFound, PayloadTooLarge, Unavailable
from vi_api.domain.identity.models import Membership
from vi_api.domain.training.policies import require_editor


def references(document: dict) -> set[str]:
    return {document["overview"]} | {z["photo"] for z in document["zones"] if z["photo"]}


class PanelService:
    def __init__(self, panels, photos, limit: int, inference=None):
        self.panels = panels
        self.photos = photos
        self.limit = limit
        self.inference = inference

    async def summaries(self, member: Membership):
        return await self.panels.summaries(member.org_id)

    async def load(self, member: Membership, panel: UUID):
        return await self.panels.load(member.org_id, panel)

    async def upload(self, member: Membership, panel: UUID, image: bytes) -> str:
        require_editor(member)
        digest = sha256(image).hexdigest()
        if not await self.photos.upload(member.org_id, panel, digest, image, self.limit):
            raise PayloadTooLarge("Workspace photo storage limit reached", "storage_limit_reached")
        return digest

    async def save(self, member: Membership, panel: UUID, version: int, document: dict):
        require_editor(member)
        if not await self.photos.available(member.org_id, panel, references(document)):
            raise InvalidInput("A panel photo is missing. Upload it again.", "photo_missing")
        return await self.panels.save(member.org_id, panel, version, document)

    async def photo(self, member: Membership, panel: UUID, digest: str) -> Path:
        document = await self.load(member, panel)
        if digest not in references(document) or not await self.photos.available(
            member.org_id, panel, [digest]
        ):
            raise NotFound("Panel photo not found")
        return self.photos.path(member.org_id, panel, digest)

    async def start(self, member, panel, serial):
        require_editor(member)
        template = await self.load(member, panel)
        if not template["zones"]:
            raise InvalidInput("Register at least one zone first.")
        return await self.panels.start_scan(member.org_id, panel, serial, template)

    async def history(self, member, panel):
        return await self.panels.history(member.org_id, panel)

    async def scan(self, member, panel, scan):
        return await self.panels.scan(member.org_id, panel, scan)

    async def frame(self, member, panel, scan, image, retake):
        require_editor(member)
        run = await self.scan(member, panel, scan)
        if run["decision"]:
            raise Conflict("Inspection already finished.")
        template = run["template"]
        result = await self.inference.scan_panel(member.org_id, panel, template, image)
        if "message" in result:
            return {"message": result["message"]}
        key = result["zone"]
        prior = run["results"]
        zone = next((z for z in template["zones"] if z["id"] == key), None)
        if not zone:
            raise Unavailable("Unknown inspection zone.")
        if retake and str(retake) != key:
            return {"message": "Different zone detected. Frame the selected zone."}
        if key in prior and not retake:
            return {"message": f'{zone["name"]} already recorded. Move to the next zone.'}
        expected = {p["id"] for p in zone.get("components", []) if p["required"]}
        checks = result["checks"]
        if {p["id"] for p in checks} != expected or len(checks) != len(expected):
            raise Unavailable("Incomplete component results. Please retry.")
        status = verdict([p["status"] for p in checks])
        digest = await self.upload(member, panel, base64.b64decode(result["image"], validate=True))
        record = dict(status=status, checks=checks, image=digest,
                      captured=datetime.now(UTC).isoformat(), inliers=result["inliers"])
        await self.panels.update_scan(member.org_id, panel, scan, prior, {**prior, key: record})
        return {"zone": key, "result": record}

    async def finish(self, member, panel, scan):
        require_editor(member)
        run = await self.scan(member, panel, scan)
        if not run["decision"]:
            results = run["results"]
            statuses = [results.get(z["id"], {}).get("status") for z in run["template"]["zones"]]
            await self.panels.update_scan(
                member.org_id, panel, scan, results, results, verdict(statuses)
            )
        return await self.scan(member, panel, scan)

    async def evidence(self, member, panel, scan, digest):
        run = await self.scan(member, panel, scan)
        allowed = references(run["template"]) | {r["image"] for r in run["results"].values()}
        if digest not in allowed or not await self.photos.available(member.org_id, panel, [digest]):
            raise NotFound("Inspection photo not found")
        return self.photos.path(member.org_id, panel, digest)


def verdict(statuses):
    if "FAIL" in statuses:
        return "FAIL"
    if statuses and all(s == "PASS" for s in statuses):
        return "PASS"
    return "REVIEW"
