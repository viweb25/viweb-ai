import asyncio
from dataclasses import dataclass
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from vi_api.app.roi.service import RoiService
from vi_api.bootstrap import app
from vi_api.container import get_roi_service
from vi_api.domain.errors import InvalidInput, NotFound, PermissionDenied
from vi_api.domain.identity.models import CurrentUser, Membership
from vi_api.domain.roi import policies
from vi_api.domain.roi.models import RoiConfig
from vi_api.domain.training.models import PhotoFile
from vi_api.interfaces.http.dependencies.identity import get_current_user

ORG, DATASET = uuid4(), uuid4()
PHOTO = PhotoFile(uuid4(), "a" * 64, "image/jpeg")
OPERATOR = Membership(ORG, "Factory", "operator")
VIEWER = Membership(ORG, "Factory", "viewer")
ORIGIN = "http://127.0.0.1:3000"
W, H = 1000, 500


def region(rid, shape="rect", role="inspect", rule=None, mandatory=True, **geometry):
    defaults = {
        "rect": {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.4},
        "rotated_rect": {"cx": 0.5, "cy": 0.5, "w": 0.2, "h": 0.1, "angle": 90},
        "polygon": {"points": [[0.6, 0.1], [0.9, 0.1], [0.75, 0.6]]},
        "circle": {"cx": 0.5, "cy": 0.5, "rx": 0.05, "ry": 0.1},
        "full": {},
    }
    return {
        "id": rid,
        "name": rid.title(),
        "shape": shape,
        "geometry": geometry or defaults[shape],
        "role": role,
        "rule": rule,
        "mandatory": mandatory,
    }


def box(label, x, y, size=0.02, confidence=0.9, **extra):
    return {
        "label": label,
        "confidence": confidence,
        "x1": x - size,
        "y1": y - size,
        "x2": x + size,
        "y2": y + size,
        **extra,
    }


# ---------------------------------------------------------------- geometry


def test_shapes_contain_points_in_pixel_space():
    rect = region("r")
    assert policies.contains(rect, 150, 100, W, H) and not policies.contains(rect, 350, 100, W, H)
    # A 200x50 px bar turned 90 degrees becomes 50 px wide and 200 px tall.
    turned = region("t", "rotated_rect")
    assert policies.contains(turned, 500, 330, W, H) and not policies.contains(
        turned, 580, 250, W, H
    )
    triangle = region("p", "polygon")
    assert policies.contains(triangle, 750, 100, W, H)
    assert not policies.contains(triangle, 620, 280, W, H)
    circle = region("c", "circle")  # 50 px radius both ways
    assert policies.contains(circle, 540, 250, W, H) and not policies.contains(
        circle, 540, 290, W, H
    )
    assert policies.contains(region("f", "full"), 999, 499, W, H)


def test_bounds_and_validation():
    assert policies.bounds(region("t", "rotated_rect"), W, H) == pytest.approx(
        (0.475, 0.3, 0.525, 0.7)
    )
    policies.validate([region("a", rule={"kind": "defect"})], W, H)
    with pytest.raises(InvalidInput, match="choose the part"):
        policies.validate([region("a", rule={"kind": "present"})], W, H)
    with pytest.raises(InvalidInput, match="how many"):
        policies.validate([region("a", rule={"kind": "count", "component": "Bolt"})], W, H)
    with pytest.raises(InvalidInput, match="too small"):
        policies.validate(
            [region("a", rule={"kind": "defect"}, x=0.1, y=0.1, w=0.001, h=0.4)], W, H
        )
    with pytest.raises(InvalidInput, match="own id"):
        policies.validate([region("a", role="ignore"), region("a", role="ignore")], W, H)


# ---------------------------------------------------------------- rules

ALIGNED = {"ok": True, "confidence": 0.8, "inliers": 300}


