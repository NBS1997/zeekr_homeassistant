"""Tests for the capability parsing and gating-decision helpers.

These cover only the pure logic (no network, no Home Assistant runtime): given a
capability response, do we extract the right codes, map them to the right
features, and make the conservative create/withhold decision? The signed GET
itself is thin I/O over zeekr_ev_api and is not unit-tested here.

Mirrors tools/tests/test_probe_capabilities.py in style.
"""

import importlib.util
import pathlib

# Load capabilities.py directly by path rather than
# ``from custom_components.zeekr_ev.capabilities import ...``. The package
# __init__ imports Home Assistant (Unix-only fcntl), so importing through the
# package would tie these pure tests to the HA harness. The module itself has no
# HA imports, so loading the file keeps the tests runnable anywhere.
_CAPABILITIES_PATH = (
    pathlib.Path(__file__).resolve().parents[1]
    / "custom_components"
    / "zeekr_ev"
    / "capabilities.py"
)
_spec = importlib.util.spec_from_file_location(
    "zeekr_ev_capabilities", _CAPABILITIES_PATH
)
capabilities = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(capabilities)

FEATURE_KEYS = capabilities.FEATURE_KEYS
extract_codes = capabilities.extract_codes
feature_supported = capabilities.feature_supported
has_code = capabilities.has_code
should_create = capabilities.should_create


# A capability payload shaped like a real list omits climate/sentry but still
# advertises seat heating -- the shape we expect if the car/market gates the two
# features out (as opposed to the fetch having failed and returned nothing).
LIST_WITHOUT_CLIMATE_SENTRY = {
    "success": True,
    "code": "000000",
    "msg": "ok",
    "data": [
        {"functionCode": "seat_heating"},
        {"functionCode": "steering_wheel_heating"},
        {"functionCode": "V_RCS"},
        {"functionCode": "remote_control_window"},
        {"functionCode": "remote_control_skylight_2"},
        {"paramCode": "new_seat_ventilation_position",
         "paramValueCode": "main_driver_seat"},
    ],
}

LIST_WITH_CLIMATE_SENTRY = {
    "success": True,
    "code": "000000",
    "msg": "ok",
    "data": [
        {"functionCode": "remote_climate_control"},
        {"functionCode": "ZK_sentry_mode"},
        {"functionCode": "seat_heating"},
    ],
}


def test_extract_codes_from_full_response():
    """Codes come from functionCode, paramCode and paramValueCode alike."""
    codes = extract_codes(LIST_WITHOUT_CLIMATE_SENTRY)
    assert "seat_heating" in codes
    assert "new_seat_ventilation_position" in codes
    assert "main_driver_seat" in codes


def test_extract_codes_from_bare_list():
    """A bare data array (no wrapper) is accepted too."""
    codes = extract_codes(
        [{"functionCode": "V_RCS"}, {"functionCode": "climate"}]
    )
    assert codes == {"V_RCS", "climate"}


def test_extract_codes_from_records_wrapper():
    """A dict wrapping the rows under `records` is unwrapped."""
    codes = extract_codes({"records": [{"functionCode": "sentry_guard"}]})
    assert codes == {"sentry_guard"}


def test_extract_codes_ignores_blanks_and_non_dicts():
    """Blank strings and non-dict rows are skipped, not crashed on."""
    codes = extract_codes(
        {"data": [{"functionCode": ""}, "nonsense", 123, {"functionCode": "ok"}]}
    )
    assert codes == {"ok"}


def test_extract_codes_handles_empty():
    """An empty or unexpected payload yields an empty set, never an error."""
    assert extract_codes({}) == set()
    assert extract_codes({"success": False, "code": "404"}) == set()
    assert extract_codes(None) == set()


def test_has_code_is_case_insensitive_substring():
    """has_code matches a key as a case-insensitive substring of any code."""
    assert has_code({"ZK_climate_precondition"}, ("climate",)) is True
    assert has_code({"SENTRY_GUARD"}, ("sentry",)) is True
    assert has_code({"seat_heating"}, ("climate",)) is False


def test_feature_supported_maps_real_codes():
    """Each gated feature resolves against codes a real car returns."""
    present = extract_codes(LIST_WITH_CLIMATE_SENTRY)
    assert feature_supported(present, "climate") is True
    assert feature_supported(present, "sentry") is True

    absent = extract_codes(LIST_WITHOUT_CLIMATE_SENTRY)
    assert feature_supported(absent, "climate") is False
    assert feature_supported(absent, "sentry") is False
    # The list is genuinely present -- the gated features we DO advertise resolve.
    assert feature_supported(absent, "steering_wheel_heating") is True
    assert feature_supported(absent, "charging") is True
    assert feature_supported(absent, "windows") is True
    assert feature_supported(absent, "sunroof") is True


def test_feature_supported_unknown_feature_is_true():
    """An unmapped feature is treated as supported (never withheld)."""
    assert feature_supported({"anything"}, "not_a_feature") is True
    assert FEATURE_KEYS.get("not_a_feature") is None


def test_should_create_withholds_only_on_a_real_absent_list():
    """The only case that withholds: gating on, real list, feature absent."""
    absent = extract_codes(LIST_WITHOUT_CLIMATE_SENTRY)
    assert should_create(absent, "climate", gating_enabled=True) is False
    assert should_create(absent, "sentry", gating_enabled=True) is False


def test_should_create_is_conservative_by_default():
    """Every uncertain case creates the entity, matching the old behaviour."""
    absent = extract_codes(LIST_WITHOUT_CLIMATE_SENTRY)
    # Gating disabled -> always create, even when the list lacks the feature.
    assert should_create(absent, "climate", gating_enabled=False) is True
    # Unknown capabilities (fetch failed/empty) -> create.
    assert should_create(set(), "climate", gating_enabled=True) is True
    assert should_create(None, "sentry", gating_enabled=True) is True
    # Advertised feature -> create.
    present = extract_codes(LIST_WITH_CLIMATE_SENTRY)
    assert should_create(present, "climate", gating_enabled=True) is True
