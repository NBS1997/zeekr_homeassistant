"""Mark this client as the account's online device before a remote command.

The stock Zeekr app POSTs ``ms-app-online-manager/api/v1.0/app/hb`` continuously
while it is open, and openzeekr (built from captures of the stock app) found the
car only executes cloud commands for the account's *online* device; without it
the cloud can answer 037005 "execution failed" or accept a command the car never
runs. zeekr_ev_api never sends it, so we send one right before each command.

The heartbeat is per account, so HA's shared account does not take the "online"
slot from the owner's phone.

Ported from stormshaker/zeekr_homeassistant (branch ``command-result``), which
tried the header variants below against a capture of the iOS app. Everything
here is best effort: it never raises, so a failed heartbeat cannot block the
command that follows.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

_LOGGER = logging.getLogger(__name__)

HEARTBEAT_PATH = "ms-app-online-manager/api/v1.0/app/hb"
HEARTBEAT_OK = "000000"

# (name, extra headers, hbType), tried in order until one answers 000000. The
# Android app (openzeekr) sends hbType 3; the iOS app sends X-VIN, X-PROJECT-ID
# "ZEEKR" (the library sends "ZEEKR_SEA") and hbType 4. The variant that works
# is remembered on the client, so later heartbeats are a single request.
HB_VARIANTS: tuple[tuple[str, dict[str, str], int], ...] = (
    ("vin", {}, 3),
    ("vin+project", {"X-PROJECT-ID": "ZEEKR"}, 3),
    ("vin+project+hbType4", {"X-PROJECT-ID": "ZEEKR"}, 4),
)
_WORKING_ATTR = "_zeekr_ha_hb_variant"


def send_heartbeat(client: Any, vin: str | None = None) -> dict[str, Any]:
    """Send app/hb for ``client``. Never raises.

    Returns ``{"ok": bool, "code": str | None, "variant": str | None}``.
    Runs blocking I/O, so call it from an executor.
    """
    try:
        from zeekr_ev_api import network
    except Exception as err:  # noqa: BLE001 - library missing/changed
        _LOGGER.debug("Zeekr app/hb unavailable: %s", err)
        return {"ok": False, "code": None, "variant": None}

    base = (getattr(client, "region_login_server", None) or "").rstrip("/")
    if not base:
        return {"ok": False, "code": None, "variant": None}
    headers_in = getattr(client, "logged_in_headers", None) or {}
    device_id = headers_in.get("x-device-id") or headers_in.get("X-DEVICE-ID") or ""

    working = getattr(client, _WORKING_ATTR, None)
    order = [working] if isinstance(working, int) else range(len(HB_VARIANTS))
    code: str | None = None
    for index in order:
        name, extra, hb_type = HB_VARIANTS[index]
        body = {
            "deviceId": device_id,
            "deviceType": 1,
            "hbType": hb_type,
            "ts": int(time.time() * 1000),
        }
        headers = dict(extra)
        try:
            if vin:
                headers["X-VIN"] = client._get_encrypted_vin(vin)
            resp = network.appSignedPost(
                client,
                f"{base}/{HEARTBEAT_PATH}",
                json.dumps(body, separators=(",", ":")),
                extra_headers=headers,
            )
        except Exception as err:  # noqa: BLE001 - never block the command
            _LOGGER.debug("Zeekr app/hb (%s) failed: %s", name, err)
            continue
        code = resp.get("code") if isinstance(resp, dict) else None
        if code == HEARTBEAT_OK:
            if working != index:
                _LOGGER.debug("Zeekr app/hb accepted with variant %s", name)
            try:
                setattr(client, _WORKING_ATTR, index)
            except Exception:  # noqa: BLE001
                pass
            return {"ok": True, "code": code, "variant": name}
        _LOGGER.debug(
            "Zeekr app/hb (%s) answered code=%s msg=%s",
            name,
            code,
            resp.get("msg") if isinstance(resp, dict) else resp,
        )

    # The remembered variant stopped working (or none ever did): try them all
    # again next time.
    try:
        setattr(client, _WORKING_ATTR, None)
    except Exception:  # noqa: BLE001
        pass
    return {"ok": False, "code": code, "variant": None}
