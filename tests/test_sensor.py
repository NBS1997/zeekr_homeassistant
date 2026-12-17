import json

from custom_components.zeekr_ev.sensor import (
    ZeekrAPIStatusSensor,
    ZeekrChargingTimeFormattedSensor,
    ZeekrEngineStatusSensor,
    ZeekrJourneyLogSensor,
    ZeekrSensor,
    ZeekrVehicleStatusSensor,
    _journey_last_duration,
    _latest_journey_trip,
)


class DummyCoordinator:
    def __init__(self, data):
        self.data = data


def test_native_value_none_when_no_data():
    coordinator = DummyCoordinator({})
    s = ZeekrSensor(coordinator, "VIN1", "battery_level", "Battery", lambda d: 1, "%")
    assert s.native_value is None


def test_native_value_returns_value():
    data = {
        "VIN1": {
            "additionalVehicleStatus": {"electricVehicleStatus": {"chargeLevel": 42}}
        }
    }
    coordinator = DummyCoordinator(data)
    s = ZeekrSensor(
        coordinator,
        "VIN1",
        "battery_level",
        "Battery",
        lambda d: d.get("additionalVehicleStatus", {}).get("electricVehicleStatus", {}).get("chargeLevel"),
        "%",
    )
    assert s.native_value == 42


def test_charging_voltage_sensor():
    data = {
        "VIN1": {
            "chargingStatus": {"chargeVoltage": "222.0"}
        }
    }
    coordinator = DummyCoordinator(data)
    s = ZeekrSensor(
        coordinator,
        "VIN1",
        "charge_voltage",
        "Charge Voltage",
        lambda d: d.get("chargingStatus", {}).get("chargeVoltage"),
        "V",
    )
    assert s.native_value == "222.0"


def test_charging_current_sensor():
    data = {
        "VIN1": {
            "chargingStatus": {"chargeCurrent": "9.4"}
        }
    }
    coordinator = DummyCoordinator(data)
    s = ZeekrSensor(
        coordinator,
        "VIN1",
        "charge_current",
        "Charge Current",
        lambda d: d.get("chargingStatus", {}).get("chargeCurrent"),
        "A",
    )
    assert s.native_value == "9.4"


def test_charge_power_sensor():
    data = {
        "VIN1": {
            "chargingStatus": {"chargePower": "2.1"}
        }
    }
    coordinator = DummyCoordinator(data)
    s = ZeekrSensor(
        coordinator,
        "VIN1",
        "charge_power",
        "Charge Power",
        lambda d: d.get("chargingStatus", {}).get("chargePower"),
        "kW",
    )
    assert s.native_value == "2.1"


def test_charger_state_sensor():
    data = {
        "VIN1": {
            "chargingStatus": {"chargerState": "2"}
        }
    }
    coordinator = DummyCoordinator(data)
    s = ZeekrSensor(
        coordinator,
        "VIN1",
        "charger_state",
        "Charger State",
        lambda d: d.get("chargingStatus", {}).get("chargerState"),
    )
    assert s.native_value == "2"


def test_tire_temp_sensors():
    data = {
        "VIN1": {
            "additionalVehicleStatus": {
                "maintenanceStatus": {
                    "tyreTempDriver": 20,
                    "tyreTempPassenger": 21,
                    "tyreTempDriverRear": 22,
                    "tyreTempPassengerRear": 23,
                }
            }
        }
    }
    coordinator = DummyCoordinator(data)

    for tire, val in [("Driver", 20), ("Passenger", 21), ("DriverRear", 22), ("PassengerRear", 23)]:
        s = ZeekrSensor(
            coordinator,
            "VIN1",
            f"tire_temperature_{tire.lower()}",
            f"Tire Temperature {tire}",
            lambda d, t=tire: d.get("additionalVehicleStatus", {})
            .get("maintenanceStatus", {})
            .get(f"tyreTemp{t}"),
            "°C",
        )
        assert s.native_value == val


