"""Sensor platform for Zeekr EV API Integration."""

from __future__ import annotations

import importlib
import json
import logging
import math
from typing import ClassVar

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfInformation,
    UnitOfLength,
    UnitOfPower,
    UnitOfPressure,
    UnitOfSpeed,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_DRIVE_SIDE, DOMAIN, DRIVE_SIDE_LHD, DRIVE_SIDE_RHD
from .coordinator import ZeekrCoordinator, journey_trips
from .places import compute_places
from .routes import DEFAULT_MAX_ROUTE_POINTS, downsample, to_geojson

_LOGGER = logging.getLogger(__name__)

# Home Assistant refuses to store state attributes larger than 16384 bytes
# ("Attributes will not be stored" + a DB-performance warning). A full
# journey-log page (up to 50 trips) can exceed that, so the Journey Log sensor
# includes only the most-recent trips that fit within this safe budget (headroom
# left for the wrapper keys + HA's own serialization overhead).
_JOURNEY_LOG_ATTR_BUDGET = 14000


def _latest_journey_trip(data: dict) -> dict:
    """Return the most recent journey-log trip, chosen by startTime.

    The API has been observed to return trips newest-first, but the ordering
    is not guaranteed — so we pick the trip with the highest startTime
    explicitly rather than trusting index 0.
    """
    trips = journey_trips(data.get("journeyLog"))
    if not trips:
        return {}
    return max(trips, key=lambda t: t.get("startTime") or 0)


def _journey_last_duration(data: dict) -> int | None:
    """Duration of the most recent trip, in whole minutes."""
    trip = _latest_journey_trip(data)
    start, end = trip.get("startTime"), trip.get("endTime")
    if start and end:
        return round((end - start) / 60000)
    return None


