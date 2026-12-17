"""Custom integration to integrate Zeekr EV API Integration with Home Assistant.

For more details about this integration, please refer to
https://github.com/Fryyyyy/zeekr_homeassistant
"""

import importlib
import logging

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_COUNTRY_CODE,
    CONF_HMAC_ACCESS_KEY,
    CONF_HMAC_SECRET_KEY,
    CONF_PASSWORD,
    CONF_PASSWORD_PUBLIC_KEY,
    CONF_PROD_SECRET,
    CONF_USE_LOCAL_API,
    CONF_USERNAME,
    CONF_VIN_IV,
    CONF_VIN_KEY,
    DOMAIN,
    PLATFORMS,
    STARTUP_MESSAGE,
)
from .coordinator import ZeekrCoordinator, journey_trips
from .request_stats import ZeekrRequestStats

_LOGGER: logging.Logger = logging.getLogger(__package__)

# Service constants
SERVICE_GET_TRIP_TRACKPOINTS = "get_trip_trackpoints"
SERVICE_REFRESH_JOURNEY_OWNER = "refresh_journey_owner"
SERVICE_PULL_OWNER_TRACKPOINTS = "pull_owner_trackpoints"
SERVICE_PULL_OWNER_ROUTES = "pull_owner_routes"
SERVICE_GET_JOURNEY_TRIPS = "get_journey_trips"
SERVICE_GET_ROUTES = "get_routes"
SERVICE_SEND_TO_CAR = "send_to_car"
ATTR_VIN = "vin"
ATTR_TRIP_ID = "trip_id"
ATTR_TRIP_REPORT_TIME = "trip_report_time"
ATTR_LIMIT = "limit"
ATTR_REFETCH = "refetch"
ATTR_LATITUDE = "latitude"
ATTR_LONGITUDE = "longitude"
ATTR_NAME = "name"
ATTR_ADDRESS = "address"

# Service schema
SERVICE_GET_TRIP_TRACKPOINTS_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_VIN): cv.string,
        vol.Required(ATTR_TRIP_ID): cv.positive_int,
        vol.Required(ATTR_TRIP_REPORT_TIME): cv.positive_int,
    }
)

SERVICE_REFRESH_JOURNEY_OWNER_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_VIN): cv.string,
    }
)

SERVICE_PULL_OWNER_TRACKPOINTS_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_VIN): cv.string,
        vol.Required(ATTR_TRIP_ID): cv.positive_int,
        vol.Required(ATTR_TRIP_REPORT_TIME): cv.positive_int,
    }
)

SERVICE_PULL_OWNER_ROUTES_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_VIN): cv.string,
        vol.Optional(ATTR_LIMIT): cv.positive_int,
        vol.Optional(ATTR_REFETCH, default=False): cv.boolean,
    }
)

SERVICE_GET_JOURNEY_TRIPS_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_VIN): cv.string,
    }
)

SERVICE_GET_ROUTES_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_VIN): cv.string,
        vol.Optional(ATTR_TRIP_ID): cv.positive_int,
        # Trip ids repeat across days; the report time pins the exact trip.
        vol.Optional(ATTR_TRIP_REPORT_TIME): cv.positive_int,
    }
)

SERVICE_SEND_TO_CAR_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_VIN): cv.string,
        vol.Required(ATTR_LATITUDE): vol.All(vol.Coerce(float), vol.Range(min=-90, max=90)),
        vol.Required(ATTR_LONGITUDE): vol.All(
            vol.Coerce(float), vol.Range(min=-180, max=180)
        ),
        vol.Optional(ATTR_NAME, default="Destination"): cv.string,
        vol.Optional(ATTR_ADDRESS, default=""): cv.string,
    }
)

# Entity registry entries superseded by the Front Hood cover (config entry 1.1 -> 1.2)
# Format: (entity domain, unique_id suffix)
LEGACY_FRONT_HOOD_ENTITIES = {
    ("binary_sensor", "_hood_open"),
    ("lock", "_engineHoodOpenStatus"),
}


