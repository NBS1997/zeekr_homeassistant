"""Diagnostics support for the Zeekr EV integration.

Adds Home Assistant's standard "Download diagnostics" action, on both the
integration entry and the vehicle device:

    Settings > Devices & services > Zeekr EV API Integration
        > three-dot menu > Download diagnostics

The download holds the raw payloads the coordinator fetched on its last poll,
so that fields the integration does not expose yet can be found and mapped to
new entities.

Local only. This module reads what the coordinator already holds in memory. It
makes no request to the Zeekr API and sends no command to the vehicle.

Redaction, applied to everything before it leaves this module:

* VINs are replaced with VIN_1, VIN_2, ... wherever they occur, including
  inside entity ids and dictionary keys.
* Config entry data is allow-listed. Only non-secret settings are shown;
  credentials and app secrets are reported as "present" or "absent", never by
  value.
* Values under keys that name credentials, location, contact details or
  hardware identifiers are replaced with REDACTED. None, empty strings and
  booleans are left alone, so it stays visible whether the car populates the
  field.
* Email addresses, VIN-shaped strings and runs of 14 or more digits (IMEI,
  IMSI, ICCID) are redacted wherever they appear in a string.
* The journey log is cut down to the most recent trips.
* The device tracker's state is withheld.

Redaction is pattern based, so read the file through before posting it
anywhere public.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntry

from .const import (
    CONF_COUNTRY_CODE,
    CONF_DRIVE_SIDE,
    CONF_POLLING_INTERVAL,
    CONF_USE_LOCAL_API,
    DOMAIN,
    INTEGRATION_VERSION,
)

REDACTED = "**REDACTED**"
REDACTED_VIN = "**REDACTED_VIN**"

# Trips kept from the journey log. Field names are what matter here; a full
# log only adds bulk and travel history.
MAX_TRIPS = 3

# Config entry keys whose values are safe to show. Every other key in
# entry.data / entry.options is reported by presence only.
SAFE_ENTRY_KEYS = frozenset(
    {
        CONF_COUNTRY_CODE,
        CONF_DRIVE_SIDE,
        CONF_POLLING_INTERVAL,
        CONF_USE_LOCAL_API,
    }
)

# Matched against the key with case and punctuation removed, so "user_id",
# "userId" and "UserID" all normalise to "userid".
SENSITIVE_KEY_PARTS = (
    # Credentials
    "token",
    "password",
    "passwd",
    "secret",
    "authorization",
    "cookie",
    "signature",
    "hmac",
    "privatekey",
    "publickey",
    # Location
    "latitude",
    "longitude",
    "address",
    # Contact details and identity
    "email",
    "phone",
    "mobileno",
    "mobilenum",
    "msisdn",
    "nickname",
    "realname",
    "username",
    "userid",
    "ownerid",
    "accountid",
    "customerid",
    "idcard",
    "avatar",
    # Hardware and registration identifiers
    "iccid",
    "imsi",
    "imei",
    "serialnumber",
    "plate",
    "license",
    "licence",
    "engineno",
    "motorno",
)
SENSITIVE_KEYS_EXACT = frozenset({"vin", "lat", "lon", "lng", "sn", "mac", "ip"})
# "mobile" and "ownerMobile" are phone numbers; "mobileNetwork" is not.
SENSITIVE_KEY_ENDINGS = ("mobile",)

# An int this large cannot be an epoch timestamp in milliseconds (13 digits
# until the year 2286), so treat it as an identifier.
_IDENTIFIER_INT_FLOOR = 10**13

_KEY_NORMALISE_RE = re.compile(r"[^a-z0-9]")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_VIN_SHAPED_RE = re.compile(r"(?<![A-Za-z0-9])[A-HJ-NPR-Z0-9]{17}(?![A-Za-z0-9])")
# Not preceded by a digit or a decimal point, so long fractions survive.
_LONG_DIGITS_RE = re.compile(r"(?<![\d.])\d{14,}(?!\d)")


def _is_sensitive_key(key: str) -> bool:
    """Return True if a key names something that must not be exported."""
    normalised = _KEY_NORMALISE_RE.sub("", key.lower())
    if normalised in SENSITIVE_KEYS_EXACT:
        return True
    if normalised.endswith(SENSITIVE_KEY_ENDINGS):
        return True
    return any(part in normalised for part in SENSITIVE_KEY_PARTS)


def _redact_vin_shaped(match: re.Match[str]) -> str:
    """Redact a 17-character token only if it mixes letters and digits."""
    token = match.group(0)
    if any(char.isdigit() for char in token) and any(char.isalpha() for char in token):
        return REDACTED_VIN
    return token


def _scrub_text(text: str, vin_labels: Mapping[str, str]) -> str:
    """Remove identifiers from a string."""
    for vin, label in vin_labels.items():
        text = text.replace(vin, label)
        text = text.replace(vin.lower(), label.lower())
        text = text.replace(vin.upper(), label)
    text = _EMAIL_RE.sub(REDACTED, text)
    text = _VIN_SHAPED_RE.sub(_redact_vin_shaped, text)
    return _LONG_DIGITS_RE.sub(REDACTED, text)


def _scrub(value: Any, vin_labels: Mapping[str, str], sensitive: bool = False) -> Any:
    """Return a JSON-safe, redacted copy of a value.

    ``sensitive`` is inherited by everything below a sensitive key, so a nested
    block such as an address keeps its structure while every leaf is redacted.
    """
    if isinstance(value, Mapping):
        return {
            _scrub_text(str(key), vin_labels): _scrub(
                item, vin_labels, sensitive or _is_sensitive_key(str(key))
            )
            for key, item in value.items()
        }
    if isinstance(value, (set, frozenset)):
        value = sorted(value, key=repr)
    if isinstance(value, (list, tuple)):
        return [_scrub(item, vin_labels, sensitive) for item in value]
    if value is None or isinstance(value, bool):
        return value
    if sensitive:
        return value if value == "" else REDACTED
    if isinstance(value, int):
        return REDACTED if abs(value) >= _IDENTIFIER_INT_FLOOR else value
    if isinstance(value, float):
        return value
    if isinstance(value, str):
        return _scrub_text(value, vin_labels)
    return _scrub_text(repr(value), vin_labels)


def _as_number(value: Any) -> float:
    """Best-effort numeric sort key; payload numbers often arrive as strings."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _latest_trips(trips: list) -> list:
    """Return the most recent MAX_TRIPS trips, newest first."""
    return sorted(
        trips,
        key=lambda trip: _as_number(
            trip.get("startTime") if isinstance(trip, Mapping) else None
        ),
        reverse=True,
    )[:MAX_TRIPS]