def test_window_sensors():
    data = {
        "VIN1": {
            "additionalVehicleStatus": {
                "climateStatus": {
                    "winStatusDriver": "2",
                    "winStatusPassenger": "2",
                    "winStatusDriverRear": "2",
                    "winStatusPassengerRear": "2",
                    "winPosDriver": "0",
                    "winPosPassenger": "0",
                    "winPosDriverRear": "0",
                    "winPosPassengerRear": "0",
                }
            }
        }
    }
    coordinator = DummyCoordinator(data)

    # Status
    for win, status in [("Driver", "2"), ("Passenger", "2"), ("DriverRear", "2"), ("PassengerRear", "2")]:
        s = ZeekrSensor(
            coordinator,
            "VIN1",
            f"window_status_{win.lower()}",
            f"Window Status {win}",
            lambda d, w=win: d.get("additionalVehicleStatus", {})
            .get("climateStatus", {})
            .get(f"winStatus{w}"),
            None,
        )
        assert s.native_value == status

    # Position
    for win, pos in [("Driver", "0"), ("Passenger", "0"), ("DriverRear", "0"), ("PassengerRear", "0")]:
        s = ZeekrSensor(
            coordinator,
            "VIN1",
            f"window_position_{win.lower()}",
            f"Window Position {win}",
            lambda d, w=win: d.get("additionalVehicleStatus", {})
            .get("climateStatus", {})
            .get(f"winPos{w}"),
            "%",
        )
        assert s.native_value == pos


def test_vehicle_status_sensor():
    """Test ZeekrVehicleStatusSensor maps usageMode correctly."""
    data = {
        "VIN1": {
            "basicVehicleStatus": {"usageMode": "4"}
        }
    }

    class MockCoordinator:
        def __init__(self, data):
            self.data = data

    coordinator = MockCoordinator(data)
    sensor = ZeekrVehicleStatusSensor(coordinator, "VIN1")
    assert sensor.native_value == "Ready to Go"


def test_vehicle_status_sensor_unknown_value():
    """Test ZeekrVehicleStatusSensor returns raw value for unknown status."""
    data = {
        "VIN1": {
            "basicVehicleStatus": {"usageMode": "99"}
        }
    }

    class MockCoordinator:
        def __init__(self, data):
            self.data = data

    coordinator = MockCoordinator(data)
    sensor = ZeekrVehicleStatusSensor(coordinator, "VIN1")
    assert sensor.native_value == "99"


def test_vehicle_status_sensor_no_data():
    """Test ZeekrVehicleStatusSensor returns None when no data."""
    class MockCoordinator:
        def __init__(self, data):
            self.data = data

    coordinator = MockCoordinator({})
    sensor = ZeekrVehicleStatusSensor(coordinator, "VIN1")
    assert sensor.native_value is None


def test_engine_status_sensor():
    """Test ZeekrEngineStatusSensor maps engineStatus correctly."""
    data = {
        "VIN1": {
            "basicVehicleStatus": {"engineStatus": "engine-running"}
        }
    }

    class MockCoordinator:
        def __init__(self, data):
            self.data = data

    coordinator = MockCoordinator(data)
    sensor = ZeekrEngineStatusSensor(coordinator, "VIN1")
    assert sensor.native_value == "Driving"


def test_engine_status_sensor_unknown_value():
    """Test ZeekrEngineStatusSensor returns raw value for unknown status."""
    data = {
        "VIN1": {
            "basicVehicleStatus": {"engineStatus": "unknown-status"}
        }
    }

    class MockCoordinator:
        def __init__(self, data):
            self.data = data

    coordinator = MockCoordinator(data)
    sensor = ZeekrEngineStatusSensor(coordinator, "VIN1")
    assert sensor.native_value == "unknown-status"


def test_charging_time_formatted_sensor():
    """Test ZeekrChargingTimeFormattedSensor formats time correctly."""
    data = {
        "VIN1": {
            "additionalVehicleStatus": {
                "electricVehicleStatus": {"timeToFullyCharged": 173}
            }
        }
    }

    class MockCoordinator:
        def __init__(self, data):
            self.data = data

    coordinator = MockCoordinator(data)
    sensor = ZeekrChargingTimeFormattedSensor(coordinator, "VIN1")
    # 173 minutes = 2h 53m
    assert sensor.native_value == "2h 53m"


