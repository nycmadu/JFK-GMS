export type GateStatus = "confirmed" | "predicted" | "unassigned";

export interface Flight {
  id: string; callsign: string; direction: "A" | "D"; airline: string | null; airlineName: string | null;
  flightNo: string | null; origin: string | null; destination: string | null; registration: string | null;
  type: string | null; runway: string | null;
  status: "SCHEDULED" | "ENROUTE" | "LANDED" | "AT_GATE" | "TAXI_OUT" | "DEPARTED" | "CANCELLED";
  gateTime: string | null; gateBasis: "actual" | "estimated" | "scheduled" | "derived";
  schedGate: string | null; estGate: string | null; actGate: string | null;
  estRunway: string | null; actRunway: string | null; originOff: string | null;
  gate: string | null; terminal: string | null; gateStatus: GateStatus; gateSource: string | null; gateRaw: string | null;
  stayId: string | null; excluded: string | null; sources: Record<string, string>;
  surface: { lat: number; lon: number; speed: number | null; at: string } | null;
  simulated: boolean; lastSeen: string;
}
export interface Stay {
  id: string; gate: string | null; terminal: string | null; start: string; end: string;
  arr: string | null; dep: string | null; link: "registration" | "gate" | "inferred" | null;
  gateStatus: GateStatus; gateSource: string | null; score: number | null; reasons: string[];
  type: string | null; registration: string | null; airline: string | null;
}
export interface Gate {
  id: string; label: string; terminal: string | null; placeholder: boolean; learned: boolean; maxSize: string | null;
  state: "occupied" | "available" | "closed"; certain: boolean; current: string[]; next: string | null; until: string | null;
}
export interface Conflict {
  id: string; type: string; severity: "critical" | "warning"; gate: string | null; stays: string[];
  start: string; end: string; message: string;
}
export interface Closure { id: number; gate: string; start: string; end: string; reason: string }
export interface Terminal { id: string; name: string; active: boolean; verified: boolean; note: string }
export interface Feed {
  name: string; kind: "swim" | "supplemental" | "demo"; state: "disabled" | "connecting" | "connected" | "error";
  detail: string | null; messages: number; updates: number; errors: number; lastMessage: string | null;
}
export interface Accuracy {
  evaluated: number; gateCorrect: number; terminalCorrect: number;
  gateRate: number | null; terminalRate: number | null; simulated: boolean;
}
interface Collections {
  flights: Flight[]; stays: Stay[]; gates: Gate[]; conflicts: Conflict[]; closures: Closure[];
}
export interface Status { feeds: Feed[]; accuracy: Accuracy; dbOk: boolean }
export interface Snapshot extends Collections, Status {
  type: "snapshot"; rev: number; at: string; mode: "live" | "demo"; airport: string;
  terminals: Terminal[]; bufferMin: number; airlines: Record<string, string>;
}
export type Changes = { [K in keyof Collections]?: { put: Collections[K]; del: string[] } };
export interface Delta extends Status { type: "delta"; rev: number; at: string; changes: Changes }

export interface World extends Status {
  rev: number; at: string; mode: "live" | "demo"; airport: string; terminals: Terminal[]; bufferMin: number;
  airlines: Record<string, string>;
  flights: Map<string, Flight>; stays: Map<string, Stay>; gates: Map<string, Gate>;
  conflicts: Map<string, Conflict>; closures: Map<string, Closure>;
}