def _trim_journey_log(journey_log: Any) -> Any:
    """Cut a journey log down to its most recent trips."""
    if isinstance(journey_log, Mapping):
        # Owner pulls expose the rows under both "data" and "list"; trim each so
        # a large history can't bloat the diagnostics export through either key.
        trimmed: dict | None = None
        for key in ("data", "list"):
            trips = journey_log.get(key)
            if isinstance(trips, list) and len(trips) > MAX_TRIPS:
                if trimmed is None:
                    trimmed = dict(journey_log)
                trimmed[key] = _latest_trips(trips)
                trimmed["_trips_omitted_by_diagnostics"] = len(trips) - MAX_TRIPS
        return trimmed if trimmed is not None else journey_log
    if isinstance(journey_log, list) and len(journey_log) > MAX_TRIPS:
        return _latest_trips(journey_log)
    return journey_log


def _trim_payloads(payloads: Any) -> Any:
    """Return a shallow copy of a payload dict with its journey log trimmed."""
    if not isinstance(payloads, Mapping):
        return payloads
    trimmed = dict(payloads)
    if "journeyLog" in trimmed:
        trimmed["journeyLog"] = _trim_journey_log(trimmed["journeyLog"])
    return trimmed


def _presence_map(values: Mapping[str, Any]) -> dict[str, Any]:
    """Show allow-listed settings by value and everything else by presence."""
    return {
        str(key): value
        if key in SAFE_ENTRY_KEYS
        else ("absent" if value in (None, "") else "present")
        for key, value in values.items()
    }


def _vin_labels(coordinator: Any) -> dict[str, str]:
    """Map each known VIN to a stable placeholder."""
    vins: list[str] = [
        vehicle.vin for vehicle in getattr(coordinator, "vehicles", None) or []
    ]
    vins.extend((getattr(coordinator, "data", None) or {}).keys())
    unique = dict.fromkeys(vin for vin in vins if isinstance(vin, str) and vin)
    return {vin: f"VIN_{index}" for index, vin in enumerate(unique, start=1)}