def test_charging_time_formatted_sensor_under_hour():
    """Test ZeekrChargingTimeFormattedSensor formats under 1 hour correctly."""
    data = {
        "VIN1": {
            "additionalVehicleStatus": {
                "electricVehicleStatus": {"timeToFullyCharged": 45}
            }
        }
    }

    class MockCoordinator:
        def __init__(self, data):
            self.data = data

    coordinator = MockCoordinator(data)
    sensor = ZeekrChargingTimeFormattedSensor(coordinator, "VIN1")
    assert sensor.native_value == "45m"


def test_charging_time_formatted_sensor_not_charging():
    """Test ZeekrChargingTimeFormattedSensor returns 'Not charging' for 2047."""
    data = {
        "VIN1": {
            "additionalVehicleStatus": {
                "electricVehicleStatus": {"timeToFullyCharged": 2047}
            }
        }
    }

    class MockCoordinator:
        def __init__(self, data):
            self.data = data

    coordinator = MockCoordinator(data)
    sensor = ZeekrChargingTimeFormattedSensor(coordinator, "VIN1")
    assert sensor.native_value == "Not charging"


def test_charging_time_formatted_sensor_no_data():
    """Test ZeekrChargingTimeFormattedSensor returns None when no data."""
    class MockCoordinator:
        def __init__(self, data):
            self.data = data

    coordinator = MockCoordinator({})
    sensor = ZeekrChargingTimeFormattedSensor(coordinator, "VIN1")
    assert sensor.native_value is None


def test_api_status_sensor_connected():
    """Test ZeekrAPIStatusSensor returns Connected when logged in."""
    class MockClient:
        def __init__(self):
            self.logged_in = True
            self.auth_token = "test_auth"
            self.bearer_token = "test_bearer"
            self.username = "test@example.com"
            self.region_code = "EU"
            self.app_server_host = "api.zeekr.com"
            self.usercenter_host = "user.zeekr.com"

    class MockCoordinator:
        def __init__(self):
            self.client = MockClient()
            self.vehicles = []

    coordinator = MockCoordinator()
    sensor = ZeekrAPIStatusSensor(coordinator, "entry_1")
    assert sensor.native_value == "Connected"


def test_api_status_sensor_disconnected():
    """Test ZeekrAPIStatusSensor returns Disconnected when not logged in."""
    class MockCoordinator:
        def __init__(self):
            self.client = None
            self.vehicles = []

    coordinator = MockCoordinator()
    sensor = ZeekrAPIStatusSensor(coordinator, "entry_1")
    assert sensor.native_value == "Disconnected"


# --- Journey Log helpers -------------------------------------------------

def _journey_data(trips, total=50):
    return {"journeyLog": {"total": total, "data": trips}}


# Deliberately out of order (older trip first) — index 0 would be the wrong
# trip here, which is exactly what the startTime lookup guards against.
_JOURNEY_TRIPS = [
    {
        "tripId": 11,
        "startTime": 1781695402000,
        "endTime": 1781695928000,
        "traveledDistance": 7,
    },
    {
        "tripId": 12,
        "startTime": 1781696400000,
        "endTime": 1781696775000,
        "traveledDistance": 4,
    },
]


def test_latest_journey_trip_picks_newest_by_starttime():
    """The newest trip wins on startTime, not on list position."""
    latest = _latest_journey_trip(_journey_data(_JOURNEY_TRIPS))
    assert latest["tripId"] == 12
    assert latest["traveledDistance"] == 4


def test_latest_journey_trip_handles_empty_inputs():
    assert _latest_journey_trip({}) == {}
    assert _latest_journey_trip(_journey_data([])) == {}


