"""Unit tests for the sticky optimistic-state helper.

These cover PendingCommand's pure logic (no Home Assistant, no network): a
just-sent command is held until the car's real status confirms it or the grace
window expires, so a premature refresh cannot revert a command the car accepted.
"""

import time

from custom_components.zeekr_ev.optimistic import PendingCommand


def test_resolve_passes_through_without_pending():
    """With nothing pending, resolve returns the real value untouched."""
    pc = PendingCommand()
    assert pc.resolve("off") == "off"
    assert pc.active is False


def test_pending_value_overrides_stale_real():
    """A premature refresh reads the old state; the pending value still wins."""
    pc = PendingCommand(grace_seconds=100)
    pc.set("on")
    assert pc.resolve("off") == "on"
    assert pc.active is True


def test_confirmation_clears_pending():
    """Once the real status matches, the pending value is confirmed/cleared."""
    pc = PendingCommand(grace_seconds=100)
    pc.set("on")
    assert pc.resolve("on") == "on"
    assert pc.active is False
    # After confirmation the real status flows through again.
    assert pc.resolve("off") == "off"


def test_expiry_clears_pending_and_defers_to_real():
    """A command the car never confirms self-corrects once grace expires."""
    pc = PendingCommand(grace_seconds=0.01)
    pc.set("on")
    time.sleep(0.02)
    assert pc.active is False
    assert pc.resolve("off") == "off"


def test_clear_forgets_pending():
    """clear() drops the pending value immediately."""
    pc = PendingCommand(grace_seconds=100)
    pc.set("on")
    pc.clear()
    assert pc.active is False
    assert pc.resolve("off") == "off"
