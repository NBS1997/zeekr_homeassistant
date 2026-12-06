"""Tests for remote-command outcome reporting."""

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.zeekr_ev.remote import async_remote_control

SETTING = {"serviceParameters": [{"key": "rhl", "value": "light-flash"}]}


def _vehicle(result, response=None):
    vehicle = MagicMock()
    vehicle.vin = "VIN1"
    if isinstance(result, Exception):
        vehicle.do_remote_control.side_effect = result
    else:
        vehicle.do_remote_control.return_value = result
    vehicle._client = SimpleNamespace(last_remote_control_response=response)
    return vehicle


def _coordinator():
    return SimpleNamespace(async_inc_invoke=AsyncMock())


async def test_accepted_command_returns_true_and_counts_invoke(hass, caplog):
    coordinator = _coordinator()
    vehicle = _vehicle(True)
    with caplog.at_level(logging.WARNING):
        accepted = await async_remote_control(
            hass, coordinator, vehicle, "start", "RHL", SETTING,
            action="flash blinkers", failure_message="Failed",
        )
    assert accepted is True
    vehicle.do_remote_control.assert_called_once_with("start", "RHL", SETTING)
    coordinator.async_inc_invoke.assert_awaited_once()
    assert "rejected" not in caplog.text


async def test_rejected_command_logs_and_raises_with_zeekr_reason(hass, caplog):
    vehicle = _vehicle(
        False, {"success": False, "code": "079021", "msg": "Vehicle is offline"}
    )
    with caplog.at_level(logging.WARNING):
        with pytest.raises(
            HomeAssistantError,
            match=r"Zeekr did not accept flash blinkers \(Vehicle is offline, code 079021\)",
        ):
            await async_remote_control(
                hass, _coordinator(), vehicle, "start", "RHL", SETTING,
                action="flash blinkers",
                failure_message="Zeekr did not accept flash blinkers",
            )
    assert "Zeekr rejected flash blinkers for VIN1 (service RHL, command start)" in caplog.text
    assert "Vehicle is offline, code 079021" in caplog.text


async def test_rejected_command_without_response_says_no_reason(hass, caplog):
    vehicle = _vehicle(False, None)
    with caplog.at_level(logging.WARNING):
        with pytest.raises(HomeAssistantError, match=r"^Failed$"):
            await async_remote_control(
                hass, _coordinator(), vehicle, "start", "RWS", SETTING,
                action="ventilate windows", failure_message="Failed",
            )
    assert "no reason returned" in caplog.text


async def test_rejected_command_without_failure_message_returns_false(hass, caplog):
    vehicle = _vehicle(False, {"success": False, "code": 1001})
    with caplog.at_level(logging.WARNING):
        accepted = await async_remote_control(
            hass, _coordinator(), vehicle, "start", "ZAF", SETTING,
            action="turn on Defroster",
        )
    assert accepted is False
    assert "Zeekr rejected turn on Defroster" in caplog.text
    assert "code 1001" in caplog.text


async def test_command_exception_is_logged_and_reraised(hass, caplog):
    vehicle = _vehicle(RuntimeError("network down"))
    with caplog.at_level(logging.WARNING):
        with pytest.raises(RuntimeError, match="network down"):
            await async_remote_control(
                hass, _coordinator(), vehicle, "start", "RHL", SETTING,
                action="flash blinkers", failure_message="Failed",
            )
    assert "Zeekr command failed: flash blinkers for VIN1" in caplog.text


async def test_button_press_rejected_raises_instead_of_passing_silently(hass):
    from custom_components.zeekr_ev.button import ZeekrFlashBlinkersButton

    coordinator = MagicMock()
    coordinator.async_inc_invoke = AsyncMock()
    vehicle = _vehicle(False, {"success": False, "msg": "Not authorised"})
    coordinator.get_vehicle_by_vin.return_value = vehicle
    button = ZeekrFlashBlinkersButton(coordinator, "VIN1")
    button.hass = hass
    with pytest.raises(HomeAssistantError, match="Not authorised"):
        await button.async_press()


async def test_heartbeat_sent_before_command_when_enabled(hass):
    calls = []
    coordinator = SimpleNamespace(
        async_inc_invoke=AsyncMock(),
        command_heartbeat=True,
        record_heartbeat=MagicMock(),
    )
    vehicle = _vehicle(True)
    vehicle.do_remote_control.side_effect = lambda *a: calls.append("command") or True

    def fake_heartbeat(client, vin):
        calls.append("heartbeat")
        return {"ok": True, "code": "000000", "variant": "vin"}

    with patch("custom_components.zeekr_ev.remote.send_heartbeat", fake_heartbeat):
        await async_remote_control(
            hass, coordinator, vehicle, "start", "RHL", SETTING,
            action="flash blinkers",
        )
    assert calls == ["heartbeat", "command"]
    coordinator.record_heartbeat.assert_called_once_with(
        {"ok": True, "code": "000000", "variant": "vin"}
    )


async def test_no_heartbeat_when_disabled(hass):
    vehicle = _vehicle(True)
    heartbeat = MagicMock()
    with patch("custom_components.zeekr_ev.remote.send_heartbeat", heartbeat):
        await async_remote_control(
            hass, _coordinator(), vehicle, "start", "RHL", SETTING,
            action="flash blinkers",
        )
    heartbeat.assert_not_called()
    vehicle.do_remote_control.assert_called_once()


async def test_heartbeat_failure_does_not_block_command(hass):
    coordinator = SimpleNamespace(async_inc_invoke=AsyncMock(), command_heartbeat=True)
    vehicle = _vehicle(True)
    with patch(
        "custom_components.zeekr_ev.remote.send_heartbeat",
        MagicMock(side_effect=RuntimeError("boom")),
    ):
        accepted = await async_remote_control(
            hass, coordinator, vehicle, "start", "RHL", SETTING,
            action="flash blinkers",
        )
    assert accepted is True