def test_journey_last_duration_from_newest_trip():
    # (1781696775000 - 1781696400000) / 60000 = 6.25 -> 6 minutes
    assert _journey_last_duration(_journey_data(_JOURNEY_TRIPS)) == 6


def test_journey_last_duration_missing_times_returns_none():
    assert _journey_last_duration(_journey_data([{"startTime": 1}])) is None
    assert _journey_last_duration({}) is None


# --- Journey Log attribute size cap --------------------------------------

def _make_trips(n):
    """n realistic full trips (with start/end GPS markers + odometers)."""
    base = 1781600000000
    trips = []
    for i in range(n):
        start = base + i * 3_600_000
        trips.append({
            "tripId": 1000 + i,
            "reportTime": start,
            "startTime": start,
            "endTime": start + 1_800_000,
            "traveledDistance": 42.7,
            "avgSpeed": 53.2,
            "electricConsumption": 18.4,
            "electricRegeneration": 560,
            "startOdometer": 12345.6 + i,
            "endOdometer": 12388.3 + i,
            "trackPoints": [
                {"latitude": 52.0907374, "longitude": 5.1214201},
                {"latitude": 52.3675734, "longitude": 4.9041389},
            ],
        })
    return trips


def test_journey_log_attributes_stay_under_ha_16kb_cap():
    """A full 50-trip page must not exceed HA's 16384-byte attribute limit."""
    coordinator = DummyCoordinator({"VIN1": _journey_data(_make_trips(50), total=50)})
    sensor = ZeekrJourneyLogSensor(coordinator, "VIN1")
    attrs = sensor.extra_state_attributes

    assert len(json.dumps(attrs, default=str)) <= 16384
    # The page is capped, but the full count is still reported.
    assert attrs["total_trips"] == 50
    assert attrs["displayed_trips"] == len(attrs["trips"])
    assert attrs["displayed_trips"] < 50
    # Newest trip is kept (sorted newest-first by start_time).
    assert attrs["trips"][0]["trip_id"] == 1049
    # Redundant per-trip vin is dropped; GPS markers are retained.
    assert "vin" not in attrs["trips"][0]
    assert attrs["trips"][0]["start_lat"] == 52.0907374


def test_journey_log_attributes_small_page_keeps_all_trips():
    """A handful of trips fits comfortably and is not capped."""
    coordinator = DummyCoordinator({"VIN1": _journey_data(_make_trips(3), total=3)})
    sensor = ZeekrJourneyLogSensor(coordinator, "VIN1")
    attrs = sensor.extra_state_attributes

    assert attrs["displayed_trips"] == 3
    assert len(json.dumps(attrs, default=str)) <= 16384


def test_journey_log_attributes_empty_when_no_trips():
    coordinator = DummyCoordinator({"VIN1": _journey_data([], total=0)})
    sensor = ZeekrJourneyLogSensor(coordinator, "VIN1")
    assert sensor.extra_state_attributes == {}


def test_journey_log_native_value_zero_when_data_key_missing():
    coordinator = DummyCoordinator({"VIN1": _journey_data([], total=0)})
    sensor = ZeekrJourneyLogSensor(coordinator, "VIN1")
    assert sensor.native_value == 0


def test_journey_log_native_value_zero_when_data_is_null():
    """Regression test: API can return {"data": null} instead of {"data": []}
    (observed on accounts/vehicles with zero recorded trips). native_value
    must not raise TypeError('object of type NoneType has no len()')."""
    coordinator = DummyCoordinator({"VIN1": {"journeyLog": {"total": 0, "data": None}}})
    sensor = ZeekrJourneyLogSensor(coordinator, "VIN1")
    assert sensor.native_value == 0


