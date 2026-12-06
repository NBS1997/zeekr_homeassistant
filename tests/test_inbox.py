"""Tests for the message inbox: parsing, code extraction, events, sensors."""

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from custom_components.zeekr_ev import coordinator as coord_mod
from custom_components.zeekr_ev import extras
from custom_components.zeekr_ev import inbox

from .test_coordinator import _coordinator_with_vehicle, _vehicle_with_journey_log
from .test_sensor import _setup_sensors_for

VIN = "TESTVIN0000001234"


def _redirect(code="RVS", title_code="CHARGE_START_CONTENT"):
    return (
        "zeekr-overseas://route/openNative?isNeedLogin=true&path=/me/InboxMessageDetail"
        '&data={"vin":"%s","titleCode":"%s","code":"%s","descriptionCode":"%s",'
        '"operationResult":"0","feature":{"area":"SEA","sessionId":"123"}}'
        "&title=Charging&content=Charging+started." % (VIN, title_code, code, title_code)
    )


def _home(vehicle_sum=182, zeekr_sum=3, notice_id=376898058362839040):
    return {
        "success": True,
        "data": {
            "VEHICLE": {
                "name": "VEHICLE", "sum": vehicle_sum,
                "noticeDTO": {
                    "title": "Charging status reminder",
                    "content": "Charging started.",
                    "createTime": 1796528135434,
                    "redirectUrl": _redirect(),
                },
                "statistics": {
                    "NOTICE": {"id": notice_id, "unReadNum": vehicle_sum},
                    "ALERT": {"id": 376898017912971264, "unReadNum": 1},
                },
            },
            "ZEEKR": {
                "name": "ZEEKR", "sum": zeekr_sum,
                "noticeDTO": {"title": "Car share reminder",
                              "content": "The car share invitation has been updated.",
                              "createTime": 1796520000000, "redirectUrl": ""},
                "statistics": {"SYSTEM": {"id": 1, "unReadNum": zeekr_sum}},
            },
            "OTA": {"name": "OTA", "sum": 0, "noticeDTO": None},
        },
    }


def _list(ids=(733863460182302721, 733863460182302700)):
    return {
        "success": True,
        "data": {
            "pageNumber": 1, "pageSize": 20, "recordTotal": len(ids),
            "objects": [
                {"id": i, "title": "Charging status reminder",
                 "sendTime": 1796528135434, "detail": "Charging started.",
                 "read": False, "redirectUrl": _redirect()} for i in ids
            ],
            "lastPage": True, "firstPage": True,
        },
    }


# --- parsing ---------------------------------------------------------------

def test_parse_inbox_categories_and_codes():
    msgs = inbox.parse_messages(_list(), "NOTICE")
    out = inbox.parse_inbox(_home(), msgs)
    assert out["vehicleUnread"] == 182
    assert out["zeekrUnread"] == 3
    assert out["latest"]["title"] == "Charging status reminder"
    assert out["latest"]["content"] == "Charging started."
    assert out["latest"]["code"] == "RVS"
    assert out["latest"]["titleCode"] == "CHARGE_START_CONTENT"
    assert out["latest"]["time"] == datetime.fromtimestamp(1796528135434 / 1000, tz=timezone.utc)
    assert len(out["messages"]) == 2
    assert out["messages"][0]["code"] == "RVS"
    assert out["messages"][0]["subtype"] == "NOTICE"


def test_codes_from_redirect_strips_personal_data():
    codes = inbox._codes_from_redirect(_redirect())
    assert codes == {"code": "RVS", "titleCode": "CHARGE_START_CONTENT",
                     "descriptionCode": "CHARGE_START_CONTENT", "operationResult": "0"}
    # No VIN or session id leaks through.
    assert "vin" not in codes and VIN not in repr(codes) and "123" not in repr(codes)
    assert inbox._codes_from_redirect("") == {}
    assert inbox._codes_from_redirect(None) == {}


def test_parse_inbox_rejects_failure():
    assert inbox.parse_inbox({"success": False}, None) is None
    assert inbox.parse_inbox({"success": True, "data": None}, None) is None


