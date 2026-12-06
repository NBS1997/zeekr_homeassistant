"""Tests for the data-usage / share-info extras: parsing, polling cadence, sensors."""

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from custom_components.zeekr_ev import coordinator as coord_mod
from custom_components.zeekr_ev import extras
from custom_components.zeekr_ev.extras import (
    SLOW_FETCH_INTERVAL,
    parse_data_usage,
    parse_share_info,
)

from .test_coordinator import _coordinator_with_vehicle, _vehicle_with_journey_log
from .test_sensor import _setup_sensors_for

# Shapes captured from the AU gateway on a shared account (personal fields
# replaced with obvious placeholders).
USAGE_RESP = {
    "code": "000000",
    "success": True,
    "msg": "ok",
    "data": {
        "queryTimeMillis": 1796507573962,
        "remain": "5.81",
        "simStatus": 1,
        "total": "6.0",
        "usage": "0.19",
    },
}


def _share_resp(vin="VIN1", expire=1796552208):
    return {
        "code": "000000",
        "success": True,
        "data": {
            "current": 1,
            "pageSize": 10,
            "total": 1,
            "data": [
                {
                    "vin": vin,
                    "status": 5,
                    "shareType": 2,
                    "expireTime": expire,
                    "function": ["remote-control", "view-vehicle-location"],
                    "ownerName": "OWNER NAME",
                    "ownerEmail": "owner@example.invalid",
                    "ownerPhone": "0400000000",
                    "toUserEmail": "shared@example.invalid",
                }
            ],
        },
    }


# --- parsing ---------------------------------------------------------------

def test_parse_data_usage_converts_strings_to_floats():
    out = parse_data_usage(USAGE_RESP)
    assert out["total"] == 6.0
    assert out["usage"] == 0.19
    assert out["remain"] == 5.81
    assert out["simStatus"] == 1


@pytest.mark.parametrize(
    "resp",
    [
        None,
        {"success": False, "code": "079001", "msg": "[SDK] not authorised"},
        {"success": True, "data": None},
        {"success": True, "data": {"total": "", "usage": None, "remain": "x"}},
    ],
)
def test_parse_data_usage_rejects_failures_and_blanks(resp):
    assert parse_data_usage(resp) is None


def test_parse_share_info_keeps_expiry_and_functions_only():
    out = parse_share_info(_share_resp(), "VIN1")
    assert out["expiresAt"] == datetime.fromtimestamp(1796552208, tz=timezone.utc)
    assert out["functions"] == ["remote-control", "view-vehicle-location"]
    # No personal data may leak into HA state.
    flat = repr(out)
    for secret in ("OWNER NAME", "owner@example", "0400000000", "shared@example"):
        assert secret not in flat


def test_parse_share_info_accepts_millisecond_expiry():
    out = parse_share_info(_share_resp(expire=1796552208000), "VIN1")
    assert out["expiresAt"].year == 2026


def test_parse_share_info_other_vin_or_failure_is_none():
    assert parse_share_info(_share_resp(vin="OTHER"), "VIN1") is None
    assert parse_share_info({"success": False}, "VIN1") is None
    assert parse_share_info({"success": True, "data": {"data": []}}, "VIN1") is None


def test_share_without_expiry_has_none_timestamp():
    out = parse_share_info(_share_resp(expire=None), "VIN1")
    assert out["expiresAt"] is None


# --- coordinator cadence ---------------------------------------------------

