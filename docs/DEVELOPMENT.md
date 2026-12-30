# Development

```bash
docker run -d --name gms-dev-db -e POSTGRES_USER=gms -e POSTGRES_PASSWORD=gms -p 5432:5432 postgres:17-alpine

cd backend && python3 -m venv .venv && . .venv/bin/activate && pip install -e '.[dev]'
alembic upgrade head
APP_MODE=demo uvicorn app.main:app --reload       # API docs: http://localhost:8000/api/docs

cd frontend && npm ci && npm run dev              # http://localhost:5173
```

## Tests

```bash
cd backend && ruff check . && pytest              # parsers, fusion, planning
docker exec gms-dev-db createdb -U gms gmstest
TEST_DATABASE_URL=postgresql+asyncpg://gms:gms@localhost:5432/gmstest pytest tests/test_app.py
cd frontend && npm test && npm run build
```

`tests/test_app.py` drops and recreates its tables, so give it its own database.

`tests/test_solace.py` runs the SWIM consumer against a real broker:

```bash
docker run -d --name solace -p 55555:55555 -p 8081:8080 --shm-size=1g --ulimit nofile=2448:20000 \
  -e username_admin_globalaccesslevel=admin -e username_admin_password=admin \
  -e system_scaling_maxconnectioncount=100 solace/solace-pubsub-standard:10.10.1
SOLACE_TEST_HOST=tcp://localhost:55555 pytest tests/test_solace.py
```

## Rules to keep

- Only a source that reported a gate can make it confirmed. Anything inferred is predicted.
- `FlightStore.apply` is the one gate between simulated and real data. Everything goes through it.
- Do not commit captured SWIM messages. Write fixtures by hand.
- Schema change: edit `app/db.py`, then `alembic revision --autogenerate -m "what changed"`.
