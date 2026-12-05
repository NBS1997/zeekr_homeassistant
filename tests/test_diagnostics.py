"""Tests for the diagnostics platform."""

import copy
import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.zeekr_ev import diagnostics
from custom_components.zeekr_ev.const import DOMAIN

VIN = "L6TZA1S52TN999999"
EMAIL = "someone@example.com"
SECRETS = {
    "password": "hunter2-very-secret",
    "hmac_access_key": "ACCESSKEY-abcdef",
    "hmac_secret_key": "SECRETKEY-123456",
    "password_public_key": "PUBKEY-zzzz",
    "prod_secret": "PRODSECRET-yyyy",
    "vin_key": "VINKEY-xxxx",
    "vin_iv": "VINIV-wwww",
}
# A real 7X (AU) status payload, already redacted, used as the base shape.
FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "vehicle_status_7x_au.json").read_text()
)


def _payload():
    payload = copy.deepcopy(FIXTURE["status"])
    position = payload["basicVehicleStatus"]["position"]
    position["latitude"] = "-37.8136"
    position["longitude"] = "144.9631"
    payload["chargingLimit"]["vin"] = VIN
    payload["chargePlan"]["userId"] = "1234567"
    payload["note"] = f"owner {EMAIL} car {VIN} sim 89610123456789012345"
    payload["otherCar"] = "LRW3E7FS5PC123456"
    payload["imei"] = "356938035643809"
    payload["journeyLog"] = {
        "total": 7,
        "data": [
            {
                "tripId": i,
                "startTime": str(1789470000000 + i * 1000),
                "traveledDistance": 9.1,
                "startPoint": {"latitude": -37.8 - i, "longitude": 144.9},
                "startAddress": {"street": "1 Example St", "city": "Somewhere"},
            }
            for i in range(7)
        ],
    }
    return payload


@pytest.fixture
def setup(hass, monkeypatch):
    entry = SimpleNamespace(
        entry_id="entry1",
        version=1,
        minor_version=2,
        state=SimpleNamespace(value="loaded"),
        data={
            "username": EMAIL,
            "country_code": "AU",
            "polling_interval": 5,
            "drive_side": "rhd",
            "use_local_api": False,
            **SECRETS,
        },
        options={},
    )
    payload = _payload()
    listed = dict(FIXTURE["vehicle_list_entry"], vin=VIN, plateNo="ABC123")
    coordinator = SimpleNamespace(
        vehicles=[SimpleNamespace(vin=VIN, data=listed)],
        data={VIN: payload},
        _last_secondary={VIN: {"journeyLog": payload["journeyLog"]}},
        _stale_count={VIN: 1},
        _vtm_support={VIN: False},
        api_version="0.1.16",
        last_update_success=True,
        latest_poll_time="2026-12-05T12:25:20",
        update_interval=timedelta(minutes=5),
        request_stats=SimpleNamespace(as_dict=lambda: {"api_requests_today": 12}),
    )
    hass.data[DOMAIN] = {"entry1": coordinator}

    registry_entries = [
        SimpleNamespace(
            entity_id=f"sensor.zeekr_{VIN.lower()}_battery_level",
            domain="sensor",
            name=None,
            original_name="Battery Level",
            unique_id=f"{VIN}_battery_level",
            disabled_by=None,
            entity_category=None,
            device_id="dev1",
        ),
        SimpleNamespace(
            entity_id=f"device_tracker.zeekr_{VIN.lower()}_location",
            domain="device_tracker",
            name=None,
            original_name="Location",
            unique_id=f"{VIN}_location",
            disabled_by=None,
            entity_category="diagnostic",
            device_id="dev1",
        ),
    ]
    states = {
        registry_entries[0].entity_id: SimpleNamespace(
            state="72.6", attributes={"unit_of_measurement": "%"}
        ),
        registry_entries[1].entity_id: SimpleNamespace(state="home", attributes={}),
    }
    hass.states = MagicMock()
    hass.states.get.side_effect = states.get
    monkeypatch.setattr(
        diagnostics.er,
        "async_entries_for_config_entry",
        lambda registry, entry_id: registry_entries,
    )
    return entry, coordinator


def _assert_clean(result):
    dumped = json.dumps(result)
    for needle in (VIN, VIN.lower(), EMAIL, "LRW3E7FS5PC123456", *SECRETS.values()):
        assert needle not in dumped, needle
    for needle in (
        "-37.8",
        "144.9",
        "356938035643809",
        "89610123456789012345",
        "ABC123",
        "1234567",
        "Example St",
        "Somewhere",
        '"home"',
    ):
        assert needle not in dumped, needle
    return dumped