def _as_number(value) -> int | float | None:
    """Convert an API value to a number, treating blanks as missing.

    The API sends most numbers as strings and uses an empty string for fields
    the vehicle does not report. Home Assistant rejects a non-numeric state on
    a numeric sensor, so a blank has to become None instead of being passed
    through. Whole numbers come back as int so that "663" reads as 663 days
    rather than 663.0.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return int(number) if number.is_integer() else number


# Fluid-level status codes. The app ships no table for them, and the fields do
# not share one encoding: a car with every fluid topped up reports brake fluid
# and coolant as 3 but washer fluid as 1 (confirmed on a 7X with a full washer
# reservoir). Each field's normal code reads "normal"; any other value shows as
# "code_<n>" until a real low-fluid reading shows what it means.
_FLUID_NORMAL_BRAKE_COOLANT = "3"
_FLUID_NORMAL_WASHER = "1"


def _fluid_level(value, normal_code: str) -> str | None:
    """Turn a fluid-level status code into a state, or None when blank."""
    if value is None or isinstance(value, bool):
        return None
    code = str(value).strip()
    if code == "":
        return None
    if code == normal_code:
        return "normal"
    return f"code_{code}"


def _state_of_health(value) -> int | float | None:
    """A state-of-health percentage, or None when the car does not report one.

    Cars that do not measure it send "0", which is not a real reading.
    """
    number = _as_number(value)
    if number is None or not 0 < number <= 100:
        return None
    return number


def get_tire_position_label(api_position: str, drive_side: str) -> str:
    """
    Map API tire position to display label based on vehicle drive side.

    For RHD vehicles, only the rear tires are swapped (DriverRear <-> PassengerRear).
    Front tires remain as-is because the driver is on the right side.

    Args:
        api_position: The position from the API (Driver, Passenger, DriverRear, PassengerRear)
        drive_side: The vehicle drive side (lhd or rhd)

    Returns:
        The display label for the tire position
    """
    if drive_side == DRIVE_SIDE_RHD:
        # For RHD vehicles, only swap rear tires
        rhd_mapping = {
            "DriverRear": "PassengerRear",
            "PassengerRear": "DriverRear",
        }
        return rhd_mapping.get(api_position, api_position)
    # For LHD (default), use the API position as-is
    return api_position


# Import the encryption function dynamically (try pip first, then local)
zeekr_app_sig_module = None
try:
    zeekr_app_sig_module = importlib.import_module("zeekr_ev_api.zeekr_app_sig")
except ImportError:
    try:
        zeekr_app_sig_module = importlib.import_module(
            "custom_components.zeekr_ev_api.zeekr_app_sig"
        )
    except ImportError:
        _LOGGER.error("Could not import zeekr_app_sig. X-VIN generation will be unavailable.")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the sensor platform."""
    if zeekr_app_sig_module is None:
        raise ConfigEntryNotReady("Missing required dependency: zeekr_app_sig")

    coordinator: ZeekrCoordinator = hass.data[DOMAIN][entry.entry_id]

    entities: list[SensorEntity] = []

    # Add API Status sensor with token attributes (one per integration, not per vehicle)
    entities.append(ZeekrAPIStatusSensor(coordinator, entry.entry_id))

    # Add API stats sensors (global, not per vehicle)
    entities.append(
        ZeekrAPIStatSensor(
            coordinator,
            entry.entry_id,
            "api_requests_today",
            "API Requests Today",
            lambda stats: stats.api_requests_today,
        )
    )
    entities.append(
        ZeekrAPIStatSensor(
            coordinator,
            entry.entry_id,
            "api_invokes_today",
            "API Invokes Today",
            lambda stats: stats.api_invokes_today,
        )
    )
    entities.append(
        ZeekrAPIStatSensor(
            coordinator,
            entry.entry_id,
            "api_requests_total",
            "API Requests Total",
            lambda stats: stats.api_requests_total,
        )
    )
    entities.append(
        ZeekrAPIStatSensor(
            coordinator,
            entry.entry_id,
            "api_invokes_total",
            "API Invokes Total",
            lambda stats: stats.api_invokes_total,
        )
    )

    # coordinator.data might be None or empty on first setup
    if not coordinator.data:
        async_add_entities(entities)
        return

    for vin, data in coordinator.data.items():
        # Battery Level
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "battery_level",
                "Battery Level",
                lambda d: d.get("additionalVehicleStatus", {})
                .get("electricVehicleStatus", {})
                .get("chargeLevel"),
                PERCENTAGE,
                SensorDeviceClass.BATTERY,
            )
        )
        # Range (Battery Only)
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "range",
                "Range",
                lambda d: d.get("additionalVehicleStatus", {})
                .get("electricVehicleStatus", {})
                .get("distanceToEmptyOnBatteryOnly"),
                UnitOfLength.KILOMETERS,
                SensorDeviceClass.DISTANCE,
            )
        )
        # Odometer
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "odometer",
                "Odometer",
                lambda d: d.get("additionalVehicleStatus", {})
                .get("maintenanceStatus", {})
                .get("odometer"),
                UnitOfLength.KILOMETERS,
                SensorDeviceClass.DISTANCE,
                SensorStateClass.TOTAL_INCREASING,
            )
        )
        # Interior Temperature
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "interior_temp",
                "Interior Temperature",
                lambda d: d.get("additionalVehicleStatus", {})
                .get("climateStatus", {})
                .get("interiorTemp"),
                UnitOfTemperature.CELSIUS,
                SensorDeviceClass.TEMPERATURE,
            )
        )

        # Trip 2 Sensors
        # Trip 2 Distance
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "trip_2_distance",
                "Trip 2 Distance",
                lambda d: (
                    float(d.get("additionalVehicleStatus", {})
                          .get("runningStatus", {})
                          .get("tripMeter2"))
                    if d.get("additionalVehicleStatus", {})
                    .get("runningStatus", {})
                    .get("tripMeter2") is not None
                    else None
                ),
                UnitOfLength.KILOMETERS,
                SensorDeviceClass.DISTANCE,
                SensorStateClass.TOTAL_INCREASING,
            )
        )
        # Trip 2 Average Speed
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "trip_2_avg_speed",
                "Trip 2 Average Speed",
                lambda d: d.get("additionalVehicleStatus", {})
                .get("runningStatus", {})
                .get("avgSpeed"),
                UnitOfSpeed.KILOMETERS_PER_HOUR,
                SensorDeviceClass.SPEED,
            )
        )
        # Trip 2 Average Consumption
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "trip_2_avg_consumption",
                "Trip 2 Average Consumption",
                lambda d: d.get("additionalVehicleStatus", {})
                .get("electricVehicleStatus", {})
                .get("averPowerConsumption"),
                "kWh/100km",
                None,
            )
        )

        # 12 V auxiliary battery voltage. The car reports it under
        # maintenanceStatus.mainBatteryStatus; a low reading is the usual cause
        # of a car that will not wake.
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "aux_battery_voltage",
                "12V Battery Voltage",
                lambda d: _as_number(
                    d.get("additionalVehicleStatus", {})
                    .get("maintenanceStatus", {})
                    .get("mainBatteryStatus", {})
                    .get("voltage")
                ),
                UnitOfElectricPotential.VOLT,
                SensorDeviceClass.VOLTAGE,
            )
        )
        # 12 V battery state of health, in percent. Kept as a measurement so
        # Home Assistant records long-term statistics for trending. Cars that
        # do not measure it report "0", which shows as unknown.
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "aux_battery_health",
                "12V Battery Health",
                lambda d: _state_of_health(
                    d.get("additionalVehicleStatus", {})
                    .get("maintenanceStatus", {})
                    .get("mainBatteryStatus", {})
                    .get("stateOfHealth")
                ),
                PERCENTAGE,
                None,
            )
        )

        # Fluid levels. Text states, so no state class.
        for key, name, section, field, icon, normal in (
            ("washer_fluid_level", "Washer Fluid Level", "maintenanceStatus",
             "washerFluidLevelStatus", "mdi:wiper-wash", _FLUID_NORMAL_WASHER),
            ("brake_fluid_level", "Brake Fluid Level", "maintenanceStatus",
             "brakeFluidLevelStatus", "mdi:car-brake-fluid-level",
             _FLUID_NORMAL_BRAKE_COOLANT),
            ("coolant_level", "Coolant Level", "runningStatus",
             "engineCoolantLevelStatus", "mdi:car-coolant-level",
             _FLUID_NORMAL_BRAKE_COOLANT),
        ):
            fluid = ZeekrSensor(
                coordinator,
                vin,
                key,
                name,
                lambda d, s=section, f=field, n=normal: _fluid_level(
                    d.get("additionalVehicleStatus", {}).get(s, {}).get(f), n
                ),
                None,
                None,
                None,
            )
            fluid._attr_entity_category = EntityCategory.DIAGNOSTIC
            fluid._attr_icon = icon
            entities.append(fluid)

        # Trip 1 distance. The status already carries it next to tripMeter2.
        # On a car whose first trip meter was never reset it follows the
        # odometer at 0.1 km resolution.
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "trip_1_distance",
                "Trip 1 Distance",
                lambda d: _as_number(
                    d.get("additionalVehicleStatus", {})
                    .get("runningStatus", {})
                    .get("tripMeter1")
                ),
                UnitOfLength.KILOMETERS,
                SensorDeviceClass.DISTANCE,
                SensorStateClass.TOTAL_INCREASING,
            )
        )

        # Service countdown, as shown on the car's maintenance screen.
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "distance_to_service",
                "Distance to Service",
                lambda d: _as_number(
                    d.get("additionalVehicleStatus", {})
                    .get("maintenanceStatus", {})
                    .get("distanceToService")
                ),
                UnitOfLength.KILOMETERS,
                SensorDeviceClass.DISTANCE,
            )
        )
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "days_to_service",
                "Days to Service",
                lambda d: _as_number(
                    d.get("additionalVehicleStatus", {})
                    .get("maintenanceStatus", {})
                    .get("daysToService")
                ),
                UnitOfTime.DAYS,
                SensorDeviceClass.DURATION,
            )
        )

        # Speed and altitude as of the last poll. Named "Vehicle Speed" to keep
        # it apart from the existing "Charge Speed" sensor.
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "vehicle_speed",
                "Vehicle Speed",
                lambda d: _as_number(d.get("basicVehicleStatus", {}).get("speed")),
                UnitOfSpeed.KILOMETERS_PER_HOUR,
                SensorDeviceClass.SPEED,
            )
        )
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "altitude",
                "Altitude",
                lambda d: _as_number(
                    (d.get("basicVehicleStatus", {}).get("position") or {}).get(
                        "altitude"
                    )
                ),
                UnitOfLength.METERS,
                SensorDeviceClass.DISTANCE,
            )
        )

        # Tire Pressures
        drive_side = entry.data.get(CONF_DRIVE_SIDE, DRIVE_SIDE_LHD)
        for tire in ["Driver", "Passenger", "DriverRear", "PassengerRear"]:
            display_label = get_tire_position_label(tire, drive_side)
            entities.append(
                ZeekrSensor(
                    coordinator,
                    vin,
                    f"tire_pressure_{tire.lower()}",
                    f"Tire Pressure {display_label}",
                    lambda d, t=tire: _as_number(
                        d.get("additionalVehicleStatus", {})
                        .get("maintenanceStatus", {})
                        .get(f"tyreStatus{t}")
                    ),
                    UnitOfPressure.KPA,
                    SensorDeviceClass.PRESSURE,
                )
            )
            entities.append(
                ZeekrSensor(
                    coordinator,
                    vin,
                    f"tire_temperature_{tire.lower()}",
                    f"Tire Temperature {display_label}",
                    lambda d, t=tire: _as_number(
                        d.get("additionalVehicleStatus", {})
                        .get("maintenanceStatus", {})
                        .get(f"tyreTemp{t}")
                    ),
                    UnitOfTemperature.CELSIUS,
                    SensorDeviceClass.TEMPERATURE,
                )
            )

        # BMS diagnostic sensors (raw API values from Zeekr Connected API)
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "distance_to_empty_on_battery_20_soc",
                "distanceToEmptyOnBattery20Soc",
                lambda d: d.get("additionalVehicleStatus", {})
                .get("electricVehicleStatus", {})
                .get("distanceToEmptyOnBattery20Soc"),
                UnitOfLength.KILOMETERS,
                SensorDeviceClass.DISTANCE,
            )
        )
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "distance_to_empty_on_battery_100_soc",
                "distanceToEmptyOnBattery100Soc",
                lambda d: d.get("additionalVehicleStatus", {})
                .get("electricVehicleStatus", {})
                .get("distanceToEmptyOnBattery100Soc"),
                UnitOfLength.KILOMETERS,
                SensorDeviceClass.DISTANCE,
            )
        )
        # Charging Status Sensors (only when charging)
        if data.get("chargingStatus"):
            # Charge Voltage
            entities.append(
                ZeekrSensor(
                    coordinator,
                    vin,
                    "charge_voltage",
                    "Charge Voltage",
                    lambda d: d.get("chargingStatus", {}).get("chargeVoltage"),
                    UnitOfElectricPotential.VOLT,
                    SensorDeviceClass.VOLTAGE,
                )
            )
            # Charge Current
            entities.append(
                ZeekrSensor(
                    coordinator,
                    vin,
                    "charge_current",
                    "Charge Current",
                    lambda d: d.get("chargingStatus", {}).get("chargeCurrent"),
                    UnitOfElectricCurrent.AMPERE,
                    SensorDeviceClass.CURRENT,
                )
            )
            # Charge Power
            entities.append(
                ZeekrSensor(
                    coordinator,
                    vin,
                    "charge_power",
                    "Charge Power",
                    lambda d: d.get("chargingStatus", {}).get("chargePower"),
                    UnitOfPower.KILO_WATT,
                    SensorDeviceClass.POWER,
                )
            )
            # Charge Speed
            entities.append(
                ZeekrSensor(
                    coordinator,
                    vin,
                    "charge_speed",
                    "Charge Speed",
                    lambda d: d.get("chargingStatus", {}).get("chargeSpeed"),
                    "km/h",
                    None,
                )
            )

        # Formatted Charging Time Remaining Sensor
        entities.append(ZeekrChargingTimeFormattedSensor(coordinator, vin))

        # Status sensors
        entities.append(ZeekrVehicleStatusSensor(coordinator, vin))
        entities.append(ZeekrEngineStatusSensor(coordinator, vin))
        entities.append(ZeekrGearSensor(coordinator, vin))

        # Journey Log sensors
        # Each "last" sensor reads the most recent trip via _latest_journey_trip
        # (max startTime), so they stay correct regardless of API ordering.
        # Journey Log Last Distance
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "journey_log_last_distance",
                "Journey Log Last Distance",
                lambda d: _latest_journey_trip(d).get("traveledDistance"),
                UnitOfLength.KILOMETERS,
                SensorDeviceClass.DISTANCE,
                SensorStateClass.MEASUREMENT,
            )
        )
        # Journey Log Last Avg Speed
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "journey_log_last_avg_speed",
                "Journey Log Last Avg Speed",
                lambda d: _latest_journey_trip(d).get("avgSpeed"),
                UnitOfSpeed.KILOMETERS_PER_HOUR,
                SensorDeviceClass.SPEED,
                SensorStateClass.MEASUREMENT,
            )
        )
        # Journey Log Last Consumption (a rate in kWh/100km — no HA device_class
        # exists for consumption-per-distance, so leave it unset).
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "journey_log_last_consumption",
                "Journey Log Last Consumption",
                lambda d: _latest_journey_trip(d).get("electricConsumption"),
                "kWh/100km",
                None,
                SensorStateClass.MEASUREMENT,
            )
        )
        # Journey Log Last Regeneration (absolute Wh recovered on the last trip —
        # e.g. 560 Wh on a 4 km trip; read as a rate it would be an implausibly
        # small ~5 Wh/100km, so this is energy, not a per-distance figure). It is
        # a per-trip snapshot, not a cumulative meter, so HA rejects the `energy`
        # device_class with state_class `measurement`. Leave the device_class
        # unset (like Last Consumption above) and keep MEASUREMENT for per-trip
        # statistics.
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "journey_log_last_regeneration",
                "Journey Log Last Regeneration",
                lambda d: _latest_journey_trip(d).get("electricRegeneration"),
                "Wh",
                None,
                SensorStateClass.MEASUREMENT,
            )
        )
        # Journey Log Last Duration
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "journey_log_last_duration",
                "Journey Log Last Duration",
                _journey_last_duration,
                UnitOfTime.MINUTES,
                SensorDeviceClass.DURATION,
                SensorStateClass.MEASUREMENT,
            )
        )
        # Journey Log Total Trips (from API total)
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "journey_log_total_trips",
                "Journey Log Total Trips",
                lambda d: d.get("journeyLog", {}).get("total"),
                None,
                None,
                SensorStateClass.TOTAL,
            )
        )
        # Journey Log sensor with trip history as attributes
        entities.append(ZeekrJourneyLogSensor(coordinator, vin))
        entities.append(ZeekrPlacesSensor(coordinator, vin))
        entities.append(ZeekrLastRouteSensor(coordinator, vin))
        entities.append(ZeekrRoutesCachedSensor(coordinator, vin))

        # Car eSIM data plan (fetched every few hours; see extras.py)
        for key, name, field in (
            ("data_plan_remaining", "Data Plan Remaining", "remain"),
            ("data_plan_used", "Data Plan Used", "usage"),
            ("data_plan_total", "Data Plan Total", "total"),
        ):
            entities.append(
                ZeekrSensor(
                    coordinator,
                    vin,
                    key,
                    name,
                    lambda d, f=field: (d.get("dataUsage") or {}).get(f),
                    UnitOfInformation.GIGABYTES,
                    SensorDeviceClass.DATA_SIZE,
                    SensorStateClass.MEASUREMENT,
                )
            )
        entities.append(ZeekrShareExpirySensor(coordinator, vin))
        entities.append(ZeekrParkedDrainSensor(coordinator, vin))
        # Message inbox (inbox.py, every few minutes)
        entities.append(
            ZeekrSensor(
                coordinator, vin, "vehicle_notices_unread", "Vehicle Notices Unread",
                lambda d: (d.get("messageInbox") or {}).get("vehicleUnread"),
                None, None, SensorStateClass.MEASUREMENT,
            )
        )
        entities.append(
            ZeekrSensor(
                coordinator, vin, "app_notices_unread", "App Notices Unread",
                lambda d: (d.get("messageInbox") or {}).get("zeekrUnread"),
                None, None, SensorStateClass.MEASUREMENT,
            )
        )
        entities.append(ZeekrLastMessageSensor(coordinator, vin))
        # Cabin air quality level reported by the car (0 = good).
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "interior_pm25_level",
                "Interior PM2.5 Level",
                lambda d: _as_number(
                    (d.get("additionalVehicleStatus") or {})
                    .get("pollutionStatus", {})
                    .get("interiorPM25Level")
                ),
                None,
                None,
            )
        )

        # Power mode code (extras.py, every poll). Code meanings unconfirmed:
        # 0 seen with the car parked and locked.
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "power_mode",
                "Power Mode",
                lambda d: (d.get("powerMode") or {}).get("code"),
                None,
                None,
                None,
            )
        )
        # Seat heating levels 0-3 (extras.py, every poll)
        for seat, label in (
            ("driver", "Driver"),
            ("passenger", "Passenger"),
            ("rear_left", "Rear Left"),
            ("rear_right", "Rear Right"),
        ):
            entities.append(
                ZeekrSensor(
                    coordinator,
                    vin,
                    f"seat_heat_level_{seat}",
                    f"{label} Seat Heating Level",
                    lambda d, s=seat: (
                        (d.get("cabinClimate") or {}).get("seatHeatLevel") or {}
                    ).get(s),
                    None,
                    None,
                    SensorStateClass.MEASUREMENT,
                )
            )
        # V2L: cut-off SoC (extras.py, slow) and live output from the status
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "v2l_discharge_limit",
                "V2L Discharge Limit",
                lambda d: (d.get("dischargeLimit") or {}).get("soc"),
                PERCENTAGE,
                SensorDeviceClass.BATTERY,
                None,
            )
        )
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "v2l_output_voltage",
                "V2L Output Voltage",
                lambda d: _as_number(_ev_status(d).get("disChargeUAct")),
                UnitOfElectricPotential.VOLT,
                SensorDeviceClass.VOLTAGE,
            )
        )
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "v2l_output_current",
                "V2L Output Current",
                lambda d: _as_number(_ev_status(d).get("disChargeIAct")),
                UnitOfElectricCurrent.AMPERE,
                SensorDeviceClass.CURRENT,
            )
        )
        entities.append(
            ZeekrSensor(
                coordinator,
                vin,
                "v2l_output_power",
                "V2L Output Power",
                _v2l_power_kw,
                UnitOfPower.KILO_WATT,
                SensorDeviceClass.POWER,
            )
        )

    async_add_entities(entities)


