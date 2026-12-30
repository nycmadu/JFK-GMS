"""Turns fused flights into gate stays: links turnarounds, places confirmed gates, predicts the rest,
and reports conflicts. Pure: same inputs, same plan."""

from __future__ import annotations

import re
from bisect import insort
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .domain import Flight, iso
from .fusion import priority
from .reference import Gate, Reference, is_widebody

M = lambda n: timedelta(minutes=n)  # noqa: E731
NOMINAL_STAY = {False: 60, True: 105, None: 75}     # minutes at gate when only one end is known
MAX_LINK_GAP = timedelta(hours=18)
OVERDUE = M(5)
VIEW_BACK, VIEW_AHEAD = timedelta(hours=12), timedelta(hours=24)      # what browsers are sent
MAX_INFERRED_GAP = timedelta(hours=5)


@dataclass(slots=True)
class PlanConfig:
    buffer_min: int = 15
    min_turn_min: int = 35
    taxi_out_min: int = 22
    taxi_in_min: int = 9


@dataclass(slots=True)
class Closure:
    id: int
    gate: str
    start: datetime
    end: datetime
    reason: str


@dataclass(slots=True)
class LegTimes:
    gate: datetime | None       # best gate time
    basis: str                  # actual | estimated | scheduled | derived
    status: str


@dataclass(slots=True)
class Stay:
    """One aircraft at one gate."""
    id: str
    start: datetime
    end: datetime
    airline: str | None
    arr: Flight | None = None
    dep: Flight | None = None
    link: str | None = None               # registration | gate | inferred
    gate: str | None = None
    terminal: str | None = None
    gate_status: str = "unassigned"       # confirmed | predicted | unassigned
    gate_source: str | None = None
    raw_gate: str | None = None
    score: float | None = None
    reasons: list[str] = field(default_factory=list)

    @property
    def flights(self) -> list[Flight]:
        return [f for f in (self.arr, self.dep) if f]

    @property
    def aircraft_type(self) -> str | None:
        return next((f.aircraft_type for f in self.flights if f.aircraft_type), None)


@dataclass(slots=True)
class Conflict:
    id: str
    type: str           # OVERLAP | BUFFER | CLOSURE | SIZE | TIGHT_TURN | SOURCE_MISMATCH
    severity: str       # critical | warning
    gate: str | None
    stays: list[str]
    start: datetime
    end: datetime
    message: str


@dataclass(slots=True)
class Plan:
    stays: list[Stay]
    conflicts: list[Conflict]
    times: dict[str, LegTimes]
    excluded: dict[str, str]        # flight id -> why it has no stay
    flights: list[Flight]


class GateHistory:
    """Counts of confirmed gates, the evidence behind predictions."""

    def __init__(self) -> None:
        self.by_callsign: dict[str, Counter] = defaultdict(Counter)
        self.by_airline: dict[str, Counter] = defaultdict(Counter)

    def add(self, callsign: str, gate: str, n: int = 1) -> None:
        self.by_callsign[callsign][gate] += n
        if callsign[:3].isalpha():
            self.by_airline[callsign[:3]][gate] += n


def confirmed_gate(f: Flight, ref: Reference) -> tuple[Gate, str, str] | None:
    """(gate, source, raw text) from the highest-priority source that reported a usable gate."""
    for src in sorted(f.gate_reports, key=priority, reverse=True):
        r = f.gate_reports[src]
        if g := ref.resolve_gate(r["gate"], f.airline, r.get("terminal")):
            return g, src, r["gate"] or ""
    return None


