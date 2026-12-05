"""Sticky optimistic state for lag-prone Zeekr remote commands.

The car's reported status (``preClimateActive``, ``vstdModeState``, ...)
can lag a remote command by anywhere from a few seconds to a few minutes,
while the integration refreshes shortly after sending. A naive refresh reads
the not-yet-updated status and reverts the entity, so a command the car
actually accepted looks ignored (observed for climate and sentry).

``PendingCommand`` holds the optimistically-applied value until the car's real
status confirms it or a grace window expires, so a premature refresh can't
revert it. ``schedule_confirmation_refreshes`` actively polls over that window
so a lagging status is picked up — and the pending value cleared — promptly.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

# How long to trust the optimistic value before deferring to the real status.
# Set above the observed worst-case propagation (sentry-off took a few
# minutes); a genuinely failed command self-corrects once this expires.
DEFAULT_GRACE_SECONDS = 300.0

# Delays (seconds from the command) at which to re-poll for confirmation. They
# span the grace window so a status that lands early or late is both caught.
CONFIRM_DELAYS_SECONDS = (12, 30, 60, 120, 240)


class PendingCommand:
    """Track an optimistically-applied value until confirmed or expired."""

    def __init__(self, grace_seconds: float = DEFAULT_GRACE_SECONDS) -> None:
        self._grace = grace_seconds
        self._value: Any = None
        self._deadline: float = 0.0

    def set(self, value: Any) -> None:
        """Mark ``value`` as optimistically applied, starting the grace window."""
        self._value = value
        self._deadline = time.monotonic() + self._grace

    def clear(self) -> None:
        """Forget any pending value."""
        self._value = None
        self._deadline = 0.0

    @property
    def active(self) -> bool:
        """True while a pending value is still within its grace window."""
        return self._value is not None and time.monotonic() < self._deadline

    def resolve(self, real_value: Any) -> Any:
        """Return what to display for the current real status.

        While a pending value is unconfirmed and within its grace window, the
        pending value is returned so a stale refresh cannot revert it. Once the
        real status matches (confirmed) or the window expires, the pending value
        is cleared and the real status is returned.
        """
        if self._value is None:
            return real_value
        if time.monotonic() >= self._deadline:
            self.clear()
            return real_value
        if real_value == self._value:
            self.clear()
            return real_value
        return self._value


def schedule_confirmation_refreshes(hass: Any, coordinator: Any) -> None:
    """Fire several coordinator refreshes across the grace window.

    A lagging status is then polled repeatedly so the pending value is confirmed
    (and cleared) as soon as the car catches up, instead of only at the next
    regular poll. Refreshes are debounced by the coordinator, so overlapping
    schedules from several commands coalesce.
    """

    async def _run() -> None:
        previous = 0
        for delay in CONFIRM_DELAYS_SECONDS:
            await asyncio.sleep(max(0, delay - previous))
            previous = delay
            await coordinator.async_request_refresh()

    hass.async_create_task(_run())
