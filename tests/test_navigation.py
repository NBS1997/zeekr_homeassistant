"""Tests for send-to-car: payload shape, success check, coordinator method."""

import json
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.zeekr_ev import navigation

from .test_coordinator import _coordinator_with_vehicle, _vehicle_with_journey_log

VIN = "TESTVIN0000001234"


def _client():
    c = MagicMock()
    c.region_login_server = "https://gw.example.com/"
    c._get_encrypted_vin.return_value = "ENC-VIN"
    return c


def test_send_to_car_builds_payload_and_header():
    captured = {}

    def fake_post(client, url, body, extra_headers=None):
        captured["url"] = url
        captured["body"] = json.loads(body)
        captured["headers"] = extra_headers
        return {"code": "000000", "msg": "ok", "data": {"msgId": "abc"}}

    with patch("zeekr_ev_api.network.appSignedPost", fake_post):
        resp = navigation.send_to_car(
            _client(), VIN, -37.8236, 147.6281, "Office", "1 Main St"
        )

    assert resp["code"] == "000000"
    assert captured["url"] == "https://gw.example.com/ms-lbs-service/api/v2.0/sendToCar"
    assert captured["headers"] == {"X-VIN": "ENC-VIN"}
    body = captured["body"]
    assert body == {
        "address": "1 Main St", "city": "", "content": "", "csys": "WGS-84",
        "latitude": -37.8236, "longitude": 147.6281, "name": "Office", "source": "zeekr",
    }


def test_send_to_car_defaults():
    with patch("zeekr_ev_api.network.appSignedPost") as post:
        post.return_value = {"code": "000000"}
        navigation.send_to_car(_client(), VIN, 1.0, 2.0)
    body = json.loads(post.call_args.args[2])
    assert body["name"] == "Destination" and body["address"] == "Destination"
    assert body["csys"] == "WGS-84" and body["source"] == "zeekr"


def test_is_ok():
    assert navigation.is_ok({"code": "000000"}) is True
    assert navigation.is_ok({"success": True}) is True
    assert navigation.is_ok({"code": "079001", "msg": "nope"}) is False
    assert navigation.is_ok(None) is False


@pytest.mark.asyncio
async def test_async_send_to_car_success():
    vehicle = _vehicle_with_journey_log(VIN)
    coordinator = _coordinator_with_vehicle(vehicle)
    resp = {"code": "000000", "data": {"poiName": "Office", "lat": -37.82,
                                       "lon": 147.63, "msgId": "mid-1",
                                       "deviceId": "HU-1", "source": 1}}
    with patch.object(navigation, "send_to_car", MagicMock(return_value=resp)):
        out = await coordinator.async_send_to_car(VIN, -37.82, 147.63, "Office")
    assert out["message_id"] == "mid-1"
    assert out["name"] == "Office" and out["vin"] == VIN
    assert out["device_id"] == "HU-1" and out["source"] == 1
    assert out["code"] == "000000"
    coordinator.request_stats.async_inc_request.assert_awaited()


@pytest.mark.asyncio
async def test_async_send_to_car_failure_raises():
    vehicle = _vehicle_with_journey_log(VIN)
    coordinator = _coordinator_with_vehicle(vehicle)
    with (
        patch.object(
            navigation,
            "send_to_car",
            MagicMock(return_value={"code": "079001", "msg": "denied"}),
        ),
        pytest.raises(HomeAssistantError),
    ):
        await coordinator.async_send_to_car(VIN, 1.0, 2.0)


@pytest.mark.asyncio
async def test_async_send_to_car_sends_heartbeat_first():
    vehicle = _vehicle_with_journey_log(VIN)
    coordinator = _coordinator_with_vehicle(vehicle)
    coordinator.command_heartbeat = True
    coordinator.record_heartbeat = MagicMock()
    order = []
    resp = {"code": "000000", "data": {"msgId": "mid-2"}}
    with (
        patch(
            "custom_components.zeekr_ev.heartbeat.send_heartbeat",
            MagicMock(side_effect=lambda *a: order.append("hb") or {"ok": True}),
        ),
        patch.object(
            navigation, "send_to_car",
            MagicMock(side_effect=lambda *a: order.append("send") or resp),
        ),
    ):
        out = await coordinator.async_send_to_car(VIN, -37.82, 147.63, "Church")
    assert order == ["hb", "send"]
    assert out["heartbeat"] == {"ok": True} and out["message_id"] == "mid-2"
