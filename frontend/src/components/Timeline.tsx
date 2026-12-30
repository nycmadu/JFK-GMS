import { memo, useEffect, useMemo, useRef, useState } from "react";
import { lanes, narrows, stayMatches, type Filters } from "../filter";
import { HOUR, hhmm, hours, mmdd, type Zone } from "../time";
import type { Closure, Flight, Gate, Stay, World } from "../types";

const LANE = 32;
const SPAN = 24 * HOUR;
const BACK = 4 * HOUR;

interface Props {
  world: World; now: number; zone: Zone; filters: Filters; selected: string | null; focus: { id: string; n: number } | null;
  onSelect: (id: string) => void;
}

const tail = (f?: Flight | null) => f?.callsign.replace(/^[A-Z]{3}(?=\d)/, "") ?? "";

export function barTone(s: Stay, dep: Flight | undefined, now: number): string {
  if (Date.parse(s.end) <= now || dep?.status === "DEPARTED") return "gone";
  return Date.parse(s.start) <= now ? "here" : "due";
}

const Bar = memo(function Bar({ stay, arr, dep, x, w, lane, tone, bad, on, zone, onSelect }: {
  stay: Stay; arr?: Flight; dep?: Flight; x: number; w: number; lane: number; tone: string; bad: string; on: boolean; zone: Zone;
  onSelect: (id: string) => void;
}) {
  const predicted = stay.gateStatus === "predicted";
  const names = [arr?.callsign, dep?.callsign].filter(Boolean).join(" / ");
  const nums = arr && dep ? `${tail(arr)}/${tail(dep)}` : arr ? tail(arr) : `O/${tail(dep)}`;
  const label = `${names}, ${stay.gateStatus} gate, ${hhmm(stay.start, zone)} to ${hhmm(stay.end, zone)}`;
  return (
    <button type="button" className={`bar ${tone} ${stay.gateStatus} ${bad} ${on ? "on" : ""}`} title={label} aria-label={label}
      style={{ left: x, width: Math.max(w, 6), top: lane * LANE + 2 }} onClick={() => onSelect(stay.id)}>
      {w > 118 && <span className="end"><b>{arr?.origin ?? ""}</b><i>{arr && ":" + hhmm(stay.start, zone).slice(3)}</i></span>}
      {w > 44 && <span className="mid"><b>{w > 150 || w <= 118 ? stay.airline : ""} {nums}</b><i>{predicted ? "PRED " : ""}{stay.type ?? ""}</i></span>}
      {w > 118 && <span className="end r"><b>{dep?.destination ?? ""}</b><i>{dep && ":" + hhmm(stay.end, zone).slice(3)}</i></span>}
    </button>
  );
});

