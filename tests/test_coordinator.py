from types import SimpleNamespace
from unittest.mock import MagicMock, AsyncMock, patch
import pytest
import asyncio
from homeassistant.exceptions import HomeAssistantError
from custom_components.zeekr_ev.coordinator import ZeekrCoordinator
from custom_components.zeekr_ev.const import DOMAIN


class MockVehicle:
    def __init__(self, vin):
        self.vin = vin
        self.get_remote_control_state = MagicMock()
        self.get_status = MagicMock()
        self.get_charging_status = MagicMock()
        self.get_charging_limit = MagicMock()
        self.get_charge_plan = MagicMock()
        self.get_travel_plan = MagicMock()


class MockClient:
    def __init__(self, vehicles):
        self.get_vehicle_list = MagicMock(return_value=vehicles)
        self.login = MagicMock()


class DummyConfig:
    def __init__(self):
        self.data = {"polling_interval": 60}
        self.entry_id = "test_entry"
        self.config_dir = "/tmp/dummy_config_dir"

    def path(self, *args):
        return "/tmp/dummy_path"


class DummyHass:
    def __init__(self):
        self.config = DummyConfig()
        self.async_add_executor_job = AsyncMock(side_effect=lambda f, *args: f(*args))
        self.data = {DOMAIN: {}}
        self.loop = asyncio.get_event_loop()


def mock_data_update_coordinator_init(self, hass, logger, name, update_interval=None, update_method=None, request_refresh_debouncer=None, config_entry=None):
    """Mock DataUpdateCoordinator.__init__ to set basic attributes."""
    self.hass = hass
    self.logger = logger
    self.name = name
    self.config_entry = config_entry
    self.update_interval = update_interval
    self.data = None  # matches DataUpdateCoordinator, which initialises data to None
    self._listeners = {}  # HA keys listeners by remove-callback; values() is iterated
    self._micro_controller = MagicMock()