def get_zeekr_client_class(use_local: bool = False):
    """Dynamically import ZeekrClient from local or installed package."""
    if use_local:
        try:
            # Try to import from local custom_components folder
            module = importlib.import_module("custom_components.zeekr_ev_api.client")
            _LOGGER.debug("Using local zeekr_ev_api from custom_components")
            return module.ZeekrClient
        except ImportError as ex:
            raise ImportError(
                "Local zeekr_ev_api not found in custom_components. "
                "Please install it or disable 'Use local API' option."
            ) from ex

    # Try to import from installed package (pip)
    try:
        module = importlib.import_module("zeekr_ev_api.client")
        _LOGGER.debug("Using installed zeekr_ev_api package")
        return module.ZeekrClient
    except ImportError as ex:
        raise ImportError(
            "zeekr_ev_api package not installed. "
            "Please install it via pip or enable 'Use local API' option."
        ) from ex


TRIPS_CARD_FILENAME = "zeekr-trips-card.js"
TRIPS_PANEL_URL_PATH = "zeekr-trips"


async def async_setup(hass: HomeAssistant, config: ConfigType):
    """Set up this integration using YAML is not supported."""
    await _async_register_trips_card(hass)
    return True


async def _async_register_trips_card(hass: HomeAssistant) -> None:
    """Serve the bundled Zeekr Trips card and register it as a frontend module.

    The card ships inside the integration (www/zeekr-trips-card.js), so a
    Marketplace install/update brings it along. Serving it and adding it as an
    extra frontend module makes ``custom:zeekr-trips-card`` available on every
    dashboard with no manual www/ copy or dashboard resource. The version query
    busts the browser cache when the integration updates. Best-effort: a
    failure here never blocks the integration from loading.
    """
    if hass.data.get(f"{DOMAIN}_trips_card"):
        return
    url = f"/{DOMAIN}/{TRIPS_CARD_FILENAME}"
    try:
        from pathlib import Path

        from homeassistant.components.frontend import add_extra_js_url
        from homeassistant.components.http import StaticPathConfig

        from .const import INTEGRATION_VERSION

        card_path = Path(__file__).parent / "www" / TRIPS_CARD_FILENAME
        if not card_path.is_file():
            return
        await hass.http.async_register_static_paths(
            [StaticPathConfig(url, str(card_path), False)]
        )
        module_url = f"{url}?v={INTEGRATION_VERSION}"
        add_extra_js_url(hass, module_url)
    except Exception as err:  # noqa: BLE001 - the card is optional
        _LOGGER.warning("Could not register the Zeekr Trips card: %s", err)
        return
    hass.data[f"{DOMAIN}_trips_card"] = True
    _LOGGER.debug("Registered Zeekr Trips card at %s", url)

    # A "Zeekr Trips" sidebar page: the same card full-page, so there is no
    # dashboard to edit. Same module URL as above, so the browser loads the
    # file once. Separate try: a panel failure must not undo the card.
    try:
        from homeassistant.components.panel_custom import async_register_panel

        await async_register_panel(
            hass,
            frontend_url_path=TRIPS_PANEL_URL_PATH,
            webcomponent_name="zeekr-trips-panel",
            sidebar_title="Zeekr Trips",
            sidebar_icon="mdi:map-marker-path",
            module_url=module_url,
            require_admin=False,
            config={},
        )
    except Exception as err:  # noqa: BLE001 - the page is optional
        _LOGGER.warning("Could not register the Zeekr Trips page: %s", err)


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate old config entries."""
    _LOGGER.debug(
        "Migrating config entry from version %s.%s", entry.version, entry.minor_version
    )

    if entry.version == 1 and entry.minor_version < 2:
        # 1.1 -> 1.2: the "Hood open" binary sensor and "Hood (closed = locked)" lock
        # were replaced by the Front Hood cover, so drop their registry entries.
        registry = er.async_get(hass)
        for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
            if entity.platform != DOMAIN:
                continue
            if any(
                entity.domain == domain and entity.unique_id.endswith(unique_id_suffix)
                for domain, unique_id_suffix in LEGACY_FRONT_HOOD_ENTITIES
            ):
                _LOGGER.info(
                    "Removing %s, superseded by the Front Hood cover", entity.entity_id
                )
                registry.async_remove(entity.entity_id)

        hass.config_entries.async_update_entry(entry, minor_version=2)
        _LOGGER.debug("Migration to config entry version 1.2 successful")

    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry):
    """Set up this integration using UI."""
    if hass.data.get(DOMAIN) is None:
        hass.data.setdefault(DOMAIN, {})
        _LOGGER.info(STARTUP_MESSAGE)

    username = entry.data.get(CONF_USERNAME)
    password = entry.data.get(CONF_PASSWORD)
    country_code = entry.data.get(CONF_COUNTRY_CODE, "")
    hmac_access_key = entry.data.get(CONF_HMAC_ACCESS_KEY, "")
    hmac_secret_key = entry.data.get(CONF_HMAC_SECRET_KEY, "")
    password_public_key = entry.data.get(CONF_PASSWORD_PUBLIC_KEY, "")
    prod_secret = entry.data.get(CONF_PROD_SECRET, "")
    vin_key = entry.data.get(CONF_VIN_KEY, "")
    vin_iv = entry.data.get(CONF_VIN_IV, "'")

    if not username or not password:
        _LOGGER.warning("No username or password")
        return False

    use_local_api = entry.data.get(CONF_USE_LOCAL_API, False)

    # Run import in executor to avoid blocking the event loop
    try:
        ZeekrClient = await hass.async_add_executor_job(
            get_zeekr_client_class, use_local_api
        )
    except ImportError as ex:
        _LOGGER.error("Failed to import zeekr_ev_api: %s", ex)
        raise ConfigEntryNotReady from ex

    # Try to reuse client from config flow to avoid duplicate login
    client = hass.data.get(DOMAIN, {}).pop("_temp_client", None)

    if client is None or not client.logged_in:
        client = ZeekrClient(
            username=username,
            password=password,
            country_code=country_code,
            hmac_access_key=hmac_access_key,
            hmac_secret_key=hmac_secret_key,
            password_public_key=password_public_key,
            prod_secret=prod_secret,
            vin_key=vin_key,
            vin_iv=vin_iv,
            logger=_LOGGER,
        )
        try:
            # Count the login request
            stats = ZeekrRequestStats(hass)
            await stats.async_load()
            await stats.async_inc_request()
            await hass.async_add_executor_job(client.login)
        except Exception as ex:
            _LOGGER.error("Could not log in to Zeekr API: %s", ex)
            raise ConfigEntryNotReady from ex

    coordinator = ZeekrCoordinator(hass, client=client, entry=entry)
    await coordinator.async_init_stats()
    await coordinator.async_config_entry_first_refresh()

    if coordinator.vehicles:
        _LOGGER.info(
            "Found %d vehicle(s): %s",
            len(coordinator.vehicles),
            ", ".join(v.vin for v in coordinator.vehicles),
        )
    else:
        _LOGGER.warning("No vehicles found in account")

    hass.data[DOMAIN][entry.entry_id] = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Register services (only once)
    await async_setup_services(hass)

    entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    return True


async def async_setup_services(hass: HomeAssistant) -> None:
    """Set up services for the Zeekr integration."""

    async def async_get_trip_trackpoints(call: ServiceCall) -> ServiceResponse:
        """Handle the get_trip_trackpoints service call."""
        vin = call.data[ATTR_VIN]
        trip_id = call.data[ATTR_TRIP_ID]
        trip_report_time = call.data[ATTR_TRIP_REPORT_TIME]

        # Find the coordinator for this VIN
        coordinator = None
        for entry_id, coord in hass.data[DOMAIN].items():
            if entry_id.startswith("_"):
                continue
            if isinstance(coord, ZeekrCoordinator):
                for vehicle in coord.vehicles:
                    if vehicle.vin == vin:
                        coordinator = coord
                        break
            if coordinator:
                break

        if not coordinator:
            raise HomeAssistantError(f"Vehicle with VIN {vin} not found")

        vehicle = coordinator.get_vehicle_by_vin(vin)
        if not vehicle:
            raise HomeAssistantError(f"Vehicle with VIN {vin} not found")

        try:
            # Increment API request counter
            await coordinator.request_stats.async_inc_request()

            # Fetch trackpoints
            trackpoints = await hass.async_add_executor_job(
                vehicle.get_trip_trackpoints, trip_report_time, trip_id
            )

            _LOGGER.debug(
                "Fetched %d trackpoints for trip %d", len(trackpoints), trip_id
            )

            return {
                "vin": vin,
                "trip_id": trip_id,
                "trip_report_time": trip_report_time,
                "trackpoints": trackpoints,
                "count": len(trackpoints),
            }

        except Exception as ex:
            _LOGGER.error("Failed to fetch trip trackpoints: %s", ex)
            raise HomeAssistantError(f"Failed to fetch trackpoints: {ex}") from ex

    async def async_refresh_journey_owner(call: ServiceCall) -> ServiceResponse:
        """Pull the journey log via the owner account (one-shot, bumps phone)."""
        vin = call.data.get(ATTR_VIN)

        summaries: dict[str, int] = {}
        for entry_id, coord in hass.data[DOMAIN].items():
            if entry_id.startswith("_") or not isinstance(coord, ZeekrCoordinator):
                continue
            if not coord.has_owner_credentials():
                continue
            if vin and not coord.get_vehicle_by_vin(vin):
                continue
            summaries.update(await coord.async_pull_owner_journey(vin))

        if not summaries:
            raise HomeAssistantError(
                "No vehicle with owner credentials configured for the journey "
                "pull" + (f" (VIN {vin})" if vin else "")
            )
        return {"trips_by_vin": summaries}

    async def async_pull_owner_trackpoints(call: ServiceCall) -> ServiceResponse:
        """Pull a trip's GPS route via the owner account (one-shot, bumps phone)."""
        vin = call.data[ATTR_VIN]
        trip_id = call.data[ATTR_TRIP_ID]
        trip_report_time = call.data[ATTR_TRIP_REPORT_TIME]

        for entry_id, coord in hass.data[DOMAIN].items():
            if entry_id.startswith("_") or not isinstance(coord, ZeekrCoordinator):
                continue
            if not coord.has_owner_credentials():
                continue
            if not coord.get_vehicle_by_vin(vin):
                continue
            return await coord.async_pull_owner_trackpoints(
                vin, trip_id, trip_report_time
            )

        raise HomeAssistantError(
            f"No vehicle with owner credentials configured for VIN {vin}"
        )

    async def async_pull_owner_routes(call: ServiceCall) -> ServiceResponse:
        """Batch-pull every trip's route via the owner account (one phone bump)."""
        vin = call.data.get(ATTR_VIN)
        limit = call.data.get(ATTR_LIMIT)
        refetch = call.data.get(ATTR_REFETCH, False)

        results: list[dict] = []
        for entry_id, coord in hass.data[DOMAIN].items():
            if entry_id.startswith("_") or not isinstance(coord, ZeekrCoordinator):
                continue
            if not coord.has_owner_credentials():
                continue
            vins = [vin] if vin else [v.vin for v in coord.vehicles]
            for one_vin in vins:
                if not coord.get_vehicle_by_vin(one_vin):
                    continue
                results.append(
                    await coord.async_pull_owner_routes(one_vin, limit, refetch)
                )

        if not results:
            raise HomeAssistantError(
                "No vehicle with owner credentials configured for the routes "
                "pull" + (f" (VIN {vin})" if vin else "")
            )
        return {"results": results}

    async def async_get_journey_trips(call: ServiceCall) -> ServiceResponse:
        """Return all stored journey trips (past the attribute cap). No bump."""
        vin = call.data.get(ATTR_VIN)

        trips_by_vin: dict[str, list] = {}
        for entry_id, coord in hass.data[DOMAIN].items():
            if entry_id.startswith("_") or not isinstance(coord, ZeekrCoordinator):
                continue
            vins = [vin] if vin else [v.vin for v in coord.vehicles]
            for one_vin in vins:
                if not coord.get_vehicle_by_vin(one_vin):
                    continue
                data = (coord.data or {}).get(one_vin, {})
                trips_by_vin[one_vin] = journey_trips(data.get("journeyLog"))
        return {"trips_by_vin": trips_by_vin}

    async def async_get_routes(call: ServiceCall) -> ServiceResponse:
        """Return cached routes (no phone bump) for the map overlay."""
        vin = call.data[ATTR_VIN]
        trip_id = call.data.get(ATTR_TRIP_ID)

        for entry_id, coord in hass.data[DOMAIN].items():
            if entry_id.startswith("_") or not isinstance(coord, ZeekrCoordinator):
                continue
            if not coord.get_vehicle_by_vin(vin):
                continue
            if trip_id is not None:
                route = coord.cached_route(
                    vin, trip_id, call.data.get(ATTR_TRIP_REPORT_TIME)
                )
                return {"vin": vin, "routes": [route] if route else []}
            return {"vin": vin, "routes": list(coord.cached_routes(vin).values())}

        raise HomeAssistantError(f"Vehicle with VIN {vin} not found")

    async def async_send_to_car(call: ServiceCall) -> ServiceResponse:
        """Push a navigation destination to the car (actuates it)."""
        vin = call.data.get(ATTR_VIN)
        for entry_id, coord in hass.data[DOMAIN].items():
            if entry_id.startswith("_") or not isinstance(coord, ZeekrCoordinator):
                continue
            # No VIN given: use this coordinator's only/first vehicle.
            target = coord.get_vehicle_by_vin(vin) if vin else (
                coord.vehicles[0] if coord.vehicles else None
            )
            if target is None:
                continue
            return await coord.async_send_to_car(
                target.vin,
                call.data[ATTR_LATITUDE],
                call.data[ATTR_LONGITUDE],
                call.data.get(ATTR_NAME, "Destination"),
                call.data.get(ATTR_ADDRESS, ""),
            )

        raise HomeAssistantError(
            "No Zeekr vehicle configured"
            + (f" for VIN {vin}" if vin else "")
        )

    # Only register if not already registered
    if not hass.services.has_service(DOMAIN, SERVICE_GET_TRIP_TRACKPOINTS):
        hass.services.async_register(
            DOMAIN,
            SERVICE_GET_TRIP_TRACKPOINTS,
            async_get_trip_trackpoints,
            schema=SERVICE_GET_TRIP_TRACKPOINTS_SCHEMA,
            supports_response=SupportsResponse.ONLY,
        )
        _LOGGER.debug("Registered service: %s.%s", DOMAIN, SERVICE_GET_TRIP_TRACKPOINTS)

    if not hass.services.has_service(DOMAIN, SERVICE_REFRESH_JOURNEY_OWNER):
        hass.services.async_register(
            DOMAIN,
            SERVICE_REFRESH_JOURNEY_OWNER,
            async_refresh_journey_owner,
            schema=SERVICE_REFRESH_JOURNEY_OWNER_SCHEMA,
            supports_response=SupportsResponse.OPTIONAL,
        )
        _LOGGER.debug(
            "Registered service: %s.%s", DOMAIN, SERVICE_REFRESH_JOURNEY_OWNER
        )

    if not hass.services.has_service(DOMAIN, SERVICE_PULL_OWNER_TRACKPOINTS):
        hass.services.async_register(
            DOMAIN,
            SERVICE_PULL_OWNER_TRACKPOINTS,
            async_pull_owner_trackpoints,
            schema=SERVICE_PULL_OWNER_TRACKPOINTS_SCHEMA,
            supports_response=SupportsResponse.ONLY,
        )
        _LOGGER.debug(
            "Registered service: %s.%s", DOMAIN, SERVICE_PULL_OWNER_TRACKPOINTS
        )

    if not hass.services.has_service(DOMAIN, SERVICE_PULL_OWNER_ROUTES):
        hass.services.async_register(
            DOMAIN,
            SERVICE_PULL_OWNER_ROUTES,
            async_pull_owner_routes,
            schema=SERVICE_PULL_OWNER_ROUTES_SCHEMA,
            supports_response=SupportsResponse.OPTIONAL,
        )
        _LOGGER.debug(
            "Registered service: %s.%s", DOMAIN, SERVICE_PULL_OWNER_ROUTES
        )

    if not hass.services.has_service(DOMAIN, SERVICE_GET_JOURNEY_TRIPS):
        hass.services.async_register(
            DOMAIN,
            SERVICE_GET_JOURNEY_TRIPS,
            async_get_journey_trips,
            schema=SERVICE_GET_JOURNEY_TRIPS_SCHEMA,
            supports_response=SupportsResponse.ONLY,
        )
        _LOGGER.debug(
            "Registered service: %s.%s", DOMAIN, SERVICE_GET_JOURNEY_TRIPS
        )

    if not hass.services.has_service(DOMAIN, SERVICE_GET_ROUTES):
        hass.services.async_register(
            DOMAIN,
            SERVICE_GET_ROUTES,
            async_get_routes,
            schema=SERVICE_GET_ROUTES_SCHEMA,
            supports_response=SupportsResponse.ONLY,
        )
        _LOGGER.debug("Registered service: %s.%s", DOMAIN, SERVICE_GET_ROUTES)
    if not hass.services.has_service(DOMAIN, SERVICE_SEND_TO_CAR):
        hass.services.async_register(
            DOMAIN,
            SERVICE_SEND_TO_CAR,
            async_send_to_car,
            schema=SERVICE_SEND_TO_CAR_SCHEMA,
            supports_response=SupportsResponse.OPTIONAL,
        )
        _LOGGER.debug("Registered service: %s.%s", DOMAIN, SERVICE_SEND_TO_CAR)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Handle removal of an entry."""
    coordinator = hass.data[DOMAIN].get(entry.entry_id)
    if coordinator:
        await coordinator.request_stats.async_shutdown()

    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        # Defensive: a prior setup that failed at first_refresh never reached
        # the line that registers the coordinator, so the key may be absent.
        hass.data[DOMAIN].pop(entry.entry_id, None)

    # Unregister services if no more entries
    remaining_entries = [
        k for k in hass.data.get(DOMAIN, {}) if not k.startswith("_")
    ]
    if not remaining_entries:
        hass.services.async_remove(DOMAIN, SERVICE_GET_TRIP_TRACKPOINTS)
        _LOGGER.debug("Unregistered service: %s.%s", DOMAIN, SERVICE_GET_TRIP_TRACKPOINTS)
        hass.services.async_remove(DOMAIN, SERVICE_REFRESH_JOURNEY_OWNER)
        _LOGGER.debug(
            "Unregistered service: %s.%s", DOMAIN, SERVICE_REFRESH_JOURNEY_OWNER
        )
        hass.services.async_remove(DOMAIN, SERVICE_PULL_OWNER_TRACKPOINTS)
        _LOGGER.debug(
            "Unregistered service: %s.%s", DOMAIN, SERVICE_PULL_OWNER_TRACKPOINTS
        )
        for svc in (
            SERVICE_PULL_OWNER_ROUTES,
            SERVICE_GET_JOURNEY_TRIPS,
            SERVICE_GET_ROUTES,
        ):
            hass.services.async_remove(DOMAIN, svc)
            _LOGGER.debug("Unregistered service: %s.%s", DOMAIN, svc)

    return unloaded


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload config entry."""
    await async_unload_entry(hass, entry)
    await async_setup_entry(hass, entry)
