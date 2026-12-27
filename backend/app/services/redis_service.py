from redis import Redis
from app.core.config import get_settings


def get_redis() -> Redis:
    return Redis.from_url(get_settings().redis_url, decode_responses=True)


def publish_order_event(order_id: str, event: dict) -> None:
    redis = get_redis()
    try:
        redis.xadd(f"tomatox:tracking:{order_id}", event, maxlen=1000)
    except Exception:
        return