@pytest.mark.asyncio
async def test_coordinator_update_all_calls_made():
    vin = "VIN1"
    vehicle = MockVehicle(vin)
    # Mock return values
    vehicle.get_status.return_value = {
        "additionalVehicleStatus": {
            "electricVehicleStatus": {
                "chargerState": "1"
            }
        }
    }
    vehicle.get_remote_control_state.return_value = {"remote": "ok"}
    vehicle.get_charging_status.return_value = {"status": "charging"}
    vehicle.get_charging_limit.return_value = {"soc": "800"}
    vehicle.get_charge_plan.return_value = {"startTime": "00:00", "endTime": "06:00"}
    vehicle.get_travel_plan.return_value = {"scheduledTime": "1700000000000"}

    client = MockClient([vehicle])
    hass = DummyHass()

    with patch("homeassistant.helpers.update_coordinator.DataUpdateCoordinator.__init__", side_effect=mock_data_update_coordinator_init, autospec=True):
        coordinator = ZeekrCoordinator(hass, client, DummyConfig())

    # Mock stats
    coordinator.request_stats = MagicMock()
    coordinator.request_stats.async_load = AsyncMock()
    coordinator.request_stats.async_inc_request = AsyncMock()
    coordinator.request_stats.async_inc_invoke = AsyncMock()

    try:
        # Run update
        data = await coordinator._async_update_data()

        # Verify all methods were called
        vehicle.get_status.assert_called_once()
        vehicle.get_remote_control_state.assert_called_once()
        vehicle.get_charging_status.assert_called_once()
        vehicle.get_charging_limit.assert_called_once()
        vehicle.get_charge_plan.assert_called_once()
        vehicle.get_travel_plan.assert_called_once()

        # Verify data structure
        assert "chargingLimit" in data[vin]
        assert data[vin]["chargingLimit"]["soc"] == "800"
        assert "chargingStatus" in data[vin]
        assert data[vin]["chargingStatus"]["status"] == "charging"
        assert "remoteControlState" in data[vin]["additionalVehicleStatus"]
        assert data[vin]["additionalVehicleStatus"]["remoteControlState"]["remote"] == "ok"
        assert "chargePlan" in data[vin]
        assert data[vin]["chargePlan"]["startTime"] == "00:00"
        assert "travelPlan" in data[vin]
        assert data[vin]["travelPlan"]["scheduledTime"] == "1700000000000"
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_coordinator_update_multiple_vehicles():
    """Test parallel updates for multiple vehicles."""
    vin1 = "VIN1"
    vin2 = "VIN2"

    vehicle1 = MockVehicle(vin1)
    vehicle1.get_status.return_value = {"status": "v1_status"}
    vehicle1.get_remote_control_state.return_value = {"remote": "v1_remote"}
    vehicle1.get_charging_status.return_value = {"charging": "v1_charging"}
    vehicle1.get_charging_limit.return_value = {"limit": "v1_limit"}
    vehicle1.get_charge_plan.return_value = {"startTime": "00:00"}
    vehicle1.get_travel_plan.return_value = {"scheduledTime": "1700000000000"}

    vehicle2 = MockVehicle(vin2)
    vehicle2.get_status.return_value = {"status": "v2_status"}
    vehicle2.get_remote_control_state.return_value = {"remote": "v2_remote"}
    vehicle2.get_charging_status.return_value = {"charging": "v2_charging"}
    vehicle2.get_charging_limit.return_value = {"limit": "v2_limit"}
    vehicle2.get_charge_plan.return_value = {"startTime": "01:00"}
    vehicle2.get_travel_plan.return_value = {"scheduledTime": "1700000000001"}

    client = MockClient([vehicle1, vehicle2])
    hass = DummyHass()

    with patch("homeassistant.helpers.update_coordinator.DataUpdateCoordinator.__init__", side_effect=mock_data_update_coordinator_init, autospec=True):
        coordinator = ZeekrCoordinator(hass, client, DummyConfig())

    # Mock stats
    coordinator.request_stats = MagicMock()
    coordinator.request_stats.async_load = AsyncMock()
    coordinator.request_stats.async_inc_request = AsyncMock()
    coordinator.request_stats.async_inc_invoke = AsyncMock()

    try:
        # Run update
        data = await coordinator._async_update_data()

        # Check vehicle 1 data
        assert vin1 in data
        assert data[vin1]["chargingLimit"]["limit"] == "v1_limit"
        assert data[vin1]["chargingStatus"]["charging"] == "v1_charging"
        assert data[vin1]["additionalVehicleStatus"]["remoteControlState"]["remote"] == "v1_remote"

        # Check vehicle 2 data
        assert vin2 in data
        assert data[vin2]["chargingLimit"]["limit"] == "v2_limit"
        assert data[vin2]["chargingStatus"]["charging"] == "v2_charging"
        assert data[vin2]["additionalVehicleStatus"]["remoteControlState"]["remote"] == "v2_remote"

        # Verify no cross-talk
        assert data[vin1]["chargingLimit"]["limit"] != data[vin2]["chargingLimit"]["limit"]

    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_coordinator_update_status_failure_skips_others():
    vin = "VIN1"
    vehicle = MockVehicle(vin)
    # Mock status failure
    vehicle.get_status.side_effect = Exception("API Error")

    client = MockClient([vehicle])
    hass = DummyHass()

    with patch("homeassistant.helpers.update_coordinator.DataUpdateCoordinator.__init__", side_effect=mock_data_update_coordinator_init, autospec=True):
        coordinator = ZeekrCoordinator(hass, client, DummyConfig())

    # Mock stats
    coordinator.request_stats = MagicMock()
    coordinator.request_stats.async_load = AsyncMock()
    coordinator.request_stats.async_inc_request = AsyncMock()

    try:
        # Run update
        data = await coordinator._async_update_data()

        # Status called
        vehicle.get_status.assert_called_once()

        # Others should NOT be called
        vehicle.get_remote_control_state.assert_not_called()
        vehicle.get_charging_status.assert_not_called()
        vehicle.get_charging_limit.assert_not_called()
        vehicle.get_charge_plan.assert_not_called()
        vehicle.get_travel_plan.assert_not_called()

        # No data for this VIN
        assert vin not in data
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_coordinator_update_charging_limit_failure():
    vin = "VIN1"
    vehicle = MockVehicle(vin)
    vehicle.get_status.return_value = {}
    vehicle.get_charging_limit.side_effect = Exception("API Error")
    vehicle.get_remote_control_state.return_value = {"remote": "ok"}
    vehicle.get_charging_status.return_value = {"status": "ok"}
    vehicle.get_charge_plan.return_value = {"startTime": "00:00"}
    vehicle.get_travel_plan.return_value = {"scheduledTime": "1700000000000"}

    client = MockClient([vehicle])
    hass = DummyHass()

    with patch("homeassistant.helpers.update_coordinator.DataUpdateCoordinator.__init__", side_effect=mock_data_update_coordinator_init, autospec=True):
        coordinator = ZeekrCoordinator(hass, client, DummyConfig())

    # Mock stats
    coordinator.request_stats = MagicMock()
    coordinator.request_stats.async_load = AsyncMock()
    coordinator.request_stats.async_inc_request = AsyncMock()

    try:
        # Run update
        data = await coordinator._async_update_data()

        # Should not crash, just missing charging limit data
        assert "chargingLimit" not in data[vin]

        # Others should be present because they run in parallel and return_exceptions=True
        assert "chargingStatus" in data[vin]
        assert "remoteControlState" in data[vin]["additionalVehicleStatus"]
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_coordinator_carries_forward_last_known_on_status_failure():
    """A failed primary-status fetch keeps the last-known data for that VIN."""
    vin = "VIN1"
    vehicle = MockVehicle(vin)
    vehicle.get_status.side_effect = Exception("API Error")

    client = MockClient([vehicle])
    hass = DummyHass()

    with patch("homeassistant.helpers.update_coordinator.DataUpdateCoordinator.__init__", side_effect=mock_data_update_coordinator_init, autospec=True):
        coordinator = ZeekrCoordinator(hass, client, DummyConfig())

    coordinator.request_stats = MagicMock()
    coordinator.request_stats.async_inc_request = AsyncMock()

    # Seed last-known data from a previous successful poll.
    previous = {vin: {"additionalVehicleStatus": {"foo": "bar"}}}
    coordinator.data = previous

    try:
        result = await coordinator._async_update_vehicle(vehicle)
        assert result == (vin, previous[vin])
        # Sub-fetches must not run when the primary status fetch fails.
        vehicle.get_remote_control_state.assert_not_called()
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_coordinator_returns_none_when_no_last_known():
    """With no prior data, a failed status fetch still returns None (genuine unknown)."""
    vin = "VIN1"
    vehicle = MockVehicle(vin)
    vehicle.get_status.side_effect = Exception("API Error")

    client = MockClient([vehicle])
    hass = DummyHass()

    with patch("homeassistant.helpers.update_coordinator.DataUpdateCoordinator.__init__", side_effect=mock_data_update_coordinator_init, autospec=True):
        coordinator = ZeekrCoordinator(hass, client, DummyConfig())

    coordinator.request_stats = MagicMock()
    coordinator.request_stats.async_inc_request = AsyncMock()
    coordinator.data = None

    try:
        result = await coordinator._async_update_vehicle(vehicle)
        assert result is None
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_coordinator_stops_carrying_forward_after_max_stale_updates():
    """Carry-forward is bounded: after MAX_STALE_UPDATES failures it returns None."""
    from custom_components.zeekr_ev.coordinator import MAX_STALE_UPDATES

    vin = "VIN1"
    vehicle = MockVehicle(vin)
    vehicle.get_status.side_effect = Exception("API Error")

    client = MockClient([vehicle])
    hass = DummyHass()

    with patch("homeassistant.helpers.update_coordinator.DataUpdateCoordinator.__init__", side_effect=mock_data_update_coordinator_init, autospec=True):
        coordinator = ZeekrCoordinator(hass, client, DummyConfig())

    coordinator.request_stats = MagicMock()
    coordinator.request_stats.async_inc_request = AsyncMock()

    previous = {vin: {"additionalVehicleStatus": {"foo": "bar"}}}
    coordinator.data = previous

    try:
        # The first MAX_STALE_UPDATES failures carry the last-known data forward.
        for _ in range(MAX_STALE_UPDATES):
            assert await coordinator._async_update_vehicle(vehicle) == (vin, previous[vin])
        # The next failure exceeds the budget and drops the vehicle.
        assert await coordinator._async_update_vehicle(vehicle) is None
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_coordinator_resets_stale_count_on_successful_poll():
    """A successful poll clears the stale streak so carry-forward starts fresh."""
    from custom_components.zeekr_ev.coordinator import MAX_STALE_UPDATES

    vin = "VIN1"
    vehicle = MockVehicle(vin)
    good_status = {"additionalVehicleStatus": {"foo": "bar"}}

    client = MockClient([vehicle])
    hass = DummyHass()

    with patch("homeassistant.helpers.update_coordinator.DataUpdateCoordinator.__init__", side_effect=mock_data_update_coordinator_init, autospec=True):
        coordinator = ZeekrCoordinator(hass, client, DummyConfig())

    coordinator.request_stats = MagicMock()
    coordinator.request_stats.async_inc_request = AsyncMock()
    coordinator.data = {vin: good_status}

    try:
        # Burn through the stale budget with failures.
        vehicle.get_status.side_effect = Exception("API Error")
        for _ in range(MAX_STALE_UPDATES):
            await coordinator._async_update_vehicle(vehicle)
        assert coordinator._stale_count.get(vin) == MAX_STALE_UPDATES

        # A successful poll resets the streak...
        vehicle.get_status.side_effect = None
        vehicle.get_status.return_value = good_status
        await coordinator._async_update_vehicle(vehicle)
        assert vin not in coordinator._stale_count

        # ...so carry-forward is available again for a fresh failure.
        vehicle.get_status.side_effect = Exception("API Error")
        assert await coordinator._async_update_vehicle(vehicle) == (vin, good_status)
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


