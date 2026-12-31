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
