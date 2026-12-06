"""Parked-drain estimate, mode-change events, and the new status entities."""

from unittest.mock import MagicMock, patch

import pytest

from custom_components.zeekr_ev import coordinator as coord_mod
from custom_components.zeekr_ev import extras
from custom_components.zeekr_ev.binary_sensor import (
    RC_MODE_SENSORS,
    _battery_preheating,
    _rc_flag,
)
from custom_components.zeekr_ev.drain import ParkedDrainTracker

from .test_coordinator import _coordinator_with_vehicle, _vehicle_with_journey_log
from .test_sensor import _setup_sensors_for

H = 3600


def _data(soc, odo=1000, charging=False, plugged=False):
    return {"additionalVehicleStatus": {
        "electricVehicleStatus": {
            "chargeLevel": soc, "isCharging": charging, "isPluggedIn": plugged},
        "maintenanceStatus": {"odometer": odo},
    }}


# --- drain tracker ---------------------------------------------------------

def test_no_rate_until_three_hours_parked():
    t = ParkedDrainTracker()
    assert t.update("V", _data(80), 0) is None
    assert t.update("V", _data(80), 2 * H) is None
    out = t.update("V", _data(79), 6 * H)
    assert out["rate"] == 4.0 and out["period"] == "current"
    assert out["soc_drop"] == 1.0 and out["hours"] == 6.0


def test_drive_ends_period_and_keeps_previous_rate():
    t = ParkedDrainTracker()
    t.update("V", _data(80), 0)
    t.update("V", _data(78), 12 * H)          # parked: 2 % over 12 h
    out = t.update("V", _data(60, odo=1050), 13 * H)  # drove: new period
    # The drive's 18 % drop must not count; previous period is shown.
    assert out["period"] == "previous" and out["rate"] == 4.0
    out = t.update("V", _data(59, odo=1050), 19 * H)
    assert out["period"] == "current" and out["rate"] == 4.0


def test_charging_pauses_tracking_and_soc_rise_resets():
    t = ParkedDrainTracker()
    t.update("V", _data(50), 0)
    assert t.update("V", _data(50, plugged=True, charging=True), 1 * H) is None
    t.update("V", _data(70), 5 * H)            # unplugged: new period at 70
    out = t.update("V", _data(69), 9 * H)
    assert out["rate"] == 6.0
    out = t.update("V", _data(71), 10 * H)     # SoC rose: reset
    assert out["period"] == "previous"


def test_missing_soc_is_ignored():
    t = ParkedDrainTracker()
    assert t.update("V", {}, 0) is None
    assert t.update("V", _data(None), 0) is None


# --- mode-change events ----------------------------------------------------

@pytest.mark.asyncio
async def test_mode_event_fired_only_on_change():
    vehicle = _vehicle_with_journey_log("VIN1")
    coordinator = _coordinator_with_vehicle(vehicle)
    fired = []
    coordinator.hass.bus = MagicMock()
    coordinator.hass.bus.async_fire = lambda name, data: fired.append((name, data))
    coordinator._fire_mode_events("VIN1", {"campingModeActiveEventId": "1"})
    assert fired == []  # first poll only records
    coordinator._fire_mode_events("VIN1", {"campingModeActiveEventId": "1"})
    assert fired == []
    coordinator._fire_mode_events(
        "VIN1", {"campingModeActiveEventId": "2", "campingModeState": "1"})
    assert len(fired) == 1
    name, data = fired[0]
    assert name == "zeekr_ev_mode_event"
    assert data["event"] == "campingModeActive" and data["event_id"] == "2"
    assert data["state"]["campingModeState"] == "1"
    if coordinator._unsub_reset:
        coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_update_adds_parked_drain():
    vehicle = _vehicle_with_journey_log("VIN1")
    coordinator = _coordinator_with_vehicle(vehicle)
    coordinator.vehicles = [vehicle]
    with patch.object(extras, "EXTRA_FETCHES", ()), \
         patch.object(coordinator._drain, "update", MagicMock(return_value={"rate": 1.5})):
        data = await coordinator._async_update_data()
    assert data["VIN1"]["parkedDrain"] == {"rate": 1.5}
    if coordinator._unsub_reset:
        coordinator._unsub_reset()


# --- entities --------------------------------------------------------------

def test_rc_flags_and_preheat():
    data = {"additionalVehicleStatus": {
        "remoteControlState": {"campingModeState": "0", "journalLogState": "1",
                               "panicState": None},
        "electricVehicleStatus": {"hvBatteryPreHeatingActive": None},
    }}
    assert _rc_flag("campingModeState")(data) is False
    assert _rc_flag("journalLogState")(data) is True
    assert _rc_flag("panicState")(data) is None
    assert _rc_flag("campingModeState")({}) is None
    assert _battery_preheating(data) is None
    data["additionalVehicleStatus"]["electricVehicleStatus"]["hvBatteryPreHeatingActive"] = True
    assert _battery_preheating(data) is True
    assert {k for k, _, _ in RC_MODE_SENSORS} >= {"camping_mode", "car_wash_mode"}


@pytest.mark.asyncio
async def test_drain_and_pm25_sensors(monkeypatch):
    sensors = await _setup_sensors_for(monkeypatch, {
        "parkedDrain": {"rate": 1.2, "soc_drop": 1.0, "hours": 20.0,
                        "since": 1796500000, "period": "current"},
        "additionalVehicleStatus": {"pollutionStatus": {"interiorPM25Level": 0}},
    })
    drain = sensors["parked_battery_drain"]
    assert drain.native_value == 1.2
    assert drain.native_unit_of_measurement == "%/d"
    assert drain.extra_state_attributes["hours"] == 20.0
    assert drain.extra_state_attributes["parked_since"].startswith("2026-")
    assert sensors["interior_pm25_level"].native_value == 0
