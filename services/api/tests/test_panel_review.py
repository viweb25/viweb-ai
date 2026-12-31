import asyncio
import copy
import json
import os
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from vi_api.app.panel_review import final_decision, resolve
from vi_api.app.panels import PanelService
from vi_api.bootstrap import app
from vi_api.container import get_panel_service
from vi_api.domain.errors import Conflict, InvalidInput, NotFound, PermissionDenied
from vi_api.domain.identity.models import CurrentUser, Membership
from vi_api.infrastructure.repository.panels import PostgresPanels
from vi_api.interfaces.http.dependencies.identity import get_current_user, same_origin

URL = os.getenv("DATABASE_TEST_URL")
ZONE, EMPTY, PART, OTHER = (str(uuid4()) for _ in range(4))


def finished(first="REVIEW", second="PASS", empty=None, decision="REVIEW"):
    record = dict(image="a" * 64, captured="2026-01-01T00:00:00+00:00")
    checks = [dict(id=PART, status=first, reason="Differs."),
              dict(id=OTHER, status=second, reason="Matches.")]
    results = {ZONE: dict(record, status="REVIEW", checks=checks)}
    zones = [dict(id=ZONE, name="A1", components=[])]
    if empty:
        zones.append(dict(id=EMPTY, name="A2", components=[]))
        if empty == "scanned":
            results[EMPTY] = dict(record, status="REVIEW", checks=[])
    return dict(decision=decision, template={"zones": zones, "overview": "a" * 64},
                results=results, resolutions=[])


def ask(disposition="PASS", zone=ZONE, component=PART):
    return dict(zone_id=zone, component_id=component, disposition=disposition, reason="Checked it")


def test_resolution_keeps_the_automated_result():
    scan = finished()
    before = copy.deepcopy(scan)
    entry = resolve(scan, ask())
    assert scan == before
    assert entry["original_status"] == "REVIEW" and entry["final_decision"] == "PASS"
    assert entry["original_result"]["reason"] == "Differs."
    assert entry["original_result"]["image"] == "a" * 64
    assert resolve(scan, ask("FAIL"))["final_decision"] == "FAIL"


@pytest.mark.parametrize("scan, request_, error", [
    (finished(first="FAIL", decision="FAIL"), ask(), Conflict),
    (finished(), ask(component=OTHER), Conflict),
    (finished(decision=None), ask(), Conflict),
    (finished(), ask(component=str(uuid4())), NotFound),
    (finished(), ask(zone=str(uuid4())), NotFound),
    (finished(), ask(component=None), InvalidInput),
    (finished(empty="missed"), ask(zone=EMPTY, component=None), InvalidInput),
])
def test_only_recorded_reviews_can_be_resolved(scan, request_, error):
    with pytest.raises(error):
        resolve(scan, request_)


def test_a_failed_inspection_stays_failed():
    scan = finished(second="FAIL", decision="FAIL")
    assert resolve(scan, ask())["final_decision"] == "FAIL"


def test_every_review_and_area_is_needed_for_a_pass():
    assert resolve(finished(second="REVIEW"), ask())["final_decision"] == "REVIEW"
    assert resolve(finished(empty="missed"), ask())["final_decision"] == "REVIEW"
    scan = finished(empty="scanned")
    first = resolve(scan, ask())
    assert first["final_decision"] == "REVIEW"
    scan["resolutions"].append(first)
    assert resolve(scan, ask(zone=EMPTY, component=None))["final_decision"] == "PASS"
    assert final_decision(dict(scan, decision=None)) is None


def test_a_manual_pass_can_be_corrected_but_a_manual_fail_is_final():
    scan = finished()
    scan["resolutions"].append(resolve(scan, ask()))
    with pytest.raises(Conflict):
        resolve(scan, ask())
    correction = resolve(scan, ask("FAIL"))
    assert correction["final_decision"] == "FAIL"
    scan["resolutions"].append(correction)
    for disposition in ("PASS", "FAIL"):
        with pytest.raises(Conflict):
            resolve(scan, ask(disposition))


