from datetime import UTC, datetime, timedelta

import pytest

from app.domain import DEMO_SOURCE, Flight, FlightUpdate
from app.fusion import FlightStore
from app.ingest.supplemental import parse_aeroapi, parse_generic
from app.planner import Closure, GateHistory, PlanConfig, build_plan, plan_to_json
from app.reference import Reference

NOW = datetime(2026, 12, 30, 15, 0, tzinfo=UTC)
CFG = PlanConfig()


def m(n):
    return NOW + timedelta(minutes=n)


@pytest.fixture
def ref():
    return Reference()


def up(cs, d="A", at=NOW, source="TFMS", **k):
    k.setdefault("origin", "KMCO" if d == "A" else "KJFK")
    k.setdefault("destination", "KJFK" if d == "A" else "KMCO")
    return FlightUpdate(source=source, callsign=cs, direction=d, at=at, **k)


def store(*ups, **k) -> FlightStore:
    s = FlightStore(**k)
    for u in ups:
        s.apply(u)
    return s


def plan(s, ref, closures=(), history=None, prev=None, now=NOW):
    return build_plan(list(s.flights.values()), ref, list(closures), history or GateHistory(), now, CFG, prev)


def by_cs(p):
    return {f.callsign: s for s in p.stays for f in s.flights}


# --- live and simulated data never mix -------------------------------------------------------------------


def test_live_store_refuses_demo_updates():
    with pytest.raises(ValueError, match="refused"):
        store(up("JBU9000", source=DEMO_SOURCE, est_gate=m(10)))


def test_demo_store_refuses_real_updates():
    with pytest.raises(ValueError, match="refused"):
        store(up("JBU1", est_gate=m(10)), simulated=True)


# --- fusion ------------------------------------------------------------------------------------------------


def test_sources_merge_into_one_leg_and_next_day_is_separate():
    s = store(up("JBU1", est_gate=m(60), ext_id="a"), up("JBU1", source="SFDPS", est_runway=m(55), registration="N1JB"),
              up("JBU1", est_gate=m(60 + 1440), ext_id="b"))
    assert len(s.flights) == 2
    f = min(s.flights.values(), key=lambda f: f.est_gate)
    assert f.registration == "N1JB" and f.meta["registration"][0] == "SFDPS" and f.meta["est_gate"][0] == "TFMS"


def test_lower_priority_source_only_takes_over_when_stale():
    s = store(up("JBU1", est_runway=m(60)), up("JBU1", source="SFDPS", at=m(1), est_runway=m(70)))
    (f,) = s.flights.values()
    assert f.est_runway == m(60)
    s.apply(up("JBU1", source="SFDPS", at=m(40), est_runway=m(75)))
    assert f.est_runway == m(75)


def test_out_of_order_message_is_ignored():
    s = store(up("JBU1", at=m(5), est_gate=m(60)), up("JBU1", at=m(1), est_gate=m(30)))
    assert next(iter(s.flights.values())).est_gate == m(60)


def test_reinstated_flight_comes_back():
    s = store(up("JBU1", est_gate=m(60), cancelled=True), up("JBU1", at=m(1), cancelled=False))
    assert next(iter(s.flights.values())).cancelled is False


def test_blocked_aircraft_is_dropped_even_when_identified_late():
    s = store(up("JBU1", est_gate=m(60)), blocked=frozenset({"N1JB"}))
    assert s.flights
    s.apply(up("JBU1", est_gate=m(60), registration="N1JB"))
    assert not s.flights


def test_flight_survives_the_database_format():
    s = store(up("JBU1", est_gate=m(60), registration="N1", gate="512", source="STDDS"))
    (f,) = s.flights.values()
    assert Flight.from_json(f.to_json()) == f


# --- gates -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("raw", "airline", "terminal", "want"), [
    ("512", "JBU", None, "512"), ("12", "JBU", None, "512"), ("Gate 7", "AAL", None, "T8-7"), ("7", "DLH", None, "T8-7"),
    ("B32", "DAL", None, "B32"), ("B 32", None, None, "B32"), ("5", "QQQ", "8", "T8-5"), ("TBD", "JBU", None, None),
    ("RAMP", "DAL", None, None), ("", "DAL", None, None)])
def test_gate_resolution(ref, raw, airline, terminal, want):
    if airline == "DLH":
        want = "T1-7"       # T1 has 7A/7B: a reported plain 7 is added to T1, not sent to T8
    g = ref.resolve_gate(raw, airline, terminal)
    assert (g and g.id) == want


