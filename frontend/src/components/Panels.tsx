import { useMemo, useState } from "react";
import { flightMatches, narrows, type Filters } from "../filter";
import { duration, hhmm, mmdd, minutesBetween, type Zone } from "../time";
import type { Conflict, Flight, World } from "../types";

export const STATUS: Record<Flight["status"], string> = {
  SCHEDULED: "Scheduled", ENROUTE: "En route", LANDED: "Landed", AT_GATE: "Arrived", TAXI_OUT: "Taxiing out",
  DEPARTED: "Departed", CANCELLED: "Cancelled",
};
export const TYPES: Record<string, string> = {
  OVERLAP: "Overlap", BUFFER: "Short gap", CLOSURE: "Gate closed", SIZE: "Aircraft too large",
  TIGHT_TURN: "Tight turnaround", SOURCE_MISMATCH: "Sources disagree",
};

export function GateTag({ f, w }: { f: Pick<Flight, "gate" | "gateStatus" | "gateSource">; w: World }) {
  if (!f.gate) return <span className="gtag none">No gate</span>;
  const label = w.gates.get(f.gate)?.label ?? f.gate;
  return (
    <span className={`gtag ${f.gateStatus}`} title={f.gateStatus === "confirmed" ? `Reported by ${f.gateSource}` : "Predicted, not reported by any source"}>
      {label}<small>{f.gateStatus === "confirmed" ? (w.mode === "demo" ? "simulated" : "confirmed") : "predicted"}</small></span>
  );
}

export function Board({ world, dir, zone, filters, now, onSelect }: {
  world: World; dir: "A" | "D"; zone: Zone; filters: Filters; now: number; onSelect: (id: string) => void;
}) {
  const [past, setPast] = useState(false);
  const inConflict = useMemo(() => new Set([...world.conflicts.values()].flatMap((c) => c.stays)), [world.conflicts]);
  const list = useMemo(() => [...world.flights.values()].filter((f) =>
    f.direction === dir && (f.excluded === null || f.excluded === "cancelled") && flightMatches(f, filters)
    && (!filters.terminals.length || (f.terminal && filters.terminals.includes(f.terminal)))
    && (filters.gateStatus === "all" || f.gateStatus === filters.gateStatus)
    && (!filters.conflictsOnly || (f.stayId && inConflict.has(f.stayId)))
    && (past || !(f.gateTime ?? f.schedGate) || Date.parse((f.actRunway ?? f.gateTime ?? f.schedGate)!) > now - 30 * 60_000),
  ).sort((a, b) => (a.gateTime ?? "").localeCompare(b.gateTime ?? "")), [world, dir, filters, past, inConflict, Math.floor(now / 60_000)]);
  const shown = list.slice(0, 300);
  const A = dir === "A";
  return (
    <section className="board">
      <header><h2>{A ? "Arrivals" : "Departures"} <span>{list.length}</span></h2>
        <label className="check"><input type="checkbox" checked={past} onChange={(e) => setPast(e.target.checked)} />Show earlier flights</label></header>
      <div className="scroll"><table>
        <thead><tr><th>Flight</th><th>{A ? "From" : "To"}</th><th>Aircraft</th><th>Gate</th><th className="n">Sched</th>
          <th className="n">Est</th><th className="n">Actual</th><th className="n">{A ? "On" : "Off"} runway</th><th>Status</th></tr></thead>
        <tbody>{shown.map((f) => {
          const late = f.schedGate && f.gateTime ? minutesBetween(f.schedGate, f.gateTime) : 0;
          return (
            <tr key={f.id} onClick={() => f.stayId && onSelect(f.stayId)} className={f.status === "CANCELLED" ? "cx" : ""}>
              <td><button className="link" disabled={!f.stayId} onClick={(e) => { e.stopPropagation(); onSelect(f.stayId!); }}><b>{f.callsign}</b></button><small>{f.airlineName}</small></td>
              <td><b>{(A ? f.origin : f.destination) ?? "—"}</b></td>
              <td>{f.type ?? "—"}<small>{f.registration}</small></td>
              <td><GateTag f={f} w={world} />{f.stayId && inConflict.has(f.stayId) && <span className="warn" title="In conflict">!</span>}</td>
              <td className="n">{hhmm(f.schedGate, zone)}</td>
              <td className="n">{f.actGate ? "" : <>{hhmm(f.gateTime, zone)}{late > 4 && <small className="late">+{late}</small>}{f.gateBasis === "derived" && <small title="Runway time plus or minus a taxi allowance">calc.</small>}</>}</td>
              <td className="n">{f.actGate ? <>{hhmm(f.actGate, zone)}{late > 4 && <small className="late">+{late}</small>}</> : ""}</td>
              <td className="n">{f.actRunway ? hhmm(f.actRunway, zone) : <span className="dim">{hhmm(f.estRunway, zone)}</span>}</td>
              <td><span className={`st ${f.status}`}>{STATUS[f.status]}</span></td>
            </tr>);
        })}</tbody></table>
        {!list.length && <p className="empty">No flights to show.{narrows(filters) || filters.terminals.length ? " Try clearing the filters." : ""}</p>}
        {list.length > shown.length && <p className="empty">First {shown.length} of {list.length}. Filter to see the rest.</p>}
      </div>
    </section>
  );
}