def _coordinator_with_vehicle(vehicle):
    """Build a coordinator wired to a single mock vehicle, stats stubbed out."""
    client = MockClient([vehicle])
    hass = DummyHass()

    with patch("homeassistant.helpers.update_coordinator.DataUpdateCoordinator.__init__", side_effect=mock_data_update_coordinator_init, autospec=True):
        coordinator = ZeekrCoordinator(hass, client, DummyConfig())

    coordinator.request_stats = MagicMock()
    coordinator.request_stats.async_load = AsyncMock()
    coordinator.request_stats.async_inc_request = AsyncMock()
    coordinator._vtm_store = MagicMock()
    coordinator._vtm_store.async_load = AsyncMock(return_value=None)
    coordinator._owner_journey_store = MagicMock()
    coordinator._owner_journey_store.async_load = AsyncMock(return_value=None)
    coordinator._owner_routes_store = MagicMock()
    coordinator._owner_routes_store.async_load = AsyncMock(return_value=None)
    return coordinator


def _vehicle_with_journey_log(vin="VIN1"):
    """A mock vehicle whose secondary fetches all succeed, journey log included.

    get_status uses a side_effect so every poll gets a *fresh* dict, the way the
    real client does. A shared return_value dict would be mutated in place by
    the coordinator and leak the previous poll's keys into the next one.
    """
    vehicle = MockVehicle(vin)
    vehicle.get_status.side_effect = lambda: {}
    vehicle.get_remote_control_state.return_value = {"remote": "ok"}
    vehicle.get_charging_status.return_value = {"status": "ok"}
    vehicle.get_charging_limit.return_value = {"soc": "800"}
    vehicle.get_charge_plan.return_value = {"startTime": "00:00"}
    vehicle.get_travel_plan.return_value = {"scheduledTime": "1700000000000"}
    vehicle.get_journey_log = MagicMock(return_value=[{"tripId": "1"}])
    return vehicle


@pytest.mark.asyncio
async def test_secondary_fetch_carries_forward_on_empty_poll():
    """An empty journey-log poll keeps the previous value instead of dropping it."""
    vin = "VIN1"
    vehicle = _vehicle_with_journey_log(vin)
    coordinator = _coordinator_with_vehicle(vehicle)

    try:
        _, first = await coordinator._async_update_vehicle(vehicle)
        assert first["journeyLog"] == [{"tripId": "1"}]

        # The endpoint intermittently answers with an empty list.
        vehicle.get_journey_log.return_value = []
        _, second = await coordinator._async_update_vehicle(vehicle)
        assert second["journeyLog"] == [{"tripId": "1"}]
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_secondary_fetch_carry_forward_is_bounded():
    """After MAX_STALE_UPDATES empty polls the key drops rather than going stale forever."""
    from custom_components.zeekr_ev.coordinator import MAX_STALE_UPDATES

    vin = "VIN1"
    vehicle = _vehicle_with_journey_log(vin)
    coordinator = _coordinator_with_vehicle(vehicle)

    try:
        await coordinator._async_update_vehicle(vehicle)

        vehicle.get_journey_log.return_value = []
        for _ in range(MAX_STALE_UPDATES):
            _, data = await coordinator._async_update_vehicle(vehicle)
            assert data["journeyLog"] == [{"tripId": "1"}]

        _, data = await coordinator._async_update_vehicle(vehicle)
        assert "journeyLog" not in data
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_secondary_fetch_stale_streak_resets_on_success():
    """A good poll resets the streak, so an alternating endpoint never expires."""
    from custom_components.zeekr_ev.coordinator import MAX_STALE_UPDATES

    vin = "VIN1"
    vehicle = _vehicle_with_journey_log(vin)
    coordinator = _coordinator_with_vehicle(vehicle)

    try:
        await coordinator._async_update_vehicle(vehicle)

        # This is the observed real-world pattern: fail, recover, fail, recover.
        for _ in range(MAX_STALE_UPDATES * 3):
            vehicle.get_journey_log.return_value = []
            _, data = await coordinator._async_update_vehicle(vehicle)
            assert data["journeyLog"] == [{"tripId": "1"}]

            vehicle.get_journey_log.return_value = [{"tripId": "1"}]
            _, data = await coordinator._async_update_vehicle(vehicle)
            assert data["journeyLog"] == [{"tripId": "1"}]
            assert (vin, "journeyLog") not in coordinator._secondary_stale_count
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_carry_forward_does_not_clobber_fresh_primary_status():
    """Carried-forward chargingStatus must not overwrite fresh primary-status fields."""
    vin = "VIN1"
    vehicle = _vehicle_with_journey_log(vin)
    vehicle.get_status.side_effect = lambda: {"chargingStatus": {"soc": "50"}}
    vehicle.get_charging_status.return_value = {"plugState": "1"}
    coordinator = _coordinator_with_vehicle(vehicle)

    try:
        _, first = await coordinator._async_update_vehicle(vehicle)
        assert first["chargingStatus"] == {"soc": "50", "plugState": "1"}

        # Primary status moves on while the secondary fetch comes back empty.
        vehicle.get_status.side_effect = lambda: {"chargingStatus": {"soc": "72"}}
        vehicle.get_charging_status.return_value = {}
        _, second = await coordinator._async_update_vehicle(vehicle)

        # The fresh SoC survives; only the secondary fetch's own field is held.
        assert second["chargingStatus"] == {"soc": "72", "plugState": "1"}
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_no_carry_forward_without_a_previous_value():
    """An endpoint that has never answered stays absent — nothing to carry."""
    vin = "VIN1"
    vehicle = _vehicle_with_journey_log(vin)
    vehicle.get_journey_log.return_value = []
    coordinator = _coordinator_with_vehicle(vehicle)

    try:
        _, data = await coordinator._async_update_vehicle(vehicle)
        assert "journeyLog" not in data
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


