"""Parked battery drain, worked out from the state of charge over time.

The car reports no live current for the traction battery while parked, so
drain is estimated from how far the SoC falls while the car sits still. A
parked period starts at the first poll after the car stops moving or stops
charging, and ends when it moves (odometer changes), is plugged in / charging,
or the SoC rises. A rate is only given once a period is at least
``MIN_PERIOD`` long, because SoC comes in whole-percent steps; until then the
last finished period's rate is shown.

State is in memory only: a Home Assistant restart starts a new period.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

MIN_PERIOD = timedelta(hours=3)


@dataclass
class _Period:
    start: float  # epoch seconds
    start_soc: float
    odometer: float | None
    # Last poll at which the car was still parked in this period.
    last_seen: float = 0.0
    last_soc: float = 0.0


def _num(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _truthy(value) -> bool:
    return str(value).lower() in ("true", "1")


class ParkedDrainTracker:
    """Per-VIN parked-drain estimate. Feed it every poll's vehicle data."""

    def __init__(self) -> None:
        self._periods: dict[str, _Period] = {}
        self._last_rate: dict[str, dict] = {}

    @staticmethod
    def _rate(period: _Period, soc: float, now: float) -> dict | None:
        hours = (now - period.start) / 3600
        if hours < MIN_PERIOD.total_seconds() / 3600:
            return None
        drop = period.start_soc - soc
        return {
            "rate": round(drop / hours * 24, 2),
            "soc_drop": round(drop, 1),
            "hours": round(hours, 1),
            "since": period.start,
        }

    def update(self, vin: str, data: dict, now: float) -> dict | None:
        """Update with this poll's data; return the estimate to show, if any."""
        additional = data.get("additionalVehicleStatus") or {}
        ev = additional.get("electricVehicleStatus") or {}
        soc = _num(ev.get("chargeLevel"))
        odometer = _num((additional.get("maintenanceStatus") or {}).get("odometer"))
        charging = _truthy(ev.get("isCharging")) or _truthy(ev.get("isPluggedIn"))

        period = self._periods.get(vin)
        if soc is None:
            return self._current(vin, period, None, now)

        ended = period is not None and (
            charging
            or soc > period.start_soc
            or (
                odometer is not None
                and period.odometer is not None
                and odometer != period.odometer
            )
        )
        if ended and period is not None:
            # Measure the finished period up to the last poll at which the car
            # was still parked, so a drive or charge does not count as drain.
            finished = self._rate(period, period.last_soc, period.last_seen)
            if finished is not None:
                self._last_rate[vin] = finished
            self._periods.pop(vin, None)
            period = None

        if period is None and not charging:
            period = _Period(now, soc, odometer)
            self._periods[vin] = period
        if period is not None:
            period.last_seen = now
            period.last_soc = soc

        return self._current(vin, period, soc, now)

    def _current(self, vin, period, soc, now) -> dict | None:
        if period is not None and soc is not None:
            current = self._rate(period, soc, now)
            if current is not None:
                return {**current, "period": "current"}
        last = self._last_rate.get(vin)
        return {**last, "period": "previous"} if last else None
