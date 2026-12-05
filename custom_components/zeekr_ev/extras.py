"""Read-only endpoints the zeekr_ev_api library does not wrap (yet).

Found by the endpoint sweep (tools/probe_sweep.py on the
diagnostics/endpoint-sweep branch) to be open to a *shared* account on the AU
gateway:

* ``ms-mno-service/.../data/usage/info`` -- the car eSIM's data plan
  (``total`` / ``usage`` / ``remain`` in GB, plus ``simStatus``).
* ``ms-tsp-user-vehicle/.../share/accept-list`` -- shares this account has
  received; for a shared account it carries the share's ``expireTime`` and
  the granted ``function`` list.

Both change slowly, so the coordinator fetches them on their own long cadence
(``SLOW_FETCH_INTERVAL``), not every poll. Requests are signed with the
library's own network layer, so they look exactly like its other calls.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

DATA_USAGE_PATH = "ms-mno-service/api/v1.0/app/vehicle/data/usage/info"
SHARE_ACCEPT_LIST_PATH = (
    "ms-tsp-user-vehicle/api/v1.0/vehicle-shares/share/accept-list"
)

# Data usage and share expiry change over hours/days, not minutes.
SLOW_FETCH_INTERVAL = timedelta(hours=6)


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