def _vtm_status(temp="3.0", duration="1440"):
    """Return a usable refrigeration-box status payload."""
    return {
        "activeStatus": "1",
        "currentTemperature": "2.0",
        "vtmTsActive": "false",
        "vtmModel": {
            "setting": [
                {
                    "temp": temp,
                    "duration": duration,
                }
            ]
        },
    }


@pytest.mark.asyncio
async def test_vtm_status_is_discovered_and_polled():
    """A usable VTM response enables ongoing polling for that VIN."""
    vehicle = _vehicle_with_journey_log()
    vehicle.get_vtm_status = MagicMock(return_value=_vtm_status())
    coordinator = _coordinator_with_vehicle(vehicle)

    try:
        _, first = await coordinator._async_update_vehicle(vehicle)
        _, second = await coordinator._async_update_vehicle(vehicle)

        assert first["vtmStatus"] == _vtm_status()
        assert second["vtmStatus"] == _vtm_status()
        assert vehicle.get_vtm_status.call_count == 2
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_off_vtm_status_keeps_cached_setting():
    """An off response keeps the last target and timer, not measured temperature."""
    vehicle = _vehicle_with_journey_log()
    vehicle.get_vtm_status = MagicMock(
        side_effect=[
            _vtm_status(temp="4.0", duration="1320"),
            {"activeStatus": "0"},
        ]
    )
    coordinator = _coordinator_with_vehicle(vehicle)

    try:
        _, first = await coordinator._async_update_vehicle(vehicle)
        _, second = await coordinator._async_update_vehicle(vehicle)

        assert first["vtmStatus"]["activeStatus"] == "1"
        assert second["vtmStatus"] == {
            "activeStatus": "0",
            "vtmTsActive": "false",
            "vtmModel": {
                "setting": [
                    {
                        "temp": "4.0",
                        "duration": "1320",
                    }
                ]
            },
        }
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_off_vtm_status_prefers_fresh_setting_to_cache():
    """Fresh off-state controls win when only the timer flag is omitted."""
    vehicle = _vehicle_with_journey_log()
    vehicle.get_vtm_status = MagicMock(
        side_effect=[
            _vtm_status(temp="4.0", duration="1320"),
            {
                "activeStatus": "0",
                "vtmModel": {
                    "setting": [{"temp": "5.0", "duration": "600"}]
                },
            },
        ]
    )
    coordinator = _coordinator_with_vehicle(vehicle)

    try:
        await coordinator._async_update_vehicle(vehicle)
        _, second = await coordinator._async_update_vehicle(vehicle)

        assert second["vtmStatus"]["vtmTsActive"] == "false"
        assert second["vtmStatus"]["vtmModel"]["setting"][0] == {
            "temp": "5.0",
            "duration": "600",
        }
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_vtm_setting_survives_coordinator_restart():
    """Persisted controls let an off accessory be rediscovered after restart."""
    first_vehicle = _vehicle_with_journey_log()
    first_vehicle.get_vtm_status = MagicMock(
        return_value=_vtm_status(temp="4.0", duration="1320")
    )
    first = _coordinator_with_vehicle(first_vehicle)

    second_vehicle = _vehicle_with_journey_log()
    second_vehicle.get_vtm_status = MagicMock(
        return_value={"activeStatus": "0"}
    )
    second = _coordinator_with_vehicle(second_vehicle)

    try:
        await first._async_update_vehicle(first_vehicle)
        saved = first._vtm_store.async_delay_save.call_args.args[0]()
        second._vtm_store.async_load.return_value = saved

        await second.async_init_stats()
        _, data = await second._async_update_vehicle(second_vehicle)

        assert data["vtmStatus"] == {
            "activeStatus": "0",
            "vtmTsActive": "false",
            "vtmModel": {
                "setting": [{"temp": "4.0", "duration": "1320"}]
            },
        }
    finally:
        for coordinator in (first, second):
            if coordinator._unsub_reset:
                coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_persisted_vtm_setting_keeps_probing_after_empty_responses():
    """A previously fitted accessory remains eligible for later discovery."""
    vehicle = _vehicle_with_journey_log()
    vehicle.get_vtm_status = MagicMock(
        side_effect=[{}, {}, {}, _vtm_status(temp="4.0", duration="1320")]
    )
    coordinator = _coordinator_with_vehicle(vehicle)
    coordinator._vtm_store.async_load.return_value = {
        vehicle.vin: _vtm_status(temp="4.0", duration="1320")
    }

    try:
        await coordinator.async_init_stats()
        results = [
            await coordinator._async_update_vehicle(vehicle)
            for _ in range(4)
        ]

        assert all("vtmStatus" not in data for _, data in results[:3])
        assert results[3][1]["vtmStatus"] == _vtm_status(
            temp="4.0", duration="1320"
        )
        assert vehicle.get_vtm_status.call_count == 4
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_initial_off_vtm_status_keeps_probing():
    """An explicit off response is not evidence that the accessory is absent."""
    vehicle = _vehicle_with_journey_log()
    vehicle.get_vtm_status = MagicMock(return_value={"activeStatus": "0"})
    coordinator = _coordinator_with_vehicle(vehicle)

    try:
        results = [
            await coordinator._async_update_vehicle(vehicle)
            for _ in range(4)
        ]

        assert all("vtmStatus" not in data for _, data in results)
        assert vehicle.get_vtm_status.call_count == 4
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        {},
        {"vtmModel": {"setting": []}},
        {"vtmModel": {"setting": [{"temp": "unknown", "duration": "1440"}]}},
        {
            "vtmTsActive": "false",
            "vtmModel": {"setting": [{"temp": "3.0", "duration": "1440"}]},
        },
        {
            "activeStatus": "1",
            "vtmModel": {"setting": [{"temp": "3.0", "duration": "1440"}]},
        },
        _vtm_status(temp="-16"),
        _vtm_status(temp="21"),
        _vtm_status(temp="51"),
        _vtm_status(temp=True),
        _vtm_status(duration="59"),
        _vtm_status(duration="600.5"),
        _vtm_status(duration="1441"),
        _vtm_status(duration=True),
    ],
)
async def test_unusable_initial_vtm_status_disables_after_three_polls(response):
    """Three unusable responses opt that VIN out until reload."""
    vehicle = _vehicle_with_journey_log()
    vehicle.get_vtm_status = MagicMock(return_value=response)
    coordinator = _coordinator_with_vehicle(vehicle)

    try:
        results = [
            await coordinator._async_update_vehicle(vehicle)
            for _ in range(4)
        ]

        assert all("vtmStatus" not in data for _, data in results)
        assert vehicle.get_vtm_status.call_count == 3
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_vtm_poll_holds_write_lock_until_update_is_ready():
    """A pending whole-vehicle poll must not publish over a VTM write."""
    vehicle = _vehicle_with_journey_log()
    vehicle.get_vtm_status = MagicMock(return_value=_vtm_status())

    def get_status():
        return {}

    vehicle.get_status = get_status
    coordinator = _coordinator_with_vehicle(vehicle)
    coordinator.vehicles = [vehicle]
    status_started = asyncio.Event()
    release_status = asyncio.Event()
    write_acquired = asyncio.Event()
    visible_data = None

    async def executor(func, *args):
        if func is get_status:
            status_started.set()
            await release_status.wait()
        return func(*args)

    coordinator.hass.async_add_executor_job = executor

    async def take_write_lock():
        nonlocal visible_data
        lock = coordinator.vtm_locks.setdefault(vehicle.vin, asyncio.Lock())
        async with lock:
            visible_data = coordinator.data
            write_acquired.set()

    poll = asyncio.create_task(coordinator._async_update_data())
    await status_started.wait()
    write = asyncio.create_task(take_write_lock())
    await asyncio.sleep(0)

    try:
        assert not write_acquired.is_set()
    finally:
        release_status.set()
        await asyncio.gather(poll, write)
        assert visible_data == poll.result()
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_failed_initial_vtm_probe_is_retried():
    """A transient first-probe failure must not hide a fitted accessory."""
    vehicle = _vehicle_with_journey_log()
    vehicle.get_vtm_status = MagicMock(
        side_effect=[Exception("API Error"), _vtm_status()]
    )
    coordinator = _coordinator_with_vehicle(vehicle)

    try:
        _, first = await coordinator._async_update_vehicle(vehicle)
        _, second = await coordinator._async_update_vehicle(vehicle)

        assert "vtmStatus" not in first
        assert second["vtmStatus"] == _vtm_status()
        assert vehicle.get_vtm_status.call_count == 2
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_vtm_probe_error_breaks_unusable_response_streak():
    """Only consecutive unusable responses opt a VIN out."""
    vehicle = _vehicle_with_journey_log()
    vehicle.get_vtm_status = MagicMock(
        side_effect=[
            {},
            {},
            Exception("API Error"),
            {},
            {},
            _vtm_status(),
        ]
    )
    coordinator = _coordinator_with_vehicle(vehicle)

    try:
        results = [
            await coordinator._async_update_vehicle(vehicle)
            for _ in range(6)
        ]

        assert all("vtmStatus" not in data for _, data in results[:5])
        assert results[5][1]["vtmStatus"] == _vtm_status()
        assert vehicle.get_vtm_status.call_count == 6
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_vtm_status_carries_forward_after_discovery():
    """A malformed later response uses the normal bounded stale-data path."""
    vehicle = _vehicle_with_journey_log()
    vehicle.get_vtm_status = MagicMock(
        side_effect=[_vtm_status(), {"vtmModel": {"setting": []}}]
    )
    coordinator = _coordinator_with_vehicle(vehicle)

    try:
        _, first = await coordinator._async_update_vehicle(vehicle)
        _, second = await coordinator._async_update_vehicle(vehicle)

        assert second["vtmStatus"] == first["vtmStatus"]
        assert coordinator._secondary_stale_count[("VIN1", "vtmStatus")] == 1
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