async def test_should_create_12v_battery_voltage_sensor_when_status_reports_it(
    monkeypatch,
):
    from unittest.mock import MagicMock

    from custom_components.zeekr_ev import sensor as sensor_mod
    from custom_components.zeekr_ev.const import DOMAIN

    monkeypatch.setattr(sensor_mod, "zeekr_app_sig_module", object())
    coordinator = MagicMock()
    coordinator.data = {
        "VIN1": {
            "additionalVehicleStatus": {
                "maintenanceStatus": {"mainBatteryStatus": {"voltage": 13.075}}
            }
        }
    }
    hass = MagicMock()
    hass.data = {DOMAIN: {"entry1": coordinator}}
    entry = MagicMock()
    entry.entry_id = "entry1"
    entry.data = {}
    added = []

    await sensor_mod.async_setup_entry(
        hass, entry, lambda ents, *a, **k: added.extend(ents)
    )

    sensor = next(e for e in added if getattr(e, "key", None) == "aux_battery_voltage")
    assert sensor.native_value == 13.075
    assert sensor.native_unit_of_measurement == "V"


async def _setup_sensors_for(monkeypatch, vehicle_data):
    """Run the sensor platform setup for one vehicle and return its sensors by key."""
    from unittest.mock import MagicMock

    from custom_components.zeekr_ev import sensor as sensor_mod
    from custom_components.zeekr_ev.const import DOMAIN

    monkeypatch.setattr(sensor_mod, "zeekr_app_sig_module", object())
    coordinator = MagicMock()
    coordinator.data = {"VIN1": vehicle_data}
    hass = MagicMock()
    hass.data = {DOMAIN: {"entry1": coordinator}}
    entry = MagicMock()
    entry.entry_id = "entry1"
    entry.data = {}
    added = []

    await sensor_mod.async_setup_entry(
        hass, entry, lambda ents, *a, **k: added.extend(ents)
    )
    return {e.key: e for e in added if getattr(e, "key", None)}


def test_as_number_converts_api_strings_and_keeps_whole_numbers_as_int():
    from custom_components.zeekr_ev.sensor import _as_number

    assert _as_number("2238.4") == 2238.4
    assert _as_number("663") == 663 and isinstance(_as_number("663"), int)
    assert _as_number(32000) == 32000 and isinstance(_as_number(32000), int)
    assert _as_number("0.0") == 0 and isinstance(_as_number("0.0"), int)
    assert _as_number(0) == 0
    assert _as_number("-12.5") == -12.5


def test_as_number_treats_blank_and_non_numeric_values_as_missing():
    from custom_components.zeekr_ev.sensor import _as_number

    for value in (None, "", "  ", "n/a", "nan", "inf", "-inf", True, False, [], {}):
        assert _as_number(value) is None, value


async def test_should_create_service_trip_speed_and_altitude_sensors_when_status_reports_them(
    monkeypatch,
):
    from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass

    sensors = await _setup_sensors_for(
        monkeypatch,
        {
            "basicVehicleStatus": {"speed": 0, "position": {"altitude": "20"}},
            "additionalVehicleStatus": {
                "maintenanceStatus": {"distanceToService": 32000, "daysToService": 663},
                "runningStatus": {"tripMeter1": "2238.4", "tripMeter2": "9.1"},
            },
        },
    )

    trip_1 = sensors["trip_1_distance"]
    assert trip_1.native_value == 2238.4
    assert trip_1.native_unit_of_measurement == "km"
    assert trip_1.device_class == SensorDeviceClass.DISTANCE
    assert trip_1.state_class == SensorStateClass.TOTAL_INCREASING

    distance = sensors["distance_to_service"]
    assert distance.native_value == 32000
    assert distance.native_unit_of_measurement == "km"
    assert distance.device_class == SensorDeviceClass.DISTANCE
    assert distance.state_class == SensorStateClass.MEASUREMENT

    days = sensors["days_to_service"]
    assert days.native_value == 663
    assert days.native_unit_of_measurement == "d"
    assert days.device_class == SensorDeviceClass.DURATION

    speed = sensors["vehicle_speed"]
    assert speed.native_value == 0
    assert speed.native_unit_of_measurement == "km/h"
    assert speed.device_class == SensorDeviceClass.SPEED

    altitude = sensors["altitude"]
    assert altitude.native_value == 20
    assert altitude.native_unit_of_measurement == "m"
    assert altitude.device_class == SensorDeviceClass.DISTANCE

    assert trip_1.unique_id == "VIN1_trip_1_distance"
    assert sensors["trip_2_distance"].native_value == 9.1  # existing sensor untouched


