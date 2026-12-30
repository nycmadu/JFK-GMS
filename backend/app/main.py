from __future__ import annotations

import asyncio
import logging
import secrets
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from pydantic import AwareDatetime, BaseModel, Field, model_validator

from .config import get_settings
from .db import Database
from .domain import utcnow
from .ingest.supplemental import record_to_update
from .service import GateService

settings = get_settings()
logging.basicConfig(level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
origins = [o.strip() for o in settings.allowed_origins.split(",") if o.strip()]


@asynccontextmanager
async def lifespan(app: FastAPI):
    db = Database(settings.database_url, settings.app_mode == "demo")
    app.state.svc = GateService(settings, db)
    await app.state.svc.start()
    yield
    await app.state.svc.stop()
    await db.close()


app = FastAPI(title="JFK Gate Management System", version="1.0.0", lifespan=lifespan,
              docs_url="/api/docs", openapi_url="/api/openapi.json", redoc_url=None)
app.add_middleware(GZipMiddleware, minimum_size=2000)
if origins:
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["GET"], allow_headers=["*"])


def service(request: Request) -> GateService:
    return request.app.state.svc


Svc = Annotated[GateService, Depends(service)]


def require_key(x_api_key: Annotated[str, Header()] = "") -> None:
    key = settings.ingest_api_key
    if key is None:
        raise HTTPException(503, "Write endpoints are off. Set INGEST_API_KEY to enable them.")
    if not secrets.compare_digest(x_api_key.encode(), key.get_secret_value().encode()):
        raise HTTPException(401, "Invalid X-API-Key")


@app.get("/api/health")
async def health(svc: Svc):
    """Process and database only. A SWIM outage is reported in /api/feeds, not as an unhealthy container."""
    try:
        await asyncio.wait_for(svc.db.ping(), 3)
    except Exception as e:
        raise HTTPException(503, "database unavailable") from e
    return {"status": "ok", "mode": settings.app_mode}


@app.get("/api/snapshot")
async def snapshot(svc: Svc):
    return svc.snapshot()


@app.get("/api/feeds")
async def feeds(svc: Svc):
    return svc.status()


@app.get("/api/flights")
async def flights(svc: Svc, direction: str | None = None, airline: str | None = None,
                  terminal: str | None = None, q: str | None = None):
    ql = (q or "").upper().replace(" ", "")
    return [f for f in svc.state["flights"].values()
            if (not direction or f["direction"] == direction.upper()) and (not airline or f["airline"] == airline.upper())
            and (not terminal or f["terminal"] == terminal.upper())
            and (not ql or any(ql in (f[k] or "").replace(" ", "") for k in ("callsign", "flightNo", "registration")))]


@app.get("/api/flights/{flight_id}")
async def flight(flight_id: str, svc: Svc):
    if not (f := svc.state["flights"].get(flight_id)):
        raise HTTPException(404, "Unknown flight")
    return {**f, "stay": svc.state["stays"].get(f["stayId"])}


@app.get("/api/{name}")
async def collection(name: str, svc: Svc):
    if name not in ("gates", "stays", "conflicts", "closures"):
        raise HTTPException(404)
    return list(svc.state[name].values())


class PushFlights(BaseModel):
    flights: list[dict[str, Any]] = Field(max_length=2000)


@app.post("/api/ingest/flights", dependencies=[Depends(require_key)])
async def ingest(body: PushFlights, svc: Svc):
    """Push real flight and gate data. Field names are listed in docs/DATA_SOURCES.md."""
    if svc.simulated:
        raise HTTPException(409, "Demo mode does not accept real data")
    updates = [record_to_update(r, "PUSH", settings.airport, svc.ref) for r in body.flights]
    good = [u for u in updates if u]
    svc.ingest(good)
    return {"accepted": len(good), "rejected": len(updates) - len(good)}


class NewClosure(BaseModel):
    gate: str
    start: AwareDatetime
    end: AwareDatetime
    reason: str = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def _order(self):
        if self.end <= self.start or self.end < utcnow():
            raise ValueError("end must be after start and in the future")
        return self


@app.post("/api/closures", status_code=201, dependencies=[Depends(require_key)])
async def add_closure(body: NewClosure, svc: Svc):
    if body.gate not in svc.ref.gates:
        raise HTTPException(422, f"Unknown gate id {body.gate}")
    c = await svc.db.add_closure(body.gate, body.start, body.end, body.reason)
    svc.closures.append(c)
    svc.changed = True
    return {"id": c.id}


@app.delete("/api/closures/{closure_id}", status_code=204, dependencies=[Depends(require_key)])
async def delete_closure(closure_id: int, svc: Svc):
    if not await svc.db.delete_closure(closure_id):
        raise HTTPException(404)
    svc.closures = [c for c in svc.closures if c.id != closure_id]
    svc.changed = True


@app.websocket("/api/ws")
async def ws(sock: WebSocket):
    # Browsers do not apply CORS to WebSockets, so check the origin here.
    origin, host = sock.headers.get("origin"), sock.headers.get("host")
    if origin and origin not in origins and origin.split("://", 1)[-1] != host:
        await sock.close(1008)
        return
    await sock.accept()
    svc: GateService = sock.app.state.svc
    queue: asyncio.Queue = asyncio.Queue(maxsize=30)
    queue.put_nowait(svc.snapshot())
    svc.clients.add(queue)

    async def pump():
        while (msg := await queue.get()) is not None:
            await sock.send_json(msg)
        await sock.close(1013)

    async def drain():
        while True:
            await sock.receive_text()

    tasks = [asyncio.create_task(pump()), asyncio.create_task(drain())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except WebSocketDisconnect:
        pass
    finally:
        svc.clients.discard(queue)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
