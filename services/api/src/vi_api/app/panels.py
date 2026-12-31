import base64
import json
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from vi_api.app.panel_review import final_decision, resolve, verdict
from vi_api.app.zone_detection import combine_checks
from vi_api.domain.errors import (
    Conflict,
    InvalidInput,
    NotFound,
    PayloadTooLarge,
    PermissionDenied,
    Unavailable,
)
from vi_api.domain.identity.models import Membership
from vi_api.domain.training.policies import require_editor


def require_setup(member: Membership):
    if member.role not in {"admin", "owner"}:
        raise PermissionDenied("Ask a workspace owner or admin to configure this inspection.")


def references(document: dict) -> set[str]:
    return {document["overview"]} | {z["photo"] for z in document["zones"] if z["photo"]}


class PanelService:
    def __init__(self, panels, photos, limit: int, inference=None, jobs=None):
        self.panels = panels
        self.photos = photos
        self.limit = limit
        self.inference = inference
        self.jobs = jobs

    async def training_links(self, member, dataset):
        return await self.panels.training_links(member.org_id, dataset)

    async def validate_training(self, member, document):
        models = {}
        for zone in document["zones"]:
            link = zone.get("training")
            if not link or not link.get("job"):
                continue
            key = UUID(link["dataset"]), UUID(link["job"])
            if key not in models:
                models[key] = await self.jobs.panel_classes(member, *key)
            parts = [p for p in zone["components"] if p["required"]]
            if not parts or any(p["quantity"] != 1 for p in parts):
                raise InvalidInput(f'{zone["name"]} needs one required box per component.')
            missing = {p["name"] for p in parts} - models[key]
            if missing:
                names = ", ".join(sorted(missing))
                raise InvalidInput(f'{zone["name"]} model lacks required classes · {names}')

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
        require_setup(member)
        if not await self.photos.available(member.org_id, panel, references(document)):
            raise InvalidInput("A panel photo is missing. Upload it again.", "photo_missing")
        await self.validate_training(member, document)
        return await self.panels.save(member.org_id, panel, version, document)

    async def activate(self, member, panel, version):
        require_setup(member)
        template = await self.load(member, panel)
        if template["version"] != version or template.get("active"):
            raise Conflict("Panel changed. Reload the setup before activating.")
        if not template.get("tested"):
            raise InvalidInput("Finish a passing test on this version before activation.")
        await self.validate_training(member, template)
        document = {k: v for k, v in template.items() if k not in ("version", "tested")}
        document["active"] = True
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
        if member.role == "operator" and not template.get("active"):
            raise PermissionDenied("This panel is still in setup. Ask an engineer to activate it.")
        if not template["zones"]:
            raise InvalidInput("Register at least one zone first.")
        await self.validate_training(member, template)
        return await self.panels.start_scan(member.org_id, panel, serial, template)

    async def history(self, member, panel):
        return await self.panels.history(member.org_id, panel)

    async def scan(self, member, panel, scan):
        run = await self.panels.scan(member.org_id, panel, scan)
        return {**run, "final_decision": final_decision(run)}

    async def resolutions(self, member, panel, scan):
        return (await self.scan(member, panel, scan))["resolutions"]

    async def resolve(self, member, user, panel, scan, request: dict):
        """Record an engineer's decision without touching the automated result or setup."""
        if member.role not in {"admin", "owner"}:
            raise PermissionDenied("Only an engineer can resolve a review.")
        name = user.display_name or user.email or str(user.id)
        reviewer = dict(reviewer_id=user.id, reviewer_name=name, reviewer_role=member.role)
        return await self.panels.resolve(
            member.org_id, panel, scan,
            lambda run: {**resolve(run, request), **reviewer},
        )

    async def frame(self, member, panel, scan, image, retake):
        require_editor(member)
        run = await self.scan(member, panel, scan)
        if member.role == "operator" and not run["template"].get("active"):
            raise PermissionDenied("Only engineers can test a draft inspection.")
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
        aligned = base64.b64decode(result["image"], validate=True)
        link = zone.get("training") or {}
        evidence = {}
        if link.get("job"):
            raw = await self.jobs.preview(
                member, UUID(link["dataset"]), UUID(link["job"]), aligned,
                link["confidence"], check=False, reference=None,
            )
            detections = json.loads(raw)
            checks = combine_checks(zone["components"], checks, detections)
            evidence = {"detections": detections}
        status = verdict([p["status"] for p in checks])
        digest = await self.upload(member, panel, aligned)
        record = dict(status=status, checks=checks, image=digest,
                      captured=datetime.now(UTC).isoformat(), inliers=result["inliers"], **evidence)
        await self.panels.update_scan(member.org_id, panel, scan, prior, {**prior, key: record})
        return {"zone": key, "result": record}

    async def finish(self, member, panel, scan):
        require_editor(member)
        run = await self.scan(member, panel, scan)
        if member.role == "operator" and not run["template"].get("active"):
            raise PermissionDenied("Only engineers can test a draft inspection.")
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