# A status error carrying the single-session "logged in elsewhere" code.
_BUMP_ERROR = Exception(
    "Failed to get vehicle status: {'code': '079021', 'msg': "
    "'The account is currently logged in elsewhere.'}"
)


def test_is_session_bumped_detects_079021():
    """The 079021 business code is recognised in a stringified fetch error."""
    from custom_components.zeekr_ev.coordinator import _is_session_bumped

    assert _is_session_bumped(_BUMP_ERROR) is True
    assert _is_session_bumped(Exception("API Error")) is False


@pytest.mark.asyncio
async def test_coordinator_reclaims_session_on_bump_and_retries():
    """A 079021 failure triggers one re-login, then the retry succeeds."""
    vin = "VIN1"
    good_status = {"additionalVehicleStatus": {"foo": "bar"}}
    vehicle = MockVehicle(vin)
    vehicle.get_status.side_effect = [_BUMP_ERROR, good_status]
    coordinator = _coordinator_with_vehicle(vehicle)

    try:
        result = await coordinator._async_update_vehicle(vehicle)
        assert result == (vin, good_status)
        # Reclaimed exactly once, and the status fetch was retried.
        coordinator.client.login.assert_called_once_with(relogin=True)
        assert vehicle.get_status.call_count == 2
        # A reclaimed-and-confirmed poll leaves no stale streak behind.
        assert vin not in coordinator._stale_count
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


def _owner_coordinator(vin="VIN1", owner_creds=True):
    """Coordinator wired to a mock vehicle, with owner creds on the entry."""
    vehicle = _vehicle_with_journey_log(vin)
    coordinator = _coordinator_with_vehicle(vehicle)
    coordinator.vehicles = [vehicle]
    coordinator.data = {vin: {}}
    if owner_creds:
        coordinator.entry.data = {
            "polling_interval": 60,
            "owner_username": "owner@example.com",
            "owner_password": "s3cret",
        }
    else:
        coordinator.entry.data = {"polling_interval": 60}
    return coordinator


