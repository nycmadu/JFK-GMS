"""FAA SWIM payloads -> FlightUpdate / SurfaceUpdate.

Pure functions: parse(feed, body, airport, now) -> updates for that airport only. Message shapes were
checked against the field notes and tests in github.com/yanjz124/SwimReader (GPL-3.0); no code is taken
from it.

What each feed can say about a gate:
  STDDS/TDES  <parkingGate> on departures. The only gate assignment in any of these feeds.
  TFMS        gate TIMES (airline CDM out/in), never the gate itself.
  TFDM        ramp spot and surface times. A spot is not a gate and is not treated as one.
  SFDPS       registration, type, runway times. Nothing about gates.
"""

from __future__ import annotations

import re
from datetime import datetime
from xml.etree.ElementTree import Element

from ..domain import FlightUpdate, SurfaceUpdate, norm_airport, parse_time
from .xmlutil import attr, child, find, iter_named, local, parse, text, when

Update = FlightUpdate | SurfaceUpdate
_CALLSIGN = re.compile(r"^[A-Z0-9]{2,8}$")


def _callsign(raw: str | None) -> str | None:
    raw = (raw or "").strip().upper()
    return raw if raw not in ("", "UNKN", "UNKNOWN") and _CALLSIGN.match(raw) else None


def _leg(origin: str | None, dest: str | None, airport: str):
    """(direction, origin, destination) relative to our airport, or None when it is not our flight."""
    o, d = norm_airport(origin), norm_airport(dest)
    if d == airport and o != airport:
        return "A", o, d
    if o == airport:
        return "D", o, d
    return None


def parse_message(feed: str, body: str | bytes, airport: str, now: datetime) -> list[Update]:
    """Cheap substring reject first: the national feeds run at hundreds of messages a second."""
    raw = body.encode() if isinstance(body, str) else body
    if airport[1:].encode() not in raw:
        return []
    return {"STDDS": parse_stdds, "TFMS": parse_tfms, "TFDM": parse_tfdm, "SFDPS": parse_sfdps}[feed](
        parse(raw), airport, now
    )


# --- STDDS: TDES tower departure events and SMES (ASDE-X) surface positions -------------------------------


def parse_stdds(root: Element, airport: str, now: datetime) -> list[Update]:
    name = local(root)
    if name == "TowerDepartureEventMessage":
        return _tdes_departure(root, airport, now)
    if name == "asdexMsg":
        return _smes(root, airport, now)
    return []


def _tdes_departure(root: Element, airport: str, now: datetime) -> list[Update]:
    cs = _callsign(text(child(root, "aircraftID")))
    if not cs or norm_airport(text(child(root, "departureAirport"))) != airport:
        return []
    extra, rwy = child(root, "enhancedData"), child(root, "takeoffRunway")
    runway = (text(child(rwy, "numericRunwayID")) or "") + (text(child(rwy, "runwaySubID")) or "")
    return [
        FlightUpdate(
            source="STDDS", callsign=cs, direction="D", at=when(child(root, "eventTime")) or now,
            origin=airport, destination=norm_airport(text(child(extra, "destinationAirport"))),
            aircraft_type=text(child(root, "aircraftType")), runway=runway or None,
            gate=text(child(root, "parkingGate")), act_runway=when(child(root, "takeoffTime")),
            # Taxi start stands in for off-block; fusion ranks it below any real out time.
            act_gate=when(child(root, "taxiStartTime")),
        )
    ]


def _smes(root: Element, airport: str, now: datetime) -> list[Update]:
    if norm_airport(text(child(root, "airport"))) != airport:
        return []
    out: list[Update] = []
    for r in root:
        if local(r) == "positionReport":
            pos, latn, lonn = child(r, "position"), "latitude", "longitude"
            cs = text(child(r, "flightId", "aircraftId"))
        elif local(r) == "adsbReport":
            pos, latn, lonn = child(r, "report", "basicReport", "position"), "lat", "lon"
            cs = text(child(r, "enhancedData", "callsign"))
        else:
            continue
        cs = _callsign(cs)
        try:
            lat, lon = float(text(child(pos, latn)) or ""), float(text(child(pos, lonn)) or "")
        except ValueError:
            continue
        if cs:
            speed = text(child(r, "movement", "speed"))
            out.append(SurfaceUpdate(cs, now, lat, lon, float(speed) if speed and speed.isdigit() else None))
    return out


