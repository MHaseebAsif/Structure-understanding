#!/bin/sh
set -eu

ROLE="${1:-web}"
cd /app
export PYTHONPATH=/app

echo "[entrypoint] waiting for Postgres (DATABASE_URL)..."
python scripts/wait_for_db.py

case "$ROLE" in
  web)
    echo "[entrypoint] applying migrations (aerich upgrade)..."
    aerich upgrade
    echo "[entrypoint] starting uvicorn (ENVIRONMENT=${ENVIRONMENT:-production})..."
    if [ "${ENVIRONMENT:-production}" = "development" ]; then
      exec uvicorn main:app --host 0.0.0.0 --port 8000 --reload
    fi
    exec uvicorn main:app --host 0.0.0.0 --port 8000
    ;;
  worker)
    echo "[entrypoint] starting Celery worker..."
    # Import package first so dotted task modules are registered.
    python -c "import tasks"
    exec celery -A tasks.celery_app:celery_app worker --loglevel=info
    ;;
  *)
    # Allow ad-hoc commands: docker compose run backend <cmd>
    exec "$@"
    ;;
esac
