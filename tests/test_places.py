"""Tests for the places / dwell analysis (pure functions over trips)."""

from custom_components.zeekr_ev.places import _haversine_m, compute_places

_T0 = 1_700_000_000_000
_MIN = 60_000


def _trip(start_min, dur_min, lat, lon):
    """A trip starting/ending at a time offset, ending at (lat, lon)."""
    return {
        "tripId": f"{start_min}-{lat}",
        "startTime": _T0 + start_min * _MIN,
        "endTime": _T0 + (start_min + dur_min) * _MIN,
        "startLatitude": lat,
        "startLongitude": lon,
        "endLatitude": lat,
        "endLongitude": lon,
    }


def test_compute_places_clusters_and_dwell():
    """Repeated end-points merge into one place; gaps become dwell time."""
    trips = [
        _trip(0, 10, -37.8000, 144.9000),     # A ends at P1 (end = 10 min)
        _trip(70, 10, -37.9000, 145.0000),    # B ends at P2 (dwell P1 = 60 min)
        _trip(200, 10, -37.8001, 144.9001),   # C ends ~14 m from P1 (dwell P2=120)
    ]
    places = compute_places(trips)

    assert len(places) == 2
    # Most total dwell first: P2 had a 120-min gap, P1 had 60.
    assert places[0]["total_dwell_min"] == 120.0
    assert places[0]["visits"] == 1
    assert places[1]["total_dwell_min"] == 60.0
    assert places[1]["visits"] == 2           # A and C clustered together
    assert places[1]["avg_dwell_min"] == 30.0


def test_compute_places_reads_trackpoints():
    """Coordinates can come from an embedded trackPoints array."""
    trips = [
        {
            "tripId": 1,
            "startTime": _T0,
            "endTime": _T0 + 10 * _MIN,
            "trackPoints": [
                {"latitude": -37.80, "longitude": 144.90},
                {"latitude": -37.81, "longitude": 144.91},
            ],
        },
        {
            "tripId": 2,
            "startTime": _T0 + 40 * _MIN,
            "endTime": _T0 + 50 * _MIN,
            "trackPoints": [
                {"latitude": -37.81, "longitude": 144.91},
                {"latitude": -37.80, "longitude": 144.90},
            ],
        },
    ]
    places = compute_places(trips)
    # Trip 1 ends at its last trackpoint; dwell 30 min until trip 2 departs.
    assert places[0]["total_dwell_min"] == 30.0


def test_compute_places_handles_empty_and_bad_input():
    assert compute_places([]) == []
    assert compute_places(None) == []
    assert compute_places("nope") == []
    # A trip without coordinates contributes no place.
    assert compute_places([{"startTime": _T0, "endTime": _T0 + 1}]) == []


def test_haversine_known_distance():
    # ~111 km per degree of latitude; 0.1 deg is ~11.1 km.
    assert 11_000 < _haversine_m(0.0, 0.0, 0.1, 0.0) < 11_200
