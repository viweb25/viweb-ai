import asyncio
from uuid import uuid4

import pytest
from pydantic import ValidationError
from vi_api.app.panels import PanelService
from vi_api.domain.errors import InvalidInput, NotFound, PayloadTooLarge, PermissionDenied
from vi_api.domain.identity.models import Membership
from vi_api.infrastructure.storage.panel_photos import PanelPhotos
from vi_api.interfaces.http.controllers.panels import Panel


def test_zone_validation():
    data = dict(name="Cabinet", model="C1", revision="V1", version=0, overview="a" * 64)
    zone = dict(id=uuid4(), name=" A1 ", x=0, y=0, w=0.5, h=1)
    assert Panel(**data, zones=[zone]).zones[0].name == "A1"
    for invalid in [
        [dict(zone, x=.6)], [dict(zone, w=0)], [dict(zone, name="  ")],
        [zone, dict(zone, id=uuid4(), name="a1")], [zone, dict(zone, name="B1")],
    ]:
        with pytest.raises(ValidationError):
            Panel(**data, zones=invalid)


def test_panel_photos_and_permissions(tmp_path):
    class Repo:
        async def load(self, org, panel):
            return self.document

        async def save(self, org, panel, version, document):
            self.document = document
            return version + 1

    async def check():
        editor = Membership(uuid4(), "Engineering", "admin")
        viewer = Membership(editor.org_id, "Engineering", "viewer")
        other = Membership(uuid4(), "Other", "owner")
        panel = uuid4()
        service = PanelService(Repo(), PanelPhotos(str(tmp_path)), 5)
        image = b"12345"
        with pytest.raises(PermissionDenied):
            await service.upload(viewer, panel, image)
        digest = await service.upload(editor, panel, image)
        assert await service.upload(editor, panel, image) == digest
        with pytest.raises(PayloadTooLarge):
            await service.upload(editor, panel, b"123")
        document = {"overview": digest, "zones": []}
        with pytest.raises(PermissionDenied):
            await service.save(viewer, panel, 0, document)
        with pytest.raises(InvalidInput):
            await service.save(other, panel, 0, document)
        with pytest.raises(InvalidInput):
            await service.save(editor, uuid4(), 0, document)
        assert await service.save(editor, panel, 0, document) == 1
        assert (await service.photo(viewer, panel, digest)).read_bytes() == image
        with pytest.raises(NotFound):
            await service.photo(viewer, panel, "a" * 64)

    asyncio.run(check())


def test_components_are_validated_and_existing_maps_still_open():
    data = dict(name="Cabinet", model="C1", revision="V1", version=1, overview="a" * 64)
    zone = dict(id=uuid4(), name="A1", x=0, y=0, w=0.5, h=1)
    assert Panel(**data, zones=[zone]).zones[0].components == []
    part = dict(id=uuid4(), name="Bolt", x=.1, y=.1, w=.2, h=.2)
    parts = [part, dict(part, id=uuid4(), x=.4, required=False, quantity=2)]
    loaded = Panel(**data, zones=[dict(zone, components=parts)])
    assert loaded.zones[0].components[0].quantity == 1
    assert not loaded.zones[0].components[1].required
    for invalid in [
        [part, part], [dict(part, x=.98)], [dict(part, name=" ")],
        [dict(part, quantity=0)], [dict(part, quantity=1.5)], [dict(part, suggestion=True)],
    ]:
        with pytest.raises(ValidationError):
            Panel(**data, zones=[dict(zone, components=invalid)])


def test_decision_requires_complete_positive_evidence():
    from vi_api.app.panels import verdict

    assert verdict([]) == "REVIEW"
    assert verdict(["PASS", None]) == "REVIEW"
    assert verdict(["PASS", "REVIEW"]) == "REVIEW"
    assert verdict(["FAIL", None]) == "FAIL"
    assert verdict(["PASS", "PASS"]) == "PASS"


def test_detection_requires_unique_matching_boxes_and_reference_agreement():
    from vi_api.app.zone_detection import combine_checks

    relay = dict(id="a", name="Relay", required=True, x=.1, y=.1, w=.2, h=.2)
    box = dict(label="Relay", x1=.1, y1=.1, x2=.3, y2=.3, confidence=.9)
    check = dict(id="a", status="PASS", reason="Reference matches.")

    def assess(detections, status="PASS"):
        return combine_checks([relay], [dict(check, status=status)], detections)[0]

    assert assess([box])["status"] == "PASS"
    assert assess([box])["detection"] == 0
    assert assess([box], "FAIL")["status"] == "FAIL"
    assert assess([box], "REVIEW")["status"] == "REVIEW"
    assert assess([], "FAIL")["status"] == "FAIL"
    assert assess([])["status"] == "REVIEW"
    assert assess([dict(box, label="Switch")])["status"] == "REVIEW"
    assert assess([box, box])["status"] == "REVIEW"
    moved = dict(box, x1=.5, x2=.7)
    assert assess([moved])["status"] == "REVIEW"
    assert assess([box, moved])["status"] == "REVIEW"
    checks = [check, dict(check, id="b")]
    repeat = combine_checks([relay, dict(relay, id="b")], checks, [box])
    assert [item["status"] for item in repeat] == ["REVIEW", "REVIEW"]
    separate = combine_checks([relay, dict(relay, id="b", x=.5)], checks, [box, moved])
    assert [item["detection"] for item in separate] == [0, 1]


