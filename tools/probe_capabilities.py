#!/usr/bin/env python3
"""Read-only probe: which remote functions does THIS car advertise?

This sends **no remote-control command** to the car. It issues one signed
GET to the per-VIN capability endpoint

    ms-vehicle-capability/api/v1.0/vehicle/function/model/info

which the stock Zeekr app uses to decide which buttons to show. The
presence of a function code means that remote function is supported on
this specific vehicle/market; its absence is why the cloud can accept a
command (hollow HTTP 200) while the car never acts. The probe reports in
particular whether climate pre-conditioning and sentry/guard are present,
and prints the account's owner/share role from the vehicle list, so both
candidate gates (market/hardware vs non-owner account) can be told apart
in a single read-only run.

Endpoint source: borconi/openzeekr `net/model/Models.kt` (VehicleCapabilities
/ VehicleCapabilityParse). The `zeekr_ev_api` client does not expose this
endpoint, so the probe calls it through the library's signed-GET primitive.

Usage (fresh login with the extracted secrets, like verify_login.py):

    python tools/probe_capabilities.py \
        --secrets /path/to/zeekr_secrets.json \
        --creds /path/to/creds.local.json

Or reuse an exported session (no password needed):

    python tools/probe_capabilities.py --session /path/to/session.json

Nothing is written, no debug logging is enabled, and neither the bearer
token nor any secret is printed.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable
from typing import Any

# The per-VIN remote-function list. Sibling ms-* services (status, remote
# control) all live under the region login server, so the capability service
# is addressed there too; override with --base if a future capture shows it
# on another host.
CAPABILITY_URL = "ms-vehicle-capability/api/v1.0/vehicle/function/model/info"

# Feature -> substrings that positively indicate it in the capability list.
# Mirrors the getters in openzeekr's VehicleCapabilities (case-insensitive
# substring match across functionCode / paramCode / paramValueCode). The two
# we are chasing are climate and sentry; the rest give context (if these known
# features show up but climate/sentry do not, the list is real and the two are
# genuinely absent rather than the fetch having failed).
FEATURE_KEYS: dict[str, tuple[str, ...]] = {
    "climate": ("climate",),
    "sentry": ("sentry",),
    "seat_heating": ("seat_heating",),
    "steering_wheel_heating": ("steering_wheel_heating",),
    "charging": ("V_RCS", "RCS"),
    "windows": ("remote_control_window",),
    "sunroof": ("C_RWS_4", "remote_control_skylight_2"),
    "fridge": ("ZK_remote_fridge_control", "refrigerator"),
}


def extract_codes(payload: Any) -> set[str]:
    """Return the union of function/param codes in a capability payload.

    Accepts the full signed-GET response ({"success", "data": [...]}), a bare
    data array, or an object wrapping the list under ``list``/``records``/
    ``data``. Collects ``functionCode``, ``paramCode`` and ``paramValueCode``
    from every entry, because a feature's real key can live in any of them.
    """
    data: Any = payload
    if isinstance(payload, dict) and "data" in payload:
        data = payload["data"]

    rows: Iterable[Any]
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        for key in ("list", "records", "data"):
            value = data.get(key)
            if isinstance(value, list):
                rows = value
                break
        else:
            rows = [v for v in data.values() if isinstance(v, list)]
            rows = rows[0] if rows else []
    else:
        rows = []

    codes: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        for field in ("functionCode", "paramCode", "paramValueCode"):
            value = row.get(field)
            if isinstance(value, str) and value.strip():
                codes.add(value.strip())
    return codes


def has_code(codes: set[str], keys: tuple[str, ...]) -> bool:
    """True when any key appears as a case-insensitive substring of a code."""
    lowered = [c.lower() for c in codes]
    return any(k.lower() in c for k in keys for c in lowered)


def summarize(codes: set[str]) -> dict[str, bool]:
    """Map each tracked feature to whether the car advertises it."""
    return {name: has_code(codes, keys) for name, keys in FEATURE_KEYS.items()}


def fetch_capabilities(client: Any, vin: str, base: str | None = None) -> Any:
    """Issue one signed GET for the vehicle's capability list (read-only).

    Uses the installed ``zeekr_ev_api`` network layer so the request is signed
    exactly like the library's other GETs. Returns the parsed response dict.
    """
    from zeekr_ev_api import network  # imported lazily so the parser stays pure

    base_host = base or client.region_login_server
    headers = client.logged_in_headers.copy()
    headers["X-VIN"] = client._get_encrypted_vin(vin)
    return network.appSignedGet(client, f"{base_host}{CAPABILITY_URL}", headers=headers)


def _build_client(args: argparse.Namespace) -> Any:
    """Build a logged-in ZeekrClient from a session file or secrets+creds."""
    from zeekr_ev_api.client import ZeekrClient

    if args.session:
        session = json.loads(_read(args.session))
        client = ZeekrClient(session_data=session)
        if not client.logged_in:
            client.login()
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
    client.login()
    return client


def _read(path: str) -> str:
    """Read a UTF-8 text file by path."""
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def _role_line(vehicle: Any) -> str:
    """Describe a vehicle's owner/share role without printing identifiers."""
    data = getattr(vehicle, "data", {}) or {}
    is_owner = data.get("isOwner")
    source = data.get("source") or data.get("relationType") or data.get("roleType")
    return f"isOwner={is_owner!r} source={source!r}"