@pytest.mark.asyncio
async def test_owner_journey_overrides_shared_log():
    """A manual owner pull overrides the (owner-gated) shared journey log."""
    vin = "VIN1"
    vehicle = _vehicle_with_journey_log(vin)
    coordinator = _coordinator_with_vehicle(vehicle)
    coordinator._owner_journey = {vin: {"total": 3, "data": [{"tripId": 9}]}}
    coordinator._owner_journey_pulled_at = {vin: "2026-12-06T00:00:00+00:00"}

    try:
        _, data = await coordinator._async_update_vehicle(vehicle)
        assert data["journeyLog"] == {"total": 3, "data": [{"tripId": 9}]}
        assert data["journeyLogOwnerPulledAt"] == "2026-12-06T00:00:00+00:00"
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_coordinator_bump_then_still_bumped_serves_stale():
    """If the retry is still bumped, carry-forward/stale handling takes over."""
    vin = "VIN1"
    vehicle = MockVehicle(vin)
    vehicle.get_status.side_effect = _BUMP_ERROR
    coordinator = _coordinator_with_vehicle(vehicle)
    previous = {vin: {"additionalVehicleStatus": {"foo": "bar"}}}
    coordinator.data = previous

    try:
        result = await coordinator._async_update_vehicle(vehicle)
        # Reclaim attempted once; retry still failed, so serve last-known.
        coordinator.client.login.assert_called_once_with(relogin=True)
        assert vehicle.get_status.call_count == 2
        assert result == (vin, previous[vin])
        assert coordinator._stale_count.get(vin) == 1
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_pull_owner_journey_success():
    """Owner pull logs in, stores the slot, merges into data, summarises."""
    vin = "VIN1"
    coordinator = _owner_coordinator(vin)

    owner_vehicle = SimpleNamespace(
        vin=vin,
        get_journey_log=MagicMock(
            return_value={"total": 2, "data": [{"tripId": 1}, {"tripId": 2}]}
        ),
    )
    owner_client = SimpleNamespace(
        login=MagicMock(),
        get_vehicle_list=MagicMock(return_value=[owner_vehicle]),
    )
    coordinator._build_owner_client = MagicMock(return_value=owner_client)

    try:
        summary = await coordinator.async_pull_owner_journey(vin)

        assert summary == {vin: 2}
        owner_client.login.assert_called_once()
        owner_vehicle.get_journey_log.assert_called_once_with(
            page_size=50, days_back=365, end_time=0
        )
        assert coordinator._owner_journey[vin]["total"] == 2
        assert coordinator.data[vin]["journeyLog"]["total"] == 2
        assert coordinator.data[vin]["journeyLogOwnerPulledAt"]
        # A successful pull persists the slots.
        coordinator._owner_journey_store.async_delay_save.assert_called_once()
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_reclaim_session_is_rate_limited():
    """Reclaim re-logs in at most once per cooldown window."""
    vehicle = MockVehicle("VIN1")
    coordinator = _coordinator_with_vehicle(vehicle)

    try:
        await coordinator._reclaim_session()
        await coordinator._reclaim_session()
        # The second call is inside the cooldown, so no second login.
        coordinator.client.login.assert_called_once_with(relogin=True)
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_non_bump_error_does_not_reclaim():
    """A non-079021 fetch error never triggers a re-login."""
    vin = "VIN1"
    vehicle = MockVehicle(vin)
    vehicle.get_status.side_effect = Exception("API Error")
    coordinator = _coordinator_with_vehicle(vehicle)
    coordinator.data = {vin: {"additionalVehicleStatus": {"foo": "bar"}}}

    try:
        await coordinator._async_update_vehicle(vehicle)
        coordinator.client.login.assert_not_called()
        assert vehicle.get_status.call_count == 1
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_pull_owner_journey_requires_credentials():
    """Without owner creds the pull raises and never builds a client."""
    coordinator = _owner_coordinator(owner_creds=False)
    assert coordinator.has_owner_credentials() is False

    try:
        with pytest.raises(HomeAssistantError):
            await coordinator.async_pull_owner_journey("VIN1")
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


def test_journey_trips_tolerates_both_shapes():
    """journey_trips reads rows from the documented `list` or the live `data`."""
    from custom_components.zeekr_ev.coordinator import journey_trips

    assert journey_trips({"total": 2, "list": [{"tripId": 1}, {"tripId": 2}]}) == [
        {"tripId": 1},
        {"tripId": 2},
    ]
    # Live owner responses nest rows under `data` with `list` empty/absent.
    assert journey_trips({"total": 1, "list": [], "data": [{"tripId": 9}]}) == [
        {"tripId": 9}
    ]
    assert journey_trips({"total": 1, "data": [{"tripId": 9}]}) == [{"tripId": 9}]
    # Explicit null, missing key, or a non-dict all yield an empty list.
    assert journey_trips({"total": 0, "data": None}) == []
    assert journey_trips({}) == []
    assert journey_trips(None) == []


@pytest.mark.asyncio
async def test_pull_owner_journey_counts_list_shape():
    """The pull summary counts rows even when the API uses the `list` key."""
    vin = "VIN1"
    coordinator = _owner_coordinator(vin)

    owner_vehicle = SimpleNamespace(
        vin=vin,
        get_journey_log=MagicMock(
            return_value={
                "total": 3,
                "list": [{"tripId": 1}, {"tripId": 2}, {"tripId": 3}],
            }
        ),
    )
    owner_client = SimpleNamespace(
        login=MagicMock(),
        get_vehicle_list=MagicMock(return_value=[owner_vehicle]),
    )
    coordinator._build_owner_client = MagicMock(return_value=owner_client)

    try:
        summary = await coordinator.async_pull_owner_journey(vin)
        assert summary == {vin: 3}
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