def test_zone_model_validation():
    from unittest.mock import AsyncMock

    from vi_api.app.training.job_service import TrainingJobService

    async def check():
        member = Membership(uuid4(), "Engineering", "admin")
        dataset, job = uuid4(), uuid4()
        repo, files = AsyncMock(), AsyncMock()
        jobs = TrainingJobService(repo, files, None)
        service = PanelService(None, None, 10, jobs=jobs)
        link = dict(dataset=str(dataset), job=str(job), confidence=.5)
        part = dict(name="Relay", required=True, quantity=1)
        document = dict(zones=[dict(name="A1", training=link, components=[part])])
        repo.completed_snapshot.return_value = None
        with pytest.raises(NotFound):
            await service.validate_training(member, document)
        repo.completed_snapshot.assert_awaited_once_with(member.org_id, dataset, job)
        repo.completed_snapshot.return_value = {"classes": ["Relay"]}
        files.checkpoint.return_value = None
        with pytest.raises(NotFound):
            await service.validate_training(member, document)
        files.checkpoint.return_value = "best.pt"
        await service.validate_training(member, document)
        part["quantity"] = 2
        with pytest.raises(InvalidInput):
            await service.validate_training(member, document)
        part["quantity"] = 1
        repo.completed_snapshot.return_value = {"classes": ["Switch"]}
        with pytest.raises(InvalidInput):
            await service.validate_training(member, document)
        repo.completed_snapshot.return_value = {
            "classes": ["Relay"], "options": {"one_shot": {"samples": 300}},
        }
        with pytest.raises(InvalidInput):
            await service.validate_training(member, document)

    asyncio.run(check())


def test_detector_failure_does_not_store_reference_only_pass():
    from unittest.mock import AsyncMock

    from vi_api.domain.errors import Unavailable

    async def check():
        member = Membership(uuid4(), "Engineering", "admin")
        dataset, job, panel, scan = uuid4(), uuid4(), uuid4(), uuid4()
        repo, inference, jobs = AsyncMock(), AsyncMock(), AsyncMock()
        part = dict(id="a", name="Relay", required=True, quantity=1)
        link = dict(dataset=str(dataset), job=str(job), confidence=.65)
        zone = dict(id="one", components=[part], training=link)
        repo.scan.return_value = dict(decision=None, template={"zones": [zone]}, results={})
        inference.scan_panel.return_value = dict(
            zone="one", image="YWxpZ25lZA==", inliers=50,
            checks=[dict(id="a", status="PASS", reason="Matches.")],
        )
        jobs.preview.side_effect = Unavailable("Detector offline")
        service = PanelService(repo, None, 10, inference, jobs)
        with pytest.raises(Unavailable):
            await service.frame(member, panel, scan, b"raw", None)
        jobs.preview.assert_awaited_once_with(
            member, dataset, job, b"aligned", .65, check=False, reference=None
        )
        repo.update_scan.assert_not_awaited()

    asyncio.run(check())


def test_panel_activation_is_versioned_and_engineers_control_setup():
    from unittest.mock import AsyncMock

    from vi_api.domain.errors import Conflict

    async def check():
        org, panel = uuid4(), uuid4()
        engineer = Membership(org, "Test", "admin")
        operator = Membership(org, "Test", "operator")
        repo = AsyncMock()
        service = PanelService(repo, None, 10)
        template = dict(version=3, tested=False, zones=[{"id": "one"}])
        repo.load.return_value = template
        with pytest.raises(PermissionDenied):
            await service.save(operator, panel, 3, {})
        with pytest.raises(PermissionDenied):
            await service.activate(operator, panel, 3)
        with pytest.raises(PermissionDenied):
            await service.start(operator, panel, "U7")
        with pytest.raises(InvalidInput):
            await service.activate(engineer, panel, 3)
        template["tested"] = True
        with pytest.raises(Conflict):
            await service.activate(engineer, panel, 2)
        repo.save.assert_not_awaited()
        await service.activate(engineer, panel, 3)
        document = dict(zones=template["zones"], active=True)
        repo.save.assert_awaited_once_with(org, panel, 3, document)
        template["active"] = True
        await service.start(operator, panel, "U7")
        repo.start_scan.assert_awaited_once_with(org, panel, "U7", template)

    asyncio.run(check())
