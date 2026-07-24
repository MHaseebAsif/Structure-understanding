# LeadForge Backend

FastAPI + Celery + LangGraph backend for LeadForge (Python 3.11).

## Quick start (Docker — recommended)

From a clean clone:

```bash
cp .env.example .env
docker compose up --build
```

That brings up **db** (Postgres/pgvector), **redis**, **backend** (API on `:8000`), and **celery_worker** on the `leadforge-net` bridge network.

- Health: `curl http://localhost:8000/health`
- API docs: http://localhost:8000/docs
- Migrations run automatically in `docker-entrypoint.sh` via `aerich upgrade`

`DATABASE_URL` / `REDIS_URL` in `.env` use Docker service names (`db`, `redis`), never `localhost`.

### Useful commands

```bash
docker compose ps
docker compose logs -f backend celery_worker
docker compose down          # keep volumes
docker compose down -v       # wipe DB/Redis volumes (clean slate)
```

### Integration tests (isolated stack)

```bash
docker compose -f docker-compose.test.yml up -d --wait
# Windows PowerShell:
$env:LEADFORGE_TEST_COMPOSE=1
pytest tests/test_integration.py -v
```

Test Postgres is on host port `5433`, Redis on `6380`, so it can run beside the dev stack.

## Local (non-Docker) development

Only if you intentionally run against host Postgres/Redis:

```bash
py -3.11 -m venv .venv
source .venv/bin/activate   # Windows: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
# Point DATABASE_URL/REDIS_URL at reachable hosts, then:
uvicorn main:app --reload
```