def test_coordinator_passes_config_entry_to_base():
    """The coordinator must hand its entry to DataUpdateCoordinator, so that
    async_config_entry_first_refresh works when async_reload_entry calls
    async_setup_entry directly (options save / reload) outside HA's context."""
    vehicle = MockVehicle("VIN1")
    coordinator = _coordinator_with_vehicle(vehicle)
    try:
        assert coordinator.config_entry is coordinator.entry
        assert coordinator.config_entry is not None
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_pull_owner_journey_paginates_full_history():
    """The pull walks back in time window by window and merges all trips."""
    vin = "VIN1"
    coordinator = _owner_coordinator(vin)

    base = 1_700_000_000_000

    def trips(lo, hi):
        # Newest first, as the API returns them.
        return [{"tripId": i, "startTime": base - i * 1000} for i in range(lo, hi)]

    page1 = {"total": 120, "data": trips(0, 50)}
    page2 = {"total": 70, "data": trips(50, 100)}
    page3 = {"total": 20, "data": trips(100, 120)}
    owner_vehicle = SimpleNamespace(
        vin=vin,
        get_journey_log=MagicMock(side_effect=[page1, page2, page3]),
    )
    owner_client = SimpleNamespace(
        login=MagicMock(),
        get_vehicle_list=MagicMock(return_value=[owner_vehicle]),
    )
    coordinator._build_owner_client = MagicMock(return_value=owner_client)

    try:
        summary = await coordinator.async_pull_owner_journey(vin)
        # All 120 trips collected across three windows (50 + 50 + 20).
        assert summary == {vin: 120}
        assert len(coordinator._owner_journey[vin]["data"]) == 120
        assert coordinator._owner_journey[vin]["total"] == 120
        # Each window ends just before the oldest trip of the previous one.
        ends = [
            c.kwargs["end_time"]
            for c in owner_vehicle.get_journey_log.call_args_list
        ]
        assert ends == [0, base - 49_000 - 1, base - 99_000 - 1]
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_pull_owner_journey_stops_when_paging_ignored():
    """A server that returns the same page every time still terminates."""
    vin = "VIN1"
    coordinator = _owner_coordinator(vin)

    same = {
        "total": 999,
        "data": [{"tripId": i, "startTime": 1_000_000 - i} for i in range(50)],
    }
    owner_vehicle = SimpleNamespace(
        vin=vin,
        get_journey_log=MagicMock(return_value=same),
    )
    owner_client = SimpleNamespace(
        login=MagicMock(),
        get_vehicle_list=MagicMock(return_value=[owner_vehicle]),
    )
    coordinator._build_owner_client = MagicMock(return_value=owner_client)

    try:
        summary = await coordinator.async_pull_owner_journey(vin)
        # Second page adds nothing new -> stop; only the first 50 kept.
        assert summary == {vin: 50}
        assert owner_vehicle.get_journey_log.call_count == 2
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_pull_owner_journey_empty_keeps_stored_log():
    """An empty/refused pull does not wipe a previously stored owner log."""
    vin = "VIN1"
    coordinator = _owner_coordinator(vin)
    coordinator._owner_journey = {vin: {"total": 2, "data": [{"tripId": 1}]}}

    owner_vehicle = SimpleNamespace(
        vin=vin,
        get_journey_log=MagicMock(return_value={}),
    )
    owner_client = SimpleNamespace(
        login=MagicMock(),
        get_vehicle_list=MagicMock(return_value=[owner_vehicle]),
    )
    coordinator._build_owner_client = MagicMock(return_value=owner_client)

    try:
        summary = await coordinator.async_pull_owner_journey(vin)
        # Stored log preserved, summary reports the stored count, no save.
        assert coordinator._owner_journey[vin]["data"] == [{"tripId": 1}]
        assert summary == {vin: 1}
        coordinator._owner_journey_store.async_delay_save.assert_not_called()
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_async_init_stats_restores_owner_journey():
    """Persisted owner trips are reloaded on init so a restart keeps them."""
    vin = "VIN1"
    vehicle = MockVehicle(vin)
    coordinator = _coordinator_with_vehicle(vehicle)
    coordinator._owner_journey_store.async_load = AsyncMock(
        return_value={
            "journey": {vin: {"total": 2, "data": [{"tripId": 7}]}},
            "pulled_at": {vin: "2026-12-06T00:00:00+00:00"},
        }
    )
    coordinator.api_version = None
    coordinator.hass.async_add_executor_job = AsyncMock(return_value="x")

    try:
        await coordinator.async_init_stats()
        assert coordinator._owner_journey[vin]["data"] == [{"tripId": 7}]
        assert coordinator._owner_journey_pulled_at[vin] == (
            "2026-12-06T00:00:00+00:00"
        )
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_pull_owner_trackpoints_success():
    """Owner trackpoint pull normalises points, stores the route, persists."""
    vin = "VIN1"
    coordinator = _owner_coordinator(vin)

    owner_vehicle = SimpleNamespace(
        vin=vin,
        get_trip_trackpoints=MagicMock(
            return_value={
                "list": [
                    {"latitude": -37.80, "longitude": 144.90},
                    {"latitude": -37.81, "longitude": 144.91},
                ]
            }
        ),
    )
    owner_client = SimpleNamespace(
        login=MagicMock(),
        get_vehicle_list=MagicMock(return_value=[owner_vehicle]),
    )
    coordinator._build_owner_client = MagicMock(return_value=owner_client)

    try:
        result = await coordinator.async_pull_owner_trackpoints(
            vin, 7, 1700000000000
        )
        assert result["points"] == 2
        assert result["geojson"]["type"] == "LineString"
        assert result["geojson"]["coordinates"][0] == [144.9, -37.8]
        owner_vehicle.get_trip_trackpoints.assert_called_once_with(
            1700000000000, 7
        )
        # Cached by trip id, and it is the vehicle's latest route.
        stored = coordinator.cached_route(vin, 7)
        assert stored["count"] == 2
        assert stored["trip_id"] == 7
        assert coordinator.last_route(vin) is stored
        coordinator._owner_routes_store.async_delay_save.assert_called_once()
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_pull_owner_trackpoints_empty_raises():
    """A trip with no trackpoints raises rather than storing an empty route."""
    vin = "VIN1"
    coordinator = _owner_coordinator(vin)

    owner_vehicle = SimpleNamespace(
        vin=vin,
        get_trip_trackpoints=MagicMock(return_value={}),
    )
    owner_client = SimpleNamespace(
        login=MagicMock(),
        get_vehicle_list=MagicMock(return_value=[owner_vehicle]),
    )
    coordinator._build_owner_client = MagicMock(return_value=owner_client)

    try:
        with pytest.raises(HomeAssistantError):
            await coordinator.async_pull_owner_trackpoints(vin, 7, 1)
        assert coordinator.cached_route(vin, 7) is None
        assert coordinator.last_route(vin) is None
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_pull_owner_routes_batch_caches_all_in_one_login():
    """Batch route pull logs in once, caches every trip, and skips re-runs."""
    vin = "VIN1"
    coordinator = _owner_coordinator(vin)
    coordinator._owner_journey = {
        vin: {
            "total": 2,
            "data": [
                {"tripId": 10, "reportTime": 1000, "startTime": 200},
                {"tripId": 11, "reportTime": 1100, "startTime": 300},
            ],
        }
    }
    tp = {
        "list": [
            {"latitude": -37.80, "longitude": 144.90},
            {"latitude": -37.81, "longitude": 144.91},
        ]
    }
    owner_vehicle = SimpleNamespace(
        vin=vin, get_trip_trackpoints=MagicMock(return_value=tp)
    )
    owner_client = SimpleNamespace(
        login=MagicMock(),
        get_vehicle_list=MagicMock(return_value=[owner_vehicle]),
    )
    coordinator._build_owner_client = MagicMock(return_value=owner_client)

    try:
        result = await coordinator.async_pull_owner_routes(vin)
        assert result["fetched"] == 2
        assert result["failed"] == 0
        assert result["cached_total"] == 2
        owner_client.login.assert_called_once()
        assert owner_vehicle.get_trip_trackpoints.call_count == 2
        assert coordinator.cached_route(vin, 10)["count"] == 2
        assert set(coordinator.cached_routes(vin)) == {"1000_10", "1100_11"}

        # Re-running skips already-cached trips: no new login, no fetches.
        owner_vehicle.get_trip_trackpoints.reset_mock()
        again = await coordinator.async_pull_owner_routes(vin)
        assert again["fetched"] == 0
        assert again["cached_total"] == 2
        owner_vehicle.get_trip_trackpoints.assert_not_called()
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_routes_with_repeating_trip_ids_do_not_collide():
    """tripId restarts daily: two trips #1 on different days keep own routes."""
    vin = "VIN1"
    coordinator = _owner_coordinator(vin)
    coordinator._owner_journey = {
        vin: {
            "total": 2,
            "data": [
                {"tripId": 1, "reportTime": 2000, "startTime": 2000},  # today
                {"tripId": 1, "reportTime": 1000, "startTime": 1000},  # yesterday
            ],
        }
    }

    def trackpoints(report_time, trip_id):
        # A different place per trip so a mix-up would be visible.
        lat = -37.0 if report_time == 2000 else -38.0
        return {"list": [{"latitude": lat, "longitude": 147.0},
                         {"latitude": lat + 0.1, "longitude": 147.1}]}

    owner_vehicle = SimpleNamespace(
        vin=vin, get_trip_trackpoints=MagicMock(side_effect=trackpoints)
    )
    owner_client = SimpleNamespace(
        login=MagicMock(),
        get_vehicle_list=MagicMock(return_value=[owner_vehicle]),
    )
    coordinator._build_owner_client = MagicMock(return_value=owner_client)

    try:
        result = await coordinator.async_pull_owner_routes(vin)
        assert result["fetched"] == 2
        assert result["cached_total"] == 2
        today = coordinator.cached_route(vin, 1, 2000)
        yesterday = coordinator.cached_route(vin, 1, 1000)
        assert today["points"][0]["lat"] == -37.0
        assert yesterday["points"][0]["lat"] == -38.0
        # Without a report time, the most recent trip #1 wins.
        assert coordinator.cached_route(vin, 1) is today
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_init_rekeys_routes_stored_by_bare_trip_id():
    """Routes saved by older versions (keyed by tripId) are re-keyed on load."""
    vin = "VIN1"
    vehicle = MockVehicle(vin)
    coordinator = _coordinator_with_vehicle(vehicle)
    legacy_route = {"trip_id": 3, "trip_report_time": 5000, "points": [], "count": 0}
    coordinator._owner_routes_store.async_load = AsyncMock(
        return_value={"routes": {vin: {"3": legacy_route}}, "last": {vin: "3"}}
    )
    coordinator.hass.async_add_executor_job = AsyncMock(return_value="x")

    try:
        await coordinator.async_init_stats()
        assert set(coordinator.cached_routes(vin)) == {"5000_3"}
        assert coordinator.cached_route(vin, 3, 5000) == legacy_route
        # The old bare-id "last" pointer still resolves.
        assert coordinator.last_route(vin) == legacy_route
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