export default function Timeline({ world, now, zone, filters, selected, focus, onSelect }: Props) {
  const [zoom, setZoom] = useState<24 | 12 | 6>(12);
  const [room, setRoom] = useState(1200);
  const [shift, setShift] = useState(0);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const ro = new ResizeObserver(([e]) => setRoom(e.contentRect.width - 92));
    ro.observe(box.current!);
    return () => ro.disconnect();
  }, []);
  const pxHour = Math.max(room / zoom, 24);
  const base = Math.floor(now / (HOUR / 2)) * (HOUR / 2);
  const from = base - BACK + shift * HOUR, to = from + SPAN;
  const px = (t: number) => ((t - from) / HOUR) * pxHour;
  const width = 24 * pxHour;

  const scrollTo = (t: number) => {
    const el = box.current;
    if (el) el.scrollLeft = Math.max(0, px(t) - (el.clientWidth - 92) * 0.25);
  };
  useEffect(() => scrollTo(now), [pxHour, shift]); // eslint-disable-line

  useEffect(() => {
    if (!focus) return;
    const s = world.stays.get(focus.id);
    if (!s) return;
    const t = Date.parse(s.start);
    const want = t >= base - BACK && t < base - BACK + SPAN ? 0 : Math.round((t - base) / HOUR);
    if (want !== shift) setShift(want);
    requestAnimationFrame(() => {
      const bar = box.current?.querySelector<HTMLElement>(".bar.on");
      bar?.scrollIntoView({ block: "center", inline: "center" });
    });
  }, [focus]); // eslint-disable-line

  const bad = useMemo(() => {
    const m = new Map<string, string>();
    for (const c of world.conflicts.values()) for (const s of c.stays) if (m.get(s) !== "critical") m.set(s, c.severity);
    return m;
  }, [world.conflicts]);

  const groups = useMemo(() => {
    const inConflict = new Set(bad.keys());
    const byGate = new Map<string, Stay[]>();
    const loose: Stay[] = [];
    for (const s of world.stays.values()) {
      if (Date.parse(s.end) <= from || Date.parse(s.start) >= to || !stayMatches(s, world, filters, inConflict)) continue;
      if (!s.gate) loose.push(s);
      else byGate.set(s.gate, [...(byGate.get(s.gate) ?? []), s]);
    }
    const shut = new Map<string, Closure[]>();
    for (const c of world.closures.values()) shut.set(c.gate, [...(shut.get(c.gate) ?? []), c]);
    const hide = narrows(filters);
    const wanted = (t: string | null) => !filters.terminals.length || (t !== null && filters.terminals.includes(t));
    const terms = [...world.terminals.filter((t) => t.active), null].filter((t) => wanted(t?.id ?? null));
    const out = terms.map((t) => ({
      id: t?.id ?? "UNK", name: t?.name ?? "Terminal unknown", term: t,
      rows: [...world.gates.values()].filter((g) => g.terminal === (t?.id ?? null) && (!hide || byGate.has(g.id)))
        .sort((a, b) => a.label.localeCompare(b.label, "en", { numeric: true }))
        .map((g) => ({ gate: g as Gate | null, key: g.id, stays: byGate.get(g.id) ?? [], shut: shut.get(g.id) ?? [] })),
    }));
    const l = loose.filter((s) => wanted(s.terminal));
    if (l.length) out.push({ id: "NONE", name: "No gate assigned", term: null, rows: [{ gate: null, key: "none", stays: l, shut: [] }] });
    return out.filter((g) => g.rows.length);
  }, [world, filters, from, to, bad]);

  const nowX = px(now);
  return (
    <section className="timeline">
      <div className="tl-tools">
        <div className="seg" role="group" aria-label="Move the 24-hour window">
          <button onClick={() => setShift(shift - 6)} disabled={shift <= -6}>−6 h</button>
          <button onClick={() => { setShift(0); scrollTo(now); }}>Now</button>
          <button onClick={() => setShift(shift + 6)} disabled={shift >= 6}>+6 h</button>
        </div>
        <span className="window">{mmdd(from, zone)} {hhmm(from, zone)} to {mmdd(to, zone)} {hhmm(to, zone)}</span>
        <div className="seg" role="group" aria-label="Zoom">
          {([24, 12, 6] as const).map((h) => <button key={h} className={zoom === h ? "on" : ""} aria-pressed={zoom === h} onClick={() => setZoom(h)}>{h} h</button>)}
        </div>
        <ul className="legend" aria-label="Legend">
          <li><i className="sw here confirmed" />At gate</li><li><i className="sw due confirmed" />Due, gate confirmed</li>
          <li><i className="sw due predicted" />Gate predicted</li><li><i className="sw gone confirmed" />Left</li>
          <li><i className="sw due confirmed critical" />Conflict</li><li><i className="sw shut" />Closed</li>
        </ul>
      </div>
      <div className="tl-box" ref={box} tabIndex={0} aria-label="Gate timeline">
        <div className="tl-inner" style={{ width: width + 92 }}>
          <div className="axis">
            <div className="corner">Gate</div>
            {hours(from, to).filter((t) => pxHour > 50 || (t / HOUR) % 2 === 0).map((t) => (
              <span key={t} className="tick" style={{ left: 92 + px(t) }}><b>{hhmm(t, zone)}</b><i>{mmdd(t, zone)}</i></span>
            ))}
            {nowX >= 0 && nowX <= width && <span className="nowtag" style={{ left: 92 + nowX }}>{hhmm(now, zone)}</span>}
          </div>
          {groups.map((g) => (
            <div key={g.id} className="group">
              <div className={`ghead ${g.id}`}><span>{g.name}
                {g.term && !g.term.verified && <em title={g.term.note}>Gate list unverified</em>}</span></div>
              {g.rows.map((r) => {
                const lane = lanes(r.stays), n = Math.max(1, ...[...lane.values()].map((v) => v + 1));
                return (
                  <div key={r.key} className="row" style={{ height: n * LANE + 1, "--hour": `${pxHour}px`, "--off": `${92 + px(Math.ceil(from / HOUR) * HOUR)}px` } as React.CSSProperties}>
                    <div className={`gate ${g.id} ${r.gate?.state ?? ""}`} title={r.gate?.placeholder ? "Placeholder: real gate number not known" : r.gate?.learned ? "Reported by a feed, not in the gate list" : undefined}>
                      {r.gate?.label ?? "—"}{r.gate?.learned && <sup>+</sup>}</div>
                    <div className="track" style={{ width }}>
                      {r.shut.filter((c) => Date.parse(c.end) > from && Date.parse(c.start) < to).map((c) => {
                        const a = Math.max(0, px(Date.parse(c.start)));
                        return <div key={c.id} className="closure" title={c.reason} style={{ left: a, width: Math.min(width, px(Date.parse(c.end))) - a }}>{c.reason}</div>;
                      })}
                      {r.stays.map((s) => {
                        const arr = s.arr ? world.flights.get(s.arr) : undefined, dep = s.dep ? world.flights.get(s.dep) : undefined;
                        const a = Math.max(0, px(Date.parse(s.start))), b = Math.min(width, px(Date.parse(s.end)));
                        return <Bar key={s.id} stay={s} arr={arr} dep={dep} x={a} w={b - a} lane={lane.get(s.id)!} zone={zone}
                          tone={barTone(s, dep, now)} bad={bad.get(s.id) ?? ""} on={selected === s.id} onSelect={onSelect} />;
                      })}
                    </div>
                  </div>
                );
              })}
            </div>
          ))}
          {!groups.length && <p className="empty">No gates match these filters.</p>}
          {nowX >= 0 && nowX <= width && <div className="nowline" style={{ left: 92 + nowX }} />}
        </div>
      </div>
    </section>
  );
}