@pytest.mark.asyncio
async def test_extras_fetched_once_per_interval_and_merged():
    vehicle = _vehicle_with_journey_log("VIN1")
    coordinator = _coordinator_with_vehicle(vehicle)
    coordinator.vehicles = [vehicle]
    usage = MagicMock(return_value={"remain": 5.0})
    share = MagicMock(return_value={"expiresAt": None, "functions": []})
    clock = [1000.0]
    with patch.object(extras, "fetch_data_usage", usage), \
         patch.object(extras, "fetch_share_info", share), \
         patch.object(coord_mod, "monotonic", lambda: clock[0]):
        first = await coordinator._async_update_data()
        clock[0] += 60
        second = await coordinator._async_update_data()
        assert usage.call_count == 1 and share.call_count == 1
        assert second["VIN1"]["dataUsage"] == {"remain": 5.0}
        assert "shareInfo" in second["VIN1"]

        clock[0] += SLOW_FETCH_INTERVAL.total_seconds()
        await coordinator._async_update_data()
        assert usage.call_count == 2
    assert first["VIN1"]["dataUsage"] == {"remain": 5.0}
    if coordinator._unsub_reset:
        coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_extras_failure_carries_previous_value_for_one_interval_only():
    vehicle = _vehicle_with_journey_log("VIN1")
    coordinator = _coordinator_with_vehicle(vehicle)
    coordinator.vehicles = [vehicle]
    usage = MagicMock(side_effect=[{"remain": 5.0}, None, None])
    clock = [0.0]
    step = SLOW_FETCH_INTERVAL.total_seconds()
    with patch.object(extras, "fetch_data_usage", usage), \
         patch.object(extras, "fetch_share_info", MagicMock(return_value=None)), \
         patch.object(coord_mod, "monotonic", lambda: clock[0]):
        data = await coordinator._async_update_data()
        assert data["VIN1"]["dataUsage"] == {"remain": 5.0}
        clock[0] += step
        data = await coordinator._async_update_data()  # fails -> carried once
        assert data["VIN1"]["dataUsage"] == {"remain": 5.0}
        clock[0] += step
        data = await coordinator._async_update_data()  # fails again -> dropped
        assert "dataUsage" not in data["VIN1"]
        # Share info never succeeded: never present.
        assert "shareInfo" not in data["VIN1"]
    if coordinator._unsub_reset:
        coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_extras_exception_is_swallowed():
    vehicle = _vehicle_with_journey_log("VIN1")
    coordinator = _coordinator_with_vehicle(vehicle)
    coordinator.vehicles = [vehicle]
    with patch.object(extras, "fetch_data_usage", MagicMock(side_effect=RuntimeError("boom"))), \
         patch.object(extras, "fetch_share_info", MagicMock(side_effect=RuntimeError("boom"))):
        data = await coordinator._async_update_data()
    assert "VIN1" in data and "dataUsage" not in data["VIN1"]
    if coordinator._unsub_reset:
        coordinator._unsub_reset()


# --- sensors ---------------------------------------------------------------

@pytest.mark.asyncio
async def test_data_plan_and_share_sensors(monkeypatch):
    from homeassistant.components.sensor import SensorDeviceClass
    from homeassistant.const import EntityCategory

    expires = datetime(2026, 12, 6, 10, 16, 48, tzinfo=timezone.utc)
    sensors = await _setup_sensors_for(
        monkeypatch,
        {
            "dataUsage": {"total": 6.0, "usage": 0.19, "remain": 5.81},
            "shareInfo": {"expiresAt": expires, "functions": ["remote-control"]},
        },
    )
    assert sensors["data_plan_remaining"].native_value == 5.81
    assert sensors["data_plan_used"].native_value == 0.19
    assert sensors["data_plan_total"].native_value == 6.0
    assert sensors["data_plan_remaining"].device_class == SensorDeviceClass.DATA_SIZE
    assert sensors["data_plan_remaining"].unique_id == "VIN1_data_plan_remaining"

    share = sensors["share_expires"]
    assert share.native_value == expires
    assert share.device_class == SensorDeviceClass.TIMESTAMP
    assert share.entity_category == EntityCategory.DIAGNOSTIC
    assert share.extra_state_attributes == {"functions": ["remote-control"]}


@pytest.mark.asyncio
async def test_extra_sensors_unknown_without_data(monkeypatch):
    sensors = await _setup_sensors_for(monkeypatch, {"basicVehicleStatus": {}})
    assert sensors["data_plan_remaining"].native_value is None
    assert sensors["share_expires"].native_value is None
    assert sensors["share_expires"].extra_state_attributes is None


# --- power mode / seat heating / V2L ----------------------------------------

def _ok(data):
    return {"code": "000000", "success": True, "data": data}


def test_parse_power_mode():
    from custom_components.zeekr_ev.extras import parse_power_mode

    assert parse_power_mode(_ok({"powerMode": "0"})) == {"code": 0}
    assert parse_power_mode(_ok({"powerMode": "2"})) == {"code": 2}
    assert parse_power_mode(_ok({"powerMode": ""})) is None
    assert parse_power_mode({"success": False}) is None


