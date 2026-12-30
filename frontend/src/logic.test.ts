import { expect, test } from "vitest";
import { barTone } from "./components/Timeline";
import { NO_FILTERS, flightMatches, lanes, stayMatches } from "./filter";
import { applyDelta, fromSnapshot } from "./live";
import { hhmm, hours, zoneLabel } from "./time";
import type { Delta, Flight, Snapshot, Stay } from "./types";

const flight = (p: Partial<Flight>) => ({ id: "f", callsign: "JBU123", flightNo: "B6 123", airline: "JBU", origin: "MCO", destination: "JFK", ...p }) as Flight;
const stay = (p: Partial<Stay>) => ({ id: "s", start: "2026-12-30T10:00:00Z", end: "2026-12-30T11:00:00Z", arr: "f", dep: null, gateStatus: "confirmed", ...p }) as Stay;
const snap = (p: Partial<Snapshot> = {}) => fromSnapshot({ type: "snapshot", rev: 5, flights: [flight({})], stays: [], gates: [], conflicts: [], closures: [], ...p } as Snapshot);
const delta = (rev: number, changes: Delta["changes"]) => ({ type: "delta", rev, at: "", feeds: [], accuracy: {}, dbOk: true, changes }) as unknown as Delta;

test("the same instant reads correctly in UTC and New York, across daylight saving", () => {
  expect(hhmm("2026-12-30T05:16:00Z", "UTC")).toBe("05:16");
  expect(hhmm("2026-12-30T05:16:00Z", "America/New_York")).toBe("00:16");
  expect(hhmm("2026-08-27T09:16:00Z", "America/New_York")).toBe("05:16");
  expect(zoneLabel(Date.parse("2026-08-27T00:00:00Z"), "America/New_York")).toBe("EDT");
  expect(hhmm(null, "UTC")).toBe("--:--");
});
test("a 24-hour window has 24 ticks", () => expect(hours(1_800_000, 1_800_000 + 86_400_000)).toHaveLength(24));

test("deltas add, replace and delete", () => {
  const w = snap();
  const n = applyDelta(w, delta(6, { flights: { put: [flight({ id: "g" })], del: ["f"] } }))!;
  expect([...n.flights.keys()]).toEqual(["g"]);
  expect([...w.flights.keys()]).toEqual(["f"]);
});
test("a missed revision asks for a new snapshot and a repeated one is ignored", () => {
  const w = snap();
  expect(applyDelta(w, delta(8, {}))).toBeNull();
  expect(applyDelta(w, delta(5, {}))).toBe(w);
});

test("search ignores spaces and covers flight number and city", () => {
  for (const query of ["b6123", "JBU 123", "mco"]) expect(flightMatches(flight({}), { ...NO_FILTERS, query })).toBe(true);
  expect(flightMatches(flight({}), { ...NO_FILTERS, query: "DAL" })).toBe(false);
});
test("gate status and conflict filters", () => {
  const w = snap(), s = stay({});
  expect(stayMatches(s, w, { ...NO_FILTERS, gateStatus: "predicted" }, new Set())).toBe(false);
  expect(stayMatches(s, w, { ...NO_FILTERS, conflictsOnly: true }, new Set())).toBe(false);
  expect(stayMatches(s, w, { ...NO_FILTERS, conflictsOnly: true }, new Set(["s"]))).toBe(true);
});

test("overlapping stays get separate lanes", () => {
  const l = lanes([stay({ id: "a" }), stay({ id: "b", start: "2026-12-30T10:30:00Z", end: "2026-12-30T12:00:00Z" }), stay({ id: "c", start: "2026-12-30T11:00:00Z" })]);
  expect([l.get("a"), l.get("b"), l.get("c")]).toEqual([0, 1, 0]);
});
test("bar tone follows the clock", () => {
  const at = (h: string) => barTone(stay({}), undefined, Date.parse(`2026-12-30T${h}Z`));
  expect([at("09:00:00"), at("10:30:00"), at("11:00:00")]).toEqual(["due", "here", "gone"]);
});
