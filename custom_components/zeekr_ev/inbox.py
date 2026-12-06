"""The car's message inbox on the overseas app host.

The zeekr_ev_api client already logs in to the overseas backend and exposes
``client.app_server_host`` (``.../overseas-app/``); its ``_check_inbox`` even
calls ``member/inbox/home`` during login but discards the result. This module
fetches and parses that inbox so the car's notifications -- charging events,
sentry/alarm, geofence, tyre, service reminders, share updates -- reach Home
Assistant as sensors and ``zeekr_ev_message`` events.

The inbox is read with the client's normal signed requests (same keys and
session as every other call); no extra credentials are needed. It changes only
when the car sends a notification, so the coordinator polls it on its own
medium cadence, not every status poll.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

INBOX_HOME_PATH = "member/inbox/home"
INBOX_LIST_PATH = "member/inbox"

# The inbox reflects notifications, which are occasional; 5 minutes keeps
# alarms timely without hammering the gateway.
MESSAGE_FETCH_INTERVAL = timedelta(minutes=5)
# How many recent VEHICLE messages to pull for the event feed.
MESSAGE_LIST_SIZE = 20

# inbox/home groups notices under these category keys.
VEHICLE_CATEGORY = "VEHICLE"
ZEEKR_CATEGORY = "ZEEKR"


def _ok_data(resp: Any) -> Any:
    if isinstance(resp, dict) and resp.get("success") is True:
        return resp.get("data")
    return None


def _app_get(client: Any, path: str) -> Any:
    """Signed GET against the overseas app host, via the client's network layer."""
    from zeekr_ev_api import network

    host = getattr(client, "app_server_host", None)
    if not host:
        return None
    return network.customGet(client, host.rstrip("/") + "/" + path.lstrip("/"))


def _to_dt(ms: Any) -> datetime | None:
    try:
        return datetime.fromtimestamp(float(ms) / 1000, tz=timezone.utc)
    except (TypeError, ValueError):
        return None


def _codes_from_redirect(redirect_url: Any) -> dict:
    """Pull the non-personal ``code`` / ``titleCode`` out of a notice's deep link.

    The redirectUrl carries a ``data=`` JSON blob with the VIN, a session id and
    the message codes. Only the codes are kept; VIN and session id are dropped.
    """
    if not isinstance(redirect_url, str) or "data=" not in redirect_url:
        return {}
    try:
        qs = parse_qs(urlparse(redirect_url).query)
        blob = qs.get("data", [None])[0]
        if not blob:
            return {}
        info = json.loads(unquote(blob))
        out = {}
        for k in ("code", "titleCode", "descriptionCode", "operationResult"):
            if info.get(k) not in (None, ""):
                out[k] = info[k]
        return out
    except (ValueError, KeyError, TypeError):
        return {}


def _parse_category(block: Any) -> dict:
    """One inbox/home category -> unread count + latest notice (no personal data)."""
    if not isinstance(block, dict):
        return {"unread": 0, "latest": None}
    notice = block.get("noticeDTO") or {}
    latest = None
    if notice:
        latest = {
            "title": notice.get("title"),
            "content": notice.get("content"),
            "time": _to_dt(notice.get("createTime")),
            **_codes_from_redirect(notice.get("redirectUrl")),
        }
    return {"unread": block.get("sum") or 0, "latest": latest}


# Vehicle message subtypes to pull into the event feed. NOTICE = reminders
# (charging, service), ALERT = alarms (theft, tow, collision, sentry). LOG is
# left out: it is just a confirmation of every remote command, which would be
# noisy as events. Each subtype's customTypeId comes from inbox/home.
FEED_SUBTYPES = ("NOTICE", "ALERT")


def _subtype_type_ids(home: dict) -> dict:
    """{subtype: customTypeId} for the VEHICLE category, from inbox/home."""
    stats = ((home.get(VEHICLE_CATEGORY) or {}).get("statistics")) or {}
    out = {}
    for sub in FEED_SUBTYPES:
        tid = (stats.get(sub) or {}).get("id")
        if tid is not None:
            out[sub] = tid
    return out


def parse_messages(resp: Any, subtype: str | None = None) -> list[dict]:
    """The message-list response -> clean, newest-first message dicts."""
    data = _ok_data(resp)
    if not isinstance(data, dict):
        return []
    out = []
    for obj in data.get("objects") or []:
        if not isinstance(obj, dict):
            continue
        out.append(
            {
                "id": obj.get("id"),
                "subtype": subtype,
                "title": obj.get("title"),
                "detail": obj.get("detail"),
                "time": _to_dt(obj.get("sendTime")),
                "read": bool(obj.get("read")),
                **_codes_from_redirect(obj.get("redirectUrl")),
            }
        )
    return out


def parse_inbox(home_resp: Any, messages: list[dict] | None) -> dict | None:
    """Combine inbox/home with a pre-merged VEHICLE message list."""
    home = _ok_data(home_resp)
    if not isinstance(home, dict):
        return None
    vehicle = _parse_category(home.get(VEHICLE_CATEGORY))
    zeekr = _parse_category(home.get(ZEEKR_CATEGORY))
    return {
        "vehicleUnread": vehicle["unread"],
        "zeekrUnread": zeekr["unread"],
        "latest": vehicle["latest"],
        "zeekrLatest": zeekr["latest"],
        "messages": messages or [],
    }


def fetch_inbox(client: Any, vin: str | None = None) -> dict | None:
    """Blocking: fetch inbox/home + the VEHICLE message lists. Run in the executor.

    Pulls the NOTICE and ALERT subtypes (``FEED_SUBTYPES``) so both reminders
    and alarms reach the event feed. ``vin`` is accepted (the coordinator calls
    every extra with it) but unused: the inbox is per-account, not per-vehicle.
    """
    home_resp = _app_get(client, INBOX_HOME_PATH)
    home = _ok_data(home_resp)
    messages: list[dict] = []
    if isinstance(home, dict):
        for subtype, type_id in _subtype_type_ids(home).items():
            resp = _app_get(
                client,
                f"{INBOX_LIST_PATH}?customTypeId={type_id}"
                f"&pageNum=1&pageSize={MESSAGE_LIST_SIZE}",
            )
            messages.extend(parse_messages(resp, subtype))
    # Newest first, by the monotonically increasing message id.
    messages.sort(key=lambda m: m.get("id") or 0, reverse=True)
    return parse_inbox(home_resp, messages)