def _ev_status(data: dict) -> dict:
    return (data.get("additionalVehicleStatus") or {}).get(
        "electricVehicleStatus"
    ) or {}


def _v2l_power_kw(data: dict) -> float | None:
    """V2L output power = discharge volts x amps, in kW."""
    ev = _ev_status(data)
    volts = _as_number(ev.get("disChargeUAct"))
    amps = _as_number(ev.get("disChargeIAct"))
    if volts is None or amps is None:
        return None
    return round(volts * amps / 1000, 2)


class ZeekrSensor(CoordinatorEntity, SensorEntity):
    """Zeekr Sensor class."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: ZeekrCoordinator,
        vin: str,
        key: str,
        name: str,
        value_fn,
        unit: str | None = None,
        device_class: SensorDeviceClass | None = None,
        state_class: SensorStateClass | None = SensorStateClass.MEASUREMENT,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.vin = vin
        self.key = key
        self._attr_name = name
        self._attr_unique_id = f"{vin}_{key}"
        self._value_fn = value_fn
        self._attr_native_unit_of_measurement = unit
        self._attr_device_class = device_class
        self._attr_state_class = state_class

    @property
    def native_value(self):
        """Return the state of the sensor."""
        data = self.coordinator.data.get(self.vin, {})
        if not data:
            return None
        return self._value_fn(data)

    @property
    def device_info(self):
        """Return device info."""
        return {
            "identifiers": {(DOMAIN, self.vin)},
            "name": f"Zeekr {self.vin}",
            "manufacturer": "Zeekr",
        }


class ZeekrAPIStatusSensor(CoordinatorEntity, SensorEntity):
    """Zeekr API Status sensor with token attributes."""

    def __init__(
        self,
        coordinator: ZeekrCoordinator,
        entry_id: str,
    ) -> None:
        """Initialize the API status sensor."""
        super().__init__(coordinator)
        self._entry_id = entry_id
        self._attr_name = "Zeekr API Status"
        self._attr_unique_id = f"{entry_id}_api_status"
        self._attr_icon = "mdi:api"

    @property
    def device_info(self):
        """Return device info to associate with main Zeekr API device."""
        return {
            "identifiers": {(DOMAIN, self._entry_id)},
            "name": "Zeekr API",
            "manufacturer": "Zeekr",
            "model": "API Integration",
            "sw_version": self.coordinator.api_version,
        }

    @property
    def native_value(self):
        """Return the state of the sensor."""
        if self.coordinator.client and self.coordinator.client.logged_in:
            return "Connected"
        return "Disconnected"

    @property
    def extra_state_attributes(self):
        """Return non-sensitive API status attributes (tokens redacted)."""
        attrs = {}
        client = self.coordinator.client
        if client:
            attrs["logged_in"] = client.logged_in
            attrs["username"] = getattr(client, "username", None)
            attrs["region_code"] = getattr(client, "region_code", None)
            attrs["app_server_host"] = getattr(client, "app_server_host", None)
            attrs["usercenter_host"] = getattr(client, "usercenter_host", None)
            # Include vehicle count
            attrs["vehicle_count"] = (
                len(self.coordinator.vehicles) if self.coordinator.vehicles else 0
            )
            # Include X-VIN (encrypted VIN) for each vehicle
            if self.coordinator.vehicles and zeekr_app_sig_module:
                try:
                    x_vins = {}
                    for vehicle in self.coordinator.vehicles:
                        vin = vehicle.vin
                        encrypted_vin = zeekr_app_sig_module.aes_encrypt(
                            vin, client.vin_key, client.vin_iv
                        )
                        x_vins[vin] = encrypted_vin
                    attrs["x_vins"] = x_vins
                except (AttributeError, TypeError, ValueError) as e:
                    # Missing key/IV (None), wrong key length or bad input.
                    _LOGGER.error("Failed to generate X-VIN: %s", e)
        return attrs


# Dedicated sensor for API stats
class ZeekrAPIStatSensor(CoordinatorEntity, SensorEntity):
    def __init__(
        self,
        coordinator: ZeekrCoordinator,
        entry_id: str,
        key: str,
        name: str,
        value_fn,
    ) -> None:
        super().__init__(coordinator)
        self._entry_id = entry_id
        self._key = key
        self._attr_name = name
        self._attr_unique_id = f"{entry_id}_{key}"
        self._value_fn = value_fn
        self._attr_icon = "mdi:counter"

    @property
    def native_value(self):
        stats = getattr(self.coordinator, "request_stats", None)
        if stats:
            return self._value_fn(stats)
        return None

    @property
    def device_info(self):
        """Return device info."""
        return {
            "identifiers": {(DOMAIN, self._entry_id)},
            "name": "Zeekr API",
            "manufacturer": "Zeekr",
            "model": "API Integration",
            "sw_version": self.coordinator.api_version,
        }


class ZeekrChargingTimeFormattedSensor(CoordinatorEntity, SensorEntity):
    """Sensor for formatted display of charging time remaining (e.g., 2h 53m)."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: ZeekrCoordinator, vin: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.vin = vin
        self._attr_name = "Charging Time Remaining"
        self._attr_unique_id = f"{vin}_charging_time_formatted"
        self._attr_icon = "mdi:timer-sand"

    @property
    def native_value(self) -> str | None:
        """Return the formatted time remaining."""
        data = self.coordinator.data.get(self.vin, {})
        if not data:
            return None

        raw_minutes = (
            data.get("additionalVehicleStatus", {})
            .get("electricVehicleStatus", {})
            .get("timeToFullyCharged")
        )

        if raw_minutes is None:
            return None

        try:
            minutes = int(raw_minutes)
            # 2047 is the typical "not charging" value from the API
            if minutes >= 2047 or minutes <= 0:
                return "Not charging"

            hours, mins = divmod(minutes, 60)
            if hours > 0:
                return f"{hours}h {mins}m"
            return f"{mins}m"
        except (ValueError, TypeError):
            return "Unknown"

    @property
    def device_info(self):
        """Return device info."""
        return {
            "identifiers": {(DOMAIN, self.vin)},
            "name": f"Zeekr {self.vin}",
            "manufacturer": "Zeekr",
        }