def test_unknown_gate_is_added_and_retires_a_placeholder(ref):
    before = sum(g.placeholder for g in ref.gates.values())
    g = ref.resolve_gate("603", "EIN")
    assert g.learned and g.terminal == "T6"
    assert sum(g.placeholder for g in ref.gates.values()) == before - 1


def test_ambiguous_bare_number_is_not_forced_into_a_terminal(ref):
    assert ref.resolve_gate("5", "QQQ").terminal is None


def test_closed_terminals_have_no_gates(ref):
    assert "T7" not in ref.active and not any(g.terminal == "T7" for g in ref.gates.values())


# --- planning ----------------------------------------------------------------------------------------------


def turn(cs_a, cs_d, start, end, reg=None, gate=None, **k):
    return (up(cs_a, est_gate=m(start), registration=reg, gate=gate, source="STDDS", **k),
            up(cs_d, "D", est_gate=m(end), registration=reg, gate=gate, source="STDDS", **k))


def test_registration_links_the_turnaround(ref):
    s = store(*turn("JBU1", "JBU2", 30, 90, "N1"), up("JBU4", "D", est_gate=m(80), registration="N9"))
    stay = by_cs(plan(s, ref))["JBU1"]
    assert stay.dep.callsign == "JBU2" and stay.link == "registration" and (stay.start, stay.end) == (m(30), m(90))


def test_different_known_tails_are_never_linked(ref):
    s = store(up("JBU1", est_gate=m(30), registration="N1"), up("JBU2", "D", est_gate=m(90), registration="N2"))
    assert len(plan(s, ref).stays) == 2


def test_guessed_link_is_marked_inferred(ref):
    s = store(up("JBU1", est_gate=m(30)), up("JBU2", "D", est_gate=m(90)))
    assert by_cs(plan(s, ref))["JBU1"].link == "inferred"


def test_prediction_is_labelled_and_in_the_airline_terminal(ref):
    s = store(up("JBU1", est_gate=m(30)))
    p = plan(s, ref)
    stay = p.stays[0]
    assert (stay.gate_status, stay.gate_source, stay.terminal) == ("predicted", "PREDICTOR", "T5")
    (f,) = plan_to_json(p, ref, [], NOW)["flights"].values()
    assert f["gateStatus"] == "predicted" and f["gateRaw"] is None and f["simulated"] is False


def test_unknown_airline_gets_no_gate(ref):
    stay = plan(store(up("QQQ1", est_gate=m(30))), ref).stays[0]
    assert stay.gate is None and stay.gate_status == "unassigned"


def test_cargo_and_general_aviation_have_no_stay(ref):
    p = plan(store(up("FDX1", est_gate=m(30)), up("N123AB", est_gate=m(30))), ref)
    assert not p.stays and set(p.excluded.values()) == {"cargo", "not an airline flight"}


def test_history_drives_the_predicted_gate(ref):
    h = GateHistory()
    h.add("JBU1", "517", 5)
    stay = plan(store(up("JBU1", est_gate=m(30))), ref, history=h).stays[0]
    assert stay.gate == "517" and stay.score > 0.5 and "5 of 5" in stay.reasons[0]


def test_prediction_yields_to_a_confirmed_gate_and_closures(ref):
    h = GateHistory()
    h.add("JBU1", "517", 5)
    s = store(up("JBU1", est_gate=m(30)), up("JBU7", est_gate=m(20), gate="517", source="STDDS"))
    p = plan(s, ref, history=h)
    assert by_cs(p)["JBU7"].gate == "517" and by_cs(p)["JBU1"].gate != "517" and not p.conflicts
    c = Closure(1, "517", m(0), m(300), "works")
    assert plan(store(up("JBU1", est_gate=m(30))), ref, [c], h).stays[0].gate != "517"


def test_prediction_is_stable_between_replans(ref):
    s = store(up("JBU1", est_gate=m(30)))
    fid = next(iter(s.flights))
    assert plan(s, ref, prev={fid: "525"}).stays[0].gate == "525"


def test_full_terminal_leaves_flights_unassigned_rather_than_double_booked(ref):
    n = sum(g.terminal == "T5" for g in ref.gates.values())
    p = plan(store(*(up(f"JBU{i}", est_gate=m(30)) for i in range(1, n + 4))), ref)
    assert sum(s.gate is None for s in p.stays) == 3 and not p.conflicts


