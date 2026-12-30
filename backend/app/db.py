"""PostgreSQL persistence. The live picture is held in memory; the database makes it survive a restart
and keeps the gate history that predictions learn from. Simulated rows are keyed apart from real ones."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import Boolean, DateTime, Float, Index, String, UniqueConstraint, delete, select
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .domain import Flight, utcnow
from .planner import Closure

TZ = DateTime(timezone=True)


class Base(DeclarativeBase):
    pass


class FlightRow(Base):
    __tablename__ = "flights"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    simulated: Mapped[bool] = mapped_column(Boolean, primary_key=True)
    callsign: Mapped[str] = mapped_column(String(16))
    direction: Mapped[str] = mapped_column(String(1))
    ref_time: Mapped[datetime] = mapped_column(TZ)
    data: Mapped[dict] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(TZ)
    __table_args__ = (Index("ix_flights_sim_ref", "simulated", "ref_time"),)


class GateEventRow(Base):
    """A gate confirmed for a flight, with what we had predicted beforehand (null = no prediction)."""
    __tablename__ = "gate_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    simulated: Mapped[bool] = mapped_column(Boolean)
    flight_id: Mapped[str] = mapped_column(String(64))
    callsign: Mapped[str] = mapped_column(String(16))
    gate_id: Mapped[str] = mapped_column(String(16))
    gate_label: Mapped[str] = mapped_column(String(8))
    terminal: Mapped[str | None] = mapped_column(String(4))
    source: Mapped[str] = mapped_column(String(32))
    confirmed_at: Mapped[datetime] = mapped_column(TZ)
    predicted_gate: Mapped[str | None] = mapped_column(String(16))
    predicted_terminal: Mapped[str | None] = mapped_column(String(4))
    score: Mapped[float | None] = mapped_column(Float)
    __table_args__ = (UniqueConstraint("simulated", "flight_id", "gate_id"),
                      Index("ix_gate_events_sim_at", "simulated", "confirmed_at"))


class ClosureRow(Base):
    __tablename__ = "gate_closures"
    id: Mapped[int] = mapped_column(primary_key=True)
    simulated: Mapped[bool] = mapped_column(Boolean)
    gate_id: Mapped[str] = mapped_column(String(16))
    start_at: Mapped[datetime] = mapped_column(TZ)
    end_at: Mapped[datetime] = mapped_column(TZ)
    reason: Mapped[str] = mapped_column(String(200))


def _batches(rows: list[dict], n: int = 500):
    """PostgreSQL allows 32767 parameters in one statement."""
    return (rows[i:i + n] for i in range(0, len(rows), n))


class Database:
    def __init__(self, url: str, simulated: bool):
        self.engine = create_async_engine(url, pool_pre_ping=True, hide_parameters=True)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)
        self.sim = simulated

    async def close(self) -> None:
        await self.engine.dispose()

    async def ping(self) -> None:
        async with self.session() as s:
            await s.execute(select(1))

    async def load_flights(self, since: datetime) -> list[Flight]:
        async with self.session() as s:
            q = select(FlightRow.data).where(FlightRow.simulated == self.sim, FlightRow.ref_time >= since)
            return [Flight.from_json(d) for d in (await s.scalars(q)).all()]

    async def save_flights(self, flights: list[Flight]) -> None:
        rows = [{"id": f.id, "simulated": self.sim, "callsign": f.callsign, "direction": f.direction,
                 "ref_time": f.ref_time() or f.last_seen, "data": f.to_json(), "updated_at": utcnow()}
                for f in flights]
        async with self.session.begin() as s:
            for part in _batches(rows):
                q = insert(FlightRow).values(part)
                await s.execute(q.on_conflict_do_update(
                    index_elements=["id", "simulated"],
                    set_={k: q.excluded[k] for k in ("ref_time", "data", "updated_at")}))

    async def add_gate_events(self, events: list[dict]) -> None:
        async with self.session.begin() as s:
            for part in _batches(events):
                q = insert(GateEventRow).values([{"simulated": self.sim, **e} for e in part])
                await s.execute(q.on_conflict_do_nothing())

    async def gate_events(self) -> list[GateEventRow]:
        async with self.session() as s:
            q = select(GateEventRow).where(GateEventRow.simulated == self.sim).order_by(GateEventRow.confirmed_at)
            return list((await s.scalars(q)).all())

    async def closures(self, now: datetime) -> list[Closure]:
        async with self.session() as s:
            q = select(ClosureRow).where(ClosureRow.simulated == self.sim, ClosureRow.end_at > now - timedelta(hours=24))
            return [Closure(r.id, r.gate_id, r.start_at, r.end_at, r.reason) for r in (await s.scalars(q)).all()]

    async def add_closure(self, gate: str, start: datetime, end: datetime, reason: str) -> Closure:
        async with self.session.begin() as s:
            r = ClosureRow(simulated=self.sim, gate_id=gate, start_at=start, end_at=end, reason=reason)
            s.add(r)
            await s.flush()
            return Closure(r.id, gate, start, end, reason)

    async def delete_closure(self, cid: int) -> bool:
        async with self.session.begin() as s:
            q = delete(ClosureRow).where(ClosureRow.id == cid, ClosureRow.simulated == self.sim)
            return (await s.execute(q)).rowcount > 0

    async def purge(self, before: datetime) -> None:
        async with self.session.begin() as s:
            await s.execute(delete(FlightRow).where(FlightRow.ref_time < before))
            await s.execute(delete(GateEventRow).where(GateEventRow.confirmed_at < before))
            await s.execute(delete(ClosureRow).where(ClosureRow.end_at < before))
