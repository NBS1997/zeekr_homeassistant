"""Tests for the app/hb online-device heartbeat."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from custom_components.zeekr_ev.heartbeat import HB_VARIANTS, send_heartbeat


def _client():
    return SimpleNamespace(
        region_login_server="https://example.invalid/",
        logged_in_headers={"x-device-id": "dev-1"},
        _get_encrypted_vin=lambda vin: f"enc-{vin}",
    )


def test_first_variant_ok_is_remembered():
    client = _client()
    post = MagicMock(return_value={"code": "000000"})
    with patch("zeekr_ev_api.network.appSignedPost", post):
        result = send_heartbeat(client, "VIN1")
        assert result == {"ok": True, "code": "000000", "variant": "vin"}
        send_heartbeat(client, "VIN1")
    assert post.call_count == 2
    url = post.call_args.args[1]
    assert url == "https://example.invalid/ms-app-online-manager/api/v1.0/app/hb"
    assert '"deviceId":"dev-1"' in post.call_args.args[2]
    assert post.call_args.kwargs["extra_headers"]["X-VIN"] == "enc-VIN1"


def test_falls_through_variants_until_one_works():
    client = _client()
    post = MagicMock(
        side_effect=[{"code": "1001"}, RuntimeError("net"), {"code": "000000"}]
    )
    with patch("zeekr_ev_api.network.appSignedPost", post):
        result = send_heartbeat(client, "VIN1")
    assert result["ok"] is True
    assert result["variant"] == HB_VARIANTS[2][0]
    assert post.call_args.kwargs["extra_headers"]["X-PROJECT-ID"] == "ZEEKR"
    assert '"hbType":4' in post.call_args.args[2]


def test_all_variants_fail_returns_not_ok_and_never_raises():
    client = _client()
    post = MagicMock(side_effect=RuntimeError("down"))
    with patch("zeekr_ev_api.network.appSignedPost", post):
        result = send_heartbeat(client, "VIN1")
    assert result == {"ok": False, "code": None, "variant": None}
    assert post.call_count == len(HB_VARIANTS)


def test_no_server_means_no_request():
    client = _client()
    client.region_login_server = None
    post = MagicMock()
    with patch("zeekr_ev_api.network.appSignedPost", post):
        assert send_heartbeat(client, "VIN1")["ok"] is False
    post.assert_not_called()
