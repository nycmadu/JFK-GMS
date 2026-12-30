"""Messages here are hand-written in the shape of the live feeds; no captured SWIM data is stored."""

from datetime import UTC, datetime

import pytest

from app.domain import FlightUpdate, SurfaceUpdate
from app.ingest.parsers import parse_message

NOW = datetime(2026, 12, 30, 15, 0, tzinfo=UTC)


def t(h, m=0):
    return datetime(2026, 12, 30, h, m, tzinfo=UTC)


TDES = """<ns2:TowerDepartureEventMessage xmlns:ns2="urn:us:gov:dot:faa:atm:terminal:entities:v4-0:tdes">
<departureAirport>KJFK</departureAirport><aircraftID>JBU123</aircraftID><aircraftType>A321</aircraftType>
<eventTime>2026-12-30T14:58:00.000Z</eventTime><parkingGate>{gate}</parkingGate>
<taxiStartTime>2026-12-30T14:40:00Z</taxiStartTime><takeoffTime>2026-12-30T14:57:00Z</takeoffTime>
<takeoffRunway><numericRunwayID>31</numericRunwayID><runwaySubID>L</runwaySubID></takeoffRunway>
<enhancedData><destinationAirport>KMCO</destinationAirport></enhancedData></ns2:TowerDepartureEventMessage>"""

TFMS = """<ds:tfmDataService xmlns:ds="urn:us:gov:dot:faa:atm:tfm:tfmdataservice" xmlns:nxce="urn:x"><ds:fltdOutput>
<fdm:fltdMessage xmlns:fdm="urn:y" acid="DAL1" airline="DAL" depArpt="{dep}" arrArpt="{arr}" flightRef="77"
 sourceTimeStamp="2026-12-30T15:00:00Z"><fdm:ncsmFlightModify><nxce:qualifiedAircraftId><nxce:igtd>2026-12-30T14:00:00Z</nxce:igtd>
</nxce:qualifiedAircraftId><airlineData><flightStatusAndSpec><flightStatus>{status}</flightStatus>
<aircraftSpecification>B739</aircraftSpecification></flightStatusAndSpec>
<etd timeValue="2026-12-30T14:20:00Z" etdType="ACTUAL"/><eta timeValue="2026-12-30T17:00:00Z" etaType="ESTIMATED"/>
<flightTimeData airlineOutTime="2026-12-30T14:05:00Z" airlineOffTime="2026-12-30T14:20:00Z"
 airlineInTime="2026-12-30T17:12:00Z" gateDeparture="2026-12-30T14:00:00Z" gateArrival="2026-12-30T17:05:00Z"/>
</airlineData></fdm:ncsmFlightModify></fdm:fltdMessage>
<fdm:fltdMessage xmlns:fdm="urn:y" acid="UAL9" depArpt="KORD" arrArpt="KLAX" flightRef="78"><fdm:trackInformation/></fdm:fltdMessage>
</ds:fltdOutput></ds:tfmDataService>"""

SFDPS = """<ns5:MessageCollection xmlns:ns5="urn:z" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><message>
<flight centre="ZNY" source="FH" timestamp="2026-12-30T14:59:00.000Z"><gufi codeSpace="x">us.fdps.1</gufi>
<flightIdentification aircraftIdentification="BAW175" computerId="123"/><flightStatus fdpsFlightStatus="{status}"/>
<aircraftDescription registration="G-XWBA" aircraftAddress="4078AB"><aircraftType><icaoModelIdentifier>A35K</icaoModelIdentifier>
</aircraftType></aircraftDescription>
<departure departurePoint="EGLL"><runwayPositionAndTime><runwayTime><actual time="2026-12-30T08:30:00Z"/></runwayTime>
</runwayPositionAndTime></departure><arrival arrivalPoint="KJFK"><runwayPositionAndTime><runwayTime>
<estimated time="2026-12-30T15:40:00Z"/></runwayTime></runwayPositionAndTime></arrival></flight></message></ns5:MessageCollection>"""

