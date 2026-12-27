from math import asin, cos, radians, sin, sqrt
from datetime import datetime, timedelta, timezone


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    lat1, lng1, lat2, lng2 = map(radians, (lat1, lng1, lat2, lng2))
    dlat = lat2 - lat1
    dlng = lng2 - lng1
    a = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlng / 2) ** 2
    return 6371.0 * 2 * asin(sqrt(a))


def estimate_eta(distance_km: float, speed_kmh: float = 25.0) -> dict:
    effective_speed = max(speed_kmh, 15.0)
    minutes = distance_km / effective_speed * 60
    return {
        "estimated_distance_km": round(distance_km, 3),
        "estimated_travel_minutes": round(minutes, 1),
        "estimate_type": "straight_line",
        "eta": (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat(),
    }
