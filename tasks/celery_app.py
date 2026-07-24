from celery import Celery

from config.settings import get_settings

settings = get_settings()

celery_app = Celery("leadforge")

celery_app.conf.update(
    broker_url=settings.REDIS_URL,
    result_backend=settings.REDIS_URL,
    task_track_started=True,
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    imports=("tasks.pipeline_tasks", "tasks.email_tasks"),
)

# Inline execution only for the pytest environment — real workers stay async.
if settings.ENVIRONMENT in {"test", "testing"}:
    celery_app.conf.task_always_eager = True
    celery_app.conf.task_eager_propagates = True
