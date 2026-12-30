"""Demo mode: an invented day at JFK, for running without FAA credentials.

Everything here is fictional and says so: source DEMO, flight numbers 9000 and up, tails starting SIM.
FlightStore refuses DEMO updates in live mode, so none of it can reach a live board. The updates go
through the same fusion, planning and prediction code as real ones."""

from __future__ import annotations

import asyncio
import random
from dataclasses import astuple, dataclass
from datetime import datetime, timedelta

from ..domain import DEMO_SOURCE, FlightUpdate, utcnow
from ..reference import Reference

CITIES = {
    "N": "KBOS KBUF KMCO KFLL KTPA KRSW KLAX KSFO KSAN KSEA KORD KATL KDCA KRDU KCHS KSAV KJAX KPBI KMSY KAUS KDEN "
         "KSLC KPHX KLAS TJSJ MDSD MDST MDPC MKJS TNCA TXKF MYNN".split(),
    "W": "EGLL LFPG EDDF EHAM LEMD LIRF EIDW LTFM OMDB OTHH RKSI RJTT VHHH SBGR SAEZ LLBG LSZH LPPT".split(),
}
TYPES = {"N": ["A320", "A321", "BCS3", "B738", "B739"], "W": ["A333", "A359", "B772", "B77W", "B789"]}
CREW = {"T1": ["DLH", "KAL", "THY", "EVA", "ITY", "TAP"], "T4": ["DAL"] * 7 + ["EDV", "KLM", "VIR", "UAE"],
        "T5": ["JBU"] * 14 + ["KAP"], "T6": ["EIN", "ANA", "ICE", "CFG", "CPA"], "T8": ["AAL"] * 6 + ["BAW", "IBE", "QTR"]}
M = lambda n: timedelta(minutes=n)  # noqa: E731


@dataclass(slots=True)
class Leg:
    callsign: str
    direction: str
    other: str
    reg: str
    ac_type: str
    gate: str
    terminal: str
    sched: datetime
    delay: int          # final delay, minutes
    known_from: datetime    # when the delay becomes visible
    confirm_at: datetime | None     # when the gate is announced; None = never


def build_day(day: datetime, ref: Reference) -> list[Leg]:
    """The timetable repeats daily (so there is history to learn); delays differ by day."""
    legs: list[Leg] = []
    n = 0
    for g in ref.gates.values():
        if g.terminal not in CREW or g.learned:
            continue
        plan, luck = random.Random(f"plan-{g.id}"), random.Random(f"{day:%Y%m%d}-{g.id}")
        first = day + timedelta(hours=11) + M(plan.randrange(0, 150, 5))     # from about 06:00 local
        t = first
        while t < day + timedelta(hours=28):
            al = plan.choice(CREW[g.terminal])
            wide = al not in ("JBU", "KAP", "EDV", "ICE") and (al not in ("DAL", "AAL") or plan.random() < 0.3)
            k = "W" if wide else "N"
            turn = plan.randrange(95, 170, 5) if wide else plan.randrange(50, 95, 5)
            pause = plan.randrange(45, 210, 5)
            if t + M(turn + pause) >= day + timedelta(hours=28):      # last of the day parks overnight
                turn = int((first + timedelta(days=1) - t).total_seconds() // 60) - 60
            typ, city_in, city_out = plan.choice(TYPES[k]), plan.choice(CITIES[k]), plan.choice(CITIES[k])
            num, n = 9000 + n % 990, n + 2
            reg = f"SIM{day:%d}{n:04d}"
            late = luck.choices([0, luck.randint(5, 25), luck.randint(30, 90)], [68, 24, 8])[0]
            late_out = max(0, late - luck.randint(0, 20)) if late else luck.choices([0, luck.randint(5, 40)], [85, 15])[0]
            if luck.random() < 0.04:
                late_out = pause + luck.randint(10, 40)     # overruns into the next arrival: a gate conflict
            ok = luck.random() < 0.85
            for cs, d, city, when, dly in ((f"{al}{num}", "A", city_in, t, late),
                                           (f"{al}{num + 1}", "D", city_out, t + M(turn), late_out)):
                legs.append(Leg(cs, d, city, reg, typ, g.label, g.terminal, when, dly, when - M(luck.randint(40, 180)),
                                when - M(luck.randint(60, 240)) if ok else None))
            t += M(turn + pause)
    return legs


def leg_update(x: Leg, now: datetime) -> FlightUpdate:
    """What a feed would say about this leg at `now`."""
    arr = x.direction == "A"
    est = x.sched + M(x.delay) if now >= x.known_from else x.sched
    final = x.sched + M(x.delay)
    rwy_est, rwy = (est - M(8), final - M(8)) if arr else (est + M(20), final + M(20))
    show = x.confirm_at is not None and now >= x.confirm_at
    off = final - timedelta(hours=8 if x.other[0] not in "KTM" else 3)
    return FlightUpdate(
        source=DEMO_SOURCE, callsign=x.callsign, direction=x.direction, at=now,
        ext_id=f"{x.callsign}-{x.sched:%Y%m%d}", origin=x.other if arr else "KJFK", destination="KJFK" if arr else x.other,
        registration=x.reg, aircraft_type=x.ac_type, sched_gate=x.sched, est_gate=est, est_runway=rwy_est,
        act_gate=final if now >= final else None, act_runway=rwy if now >= rwy else None,
        origin_off=off if arr and now >= off else None,
        gate=x.gate if show else None, terminal=x.terminal if show else None)


class DemoEngine:
    def __init__(self, ref: Reference):
        self.ref, self.days, self.sent = ref, {}, {}

    def poll(self, now: datetime) -> list[FlightUpdate]:
        """Updates for every leg whose story changed since the last poll."""
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        want = [today + timedelta(days=d) for d in (-2, -1, 0, 1)]
        self.days = {d: self.days.get(d) or build_day(d, self.ref) for d in want}
        out = []
        for day in want:
            for x in self.days[day]:
                if not now - timedelta(hours=30) < x.sched < now + timedelta(hours=26):
                    continue
                u = leg_update(x, now)
                key = tuple(v for i, v in enumerate(astuple(u)) if i != 3)      # all but the timestamp
                if self.sent.get((x.callsign, x.sched)) != key:
                    self.sent[x.callsign, x.sched] = key
                    out.append(u)
        self.sent = {k: v for k, v in self.sent.items() if k[1] > now - timedelta(hours=31)}
        return out


async def run_demo(svc, status) -> None:
    engine = DemoEngine(svc.ref)
    # Yesterday first, so the predictor has seen a day of the timetable, then today.
    svc.ingest(engine.poll(utcnow() - timedelta(hours=24)))
    svc.replan(utcnow() - timedelta(hours=24))
    while True:
        updates = engine.poll(utcnow())
        status.messages += 1
        status.updates += len(updates)
        status.last_message = utcnow()
        svc.ingest(updates)
        await asyncio.sleep(3)