async def test_config_entry_diagnostics_redacts_and_keeps_field_shape(hass, setup):
    entry, coordinator = setup
    result = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    _assert_clean(result)

    config = result["config_entry"]["data"]
    assert config["country_code"] == "AU" and config["drive_side"] == "rhd"
    assert config["polling_interval"] == 5 and config["use_local_api"] is False
    assert config["username"] == "present" and config["password"] == "present"
    assert result["coordinator"]["update_interval_seconds"] == 300.0
    assert result["coordinator"]["stale_status_polls"] == {"VIN_1": 1}

    merged = result["vehicles"]["VIN_1"]["merged_payload"]
    maintenance = merged["additionalVehicleStatus"]["maintenanceStatus"]
    assert maintenance["mainBatteryStatus"]["voltage"] == 14.25
    assert maintenance["distanceToService"] == 32000
    position = merged["basicVehicleStatus"]["position"]
    assert position["latitude"] == diagnostics.REDACTED
    assert position["altitude"] == "20"
    assert merged["basicVehicleStatus"]["position"]["direction"] is None
    assert merged["note"] == (
        f"owner {diagnostics.REDACTED} car VIN_1 sim {diagnostics.REDACTED}"
    )
    assert merged["otherCar"] == diagnostics.REDACTED_VIN
    assert merged["imei"] == diagnostics.REDACTED

    trips = merged["journeyLog"]["data"]
    assert [trip["tripId"] for trip in trips] == [6, 5, 4]
    assert merged["journeyLog"]["_trips_omitted_by_diagnostics"] == 4
    assert trips[0]["startAddress"]["street"] == diagnostics.REDACTED

    listed = result["vehicles"]["VIN_1"]["vehicle_list_entry"]
    assert listed["vin"] == diagnostics.REDACTED
    assert listed["appModelCode"] == "CX1E-M"

    entities = {e["entity_id"]: e for e in result["entities"]}
    assert entities["sensor.zeekr_vin_1_battery_level"]["state"] == "72.6"
    assert entities["device_tracker.zeekr_vin_1_location"]["state"] == (
        diagnostics.REDACTED
    )

    # The live coordinator data is untouched by trimming and redaction.
    live = coordinator.data[VIN]
    assert len(live["journeyLog"]["data"]) == 7
    assert live["basicVehicleStatus"]["position"]["latitude"] == "-37.8136"


async def test_device_diagnostics_for_vehicle(hass, setup):
    entry, _ = setup
    device = SimpleNamespace(id="dev1", identifiers={(DOMAIN, VIN)})
    result = await diagnostics.async_get_device_diagnostics(hass, entry, device)
    _assert_clean(result)
    assert list(result["vehicles"]) == ["VIN_1"]
    assert len(result["entities"]) == 2


async def test_diagnostics_when_coordinator_not_loaded(hass, monkeypatch):
    monkeypatch.setattr(
        diagnostics.er, "async_entries_for_config_entry", lambda registry, entry_id: []
    )
    entry = SimpleNamespace(
        entry_id="missing",
        version=1,
        minor_version=2,
        state=SimpleNamespace(value="setup_retry"),
        data={"username": EMAIL, "password": ""},
        options={},
    )
    result = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    json.dumps(result)
    assert result["coordinator"]["loaded"] is False
    assert result["vehicles"] == {}
    assert result["config_entry"]["data"] == {
        "username": "present",
        "password": "absent",
    }


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("latitude", True),
        ("startLatitude", True),
        ("access_token", True),
        ("userId", True),
        ("vin", True),
        ("VIN", True),
        ("iccId", True),
        ("plateNo", True),
        ("mobile", True),
        ("ownerMobile", True),
        ("mobileNetwork", False),
        ("drivingSafetyStatus", False),
        ("latest", False),
        ("relHumSts", False),
        ("mainBatteryStatus", False),
        ("distanceToService", False),
        ("altitude", False),
        ("vinKeyless", False),
        ("temperatureUpdateTime", False),
    ],
)
def test_sensitive_key_matching(key, expected):
    assert diagnostics._is_sensitive_key(key) is expected


def test_no_status_field_is_redacted_except_by_design():
    hit = set()

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if diagnostics._is_sensitive_key(key):
                    hit.add(key)
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(FIXTURE["status"])
    assert hit == {"latitude", "longitude", "vin", "userId"}