async def test_should_accept_string_encoded_service_trip_speed_and_altitude_values(
    monkeypatch,
):
    sensors = await _setup_sensors_for(
        monkeypatch,
        {
            "basicVehicleStatus": {"speed": "87.5", "position": {"altitude": "4"}},
            "additionalVehicleStatus": {
                "maintenanceStatus": {
                    "distanceToService": "5380",
                    "daysToService": "54",
                },
                "runningStatus": {"tripMeter1": "8372.1"},
            },
        },
    )

    assert sensors["distance_to_service"].native_value == 5380
    assert sensors["days_to_service"].native_value == 54
    assert sensors["trip_1_distance"].native_value == 8372.1
    assert sensors["vehicle_speed"].native_value == 87.5
    assert sensors["altitude"].native_value == 4


async def test_should_report_none_when_service_trip_speed_and_altitude_fields_are_blank_or_absent(
    monkeypatch,
):
    blank = await _setup_sensors_for(
        monkeypatch,
        {
            "basicVehicleStatus": {"speed": "", "position": None},
            "additionalVehicleStatus": {
                "maintenanceStatus": {"distanceToService": "", "daysToService": None},
                "runningStatus": {"tripMeter1": ""},
            },
        },
    )
    absent = await _setup_sensors_for(monkeypatch, {"additionalVehicleStatus": {}})

    for sensors in (blank, absent):
        for key in (
            "trip_1_distance",
            "distance_to_service",
            "days_to_service",
            "vehicle_speed",
            "altitude",
        ):
            assert sensors[key].native_value is None, key


async def _setup_gear_sensor(monkeypatch, vehicle_data):
    from unittest.mock import MagicMock

    from custom_components.zeekr_ev import sensor as sensor_mod
    from custom_components.zeekr_ev.const import DOMAIN

    monkeypatch.setattr(sensor_mod, "zeekr_app_sig_module", object())
    coordinator = MagicMock()
    coordinator.data = {"VIN1": vehicle_data}
    hass = MagicMock()
    hass.data = {DOMAIN: {"entry1": coordinator}}
    entry = MagicMock()
    entry.entry_id = "entry1"
    entry.data = {}
    added = []
    await sensor_mod.async_setup_entry(
        hass, entry, lambda ents, *a, **k: added.extend(ents)
    )
    return next(e for e in added if getattr(e, "unique_id", None) == "VIN1_gear")


def _gear_payload(code):
    return {"additionalVehicleStatus": {"drivingBehaviourStatus": {"gearAutoStatus": code}}}


async def test_should_report_selected_gear_from_gear_auto_status(monkeypatch):
    for code, expected in (
        ("0", "Park"),
        ("1", "Reverse"),
        ("2", "Neutral"),
        ("3", "Drive"),
        (3, "Drive"),
        (" 1 ", "Reverse"),
    ):
        sensor = await _setup_gear_sensor(monkeypatch, _gear_payload(code))
        assert sensor.native_value == expected, code
        assert sensor.name == "Gear"


async def test_should_report_raw_gear_code_when_it_is_not_a_known_one(monkeypatch):
    sensor = await _setup_gear_sensor(monkeypatch, _gear_payload("7"))
    assert sensor.native_value == "7"


async def test_should_report_no_gear_when_the_field_is_blank_or_absent(monkeypatch):
    for data in (
        _gear_payload(""),
        _gear_payload(None),
        {"additionalVehicleStatus": {"drivingBehaviourStatus": {}}},
        {"additionalVehicleStatus": {}},
    ):
        sensor = await _setup_gear_sensor(monkeypatch, data)
        assert sensor.native_value is None, data


