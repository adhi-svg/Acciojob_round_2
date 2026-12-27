import asyncio
import json
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Order, User
from app.security.auth import get_current_user, require_order_access
from app.services.redis_service import get_redis

router = APIRouter(prefix="/api/orders", tags=["tracking"])


@router.get("/{order_id}/track")
async def track_order(
    order_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    require_order_access(order, user)

    async def event_stream():
        redis = get_redis()
        last_id = "0-0"
        try:
            while True:
                try:
                    entries = redis.xread({f"tomatox:tracking:{order_id}": last_id},
                                          count=20, block=1000)
                    if entries:
                        for _, rows in entries:
                            for stream_id, data in rows:
                                last_id = stream_id
                                yield f"data: {json.dumps(data)}\n\n"
                    else:
                        yield ": keep-alive\n\n"
                except Exception:
                    yield ": tracking temporarily unavailable\n\n"
                await asyncio.sleep(0.5)
        except asyncio.CancelledError:
            return

    return StreamingResponse(event_stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
