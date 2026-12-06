"""Tests for route normalisation, GeoJSON, and downsampling."""

from custom_components.zeekr_ev.routes import (
    downsample,
    normalize_route,
    to_geojson,
)


def test_normalize_route_from_list_of_dicts():
    raw = {
        "list": [
            {"latitude": -37.80, "longitude": 144.90, "time": 1, "speed": 10},
            {"latitude": -37.81, "longitude": 144.91},
        ]
    }
    assert normalize_route(raw) == [
        {"lat": -37.8, "lon": 144.9, "time": 1, "speed": 10.0},
        {"lat": -37.81, "lon": 144.91},
    ]


def test_normalize_route_tolerates_shapes():
    # Short lat/lng keys, a bare list, and [lat, lon] pairs under "data".
    assert normalize_route([{"lat": 1.0, "lng": 2.0}]) == [
        {"lat": 1.0, "lon": 2.0}
    ]
    assert normalize_route({"data": [[3.0, 4.0]]}) == [{"lat": 3.0, "lon": 4.0}]
    assert normalize_route({}) == []
    assert normalize_route(None) == []
    # Points missing coordinates are skipped, not fatal.
    assert normalize_route(
        [{"foo": 1}, {"latitude": 5.0, "longitude": 6.0}]
    ) == [{"lat": 5.0, "lon": 6.0}]


def test_to_geojson_is_lon_lat_order():
    gj = to_geojson(
        [{"lat": -37.80, "lon": 144.90}, {"lat": -37.81, "lon": 144.91}]
    )
    assert gj["type"] == "LineString"
    assert gj["coordinates"] == [[144.9, -37.8], [144.91, -37.81]]


def test_downsample_keeps_ends_and_caps():
    pts = [{"lat": float(i), "lon": 0.0} for i in range(1000)]
    out = downsample(pts, 100)
    assert len(out) <= 100
    assert out[0] == pts[0]
    assert out[-1] == pts[-1]
    # Already within the cap -> returned unchanged.
    assert downsample(pts[:10], 100) == pts[:10]
