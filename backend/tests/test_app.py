"""The assembled app against a real PostgreSQL. Set TEST_DATABASE_URL to run."""

import os
from datetime import timedelta

import pytest

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")


@pytest.fixture
def client(request, monkeypatch):
    from alembic import command
    from alembic.config import Config
    from fastapi.testclient import TestClient

    import app.main as main
    from app.config import Settings, get_settings

    monkeypatch.setenv("DATABASE_URL", URL)
    get_settings.cache_clear()
    cfg = Config("alembic.ini")
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    monkeypatch.setattr(main, "settings", Settings(app_mode=request.param, database_url=URL, ingest_api_key="k" * 20,
                                                   _env_file=None))
    with TestClient(main.app) as c:
        yield c


KEY = {"X-API-Key": "k" * 20}


def when(minutes):
    from app.domain import iso, utcnow
    return iso(utcnow() + timedelta(minutes=minutes))


@pytest.mark.parametrize("client", ["live"], indirect=True)
def test_live_mode_starts_empty_and_stays_real(client):
    s = client.get("/api/snapshot").json()
    assert s["mode"] == "live" and s["flights"] == [] and s["stays"] == []
    assert {f["name"]: f["state"] for f in s["feeds"]} == {
        k: "disabled" for k in ("STDDS", "TFMS", "TFDM", "SFDPS", "AEROAPI")}
    rec = {"callsign": "B6123", "origin": "KMCO", "destination": "JFK", "est_gate": when(30), "gate": "512"}
    assert client.post("/api/ingest/flights", json={"flights": [rec]}).status_code == 401
    r = client.post("/api/ingest/flights", json={"flights": [rec, {"callsign": "X"}]}, headers=KEY)
    assert r.json() == {"accepted": 1, "rejected": 1}
    client.app.state.svc.replan()
    (f,) = client.get("/api/flights", params={"q": "b6 123"}).json()
    assert (f["callsign"], f["gate"], f["gateStatus"], f["gateSource"], f["simulated"]) == (
        "JBU123", "512", "confirmed", "PUSH", False)


@pytest.mark.parametrize("client", ["demo"], indirect=True)
def test_demo_mode_is_marked_everywhere(client):
    client.app.state.svc.replan()
    with client.websocket_connect("/api/ws") as ws:
        s = ws.receive_json()
    assert s["type"] == "snapshot" and s["mode"] == "demo" and [f["kind"] for f in s["feeds"]] == ["demo"]
    assert len(s["flights"]) > 300 and all(f["simulated"] for f in s["flights"])
    assert {f["gateStatus"] for f in s["flights"]} >= {"confirmed", "predicted"}
    r = client.post("/api/ingest/flights", json={"flights": []}, headers=KEY)
    assert r.status_code == 409


@pytest.mark.parametrize("client", ["demo"], indirect=True)
def test_state_and_gate_history_survive_a_restart(client):
    import anyio

    from app.service import GateService
    svc = client.app.state.svc
    client.portal.call(svc._persist)        # the first batch is thousands of rows
    assert svc.db_ok

    async def reload():
        again = GateService(svc.s, svc.db)
        await again.start()
        for t in again.tasks:
            t.cancel()
        await anyio.sleep(0)
        return again
    again = client.portal.call(reload)
    assert len(svc.recorded) > 1000 and svc.recorded <= again.recorded
    from app.domain import utcnow
    recent = {f.id for f in svc.store.flights.values() if f.ref_time() > utcnow() - timedelta(hours=35)}
    assert len(recent) > 1000 and recent <= set(again.store.flights)    # older ones are deliberately left behind


@pytest.mark.parametrize("client", ["live"], indirect=True)
def test_closures(client):
    body = {"gate": "512", "start": when(10), "end": when(60), "reason": "works"}
    assert client.post("/api/closures", json=body).status_code == 401
    assert client.post("/api/closures", json=body | {"gate": "999"}, headers=KEY).status_code == 422
    cid = client.post("/api/closures", json=body, headers=KEY).json()["id"]
    client.app.state.svc.replan()
    assert [c["gate"] for c in client.get("/api/closures").json()] == ["512"]
    assert client.delete(f"/api/closures/{cid}", headers=KEY).status_code == 204


@pytest.mark.parametrize("client", ["live"], indirect=True)
def test_foreign_origin_websocket_is_refused(client):
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/api/ws", headers={"origin": "https://evil.test"}):
        pass
