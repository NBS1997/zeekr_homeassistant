"""Places & dwell analysis derived from the journey log.

Pure functions over the journey trip list. The car "dwells" at the END
location of a trip from that trip's end time until the START of the next trip;
grouping those end locations into places and summing the gaps tells you where
the car spends time and for how long — no GPS trackpoints required, so this
works off the same owner-pulled journey data the Journey Log sensor uses.

Coordinate field names vary between firmware/library versions, so `_point`
tries several conventions and falls back to an embedded ``trackPoints`` array;
when none are present the trip is skipped and the analysis simply yields fewer
places rather than failing.
"""

from __future__ import annotations

from math import asin, cos, radians, sin, sqrt

# Trip end-points within this many metres of a place's centroid are treated as
# the same place (home, work, the shops). ~150 m tolerates GPS scatter and big
# car parks without merging genuinely distinct nearby stops.
DEFAULT_PLACE_RADIUS_M = 150.0
_EARTH_RADIUS_M = 6_371_000.0


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres between two lat/lon points."""
    rlat1, rlat2 = radians(lat1), radians(lat2)
    dlat = radians(lat2 - lat1)
    dlon = radians(lon2 - lon1)
    a = sin(dlat / 2) ** 2 + cos(rlat1) * cos(rlat2) * sin(dlon / 2) ** 2
    return 2 * _EARTH_RADIUS_M * asin(sqrt(a))


def _num(value: object) -> float | None:
    """Coerce a value to float, or None if it is missing/non-numeric."""
    if value is None:
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _point(trip: dict, which: str) -> tuple[float, float] | None:
    """Return (lat, lon) for the 'start' or 'end' of a trip, or None.

    Tolerant of field names: ``<which>Latitude``/``<which>Longitude``, the
    shorter ``<which>Lat``/``<which>Lon``(/``Lng``), or the first/last entry of
    an embedded ``trackPoints`` array.
    """
    if not isinstance(trip, dict):
        return None
    for lat_key, lon_key in (
        (f"{which}Latitude", f"{which}Longitude"),
        (f"{which}Lat", f"{which}Lon"),
        (f"{which}Lat", f"{which}Lng"),
        (f"{which}GpsLat", f"{which}GpsLon"),
    ):
        lat = _num(trip.get(lat_key))
        lon = _num(trip.get(lon_key))
        if lat is not None and lon is not None:
            return (lat, lon)
    points = trip.get("trackPoints")
    if isinstance(points, list) and points:
        pt = points[0] if which == "start" else points[-1]
        if isinstance(pt, dict):
            lat = _num(pt.get("latitude") or pt.get("lat"))
            lon = _num(pt.get("longitude") or pt.get("lon") or pt.get("lng"))
            if lat is not None and lon is not None:
                return (lat, lon)
    return None


def _time(trip: dict, which: str) -> int | None:
    """Epoch-milliseconds for the 'start'/'end' of a trip, or None."""
    if not isinstance(trip, dict):
        return None
    value = trip.get(f"{which}Time")
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def compute_places(
    trips: object, radius_m: float = DEFAULT_PLACE_RADIUS_M
) -> list[dict]:
    """Cluster trip end-points into places and sum dwell time at each.

    The car dwells at trip[i]'s end location from ``trip[i].endTime`` until
    ``trip[i+1].startTime``. Returns one dict per place, most total dwell
    first::

        {lat, lon, visits, total_dwell_min, avg_dwell_min, last_arrival_ms}

    An empty or non-list input, or trips without coordinates, yield ``[]``.
    """
    if not isinstance(trips, list):
        return []
    ordered = sorted(
        (
            t
            for t in trips
            if isinstance(t, dict) and _time(t, "start") is not None
        ),
        key=lambda t: _time(t, "start") or 0,
    )
    clusters: list[dict] = []

    def _assign(lat: float, lon: float) -> dict:
        for cluster in clusters:
            clat = cluster["_sum_lat"] / cluster["_n"]
            clon = cluster["_sum_lon"] / cluster["_n"]
            if _haversine_m(clat, clon, lat, lon) <= radius_m:
                return cluster
        cluster = {
            "_sum_lat": 0.0,
            "_sum_lon": 0.0,
            "_n": 0,
            "visits": 0,
            "_dwell_ms": 0,
            "last_arrival_ms": None,
        }
        clusters.append(cluster)
        return cluster

    for i, trip in enumerate(ordered):
        point = _point(trip, "end")
        end_ms = _time(trip, "end")
        if point is None or end_ms is None:
            continue
        lat, lon = point
        cluster = _assign(lat, lon)
        cluster["_sum_lat"] += lat
        cluster["_sum_lon"] += lon
        cluster["_n"] += 1
        cluster["visits"] += 1
        if (
            cluster["last_arrival_ms"] is None
            or end_ms > cluster["last_arrival_ms"]
        ):
            cluster["last_arrival_ms"] = end_ms
        # Dwell lasts until the next trip departs (the final/most-recent stop
        # is still in progress, so it contributes a visit but no closed dwell).
        if i + 1 < len(ordered):
            next_start = _time(ordered[i + 1], "start")
            if next_start is not None and next_start > end_ms:
                cluster["_dwell_ms"] += next_start - end_ms

    places: list[dict] = []
    for cluster in clusters:
        if cluster["_n"] == 0:
            continue
        total_min = round(cluster["_dwell_ms"] / 60000, 1)
        visits = cluster["visits"]
        places.append(
            {
                "lat": round(cluster["_sum_lat"] / cluster["_n"], 5),
                "lon": round(cluster["_sum_lon"] / cluster["_n"], 5),
                "visits": visits,
                "total_dwell_min": total_min,
                "avg_dwell_min": round(total_min / visits, 1) if visits else 0.0,
                "last_arrival_ms": cluster["last_arrival_ms"],
            }
        )
    places.sort(key=lambda p: p["total_dwell_min"], reverse=True)
    return places
