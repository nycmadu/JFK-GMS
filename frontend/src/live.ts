import { useEffect, useState } from "react";
import type { Delta, Snapshot, World } from "./types";

const COLLECTIONS = ["flights", "stays", "gates", "conflicts", "closures"] as const;

export function fromSnapshot(s: Snapshot): World {
  const { type: _type, ...rest } = s;
  const maps = Object.fromEntries(
    COLLECTIONS.map((c) => [c, new Map((s[c] as { id: string | number }[]).map((x) => [String(x.id), x]))]),
  );
  return { ...rest, ...maps } as unknown as World;
}

/** Null when a revision was missed: the caller must fetch a new snapshot. */
export function applyDelta(w: World, d: Delta): World | null {
  if (d.rev <= w.rev) return w;
  if (d.rev !== w.rev + 1) return null;
  const next = { ...w, rev: d.rev, at: d.at, feeds: d.feeds, accuracy: d.accuracy, dbOk: d.dbOk };
  for (const c of COLLECTIONS) {
    const ch = d.changes[c];
    if (!ch) continue;
    const m = new Map(w[c] as Map<string, unknown>);
    for (const id of ch.del) m.delete(id);
    for (const x of ch.put as { id: string | number }[]) m.set(String(x.id), x);
    (next as Record<string, unknown>)[c] = m;
  }
  return next;
}

export function useLive(): { world: World | null; online: boolean } {
  const [world, setWorld] = useState<World | null>(null);
  const [online, setOnline] = useState(false);
  useEffect(() => {
    let sock: WebSocket, retry: number, watchdog: number, wait = 1000, closed = false;
    let cur: World | null = null;
    const connect = () => {
      sock = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/ws`);
      const mine = sock;
      // The server speaks at least every 15 s, so a longer silence is a dead link (tunnels drop quietly).
      const alive = () => {
        clearTimeout(watchdog);
        watchdog = window.setTimeout(() => mine.close(), 45_000);
      };
      alive();
      sock.onmessage = (e) => {
        alive();
        const msg = JSON.parse(e.data) as Snapshot | Delta;
        if (msg.type === "snapshot") cur = fromSnapshot(msg);
        else if (cur) {
          const next = applyDelta(cur, msg);
          if (!next) return mine.close();
          cur = next;
        }
        wait = 1000;
        setOnline(true);
        setWorld(cur);
      };
      sock.onclose = () => {
        clearTimeout(watchdog);
        if (closed) return;
        setOnline(false);
        retry = window.setTimeout(connect, wait);
        wait = Math.min(wait * 2, 30_000);
      };
    };
    connect();
    return () => {
      closed = true;
      clearTimeout(retry);
      clearTimeout(watchdog);
      sock.close();
    };
  }, []);
  return { world, online };
}
