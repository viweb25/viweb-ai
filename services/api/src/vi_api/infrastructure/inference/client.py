"""HTTP client for the private inference service."""

import base64
import json
from uuid import UUID

import httpx

from vi_api.domain.errors import InvalidInput, NotFound, Unavailable
from vi_api.domain.inspection.ports import Engine, InspectionResult

INSPECT_TIMEOUT = 95
MODEL_INFO_TIMEOUT = 30
PREVIEW_TIMEOUT = 60
SUGGEST_TIMEOUT = 180  # naming parts by text takes ~30 s per photo on CPU
TEACH_TIMEOUT = 300
JPEG = {"Content-Type": "image/jpeg"}


def inspection_unavailable() -> Unavailable:
    return Unavailable("Inspection service unavailable", "inference_unavailable")


class HttpInferenceClient:
    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")

    async def inspect(
        self, engine: Engine, image: bytes, params: list[tuple[str, str]]
    ) -> InspectionResult:
        try:
            async with httpx.AsyncClient(timeout=INSPECT_TIMEOUT, trust_env=False) as client:
                result = await client.post(
                    f"{self.base_url}/api/v1/demo/{engine}",
                    params=params,
                    content=image,
                    headers=JPEG,
                )
        except httpx.HTTPError as exc:
            raise inspection_unavailable() from exc
        if result.status_code not in (200, 422):
            raise inspection_unavailable()
        return InspectionResult(result.status_code, result.content)

    async def scan_panel(self, org, panel, template, image):
        payload = {
            "org": str(org), "panel": str(panel), "overview": template["overview"],
            "zones": template["zones"], "jpeg": base64.b64encode(image).decode("ascii"),
        }
        try:
            async with httpx.AsyncClient(timeout=60, trust_env=False) as client:
                response = await client.post(f"{self.base_url}/api/v1/panel-scan", json=payload)
                if response.status_code == 422:
                    raise InvalidInput("Frame could not be read. Retake a clear photo.")
                response.raise_for_status()
                return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise Unavailable("Panel matching unavailable. Check the reference photos.") from exc

    async def detection_model(self) -> bytes:
        try:
            async with httpx.AsyncClient(timeout=MODEL_INFO_TIMEOUT, trust_env=False) as client:
                result = await client.get(f"{self.base_url}/api/v1/demo/detection-model")
                result.raise_for_status()
        except httpx.HTTPError as exc:
            raise inspection_unavailable() from exc
        return result.content

    async def preview(self, org_id: UUID, job_id: UUID, image: bytes, confidence: float) -> bytes:
        unavailable = Unavailable("Trained model preview unavailable", "preview_unavailable")
        try:
            async with httpx.AsyncClient(timeout=PREVIEW_TIMEOUT, trust_env=False) as client:
                result = await client.post(
                    f"{self.base_url}/api/v1/demo/trained-models/{org_id}/{job_id}/preview",
                    params={"confidence": confidence},
                    content=image,
                    headers=JPEG,
                )
                result.raise_for_status()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 422:
                raise InvalidInput(
                    "The model could not read this photo", "unreadable_photo"
                ) from exc
            raise unavailable from exc
        except httpx.HTTPError as exc:
            raise unavailable from exc
        return result.content

    async def suggest_parts(
        self, image: bytes, media_type: str, names: list[str] | None = None
    ) -> bytes:
        """Boxes for every separate part on the photo, grouped by look (and named)."""
        unavailable = Unavailable(
            "Part suggestions are unavailable", "part_suggestions_unavailable"
        )
        try:
            async with httpx.AsyncClient(timeout=SUGGEST_TIMEOUT, trust_env=False) as client:
                result = await client.post(
                    f"{self.base_url}/api/v1/part-proposals",
                    content=image,
                    headers={"Content-Type": media_type},
                    params={"names": names} if names else None,
                )
        except httpx.HTTPError as exc:
            raise unavailable from exc
        if result.status_code == 422:
            raise InvalidInput("The photo could not be read", "unreadable_photo")
        if result.status_code != 200:
            raise unavailable
        return result.content

    # ---- golden reference (ROI Studio) ------------------------------------------

    async def save_roi_reference(
        self, org_id: UUID, model_id: UUID, image: bytes, media_type: str
    ) -> dict:
        unavailable = Unavailable("Golden reference storage unavailable", "roi_unavailable")
        try:
            async with httpx.AsyncClient(timeout=PREVIEW_TIMEOUT, trust_env=False) as client:
                result = await client.put(
                    f"{self.base_url}/api/v1/roi-references/{org_id}/{model_id}",
                    content=image,
                    headers={"Content-Type": media_type},
                )
        except httpx.HTTPError as exc:
            raise unavailable from exc
        if result.status_code == 422:
            raise InvalidInput("The reference photo could not be read", "unreadable_photo")
        if result.status_code != 200:
            raise unavailable
        return result.json()

    async def inspect_roi(
        self,
        org_id: UUID,
        model_id: UUID,
        image: bytes,
        job_id: UUID | None,
        sensitivities: list[float] | None,
        defects: bool,
    ) -> dict:
        unavailable = Unavailable("Golden reference inspection unavailable", "roi_unavailable")
        params: dict[str, str] = {"defects": "true" if defects else "false"}
        if job_id is not None:
            params["job_id"] = str(job_id)
        if sensitivities:
            params["sensitivities"] = json.dumps(sensitivities)
        try:
            async with httpx.AsyncClient(timeout=TEACH_TIMEOUT, trust_env=False) as client:
                result = await client.post(
                    f"{self.base_url}/api/v1/roi-references/{org_id}/{model_id}/inspect",
                    params=params,
                    content=image,
                    headers=JPEG,
                )
        except httpx.HTTPError as exc:
            raise unavailable from exc
        if result.status_code == 404:
            raise NotFound(
                "Save the golden reference again, or train the project first.", "roi_model_missing"
            )
        if result.status_code == 422:
            raise InvalidInput("The photo could not be checked", "unreadable_photo")
        if result.status_code != 200:
            raise unavailable
        return result.json()

    # ---- one-photo defect check -------------------------------------------------

    def _defect_url(self, org_id: UUID, model_id: UUID) -> str:
        return f"{self.base_url}/api/v1/defect-models/{org_id}/{model_id}"

    async def teach_defect_check(
        self, org_id: UUID, model_id: UUID, image: bytes, media_type: str, areas: list[dict]
    ) -> bytes:
        try:
            async with httpx.AsyncClient(timeout=TEACH_TIMEOUT, trust_env=False) as client:
                result = await client.put(
                    self._defect_url(org_id, model_id),
                    params={"areas": json.dumps(areas)},
                    content=image,
                    headers={"Content-Type": media_type},
                )
        except httpx.HTTPError as exc:
            raise defect_check_unavailable() from exc
        return defect_check_content(result)

    async def defect_check_info(self, org_id: UUID, model_id: UUID) -> bytes | None:
        try:
            async with httpx.AsyncClient(timeout=MODEL_INFO_TIMEOUT, trust_env=False) as client:
                result = await client.get(self._defect_url(org_id, model_id))
        except httpx.HTTPError as exc:
            raise defect_check_unavailable() from exc
        if result.status_code == 404:
            return None
        return defect_check_content(result)

    async def inspect_defects(
        self, org_id: UUID, model_id: UUID, image: bytes, sensitivity: float
    ) -> bytes:
        try:
            async with httpx.AsyncClient(timeout=PREVIEW_TIMEOUT, trust_env=False) as client:
                result = await client.post(
                    f"{self._defect_url(org_id, model_id)}/inspect",
                    params={"sensitivity": sensitivity},
                    content=image,
                    headers=JPEG,
                )
        except httpx.HTTPError as exc:
            raise defect_check_unavailable() from exc
        if result.status_code == 404:
            raise NotFound("Teach the defect check first.", "defect_check_missing")
        return defect_check_content(result)


def defect_check_unavailable() -> Unavailable:
    return Unavailable("The defect check is unavailable", "defect_check_unavailable")


def defect_check_content(result: httpx.Response) -> bytes:
    if result.status_code == 422:
        try:
            message = result.json().get("detail") or "The photo could not be checked"
        except ValueError:
            message = "The photo could not be checked"
        raise InvalidInput(str(message), "defect_check_input")
    if result.status_code != 200:
        raise defect_check_unavailable()
    return result.content