class ZeekrVehicleStatusSensor(CoordinatorEntity, SensorEntity):
    """Sensor for vehicle usage mode / status."""

    _attr_has_entity_name = True

    _STATUS_MAP: ClassVar[dict[str, str]] = {
        "0": "Deep Sleep",
        "1": "Parked",
        "2": "Unlocked",
        "3": "System Active",
        "4": "Ready to Go",
        "13": "Active",
    }

    def __init__(self, coordinator: ZeekrCoordinator, vin: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.vin = vin
        self._attr_name = "Vehicle Status"
        self._attr_unique_id = f"{vin}_vehicle_status"
        self._attr_icon = "mdi:car-connected"

    @property
    def native_value(self):
        """Return mapped vehicle status."""
        raw = (
            self.coordinator.data.get(self.vin, {})
            .get("basicVehicleStatus", {})
            .get("usageMode")
        )
        if raw is None:
            return None
        return self._STATUS_MAP.get(str(raw).strip(), str(raw))

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, self.vin)},
            "name": f"Zeekr {self.vin}",
            "manufacturer": "Zeekr",
        }


class ZeekrEngineStatusSensor(CoordinatorEntity, SensorEntity):
    """Sensor for engine / drive status."""

    _attr_has_entity_name = True

    _STATUS_MAP: ClassVar[dict[str, str]] = {
        "engine-off": "Parked",
        "engine-running": "Driving",
        "ready": "Ready",
        "charging": "Charging",
    }

    def __init__(self, coordinator: ZeekrCoordinator, vin: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.vin = vin
        self._attr_name = "Engine Status"
        self._attr_unique_id = f"{vin}_engine_status"
        self._attr_icon = "mdi:car"

    @property
    def native_value(self):
        """Return mapped engine status."""
        raw = (
            self.coordinator.data.get(self.vin, {})
            .get("basicVehicleStatus", {})
            .get("engineStatus")
        )
        if raw is None:
            return None
        return self._STATUS_MAP.get(str(raw).strip().lower(), str(raw))

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, self.vin)},
            "name": f"Zeekr {self.vin}",
            "manufacturer": "Zeekr",
        }