def test_present_count_ignore_and_defect_rules():
    regions = [
        region(
            "bolts",
            rule={"kind": "count", "component": "Bolt", "count": 2},
            x=0.0,
            y=0.0,
            w=0.5,
            h=1.0,
        ),
        region("switch", "circle", rule={"kind": "present", "component": "Switch"}),
        region("wire", rule={"kind": "defect"}, x=0.6, y=0.0, w=0.4, h=1.0),
        region("cable", role="ignore", x=0.0, y=0.8, w=1.0, h=0.2),
    ]
    engine = {
        "alignment": ALIGNED,
        "detections": [
            box("Bolt", 0.1, 0.1),
            box("Bolt", 0.3, 0.5),
            box("Bolt", 0.2, 0.9),  # inside the ignore region: not counted
            box("Bolt", 0.4, 0.2, confidence=0.3),  # below the region's confidence
            box("Switch", 0.5, 0.5),
        ],
        "defects": {"areas": [{"area": 0, "score": 0.4}], "defects": []},
    }
    result = policies.evaluate(regions, W, H, engine, model_ready=True)
    assert result["decision"] == "PASS"
    by_id = {item["id"]: item for item in result["regions"]}
    assert by_id["bolts"]["found"] == 2 and by_id["bolts"]["status"] == "PASS"
    assert by_id["switch"]["message"] == "Switch present"
    assert by_id["wire"]["status"] == "PASS" and "cable" not in by_id

    engine["detections"] = engine["detections"][:1]
    engine["defects"]["defects"] = [box("", 0.8, 0.5, area=0, score=2.4)]
    result = policies.evaluate(regions, W, H, engine, model_ready=True)
    by_id = {item["id"]: item for item in result["regions"]}
    assert result["decision"] == "FAIL"
    assert by_id["bolts"]["message"] == "1 of 2 Bolt found"
    assert by_id["switch"]["message"] == "Switch missing"
    assert by_id["wire"]["status"] == "FAIL" and len(by_id["wire"]["defects"]) == 1


def test_never_pass_without_data():
    regions = [region("bolt", rule={"kind": "present", "component": "Bolt"})]
    unaligned = {"alignment": {"ok": False, "reason": "No match"}, "detections": None}
    result = policies.evaluate(regions, W, H, unaligned, model_ready=True)
    assert result["decision"] == "ERROR" and result["regions"][0]["status"] == "ERROR"

    no_model = {"alignment": ALIGNED, "detections": None}
    assert policies.evaluate(regions, W, H, no_model, model_ready=False)["decision"] == "ERROR"

    untaught = [region("wire", rule={"kind": "defect"})]
    assert policies.evaluate(untaught, W, H, no_model, model_ready=False)["decision"] == "ERROR"
    assert policies.evaluate([], W, H, no_model, model_ready=False)["decision"] == "ERROR"


def test_optional_problems_ask_for_review():
    regions = [
        region("bolt", rule={"kind": "present", "component": "Bolt"}),
        region("label", rule={"kind": "present", "component": "Label"}, mandatory=False),
    ]
    engine = {"alignment": ALIGNED, "detections": [box("Bolt", 0.2, 0.3)]}
    assert policies.evaluate(regions, W, H, engine, model_ready=True)["decision"] == "REVIEW"


# ---------------------------------------------------------------- service


class Configs:
    def __init__(self):
        self.config = None

    async def load(self, org_id, dataset_id):
        return self.config

    async def save(self, org_id, config):
        from dataclasses import replace

        self.config = replace(config, revision=config.revision + 1)
        return self.config.revision


class Datasets:
    async def find_photo(self, org_id, dataset_id, photo_id):
        return PHOTO if photo_id == PHOTO.id else None

    async def open(self, org_id, dataset_id):
        return object() if dataset_id == DATASET else None


@dataclass
class Job:
    id: object


class Jobs:
    def __init__(self, ids):
        self.ids = ids

    async def completed(self, org_id, dataset_id):
        return [Job(job) for job in self.ids]


class Files:
    def __init__(self, path):
        self.path = path

    async def photo_path(self, org_id, dataset_id, photo):
        return self.path


class Engine:
    def __init__(self):
        self.calls = []

    async def save_roi_reference(self, org_id, model_id, image, media_type):
        self.calls.append(("reference", image))
        return {"width": W, "height": H}

    async def inspect_roi(self, org_id, model_id, image, job_id, sensitivities, defects):
        self.calls.append(("inspect", job_id, sensitivities, defects))
        return {
            "alignment": ALIGNED,
            "detections": [box("Bolt", 0.2, 0.3)],
            "defects": {"areas": [{"area": 0, "score": 0.2}], "defects": [], "heatmap": "data:x"},
            "aligned_image": "data:y",
        }


