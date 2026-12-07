"""Number platform for Zeekr EV API Integration."""

from __future__ import annotations

import asyncio
import logging
from math import isfinite
from time import time

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    RestoreNumber,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, EntityCategory, Platform, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import restore_state
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from . import command_result
from .const import DOMAIN, VTM_MAX_DURATION, VTM_MIN_DURATION
from .coordinator import ZeekrCoordinator
from .entity import (
    ZeekrEntity,
    ZeekrRefrigerationBoxEntity,
    setup_refrigeration_box_discovery,
)
from .remote import async_remote_control

_LOGGER = logging.getLogger(__name__)

# Entity key -> (name, operation_durations key, default minutes)
CONFIG_NUMBERS = {
    "seat_operation_duration": ("Seat Operation Duration", "seat", 15),
    "ac_operation_duration": ("AC Operation Duration", "ac", 15),
    "steering_wheel_heat_duration": ("Steering Wheel Heat Duration", "wheel", 8),
}

# Operation durations are clamped to this range (minutes)
MIN_OPERATION_DURATION = 1
MAX_OPERATION_DURATION = 60


def _get_stored_state(hass: HomeAssistant, entity_id: str):
    """Return the stored state of an entity, on any Home Assistant version."""
    data = restore_state.async_get(hass)
    # Home Assistant 2026.11 replaced last_states with async_get_stored_state
    if hasattr(data, "async_get_stored_state"):
        return data.async_get_stored_state(entity_id)
    return data.last_states.get(entity_id)