def test_http_permissions_and_required_reason():
    org, scan = uuid4(), finished()
    saved = []

    class Repo:
        async def resolve(self, org_id, panel, scan_id, decide):
            saved.append(decide(scan))
            return saved[-1]

    def user(role):
        return CurrentUser(uuid4(), "Reviewer", None, [Membership(org, "Example", role)])

    url = f"/api/v1/organisations/{org}/panels/{uuid4()}/scans/{uuid4()}/resolutions"
    try:
        app.dependency_overrides[get_panel_service] = lambda: PanelService(Repo(), None, 1)
        client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: user("admin")
        assert client.post(url, json=ask()).status_code == 403  # No trusted browser origin.
        app.dependency_overrides[same_origin] = lambda: "http://test"
        for role in ("operator", "viewer"):
            app.dependency_overrides[get_current_user] = lambda role=role: user(role)
            assert client.post(url, json=ask()).status_code == 403
        assert not saved
        for role in ("admin", "owner"):
            app.dependency_overrides[get_current_user] = lambda role=role: user(role)
            assert client.post(url, json=ask()).status_code == 201
            assert saved[-1]["reviewer_role"] == role
        for bad in ({"reason": "   "}, {"reason": None}, {"disposition": "REVIEW"},
                    {"reviewer_name": "Someone else"}):
            assert client.post(url, json={**ask(), **bad}).status_code == 422
        assert client.post(url.replace(str(org), str(uuid4())), json=ask()).status_code == 403
        assert len(saved) == 2
    finally:
        app.dependency_overrides.clear()


@pytest.mark.skipif(not URL, reason="Set DATABASE_TEST_URL to a migrated test database")
def test_resolution_history_in_postgres():
    async def check():
        engine = create_async_engine(URL)
        sessions = async_sessionmaker(engine)
        repo = PostgresPanels(sessions)
        org, other, panel, person = uuid4(), uuid4(), uuid4(), uuid4()
        run = finished()
        try:
            async with sessions.begin() as session:
                for key in (org, other):
                    await session.execute(text(
                        "INSERT INTO organisations (id, name) VALUES (:id, 'Example')"
                    ), {"id": key})
                await session.execute(text(
                    "INSERT INTO identity.users (id) VALUES (:id)"), {"id": person})
            document = {**run["template"], "name": "Cabinet", "revision": "V1"}
            version = await repo.save(org, panel, 0, document)
            scan = await repo.start_scan(org, panel, "S1", {**document, "version": version})
            await repo.update_scan(org, panel, scan, {}, run["results"], "REVIEW")

            engineer = Membership(org, "Example", "admin")
            user = CurrentUser(person, "Reviewer", None, [engineer])
            service = PanelService(repo, None, 1)
            before = await service.scan(engineer, panel, scan)
            assert before["final_decision"] == "REVIEW" and before["resolutions"] == []
            with pytest.raises(PermissionDenied):
                await service.resolve(
                    Membership(org, "Example", "operator"), user, panel, scan, ask())
            with pytest.raises(NotFound):
                await service.resolve(
                    Membership(other, "Example", "owner"), user, panel, scan, ask())

            # Two people deciding at once: one entry is recorded, the other gets a conflict.
            outcomes = await asyncio.gather(*(
                service.resolve(engineer, user, panel, scan, ask()) for _ in range(4)
            ), return_exceptions=True)
            assert sorted(type(o).__name__ for o in outcomes) == ["Conflict"] * 3 + ["dict"]

            after = await service.scan(engineer, panel, scan)
            unchanged = ("results", "decision", "template", "finished_at")
            assert {k: after[k] for k in unchanged} == {k: before[k] for k in unchanged}
            assert after["final_decision"] == "PASS"
            entry, = after["resolutions"]
            assert entry["reviewer_id"] == person and entry["created_at"]
            assert entry["original_result"]["status"] == "REVIEW"
            row, = await repo.history(org, panel)
            assert (row["decision"], row["final_decision"]) == ("REVIEW", "PASS")

            # A manual decision changes neither the setup nor its eligibility for activation.
            loaded = await repo.load(org, panel)
            assert loaded["version"] == version and not loaded["tested"]
            assert {k: loaded[k] for k in document} == json.loads(json.dumps(document))

            await service.resolve(engineer, user, panel, scan, ask("FAIL"))
            assert [r["disposition"] for r in await service.resolutions(engineer, panel, scan)] == [
                "PASS", "FAIL"]
            row, = await repo.history(org, panel)
            assert row["final_decision"] == "FAIL"
            for statement in ("UPDATE panel_scan_resolutions SET reason='changed'",
                              "DELETE FROM panel_scan_resolutions",
                              "TRUNCATE panel_scan_resolutions"):
                with pytest.raises(DBAPIError, match="append-only"):
                    async with sessions.begin() as session:
                        await session.execute(text(statement))
        finally:
            await engine.dispose()

    asyncio.run(check())
