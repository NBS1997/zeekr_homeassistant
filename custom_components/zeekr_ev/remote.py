"""Send remote commands to the vehicle and report the outcome.

zeekr_ev_api's do_remote_control returns only whether the Zeekr cloud
accepted a command. Several entities ignored that result, so a rejected
command looked like a successful one: nothing in the log, no error in the
UI, and an optimistic state the car never reached.

Every command now goes through async_remote_control, which logs a rejection
at WARNING with the service id and command, and adds Zeekr's own code and
message when the library exposes the response (as
``last_remote_control_response`` on the client). It raises
HomeAssistantError when the caller passes failure_message, so the UI shows
the failure instead of a false success.

When the coordinator has ``command_heartbeat`` enabled, each command is
preceded by an app/hb heartbeat (see heartbeat.py) so this client is the
account's online device when the car is asked to act.
"""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .heartbeat import send_heartbeat

_LOGGER = logging.getLogger(__name__)


def _rejection_reason(vehicle: Any) -> str:
    """Return Zeekr's code and message for the last command, if available."""
    client = getattr(vehicle, "_client", None)
    response = getattr(client, "last_remote_control_response", None)
    if not isinstance(response, Mapping):
        return ""
    code = response.get("code")
    message = response.get("msg") or response.get("message") or response.get("error")
    parts = []
    if message not in (None, ""):
        parts.append(str(message))
    if code not in (None, ""):
        parts.append(f"code {code}")
    return f" ({', '.join(parts)})" if parts else ""


async def _async_heartbeat(hass: HomeAssistant, coordinator: Any, vehicle: Any) -> None:
    """Send app/hb before a command when enabled. Never raises."""
    if getattr(coordinator, "command_heartbeat", False) is not True:
        return
    client = getattr(vehicle, "_client", None)
    if client is None:
        return
    try:
        result = await hass.async_add_executor_job(
            send_heartbeat, client, getattr(vehicle, "vin", None)
        )
    except Exception as err:  # noqa: BLE001 - best effort
        _LOGGER.debug("Zeekr heartbeat before command failed: %s", err)
        return
    record = getattr(coordinator, "record_heartbeat", None)
    if callable(record):
        record(result)


async def async_remote_control(
    hass: HomeAssistant,
    coordinator: Any,
    vehicle: Any,
    command: str,
    service_id: str,
    setting: dict[str, Any],
    *,
    action: str,
    failure_message: str | None = None,
) -> bool:
    """Send one remote command and log or raise if Zeekr does not accept it.

    Returns True when Zeekr accepted the command. When it did not, logs a
    warning and either raises HomeAssistantError (if failure_message is
    given) or returns False so the caller can handle it.

    Acceptance means the Zeekr cloud took the command; the car can still
    ignore it, which only a later poll shows.
    """
    await coordinator.async_inc_invoke()
    vin = getattr(vehicle, "vin", "unknown")
    await _async_heartbeat(hass, coordinator, vehicle)
    try:
        accepted = await hass.async_add_executor_job(
            vehicle.do_remote_control, command, service_id, setting
        )
    except Exception as err:
        _LOGGER.warning(
            "Zeekr command failed: %s for %s (service %s, command %s): %s",
            action,
            vin,
            service_id,
            command,
            err,
        )
        raise

    if accepted:
        _LOGGER.debug(
            "Zeekr accepted %s for %s (service %s, command %s)",
            action,
            vin,
            service_id,
            command,
        )
        return True

    reason = _rejection_reason(vehicle)
    _LOGGER.warning(
        "Zeekr rejected %s for %s (service %s, command %s)%s",
        action,
        vin,
        service_id,
        command,
        reason or " - no reason returned",
    )
    if failure_message is not None:
        raise HomeAssistantError(f"{failure_message}{reason}")
    return False
