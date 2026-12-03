import asyncio
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from vi_api.app.training.defect_check_service import DefectCheckService
from vi_api.bootstrap import app
from vi_api.container import get_defect_check_service
from vi_api.domain.errors import InvalidInput, NotFound, PermissionDenied
from vi_api.domain.identity.models import CurrentUser, Membership
from vi_api.domain.training.models import PhotoFile
from vi_api.interfaces.http.dependencies.identity import get_current_user

ORG = uuid4()
DATASET = uuid4()
PHOTO = PhotoFile(uuid4(), "a" * 64, "image/png")
OPERATOR = Membership(ORG, "Factory", "operator")
VIEWER = Membership(ORG, "Factory", "viewer")
ORIGIN = "http://127.0.0.1:3000"
AREA = {"x1": 0.1, "y1": 0.1, "x2": 0.6, "y2": 0.7, "name": "Cover"}


class FakeDatasets:
    async def find_photo(self, org_id, dataset_id, photo_id):
        return PHOTO if (dataset_id, photo_id) == (DATASET, PHOTO.id) else None

    async def open(self, org_id, dataset_id):
        return object() if dataset_id == DATASET else None


class FakeFiles:
    def __init__(self, path):
        self.path = path

    async def photo_path(self, org_id, dataset_id, photo):
        return self.path


class FakeEngine:
    def __init__(self):
        self.calls = []

    async def teach_defect_check(self, org_id, model_id, image, media_type, areas):
        self.calls.append(("teach", model_id, image, media_type, areas))
        return b'{"status": "ready"}'

    async def defect_check_info(self, org_id, model_id):
        return None

    async def inspect_defects(self, org_id, model_id, image, sensitivity):
        self.calls.append(("inspect", model_id, sensitivity))
        return b'{"decision": "FAIL"}'


@pytest.fixture
def service(tmp_path):
    photo = tmp_path / "good.png"
    photo.write_bytes(b"png-bytes")
    return DefectCheckService(FakeDatasets(), FakeFiles(photo), FakeEngine())


def test_teach_sends_the_stored_good_photo(service):
    assert asyncio.run(service.teach(OPERATOR, DATASET, PHOTO.id, [AREA])) == b'{"status": "ready"}'
    assert service.engine.calls == [("teach", DATASET, b"png-bytes", "image/png", [AREA])]


def test_teach_rules(service):
    with pytest.raises(PermissionDenied):
        asyncio.run(service.teach(VIEWER, DATASET, PHOTO.id, [AREA]))
    with pytest.raises(InvalidInput, match="1 to 8"):
        asyncio.run(service.teach(OPERATOR, DATASET, PHOTO.id, [AREA] * 9))
    with pytest.raises(NotFound, match="Photo not found"):
        asyncio.run(service.teach(OPERATOR, DATASET, uuid4(), [AREA]))
    service.files.path = None
    with pytest.raises(NotFound, match="Photo file unavailable"):
        asyncio.run(service.teach(OPERATOR, DATASET, PHOTO.id, [AREA]))


def test_inspect_and_info_require_the_dataset(service):
    assert asyncio.run(service.inspect(VIEWER, DATASET, b"jpeg", 0.7)) == b'{"decision": "FAIL"}'
    assert asyncio.run(service.info(VIEWER, DATASET)) is None
    with pytest.raises(NotFound, match="Dataset not found"):
        asyncio.run(service.inspect(OPERATOR, uuid4(), b"jpeg", 0.5))


@pytest.fixture
def client(monkeypatch, service):
    user = CurrentUser(uuid4(), "Operator", None, [OPERATOR])
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: user)
    monkeypatch.setitem(app.dependency_overrides, get_defect_check_service, lambda: service)
    with TestClient(app, base_url=ORIGIN) as test_client:
        yield test_client


def test_http_teach_info_and_inspect(client, service):
    url = f"/api/v1/organisations/{ORG}/training-datasets/{DATASET}/defect-check"
    headers = {"Origin": ORIGIN}
    taught = client.put(url, headers=headers, json={"photo_id": str(PHOTO.id), "areas": [AREA]})
    assert taught.status_code == 200 and taught.json() == {"status": "ready"}
    assert client.get(url).json() is None

    jpeg = b"\xff\xd8\xff" + b"0" * 10 + b"\xff\xd9"
    inspected = client.post(
        f"{url}/inspect?sensitivity=0.8", headers={**headers, "Content-Type": "image/jpeg"},
        content=jpeg,
    )
    assert inspected.status_code == 200 and inspected.json() == {"decision": "FAIL"}
    assert service.engine.calls[-1] == ("inspect", DATASET, 0.8)

    tiny = {**AREA, "x2": 0.105}
    rejected = client.put(url, headers=headers, json={"photo_id": str(PHOTO.id), "areas": [tiny]})
    assert rejected.status_code == 422
    empty = {"photo_id": str(PHOTO.id), "areas": []}
    assert client.put(url, headers=headers, json=empty).status_code == 422
    assert json.loads(client.post(f"{url}/inspect", headers=headers, content=b"x").content)["error"]


class FakeSuggester:
    async def suggest_parts(self, image, media_type, names=None):
        return json.dumps({"parts": [], "groups": 0, "sent": media_type, "names": names}).encode()


def test_part_suggestions_use_the_stored_photo(tmp_path, monkeypatch):
    from vi_api.app.training.part_suggestion_service import PartSuggestionService
    from vi_api.container import get_part_suggestion_service

    photo = tmp_path / "panel.png"
    photo.write_bytes(b"png")
    service = PartSuggestionService(FakeDatasets(), FakeFiles(photo), FakeSuggester())
    sent = json.loads(asyncio.run(service.suggest(OPERATOR, DATASET, PHOTO.id)))["sent"]
    assert sent == "image/png"
    with pytest.raises(NotFound):
        asyncio.run(service.suggest(OPERATOR, DATASET, uuid4()))
    with pytest.raises(PermissionDenied):
        asyncio.run(service.suggest(VIEWER, DATASET, PHOTO.id))

    user = CurrentUser(uuid4(), "Operator", None, [OPERATOR])
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: user)
    monkeypatch.setitem(app.dependency_overrides, get_part_suggestion_service, lambda: service)
    with TestClient(app, base_url=ORIGIN) as client:
        url = (f"/api/v1/organisations/{ORG}/training-datasets/{DATASET}/photos/{PHOTO.id}"
               "/part-suggestions")
        response = client.post(url, headers={"Origin": ORIGIN})
        assert response.status_code == 200 and response.json()["groups"] == 0
        assert response.json()["names"] is None
        named = client.post(url, headers={"Origin": ORIGIN},
                            params={"names": [" Circuit   breaker ", "Bolt", " "]})
        assert named.json()["names"] == ["Circuit breaker", "Bolt"]
        too_many = client.post(url, headers={"Origin": ORIGIN}, params={"names": ["x"] * 21})
        assert too_many.status_code == 422
        too_long = client.post(url, headers={"Origin": ORIGIN}, params={"names": ["x" * 81]})
        assert too_long.status_code == 422
        assert client.post(url, headers={"Origin": "https://evil.example"}).status_code == 403
