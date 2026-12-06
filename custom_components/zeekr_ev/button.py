"""Button platform for Zeekr EV API Integration."""

from __future__ import annotations

import logging


from datetime import datetime
from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import ZeekrCoordinator
from .entity import ZeekrEntity
from .remote import async_remote_control

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Zeekr button entities."""
    coordinator: ZeekrCoordinator = hass.data[DOMAIN][entry.entry_id]

    has_owner_creds = coordinator.has_owner_credentials()

    entities: list[ButtonEntity] = []
    for vehicle in coordinator.vehicles:
        entities.append(ZeekrForceUpdateButton(coordinator, vehicle.vin))
        entities.append(ZeekrFlashBlinkersButton(coordinator, vehicle.vin))
        entities.append(ZeekrHonkFlashButton(coordinator, vehicle.vin))
        entities.append(ZeekrVentilateWindowsButton(coordinator, vehicle.vin))
        entities.append(ZeekrParkingComfortDisableButton(coordinator, vehicle.vin))
        # Only offer the owner-account journey pull when owner creds are set;
        # otherwise the button would always error on press.
        if has_owner_creds:
            entities.append(ZeekrPullOwnerJourneyButton(coordinator, vehicle.vin))

    async_add_entities(entities)


class ZeekrFlashBlinkersButton(ZeekrEntity, ButtonEntity):
    """Button to Flash Blinkers."""

    _attr_icon = "mdi:car-light-alert"

    def __init__(self, coordinator: ZeekrCoordinator, vin: str) -> None:
        """Initialize the button."""
        super().__init__(coordinator, vin)
        self._attr_name = "Flash Blinkers"
        self._attr_unique_id = f"{vin}_flash_blinkers"

    async def async_press(self) -> None:
        """Handle the button press."""
        vehicle = self.coordinator.get_vehicle_by_vin(self.vin)
        if not vehicle:
            return

        command = "start"
        service_id = "RHL"
        setting = {
            "serviceParameters": [
                {
                    "key": "rhl",
                    "value": "light-flash"
                }
            ]
        }

        await async_remote_control(
            self.hass,
            self.coordinator,
            vehicle,
            command,
            service_id,
            setting,
            action="flash blinkers",
            failure_message="Zeekr did not accept flash blinkers",
        )
        _LOGGER.info("Flash blinkers accepted for vehicle %s", self.vin)


class ZeekrHonkFlashButton(ZeekrEntity, ButtonEntity):
    """Button to Honk Horn and Flash Blinkers."""

    _attr_icon = "mdi:bullhorn"

    def __init__(self, coordinator: ZeekrCoordinator, vin: str) -> None:
        """Initialize the button."""
        super().__init__(coordinator, vin)
        self._attr_name = "Honk Horn and Flash Blinkers"
        self._attr_unique_id = f"{vin}_honk_flash"

    async def async_press(self) -> None:
        """Handle the button press."""
        vehicle = self.coordinator.get_vehicle_by_vin(self.vin)
        if not vehicle:
            return

        command = "start"
        service_id = "RHL"
        setting = {
            "serviceParameters": [
                {
                    "key": "rhl",
                    "value": "horn-light-flash"
                }
            ]
        }

        await async_remote_control(
            self.hass,
            self.coordinator,
            vehicle,
            command,
            service_id,
            setting,
            action="honk horn and flash blinkers",
            failure_message="Zeekr did not accept honk and flash",
        )
        _LOGGER.info("Honk horn and flash blinkers accepted for vehicle %s", self.vin)


class ZeekrVentilateWindowsButton(ZeekrEntity, ButtonEntity):
    """Button to Ventilate Windows."""

    _attr_icon = "mdi:weather-windy"

    def __init__(self, coordinator: ZeekrCoordinator, vin: str) -> None:
        """Initialize the button."""
        super().__init__(coordinator, vin)
        self._attr_name = "Ventilate Windows"
        self._attr_unique_id = f"{vin}_ventilate_windows"

    async def async_press(self) -> None:
        """Handle the button press."""
        vehicle = self.coordinator.get_vehicle_by_vin(self.vin)
        if not vehicle:
            return

        command = "start"
        service_id = "RWS"
        setting = {
            "serviceParameters": [
                {
                    "key": "target",
                    "value": "ventilate"
                }
            ]
        }

        await async_remote_control(
            self.hass,
            self.coordinator,
            vehicle,
            command,
            service_id,
            setting,
            action="ventilate windows",
            failure_message="Zeekr did not accept ventilate windows",
        )
        _LOGGER.info("Window ventilation accepted for vehicle %s", self.vin)

        # Refresh so the window covers pick up the ventilated position
        await self.coordinator.async_request_refresh()


class ZeekrParkingComfortDisableButton(ZeekrEntity, ButtonEntity):
    """Button to Disable Parking Comfort."""

    _attr_icon = "mdi:car-seat-cooler"

    def __init__(self, coordinator: ZeekrCoordinator, vin: str) -> None:
        """Initialize the button."""
        super().__init__(coordinator, vin)
        self._attr_name = "Disable Parking Comfort"
        self._attr_unique_id = f"{vin}_parking_comfort_disable"

    async def async_press(self) -> None:
        """Handle the button press."""
        vehicle = self.coordinator.get_vehicle_by_vin(self.vin)
        if not vehicle:
            return

        command = "stop"
        service_id = "PCM"
        setting = {
            "serviceParameters": [
                {
                    "key": "parking_comfortable",
                    "value": "false"
                }
            ]
        }

        await async_remote_control(
            self.hass,
            self.coordinator,
            vehicle,
            command,
            service_id,
            setting,
            action="disable parking comfort",
            failure_message="Zeekr did not accept disable parking comfort",
        )
        _LOGGER.info("Parking comfort disabled for vehicle %s", self.vin)


class ZeekrForceUpdateButton(ZeekrEntity, ButtonEntity):
    """Button to Poll vehicle data."""

    _attr_icon = "mdi:refresh"

    def __init__(self, coordinator: ZeekrCoordinator, vin: str) -> None:
        """Initialize the button."""
        super().__init__(coordinator, vin)
        self._attr_name = "Poll Vehicle Data"
        self._attr_unique_id = f"{vin}_poll_vehicle_data"

    @property
    def state(self):
        """Return the latest poll time/date as the button state."""
        return self.coordinator.latest_poll_time

    async def async_press(self) -> None:
        """Handle the button press."""
        _LOGGER.info("Poll vehicle data requested for vehicle %s", self.vin)
        self.coordinator.latest_poll_time = datetime.now().isoformat()
        self.coordinator.request_full_poll(self.vin)
        await self.coordinator.async_request_refresh()


class ZeekrPullOwnerJourneyButton(ZeekrEntity, ButtonEntity):
    """Pull the owner-gated journey log on demand (bumps the owner's phone).

    The trip/trail endpoint is owner-gated, so the shared account HA polls with
    is refused. Pressing this logs in once as the owner account to fetch the
    trip history — which signs the owner's phone out of the Zeekr app — and
    feeds it to the journey sensors. See coordinator.async_pull_owner_journey.
    """

    _attr_icon = "mdi:map-marker-path"

    def __init__(self, coordinator: ZeekrCoordinator, vin: str) -> None:
        """Initialize the button."""
        super().__init__(coordinator, vin)
        self._attr_name = "Pull Journey Log (Owner)"
        self._attr_unique_id = f"{vin}_pull_owner_journey"

    async def async_press(self) -> None:
        """Handle the button press."""
        _LOGGER.info("Owner journey pull requested for vehicle %s", self.vin)
        await self.coordinator.async_pull_owner_journey(self.vin)