async def test_should_report_each_fluid_as_normal_for_its_own_normal_code(
    monkeypatch,
):
    from homeassistant.const import EntityCategory

    sensors = await _setup_sensors_for(
        monkeypatch,
        {
            "additionalVehicleStatus": {
                "maintenanceStatus": {
                    "washerFluidLevelStatus": "1",
                    "brakeFluidLevelStatus": "3",
                },
                "runningStatus": {"engineCoolantLevelStatus": 3},
            }
        },
    )

    assert sensors["washer_fluid_level"].native_value == "normal"
    assert sensors["brake_fluid_level"].native_value == "normal"
    assert sensors["coolant_level"].native_value == "normal"
    for key in ("washer_fluid_level", "brake_fluid_level", "coolant_level"):
        assert sensors[key].state_class is None
        assert sensors[key].entity_category == EntityCategory.DIAGNOSTIC


async def test_should_report_no_fluid_level_when_field_is_blank_or_absent(monkeypatch):
    sensors = await _setup_sensors_for(
        monkeypatch,
        {
            "additionalVehicleStatus": {
                "maintenanceStatus": {"washerFluidLevelStatus": ""},
            }
        },
    )

    assert sensors["washer_fluid_level"].native_value is None
    assert sensors["brake_fluid_level"].native_value is None
    assert sensors["coolant_level"].native_value is None


async def test_should_report_12v_battery_health_as_a_measurement_percentage(monkeypatch):
    from homeassistant.components.sensor import SensorStateClass

    sensors = await _setup_sensors_for(
        monkeypatch,
        {
            "additionalVehicleStatus": {
                "maintenanceStatus": {
                    "mainBatteryStatus": {"stateOfHealth": "92", "voltage": "14.325"}
                }
            }
        },
    )

    health = sensors["aux_battery_health"]
    assert health.native_value == 92
    assert health.native_unit_of_measurement == "%"
    assert health.state_class == SensorStateClass.MEASUREMENT
    voltage = sensors["aux_battery_voltage"]
    assert voltage.native_value == 14.325
    assert voltage.state_class == SensorStateClass.MEASUREMENT


async def test_should_report_unknown_12v_health_when_car_sends_zero(monkeypatch):
    sensors = await _setup_sensors_for(
        monkeypatch,
        {
            "additionalVehicleStatus": {
                "maintenanceStatus": {"mainBatteryStatus": {"stateOfHealth": "0"}}
            }
        },
    )

    assert sensors["aux_battery_health"].native_value is None


async def test_should_keep_tyre_temperatures_and_pressures_as_numeric_measurements(
    monkeypatch,
):
    from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass

    sensors = await _setup_sensors_for(
        monkeypatch,
        {
            "additionalVehicleStatus": {
                "maintenanceStatus": {
                    "tyreTempDriver": 36,
                    "tyreTempPassenger": "37",
                    "tyreTempDriverRear": "",
                    "tyreStatusDriver": "318",
                }
            }
        },
    )

    assert sensors["tire_temperature_driver"].native_value == 36
    assert sensors["tire_temperature_passenger"].native_value == 37
    assert sensors["tire_temperature_driverrear"].native_value is None
    assert sensors["tire_temperature_passengerrear"].native_value is None
    temp = sensors["tire_temperature_driver"]
    assert temp.device_class == SensorDeviceClass.TEMPERATURE
    assert temp.state_class == SensorStateClass.MEASUREMENT
    assert sensors["tire_pressure_driver"].native_value == 318


async def test_should_report_raw_code_for_a_fluid_level_that_is_not_its_normal_code(
    monkeypatch,
):
    sensors = await _setup_sensors_for(
        monkeypatch,
        {
            "additionalVehicleStatus": {
                "maintenanceStatus": {
                    "washerFluidLevelStatus": "3",
                    "brakeFluidLevelStatus": "1",
                },
                "runningStatus": {"engineCoolantLevelStatus": "2"},
            }
        },
    )

    assert sensors["washer_fluid_level"].native_value == "code_3"
    assert sensors["brake_fluid_level"].native_value == "code_1"
    assert sensors["coolant_level"].native_value == "code_2"
