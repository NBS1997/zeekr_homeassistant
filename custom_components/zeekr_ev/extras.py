"""Read-only endpoints the zeekr_ev_api library does not wrap (yet).

Found by the endpoint sweep (tools/probe_sweep.py on the
diagnostics/endpoint-sweep branch) to be open to a *shared* account on the AU
gateway:

* ``ms-mno-service/.../data/usage/info`` -- the car eSIM's data plan
  (``total`` / ``usage`` / ``remain`` in GB, plus ``simStatus``).
* ``ms-tsp-user-vehicle/.../share/accept-list`` -- shares this account has
  received; for a shared account it carries the share's ``expireTime`` and
  the granted ``function`` list.

Also, found in the 1.5.5 app and open to a shared account:

* ``ms-vehicle-status/.../status/powerMode`` -- the car's power mode code
  (not in the v1 status payload).
* ``ms-app-bff/.../remoteControl/queryAirConSchedule`` -- climate schedule
  plus a cabin-climate block with per-seat heat levels (``drvHeatLv`` etc.),
  which the v1 status payload lacks.
* ``ms-charge-manage/.../charge/getLatestDischargeSoc`` -- the V2L
  discharge cut-off SoC.

Each has its own cadence (``EXTRA_FETCHES``): live values every poll, slow
ones every few hours. Requests are signed with the
library's own network layer, so they look exactly like its other calls.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from .inbox import MESSAGE_FETCH_INTERVAL
from .inbox import fetch_inbox  # noqa: F401 - resolved via getattr(extras, ...)

DATA_USAGE_PATH = "ms-mno-service/api/v1.0/app/vehicle/data/usage/info"
SHARE_ACCEPT_LIST_PATH = (
    "ms-tsp-user-vehicle/api/v1.0/vehicle-shares/share/accept-list"
)

POWER_MODE_PATH = "ms-vehicle-status/api/v1.0/vehicle/status/powerMode"
CABIN_CLIMATE_PATH = "ms-app-bff/api/v1.0/remoteControl/queryAirConSchedule"
DISCHARGE_SOC_PATH = "ms-charge-manage/api/v1.0/charge/getLatestDischargeSoc"

# Data usage, share expiry and the V2L limit change over hours/days.
SLOW_FETCH_INTERVAL = timedelta(hours=6)
# Power mode and seat heating are live state: fetch on every poll.
EVERY_POLL = timedelta(0)

SEAT_HEAT_FIELDS = {
    "driver": "drvHeatLv",
    "passenger": "passHeatLv",
    "rear_left": "rlHeatLv",
    "rear_right": "rrHeatLv",
}


def _join(base: str, path: str) -> str:
    return base.rstrip("/") + "/" + path.lstrip("/")


def _signed_get(client: Any, vin: str, path: str) -> Any:
    """One signed GET with the VIN header, via zeekr_ev_api's network layer."""
    from zeekr_ev_api import network

    headers = client.logged_in_headers.copy()
    headers["X-VIN"] = client._get_encrypted_vin(vin)
    return network.appSignedGet(
        client, _join(client.region_login_server, path), headers=headers
    )


def _ok_data(resp: Any) -> Any:
    """The ``data`` block of a successful response, else None."""
    if isinstance(resp, dict) and resp.get("success") is True:
        return resp.get("data")
    return None


def parse_data_usage(resp: Any) -> dict | None:
    """Normalise the data-usage response to floats (GB) + sim status."""
    data = _ok_data(resp)
    if not isinstance(data, dict):
        return None
    out: dict[str, Any] = {}
    for key in ("total", "usage", "remain"):
        try:
            out[key] = float(data[key])
        except (KeyError, TypeError, ValueError):
            out[key] = None
    if all(out[k] is None for k in ("total", "usage", "remain")):
        return None
    out["simStatus"] = data.get("simStatus")
    out["queryTime"] = data.get("queryTimeMillis")
    return out


