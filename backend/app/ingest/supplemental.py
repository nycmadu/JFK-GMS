"""Optional HTTP sources that carry real gate assignments, which SWIM mostly does not."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx

from ..config import Settings
from ..domain import FlightUpdate, norm_airport, parse_time, utcnow
from ..reference import Reference
from .solace_client import FeedStatus

log = logging.getLogger(__name__)

# Our field -> path in the provider's item. Override with SUPPLEMENTAL_MAPPING_FILE.
DEFAULT_MAPPING: dict[str, Any] = {
    "items": "flights",
    "fields": {k: k for k in (
        "id", "callsign", "origin", "destination", "registration", "aircraft_type", "gate", "terminal", "runway",
        "sched_gate", "est_gate", "act_gate", "est_runway", "act_runway", "cancelled", "updated_at")},
}


def dig(obj: Any, path: str) -> Any:
    for part in path.split(".") if path else []:
        if isinstance(obj, dict):
            obj = obj.get(part)
        elif isinstance(obj, list) and part.isdigit() and int(part) < len(obj):
            obj = obj[int(part)]
        else:
            return None
    return obj


def record_to_update(r: dict[str, Any], source: str, airport: str, ref: Reference) -> FlightUpdate | None:
    """One normalised record. Shared by the poller and the push endpoint."""
    if not r.get("callsign"):
        return None
    o, d = norm_airport(r.get("origin")), norm_airport(r.get("destination"))
    if (o == airport) == (d == airport):
        return None
    s = lambda k: str(r[k]).strip() or None if r.get(k) not in (None, "") else None  # noqa: E731
    return FlightUpdate(
        source=source, callsign=ref.icao_callsign(str(r["callsign"])), direction="D" if o == airport else "A",
        at=min(parse_time(r.get("updated_at")) or utcnow(), utcnow()), ext_id=s("id"), origin=o, destination=d,
        registration=(s("registration") or "").replace("-", "").upper() or None, aircraft_type=s("aircraft_type"),
        gate=s("gate"), terminal=s("terminal"), runway=s("runway"),
        cancelled=r.get("cancelled") if isinstance(r.get("cancelled"), bool) else None,
        **{k: parse_time(r.get(k)) for k in ("sched_gate", "est_gate", "act_gate", "est_runway", "act_runway")},
    )


def parse_generic(payload: Any, mapping: dict, source: str, airport: str, ref: Reference) -> list[FlightUpdate]:
    items = dig(payload, mapping.get("items", "")) or []
    if not isinstance(items, list):
        raise ValueError("supplemental mapping 'items' does not point at a list")
    recs = ({k: dig(i, p) for k, p in mapping["fields"].items()} for i in items)
    return [u for r in recs if (u := record_to_update(r, source, airport, ref))]


def parse_aeroapi(payload: dict, airport: str, ref: Reference) -> list[FlightUpdate]:
    """FlightAware AeroAPI v4 GET /airports/{id}/flights."""
    out = []
    for group in ("arrivals", "scheduled_arrivals", "departures", "scheduled_departures"):
        end, side = ("destination", "in") if "arr" in group else ("origin", "out")
        air = "on" if side == "in" else "off"
        for f in payload.get(group) or []:
            u = record_to_update({
                "id": f.get("fa_flight_id"), "callsign": f.get("ident_icao") or f.get("ident"),
                "origin": dig(f, "origin.code_icao"), "destination": dig(f, "destination.code_icao"),
                "registration": f.get("registration"), "aircraft_type": f.get("aircraft_type"),
                "gate": f.get(f"gate_{end}"), "terminal": f.get(f"terminal_{end}"),
                "runway": f.get(f"actual_runway_{air}"), "cancelled": f.get("cancelled"),
                "sched_gate": f.get(f"scheduled_{side}"), "est_gate": f.get(f"estimated_{side}"),
                "act_gate": f.get(f"actual_{side}"), "est_runway": f.get(f"estimated_{air}"),
                "act_runway": f.get(f"actual_{air}"),
            }, "AEROAPI", airport, ref)
            if u:
                if u.direction == "A":
                    u.origin_off = parse_time(f.get("actual_off"))
                out.append(u)
    return out


class Poller:
    def __init__(self, settings: Settings, ref: Reference, sink: Callable[[list[FlightUpdate]], None]):
        self.s, self.ref, self.sink = settings, ref, sink
        self.aero = FeedStatus("AEROAPI", "supplemental")
        self.generic = FeedStatus(settings.supplemental_name.upper(), "supplemental")
        self.mapping = (json.loads(Path(settings.supplemental_mapping_file).read_text())
                        if settings.supplemental_mapping_file else DEFAULT_MAPPING)

    def start(self) -> list[asyncio.Task]:
        tasks = []
        if self.s.aeroapi_key:
            tasks.append(asyncio.create_task(self._loop(self.aero, self.s.aeroapi_poll_seconds, self._aeroapi)))
        if self.s.supplemental_url:
            tasks.append(asyncio.create_task(self._loop(self.generic, self.s.supplemental_poll_seconds, self._generic)))
        return tasks

    async def _loop(self, st: FeedStatus, every: int, fetch) -> None:
        st.state = "connecting"
        async with httpx.AsyncClient(timeout=30) as client:
            while True:
                try:
                    updates = await fetch(client)
                    st.state, st.detail, st.last_message = "connected", None, utcnow()
                    st.messages += 1
                    st.updates += len(updates)
                    self.sink(updates)
                except Exception as e:
                    st.errors += 1
                    code = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else ""
                    st.state, st.detail = "error", f"{type(e).__name__} {code}".strip()
                    log.warning("%s: %s", st.name, st.detail)     # the URL may hold a key; do not log it
                await asyncio.sleep(every)

    async def _aeroapi(self, client: httpx.AsyncClient) -> list[FlightUpdate]:
        now = utcnow()
        r = await client.get(
            f"https://aeroapi.flightaware.com/aeroapi/airports/{self.s.airport}/flights",
            headers={"x-apikey": self.s.aeroapi_key.get_secret_value()},
            params={"start": f"{now - timedelta(hours=2):%Y-%m-%dT%H:%M:%SZ}",
                    "end": f"{now + timedelta(hours=8):%Y-%m-%dT%H:%M:%SZ}", "max_pages": 4},
        )
        r.raise_for_status()
        return parse_aeroapi(r.json(), self.s.airport, self.ref)

    async def _generic(self, client: httpx.AsyncClient) -> list[FlightUpdate]:
        v = self.s.supplemental_auth_value
        r = await client.get(self.s.supplemental_url,
                             headers={self.s.supplemental_auth_header: v.get_secret_value()} if v else {})
        r.raise_for_status()
        return parse_generic(r.json(), self.mapping, self.generic.name, self.s.airport, self.ref)