def _migrate_legacy_config_numbers(
    hass: HomeAssistant, entry_id: str, vin: str
) -> dict[str, int]:
    """Move the legacy account-wide duration entities onto a vehicle.

    The entity IDs and their history are kept for the given VIN. The restored
    values are returned so every vehicle can be seeded with them.
    """
    registry = er.async_get(hass)
    values: dict[str, int] = {}

    for key, (_name, duration_key, _default_value) in CONFIG_NUMBERS.items():
        new_unique_id = f"{vin}_{key}"
        if registry.async_get_entity_id(Platform.NUMBER, DOMAIN, new_unique_id):
            # Already migrated
            continue

        old_unique_id = f"{entry_id}_{key}"
        if entity_id := registry.async_get_entity_id(
            Platform.NUMBER, DOMAIN, old_unique_id
        ):
            # RestoreNumber always stores native_value in extra_data
            stored_state = _get_stored_state(hass, entity_id)
            native_value = None
            if stored_state and (extra_data := stored_state.extra_data):
                native_value = extra_data.as_dict().get("native_value")

            if native_value is not None:
                try:
                    values[duration_key] = max(
                        MIN_OPERATION_DURATION,
                        min(int(float(native_value)), MAX_OPERATION_DURATION),
                    )
                except (TypeError, ValueError):
                    pass

            _LOGGER.debug(
                "Migrating %s from unique_id %s to %s (seed value %s)",
                entity_id,
                old_unique_id,
                new_unique_id,
                values.get(duration_key),
            )
            registry.async_update_entity(entity_id, new_unique_id=new_unique_id)

    return values


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the number platform."""
    coordinator: ZeekrCoordinator = hass.data[DOMAIN][entry.entry_id]

    entities: list[NumberEntity] = []

    legacy_values: dict[str, int] = {}
    if coordinator.vehicles:
        # The lowest VIN inherits the legacy account-wide entity IDs; every
        # vehicle is seeded with the values they held.
        legacy_values = _migrate_legacy_config_numbers(
            hass,
            entry.entry_id,
            min(vehicle.vin for vehicle in coordinator.vehicles),
        )

    for vehicle in coordinator.vehicles:
        for key, (name, duration_key, default_value) in CONFIG_NUMBERS.items():
            entities.append(
                ZeekrConfigNumber(
                    coordinator,
                    vehicle.vin,
                    key,
                    name,
                    duration_key,
                    legacy_values.get(duration_key, default_value),
                )
            )
        entities.append(ZeekrChargingLimitNumber(coordinator, vehicle.vin))
    setup_refrigeration_box_discovery(
        coordinator,
        entry,
        async_add_entities,
        entities,
        ZeekrRefrigerationBoxDurationNumber,
    )

    async_add_entities(entities)


class ZeekrConfigNumber(ZeekrEntity, RestoreNumber):
    """Zeekr Configuration Number class."""

    _attr_has_entity_name = True
    _attr_device_class = NumberDeviceClass.DURATION
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min_value = MIN_OPERATION_DURATION
    _attr_native_max_value = MAX_OPERATION_DURATION
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_icon = "mdi:timer-outline"

    def __init__(
        self,
        coordinator: ZeekrCoordinator,
        vin: str,
        key: str,
        name: str,
        duration_key: str,
        default_value: int,
    ) -> None:
        """Initialize the number entity."""
        super().__init__(coordinator, vin)
        self._duration_key = duration_key
        self._attr_name = name
        self._attr_unique_id = f"{vin}_{key}"
        durations = coordinator.operation_durations.setdefault(vin, {})
        self._attr_native_value = durations.setdefault(duration_key, default_value)

    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_number_data()
        if last_state and last_state.native_value is not None:
            value = max(
                int(self.native_min_value),
                min(int(last_state.native_value), int(self.native_max_value)),
            )
            self._attr_native_value = value
            self.coordinator.operation_durations[self.vin][self._duration_key] = value

    async def async_set_native_value(self, value: float) -> None:
        """Set new value."""
        self._attr_native_value = int(value)
        self.coordinator.operation_durations[self.vin][self._duration_key] = int(value)
        self.async_write_ha_state()


class ZeekrChargingLimitNumber(ZeekrEntity, RestoreNumber):
    """Zeekr Charging Limit Number class."""

    _attr_has_entity_name = True
    _attr_native_min_value = 50
    _attr_native_max_value = 100
    _attr_native_step = 5
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_icon = "mdi:battery-charging-high"

    def __init__(self, coordinator: ZeekrCoordinator, vin: str) -> None:
        """Initialize the charging limit number."""
        super().__init__(coordinator, vin)
        self._attr_name = "Charging Limit"
        self._attr_unique_id = f"{vin}_charging_limit"
        self._attr_native_value: float | None = None
        # Outcome of the last limit command, as the car reported it (not just
        # whether the cloud queued it). See command_result.py.
        self._last_command: dict | None = None
        self._confirm_task: asyncio.Task | None = None

    @property
    def extra_state_attributes(self) -> dict | None:
        """The last limit command and what the car reported back for it."""
        if not self._last_command:
            return None
        return {f"last_command_{k}": v for k, v in self._last_command.items()}

    @property
    def native_value(self) -> float | None:
        """Return the value reported by the coordinator."""
        try:
            val = (
                self.coordinator.data.get(self.vin, {})
                .get("chargingLimit", {})
                .get("soc")
            )
            if val is not None:
                # API returns value * 10 (e.g. 800 -> 80.0)
                return float(val) / 10.0
        except (ValueError, TypeError, AttributeError):
            pass
        return self._attr_native_value

    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_number_data()
        if last_state and last_state.native_value is not None:
            self._attr_native_value = last_state.native_value

    async def async_set_native_value(self, value: float) -> None:
        """Set new value."""
        vehicle = self.coordinator.get_vehicle_by_vin(self.vin)
        if not vehicle:
            return

        command = "start"
        service_id = "RCS"
        # API expects value * 10 (e.g. 80.2% -> 802)
        # We handle full integers, so 80% -> 800
        soc_value = int(value * 10)

        setting = {
            "serviceParameters": [
                {
                    "key": "soc",
                    "value": str(soc_value)
                },
                {
                    "key": "rcs.setting",
                    "value": "1"
                },
                {
                    "key": "altCurrent",
                    "value": "1"
                }
            ]
        }

        previous_soc = (
            (self.coordinator.data or {}).get(self.vin, {})
            .get("chargingLimit", {})
            .get("soc")
        )
        sent_ts = time()
        await async_remote_control(
            self.hass,
            self.coordinator,
            vehicle,
            command,
            service_id,
            setting,
            action=f"set charging limit to {value:g}%",
            failure_message=f"Zeekr did not accept charging limit {value:g}%",
        )

        # Reflect the new target immediately (native_value prefers the
        # coordinator value, which would otherwise snap back to the old SoC),
        # then confirm it from the car: an immediate poll can still return the
        # previous SoC before the car applies it.
        self.coordinator.data.setdefault(self.vin, {}).setdefault("chargingLimit", {})[
            "soc"
        ] = soc_value
        self._attr_native_value = value
        self._last_command = {
            "value": value,
            "at": dt_util.utcnow().isoformat(),
            "confirmed": None,
            "reported_value": None,
            "reported_at": None,
            "checks": 0,
        }
        self.async_write_ha_state()

        # A newer command supersedes the confirmation of an older one.
        if self._confirm_task is not None and not self._confirm_task.done():
            self._confirm_task.cancel()
        self._confirm_task = self.hass.async_create_task(
            self._async_confirm(vehicle, value, soc_value, sent_ts, previous_soc)
        )

    async def _async_confirm(
        self,
        vehicle,
        value: float,
        soc_value: int,
        sent_ts: float,
        previous_soc: object,
    ) -> None:
        """Re-read getLatestSoc until the car reports the new limit."""
        outcome = self._last_command or {}
        result: dict = {"confirmed": False, "reported_soc": None, "reported_at": None}
        latest: dict | None = None
        for delay in command_result.CHARGE_LIMIT_CONFIRM_DELAYS:
            await asyncio.sleep(delay)
            outcome["checks"] = outcome.get("checks", 0) + 1
            try:
                data = await self.hass.async_add_executor_job(
                    vehicle.get_charging_limit
                )
            except Exception as err:  # noqa: BLE001 - keep trying
                _LOGGER.debug("Charging limit confirm read failed: %s", err)
                continue
            result = command_result.check_charging_limit(
                data, soc_value, sent_ts, previous_soc
            )
            if isinstance(data, dict):
                latest = data
            if result["confirmed"]:
                break

        reported = result["reported_soc"]
        outcome.update(
            confirmed=result["confirmed"],
            reported_value=reported / 10 if isinstance(reported, int) else None,
            reported_at=result["reported_at"],
        )
        self._last_command = outcome

        if result["confirmed"] and latest is not None:
            self.coordinator.data.setdefault(self.vin, {})["chargingLimit"] = latest
            self.async_write_ha_state()
        else:
            _LOGGER.warning(
                "Charging limit %s%% for %s was accepted by the cloud but the car "
                "has not reported it (last reported %s at %s)",
                f"{value:g}",
                self.vin,
                outcome["reported_value"],
                outcome["reported_at"],
            )
            # Let the car's real value win over the optimistic one.
            await self.coordinator.async_request_refresh()

        self.hass.bus.async_fire(
            command_result.EVENT_COMMAND_RESULT,
            {
                "vin": self.vin,
                "entity_id": self.entity_id,
                "command": "charging_limit",
                **outcome,
            },
        )


class ZeekrRefrigerationBoxDurationNumber(
    ZeekrRefrigerationBoxEntity,
    NumberEntity,
):
    """Refrigeration-box run timer."""

    _attr_name = "Refrigeration Box Timer"
    _attr_icon = "mdi:timer-outline"
    _attr_native_min_value = VTM_MIN_DURATION / 60
    _attr_native_max_value = VTM_MAX_DURATION / 60
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.HOURS

    def __init__(self, coordinator: ZeekrCoordinator, vin: str) -> None:
        """Initialise the refrigeration-box timer."""
        super().__init__(coordinator, vin)
        self._attr_unique_id = f"{vin}_refrigeration_box_timer"

    @property
    def native_value(self) -> float | None:
        """Return the API duration in hours."""
        _, setting = self._vtm_state()
        return float(setting["duration"]) / 60 if setting else None

    async def async_set_native_value(self, value: float) -> None:
        """Set the run timer while preserving all other VTM state."""
        if (
            not isfinite(value)
            or not self.native_min_value <= value <= self.native_max_value
        ):
            raise HomeAssistantError(
                f"Timer must be between {self.native_min_value:g} and "
                f"{self.native_max_value:g} hours"
            )
        await self._async_write_vtm(duration=round(value * 60))