def _describe_entities(
    hass: HomeAssistant,
    entry: ConfigEntry,
    vin_labels: Mapping[str, str],
    device_id: str | None,
) -> list[dict[str, Any]]:
    """List this entry's entities with their current state.

    Seeing the state next to the raw payload is what lets a field be matched to
    the entity that already reads it.
    """
    registry = er.async_get(hass)
    described: list[dict[str, Any]] = []
    for reg_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if device_id is not None and reg_entry.device_id != device_id:
            continue
        state = hass.states.get(reg_entry.entity_id)
        if state is None:
            state_value = None
        elif reg_entry.domain == "device_tracker":
            state_value = REDACTED
        else:
            state_value = state.state
        described.append(
            {
                "entity_id": reg_entry.entity_id,
                "name": reg_entry.name or reg_entry.original_name,
                "unique_id": reg_entry.unique_id,
                "disabled_by": reg_entry.disabled_by,
                "entity_category": reg_entry.entity_category,
                "state": state_value,
                "unit": state.attributes.get("unit_of_measurement") if state else None,
            }
        )
    described.sort(key=lambda item: item["entity_id"])
    return _scrub(described, vin_labels)


def _build_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry, device: DeviceEntry | None
) -> dict[str, Any]:
    """Assemble the diagnostics payload for an entry, or for one vehicle."""
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    vin_labels = _vin_labels(coordinator)
    data: Mapping[str, Any] = getattr(coordinator, "data", None) or {}
    last_secondary: Mapping[str, Any] = (
        getattr(coordinator, "_last_secondary", None) or {}
    )

    # A vehicle device is identified by (DOMAIN, vin); the integration's own
    # service devices are identified by (DOMAIN, entry_id) and are not filtered.
    only_vin: str | None = None
    if device is not None:
        only_vin = next(
            (
                identifier
                for domain, identifier in device.identifiers
                if domain == DOMAIN and identifier in vin_labels
            ),
            None,
        )

    vehicles: dict[str, Any] = {}
    for vin, label in vin_labels.items():
        if only_vin is not None and vin != only_vin:
            continue
        vehicle = next(
            (
                item
                for item in getattr(coordinator, "vehicles", None) or []
                if item.vin == vin
            ),
            None,
        )
        vehicles[label] = {
            # The untouched vehicle-list entry: model codes and capability flags.
            "vehicle_list_entry": _scrub(getattr(vehicle, "data", None), vin_labels),
            # What every entity reads: the primary status with the secondary
            # endpoints merged in by the coordinator.
            "merged_payload": _scrub(_trim_payloads(data.get(vin)), vin_labels),
            # The same secondary endpoints as returned, before merging.
            "secondary_payloads": _scrub(
                _trim_payloads(last_secondary.get(vin)), vin_labels
            ),
        }

    update_interval = getattr(coordinator, "update_interval", None)
    request_stats = getattr(coordinator, "request_stats", None)

    return {
        "integration": {
            "version": INTEGRATION_VERSION,
            "api_library_version": getattr(coordinator, "api_version", None),
        },
        "config_entry": {
            "state": _scrub(getattr(entry.state, "value", entry.state), vin_labels),
            "version": f"{entry.version}.{getattr(entry, 'minor_version', 1)}",
            "data": _presence_map(entry.data),
            "options": _presence_map(entry.options),
        },
        "coordinator": {
            "loaded": coordinator is not None,
            "last_update_success": getattr(coordinator, "last_update_success", None),
            "latest_poll_time": getattr(coordinator, "latest_poll_time", None),
            "update_interval_seconds": update_interval.total_seconds()
            if update_interval is not None
            else None,
            "vehicle_count": len(vin_labels),
            "command_heartbeat": getattr(coordinator, "command_heartbeat", None),
            "last_heartbeat": getattr(coordinator, "last_heartbeat", None),
            "stale_status_polls": _scrub(
                getattr(coordinator, "_stale_count", None) or {}, vin_labels
            ),
            "refrigeration_box_support": _scrub(
                getattr(coordinator, "_vtm_support", None) or {}, vin_labels
            ),
            "request_stats": _scrub(request_stats.as_dict(), vin_labels)
            if request_stats is not None
            else None,
        },
        "vehicles": vehicles,
        "entities": _describe_entities(
            hass,
            entry,
            vin_labels,
            device.id if only_vin is not None and device is not None else None,
        ),
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    return _build_diagnostics(hass, entry, None)


async def async_get_device_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry, device: DeviceEntry
) -> dict[str, Any]:
    """Return diagnostics for one vehicle device."""
    return _build_diagnostics(hass, entry, device)
