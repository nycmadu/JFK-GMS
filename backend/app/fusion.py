"""Merges partial updates from every source into one record per flight leg."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta

from .domain import (
    DEMO_SOURCE,
    TEXT_FIELDS,
    TIME_FIELDS,
    Flight,
    FlightUpdate,
    SurfaceUpdate,
    iso,
    parse_time,
)

# Higher wins. A lower source may only take over a value the higher one stopped refreshing.
PRIORITY = {"PUSH": 95, "SUPPLEMENTAL": 90, "AEROAPI": 85, "STDDS": 80, "TFDM": 70, "TFMS": 60, "SFDPS": 50,
            DEMO_SOURCE: 10}
STALE_AFTER = timedelta(minutes=30)
MATCH_WINDOW = timedelta(hours=8)


def priority(source: str, name: str = "") -> int:
    if source == "STDDS" and name == "act_gate":
        return 40       # taxi start, a few minutes after the true off-block
    return PRIORITY.get(source, PRIORITY["SUPPLEMENTAL"])


class FlightStore:
    def __init__(self, simulated: bool = False, blocked: frozenset[str] = frozenset()):
        self.simulated = simulated
        self.blocked = blocked
        self.flights: dict[str, Flight] = {}
        self._by_leg: dict[tuple[str, str], set[str]] = defaultdict(set)
        self._by_ext: dict[str, str] = {}
        self.dirty: set[str] = set()

    def add(self, f: Flight) -> None:
        self.flights[f.id] = f
        self._by_leg[f.callsign, f.direction].add(f.id)
        for e in f.ext_ids:
            self._by_ext[e] = f.id

    def remove(self, fid: str) -> None:
        f = self.flights.pop(fid, None)
        if not f:
            return
        self._by_leg[f.callsign, f.direction].discard(fid)
        if not self._by_leg[f.callsign, f.direction]:
            del self._by_leg[f.callsign, f.direction]
        for e in f.ext_ids:
            if self._by_ext.get(e) == fid:
                del self._by_ext[e]
        self.dirty.discard(fid)

    def purge(self, now: datetime, keep: timedelta = timedelta(hours=36)) -> list[str]:
        gone = [f.id for f in self.flights.values() if max(f.ref_time() or f.last_seen, f.last_seen) < now - keep]
        for fid in gone:
            self.remove(fid)
        return gone

    def apply(self, u: FlightUpdate | SurfaceUpdate) -> Flight | None:
        if isinstance(u, SurfaceUpdate):
            return self._apply_surface(u)
        # The one gate between simulated and real data: a store holds one kind, never both.
        if (u.source == DEMO_SOURCE) != self.simulated:
            raise ValueError(f"{u.source} update refused: store is {'simulated' if self.simulated else 'live'}")
        if u.callsign in self.blocked or (u.registration and u.registration in self.blocked):
            for fid in list(self._by_leg.get((u.callsign, u.direction), ())):
                self.remove(fid)
            return None
        ext = f"{u.source}:{u.direction}:{u.ext_id}" if u.ext_id else None
        f = self._find(u, ext)
        if f is None:
            ref = self._ref(u) or u.at
            f = Flight(id=f"{u.callsign}-{u.direction}-{ref:%Y%m%d%H%M}", callsign=u.callsign, direction=u.direction,
                       first_seen=u.at, last_seen=u.at)
            self.add(f)
        if ext and ext not in f.ext_ids:
            f.ext_ids.append(ext)
            self._by_ext[ext] = f.id
        f.last_seen = max(f.last_seen, u.at)
        for name in (*TEXT_FIELDS, *TIME_FIELDS):
            self._set(f, name, getattr(u, name), u)
        for name in ("cancelled", "completed"):
            self._set(f, name, getattr(u, name), u)
        if u.gate:
            prev = f.gate_reports.get(u.source)
            if not prev or u.at >= parse_time(prev["at"]):
                f.gate_reports[u.source] = {"gate": u.gate.strip(), "terminal": u.terminal, "at": iso(u.at)}
        self.dirty.add(f.id)
        return f

    @staticmethod
    def _set(f: Flight, name: str, value, u: FlightUpdate) -> None:
        if value is None or value == "":
            return
        cur = f.meta.get(name)
        if cur:
            cur_at = parse_time(cur[1])
            if cur[0] == u.source:
                if u.at < cur_at:
                    return      # replayed or out-of-order message
            elif priority(u.source, name) < priority(cur[0], name) and u.at - cur_at < STALE_AFTER:
                return
        setattr(f, name, value)
        f.meta[name] = [u.source, iso(u.at)]

    @staticmethod
    def _ref(u: FlightUpdate) -> datetime | None:
        return u.act_gate or u.est_gate or u.sched_gate or u.act_runway or u.est_runway or u.origin_off

    def _find(self, u: FlightUpdate, ext: str | None) -> Flight | None:
        if ext and (fid := self._by_ext.get(ext)):
            f = self.flights[fid]
            if f.callsign == u.callsign:
                return f
        other = "origin" if u.direction == "A" else "destination"
        ref, best = self._ref(u) or u.at, None
        for fid in self._by_leg.get((u.callsign, u.direction), ()):
            f = self.flights[fid]
            a, b = getattr(u, other), getattr(f, other)
            # Once scheduled out/in is known at both ends it identifies the leg; a late flight keeps its record.
            if u.sched_gate and f.sched_gate:
                gap = abs(u.sched_gate - f.sched_gate)
            else:
                gap = abs((f.ref_time() or f.last_seen) - ref)
            if (a and b and a != b) or gap > MATCH_WINDOW:
                continue
            if best is None or gap < best[0]:
                best = (gap, f)
        return best[1] if best else None

    def _apply_surface(self, u: SurfaceUpdate) -> Flight | None:
        near = []
        for d in ("A", "D"):
            for fid in self._by_leg.get((u.callsign, d), ()):
                f = self.flights[fid]
                ref = f.act_runway or f.ref_time()
                if ref and abs(ref - u.at) < timedelta(hours=3):
                    near.append((abs(ref - u.at), fid))
        if not near:
            return None
        f = self.flights[min(near)[1]]
        if f.surface and u.at - parse_time(f.surface["at"]) < timedelta(seconds=5):
            return None
        f.surface = {"lat": u.lat, "lon": u.lon, "speed": u.speed, "at": iso(u.at)}
        self.dirty.add(f.id)
        return f
