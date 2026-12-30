# JFK Gate Management System

A live gate board for John F. Kennedy International Airport: who is at each gate, who is due, where the
conflicts are, and a prediction for every flight whose gate nobody has announced yet. It is fed by FAA SWIM
over Solace, with optional flight and gate APIs alongside.

> Situational awareness only. Not certified, not authoritative, not for operational use.

![Timeline in demo mode](docs/timeline.png)

## Try it (no credentials needed)

```bash
cp .env.example .env
sed -i "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$(openssl rand -hex 24)/" .env
docker compose up -d --build
```

Open <http://localhost:8080>. The sample `.env` starts in **demo mode**: every flight is invented, a banner says
so on every screen, flight numbers start at 9000 and tail numbers start with `SIM`.

To go live, set `APP_MODE=live`, fill in the SWIM credentials, and run `docker compose up -d`. The two modes keep
separate records, and a live server refuses simulated updates.

## Read this before relying on it

**FAA SWIM barely covers gates.** Of the four feeds, only STDDS tower departure messages name a gate, only for
departures, and only when the tower's system fills it in. No SWIM feed names an arrival gate. On SWIM alone
most gates will be predictions. For real gate coverage add AeroAPI or another source
([docs/DATA_SOURCES.md](docs/DATA_SOURCES.md)).

**Most gate lists are unverified.** Terminal 5 (501 to 530) comes from a real gate chart. The lists for Terminals
1, 4 and 8 are best effort, and Terminal 6, which opened in December 2026, uses placeholders. The screen says so.
Correct them in `backend/app/data/gates.json`, then rebuild. A gate reported by a feed is added automatically.

**You need your own SWIM subscription** from the [FAA SCDS portal](https://portal.swim.faa.gov), and its data comes with
conditions on redistribution and blocked aircraft. Do not put a live board on the open internet.

## What it does

| | |
|---|---|
| **Timeline** | 24-hour window per gate; 24, 12 or 6 hours on screen; moves up to 6 hours either way. Click a bar for every time and its source |
| **Flights** | Arrivals and departures with scheduled, estimated and actual times |
| **Gates** | Occupied, likely occupied, free or closed, and until when |
| **Conflicts** | Overlaps, gaps under 15 minutes, closed gates, oversize aircraft, impossible turnarounds, sources that disagree |
| **Sources** | Feed health and how often past predictions were right |

Filter by terminal, airline, flight, tail, city, gate status or conflicts. Switch between UTC and New York time, and
dark or light. Changes arrive over a WebSocket; the page never needs refreshing.

### Confirmed and predicted

A gate is **confirmed** only when a source reported it, and the source is named. Everything else is **predicted**:
hollow, hatched and dashed, never solid. The prediction explains itself and carries a score, which ranks how much
history supports it and is not a probability. Bars that link an arrival to a departure say whether they share a tail
number or the link is a guess.

## How it fits together

```
SWIM (STDDS, TFMS, TFDM, SFDPS) ─ Solace ─┐
AeroAPI / any JSON API ─ polling ─────────┼─> fusion ─> planner ─> WebSocket ─> React
POST /api/ingest/flights ─ push ──────────┘      │  link, assign, check conflicts
                                             PostgreSQL
```

| Path | |
|---|---|
| `backend/app/ingest/` | Solace consumer, SWIM parsers, supplemental APIs, demo generator |
| `backend/app/fusion.py` | One record per flight leg from many partial messages |
| `backend/app/planner.py` | Turnarounds, gate assignment, prediction, conflicts |
| `backend/app/service.py`, `main.py` | Live state, persistence, HTTP and WebSocket API |
| `frontend/src/` | React and TypeScript interface |

More: [deployment on Ubuntu, EC2 and Cloudflare Tunnel](docs/DEPLOYMENT.md),
[data sources and API](docs/DATA_SOURCES.md), [development](docs/DEVELOPMENT.md).

Message formats were learned from [SwimReader](https://github.com/yanjz124/SwimReader) (GPL-3.0). No code was copied.