# --- TFMS flight data ------------------------------------------------------------------------------------

_TFMS_BLOCKS = ("trackInformation", "flightPlanInformation", "departureInformation", "arrivalInformation",
                "ncsmFlightModify", "ncsmFlightRoute", "ncsmFlightTimes", "flightPlanAmendmentInformation")


def _is_actual(el: Element | None) -> bool:
    return el is not None and any(
        k.rsplit("}", 1)[-1].lower().endswith("type") and v.strip().upper() == "ACTUAL" for k, v in el.attrib.items()
    )


def parse_tfms(root: Element, airport: str, now: datetime) -> list[Update]:
    out: list[Update] = []
    for msg in iter_named(root, "fltdMessage"):
        leg = _leg(attr(msg, "depArpt"), attr(msg, "arrArpt"), airport)
        cs = _callsign(attr(msg, "acid"))
        if not leg or not cs:
            continue
        direction, o, d = leg
        u = FlightUpdate(source="TFMS", callsign=cs, direction=direction, at=when(msg, "sourceTimeStamp") or now,
                         ext_id=attr(msg, "flightRef"), origin=o, destination=d)
        blocks = [c for c in msg if local(c) in _TFMS_BLOCKS]
        for b in blocks:
            _tfms_block(u, b)
        out.append(u)
    return out


def _tfms_block(u: FlightUpdate, b: Element) -> None:
    dep = u.direction == "D"
    airline = child(b, "airlineData")
    spec = child(airline, "flightStatusAndSpec")
    if spec is None:
        spec = child(b, "flightStatusAndSpec")
    status = (text(child(spec, "flightStatus")) or "").upper()
    u.aircraft_type = (text(child(b, "flightAircraftSpecs")) or text(child(spec, "aircraftSpecification"))
                       or u.aircraft_type)
    if status:
        # Stated both ways so a reinstated flight comes back. A flight PLAN cancellation is not used:
        # plans are routinely cancelled and refiled for flights that operate.
        u.cancelled = status in ("CANCELLED", "CANCELED")
    if status == "COMPLETED" and not dep:
        u.completed = True

    # Wheels-off / wheels-on. The outer route/track values first; the airline's own override them.
    for holder in (child(b, "ncsmRouteData"), child(b, "ncsmTrackData"), b, airline):
        rwy = child(holder, "etd" if dep else "eta")
        if t := when(rwy, "timeValue") or when(rwy):
            if _is_actual(rwy):
                u.act_runway = t
            else:
                u.est_runway = t
        etd = child(holder, "etd")
        if not dep and _is_actual(etd):
            u.origin_off = when(etd, "timeValue") or when(etd) or u.origin_off

    t = child(airline, "flightTimeData")
    if t is not None:
        # airlineOut/In start as estimates and become actuals in place, with nothing to say which.
        # Only call one actual when its moment has passed and the flight is past the gate phase.
        moved = status in ("ACTIVE", "DEPARTED", "ASCENDING", "CRUISING", "DESCENDING", "COMPLETED")
        done = moved if dep else status == "COMPLETED"
        gate = when(t, "airlineOutTime" if dep else "airlineInTime")
        off_on = when(t, "airlineOffTime" if dep else "airlineOnTime")
        if gate:
            if done and gate <= u.at:
                u.act_gate = gate
            else:
                u.est_gate = gate
        if off_on:
            if done and off_on <= u.at:
                u.act_runway = off_on
            else:
                u.est_runway = off_on
        u.sched_gate = when(t, "gateDeparture" if dep else "gateArrival") or u.sched_gate
        if not dep and moved and (off := when(t, "airlineOffTime")) and off <= u.at:
            u.origin_off = off
    if u.sched_gate is None and dep:
        u.sched_gate = when(child(b, "qualifiedAircraftId", "igtd"))


