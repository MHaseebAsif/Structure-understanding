import importlib.util
import sys
from pathlib import Path

_DIR = Path(__file__).resolve().parent


def _load(filename: str, module_name: str):
    path = _DIR / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load task module from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


_load("celery_app.py", "tasks.celery_app")
_pipeline_tasks = _load("pipeline.tasks.py", "tasks.pipeline_tasks")
_email_tasks = _load("email.tasks.py", "tasks.email_tasks")

run_pipeline = _pipeline_tasks.run_pipeline
send_otp_email = _email_tasks.send_otp_email
celery_app = sys.modules["tasks.celery_app"].celery_app

__all__ = ["run_pipeline", "send_otp_email", "celery_app"]