class ZeekrGearSensor(CoordinatorEntity, SensorEntity):
    """Sensor for the selected gear."""

    _attr_has_entity_name = True

    # drivingBehaviourStatus.gearAutoStatus. All four codes were observed on a
    # 7X by selecting each gear and polling. The sibling field
    # transimissionGearPostion stays blank in every gear.
    _GEAR_MAP: ClassVar[dict[str, str]] = {
        "0": "Park",
        "1": "Reverse",
        "2": "Neutral",
        "3": "Drive",
    }

    def __init__(self, coordinator: ZeekrCoordinator, vin: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.vin = vin
        self._attr_name = "Gear"
        self._attr_unique_id = f"{vin}_gear"
        self._attr_icon = "mdi:car-shift-pattern"

    @property
    def native_value(self):
        """Return the selected gear, or the raw code if it is not a known one."""
        raw = (
            self.coordinator.data.get(self.vin, {})
            .get("additionalVehicleStatus", {})
            .get("drivingBehaviourStatus", {})
            .get("gearAutoStatus")
        )
        if raw is None or str(raw).strip() == "":
            return None
        code = str(raw).strip()
        return self._GEAR_MAP.get(code, code)

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, self.vin)},
            "name": f"Zeekr {self.vin}",
            "manufacturer": "Zeekr",
        }