def leg_times(f: Flight, now: datetime, cfg: PlanConfig) -> LegTimes:
    arr = f.direction == "A"
    landed_or_off = f.act_runway is not None and f.act_runway <= now
    if f.act_gate and f.act_gate <= now:
        gate, basis = f.act_gate, "actual"
    elif landed_or_off:
        gate, basis = f.act_runway + (M(cfg.taxi_in_min) if arr else -M(cfg.taxi_out_min)), "derived"
    elif f.est_gate:
        gate, basis = f.est_gate, "estimated"
    elif f.est_runway:
        gate, basis = f.est_runway + (M(cfg.taxi_in_min) if arr else -M(cfg.taxi_out_min)), "derived"
    else:
        gate, basis = f.sched_gate, "scheduled"

    if f.cancelled:
        status = "CANCELLED"
    elif arr:
        # A landed flight with no gate-in report counts as in once the taxi allowance has run out.
        if f.act_gate and f.act_gate <= now or (landed_or_off or f.completed) and gate and gate <= now:
            status = "AT_GATE"
        elif landed_or_off or f.completed:
            status = "LANDED"
        else:
            status = "ENROUTE" if f.origin_off and f.origin_off <= now else "SCHEDULED"
    else:
        status = ("DEPARTED" if landed_or_off else "TAXI_OUT" if f.act_gate and f.act_gate <= now else "SCHEDULED")
    # A passed estimate with no actual means late, not gone: keep the gate held a little past now.
    if gate and basis != "actual" and status in ("SCHEDULED", "ENROUTE") and gate < now + OVERDUE:
        gate = now + OVERDUE
    return LegTimes(gate, basis, status)


def _family(t: str | None) -> str | None:
    if not t:
        return None
    return re.sub(r"[NX]$", "", t)[:3]


def link_turnarounds(arrs: list[Flight], deps: list[Flight], t: dict[str, LegTimes],
                     gates: dict[str, str], cfg: PlanConfig) -> list[tuple[Flight, Flight, str]]:
    links, used_a, used_d = [], set(), set()

    def take(a: Flight, d: Flight, how: str) -> None:
        links.append((a, d, how))
        used_a.add(a.id)
        used_d.add(d.id)

    arrs = sorted(arrs, key=lambda f: t[f.id].gate)
    deps = sorted(deps, key=lambda f: t[f.id].gate)
    # 1. Same airframe. The latest arrival before each departure.
    by_reg = defaultdict(list)
    for a in arrs:
        if a.registration:
            by_reg[a.registration].append(a)
    for d in deps:
        ok = [a for a in by_reg.get(d.registration or "", ()) if a.id not in used_a
              and -M(60) <= t[d.id].gate - t[a.id].gate <= MAX_LINK_GAP]
        if ok:
            take(ok[-1], d, "registration")

    def compatible(a: Flight, d: Flight) -> bool:
        if a.airline is None or a.airline != d.airline:
            return False
        if a.registration and d.registration and a.registration != d.registration:
            return False
        fa, fd = _family(a.aircraft_type), _family(d.aircraft_type)
        return not (fa and fd and fa != fd)

    deps_by_airline = defaultdict(list)
    for d in deps:
        deps_by_airline[d.airline].append(d)
    # 2. Consecutive at the same confirmed gate.  3. Best guess by airline, type and time.
    for how, limit in (("gate", MAX_LINK_GAP), ("inferred", MAX_INFERRED_GAP)):
        for a in arrs:
            if a.id in used_a:
                continue
            for d in deps_by_airline[a.airline]:
                gap = t[d.id].gate - t[a.id].gate
                if d.id in used_d or gap < M(cfg.min_turn_min):
                    continue
                if gap > limit:
                    break
                ga, gd = gates.get(a.id), gates.get(d.id)
                if not compatible(a, d) or (how == "gate" and (not ga or ga != gd)) or (ga and gd and ga != gd):
                    continue
                take(a, d, how)
                break
    return links


def _overlap(a0, a1, b0, b1) -> bool:
    return a0 < b1 and b0 < a1