def test_fetch_inbox_pulls_notice_and_alert():
    client = MagicMock()
    client.app_server_host = "https://host/overseas-app/"
    calls = []

    def fake_get(c, url):
        calls.append(url)
        if url.endswith("member/inbox/home"):
            return _home()
        if "customTypeId=376898017912971264" in url:  # ALERT
            return _list(ids=(733863460182302999,))
        return _list()  # NOTICE

    with patch("zeekr_ev_api.network.customGet", fake_get):
        out = inbox.fetch_inbox(client, VIN)
    assert out["vehicleUnread"] == 182
    assert any("member/inbox/home" in u for u in calls)
    # Both subtypes are listed.
    assert any("customTypeId=376898058362839040" in u for u in calls)  # NOTICE
    assert any("customTypeId=376898017912971264" in u for u in calls)  # ALERT
    subtypes = {m["subtype"] for m in out["messages"]}
    assert subtypes == {"NOTICE", "ALERT"}
    # Newest-first by id: the ALERT (highest id) is first.
    assert out["messages"][0]["id"] == 733863460182302999
    assert out["messages"][0]["subtype"] == "ALERT"


# --- coordinator events ----------------------------------------------------

@pytest.mark.asyncio
async def test_message_events_fire_only_for_new_ids():
    vehicle = _vehicle_with_journey_log(VIN)
    coordinator = _coordinator_with_vehicle(vehicle)
    fired = []
    coordinator.hass.bus = MagicMock()
    coordinator.hass.bus.async_fire = lambda n, d: fired.append((n, d))
    msgs = {"messages": [
        {"id": 100, "title": "A", "detail": "a", "code": "RVS", "titleCode": "X",
         "time": datetime(2026, 12, 6, tzinfo=timezone.utc)},
        {"id": 101, "title": "B", "detail": "b", "code": "RSM", "titleCode": "Y", "time": None},
    ]}
    coordinator._fire_message_events(VIN, msgs)  # first poll: record only
    assert fired == []
    msgs2 = {"messages": msgs["messages"] + [
        {"id": 102, "subtype": "ALERT", "title": "C", "detail": "c",
         "code": "THEFT", "titleCode": "Z", "time": None}]}
    coordinator._fire_message_events(VIN, msgs2)
    assert len(fired) == 1
    name, data = fired[0]
    assert name == "zeekr_ev_message" and data["code"] == "THEFT" and data["vin"] == VIN
    assert data["subtype"] == "ALERT"


@pytest.mark.asyncio
async def test_message_events_ignore_empty_and_non_dict():
    vehicle = _vehicle_with_journey_log(VIN)
    coordinator = _coordinator_with_vehicle(vehicle)
    coordinator.hass.bus = MagicMock()
    coordinator._fire_message_events(VIN, None)
    coordinator._fire_message_events(VIN, {"messages": []})
    coordinator.hass.bus.async_fire.assert_not_called()


@pytest.mark.asyncio
async def test_inbox_merged_via_extra_fetches():
    assert any(name == "messageInbox" and fn == "fetch_inbox"
               for name, fn, _ in extras.EXTRA_FETCHES)
    assert getattr(extras, "fetch_inbox") is inbox.fetch_inbox


# --- sensors ---------------------------------------------------------------

@pytest.mark.asyncio
async def test_inbox_sensors(monkeypatch):
    sensors = await _setup_sensors_for(monkeypatch, {
        "messageInbox": {
            "vehicleUnread": 182, "zeekrUnread": 3,
            "latest": {"title": "Charging status reminder", "content": "Charging started.",
                       "time": datetime(2026, 12, 6, 8, 45, tzinfo=timezone.utc),
                       "code": "RVS", "titleCode": "CHARGE_START_CONTENT"},
        },
    })
    assert sensors["vehicle_notices_unread"].native_value == 182
    assert sensors["app_notices_unread"].native_value == 3
    last = sensors["last_vehicle_message"]
    assert last.native_value == "Charging status reminder"
    attrs = last.extra_state_attributes
    assert attrs["content"] == "Charging started."
    assert attrs["code"] == "RVS"
    assert attrs["received"].startswith("2026-12-06")


@pytest.mark.asyncio
async def test_inbox_sensors_unknown_without_data(monkeypatch):
    sensors = await _setup_sensors_for(monkeypatch, {"basicVehicleStatus": {}})
    assert sensors["vehicle_notices_unread"].native_value is None
    assert sensors["last_vehicle_message"].native_value is None
    assert sensors["last_vehicle_message"].extra_state_attributes is None