class ZeekrJourneyLogSensor(CoordinatorEntity, SensorEntity):
    """Zeekr Journey Log sensor with trip history as attributes."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: ZeekrCoordinator, vin: str):
        super().__init__(coordinator)
        self.vin = vin
        # has_entity_name: the device name prefixes this automatically, matching
        # every other sensor in the integration ("<device> Journey Log").
        self._attr_name = "Journey Log"
        self._attr_unique_id = f"{vin}_journey_log"
        self._attr_icon = "mdi:map-marker-path"

    @property
    def native_value(self):
        """Return number of loaded trips."""
        data = self.coordinator.data.get(self.vin, {})
        # journey_trips() tolerates both the documented ``list`` shape and the
        # ``data`` nesting seen live, and returns [] for an explicit null or a
        # missing key, so len() is always safe.
        trips = journey_trips(data.get("journeyLog"))
        return len(trips)

    @property
    def extra_state_attributes(self):
        """Return recent trips as attributes.

        HA caps stored state attributes at 16384 bytes; a full 50-trip page can
        exceed that ("Attributes will not be stored" + DB-performance warning).
        So we include the most-recent trips that fit within
        ``_JOURNEY_LOG_ATTR_BUDGET`` and expose ``displayed_trips`` vs.
        ``total_trips`` so the cap is transparent. The dedicated ``last_*``
        sensors carry the latest trip for long-term statistics regardless.
        """
        data = self.coordinator.data.get(self.vin, {})
        journey_log = data.get("journeyLog", {})
        trips_raw = journey_trips(journey_log)

        if not trips_raw:
            return {}

        # Newest trip first, regardless of API ordering.
        trips_raw = sorted(
            trips_raw, key=lambda t: t.get("startTime") or 0, reverse=True
        )

        trips = []
        used = 0
        for trip in trips_raw:
            track_points = trip.get("trackPoints", [])
            start_point = track_points[0] if track_points else {}
            end_point = track_points[-1] if track_points else {}

            # Calculate duration in minutes
            start_ts = trip.get("startTime", 0)
            end_ts = trip.get("endTime", 0)
            duration_min = round((end_ts - start_ts) / 60000) if end_ts and start_ts else None

            entry = {
                # trip_id + report_time are the handle for the
                # zeekr_ev.get_trip_trackpoints service (full GPS route on
                # demand); the top-level "vin" key already identifies the car,
                # so it isn't repeated per trip.
                "trip_id": trip.get("tripId"),
                "report_time": trip.get("reportTime"),
                "start_time": start_ts,
                "end_time": end_ts,
                "duration_min": duration_min,
                "distance_km": trip.get("traveledDistance"),
                "avg_speed_kmh": trip.get("avgSpeed"),
                # electricConsumption is a rate (kWh/100km), not absolute kWh —
                # e.g. 21 on a 4 km trip. Key renamed to reflect the real unit.
                "consumption_kwh_per_100km": trip.get("electricConsumption"),
                "regeneration_wh": trip.get("electricRegeneration"),
                "start_lat": start_point.get("latitude"),
                "start_lon": start_point.get("longitude"),
                "end_lat": end_point.get("latitude"),
                "end_lon": end_point.get("longitude"),
                "start_odometer": trip.get("startOdometer"),
                "end_odometer": trip.get("endOdometer"),
            }

            # Stop before the blob would exceed HA's attribute cap, but always
            # keep at least the most-recent trip.
            used += len(json.dumps(entry, default=str))
            if trips and used > _JOURNEY_LOG_ATTR_BUDGET:
                break
            trips.append(entry)

        attributes = {
            "vin": self.vin,
            "trips": trips,
            "displayed_trips": len(trips),
            "total_trips": journey_log.get("total", 0),
        }
        # Present only when the data came from a manual owner-account pull, so
        # the dashboard can show how fresh the (otherwise owner-gated) trips are.
        owner_pulled_at = data.get("journeyLogOwnerPulledAt")
        if owner_pulled_at:
            attributes["owner_pulled_at"] = owner_pulled_at
        return attributes

    @property
    def device_info(self):
        """Return device info."""
        return {
            "identifiers": {(DOMAIN, self.vin)},
            "name": f"Zeekr {self.vin}",
            "manufacturer": "Zeekr",
        }


class ZeekrPlacesSensor(CoordinatorEntity, SensorEntity):
    """Places the car parks and how long it spends at each.

    Derived from the journey log (trip end-points + times) via
    places.compute_places — no GPS trackpoints needed. State is the number of
    distinct places; the ``places`` attribute lists them (most dwell first),
    trimmed to HA's attribute budget with ``shown_places`` vs ``total_places``.
    Empty until an owner journey pull has populated the trip history.
    """

    _attr_has_entity_name = True

    def __init__(self, coordinator: ZeekrCoordinator, vin: str) -> None:
        super().__init__(coordinator)
        self.vin = vin
        self._attr_name = "Places"
        self._attr_unique_id = f"{vin}_places"
        self._attr_icon = "mdi:map-marker-radius"

    def _places(self) -> list[dict]:
        data = self.coordinator.data.get(self.vin, {})
        return compute_places(journey_trips(data.get("journeyLog")))

    @property
    def native_value(self):
        """Number of distinct places found in the journey history."""
        return len(self._places())

    @property
    def extra_state_attributes(self):
        """Per-place dwell stats, biggest first, trimmed to the attr budget."""
        places = self._places()
        if not places:
            return {}
        shown: list[dict] = []
        used = 0
        for place in places:
            size = len(str(place))
            if shown and used + size > _JOURNEY_LOG_ATTR_BUDGET:
                break
            shown.append(place)
            used += size
        return {
            "vin": self.vin,
            "places": shown,
            "shown_places": len(shown),
            "total_places": len(places),
        }

    @property
    def device_info(self):
        """Return device info."""
        return {
            "identifiers": {(DOMAIN, self.vin)},
            "name": f"Zeekr {self.vin}",
            "manufacturer": "Zeekr",
        }


class ZeekrLastRouteSensor(CoordinatorEntity, SensorEntity):
    """The last owner-pulled trip route (GPS trackpoints), for mapping.

    State is the number of points in the most recent route pulled via the
    ``pull_owner_trackpoints`` service; the attributes carry the points
    (downsampled to the attribute budget) and a GeoJSON LineString a map/path
    card can render. Empty until a route has been pulled.
    """

    _attr_has_entity_name = True

    def __init__(self, coordinator: ZeekrCoordinator, vin: str) -> None:
        super().__init__(coordinator)
        self.vin = vin
        self._attr_name = "Last Route"
        self._attr_unique_id = f"{vin}_last_route"
        self._attr_icon = "mdi:map-marker-distance"

    @property
    def native_value(self):
        """Number of points in the last pulled route, or None."""
        route = self.coordinator.last_route(self.vin)
        return route.get("count") if isinstance(route, dict) else None

    @property
    def extra_state_attributes(self):
        """The route points (downsampled to budget) and a GeoJSON LineString."""
        route = self.coordinator.last_route(self.vin)
        if not isinstance(route, dict) or not route.get("points"):
            return {}
        points = route["points"]
        # Fit within the attribute budget: per-point size varies with the
        # optional time/speed fields, so shrink the target until the serialized
        # points + GeoJSON actually fit rather than trusting a fixed count.
        shown: list = []
        geojson: dict = {"type": "LineString", "coordinates": []}
        max_pts = DEFAULT_MAX_ROUTE_POINTS
        while max_pts >= 2:
            candidate = downsample(points, max_pts)
            gj = to_geojson(candidate)
            if len(str(candidate)) + len(str(gj)) <= _JOURNEY_LOG_ATTR_BUDGET:
                shown, geojson = candidate, gj
                break
            max_pts //= 2
        return {
            "vin": self.vin,
            "trip_id": route.get("trip_id"),
            "pulled_at": route.get("pulled_at"),
            "total_points": len(points),
            "shown_points": len(shown),
            "points": shown,
            "geojson": geojson,
        }

    @property
    def device_info(self):
        """Return device info."""
        return {
            "identifiers": {(DOMAIN, self.vin)},
            "name": f"Zeekr {self.vin}",
            "manufacturer": "Zeekr",
        }


class ZeekrRoutesCachedSensor(CoordinatorEntity, SensorEntity):
    """How many trip routes are cached for this vehicle.

    State is the count of cached routes; the ``trip_ids`` attribute lists which
    trips have a route, so the trips page / a dashboard can show coverage and
    know which trips still need a pull.
    """

    _attr_has_entity_name = True

    def __init__(self, coordinator: ZeekrCoordinator, vin: str) -> None:
        super().__init__(coordinator)
        self.vin = vin
        self._attr_name = "Routes Cached"
        self._attr_unique_id = f"{vin}_routes_cached"
        self._attr_icon = "mdi:map-check"

    @property
    def native_value(self):
        """Number of cached routes for this vehicle."""
        return len(self.coordinator.cached_routes(self.vin))

    @property
    def extra_state_attributes(self):
        """Cached route keys ("<reportTime>_<tripId>"), newest first.

        Trip ids alone repeat across days, so the key pairs them with the
        report time. Report times are equal-length epoch ms, so a string sort
        is chronological. Trimmed to stay well under the attribute budget.
        """
        routes = self.coordinator.cached_routes(self.vin)
        if not routes:
            return {}
        keys = sorted((str(k) for k in routes), reverse=True)
        return {"vin": self.vin, "route_keys": keys[:300], "count": len(routes)}

    @property
    def device_info(self):
        """Return device info."""
        return {
            "identifiers": {(DOMAIN, self.vin)},
            "name": f"Zeekr {self.vin}",
            "manufacturer": "Zeekr",
        }


class ZeekrShareExpirySensor(ZeekrSensor):
    """When this account's share of the car expires (shared accounts only).

    The share record is read from the received-shares list; on an owner
    account there is none and the sensor stays unknown. Granted functions are
    exposed as an attribute; owner/recipient personal details are dropped in
    extras.parse_share_info and never reach HA.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: ZeekrCoordinator, vin: str) -> None:
        """Initialize the sensor."""
        super().__init__(
            coordinator,
            vin,
            "share_expires",
            "Share Expires",
            lambda d: (d.get("shareInfo") or {}).get("expiresAt"),
            None,
            SensorDeviceClass.TIMESTAMP,
            None,
        )

    @property
    def extra_state_attributes(self):
        """Granted share functions."""
        info = (self.coordinator.data or {}).get(self.vin, {}).get("shareInfo")
        if not info:
            return None
        return {"functions": info.get("functions") or []}


