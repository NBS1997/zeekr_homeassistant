"""Adaptive polling: fast while driving, light while the car is asleep.

Two ideas from other forks of the integration, combined:

* **Driving interval** (DD007De/zeekr_homeassistant, same rule as openzeekr):
  while the car is on or moving, poll at a faster interval so location, speed
  and battery track the drive; fall back to the normal interval when parked.
* **Smart polling** (roebenk/zeekr_homeassistant, PR #157 upstream): every
  poll is a status fetch plus ~7 secondary endpoints, but while the car is in
  deep sleep and unplugged the secondary data cannot change. Then only the
  status is fetched and the rest carried forward, with a full poll on the way
  into sleep, after any command, on a manual poll, and at least every
  ``full_refresh`` while asleep.

Pure functions and a small state holder; no Home Assistant imports, so it is
unit-testable on its own.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

USAGE_MODE_DEEP_SLEEP = "0"
ENGINE_OFF = "engine-off"
# chargerState values that mean charging / about to charge.
CHARGER_STATES_CHARGING = {1, 2, 15}
# After a command, every poll in this window is a full one so the result shows
# up even if a poll races the command.
COMMAND_FULL_POLL_WINDOW = 600.0  # seconds
# Slack when comparing elapsed time with the full-refresh interval, so a poll
# landing a moment "early" still refreshes.
FULL_REFRESH_SLACK = 30.0  # seconds
# Lowest driving interval we allow: each poll is several API requests.
MIN_DRIVING_INTERVAL_SECONDS = 15


def _as_int(value: object) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _basic(status: object) -> dict:
    if not isinstance(status, dict):
        return {}
    basic = status.get("basicVehicleStatus")
    return basic if isinstance(basic, dict) else {}


def is_driving(status: object) -> bool:
    """Car is on or moving: engineStatus is not engine-off, or speed > 0."""
    basic = _basic(status)
    engine = str(basic.get("engineStatus") or "").strip().lower()
    speed = basic.get("speed")
    try:
        moving = float(str(speed)) > 0
    except (TypeError, ValueError):
        moving = False
    return (engine not in ("", ENGINE_OFF)) or moving


def is_deep_sleep(status: object) -> bool:
    """True only when the status explicitly reports usageMode 0 (deep sleep)."""
    usage_mode = _basic(status).get("usageMode")
    return usage_mode is not None and str(usage_mode).strip() == USAGE_MODE_DEEP_SLEEP


def is_plugged_in_or_charging(status: object) -> bool:
    if not isinstance(status, dict):
        return False
    additional = status.get("additionalVehicleStatus")
    ev = (additional or {}).get("electricVehicleStatus") if isinstance(additional, dict) else None
    if not isinstance(ev, dict):
        return False
    return bool(_as_int(ev.get("statusOfChargerConnection"))) or (
        _as_int(ev.get("chargerState")) in CHARGER_STATES_CHARGING
    )


def is_idle(status: object) -> bool:
    """Deep sleep and unplugged: the secondary endpoints cannot change."""
    return is_deep_sleep(status) and not is_plugged_in_or_charging(status)


@dataclass
class PollPlanner:
    """Decides, per poll, whether to fetch everything and how long to wait."""

    normal_interval: timedelta
    driving_interval: timedelta | None = None
    smart_polling: bool = True
    full_refresh: timedelta = timedelta(minutes=60)
    _last_full: dict[str, float] = field(default_factory=dict)
    _was_idle: dict[str, bool] = field(default_factory=dict)
    _full_requested: set[str] = field(default_factory=set)
    _force_full_until: float = 0.0

    def note_command(self, now: float) -> None:
        """A command was sent: keep polls full for a while."""
        self._force_full_until = now + COMMAND_FULL_POLL_WINDOW

    def request_full(self, vin: str) -> None:
        """Make the next poll of this VIN fetch every endpoint (manual poll)."""
        self._full_requested.add(vin)

    def needs_full_poll(self, vin: str, status: object, now: float) -> bool:
        """Decide whether this poll must also query the secondary endpoints."""
        idle = is_idle(status)
        was_idle = self._was_idle.get(vin, False)
        self._was_idle[vin] = idle
        if not self.smart_polling or vin in self._full_requested:
            return True
        last_full = self._last_full.get(vin)
        if last_full is None or now < self._force_full_until:
            return True
        if now - last_full >= self.full_refresh.total_seconds() - FULL_REFRESH_SLACK:
            return True
        if not idle:
            return True
        # Just went idle: one last full poll to capture the final state.
        return not was_idle

    def mark_full(self, vin: str, now: float) -> None:
        """Record that a full poll of this VIN ran (and served any request)."""
        self._last_full[vin] = now
        self._full_requested.discard(vin)

    def next_interval(self, statuses: list[object]) -> timedelta:
        """Driving interval if any car is driving, else the normal interval."""
        if self.driving_interval and any(is_driving(s) for s in statuses):
            return self.driving_interval
        return self.normal_interval


def driving_interval_from_seconds(seconds: object) -> timedelta | None:
    """0/None/invalid disables; otherwise clamp to the minimum."""
    value = _as_int(seconds)
    if not value or value <= 0:
        return None
    return timedelta(seconds=max(value, MIN_DRIVING_INTERVAL_SECONDS))