def build_plan(flights: list[Flight], ref: Reference, closures: list[Closure], history: GateHistory,
               now: datetime, cfg: PlanConfig, previous: dict[str, str] | None = None) -> Plan:
    previous = previous or {}
    times = {f.id: leg_times(f, now, cfg) for f in flights}
    excluded: dict[str, str] = {}
    live: list[Flight] = []
    for f in flights:
        if f.cancelled:
            excluded[f.id] = "cancelled"
        elif ref.is_cargo(f.airline):
            excluded[f.id] = "cargo"
        elif f.airline is None and not f.gate_reports:
            excluded[f.id] = "not an airline flight"
        elif times[f.id].gate is None:
            excluded[f.id] = "no JFK time yet"
        else:
            live.append(f)

    conf = {f.id: c for f in live if (c := confirmed_gate(f, ref))}
    links = link_turnarounds([f for f in live if f.direction == "A"], [f for f in live if f.direction == "D"],
                             times, {k: c[0].id for k, c in conf.items()}, cfg)
    conflicts: list[Conflict] = []
    stays: list[Stay] = []
    linked = set()
    for a, d, how in links:
        ga, gd = conf.get(a.id), conf.get(d.id)
        if ga and gd and ga[0].id != gd[0].id:
            continue        # same airframe, two confirmed gates: it was towed. Show both stays.
        linked |= {a.id, d.id}
        start, end = times[a.id].gate, times[d.id].gate
        floor = start + M(cfg.min_turn_min)
        if times[d.id].status == "SCHEDULED" and end < floor:
            conflicts.append(Conflict(
                f"TIGHT_TURN:{a.id}:{d.id}", "TIGHT_TURN", "warning", None, [f"{a.id}~{d.id}"], start, floor,
                f"{a.callsign} to {d.callsign}: {max(0, int((end - start).total_seconds() // 60))} min turn, "
                f"minimum is {cfg.min_turn_min}. Departure likely to slip."))
            end = floor
        stays.append(Stay(f"{a.id}~{d.id}", start, max(end, start + M(1)), a.airline or d.airline, a, d, how))
    for f in live:
        if f.id in linked:
            continue
        g, dur = times[f.id].gate, M(NOMINAL_STAY[is_widebody(f.aircraft_type)])
        arr = f.direction == "A"
        stays.append(Stay(f.id, g if arr else g - dur, g + dur if arr else g, f.airline, f if arr else None,
                          None if arr else f))
    stays.sort(key=lambda s: (s.start, s.id))

    board: dict[str, list[tuple[datetime, datetime, str]]] = defaultdict(list)
    for c in closures:
        insort(board[c.gate], (c.start, c.end, f"closure:{c.id}"))

    # Confirmed first: nothing predicted may displace them.
    for s in stays:
        best = max((conf[f.id] for f in s.flights if f.id in conf), key=lambda c: priority(c[1]), default=None)
        if best:
            gate, s.gate_source, s.raw_gate = best
            s.gate, s.terminal, s.gate_status = gate.id, gate.terminal, "confirmed"
            insort(board[gate.id], (s.start, s.end, s.id))
    for s in stays:
        if s.gate_status != "confirmed":
            _predict(s, ref, board, history, previous, cfg)

    conflicts += _find_conflicts(stays, closures, ref, cfg, now)
    conflicts.sort(key=lambda c: (c.severity != "critical", c.start, c.id))
    return Plan(stays, conflicts, times, excluded, flights)


def _predict(s: Stay, ref: Reference, board, history: GateHistory, previous: dict[str, str], cfg: PlanConfig) -> None:
    by_cs, by_al = Counter(), history.by_airline.get(s.airline or "", Counter())
    for f in s.flights:
        by_cs.update(history.by_callsign.get(f.callsign, {}))
    n_cs, n_al = by_cs.total(), by_al.total()
    usual = ref.airline_terminals(s.airline)
    seen_terms = Counter()
    for gid, n in by_al.items():
        if (g := ref.gates.get(gid)) and g.terminal:
            seen_terms[g.terminal] += n
    # Once the feed has shown us where an airline parks, that beats the reference file.
    terms = [t for t, n in seen_terms.items() if n >= 0.1 * n_al] if seen_terms.total() >= 10 else usual
    s.terminal = terms[0] if len(terms) == 1 else None
    if not terms:
        s.reasons = [f"No terminal known for {s.airline}"]
        return
    wide, buf = is_widebody(s.aircraft_type), M(cfg.buffer_min)
    best = None
    for g in ref.gates.values():
        if g.terminal not in terms or (wide and g.max_size == "N"):
            continue
        busy = board[g.id]
        if any(_overlap(s.start - buf, s.end + buf, b0, b1) for b0, b1, _ in busy):
            continue
        p_cs = by_cs[g.id] / (n_cs + 1)
        p_al = by_al[g.id] / (n_al + 5)
        keep = any(previous.get(f.id) == g.id for f in s.flights)
        # Ties go to the gate freed most recently, which packs the board and leaves long gaps free.
        idle = min(((s.start - b1).total_seconds() / 3600 for _, b1, _ in busy if b1 <= s.start), default=12)
        rank = 3 * p_cs + p_al + (0.6 if keep else 0) - 0.01 * min(idle, 12) - (0.05 if g.placeholder else 0)
        if best is None or rank > best[0]:
            best = (rank, g, p_cs, p_al)
    if best is None:
        s.reasons = [f"No free gate in {'/'.join(terms)} for this window"]
        return
    _, g, p_cs, p_al = best
    s.gate, s.terminal, s.gate_status, s.gate_source = g.id, g.terminal, "predicted", "PREDICTOR"
    s.score = round(min(0.9, (0.1 + 0.6 * p_cs + 0.5 * p_al) / (1 if len(terms) == 1 else 1.5)), 2)
    if by_cs[g.id]:
        s.reasons.append(f"Flight used {g.label} on {by_cs[g.id]} of {n_cs} recorded uses")
    if by_al[g.id]:
        s.reasons.append(f"{s.airline} used {g.label} {by_al[g.id]} of {n_al} recorded uses")
    if not s.reasons:
        s.reasons.append(f"No history for this gate; {s.airline} uses {'/'.join(terms)}")
    s.reasons.append(f"Free for the whole window with {cfg.buffer_min} min either side")
    if g.placeholder:
        s.reasons.append("Placeholder position: real gate number not known")
    insort(board[g.id], (s.start, s.end, s.id))