def _adaptive_coordinator(vehicle):
    client = MockClient([vehicle])
    hass = DummyHass()
    with patch(
        "homeassistant.helpers.update_coordinator.DataUpdateCoordinator.__init__",
        side_effect=mock_data_update_coordinator_init,
        autospec=True,
    ):
        coordinator = ZeekrCoordinator(hass, client, DummyConfig())
    coordinator.request_stats = MagicMock()
    coordinator.request_stats.async_inc_request = AsyncMock()
    coordinator.request_stats.async_inc_invoke = AsyncMock()
    return coordinator


@pytest.mark.asyncio
async def test_smart_polling_skips_secondaries_while_asleep():
    """Asleep and unplugged: second sleeping poll is status-only, data carried."""
    vin = "VIN1"
    vehicle = MockVehicle(vin)
    vehicle.get_status.return_value = {
        "basicVehicleStatus": {"usageMode": "0", "engineStatus": "engine-off"},
        "additionalVehicleStatus": {
            "electricVehicleStatus": {"statusOfChargerConnection": "0", "chargerState": "0"}
        },
    }
    vehicle.get_remote_control_state.return_value = {"remote": "ok"}
    vehicle.get_charging_status.return_value = {"status": "idle"}
    vehicle.get_charging_limit.return_value = {"soc": "800"}
    vehicle.get_charge_plan.return_value = {"startTime": "00:00"}
    vehicle.get_travel_plan.return_value = {"scheduledTime": "1"}
    coordinator = _adaptive_coordinator(vehicle)
    try:
        await coordinator._async_update_data()  # first poll: full
        assert vehicle.get_charging_limit.call_count == 1
        data = await coordinator._async_update_data()  # asleep: status only
        assert vehicle.get_status.call_count == 2
        assert vehicle.get_charging_limit.call_count == 1
        assert vehicle.get_remote_control_state.call_count == 1
        assert data[vin]["chargingLimit"]["soc"] == "800"
        assert data[vin]["chargePlan"]["startTime"] == "00:00"
        assert data[vin]["additionalVehicleStatus"]["remoteControlState"]["remote"] == "ok"
        assert data[vin]["chargingStatus"]["status"] == "idle"

        # A command forces the next poll to be full again.
        await coordinator.async_inc_invoke()
        await coordinator._async_update_data()
        assert vehicle.get_charging_limit.call_count == 2

        # So does the Poll Vehicle Data button.
        coordinator.poll_planner._force_full_until = 0
        coordinator.request_full_poll(vin)
        await coordinator._async_update_data()
        assert vehicle.get_charging_limit.call_count == 3
        await coordinator._async_update_data()
        assert vehicle.get_charging_limit.call_count == 3
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()


@pytest.mark.asyncio
async def test_driving_switches_to_driving_interval():
    from datetime import timedelta

    vin = "VIN1"
    vehicle = MockVehicle(vin)
    vehicle.get_status.return_value = {
        "basicVehicleStatus": {"usageMode": "13", "engineStatus": "engine-running", "speed": "50"}
    }
    coordinator = _adaptive_coordinator(vehicle)
    try:
        assert coordinator.update_interval == timedelta(minutes=60)
        await coordinator._async_update_data()
        assert coordinator.update_interval == timedelta(seconds=60)
        vehicle.get_status.return_value = {
            "basicVehicleStatus": {"usageMode": "1", "engineStatus": "engine-off", "speed": "0"}
        }
        await coordinator._async_update_data()
        assert coordinator.update_interval == timedelta(minutes=60)
    finally:
        if coordinator._unsub_reset:
            coordinator._unsub_reset()