class Defects:
    def __init__(self):
        self.taught = []

    async def teach_defect_check(self, org_id, model_id, image, media_type, areas):
        self.taught.append(areas)
        return b"{}"


@pytest.fixture
def service(tmp_path):
    photo = tmp_path / "golden.jpg"
    photo.write_bytes(b"golden")
    job = uuid4()
    return RoiService(Configs(), Datasets(), Jobs([job]), Files(photo), Engine(), Defects())


REGIONS = [
    region("bolt", rule={"kind": "present", "component": "Bolt"}),
    region("wire", "polygon", rule={"kind": "defect", "sensitivity": 0.7}),
]


def test_save_stores_reference_and_teaches_defect_areas_once(service):
    saved = asyncio.run(service.save(OPERATOR, DATASET, PHOTO.id, REGIONS, 0))
    assert saved.revision == 1 and saved.reference_width == W
    assert service.engine.calls == [("reference", b"golden")]
    (areas,) = service.defects.taught
    assert areas[0]["x1"] == pytest.approx(0.6) and areas[0]["y2"] == pytest.approx(0.6)
    # Saving again without moving the defect region does not re-teach.
    asyncio.run(service.save(OPERATOR, DATASET, PHOTO.id, REGIONS, 1))
    assert len(service.defects.taught) == 1
    with pytest.raises(PermissionDenied):
        asyncio.run(service.save(VIEWER, DATASET, PHOTO.id, REGIONS, 2))
    with pytest.raises(NotFound):
        asyncio.run(service.save(OPERATOR, DATASET, uuid4(), REGIONS, 2))


def test_inspect_uses_latest_model_and_region_sensitivities(service):
    with pytest.raises(NotFound, match="golden reference"):
        asyncio.run(service.inspect(VIEWER, DATASET, b"jpeg"))
    asyncio.run(service.save(OPERATOR, DATASET, PHOTO.id, REGIONS, 0))
    result = asyncio.run(service.inspect(VIEWER, DATASET, b"jpeg"))
    _, job_id, sensitivities, defects = service.engine.calls[-1]
    assert job_id == service.jobs.ids[0] and sensitivities == [0.7] and defects is True
    assert result["decision"] == "PASS" and result["heatmap"] == "data:x"
    assert [item["status"] for item in result["regions"]] == ["PASS", "PASS"]


# ---------------------------------------------------------------- HTTP


def test_http_validates_regions(service, monkeypatch):
    user = CurrentUser(uuid4(), "Operator", None, [OPERATOR])
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: user)
    monkeypatch.setitem(app.dependency_overrides, get_roi_service, lambda: service)
    url = f"/api/v1/organisations/{ORG}/training-datasets/{DATASET}/roi-config"
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.get(url).json() is None
        body = {"reference_photo_id": str(PHOTO.id), "regions": REGIONS, "revision": 0}
        saved = client.put(url, headers={"Origin": ORIGIN}, json=body)
        assert saved.status_code == 200, saved.text
        assert saved.json()["revision"] == 1 and saved.json()["regions"][1]["shape"] == "polygon"

        bad_shape = {**body, "regions": [region("x", "rect", rule={"kind": "defect"}, cx=0.5)]}
        assert client.put(url, headers={"Origin": ORIGIN}, json=bad_shape).status_code == 422
        no_rule = {**body, "regions": [region("x")]}
        assert client.put(url, headers={"Origin": ORIGIN}, json=no_rule).status_code == 422

        jpeg = b"\xff\xd8\xff" + b"0" * 8 + b"\xff\xd9"
        result = client.post(
            f"{url}/inspect", headers={"Origin": ORIGIN, "Content-Type": "image/jpeg"}, content=jpeg
        )
        assert result.status_code == 200 and result.json()["decision"] == "PASS"
    assert isinstance(service.configs.config, RoiConfig)