def _name(s: Stay) -> str:
    return "/".join(f.callsign for f in s.flights)


def _find_conflicts(stays: list[Stay], closures: list[Closure], ref: Reference, cfg: PlanConfig,
                    now: datetime) -> list[Conflict]:
    """Only stays still to finish. Two past stays that overlapped are history, not a conflict."""
    out: list[Conflict] = []
    by_gate: dict[str, list[Stay]] = defaultdict(list)
    for s in stays:
        if s.gate and s.end > now:
            by_gate[s.gate].append(s)
    for gid, group in by_gate.items():
        label = ref.gates[gid].label
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                if b.start >= a.end + M(cfg.buffer_min):
                    break
                hit = b.start < a.end
                gap = int((b.start - a.end).total_seconds() // 60)
                out.append(Conflict(
                    f"{'OVERLAP' if hit else 'BUFFER'}:{a.id}:{b.id}", "OVERLAP" if hit else "BUFFER",
                    "critical" if hit else "warning", gid, [a.id, b.id], b.start,
                    min(a.end, b.end) if hit else a.end + M(cfg.buffer_min),
                    f"Gate {label}: {_name(b)} due " + (f"{-gap} min before {_name(a)} leaves" if hit else
                                                       f"{gap} min after {_name(a)} leaves (minimum {cfg.buffer_min})")))
            for c in closures:
                if c.gate == gid and _overlap(a.start, a.end, c.start, c.end):
                    out.append(Conflict(f"CLOSURE:{a.id}:{c.id}", "CLOSURE", "critical", gid, [a.id],
                                        max(a.start, c.start), min(a.end, c.end),
                                        f"Gate {label}: {_name(a)} assigned during closure ({c.reason})"))
            if ref.gates[gid].max_size == "N" and is_widebody(a.aircraft_type):
                out.append(Conflict(f"SIZE:{a.id}", "SIZE", "critical", gid, [a.id], a.start, a.end,
                                    f"Gate {label}: {a.aircraft_type} ({_name(a)}) exceeds the gate's size limit"))
    for s in stays:
        if s.end <= now:
            continue
        for f in s.flights:
            seen = {src: g.id for src, r in f.gate_reports.items()
                    if (g := ref.resolve_gate(r["gate"], f.airline, r.get("terminal")))}
            if len(set(seen.values())) > 1:
                said = ", ".join(f"{k} says {ref.gates[v].label}" for k, v in seen.items())
                out.append(Conflict(f"SOURCE_MISMATCH:{f.id}", "SOURCE_MISMATCH", "warning", s.gate, [s.id],
                                    s.start, s.end, f"{f.callsign}: {said}"))
    return out


def plan_to_json(plan: Plan, ref: Reference, closures: list[Closure], now: datetime) -> dict[str, dict]:
    """Plan -> {collection: {id: item}}, the shape the client syncs."""
    lo, hi = now - VIEW_BACK, now + VIEW_AHEAD
    shown = [s for s in plan.stays if s.end > lo and s.start < hi]
    stay_of = {f.id: s for s in shown for f in s.flights}
    flights = {}
    for f in plan.flights:
        t, s = plan.times[f.id], stay_of.get(f.id)
        if s is None and not (f.id in plan.excluded and lo < (t.gate or f.last_seen) < hi):
            continue
        own = confirmed_gate(f, ref)
        gate = own[0].id if own else (s.gate if s else None)
        flights[f.id] = {
            "id": f.id, "callsign": f.callsign, "direction": f.direction, "airline": f.airline,
            "airlineName": ref.airlines.get(f.airline or "", {}).get("name"),
            "flightNo": _iata_no(f, ref), "origin": ref.display_airport(f.origin),
            "destination": ref.display_airport(f.destination), "registration": f.registration,
            "type": f.aircraft_type, "runway": f.runway, "status": t.status,
            "gateTime": iso(t.gate), "gateBasis": t.basis,
            **{k: iso(getattr(f, a)) for k, a in (
                ("schedGate", "sched_gate"), ("estGate", "est_gate"), ("actGate", "act_gate"),
                ("estRunway", "est_runway"), ("actRunway", "act_runway"), ("originOff", "origin_off"))},
            "gate": gate, "terminal": ref.gates[gate].terminal if gate else (s.terminal if s else None),
            "gateStatus": "confirmed" if own else ("predicted" if gate else "unassigned"),
            "gateSource": own[1] if own else (s.gate_source if s and gate else None),
            "gateRaw": own[2] if own else None,
            "stayId": s.id if s else None, "excluded": plan.excluded.get(f.id),
            "sources": {k: v[0] for k, v in f.meta.items()}, "surface": f.surface,
            "simulated": f.is_simulated, "lastSeen": iso(f.last_seen),
        }
    stays = {s.id: {
        "id": s.id, "gate": s.gate, "terminal": s.terminal, "start": iso(s.start), "end": iso(s.end),
        "arr": s.arr.id if s.arr else None, "dep": s.dep.id if s.dep else None, "link": s.link,
        "gateStatus": s.gate_status, "gateSource": s.gate_source, "score": s.score, "reasons": s.reasons,
        "type": s.aircraft_type, "registration": next((f.registration for f in s.flights if f.registration), None),
        "airline": s.airline,
    } for s in shown}
    by_gate = defaultdict(list)
    for s in shown:
        if s.gate and s.end > now:
            by_gate[s.gate].append(s)
    gates = {}
    for g in ref.gates.values():
        q = by_gate.get(g.id, [])
        cur = [s for s in q if s.start <= now]
        nxt = next((s for s in q if s.start > now), None)
        shut = next((c for c in closures if c.gate == g.id and c.start <= now < c.end), None)
        state = "occupied" if cur else "closed" if shut else "available"
        gates[g.id] = {
            "id": g.id, "label": g.label, "terminal": g.terminal, "placeholder": g.placeholder,
            "learned": g.learned, "maxSize": g.max_size, "state": state,
            "certain": bool(cur) and any(s.gate_status == "confirmed" for s in cur),
            "current": [s.id for s in cur], "next": nxt.id if nxt else None,
            "until": iso(max(s.end for s in cur)) if cur else iso(shut.end) if shut else iso(nxt.start) if nxt else None,
        }
    return {
        "flights": flights, "stays": stays, "gates": gates,
        "conflicts": {c.id: {"id": c.id, "type": c.type, "severity": c.severity, "gate": c.gate, "stays": c.stays,
                             "start": iso(c.start), "end": iso(c.end), "message": c.message} for c in plan.conflicts},
        "closures": {str(c.id): {"id": c.id, "gate": c.gate, "start": iso(c.start), "end": iso(c.end),
                                 "reason": c.reason} for c in closures},
    }


def _iata_no(f: Flight, ref: Reference) -> str | None:
    a = ref.airlines.get(f.airline or "")
    return f"{a['iata']} {f.callsign[3:]}" if a else None