# --- TFDM flight data (only where the airport has TFDM) ----------------------------------------------------


def parse_tfdm(root: Element, airport: str, now: datetime) -> list[Update]:
    out: list[Update] = []
    for flight in iter_named(root, "flight"):
        fid = child(flight, "flightIdentification")
        cs = _callsign(attr(fid, "aircraftIdentification"))
        dep, arr = child(flight, "departure"), child(flight, "arrival")
        owner = norm_airport(attr(find(fid, "tfdmIdCreatorAirport"), "locationIndicator"))
        origin, dest = attr(dep, "departurePointText"), attr(arr, "destinationPointText")
        leg = _leg(origin, dest, airport)
        if leg is None and owner == airport and not origin and dep is not None:
            leg = ("D", airport, norm_airport(dest))     # partial update from our own TFDM
        if not cs or leg is None:
            continue
        d, o, de = leg
        u = FlightUpdate(source="TFDM", callsign=cs, direction=d, at=when(find(root, "metadata"), "timestamp") or now,
                         ext_id=text(find(fid, "tfdmId")), origin=o, destination=de)
        state = re.sub(r"[_ ]", "", (attr(find(flight, "tfdmFlightState"), "value") or "").upper())
        if state in ("CANCELLED", "CANCELED"):
            u.cancelled = True
        if d == "D":
            off = child(dep, "offBlockTime")
            u.sched_gate = when(child(off, "initial"))
            u.est_gate = when(child(off, "estimated")) or when(find(child(off, "estimated"), "time"))
            u.act_gate = when(child(off, "actual")) or when(find(child(off, "actual"), "time"))
            u.est_runway = when(find(child(dep, "runwayDepartureTime", "estimated"), "time"))
            u.act_runway = when(find(child(dep, "runwayDepartureTime", "actual"), "time"))
            u.runway = next((r for n in ("runwayActual", "runwayAssigned", "runwayPredicted")
                             if (r := attr(child(dep, n), "runwayDesignator"))), None)
        else:
            u.est_runway = when(find(child(arr, "runwayArrivalTime", "estimated"), "time"))
            u.act_runway = when(find(child(arr, "runwayArrivalTime", "actual"), "time"))
        out.append(u)
    return out


# --- SFDPS en-route flight data (FIXM) --------------------------------------------------------------------


def parse_sfdps(root: Element, airport: str, now: datetime) -> list[Update]:
    flights = [root] if local(root) == "flight" else iter_named(root, "flight")
    out: list[Update] = []
    for f in flights:
        dep, arr = child(f, "departure"), child(f, "arrival")
        leg = _leg(attr(dep, "departurePoint"), attr(arr, "arrivalPoint"), airport)
        cs = _callsign(attr(child(f, "flightIdentification"), "aircraftIdentification"))
        if not leg or not cs:
            continue
        d, o, de = leg
        ac = child(f, "aircraftDescription")
        reg = attr(ac, "registration")
        status = (attr(child(f, "flightStatus"), "fdpsFlightStatus") or "").upper()
        off = when(find(child(dep, "runwayPositionAndTime", "runwayTime"), "actual"), "time")
        off_est = when(find(child(dep, "runwayPositionAndTime", "runwayTime"), "estimated"), "time")
        on = when(find(arr, "actual"), "time")
        on_est = when(find(arr, "estimated"), "time")
        u = FlightUpdate(
            source="SFDPS", callsign=cs, direction=d, at=parse_time(attr(f, "timestamp")) or now,
            ext_id=text(child(f, "gufi")), origin=o, destination=de,
            registration=re.sub(r"[^A-Z0-9]", "", reg.upper()) if reg else None,
            aircraft_type=text(find(ac, "icaoModelIdentifier")),
            # CANCELLED here is one center dropping its copy of the plan, so it is ignored.
            completed=True if status == "COMPLETED" and d == "A" else None,
        )
        if d == "D":
            u.act_runway, u.est_runway = off, off_est
        else:
            u.act_runway, u.est_runway, u.origin_off = on, on_est, off
        out.append(u)
    return out