class ZeekrParkedDrainSensor(ZeekrSensor):
    """Battery % lost per day while parked (estimated; see drain.py)."""

    def __init__(self, coordinator: ZeekrCoordinator, vin: str) -> None:
        """Initialize the sensor."""
        super().__init__(
            coordinator,
            vin,
            "parked_battery_drain",
            "Parked Battery Drain",
            lambda d: (d.get("parkedDrain") or {}).get("rate"),
            "%/d",
            None,
            SensorStateClass.MEASUREMENT,
        )
        self._attr_icon = "mdi:battery-arrow-down-outline"

    @property
    def extra_state_attributes(self):
        """How the estimate was measured."""
        info = (self.coordinator.data or {}).get(self.vin, {}).get("parkedDrain")
        if not info:
            return None
        from datetime import UTC, datetime

        return {
            "period": info.get("period"),
            "parked_since": datetime.fromtimestamp(
                info["since"], tz=UTC
            ).isoformat(),
            "hours": info.get("hours"),
            "soc_drop": info.get("soc_drop"),
        }


class ZeekrLastMessageSensor(ZeekrSensor):
    """The car's most recent VEHICLE notification (title as state).

    Content, time and the message codes are attributes, so an automation can
    match on ``code`` (e.g. a sentry/alarm code) while the state stays glanceable.
    """

    def __init__(self, coordinator: ZeekrCoordinator, vin: str) -> None:
        """Initialize the sensor."""
        super().__init__(
            coordinator, vin, "last_vehicle_message", "Last Vehicle Message",
            lambda d: ((d.get("messageInbox") or {}).get("latest") or {}).get("title"),
            None, None, None,
        )
        self._attr_icon = "mdi:car-info"

    @property
    def extra_state_attributes(self):
        """Content, received time and codes of the latest vehicle message."""
        latest = ((self.coordinator.data or {}).get(self.vin, {})
                  .get("messageInbox") or {}).get("latest")
        if not latest:
            return None
        time = latest.get("time")
        return {
            "content": latest.get("content"),
            "received": time.isoformat() if time else None,
            "code": latest.get("code"),
            "title_code": latest.get("titleCode"),
        }
