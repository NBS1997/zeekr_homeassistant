"""Tests for the read-only capability probe's pure parsing helpers.

These cover only the payload parsing (no network, no Home Assistant): given a
capability response, do we correctly decide whether climate and sentry are
advertised? The signed GET itself is thin I/O over the library and is not
unit-tested here.
"""

from tools.probe_capabilities import extract_codes, has_code, summarize


# A capability payload shaped like a real list omits climate/sentry but still
# advertises seat heating — the shape we expect if the car/market gates the two
# features out (as opposed to the fetch having failed and returned nothing).
LIST_WITHOUT_CLIMATE_SENTRY = {
    "success": True,
    "data": [
        {"functionCode": "seat_heating"},
        {"functionCode": "steering_wheel_heating"},
        {"functionCode": "V_RCS"},
        {"functionCode": "remote_control_window"},
        {"paramCode": "new_seat_ventilation_position",
         "paramValueCode": "main_driver_seat"},
    ],
}

LIST_WITH_CLIMATE_SENTRY = {
    "success": True,
    "data": [
        {"functionCode": "climate_control"},
        {"functionCode": "C_RSM", "paramCode": "sentry_mode"},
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
    codes = extract_codes([{"functionCode": "V_RCS"}, {"functionCode": "climate"}])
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


def test_summarize_absent_climate_and_sentry():
    """The gated-out case: real list, but climate and sentry are missing."""
    flags = summarize(extract_codes(LIST_WITHOUT_CLIMATE_SENTRY))
    assert flags["climate"] is False
    assert flags["sentry"] is False
    # The list is genuinely present — known features still resolve True.
    assert flags["seat_heating"] is True
    assert flags["charging"] is True
    assert flags["windows"] is True


def test_summarize_present_climate_and_sentry():
    """When the car advertises both, the probe reports both True."""
    flags = summarize(extract_codes(LIST_WITH_CLIMATE_SENTRY))
    assert flags["climate"] is True
    assert flags["sentry"] is True
    assert flags["seat_heating"] is True
