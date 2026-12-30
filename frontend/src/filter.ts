import type { Flight, Stay, World } from "./types";

export interface Filters {
  terminals: string[]; airline: string; query: string; gateStatus: "all" | "confirmed" | "predicted"; conflictsOnly: boolean;
}
export const NO_FILTERS: Filters = { terminals: [], airline: "", query: "", gateStatus: "all", conflictsOnly: false };

const squash = (s: string) => s.toUpperCase().replace(/\s+/g, "");

export function flightMatches(f: Flight, flt: Filters): boolean {
  if (flt.airline && f.airline !== flt.airline) return false;
  if (!flt.query) return true;
  const q = squash(flt.query);
  return [f.callsign, f.flightNo, f.registration, f.origin, f.destination, f.type, f.gate].some((v) => v && squash(v).includes(q));
}

/** Everything except the terminal test, which decides rows rather than bars. */
export function stayMatches(s: Stay, w: World, flt: Filters, inConflict: Set<string>): boolean {
  if (flt.gateStatus !== "all" && s.gateStatus !== flt.gateStatus) return false;
  if (flt.conflictsOnly && !inConflict.has(s.id)) return false;
  if (!flt.airline && !flt.query) return true;
  return [s.arr, s.dep].some((id) => { const f = id && w.flights.get(id); return !!f && flightMatches(f, flt); });
}

export const narrows = (f: Filters) => !!(f.airline || f.query || f.gateStatus !== "all" || f.conflictsOnly);

/** Lanes so overlapping bars on one gate are all visible instead of stacked on top of each other. */
export function lanes(stays: Stay[]): Map<string, number> {
  const ends: number[] = [], out = new Map<string, number>();
  for (const s of [...stays].sort((a, b) => a.start.localeCompare(b.start))) {
    const t = Date.parse(s.start);
    let i = ends.findIndex((e) => e <= t);
    if (i < 0) i = ends.length;
    ends[i] = Date.parse(s.end);
    out.set(s.id, i);
  }
  return out;
}