export function GateGrid({ world, zone, filters, onSelect }: { world: World; zone: Zone; filters: Filters; onSelect: (id: string) => void }) {
  const terms = [...world.terminals.filter((t) => t.active), null]
    .filter((t) => !filters.terminals.length || (t && filters.terminals.includes(t.id)));
  return (
    <section className="grid-view">{terms.map((t) => {
      const gates = [...world.gates.values()].filter((g) => g.terminal === (t?.id ?? null))
        .sort((a, b) => a.label.localeCompare(b.label, "en", { numeric: true }));
      if (!gates.length) return null;
      const free = gates.filter((g) => g.state === "available").length;
      return (
        <div key={t?.id ?? "unk"} className="tcard"><h2>{t?.name ?? "Terminal unknown"} <span>{free} of {gates.length} free</span></h2>
          {t && !t.verified && <p className="note">{t.note}</p>}
          <ul>{gates.map((g) => {
            const s = world.stays.get(g.current[0] ?? g.next ?? "");
            const who = s && [s.arr, s.dep].map((i) => i && world.flights.get(i)?.callsign).filter(Boolean).join(" / ");
            const word = g.state === "occupied" ? (g.certain ? "Occupied" : "Likely occupied") : g.state === "closed" ? "Closed" : "Free";
            return (
              <li key={g.id}><button className={`gcell ${g.state} ${g.certain ? "" : "unsure"}`} disabled={!s} onClick={() => s && onSelect(s.id)}>
                <b>{g.label}{g.current.length > 1 && <em>×{g.current.length}</em>}</b><span>{word}{g.until && ` until ${hhmm(g.until, zone)}`}</span>
                <small>{who ? (g.current.length ? who : `Next ${who}`) : "Nothing due"}</small></button></li>);
          })}</ul></div>);
    })}</section>
  );
}

export function Conflicts({ world, zone, filters, onSelect }: { world: World; zone: Zone; filters: Filters; onSelect: (id: string) => void }) {
  const list = [...world.conflicts.values()].filter((c) => {
    if (!filters.terminals.length) return true;
    const t = c.gate ? world.gates.get(c.gate)?.terminal : world.stays.get(c.stays[0])?.terminal;
    return !!t && filters.terminals.includes(t);
  }).sort((a, b) => Number(b.severity === "critical") - Number(a.severity === "critical") || a.start.localeCompare(b.start));
  return (
    <section className="conflicts"><h2>Conflicts <span>{list.length}</span></h2>
      {!list.length && <p className="empty">No gate conflicts. Checked against a {world.bufferMin}-minute gap between aircraft.</p>}
      <ul>{list.map((c: Conflict) => (
        <li key={c.id}><button className={c.severity} onClick={() => onSelect(c.stays[0])}>
          <b>{TYPES[c.type] ?? c.type}</b><time>{mmdd(c.start, zone)} {hhmm(c.start, zone)}</time><span>{c.message}</span></button></li>))}
      </ul></section>
  );
}

const SRC: Record<string, string> = { schedGate: "sched_gate", estGate: "est_gate", actGate: "act_gate", estRunway: "est_runway", actRunway: "act_runway", originOff: "origin_off" };

function Leg({ f, zone, w }: { f: Flight; zone: Zone; w: World }) {
  const A = f.direction === "A";
  const rows: [string, keyof Flight & keyof typeof SRC][] = [
    ...(A ? [["Left origin", "originOff"] as [string, "originOff"]] : []),
    [A ? "Scheduled in" : "Scheduled out", "schedGate"], [A ? "Estimated in" : "Estimated out", "estGate"], [A ? "Actual in" : "Actual out", "actGate"],
    [A ? "Estimated landing" : "Estimated takeoff", "estRunway"], [A ? "Landed" : "Took off", "actRunway"]];
  return (
    <div className="leg"><h3>{A ? "Arrives" : "Departs"} <b>{f.callsign}</b> <span className={`st ${f.status}`}>{STATUS[f.status]}</span></h3>
      <p>{f.airlineName ?? f.airline ?? "Unknown airline"}{f.flightNo && `, ${f.flightNo}`}. {f.origin ?? "?"} to {f.destination ?? "?"}{f.runway && `, runway ${f.runway}`}.</p>
      <p><GateTag f={f} w={w} />{f.gateStatus === "confirmed" && <small> from {f.gateSource}{f.gateRaw !== w.gates.get(f.gate!)?.label && `, reported as “${f.gateRaw}”`}</small>}</p>
      <dl>{rows.filter(([, k]) => f[k]).map(([n, k]) => <div key={k}><dt>{n}</dt><dd>{hhmm(f[k] as string, zone)}</dd><dd className="dim">{f.sources[SRC[k]]}</dd></div>)}</dl>
      {f.surface && <p className="dim">On surface radar at {hhmm(f.surface.at, zone)}{f.surface.speed != null && `, ${f.surface.speed} kt`}.</p>}
    </div>
  );
}

