"""Send a navigation destination to the car ("send to car").

Reverse-engineered from the 1.5.5 app: ``CarMapSncViewModel.sendToCar`` ->
``POST ms-lbs-service/api/v2.0/sendToCar`` with an ``LBSFriendSendToCarRequestBean``
body. The app hardcodes ``csys`` = ``WGS-84`` (plain GPS lat/lon) and leaves
``city``/``content`` empty; ``source`` = "zeekr" (``com.zeekr.global.b.f12788d``,
the app's default; OpenZeekr sends the same). The VIN rides in
the ``X-VIN`` header, like the other remote-control calls. Signed with the
client's normal keys/session -- no extra credentials.

This actuates the car (it pushes a destination the driver then confirms on the
head unit), so it is exposed as an explicit service, never polled.
"""

from __future__ import annotations

import json
from typing import Any

SEND_TO_CAR_PATH = "ms-lbs-service/api/v2.0/sendToCar"

# What the official app sends (com.zeekr.global.b.f12788d = "zeekr"); the
# gateway records it as source 0. 10 Dec 2026: sends with "1" (recorded as
# source 1) were accepted and routed to the head unit but never shown, while
# the official app's sends and a "zeekr" send from the shared account were.
SOURCE_APP = "zeekr"
COORD_SYSTEM = "WGS-84"


def send_to_car(
    client: Any,
    vin: str,
    latitude: float,
    longitude: float,
    name: str = "Destination",
    address: str = "",
) -> Any:
    """Blocking: push a destination to the car. Run in the executor.

    Returns the raw gateway response (``code`` "000000" on success).
    """
    from zeekr_ev_api import network

    body = {
        # The app always fills this (the POI's address line); never send it
        # empty. Falls back to the destination name.
        "address": address or name or "Destination",
        "city": "",
        "content": "",
        "csys": COORD_SYSTEM,
        "latitude": float(latitude),
        "longitude": float(longitude),
        "name": name or "Destination",
        "source": SOURCE_APP,
    }
    url = client.region_login_server.rstrip("/") + "/" + SEND_TO_CAR_PATH
    headers = {"X-VIN": client._get_encrypted_vin(vin)}
    return network.appSignedPost(
        client, url, json.dumps(body, separators=(",", ":")), extra_headers=headers
    )


def is_ok(resp: Any) -> bool:
    """Whether the gateway accepted the destination."""
    return isinstance(resp, dict) and (
        resp.get("success") is True or str(resp.get("code")) == "000000"
    )
