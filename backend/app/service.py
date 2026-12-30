"""The running system: takes updates in, replans, persists, and fans changes out to browsers."""

from __future__ import annotations

import asyncio
import csv
import logging
from datetime import datetime, timedelta
from pathlib import Path

from .config import Settings
from .db import Database
from .domain import Flight, iso, utcnow
from .fusion import FlightStore
from .ingest.solace_client import FeedStatus, SwimConsumer
from .ingest.supplemental import Poller
from .planner import Closure, GateHistory, PlanConfig, build_plan, confirmed_gate, plan_to_json
from .reference import Reference

log = logging.getLogger(__name__)
COLLECTIONS = ("flights", "stays", "gates", "conflicts", "closures")
TICK = 2.0              # seconds between looks at the dirty flag
IDLE_REPLAN = 15.0      # replan at least this often: the clock alone moves late flights


def load_blocklist(path: str) -> frozenset[str]:
    if not path:
        return frozenset()
    with Path(path).open(newline="") as fh:
        return frozenset(r[0].strip().upper().replace("-", "") for r in csv.reader(fh) if r and r[0].strip())


class GateService:
    def __init__(self, settings: Settings, db: Database, ref: Reference | None = None):
        self.s, self.db = settings, db
        self.ref = ref or Reference()
        self.simulated = settings.app_mode == "demo"
        self.store = FlightStore(self.simulated, load_blocklist(settings.ladd_file))
        self.history = GateHistory()
        self.closures: list[Closure] = []
        self.cfg = PlanConfig(settings.gate_buffer_minutes, settings.min_turn_minutes,
                              settings.taxi_out_minutes, settings.taxi_in_minutes)
        self.state: dict[str, dict] = {c: {} for c in COLLECTIONS}
        self.rev = 0
        self.predicted: dict[str, tuple[str, float | None]] = {}    # flight id -> latest prediction
        self.recorded: set[tuple[str, str]] = set()                 # (flight id, gate) already in history
        self.outcomes: list[tuple[bool, bool, float | None]] = []   # (gate right, terminal right, score)
        self.events: list[dict] = []
        self.feeds: list[FeedStatus] = []
        self.clients: set[asyncio.Queue] = set()
        self.consumers: list[SwimConsumer] = []
        self.tasks: list[asyncio.Task] = []
        self.changed = True
        self.db_ok = True

    # --- lifecycle ------------------------------------------------------------------------------------------
    async def start(self) -> None:
        now = utcnow()
        for e in await self.db.gate_events():
            self.ref.resolve_gate(e.gate_label, None, e.terminal)       # restores gates learned earlier
            self.history.add(e.callsign, e.gate_id)
            self.recorded.add((e.flight_id, e.gate_id))
            if e.predicted_gate:
                self._outcome(e.predicted_gate, e.predicted_terminal, e.gate_id, e.terminal, e.score)
        for f in await self.db.load_flights(now - timedelta(hours=36)):
            if f.callsign not in self.store.blocked and f.registration not in self.store.blocked:
                self.store.add(f)
        self.closures = await self.db.closures(now)
        loop = asyncio.get_running_loop()
        if self.simulated:
            from .ingest.demo import run_demo
            st = FeedStatus("DEMO", "demo", "connected", "Simulated data. Not real flights.")
            self.feeds.append(st)
            await self._demo_closures(now)
            self.tasks.append(asyncio.create_task(run_demo(self, st)))
        else:
            for feed in self.s.feeds():
                st = FeedStatus(feed.name, "swim")
                self.feeds.append(st)
                if feed.username:
                    c = SwimConsumer(feed, self.s, st, self.ingest, loop)
                    c.start()
                    self.consumers.append(c)
            poller = Poller(self.s, self.ref, self.ingest)
            self.feeds += [poller.aero] + ([poller.generic] if self.s.supplemental_url else [])
            self.tasks += poller.start()
        self.replan()
        self.tasks += [asyncio.create_task(self._plan_loop()), asyncio.create_task(self._persist_loop())]

    async def stop(self) -> None:
        for c in self.consumers:
            c.stop()
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        for c in self.consumers:
            await asyncio.to_thread(c.join, 5)
        await self._persist()

    # --- ingest ---------------------------------------------------------------------------------------------
    def ingest(self, updates: list) -> None:
        for u in updates:
            if self.store.apply(u):
                self.changed = True

    # --- planning -------------------------------------------------------------------------------------------
    def replan(self, now: datetime | None = None) -> None:
        now = now or utcnow()
        self.changed = False
        for fid in self.store.purge(now):
            self.predicted.pop(fid, None)
        flights = list(self.store.flights.values())
        self._learn(flights, now)
        plan = build_plan(flights, self.ref, self.closures, self.history, now, self.cfg,
                          {k: v[0] for k, v in self.predicted.items()})
        for s in plan.stays:
            for f in s.flights:
                if s.gate and not f.gate_reports:
                    self.predicted[f.id] = (s.gate, s.score)
        self._publish(plan_to_json(plan, self.ref, self.closures, now), now)

    def _learn(self, flights: list[Flight], now: datetime) -> None:
        for f in flights:
            if not f.gate_reports or not (c := confirmed_gate(f, self.ref)):
                continue
            gate, src, _ = c
            if (f.id, gate.id) in self.recorded:
                continue
            self.recorded.add((f.id, gate.id))
            self.history.add(f.callsign, gate.id)
            guess, score = self.predicted.pop(f.id, (None, None))
            g = self.ref.gates.get(guess or "")
            if guess:
                self._outcome(guess, g.terminal if g else None, gate.id, gate.terminal, score)
            self.events.append({
                "flight_id": f.id, "callsign": f.callsign, "gate_id": gate.id, "gate_label": gate.label,
                "terminal": gate.terminal, "source": src, "confirmed_at": now, "predicted_gate": guess,
                "predicted_terminal": g.terminal if g else None, "score": score})

    def _outcome(self, guess: str, guess_t: str | None, gate: str, term: str | None, score: float | None) -> None:
        self.outcomes.append((guess == gate, bool(guess_t) and guess_t == term, score))

    def accuracy(self) -> dict:
        n = len(self.outcomes)
        hit, term = sum(o[0] for o in self.outcomes), sum(o[1] for o in self.outcomes)
        return {"evaluated": n, "gateCorrect": hit, "terminalCorrect": term,
                "gateRate": round(hit / n, 3) if n else None, "terminalRate": round(term / n, 3) if n else None,
                "simulated": self.simulated}

    # --- fan-out --------------------------------------------------------------------------------------------
    def _publish(self, new: dict[str, dict], now: datetime) -> None:
        delta = {}
        for name in COLLECTIONS:
            old, cur = self.state[name], new[name]
            put = [v for k, v in cur.items() if old.get(k) != v]
            gone = [k for k in old if k not in cur]
            if put or gone:
                delta[name] = {"put": put, "del": gone}
        self.state = new
        self.rev += 1
        self._send({"type": "delta", "rev": self.rev, "at": iso(now), "changes": delta, **self.status()})

    def _send(self, msg: dict) -> None:
        for q in list(self.clients):
            if q.full():
                self.clients.discard(q)     # too slow: drop it, the browser reconnects to a fresh snapshot
                q.get_nowait()
                q.put_nowait(None)
            else:
                q.put_nowait(msg)

    def status(self) -> dict:
        return {"feeds": [{"name": f.name, "kind": f.kind, "state": f.state, "detail": f.detail,
                           "messages": f.messages, "updates": f.updates, "errors": f.errors,
                           "lastMessage": iso(f.last_message)} for f in self.feeds],
                "accuracy": self.accuracy(), "dbOk": self.db_ok}

    def snapshot(self) -> dict:
        return {"type": "snapshot", "rev": self.rev, "at": iso(utcnow()), "mode": self.s.app_mode,
                "airport": self.s.airport, "terminals": self.ref.terminals, "bufferMin": self.cfg.buffer_min,
                "airlines": {k: v["name"] for k, v in self.ref.airlines.items()},
                **{c: list(self.state[c].values()) for c in COLLECTIONS}, **self.status()}

    # --- loops ----------------------------------------------------------------------------------------------
    async def _plan_loop(self) -> None:
        last = utcnow()
        while True:
            await asyncio.sleep(TICK)
            if self.changed or (utcnow() - last).total_seconds() >= IDLE_REPLAN:
                try:
                    self.replan()
                except Exception:
                    log.exception("replan failed; keeping the previous plan")
                last = utcnow()

    async def _persist_loop(self) -> None:
        n = 0
        while True:
            await asyncio.sleep(5)
            await self._persist()
            n += 1
            if n % 720 == 1:        # hourly
                try:
                    await self.db.purge(utcnow() - timedelta(days=self.s.retention_days))
                except Exception:
                    log.exception("purge failed")

    async def _persist(self) -> None:
        ids, events = list(self.store.dirty), self.events
        self.store.dirty, self.events = set(), []
        try:
            await self.db.save_flights([self.store.flights[i] for i in ids if i in self.store.flights])
            await self.db.add_gate_events(events)
            self.db_ok = True
        except Exception:
            self.store.dirty |= set(ids)
            self.events = events + self.events
            if self.db_ok:
                log.exception("database write failed; will retry")
            self.db_ok = False

    async def _demo_closures(self, now: datetime) -> None:
        if not self.closures:
            hour = now.replace(minute=0, second=0, microsecond=0)
            for gate, a, b, why in (("521", 3, 5, "Simulated: ejector pit cleaning"),
                                    ("530", 4, 9, "Simulated: construction closure")):
                self.closures.append(await self.db.add_closure(
                    gate, hour + timedelta(hours=a), hour + timedelta(hours=b), why))
