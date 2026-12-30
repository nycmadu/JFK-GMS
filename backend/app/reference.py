"""Gate inventory, airlines and airport codes."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

DATA = Path(__file__).parent / "data"
_GATE_RE = re.compile(r"^[A-Z]{0,2}\d{1,3}[A-Z]?$")

WIDEBODY = re.compile(r"^(A30|A31[0]|A33|A34|A35|A38|B74|B76|B77|B78|MD11|DC10|IL96|A3ST)")


def is_widebody(ac_type: str | None) -> bool | None:
    return bool(WIDEBODY.match(ac_type)) if ac_type else None


@dataclass(slots=True)
class Gate:
    id: str
    label: str
    terminal: str | None
    max_size: str | None = None
    placeholder: bool = False
    learned: bool = False     # reported by a feed but not in the inventory


class Reference:
    def __init__(self, data_dir: Path = DATA):
        inv = json.loads((data_dir / "gates.json").read_text())
        self.airlines: dict[str, dict] = json.loads((data_dir / "airlines.json").read_text())["airlines"]
        self.airports: dict[str, str] = json.loads((data_dir / "airports.json").read_text())
        self.iata_airlines = {a["iata"]: k for k, a in self.airlines.items()}
        self.terminals = [{k: v for k, v in t.items() if k not in ("gates", "aliases")} for t in inv["terminals"]]
        self.active = [t["id"] for t in inv["terminals"] if t["active"]]
        self._aliases = {t["id"]: t.get("aliases", {}) for t in inv["terminals"]}
        self.gates: dict[str, Gate] = {}
        for t in inv["terminals"]:
            for g in t["gates"] if t["active"] else []:
                if g["id"] in self.gates:
                    raise ValueError(f"duplicate gate id {g['id']}")
                self.gates[g["id"]] = Gate(g["id"], g["label"], t["id"], g.get("max_size"), g.get("placeholder", False))

    # --- airlines / airports -------------------------------------------------
    def airline_terminals(self, airline: str | None) -> list[str]:
        return [t for t in self.airlines.get(airline or "", {}).get("terminals", []) if t in self.active]

    def is_cargo(self, airline: str | None) -> bool:
        return bool(self.airlines.get(airline or "", {}).get("cargo"))

    def icao_callsign(self, ident: str) -> str:
        """B6123 -> JBU123. ICAO callsigns pass through."""
        ident = re.sub(r"[\s-]", "", ident.upper())
        if re.match(r"^[A-Z]{3}\d", ident):
            return ident
        m = re.match(r"^([A-Z\d]{2})0*(\d{1,4}[A-Z]?)$", ident)
        if m and m[1] in self.iata_airlines:
            return self.iata_airlines[m[1]] + m[2]
        return ident

    def display_airport(self, icao: str | None) -> str | None:
        if not icao:
            return None
        if icao in self.airports:
            return self.airports[icao]
        return icao[1:] if len(icao) == 4 and icao[0] == "K" else icao

    # --- gates ---------------------------------------------------------------
    @staticmethod
    def clean_gate(raw: str | None) -> str | None:
        """Normalise a reported gate, or None when it is not a gate at all (TBD, RAMP, blank)."""
        s = re.sub(r"\s|^GATE", "", (raw or "").upper())
        s = re.sub(r"^([A-Z]*)0+(?=\d)", r"\1", s)
        return s if _GATE_RE.match(s) else None

    def resolve_gate(self, raw: str | None, airline: str | None = None, terminal: str | None = None) -> Gate | None:
        """Map a reported gate to the inventory. A gate we do not know is added rather than
        dropped or forced onto a different one: the feed outranks our list."""
        label = self.clean_gate(raw)
        if not label:
            return None
        if terminal:
            t = terminal.upper().replace("TERMINAL", "").strip()
            terminal = t if t.startswith("T") else f"T{t}"
            if terminal not in self.active:
                terminal = None
        usual = [terminal] if terminal else self.airline_terminals(airline)
        matches = [g for g in self.gates.values() if g.label == label]
        for t in usual:
            for g in matches:
                if g.terminal == t:
                    return g
            if alias := self._aliases.get(t, {}).get(label):
                return self.gates[alias]
        # Bare numbers repeat between terminals, so only a lettered or 3-digit label can stand alone.
        distinctive = not label.isdigit() or len(label) == 3
        if len(matches) == 1 and (distinctive or matches[0].terminal is None) and not terminal:
            return matches[0]
        return self._learn(label, terminal, usual)

    def _learn(self, label: str, terminal: str | None, usual: list[str]) -> Gate:
        if not terminal and len(label) == 3 and label.isdigit() and f"T{label[0]}" in self.active:
            terminal = f"T{label[0]}"
        terminal = terminal or (usual[0] if len(usual) == 1 else None)
        gid = label if len(label) == 3 and label.isdigit() else f"{terminal or 'UNK'}-{label}"
        if gid in self.gates:
            return self.gates[gid]
        g = self.gates[gid] = Gate(gid, label, terminal, learned=True)
        # A real gate number retires one of the terminal's placeholders.
        spare = next((p.id for p in reversed(self.gates.values()) if p.placeholder and p.terminal == terminal), None)
        if spare:
            del self.gates[spare]
        return g
