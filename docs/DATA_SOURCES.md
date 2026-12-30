# Data sources

## FAA SWIM

Each feed is a separate SCDS subscription with its own host, VPN, user, password and queue. Copy all five from the
portal. A feed with a blank `*_USER` is off.

| Feed | Used for | Gate? |
|---|---|---|
| STDDS | Tower departure events: parking gate, taxi start, takeoff, runway. ASDE-X surface positions | **Yes**, departures only, sometimes blank |
| TFMS | Schedule, airline out/off/on/in times, landing and takeoff estimates, cancellations | No, gate *times* only |
| SFDPS | Tail number, aircraft type, runway times | No |
| TFDM | Off-block, takeoff estimate, runway. Only if the FAA publishes TFDM for JFK | No. It gives a ramp *spot*, which is not a gate and is not shown as one |

Start with STDDS and TFMS. Add SFDPS for tail numbers, which are what make turnaround links certain.

**One consumer per queue.** Solace hands each message to a single consumer. A second live copy on the same queue
silently takes half the data. Use demo mode on your laptop, or get a second subscription.

When sources disagree, the higher one wins: push, supplemental, AeroAPI, STDDS, TFDM, TFMS, SFDPS. A lower source
takes over a time if the higher one has said nothing about it for 30 minutes. Gates never switch that way; the
disagreement is raised as a conflict instead.

Things worth knowing:

- STDDS taxi start stands in for gate-out only until a better source reports it. It runs a few minutes late.
- A time marked *calc.* is a runway time plus or minus `TAXI_IN_MINUTES` or `TAXI_OUT_MINUTES`.
- A flight past its estimate with nothing reported is treated as late and keeps holding its gate.
- TFMS gives airline out/in times without saying whether they are actual. They are shown as actual only once the
  flight status shows it has moved and the time has passed.

### Blocked aircraft (LADD)

If your use requires honouring the FAA's LADD list, point `LADD_FILE` at a file in `config/`
(`/config/ladd.csv` inside the container). Matching callsigns and tail numbers are dropped on arrival and never stored
from then on. The app does not download the list; keep it current yourself and restart after changing it.

## FlightAware AeroAPI

Set `AEROAPI_KEY`. This is the quickest way to get real arrival and departure gates. Billing is per result page: at the
default 600 seconds and up to 4 pages a poll, that is up to 576 pages a day. Check your plan first.

## Any other JSON API

Set `SUPPLEMENTAL_URL`, a `SUPPLEMENTAL_NAME` to show on screen, and an auth header if needed. Without a mapping file the
response must look like `{"flights": [{...}]}` with the field names below. To adapt another shape, copy
`config/supplemental-mapping.example.json` to `config/mapping.json`, edit the paths, and set
`SUPPLEMENTAL_MAPPING_FILE=/config/mapping.json`.

## Pushing data in

Set `INGEST_API_KEY`, then:

```bash
curl -X POST http://localhost:8080/api/ingest/flights -H "X-API-Key: $KEY" -H 'Content-Type: application/json' -d '
{"flights": [{"callsign": "B6123", "origin": "KMCO", "destination": "KJFK",
              "gate": "512", "terminal": "5", "est_gate": "2026-12-30T16:05:00Z"}]}'
```

| Field | |
|---|---|
| `callsign`, `origin`, `destination` | Required. ICAO or IATA flight numbers; one end must be JFK |
| `gate`, `terminal` | A gate sent here is shown as **confirmed**, so send only real ones |
| `sched_gate`, `est_gate`, `act_gate` | In time for arrivals, out time for departures (ISO 8601; UTC if no zone) |
| `est_runway`, `act_runway`, `runway` | Landing or takeoff |
| `registration`, `aircraft_type`, `cancelled`, `id`, `updated_at` | Optional |

Demo mode refuses pushes, so real and simulated data cannot mix.

## Gate closures

```bash
curl -X POST http://localhost:8080/api/closures -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"gate": "521", "start": "2026-12-30T15:30:00Z", "end": "2026-12-30T17:30:00Z", "reason": "Ejector pit cleaning"}'
curl -X DELETE http://localhost:8080/api/closures/1 -H "X-API-Key: $KEY"
```

`gate` is the `id` from `GET /api/gates`. It is the number on the wall, except in Terminals 1 and 8, which share
numbers: `T1-7A`, `T8-7`.

## Reading

`GET /api/snapshot`, `/api/flights?direction=A&airline=JBU&terminal=T5&q=123`, `/api/flights/{id}`, `/api/gates`,
`/api/stays`, `/api/conflicts`, `/api/closures`, `/api/feeds`, `/api/health`. `WS /api/ws` sends one `snapshot`, then a
`delta` for each change. Every flight carries `gateStatus`, `gateSource` and `simulated`.

## How gates are predicted

1. Link arrivals to departures: same tail number, then same confirmed gate, then airline, type and time.
2. Place confirmed gates.
3. For the rest, in time order, take the airline's terminals. The file `airlines.json` supplies these until ten
   confirmed gates for that airline show where it really parks.
4. Drop gates that are busy, closed or too small, with 15 minutes clear either side.
5. Rank what is left by how often this flight, then this airline, used each gate. Keep the previous answer unless
   something beats it clearly.
6. No free gate means no gate: the flight goes to **No gate assigned** rather than being double-booked.

Each prediction is scored once the real gate arrives. The Sources page shows the result.
