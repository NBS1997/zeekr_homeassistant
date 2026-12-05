"""Per-VIN remote-function capability list and feature mapping.

The stock Zeekr app asks a per-VIN capability endpoint which remote functions a
specific vehicle/market supports, and only shows the matching buttons. This
module reuses that same read-only endpoint (proven in
``tools/probe_capabilities.py``) so the integration can create only the entities
the car actually advertises, instead of leaving unsupported features as
permanent ``unknown`` entities.

The parsing and mapping helpers here are pure -- no Home Assistant, no network --
so they can be unit-tested outside the HA harness (see
``tests/test_capabilities.py``). ``fetch_capability_codes`` performs the one
signed GET through the installed ``zeekr_ev_api`` network layer.

Everything here is conservative by design: callers treat an empty/unknown result
as "create every entity", so a failed fetch or an unmapped feature can never
hide a working control.

Endpoint source: borconi/openzeekr ``net/model/Models.kt`` (VehicleCapabilities
/ VehicleCapabilityParse).
"""

from __future__ import annotations

from typing import Any, Iterable

# The per-VIN remote-function list. Sibling ms-* services (status, remote
# control) all live under the region login server, so the capability service is
# addressed there too.
CAPABILITY_URL = "ms-vehicle-capability/api/v1.0/vehicle/function/model/info"

# Feature -> capability-code substrings that positively indicate it, matched
# case-insensitively as a substring of functionCode / paramCode /
# paramValueCode. Mirrors and extends tools/probe_capabilities.py FEATURE_KEYS.
# Only features with a code we are confident about are listed; an entity whose
# feature is not here (or whose feature resolves to no keys) is always created.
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


def feature_supported(codes: set[str], feature: str) -> bool:
    """Whether a feature's code appears in an advertised code set.

    An unknown feature (one not in FEATURE_KEYS, or mapped to no keys) is
    treated as supported so an unmapped entity is never withheld.
    """
    keys = FEATURE_KEYS.get(feature)
    if not keys:
        return True
    return has_code(codes, keys)


def should_create(
    codes: set[str] | None,
    feature: str,
    gating_enabled: bool = True,
) -> bool:
    """Pure gating decision: should the entity for ``feature`` be created?

    Conservative and backward-compatible -- returns True (create) when gating is
    disabled, when ``codes`` is empty/None (fetch failed or returned nothing, so
    support is unknown), or when the feature is unmapped. An entity is only
    withheld when a real, non-empty capability list positively lacks the feature.
    """
    if not gating_enabled or not codes:
        return True
    return feature_supported(codes, feature)


def fetch_capability_codes(client: Any, vin: str) -> set[str]:
    """Issue one signed GET and return the vehicle's advertised codes.

    Read-only; mirrors ``tools/probe_capabilities.fetch_capabilities``. Returns
    an empty set when the endpoint does not return a successful list. Network or
    signing errors propagate to the caller, which treats them as "unknown" and
    creates every entity. ``zeekr_ev_api`` is imported lazily so this module
    stays importable (and its parsers testable) without the client installed.
    """
    from zeekr_ev_api import network

    headers = client.logged_in_headers.copy()
    headers["X-VIN"] = client._get_encrypted_vin(vin)
    response = network.appSignedGet(
        client,
        f"{client.region_login_server}{CAPABILITY_URL}",
        headers=headers,
    )
    if not (isinstance(response, dict) and response.get("success") is True):
        return set()
    return extract_codes(response)
