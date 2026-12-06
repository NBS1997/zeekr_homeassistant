#!/usr/bin/env python3
"""Read-only probe: WHY does the journey log come back empty?

Our HA diagnostic found ``get_journey_log`` returned an empty dict on the
shared (non-owner) account, which the client surfaces as ``total: None``.
That is NOT "zero trips": ``ZeekrClient.get_journey_log`` returns ``{}``
whenever the server's ``success`` flag is False, so the data block is lost
and with it the real reason. This probe re-issues the SAME signed POST to

    ms-vehicle-trail/v1.0/journalLog/trip/listForPage

but prints the WHOLE response (success / code / msg / data), so a refusal
is visible instead of being swallowed. It is the journey-log analogue of
``probe_capabilities.py``: no remote-control command is ever sent, nothing
is written, and no token or secret is printed.

It also lets you vary the query parameters (``--days-back``, ``--page-size``,
``--current-page``, ``--end-time``) in one run so a bad-parameter cause can be
told apart from an account/role gate or a signing/endpoint problem.

Client construction mirrors ``_build_client`` from the fork's
``probe_capabilities.py`` (same ``--secrets`` / ``--creds`` / ``--session``
handling and the 0.1.16-aware login diagnostic). That logic is vendored
below rather than imported, because the fork's probe tools live on a separate
branch and vanish from the shared checkout whenever it is switched; vendoring
keeps this probe runnable regardless of the fork checkout's current branch.

Usage (shared account -- the one HA logs in with; SAFE, no phone logout):

    python tools/probe_journey.py \
        --secrets C:\\Dev\\ZeekrHA\\v155\\zeekr_secrets.json \
        --creds   C:\\Dev\\ZeekrHA\\v155\\creds.local.json --raw

Only if the shared run shows an owner/role gate, retry as the OWNER:

    python tools/probe_journey.py \
        --secrets C:\\Dev\\ZeekrHA\\v155\\zeekr_secrets.json \
        --creds   C:\\Dev\\ZeekrHA\\v155\\creds.owner.json --raw

WARNING: logging in as the owner account BUMPS the owner's phone out of the
Zeekr app (single-session). Only do the owner run if the shared run proves it
is needed. The probe prints a loud warning first when the creds look like the
owner's and waits for you to confirm (unless ``--yes`` is given).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from typing import Any

JOURNEY_LOG_PATH = "ms-vehicle-trail/v1.0/journalLog/trip/listForPage"


def _fmt_ms(value: Any) -> str:
    """Format a ms-epoch timestamp as UTC ISO, or pass through on failure."""
    try:
        dt = datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc)
        return dt.isoformat()
    except (ValueError, TypeError):
        return str(value)


def _looks_like_owner(creds_path: str | None) -> bool:
    """Heuristic: does the creds path point at the owner account file?"""
    return bool(creds_path) and "owner" in os.path.basename(creds_path).lower()


def _confirm_owner(creds_path: str, assume_yes: bool) -> None:
    """Warn loudly before an owner login (it logs the phone out). May abort."""
    print("=" * 70)
    print("WARNING: these creds look like the OWNER account:")
    print(f"    {creds_path}")
    print("Logging in as the owner will BUMP the owner's phone out of the")
    print("Zeekr app (the cloud allows one session per account). Only do this")
    print("if the SHARED-account run already showed a role/owner gate.")
    print("=" * 70)
    if assume_yes:
        print("(--yes given; continuing without prompting.)\n")
        return
    try:
        answer = input("Type 'yes' to continue with the owner login: ").strip()
    except EOFError:
        answer = ""
    if answer.lower() != "yes":
        raise SystemExit("Aborted before owner login (no 'yes' given).")
    print()


def _read(path: str) -> str:
    """Read a UTF-8 text file by path."""
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def _diagnose_login(client: Any, err: Exception) -> None:
    """Surface why a login was rejected, without leaking any secret.

    login() raises a generic "User check failed" for ANY negative response from
    the pre-login checkUserV2 call, hiding the cause. Re-issue that one
    read-only call and print the server's actual code/msg, where the request was
    routed, and whether the username is an email. No password or token is
    printed; no session is created and no car command is sent. (Vendored from
    the fork's probe_capabilities.py.)
    """
    from zeekr_ev_api import const, network

    print("\n--- login diagnostic (read-only; nothing sent to the car) ---")
    print(f"  error: {err}")
    print(f"  region_code:     {getattr(client, 'region_code', None)!r}")
    print(f"  usercenter_host: {getattr(client, 'usercenter_host', None)!r}")
    uname = getattr(client, "username", "") or ""
    print(f"  username looks like an email (contains '@'): {'@' in uname}")
    try:
        resp = network.customPost(
            client,
            f"{client.usercenter_host}{const.CHECKUSER_URL}",
            {"email": client.username, "checkType": "1"},
        )
    except Exception as recall_err:  # noqa: BLE001 - diagnostic, never crash
        print(f"  checkUserV2 re-call raised: {recall_err}")
        print("--- end diagnostic ---\n")
        return
    if isinstance(resp, dict):
        shown = {
            k: resp.get(k)
            for k in (
                "success", "code", "msg", "returnCode", "message", "errorCode"
            )
            if k in resp
        }
    else:
        shown = {"type": type(resp).__name__}
    print(f"  checkUserV2 response: {json.dumps(shown, default=str)}")
    print("--- end diagnostic ---\n")


def _login_or_diagnose(client: Any) -> None:
    """Call client.login(); on an auth failure, print the real reason first."""
    from zeekr_ev_api.exceptions import AuthException

    try:
        client.login()
    except AuthException as err:
        _diagnose_login(client, err)
        raise


def _build_client(args: argparse.Namespace) -> Any:
    """Build a logged-in ZeekrClient from a session file or secrets+creds.

    Vendored from the fork's probe_capabilities.py so this probe does not depend
    on that file being present in the shared fork checkout.
    """
    from zeekr_ev_api.client import ZeekrClient

    if args.session:
        session = json.loads(_read(args.session))
        client = ZeekrClient(session_data=session)
        if not client.logged_in:
            _login_or_diagnose(client)
        return client

    if not (args.secrets and args.creds):
        raise SystemExit(
            "Provide either --session, or both --secrets and --creds "
            "(see --help)."
        )

    secrets = json.loads(_read(args.secrets))
    creds = json.loads(_read(args.creds))
    client = ZeekrClient(
        username=creds["username"],
        password=creds["password"],
        country_code=creds.get("country_code", "AU"),
        hmac_access_key=secrets["hmac_access_key"],
        hmac_secret_key=secrets["hmac_secret_key"],
        password_public_key=secrets["password_public_key"],
        prod_secret=secrets["prod_secret"],
        vin_key=secrets["vin_key"],
        vin_iv=secrets["vin_iv"],
    )
    _login_or_diagnose(client)
    return client


def _journey_post(
    client: Any,
    vin: str,
    *,
    page_size: int,
    current_page: int,
    days_back: int,
    end_time: int,
    last_id: int = -1,
) -> tuple[dict, Any]:
    """Issue the journey-log POST and return (request_body, full_response).

    Byte-for-byte the same request ZeekrClient.get_journey_log builds, but the
    FULL response block is returned (not just data), so success/code/msg are
    visible even when the library would have discarded them.
    """
    from zeekr_ev_api import network

    headers = client.logged_in_headers.copy()
    headers["X-VIN"] = client._get_encrypted_vin(vin)

    now_ms = int(time.time() * 1000)
    actual_end_ms = end_time if end_time > 0 else now_ms
    start_ms = actual_end_ms - (days_back * 24 * 60 * 60 * 1000)

    body = {
        "currentPage": current_page,
        "endTime": actual_end_ms,
        "lastId": last_id,
        "pageSize": page_size,
        "startTime": start_ms,
    }

    url = f"{client.region_login_server}{JOURNEY_LOG_PATH}"
    resp = network.appSignedPost(
        client, url, json.dumps(body, separators=(",", ":")),
        extra_headers=headers,
    )
    return body, resp


def _role_line(vehicle: Any) -> str:
    """Describe a vehicle's owner/share role without printing identifiers."""
    data = getattr(vehicle, "data", {}) or {}
    is_owner = data.get("isOwner")
    source = data.get("source") or data.get("relationType") or data.get("roleType")
    return f"isOwner={is_owner!r} source={source!r}"


def _report(body: dict, resp: Any, dump_raw: bool) -> None:
    """Print the full journey-log outcome for one request."""
    window = (
        f"{_fmt_ms(body['startTime'])} .. {_fmt_ms(body['endTime'])}"
    )
    print(f"  request: page={body['currentPage']} size={body['pageSize']} "
          f"window={window}")

    if not isinstance(resp, dict):
        print(f"  response: <non-dict {type(resp).__name__}>: {resp!r}")
        return

    success = resp.get("success")
    code = resp.get("code")
    msg = resp.get("msg")
    print(f"  response: success={success!r} code={code!r} msg={msg!r}")
    # Surface any alternate status fields some gateways use.
    extra = {
        k: resp.get(k)
        for k in ("returnCode", "message", "errorCode", "bizCode")
        if k in resp
    }
    if extra:
        print(f"  extra status fields: {json.dumps(extra, default=str)}")

    data = resp.get("data")
    if isinstance(data, dict):
        # The server nests the trip list under data.data (not data.list, which
        # the library's get_journey_log docstring assumes). Accept either.
        trips = data.get("list")
        if not isinstance(trips, list):
            trips = data.get("data") if isinstance(data.get("data"), list) else []
        print(f"  data.total: {data.get('total')!r}   "
              f"trip list length: {len(trips)}")
        for t in trips[:3]:
            if isinstance(t, dict):
                # Field names per the live owner response (differ from the
                # library docstring): traveledDistance, electricConsumption,
                # startOdometer/endOdometer; duration is derived from the times.
                dist = t.get("traveledDistance", t.get("distance"))
                energy = t.get("electricConsumption", t.get("energyConsumption"))
                print(
                    f"    - {_fmt_ms(t.get('startTime'))} -> "
                    f"{_fmt_ms(t.get('endTime'))}  "
                    f"{dist} km  avg {t.get('avgSpeed')} km/h  "
                    f"{energy} (electricConsumption)  "
                    f"odo {t.get('startOdometer')}->{t.get('endOdometer')}  "
                    f"tripId={t.get('tripId')}"
                )
        if len(trips) > 3:
            print(f"    ... and {len(trips) - 3} more on this page")
    else:
        print(f"  data: {data!r}")

    if dump_raw:
        print("  --- raw response ---")
        print(json.dumps(resp, indent=2, default=str))


def main(argv: list[str] | None = None) -> int:
    """Log in read-only and print the full journey-log response(s)."""
    # The server's refusal msg can be non-ASCII (CJK); a cp1252 Windows console
    # would otherwise crash on it. Force UTF-8 output, replacing anything the
    # terminal still cannot render.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--secrets", help="path to zeekr_secrets.json")
    parser.add_argument("--creds", help="path to a creds JSON file")
    parser.add_argument("--session", help="path to an exported session JSON")
    parser.add_argument("--vin", help="limit to one VIN (default: first)")
    parser.add_argument("--days-back", type=int, default=30,
                        help="look-back window in days (default 30)")
    parser.add_argument("--page-size", type=int, default=10,
                        help="trips per page (default 10)")
    parser.add_argument("--current-page", type=int, default=1,
                        help="page number, 1-indexed (default 1)")
    parser.add_argument("--end-time", type=int, default=0,
                        help="window end, ms epoch (0 = now; default 0)")
    parser.add_argument(
        "--sweep", action="store_true",
        help="try several day windows (7/30/90/365) in one run to rule out a "
             "bad-parameter cause",
    )
    parser.add_argument("--raw", action="store_true",
                        help="also print the raw JSON response(s)")
    parser.add_argument("--yes", action="store_true",
                        help="skip the owner-login confirmation prompt")
    args = parser.parse_args(argv)

    if _looks_like_owner(args.creds):
        _confirm_owner(args.creds, args.yes)

    client = _build_client(args)

    vehicles = client.get_vehicle_list()
    if not vehicles:
        print("No vehicles on this account.")
        return 1
    targets = [v for v in vehicles if not args.vin or v.vin == args.vin]
    if not targets:
        print(f"VIN {args.vin} not found on this account.")
        return 1
    vehicle = targets[0]
    vin = vehicle.vin

    print("NOTE: read-only probe. No remote-control command is sent.\n")
    print(f"Vehicle {vin}  ({_role_line(vehicle)})\n")

    windows = [7, 30, 90, 365] if args.sweep else [args.days_back]
    any_success = False
    for days in windows:
        print(f"Journey log  (days_back={days}):")
        try:
            body, resp = _journey_post(
                client, vin,
                page_size=args.page_size,
                current_page=args.current_page,
                days_back=days,
                end_time=args.end_time,
            )
        except Exception as err:  # noqa: BLE001 - report, never crash the run
            print(f"  journey POST raised: {err}\n")
            continue
        _report(body, resp, args.raw)
        if isinstance(resp, dict) and resp.get("success") is True:
            any_success = True
        print()

    if not any_success:
        print("No request returned success=True. The code/msg above is the "
              "server's refusal reason -- compare it between the shared and "
              "owner accounts to confirm whether journey data is owner-gated.")
    return 0 if any_success else 2


if __name__ == "__main__":
    sys.exit(main())
