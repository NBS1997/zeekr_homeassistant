"""Tests for adaptive polling decisions."""

from datetime import timedelta

from custom_components.zeekr_ev.polling import (
    COMMAND_FULL_POLL_WINDOW,
    PollPlanner,
    driving_interval_from_seconds,
    is_driving,
    is_idle,
)


def status(usage="1", engine="engine-off", speed=0, conn=0, charger=0):
    return {
        "basicVehicleStatus": {"usageMode": usage, "engineStatus": engine, "speed": speed},
        "additionalVehicleStatus": {
            "electricVehicleStatus": {
                "statusOfChargerConnection": conn,
                "chargerState": charger,
            }
        },
    }


ASLEEP = status(usage="0")


def test_is_driving():
    assert not is_driving(status())
    assert is_driving(status(engine="engine-running"))
    assert is_driving(status(speed="42"))
    assert not is_driving({})


def test_is_idle_needs_deep_sleep_and_unplugged():
    assert is_idle(ASLEEP)
    assert not is_idle(status(usage="1"))
    assert not is_idle(status(usage="0", conn=1))
    assert not is_idle(status(usage="0", charger=2))
    assert not is_idle({})


def planner(**kw):
    return PollPlanner(normal_interval=timedelta(minutes=5), **kw)


def test_first_poll_and_transition_into_sleep_are_full():
    p = planner()
    assert p.needs_full_poll("V", status(), 0)  # first poll
    p.mark_full("V", 0)
    assert p.needs_full_poll("V", status(), 300)  # awake
    p.mark_full("V", 300)
    assert p.needs_full_poll("V", ASLEEP, 600)  # just went to sleep
    p.mark_full("V", 600)
    assert not p.needs_full_poll("V", ASLEEP, 900)  # still asleep: status only
    assert not p.needs_full_poll("V", ASLEEP, 1200)


def test_periodic_full_refresh_while_asleep():
    p = planner(full_refresh=timedelta(minutes=60))
    p.needs_full_poll("V", ASLEEP, 0)
    p.mark_full("V", 0)
    p.needs_full_poll("V", ASLEEP, 60)
    assert not p.needs_full_poll("V", ASLEEP, 1800)
    assert p.needs_full_poll("V", ASLEEP, 3600)


def test_command_and_manual_request_force_full():
    p = planner()
    p.needs_full_poll("V", ASLEEP, 0)
    p.mark_full("V", 0)
    p.needs_full_poll("V", ASLEEP, 60)
    p.note_command(100)
    assert p.needs_full_poll("V", ASLEEP, 200)
    assert not p.needs_full_poll("V", ASLEEP, 100 + COMMAND_FULL_POLL_WINDOW + 1)
    p.request_full("V")
    assert p.needs_full_poll("V", ASLEEP, 800)
    p.mark_full("V", 800)
    assert not p.needs_full_poll("V", ASLEEP, 900)


def test_smart_polling_off_is_always_full():
    p = planner(smart_polling=False)
    p.mark_full("V", 0)
    p.needs_full_poll("V", ASLEEP, 10)
    assert p.needs_full_poll("V", ASLEEP, 20)


def test_next_interval():
    p = planner(driving_interval=timedelta(seconds=60))
    assert p.next_interval([status()]) == timedelta(minutes=5)
    assert p.next_interval([status(), status(engine="engine-running")]) == timedelta(seconds=60)
    assert planner().next_interval([status(engine="engine-running")]) == timedelta(minutes=5)


def test_driving_interval_from_seconds():
    assert driving_interval_from_seconds(0) is None
    assert driving_interval_from_seconds(None) is None
    assert driving_interval_from_seconds("x") is None
    assert driving_interval_from_seconds(5) == timedelta(seconds=15)
    assert driving_interval_from_seconds(60) == timedelta(seconds=60)