def parse_share_info(resp: Any, vin: str) -> dict | None:
    """Pick this VIN's received-share record; keep only non-personal fields.

    The record also carries owner/recipient names, emails and phone numbers;
    those are deliberately dropped so they never reach HA state or the
    recorder.
    """
    data = _ok_data(resp)
    if not isinstance(data, dict):
        return None
    items = data.get("data") or []
    record = next(
        (i for i in items if isinstance(i, dict) and i.get("vin") == vin), None
    )
    if record is None:
        return None
    expire = record.get("expireTime")
    expires_at = None
    if isinstance(expire, (int, float)) and expire > 0:
        # Seconds in the observed payload; tolerate ms just in case.
        seconds = expire / 1000 if expire > 10**11 else expire
        expires_at = datetime.fromtimestamp(seconds, tz=timezone.utc)
    return {
        "expiresAt": expires_at,
        "functions": list(record.get("function") or []),
        "status": record.get("status"),
        "shareType": record.get("shareType"),
    }


def fetch_data_usage(client: Any, vin: str) -> dict | None:
    """Blocking: fetch + parse data usage. Run in the executor."""
    return parse_data_usage(_signed_get(client, vin, DATA_USAGE_PATH))


def fetch_share_info(client: Any, vin: str) -> dict | None:
    """Blocking: fetch + parse this VIN's received share. Run in the executor."""
    return parse_share_info(_signed_get(client, vin, SHARE_ACCEPT_LIST_PATH), vin)


def _to_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: Any) -> int | None:
    number = _to_float(value)
    return None if number is None else int(number)


def parse_power_mode(resp: Any) -> dict | None:
    """``{"powerMode": "0"}`` -> ``{"code": 0}``. Meaning of codes unconfirmed."""
    data = _ok_data(resp)
    if not isinstance(data, dict):
        return None
    code = _to_int(data.get("powerMode"))
    return None if code is None else {"code": code}


def parse_cabin_climate(resp: Any) -> dict | None:
    """Seat heat levels (0-3) from the climate-schedule response."""
    data = _ok_data(resp)
    if not isinstance(data, dict):
        return None
    climate = (data.get("vehicleStatus") or {}).get("climateStatus")
    if not isinstance(climate, dict):
        return None
    levels = {seat: _to_int(climate.get(field))
              for seat, field in SEAT_HEAT_FIELDS.items()}
    if all(v is None for v in levels.values()):
        return None
    return {"seatHeatLevel": levels}


def parse_discharge_soc(resp: Any) -> dict | None:
    """V2L discharge limit: ``{"soc": "20", "socTime": "..."}``."""
    data = _ok_data(resp)
    if not isinstance(data, dict):
        return None
    soc = _to_float(data.get("soc"))
    if soc is None:
        return None
    return {"soc": soc, "updated": data.get("socTime")}


def fetch_power_mode(client: Any, vin: str) -> dict | None:
    """Blocking: fetch + parse power mode. Run in the executor."""
    return parse_power_mode(_signed_get(client, vin, POWER_MODE_PATH))


def fetch_cabin_climate(client: Any, vin: str) -> dict | None:
    """Blocking: fetch + parse seat heat levels. Run in the executor."""
    return parse_cabin_climate(_signed_get(client, vin, CABIN_CLIMATE_PATH))


def fetch_discharge_soc(client: Any, vin: str) -> dict | None:
    """Blocking: fetch + parse the V2L discharge limit. Run in the executor."""
    return parse_discharge_soc(_signed_get(client, vin, DISCHARGE_SOC_PATH))


# (data key, fetch function name, interval). Looked up by name at call time
# so tests can patch the module's functions.
EXTRA_FETCHES: tuple[tuple[str, str, timedelta], ...] = (
    ("dataUsage", "fetch_data_usage", SLOW_FETCH_INTERVAL),
    ("shareInfo", "fetch_share_info", SLOW_FETCH_INTERVAL),
    ("dischargeLimit", "fetch_discharge_soc", SLOW_FETCH_INTERVAL),
    ("powerMode", "fetch_power_mode", EVERY_POLL),
    ("cabinClimate", "fetch_cabin_climate", EVERY_POLL),
    ("messageInbox", "fetch_inbox", MESSAGE_FETCH_INTERVAL),
)