TFDM = """<NasMessage><metadata messageType="FlightUpdate"/><flight><flightIdentification aircraftIdentification="AAL5">
<tfdmId>9</tfdmId><tfdmIdCreatorAirport locationIndicator="KJFK"/></flightIdentification><departure departurePointText="KJFK">
<offBlockTime><initial>2026-12-30T16:00:00Z</initial></offBlockTime><runwayAssigned runwayDesignator="22R"/>
<predictedDepartureSpot spotRegion="KK"/>
<runwayDepartureTime><estimated><time>2026-12-30T16:25:00Z</time></estimated></runwayDepartureTime></departure>
<arrival destinationPointText="KMIA"/></flight></NasMessage>"""

SMES = """<asdexMsg><airport>KJFK</airport><positionReport full="true"><track>100</track><flightId><aircraftId>{cs}</aircraftId>
</flightId><position><latitude>40.64</latitude><longitude>-73.78</longitude><altitude>13</altitude></position>
<movement><speed>12</speed></movement></positionReport></asdexMsg>"""


def one(feed, xml) -> FlightUpdate:
    (u,) = parse_message(feed, xml, "KJFK", NOW)
    return u


def test_tdes_departure_carries_the_gate():
    u = one("STDDS", TDES.format(gate="512"))
    assert (u.callsign, u.direction, u.gate, u.runway, u.destination) == ("JBU123", "D", "512", "31L", "KMCO")
    assert u.act_runway == t(14, 57) and u.at == t(14, 58)


def test_tdes_blank_gate_is_no_gate():
    assert one("STDDS", TDES.format(gate=" ")).gate is None


def test_tfms_departure_out_time_is_actual_once_moving():
    u = one("TFMS", TFMS.format(dep="KJFK", arr="KATL", status="ACTIVE"))
    assert u.direction == "D" and u.gate is None and u.ext_id == "77" and u.aircraft_type == "B739"
    assert u.act_gate == t(14, 5) and u.act_runway == t(14, 20) and u.sched_gate == t(14)


def test_tfms_planned_flight_with_a_passed_out_time_is_only_an_estimate():
    u = one("TFMS", TFMS.format(dep="KJFK", arr="KATL", status="PLANNED"))
    assert u.act_gate is None and u.est_gate == t(14, 5)


def test_tfms_arrival_in_time_stays_an_estimate_en_route():
    u = one("TFMS", TFMS.format(dep="KATL", arr="KJFK", status="ACTIVE"))
    assert u.direction == "A" and u.act_gate is None
    assert (u.est_gate, u.est_runway, u.origin_off, u.sched_gate) == (t(17, 12), t(17), t(14, 20), t(17, 5))


@pytest.mark.parametrize(("status", "want"), [("CANCELED", True), ("PLANNED", False)])
def test_tfms_cancellation_is_stated_both_ways(status, want):
    assert one("TFMS", TFMS.format(dep="KJFK", arr="KATL", status=status)).cancelled is want


def test_sfdps_arrival():
    u = one("SFDPS", SFDPS.format(status="ACTIVE"))
    assert (u.callsign, u.direction, u.registration, u.aircraft_type) == ("BAW175", "A", "GXWBA", "A35K")
    assert u.origin_off == t(8, 30) and u.est_runway == t(15, 40) and u.act_runway is None and not u.completed


def test_sfdps_cancelled_copy_does_not_cancel_the_flight():
    assert one("SFDPS", SFDPS.format(status="CANCELLED")).cancelled is None


def test_tfdm_spot_is_never_reported_as_a_gate():
    u = one("TFDM", TFDM)
    assert u.gate is None and u.runway == "22R" and u.sched_gate == t(16) and u.est_runway == t(16, 25)


def test_smes_position_and_unknown_target():
    (s,) = parse_message("STDDS", SMES.format(cs="JBU123"), "KJFK", NOW)
    assert isinstance(s, SurfaceUpdate) and (s.lat, s.lon, s.speed) == (40.64, -73.78, 12)
    assert parse_message("STDDS", SMES.format(cs="UNKN"), "KJFK", NOW) == []


def test_other_airports_are_ignored():
    assert parse_message("STDDS", TDES.format(gate="1").replace("KJFK", "KBOS"), "KJFK", NOW) == []


def test_entity_expansion_is_refused():
    bomb = '<!DOCTYPE x [<!ENTITY a "KJFK">]><asdexMsg><airport>&a;</airport></asdexMsg>'
    with pytest.raises(Exception, match="Entit"):
        parse_message("STDDS", bomb, "KJFK", NOW)
