from celery import Celery
from app.core.config import get_settings

settings = get_settings()
celery_app = Celery(
    "tomatox",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["app.workers.dispatch"],
)
celery_app.conf.update(
    task_track_started=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
)
celery_app.conf.beat_schedule = {
    "poll-dispatch-outbox": {
        "task": "app.workers.dispatch.dispatch_pending",
        "schedule": 2.0,
    },
    "expire-dispatch-offers": {
        "task": "app.workers.dispatch.expire_offers",
        "schedule": 5.0,
    },
}
