"""Confirm a charging-limit change the way the stock app does.

The library's ``do_remote_control`` only says the Zeekr cloud *queued* the
command. The stock app confirms a limit change by re-reading
``charge/getLatestSoc`` about 15 s later (it never calls queryProcessResult,
which answers 079001 to this client). We do the same and report the outcome as
a ``zeekr_ev_command_result`` event plus attributes on the entity.

Ported from stormshaker/zeekr_homeassistant (branch ``command-result``).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

EVENT_COMMAND_RESULT = "zeekr_ev_command_result"

# Seconds to wait before each confirmation read (at most len() reads).
CHARGE_LIMIT_CONFIRM_DELAYS: tuple[float, ...] = (15.0, 15.0)

# A socTime this far before the send still counts as "after" it, to absorb
# clock skew between HA and the Zeekr cloud.
FRESHNESS_SLACK_SECONDS = 60


def soc_time(text: object) -> float | None:
    """Parse getLatestSoc's ``socTime`` (UTC, ``YYYY-MM-DD HH:MM:SS``)."""
    if not isinstance(text, str) or not text:
        return None
    try:
        return (
            datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
            .replace(tzinfo=timezone.utc)
            .timestamp()
        )
    except ValueError:
        return None


def check_charging_limit(
    data: object, want_soc: int, sent_ts: float, previous_soc: object = None
) -> dict[str, Any]:
    """Decide whether a getLatestSoc response confirms a limit command.

    ``want_soc`` is the API value (percent * 10). Confirmed means the reported
    limit matches AND it is fresh: its socTime is from after the send, so an
    old value that happens to match cannot pass for a new one. When the
    response has no usable socTime, a match only counts if the limit actually
    moved from ``previous_soc``.
    """
    if not isinstance(data, dict):
        return {"confirmed": False, "reported_soc": None, "reported_at": None}
    soc = data.get("soc")
    reported_at = data.get("socTime")
    try:
        soc_int = int(str(soc).strip())
    except (TypeError, ValueError):
        soc_int = None
    at = soc_time(reported_at)
    if at is not None:
        fresh = at >= sent_ts - FRESHNESS_SLACK_SECONDS
    else:
        fresh = str(previous_soc) != str(want_soc)
    return {
        "confirmed": soc_int == want_soc and fresh,
        "reported_soc": soc_int,
        "reported_at": reported_at,
    }
