"""Core data types shared by ingestion, fusion and planning."""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from datetime import UTC, datetime
from typing import Any, Literal

Direction = Literal["A", "D"]

DEMO_SOURCE = "DEMO"

TIME_FIELDS = (
    "sched_gate",    # scheduled gate in (arrival) / out (departure) at JFK
    "est_gate",
    "act_gate",
    "est_runway",    # landing (arrival) / takeoff (departure) at JFK
    "act_runway",
    "origin_off",    # actual takeoff at the other end, arrivals only
)
TEXT_FIELDS = ("origin", "destination", "registration", "aircraft_type", "runway")


def utcnow() -> datetime:
    return datetime.now(UTC)


def parse_time(value: Any) -> datetime | None:
    """ISO-8601 to aware UTC. SWIM omits the zone in places; it is always UTC."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip())
        except ValueError:
            return None
    else:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def norm_airport(code: str | None) -> str | None:
    """FAA LIDs (JFK) and ICAO codes (KJFK) both appear on the feeds; use ICAO."""
    code = (code or "").strip().upper()
    if not code:
        return None
    return "K" + code if len(code) == 3 and code.isalpha() else code


@dataclass(slots=True)
class FlightUpdate:
    """A partial statement about one JFK flight leg from one source. None = not stated."""

    source: str
    callsign: str
    direction: Direction
    at: datetime                      # when the source said it
    ext_id: str | None = None         # the source's own stable flight key
    origin: str | None = None
    destination: str | None = None
    registration: str | None = None
    aircraft_type: str | None = None
    runway: str | None = None
    sched_gate: datetime | None = None
    est_gate: datetime | None = None
    act_gate: datetime | None = None
    est_runway: datetime | None = None
    act_runway: datetime | None = None
    origin_off: datetime | None = None
    gate: str | None = None           # as reported, e.g. "B32"
    terminal: str | None = None
    cancelled: bool | None = None
    completed: bool | None = None     # source says the flight has landed


@dataclass(slots=True)
class SurfaceUpdate:
    """An ASDE-X position. Attached to a known flight, never creates one."""

    callsign: str
    at: datetime
    lat: float
    lon: float
    speed: float | None = None


@dataclass(slots=True)
class Flight:
    id: str
    callsign: str
    direction: Direction
    first_seen: datetime
    last_seen: datetime
    origin: str | None = None
    destination: str | None = None
    registration: str | None = None
    aircraft_type: str | None = None
    runway: str | None = None
    sched_gate: datetime | None = None
    est_gate: datetime | None = None
    act_gate: datetime | None = None
    est_runway: datetime | None = None
    act_runway: datetime | None = None
    origin_off: datetime | None = None
    cancelled: bool = False
    completed: bool = False
    # field -> [source, ISO time it was stated]
    meta: dict[str, list[str]] = field(default_factory=dict)
    # source -> {"gate", "terminal", "at"}; the highest-priority source wins
    gate_reports: dict[str, dict[str, str | None]] = field(default_factory=dict)
    ext_ids: list[str] = field(default_factory=list)
    surface: dict[str, Any] | None = None

    @property
    def airline(self) -> str | None:
        c = self.callsign
        return c[:3] if len(c) > 3 and c[:3].isalpha() and c[3].isdigit() else None

    @property
    def is_simulated(self) -> bool:
        return any(m[0] == DEMO_SOURCE for m in self.meta.values()) or DEMO_SOURCE in self.gate_reports

    def ref_time(self) -> datetime | None:
        """Best single time for matching and windowing."""
        return (self.act_gate or self.est_gate or self.sched_gate or self.act_runway or self.est_runway
                or self.origin_off)

    def to_json(self) -> dict[str, Any]:
        out = {}
        for f in fields(self):
            v = getattr(self, f.name)
            out[f.name] = v.isoformat() if isinstance(v, datetime) else v
        return out

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> Flight:
        known = {f.name for f in fields(cls)}
        d = {k: v for k, v in d.items() if k in known}
        for k in (*TIME_FIELDS, "first_seen", "last_seen"):
            d[k] = parse_time(d.get(k))
        return cls(**d)
