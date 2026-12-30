export type Zone = "UTC" | "America/New_York";
export const HOUR = 3_600_000;

const cache = new Map<string, Intl.DateTimeFormat>();
function fmt(zone: Zone, key: string, opts: Intl.DateTimeFormatOptions) {
  const k = zone + key;
  let f = cache.get(k);
  if (!f) cache.set(k, (f = new Intl.DateTimeFormat("en-US", { timeZone: zone, hourCycle: "h23", ...opts })));
  return f;
}
export const hhmm = (t: number | string | null | undefined, z: Zone) =>
  t == null ? "--:--" : fmt(z, "hm", { hour: "2-digit", minute: "2-digit" }).format(new Date(t));
export const hhmmss = (t: number, z: Zone) =>
  fmt(z, "hms", { hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(t);
export const mmdd = (t: number | string, z: Zone) => fmt(z, "d", { month: "short", day: "numeric" }).format(new Date(t));
export const zoneLabel = (t: number, z: Zone) =>
  z === "UTC" ? "UTC" : fmt(z, "tz", { timeZoneName: "short" }).formatToParts(t).find((p) => p.type === "timeZoneName")!.value;

/** Whole hours in [from, to). Both zones sit on whole-hour offsets, so UTC hours line up. */
export function hours(from: number, to: number): number[] {
  const out = [];
  for (let t = Math.ceil(from / HOUR) * HOUR; t < to; t += HOUR) out.push(t);
  return out;
}
export const minutesBetween = (a: string, b: string) => Math.round((Date.parse(b) - Date.parse(a)) / 60_000);
export const duration = (min: number) => (min < 60 ? `${min} min` : `${Math.floor(min / 60)} h ${String(min % 60).padStart(2, "0")}`);
