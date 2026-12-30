import { useCallback, useEffect, useState } from "react";
import { Board, Conflicts, Detail, GateGrid, Sources } from "./components/Panels";
import Timeline from "./components/Timeline";
import { NO_FILTERS, narrows, type Filters } from "./filter";
import { useLive } from "./live";
import { hhmm, hhmmss, zoneLabel, type Zone } from "./time";

const VIEWS = ["Timeline", "Flights", "Gates", "Conflicts", "Sources"] as const;
type View = (typeof VIEWS)[number];
const saved = <T extends string>(k: string, d: T) => (localStorage.getItem(k) as T | null) ?? d;

export default function App() {
  const { world, online } = useLive();
  const [now, setNow] = useState(Date.now);
  const [zone, setZone] = useState<Zone>(() => saved<Zone>("zone", "America/New_York"));
  const [theme, setTheme] = useState(() => saved<"dark" | "light">("theme", "dark"));
  const [view, setView] = useState<View>("Timeline");
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const [sel, setSel] = useState<string | null>(null);
  const [focus, setFocus] = useState<{ id: string; n: number } | null>(null);
  const select = useCallback((id: string) => setSel(id), []);
  const set = (p: Partial<Filters>) => setFilters((f) => ({ ...f, ...p }));

  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(t); }, []);
  useEffect(() => localStorage.setItem("zone", zone), [zone]);
  useEffect(() => { localStorage.setItem("theme", theme); document.documentElement.dataset.theme = theme; }, [theme]);
  useEffect(() => {
    const f = (e: KeyboardEvent) => { if (e.key === "Escape") setSel(null); };
    addEventListener("keydown", f);
    return () => removeEventListener("keydown", f);
  }, []);

  if (!world) return <main className="boot"><h1>JFK Gates</h1><p>{online ? "Loading the gate plan" : "Connecting to the server"}</p></main>;

  const demo = world.mode === "demo";
  const minute = Math.floor(now / 15_000) * 15_000;
  const gates = [...world.gates.values()];
  const crit = [...world.conflicts.values()].filter((c) => c.severity === "critical").length;
  const active = world.terminals.filter((t) => t.active);
  const airlines = [...new Set([...world.flights.values()].filter((f) => f.airline && f.excluded !== "cargo").map((f) => f.airline!))]
    .map((a) => [a, world.airlines[a] ?? a] as const).sort((a, b) => a[1].localeCompare(b[1]));
  const feedsOn = world.feeds.filter((f) => f.state !== "disabled");
  const feedsBad = feedsOn.filter((f) => f.state !== "connected");

  return (
    <div className={`app ${demo ? "demo" : ""}`}>
      {demo && <div className="banner sim"><b>DEMO MODE</b> Every flight, tail number and gate shown here is simulated. Not real JFK traffic.</div>}
      {!online && <div className="banner off" role="alert">Connection lost. Showing the picture from {hhmm(world.at, zone)}. Reconnecting.</div>}
      {online && !demo && !feedsOn.length && <div className="banner off">No data source is configured, so the board is empty. Add FAA SWIM credentials to .env, or set APP_MODE=demo to try simulated data.</div>}
      {online && feedsBad.length > 0 && <div className="banner off" role="alert">{feedsBad.map((f) => f.name).join(", ")} not connected. Some flights may be missing or out of date.</div>}
      {online && !world.dbOk && <div className="banner off" role="alert">Database unavailable. The board is live, but changes are not being saved.</div>}
      <header className="top">
        <h1>JFK <span>Gates</span></h1>
        <nav>{VIEWS.map((v) => <button key={v} className={view === v ? "on" : ""} aria-current={view === v ? "page" : undefined} onClick={() => setView(v)}>{v}
          {v === "Conflicts" && world.conflicts.size > 0 && <em className={crit ? "critical" : ""}>{world.conflicts.size}</em>}</button>)}</nav>
        <dl className="stats">
          <div><dt>Occupied</dt><dd>{gates.filter((g) => g.state === "occupied").length}</dd></div>
          <div><dt>Free</dt><dd>{gates.filter((g) => g.state === "available").length}</dd></div>
          <div><dt>Closed</dt><dd>{gates.filter((g) => g.state === "closed").length}</dd></div>
        </dl>
        <div className="clock"><b>{hhmmss(now, zone)}</b>
          <div className="seg" role="group" aria-label="Time zone">
            <button className={zone === "UTC" ? "on" : ""} aria-pressed={zone === "UTC"} onClick={() => setZone("UTC")}>UTC</button>
            <button className={zone !== "UTC" ? "on" : ""} aria-pressed={zone !== "UTC"} onClick={() => setZone("America/New_York")}>{zoneLabel(now, "America/New_York")}</button>
          </div></div>
        <button className="theme" onClick={() => setTheme(theme === "dark" ? "light" : "dark")}>{theme === "dark" ? "Light" : "Dark"}</button>
      </header>
      {view !== "Sources" && <div className="filters">
        <div className="chips" role="group" aria-label="Terminals">
          <button className={!filters.terminals.length ? "on" : ""} aria-pressed={!filters.terminals.length} onClick={() => set({ terminals: [] })}>All terminals</button>
          {active.map((t) => { const on = filters.terminals.includes(t.id); return <button key={t.id} className={`${t.id} ${on ? "on" : ""}`} aria-pressed={on}
            onClick={() => set({ terminals: on ? filters.terminals.filter((x) => x !== t.id) : [...filters.terminals, t.id] })}>{t.id}</button>; })}
        </div>
        {view !== "Gates" && view !== "Conflicts" && <>
          <input type="search" placeholder="Flight, tail, city or gate" aria-label="Search flights" value={filters.query} onChange={(e) => set({ query: e.target.value })} />
          <select aria-label="Airline" value={filters.airline} onChange={(e) => set({ airline: e.target.value })}><option value="">All airlines</option>
            {airlines.map(([k, n]) => <option key={k} value={k}>{n} ({k})</option>)}</select>
          <select aria-label="Gate status" value={filters.gateStatus} onChange={(e) => set({ gateStatus: e.target.value as Filters["gateStatus"] })}>
            <option value="all">Any gate status</option><option value="confirmed">Confirmed gates</option><option value="predicted">Predicted gates</option></select>
          <label className="check"><input type="checkbox" checked={filters.conflictsOnly} onChange={(e) => set({ conflictsOnly: e.target.checked })} />Conflicts only</label>
        </>}
        {(narrows(filters) || filters.terminals.length > 0) && <button className="clear" onClick={() => setFilters(NO_FILTERS)}>Clear filters</button>}
      </div>}
      <main className={sel ? "with-detail" : ""}>
        <div className="view">
          {view === "Timeline" && <Timeline world={world} now={minute} zone={zone} filters={filters} selected={sel} focus={focus} onSelect={select} />}
          {view === "Flights" && <div className="boards">{(["A", "D"] as const).map((d) => <Board key={d} world={world} dir={d} zone={zone} filters={filters} now={minute} onSelect={select} />)}</div>}
          {view === "Gates" && <GateGrid world={world} zone={zone} filters={filters} onSelect={select} />}
          {view === "Conflicts" && <Conflicts world={world} zone={zone} filters={filters} onSelect={select} />}
          {view === "Sources" && <Sources world={world} zone={zone} />}
        </div>
        {sel && <Detail world={world} id={sel} zone={zone} onClose={() => setSel(null)}
          onShow={() => { setView("Timeline"); setFilters(NO_FILTERS); setFocus({ id: sel, n: Date.now() }); }} />}
      </main>
      <footer>Situational awareness only. Not for operational use.</footer>
    </div>
  );
}