def test_confirmed_overlap_is_critical_and_short_gap_is_a_warning(ref):
    s = store(*turn("JBU1", "JBU2", 0, 60, "N1", "512"), up("JBU3", est_gate=m(50), gate="512", registration="N3", source="STDDS"))
    (c,) = plan(s, ref).conflicts
    assert (c.type, c.severity, c.gate) == ("OVERLAP", "critical", "512") and "10 min before" in c.message
    s = store(*turn("JBU1", "JBU2", 0, 60, "N1", "512"), up("JBU3", est_gate=m(68), gate="512", registration="N3", source="STDDS"))
    (c,) = plan(s, ref).conflicts
    assert (c.type, c.severity) == ("BUFFER", "warning")


def test_late_departure_holds_its_gate_and_conflicts_with_the_next_arrival(ref):
    a, d = turn("JBU1", "JBU2", -120, -20, "N1", "512")
    a.act_gate = m(-120)
    s = store(a, d, up("JBU3", est_gate=m(5), gate="512", registration="N3", source="STDDS"))
    p = plan(s, ref)
    assert by_cs(p)["JBU2"].end > NOW        # 20 minutes late and not reported out: still there
    assert [c.type for c in p.conflicts] == ["BUFFER"]
    assert plan_to_json(p, ref, [], NOW)["gates"]["512"]["state"] == "occupied"


def test_closure_conflict_and_source_mismatch(ref):
    s = store(up("JBU1", est_gate=m(30), gate="512", source="STDDS"), up("JBU1", gate="514", source="AEROAPI"))
    p = plan(s, ref, [Closure(7, "514", m(40), m(50), "works")])
    assert {c.type for c in p.conflicts} == {"CLOSURE", "SOURCE_MISMATCH"}
    assert p.stays[0].gate == "514"


def test_impossible_turn_pushes_the_departure(ref):
    s = store(*turn("JBU1", "JBU2", 60, 70, "N1"))
    p = plan(s, ref)
    assert p.conflicts[0].type == "TIGHT_TURN" and p.stays[0].end == m(95)


def test_towed_aircraft_shows_two_stays(ref):
    a, d = turn("JBU1", "JBU2", 30, 300, "N1", "512")
    d.gate = "520"
    p = plan(store(a, d), ref)
    assert {s.gate for s in p.stays} == {"512", "520"}


def test_arrival_status_progression(ref):
    def status(**k):
        p = plan(store(up("JBU1", **k)), ref)
        return next(iter(p.times.values())).status
    assert status(est_gate=m(30)) == "SCHEDULED"
    assert status(est_gate=m(30), origin_off=m(-60)) == "ENROUTE"
    assert status(act_runway=m(-3)) == "LANDED"
    assert status(act_runway=m(-20)) == "AT_GATE"


# --- supplemental -------------------------------------------------------------------------------------------


def test_aeroapi(ref):
    dep = {"fa_flight_id": "x", "ident_icao": "JBU5", "origin": {"code_icao": "KJFK"}, "destination": {"code_icao": "KBOS"},
           "gate_origin": "12", "terminal_origin": "5", "scheduled_out": "2026-12-30T16:00:00Z", "registration": "N5JB"}
    arr = {"fa_flight_id": "y", "ident_icao": "BAW1", "origin": {"code_icao": "EGLL"}, "destination": {"code_icao": "KJFK"},
           "gate_destination": "7", "terminal_destination": "8", "estimated_in": "2026-12-30T16:00:00Z"}
    a, d = parse_aeroapi({"arrivals": [arr], "scheduled_departures": [dep]}, "KJFK", ref)
    assert (a.direction, a.gate, d.direction, d.gate, d.registration) == ("A", "7", "D", "12", "N5JB")


def test_generic_mapping_with_iata_flight_numbers(ref):
    payload = {"data": {"rows": [{"flt": "B6 0123", "from": "MCO", "to": "JFK", "stand": {"name": "512"}}]}}
    mapping = {"items": "data.rows", "fields": {"callsign": "flt", "origin": "from", "destination": "to", "gate": "stand.name"}}
    (u,) = parse_generic(payload, mapping, "PORT", "KJFK", ref)
    assert (u.callsign, u.direction, u.gate, u.source) == ("JBU123", "A", "512", "PORT")