def _report(vin: str, response: Any, dump_raw: bool) -> bool:
    """Print the capability outcome for one VIN. Returns True on a clean fetch."""
    ok = isinstance(response, dict) and response.get("success") is True
    code = response.get("code") if isinstance(response, dict) else None
    msg = response.get("msg") if isinstance(response, dict) else None
    print(f"  capability fetch: success={ok} code={code!r} msg={msg!r}")

    if not ok:
        print("  -> endpoint did not return a list; try --base or check the")
        print("     raw response below. (A 404/403 here is itself a finding.)")
        if dump_raw:
            print(json.dumps(response, indent=2, default=str))
        return False

    codes = extract_codes(response)
    flags = summarize(codes)
    print(f"  codes returned: {len(codes)}")
    print(f"  >>> climate advertised: {flags['climate']}")
    print(f"  >>> sentry  advertised: {flags['sentry']}")
    context = {k: v for k, v in flags.items() if k not in ("climate", "sentry")}
    print(f"  context features: {context}")
    print(f"  full code list: {sorted(codes)}")
    if dump_raw:
        print(json.dumps(response, indent=2, default=str))
    return True


def main(argv: list[str] | None = None) -> int:
    """Log in read-only, fetch the capability list, and print the report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--secrets", help="path to zeekr_secrets.json")
    parser.add_argument("--creds", help="path to creds.local.json")
    parser.add_argument("--session", help="path to an exported session JSON")
    parser.add_argument("--vin", help="limit to one VIN (default: all)")
    parser.add_argument("--base", help="override the host base for the endpoint")
    parser.add_argument(
        "--raw", action="store_true", help="also print the raw JSON response"
    )
    args = parser.parse_args(argv)

    client = _build_client(args)
    vehicles = client.get_vehicle_list()
    if not vehicles:
        print("No vehicles on this account.")
        return 1

    targets = [v for v in vehicles if not args.vin or v.vin == args.vin]
    if not targets:
        print(f"VIN {args.vin} not found on this account.")
        return 1

    print("NOTE: read-only probe. No remote-control command is sent.\n")
    clean = True
    for vehicle in targets:
        print(f"Vehicle {vehicle.vin}  ({_role_line(vehicle)})")
        try:
            response = fetch_capabilities(client, vehicle.vin, args.base)
        except Exception as err:  # noqa: BLE001 - report, don't crash the run
            print(f"  capability fetch raised: {err}")
            clean = False
            continue
        clean = _report(vehicle.vin, response, args.raw) and clean
        print()
    return 0 if clean else 2


if __name__ == "__main__":
    sys.exit(main())
