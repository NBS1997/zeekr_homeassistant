"""Tests for charging-limit confirmation."""

from datetime import datetime, timezone

from custom_components.zeekr_ev.command_result import check_charging_limit, soc_time

SENT = datetime(2026, 12, 6, 10, 0, 0, tzinfo=timezone.utc).timestamp()


def test_soc_time_parses_utc():
    assert soc_time("2026-12-06 10:00:00") == SENT
    assert soc_time("garbage") is None
    assert soc_time(None) is None


def test_fresh_match_confirms():
    r = check_charging_limit({"soc": "850", "socTime": "2026-12-06 10:00:20"}, 850, SENT)
    assert r == {"confirmed": True, "reported_soc": 850, "reported_at": "2026-12-06 10:00:20"}


def test_stale_match_does_not_confirm():
    r = check_charging_limit({"soc": "850", "socTime": "2026-12-05 09:00:00"}, 850, SENT)
    assert r["confirmed"] is False


def test_fresh_mismatch_does_not_confirm():
    r = check_charging_limit({"soc": "800", "socTime": "2026-12-06 10:00:20"}, 850, SENT)
    assert r["confirmed"] is False
    assert r["reported_soc"] == 800


def test_missing_soc_time_needs_the_value_to_have_moved():
    assert check_charging_limit({"soc": "850"}, 850, SENT, previous_soc="800")["confirmed"]
    assert not check_charging_limit({"soc": "850"}, 850, SENT, previous_soc="850")["confirmed"]


def test_bad_payload():
    assert check_charging_limit(None, 850, SENT)["confirmed"] is False