def test_parse_cabin_climate_seat_heat_levels():
    from custom_components.zeekr_ev.extras import parse_cabin_climate

    resp = _ok({
        "airConditioner": None,
        "vehicleStatus": {"climateStatus": {
            "interiorTemp": 26.6, "drvHeatLv": 3, "passHeatLv": 0,
            "rlHeatLv": "1", "rrHeatLv": None,
        }},
    })
    assert parse_cabin_climate(resp) == {"seatHeatLevel": {
        "driver": 3, "passenger": 0, "rear_left": 1, "rear_right": None}}
    assert parse_cabin_climate(_ok({"vehicleStatus": None})) is None
    assert parse_cabin_climate(_ok({"vehicleStatus": {"climateStatus": {}}})) is None


def test_parse_discharge_soc():
    from custom_components.zeekr_ev.extras import parse_discharge_soc

    out = parse_discharge_soc(_ok({"soc": "20", "socTime": "2026-12-06 01:15:19"}))
    assert out == {"soc": 20.0, "updated": "2026-12-06 01:15:19"}
    assert parse_discharge_soc(_ok({"soc": None})) is None


@pytest.mark.asyncio
async def test_live_extras_fetched_every_poll_slow_ones_not():
    vehicle = _vehicle_with_journey_log("VIN1")
    coordinator = _coordinator_with_vehicle(vehicle)
    coordinator.vehicles = [vehicle]
    power = MagicMock(return_value={"code": 0})
    climate = MagicMock(return_value={"seatHeatLevel": {"driver": 2}})
    v2l = MagicMock(return_value={"soc": 20.0})
    clock = [1000.0]
    with patch.object(extras, "fetch_data_usage", MagicMock(return_value=None)), \
         patch.object(extras, "fetch_share_info", MagicMock(return_value=None)), \
         patch.object(extras, "fetch_power_mode", power), \
         patch.object(extras, "fetch_cabin_climate", climate), \
         patch.object(extras, "fetch_discharge_soc", v2l), \
         patch.object(coord_mod, "monotonic", lambda: clock[0]):
        await coordinator._async_update_data()
        clock[0] += 300
        data = await coordinator._async_update_data()
    assert power.call_count == 2 and climate.call_count == 2
    assert v2l.call_count == 1
    assert data["VIN1"]["powerMode"] == {"code": 0}
    assert data["VIN1"]["cabinClimate"]["seatHeatLevel"]["driver"] == 2
    assert data["VIN1"]["dischargeLimit"] == {"soc": 20.0}
    if coordinator._unsub_reset:
        coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_power_seat_and_v2l_sensors(monkeypatch):
    from homeassistant.components.sensor import SensorDeviceClass

    sensors = await _setup_sensors_for(
        monkeypatch,
        {
            "powerMode": {"code": 2},
            "cabinClimate": {"seatHeatLevel": {
                "driver": 3, "passenger": 0, "rear_left": None, "rear_right": 1}},
            "dischargeLimit": {"soc": 20.0},
            "additionalVehicleStatus": {"electricVehicleStatus": {
                "disChargeUAct": "230.0", "disChargeIAct": "10.5"}},
        },
    )
    assert sensors["power_mode"].native_value == 2
    assert sensors["seat_heat_level_driver"].native_value == 3
    assert sensors["seat_heat_level_passenger"].native_value == 0
    assert sensors["seat_heat_level_rear_left"].native_value is None
    assert sensors["seat_heat_level_rear_right"].native_value == 1
    assert sensors["v2l_discharge_limit"].native_value == 20.0
    assert sensors["v2l_output_voltage"].native_value == 230
    assert sensors["v2l_output_current"].native_value == 10.5
    assert sensors["v2l_output_power"].native_value == 2.42
    assert sensors["v2l_output_power"].device_class == SensorDeviceClass.POWER


@pytest.mark.asyncio
async def test_power_seat_and_v2l_sensors_unknown_without_data(monkeypatch):
    sensors = await _setup_sensors_for(monkeypatch, {"basicVehicleStatus": {}})
    for key in ("power_mode", "seat_heat_level_driver", "v2l_discharge_limit",
                "v2l_output_voltage", "v2l_output_current", "v2l_output_power"):
        assert sensors[key].native_value is None, key
