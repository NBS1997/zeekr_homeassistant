"""Route normalisation from a trip's GPS trackpoints.

The owner trackpoint endpoint returns a trip's GPS points. The envelope and the
per-point field names vary between firmware/library versions, so extraction is
tolerant. We expose an ordered list of ``{lat, lon, time?, speed?}`` plus a
GeoJSON ``LineString`` (whose coordinates are ``[lon, lat]``) that Home
Assistant map / path cards can render.
"""

from __future__ import annotations

# Cap a route's exposed points so a long drive still fits an entity attribute
# (HA caps attributes at 16 KB). The full set is returned by the service
# response regardless of this.
DEFAULT_MAX_ROUTE_POINTS = 240

_LAT_KEYS = ("latitude", "lat", "gpsLat", "wgsLat")
_LON_KEYS = ("longitude", "lon", "lng", "gpsLon", "wgsLon")
_TIME_KEYS = ("time", "gpsTime", "reportTime", "timestamp")
_SPEED_KEYS = ("speed", "gpsSpeed", "vehicleSpeed")
_ROW_KEYS = ("list", "data", "trackPoints", "trackpoints", "points")


def _num(value: object) -> float | None:
    """Coerce to float, or None if missing/non-numeric."""
    if value is None:
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _first(mapping: dict, keys: tuple[str, ...]) -> object:
    """First present (not-None) value among keys, else None."""
    for key in keys:
        value = mapping.get(key)
        if value is not None:
            return value
    return None


def _point(tp: object) -> tuple[float, float] | None:
    """(lat, lon) from a trackpoint dict or an [lat, lon] pair, else None."""
    if isinstance(tp, (list, tuple)) and len(tp) >= 2:
        lat, lon = _num(tp[0]), _num(tp[1])
        return (lat, lon) if lat is not None and lon is not None else None
    if not isinstance(tp, dict):
        return None
    lat = _num(_first(tp, _LAT_KEYS))
    lon = _num(_first(tp, _LON_KEYS))
    return (lat, lon) if lat is not None and lon is not None else None


def _raw_points(raw: object) -> list:
    """Pull the ordered trackpoint rows out of the endpoint's data block."""
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in _ROW_KEYS:
            rows = raw.get(key)
            if isinstance(rows, list) and rows:
                return rows
    return []


def _point_time(tp: object) -> int | None:
    if not isinstance(tp, dict):
        return None
    value = _first(tp, _TIME_KEYS)
    if value is None:
        return None
    try:
        return int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return None


def normalize_route(raw: object) -> list[dict]:
    """Ordered ``[{lat, lon, time?, speed?}]`` from a trackpoints response."""
    points: list[dict] = []
    for tp in _raw_points(raw):
        pair = _point(tp)
        if pair is None:
            continue
        entry: dict = {"lat": round(pair[0], 6), "lon": round(pair[1], 6)}
        when = _point_time(tp)
        if when is not None:
            entry["time"] = when
        speed = _num(_first(tp, _SPEED_KEYS)) if isinstance(tp, dict) else None
        if speed is not None:
            entry["speed"] = speed
        points.append(entry)
    return points


def to_geojson(points: list[dict]) -> dict:
    """GeoJSON LineString (``[lon, lat]`` order) for a list of ``{lat, lon}``."""
    coords = [
        [p["lon"], p["lat"]] for p in points if "lat" in p and "lon" in p
    ]
    return {"type": "LineString", "coordinates": coords}


def downsample(
    points: list, max_points: int = DEFAULT_MAX_ROUTE_POINTS
) -> list:
    """Evenly thin a point list to at most max_points, keeping first and last."""
    n = len(points)
    if n <= max_points or max_points < 2:
        return list(points)
    step = (n - 1) / (max_points - 1)
    keep = sorted({round(i * step) for i in range(max_points)})
    return [points[i] for i in keep]