const LINK = {
  registration: "Same tail number on both flights.", gate: "Linked because both flights have the same confirmed gate.",
  inferred: "Guessed from airline, type and time. The aircraft may be different.",
};

export function Detail({ world, id, zone, onClose, onShow }: { world: World; id: string; zone: Zone; onClose: () => void; onShow: () => void }) {
  const s = world.stays.get(id);
  if (!s) return <aside className="detail"><header><h2>No longer listed</h2><button onClick={onClose}>Close</button></header><p>This flight has changed or left the 36-hour window.</p></aside>;
  const arr = s.arr ? world.flights.get(s.arr) : null, dep = s.dep ? world.flights.get(s.dep) : null;
  const issues = [...world.conflicts.values()].filter((c) => c.stays.includes(id));
  return (
    <aside className="detail" aria-label="Flight details">
      <header><h2>{s.gate ? `Gate ${world.gates.get(s.gate)?.label}` : "No gate"}</h2><button onClick={onShow}>Show on timeline</button><button onClick={onClose}>Close</button></header>
      {world.mode === "demo" && <p className="simnote">Simulated flight</p>}
      <p className="big">{hhmm(s.start, zone)} to {hhmm(s.end, zone)} <span>{duration(minutesBetween(s.start, s.end))} at gate</span></p>
      <p>{[s.type, s.registration].filter(Boolean).join(", ") || "Aircraft not known"}{!arr && ". Inbound flight not known, start time is nominal"}{!dep && ". Onward flight not known, end time is nominal"}.</p>
      {s.link && <p className="dim">{LINK[s.link]}</p>}
      {issues.map((c) => <p key={c.id} className={`issue ${c.severity}`}><b>{TYPES[c.type]}.</b> {c.message}</p>)}
      {s.gateStatus !== "confirmed" && <div className="why"><h3>{s.gateStatus === "predicted" ? <>Why this gate <span>score {Math.round((s.score ?? 0) * 100)}/100</span></> : "Why no gate"}</h3>
        <ul>{s.reasons.map((r) => <li key={r}>{r}</li>)}</ul></div>}
      {arr && <Leg f={arr} zone={zone} w={world} />}{dep && <Leg f={dep} zone={zone} w={world} />}
    </aside>
  );
}

export function Sources({ world, zone }: { world: World; zone: Zone }) {
  const a = world.accuracy;
  const carries: Record<string, string> = {
    STDDS: "Departure gates, taxi and takeoff times, surface radar", TFMS: "Schedules, airline gate times, landing estimates",
    TFDM: "Surface departure times and runways, where the airport has TFDM", SFDPS: "Tail numbers, aircraft types, runway times",
    AEROAPI: "Arrival and departure gates, times, tail numbers", DEMO: "Invented flights for testing",
  };
  return (
    <section className="sources"><h2>Data sources</h2>
      <table><thead><tr><th>Source</th><th>Provides</th><th>State</th><th className="n">Messages</th><th className="n">JFK updates</th><th className="n">Errors</th><th className="n">Last heard</th></tr></thead>
        <tbody>{world.feeds.map((f) => <tr key={f.name}><td><b>{f.name}</b></td><td>{carries[f.name] ?? "Flights and gates from your configured API"}</td>
          <td><span className={`feed ${f.state}`}>{f.state === "disabled" ? "Not configured" : f.state}</span>{f.detail && <small>{f.detail}</small>}</td>
          <td className="n">{f.messages.toLocaleString()}</td><td className="n">{f.updates.toLocaleString()}</td><td className="n">{f.errors}</td><td className="n">{hhmm(f.lastMessage, zone)}</td></tr>)}</tbody></table>
      <h2>Prediction record</h2>
      {a.evaluated ? <p>Of {a.evaluated.toLocaleString()} predictions later checked against a {a.simulated ? "simulated" : "confirmed"} gate, <b>{Math.round(a.gateRate! * 100)}%</b> had the right gate and <b>{Math.round(a.terminalRate! * 100)}%</b> the right terminal.{a.simulated && " This is demo data and says nothing about real accuracy."}</p>
        : <p>No predictions have been checked yet. Each one is scored when a source reports the real gate.</p>}
      <h2>Gate lists</h2>
      <ul className="tnotes">{world.terminals.map((t) => <li key={t.id}><b>{t.name}</b> <span className={t.active ? "" : "dim"}>{!t.active ? t.note.replace(/\.$/, "") : t.verified ? "Gate list verified" : "Gate list unverified"}.</span> {t.active ? t.note : ""}</li>)}</ul>
    </section>
  );
}
