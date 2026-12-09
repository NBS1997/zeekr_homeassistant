"""DataUpdateCoordinator for Zeekr EV API Integration."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from math import isfinite
from time import monotonic, time
from typing import TYPE_CHECKING

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import event
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from . import extras
from .const import (
    CONF_COMMAND_HEARTBEAT,
    CONF_COUNTRY_CODE,
    CONF_DRIVING_POLLING_INTERVAL,
    CONF_HMAC_ACCESS_KEY,
    CONF_HMAC_SECRET_KEY,
    CONF_OWNER_PASSWORD,
    CONF_OWNER_USERNAME,
    CONF_PASSWORD_PUBLIC_KEY,
    CONF_POLLING_INTERVAL,
    CONF_PROD_SECRET,
    CONF_SLEEP_FULL_REFRESH_INTERVAL,
    CONF_SMART_POLLING,
    CONF_VIN_IV,
    CONF_VIN_KEY,
    DEFAULT_COMMAND_HEARTBEAT,
    DEFAULT_DRIVING_POLLING_INTERVAL,
    DEFAULT_POLLING_INTERVAL,
    DEFAULT_SLEEP_FULL_REFRESH_INTERVAL,
    DEFAULT_SMART_POLLING,
    DOMAIN,
    VTM_COOL_MAX_TEMP,
    VTM_COOL_MIN_TEMP,
    VTM_HEAT_MAX_TEMP,
    VTM_HEAT_MIN_TEMP,
    VTM_MAX_DURATION,
    VTM_MIN_DURATION,
)
from .drain import ParkedDrainTracker
from .polling import PollPlanner, driving_interval_from_seconds
from .request_stats import ZeekrRequestStats
from .routes import normalize_route, to_geojson
from .utils import get_api_version

if TYPE_CHECKING:
    # Import for type checking only
    try:
        from zeekr_ev_api.client import Vehicle, ZeekrClient
    except ImportError:
        from custom_components.zeekr_ev_api.client import Vehicle, ZeekrClient

_LOGGER = logging.getLogger(__name__)

# How many consecutive failed status polls we serve last-known ("stale") data
# for before we give up and let the vehicle drop out (return None). With the
# default 5-minute polling interval this is ~15 minutes of carry-forward, after
# which the entities go unavailable so a sustained outage stays visible.
MAX_STALE_UPDATES = 3
VTM_SETTLE_SECONDS = 30
VTM_STORAGE_VERSION = 1
OWNER_JOURNEY_STORAGE_VERSION = 1
OWNER_ROUTES_STORAGE_VERSION = 1
# Owner journey pull: trips per request, how far back a request spans, and a
# hard cap on pages so a large history — or a server that ignores page numbers
# — always terminates. 365 days spans the full retained history (~313 trips),
# and 20 pages of 50 is a generous ceiling.
JOURNEY_PAGE_SIZE = 50
JOURNEY_HISTORY_DAYS = 365
MAX_JOURNEY_PAGES = 20

# A vehicle-status response carries a Zeekr business code; this one means the
# account's session was taken over by a login elsewhere (the cloud allows one
# session per account). When we see it, re-login once to reclaim the session
# instead of letting every entity drop to unavailable.
SESSION_BUMPED_CODE = "079021"
# Don't re-login more than once per this window, so another client that keeps
# grabbing the same account can't drive us into a tight re-login loop.
RECLAIM_COOLDOWN_SECONDS = 60.0


def _is_session_bumped(err: BaseException) -> bool:
    """True when a status fetch failed because the session was bumped (079021).

    The library raises a ZeekrException whose message embeds the response block
    (``Failed to get vehicle status: {'code': '079021', ...}``), so the code is
    matched in the stringified error rather than on an exception type.
    """
    return SESSION_BUMPED_CODE in str(err)


def route_key(trip_id: object, trip_report_time: object) -> str:
    """Cache key for one trip's route.

    Zeekr's ``tripId`` is a small per-day counter (1, 2, 3… restarting each
    day), so it is NOT unique on its own; a trip is identified by the pair
    (reportTime, tripId) — the same pair the trackpoint endpoint takes.
    """
    return f"{trip_report_time}_{trip_id}"


def _int_or_zero(value: object) -> int:
    """Coerce an API number (int, float or numeric string) to int, else 0."""
    try:
        return int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return 0


def journey_trips(journey_log: object) -> list:
    """Trip rows from a journey-log block, tolerating both observed shapes.

    ``ZeekrClient.get_journey_log`` documents the rows under ``list``, but live
    owner responses have been observed to nest them under ``data`` instead
    (with ``list`` absent or empty). Prefer whichever key holds a non-empty
    list; an explicit ``null`` or a missing key yields an empty list, so
    callers can ``len()`` the result safely.
    """
    if not isinstance(journey_log, dict):
        return []
    for key in ("list", "data"):
        rows = journey_log.get(key)
        if isinstance(rows, list) and rows:
            return rows
    return []


def _payload(value, types) -> object | None:
    """Normalise an asyncio.gather() result to its payload, or None.

    gather(return_exceptions=True) hands back either the fetch's return value or
    the exception it raised, and a fetch that failed softly returns None or an
    empty container. All of those mean "no data this poll".
    """
    return value if isinstance(value, types) and value else None


def get_vtm_setting(value: object) -> dict | None:
    """Return a usable refrigeration-box setting, if present."""
    if not isinstance(value, dict):
        return None
    if value.get("activeStatus") not in ("0", "1"):
        return None
    ts_active = value.get("vtmTsActive")
    if (
        not isinstance(ts_active, (str, bool))
        or str(ts_active).lower() not in ("true", "false")
    ):
        return None
    model = value.get("vtmModel")
    if not isinstance(model, dict):
        return None
    settings = model.get("setting")
    if not isinstance(settings, list) or not settings:
        return None
    setting = settings[0]
    if not isinstance(setting, dict):
        return None
    try:
        temp_value = setting["temp"]
        duration_value = setting["duration"]
        if isinstance(temp_value, bool) or isinstance(duration_value, bool):
            return None
        temp = float(temp_value)
        duration = float(duration_value)
        if not isfinite(temp) or not isfinite(duration):
            return None
        if not (
            VTM_COOL_MIN_TEMP <= temp <= VTM_COOL_MAX_TEMP
            or VTM_HEAT_MIN_TEMP <= temp <= VTM_HEAT_MAX_TEMP
        ):
            return None
        if (
            not duration.is_integer()
            or not VTM_MIN_DURATION <= duration <= VTM_MAX_DURATION
        ):
            return None
    except (KeyError, TypeError, ValueError):
        return None
    return setting


def _cacheable_vtm_status(value: object) -> dict | None:
    """Return only the controls needed to restart an off box."""
    setting = get_vtm_setting(value)
    if setting is None or not isinstance(value, dict):
        return None
    return {
        "activeStatus": "0",
        "vtmTsActive": value["vtmTsActive"],
        "vtmModel": {
            "setting": [
                {
                    "temp": setting["temp"],
                    "duration": setting["duration"],
                }
            ]
        },
    }


def _merge_vtm_off_status(value: object, cached: object) -> object:
    """Fill a partial off response with the last usable controls."""
    if (
        get_vtm_setting(value) is not None
        or not isinstance(value, dict)
        or value.get("activeStatus") != "0"
    ):
        return value

    setting = get_vtm_setting(cached)
    if setting is None or not isinstance(cached, dict):
        return value

    status = value.copy()
    status.setdefault("vtmTsActive", cached["vtmTsActive"])
    if get_vtm_setting(status) is not None:
        return status
    model = status.get("vtmModel")
    status["vtmModel"] = {
        **(model if isinstance(model, dict) else {}),
        "setting": [setting.copy()],
    }
    return status


def _apply_vtm_pending(
    pending_by_vin: dict[str, dict[str, tuple[str, float]]],
    vin: str,
    status: object,
) -> dict | None:
    """Overlay acknowledged fields until the backend confirms or times out."""
    setting = get_vtm_setting(status)
    pending = pending_by_vin.get(vin)
    if setting is None or not pending:
        return setting

    assert isinstance(status, dict)
    now = monotonic()
    for field, (value, expires) in list(pending.items()):
        target = status if field == "activeStatus" else setting
        current = target[field]
        confirmed = (
            float(current) == float(value)
            if field in ("temp", "duration")
            else str(current) == value
        )
        if confirmed or now >= expires:
            pending.pop(field)
        else:
            target[field] = value
    if not pending:
        pending_by_vin.pop(vin)
    return setting


class ZeekrCoordinator(DataUpdateCoordinator):
    """Class to manage fetching Zeekr data."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: ZeekrClient,
        entry: ConfigEntry,
    ) -> None:
        """Initialize."""
        self.client = client
        self.entry = entry
        self.vehicles: list[Vehicle] = []
        # Per-VIN command durations in minutes, {vin: {duration_key: n}}; seeded
        # and updated by number.ZeekrConfigNumber (keys in number.CONFIG_NUMBERS),
        # read by climate, select and switch when sending a command
        self.operation_durations: dict[str, dict[str, int]] = {}
        self.request_stats = ZeekrRequestStats(hass)
        self.latest_poll_time: str | None = None  # Track latest poll time
        # Cached zeekr_ev_api version string, populated by async_init_stats().
        # get_api_version() reads package metadata from disk, which is a
        # blocking operation, so it must never be called directly from a
        # synchronous property (e.g. device_info) inside the event loop.
        self.api_version: str | None = None
        # Count of consecutive failed status polls per VIN, so carry-forward of
        # stale data is bounded (see MAX_STALE_UPDATES).
        self._stale_count: dict[str, int] = {}
        # Serializes and rate-limits the re-login path so a session bumped by a
        # login elsewhere (079021) is reclaimed at most once per
        # RECLAIM_COOLDOWN_SECONDS, even across vehicles polled in parallel.
        self._reclaim_lock = asyncio.Lock()
        # Parked battery drain estimate (see drain.py).
        self._drain = ParkedDrainTracker()
        # Last seen *EventId values of remoteControlState, per VIN, so a
        # changed id can be fired as a zeekr_ev_mode_event.
        self._mode_event_ids: dict[str, dict[str, str]] = {}
        # Highest inbox message id seen per VIN, so only genuinely new vehicle
        # messages are fired as events (first poll just records).
        self._seen_message_id: dict[str, int] = {}
        self._last_reclaim: float = 0.0
        # Last successful payload of each secondary fetch, per VIN, plus the
        # matching consecutive-failure counters. Kept as the raw per-endpoint
        # response rather than a slice of the merged vehicle_data, so carrying a
        # value forward can never clobber fresh primary-status fields.
        self._last_secondary: dict[str, dict[str, object]] = {}
        self._secondary_stale_count: dict[tuple[str, str], int] = {}
        # Missing means probing, True means fitted, and False means three
        # consecutive responses lacked usable refrigeration-box settings.
        self._vtm_support: dict[str, bool] = {}
        self._vtm_unusable_count: dict[str, int] = {}
        self._vtm_store: Store[dict[str, dict]] = Store(
            hass,
            VTM_STORAGE_VERSION,
            f"{DOMAIN}.{entry.entry_id}.vtm",
        )
        self._vtm_cache: dict[str, dict] = {}
        self.vtm_locks: dict[str, asyncio.Lock] = {}
        self._vtm_pending: dict[str, dict[str, tuple[str, float]]] = {}
        self._vtm_reconcile_tasks: dict[str, asyncio.Task] = {}
        # Slow-cadence extras (data usage, share info), per VIN and name:
        # (fetched_at monotonic, value, carried). See _async_slow_extras.
        self._slow_cache: dict[str, dict[str, tuple[float, object, bool]]] = {}
        # Journey log pulled on demand from the owner account (the trip endpoint
        # is owner-gated; the shared account is refused with 079001), per VIN,
        # plus the pull timestamp. These override the shared account's empty
        # journey log and persist until the next manual pull — deliberately
        # outside the MAX_STALE_UPDATES carry-forward budget so they do not
        # expire between pulls.
        self._owner_journey: dict[str, dict] = {}
        self._owner_journey_pulled_at: dict[str, str] = {}
        # Persist the owner journey slots so a HA restart / options save does
        # not lose pulled trips (and force a phone-bumping re-pull).
        self._owner_journey_store: Store[dict] = Store(
            hass,
            OWNER_JOURNEY_STORAGE_VERSION,
            f"{DOMAIN}.{entry.entry_id}.owner_journey",
        )
        # Owner-pulled routes (GPS trackpoints), per VIN then per trip id, plus
        # the last-pulled trip id per VIN. Persisted so a restart keeps the
        # cached routes (the whole point of "pull all, review later").
        self._owner_routes: dict[str, dict] = {}
        self._owner_last_trip: dict[str, str] = {}
        self._owner_routes_store: Store[dict] = Store(
            hass,
            OWNER_ROUTES_STORAGE_VERSION,
            f"{DOMAIN}.{entry.entry_id}.owner_routes",
        )
        polling_interval = entry.data.get(CONF_POLLING_INTERVAL, DEFAULT_POLLING_INTERVAL)
        # Adaptive polling (polling.py): faster while driving, status-only
        # while the car is asleep and unplugged.
        self.poll_planner = PollPlanner(
            normal_interval=timedelta(minutes=polling_interval),
            driving_interval=driving_interval_from_seconds(
                entry.data.get(
                    CONF_DRIVING_POLLING_INTERVAL, DEFAULT_DRIVING_POLLING_INTERVAL
                )
            ),
            smart_polling=bool(
                entry.data.get(CONF_SMART_POLLING, DEFAULT_SMART_POLLING)
            ),
            full_refresh=timedelta(
                minutes=max(
                    1,
                    int(
                        entry.data.get(
                            CONF_SLEEP_FULL_REFRESH_INTERVAL,
                            DEFAULT_SLEEP_FULL_REFRESH_INTERVAL,
                        )
                    ),
                )
            ),
        )
        # Send app/hb before each command (remote.py / heartbeat.py), and keep
        # the last result for diagnostics.
        self.command_heartbeat: bool = bool(
            entry.data.get(CONF_COMMAND_HEARTBEAT, DEFAULT_COMMAND_HEARTBEAT)
        )
        self.last_heartbeat: dict | None = None
        super().__init__(
            hass,
            _LOGGER,
            # Pass the entry explicitly: async_reload_entry calls
            # async_setup_entry directly (outside HA's setup context), so the
            # config_entries.current_entry contextvar is unset there. Without
            # this, coordinator.config_entry is None and
            # async_config_entry_first_refresh raises ConfigEntryError on every
            # options save / reload.
            config_entry=self.entry,
            name=DOMAIN,
            update_interval=timedelta(minutes=polling_interval),
        )

        # Schedule daily reset at midnight
        self._unsub_reset = None
        self._setup_daily_reset()

    def _setup_daily_reset(self):
        if self._unsub_reset:
            self._unsub_reset()
        self._unsub_reset = event.async_track_time_change(
            self.hass, self._handle_daily_reset, hour=0, minute=0, second=0
        )

    async def async_init_stats(self):
        """Load persistent coordinator state."""
        await self.request_stats.async_load()
        stored = await self._vtm_store.async_load()
        if isinstance(stored, dict):
            self._vtm_cache = {
                vin: cached
                for vin, value in stored.items()
                if isinstance(vin, str)
                and (cached := _cacheable_vtm_status(value)) is not None
            }
            self._vtm_support.update(dict.fromkeys(self._vtm_cache, True))
        owner_stored = await self._owner_journey_store.async_load()
        if isinstance(owner_stored, dict):
            journey = owner_stored.get("journey")
            pulled = owner_stored.get("pulled_at")
            if isinstance(journey, dict):
                self._owner_journey = {
                    vin: value
                    for vin, value in journey.items()
                    if isinstance(vin, str) and isinstance(value, dict)
                }
            if isinstance(pulled, dict):
                self._owner_journey_pulled_at = {
                    vin: ts
                    for vin, ts in pulled.items()
                    if isinstance(vin, str) and isinstance(ts, str)
                }
        routes_stored = await self._owner_routes_store.async_load()
        if isinstance(routes_stored, dict):
            routes = routes_stored.get("routes")
            last = routes_stored.get("last")
            if isinstance(routes, dict):
                # Re-key from each route's own (report time, trip id): routes
                # stored before 20261221 were keyed by trip id alone, which
                # collides across days. Every stored route carries both
                # fields, so this is lossless.
                self._owner_routes = {}
                for vin, by_trip in routes.items():
                    if not isinstance(vin, str) or not isinstance(by_trip, dict):
                        continue
                    rekeyed: dict[str, dict] = {}
                    for old_key, route in by_trip.items():
                        if not isinstance(route, dict):
                            continue
                        if route.get("trip_id") is not None and (
                            route.get("trip_report_time") is not None
                        ):
                            key = route_key(
                                route["trip_id"], route["trip_report_time"]
                            )
                        else:
                            key = str(old_key)
                        rekeyed[key] = route
                    self._owner_routes[vin] = rekeyed
            if isinstance(last, dict):
                self._owner_last_trip = {
                    vin: tid
                    for vin, tid in last.items()
                    if isinstance(vin, str) and isinstance(tid, str)
                }
        # get_api_version() inspects installed package metadata on disk
        # (importlib.metadata), which performs blocking I/O. Resolve it once
        # here, off the event loop, and cache the result so entities can read
        # self.api_version synchronously from device_info.
        self.api_version = await self.hass.async_add_executor_job(
            get_api_version, self.client
        )

    async def _handle_daily_reset(self, now):
        await self.request_stats.async_reset_today()

    def get_vehicle_by_vin(self, vin: str) -> Vehicle | None:
        """Get a vehicle by VIN."""
        for vehicle in self.vehicles:
            if vehicle.vin == vin:
                return vehicle
        return None

    async def async_send_to_car(
        self,
        vin: str,
        latitude: float,
        longitude: float,
        name: str = "Destination",
        address: str = "",
    ) -> dict:
        """Push a navigation destination to the car (actuates it)."""
        from . import navigation
        from .heartbeat import send_heartbeat

        # Mark this account as an online device first, as the official app
        # does continuously. 10 Dec 2026: shared-account sends without it were
        # accepted and routed but never shown; the same send right after an
        # app/hb was shown on the head unit.
        heartbeat_result: dict | None = None
        if self.command_heartbeat:
            try:
                heartbeat_result = await self.hass.async_add_executor_job(
                    send_heartbeat, self.client, vin
                )
                self.record_heartbeat(heartbeat_result)
            except Exception as err:  # noqa: BLE001 - never block the send
                _LOGGER.debug("Zeekr heartbeat before send_to_car failed: %s", err)

        await self.request_stats.async_inc_request()
        resp = await self.hass.async_add_executor_job(
            navigation.send_to_car,
            self.client,
            vin,
            latitude,
            longitude,
            name,
            address,
        )
        if not navigation.is_ok(resp):
            _LOGGER.warning("Send to car failed for %s: %s", name, resp)
            raise HomeAssistantError(f"Send to car failed: {resp}")
        data = (resp.get("data") if isinstance(resp, dict) else None) or {}
        result = {
            "vin": vin,
            "name": data.get("poiName") or name,
            "latitude": data.get("lat", latitude),
            "longitude": data.get("lon", longitude),
            "message_id": data.get("msgId"),
            # Which head unit the cloud routed the destination to, and how it
            # recorded the sender. Returned so a "sent but not shown" report can
            # be checked without debug logging (which writes the bearer token).
            "device_id": data.get("deviceId"),
            "source": data.get("source"),
            "code": resp.get("code") if isinstance(resp, dict) else None,
            "heartbeat": heartbeat_result,
        }
        _LOGGER.info(
            "Sent destination %r to the car: message_id=%s device_id=%s source=%s",
            result["name"],
            result["message_id"],
            result["device_id"],
            result["source"],
        )
        return result

    def _owner_credentials(self) -> tuple[str, str] | None:
        """Return (username, password) for the owner account, if configured."""
        data = self.entry.data
        username = (data.get(CONF_OWNER_USERNAME) or "").strip()
        password = data.get(CONF_OWNER_PASSWORD) or ""
        if not username or not password:
            return None
        return username, password

    def has_owner_credentials(self) -> bool:
        """Whether owner-account credentials are configured for journey pulls."""
        return self._owner_credentials() is not None

    def _build_owner_client(self) -> ZeekrClient:
        """Construct a fresh, unauthenticated owner-account client.

        Reuses the exact ZeekrClient class the shared client is an instance of
        (local vs. installed package) and the same app-level secrets from the
        config entry; only the account username/password differ. Kept as a
        separate seam so tests can substitute a stub. Blocking — call via the
        executor.
        """
        creds = self._owner_credentials()
        if creds is None:
            raise HomeAssistantError(
                "Owner account credentials are not configured; set them in the "
                "integration options to pull the journey log."
            )
        owner_username, owner_password = creds
        data = self.entry.data
        client_cls = type(self.client)
        return client_cls(
            username=owner_username,
            password=owner_password,
            country_code=data.get(CONF_COUNTRY_CODE, ""),
            hmac_access_key=data.get(CONF_HMAC_ACCESS_KEY, ""),
            hmac_secret_key=data.get(CONF_HMAC_SECRET_KEY, ""),
            password_public_key=data.get(CONF_PASSWORD_PUBLIC_KEY, ""),
            prod_secret=data.get(CONF_PROD_SECRET, ""),
            vin_key=data.get(CONF_VIN_KEY, ""),
            vin_iv=data.get(CONF_VIN_IV, ""),
            logger=_LOGGER,
        )

    async def async_pull_owner_journey(self, vin: str | None = None) -> dict:
        """Pull the journey log via the owner account (one-shot, on demand).

        The trip/trail endpoint is owner-gated, so the shared account HA polls
        with is refused (079001). This logs in as the owner account — which
        bumps the owner's phone out of the Zeekr app (single session per
        account) — fetches the journey log for the requested VIN (or every
        known vehicle), stores it in a persistent per-VIN slot that overrides
        the shared account's empty journey log until the next pull, and updates
        the journey entities. The owner session is not retained.

        Returns a summary {vin: trip_count}. Raises HomeAssistantError if owner
        credentials are missing or the pull fails.
        """
        client = await self.hass.async_add_executor_job(self._build_owner_client)
        wanted = {vin} if vin else {v.vin for v in self.vehicles}

        def _pull_pages(vehicle) -> dict:
            """Fetch one vehicle's journey log, walking back for full history.

            The server ignores ``current_page`` (it returns the newest page
            every time — observed live: 50 of 320 trips), so page by time
            instead, as the library documents: after each page, move the
            window's ``end_time`` to just before the oldest trip seen and ask
            again. Rows are merged de-duplicated by (tripId, startTime). Stops
            on a page that adds nothing new, a short page, a window that does
            not move back, or MAX_JOURNEY_PAGES.
            """
            merged: dict = {}
            trips: list = []
            seen: set = set()
            total = 0
            end_time = 0  # 0 = now, for the first window
            for _ in range(MAX_JOURNEY_PAGES):
                resp = vehicle.get_journey_log(
                    page_size=JOURNEY_PAGE_SIZE,
                    days_back=JOURNEY_HISTORY_DAYS,
                    end_time=end_time,
                ) or {}
                if not merged:
                    merged = dict(resp)
                # Each window reports its own total; the first (widest) is
                # the best estimate of the whole history.
                total = max(total, _int_or_zero(resp.get("total")))
                rows = journey_trips(resp)
                new = [
                    t
                    for t in rows
                    if (t.get("tripId"), t.get("startTime")) not in seen
                ]
                for t in new:
                    seen.add((t.get("tripId"), t.get("startTime")))
                trips.extend(new)
                if not new or len(rows) < JOURNEY_PAGE_SIZE:
                    break
                starts = [
                    s
                    for s in (_int_or_zero(t.get("startTime")) for t in rows)
                    if s > 0
                ]
                if not starts:
                    break
                next_end = min(starts) - 1
                if end_time and next_end >= end_time:
                    break  # window did not move back; avoid looping
                end_time = next_end
            if trips:
                # Expose rows under both keys the sensors read, with the count.
                merged["data"] = trips
                merged["list"] = trips
                merged["total"] = total or len(trips)
            return merged

        def _pull() -> dict:
            client.login()
            results: dict[str, dict] = {}
            for vehicle in client.get_vehicle_list():
                if not wanted or vehicle.vin in wanted:
                    results[vehicle.vin] = _pull_pages(vehicle)
            return results

        try:
            await self.request_stats.async_inc_request()
            results = await self.hass.async_add_executor_job(_pull)
        except HomeAssistantError:
            raise
        except Exception as err:
            raise HomeAssistantError(
                f"Owner journey pull failed: {err}"
            ) from err

        if not results:
            raise HomeAssistantError(
                "Owner account returned no matching vehicle for the journey pull."
            )

        pulled_at = datetime.now(UTC).isoformat()
        summary: dict[str, int] = {}
        changed = False
        for pulled_vin, journey in results.items():
            rows = journey_trips(journey)
            if not rows and not journey.get("total"):
                # Empty / refused pull: keep any previously stored log rather
                # than wiping it, and report the stored count.
                summary[pulled_vin] = len(
                    journey_trips(self._owner_journey.get(pulled_vin))
                )
                continue
            self._owner_journey[pulled_vin] = journey
            self._owner_journey_pulled_at[pulled_vin] = pulled_at
            if self.data and pulled_vin in self.data:
                self.data[pulled_vin]["journeyLog"] = journey
                self.data[pulled_vin]["journeyLogOwnerPulledAt"] = pulled_at
            summary[pulled_vin] = len(rows)
            changed = True

        if changed:
            self._owner_journey_store.async_delay_save(
                self._owner_journey_snapshot, 1
            )
        self.async_update_listeners()
        self._notify_owner_pull(summary)
        return summary

    def _owner_journey_snapshot(self) -> dict:
        """Serializable snapshot of the owner journey slots for persistence."""
        return {
            "journey": self._owner_journey,
            "pulled_at": self._owner_journey_pulled_at,
        }

    @staticmethod
    def _route_payload(
        raw: object, trip_id: int, trip_report_time: int
    ) -> dict | None:
        """Build a stored-route dict from a raw trackpoints response, or None."""
        points = normalize_route(raw)
        if not points:
            return None
        return {
            "trip_id": trip_id,
            "trip_report_time": trip_report_time,
            "points": points,
            "count": len(points),
            "pulled_at": datetime.now(UTC).isoformat(),
            "geojson": to_geojson(points),
        }

    def _store_route(self, vin: str, route: dict) -> None:
        """Cache a route under (report time, trip id); mark it the latest."""
        trip_key = route_key(route["trip_id"], route["trip_report_time"])
        self._owner_routes.setdefault(vin, {})[trip_key] = route
        self._owner_last_trip[vin] = trip_key

    async def async_pull_owner_trackpoints(
        self, vin: str, trip_id: int, trip_report_time: int
    ) -> dict:
        """Pull one trip's GPS route via the owner account (one-shot).

        Owner-gated like the journey log, so this logs in as the owner account
        — bumping the owner's phone — fetches the trip's trackpoints, caches the
        route under its trip id (persisted), and updates the route sensors. The
        owner session is not retained. Returns {vin, trip_id, points, geojson}.
        """
        client = await self.hass.async_add_executor_job(self._build_owner_client)

        def _pull() -> object:
            client.login()
            for vehicle in client.get_vehicle_list():
                if vehicle.vin == vin:
                    return vehicle.get_trip_trackpoints(
                        trip_report_time, trip_id
                    )
            return None

        try:
            await self.request_stats.async_inc_request()
            raw = await self.hass.async_add_executor_job(_pull)
        except HomeAssistantError:
            raise
        except Exception as err:
            raise HomeAssistantError(
                f"Owner trackpoint pull failed: {err}"
            ) from err

        route = self._route_payload(raw, trip_id, trip_report_time)
        if route is None:
            raise HomeAssistantError(
                "No trackpoints returned for the requested trip "
                f"(VIN {vin}, trip {trip_id})."
            )
        self._store_route(vin, route)
        self._owner_routes_store.async_delay_save(
            self._owner_routes_snapshot, 1
        )
        self.async_update_listeners()
        self._notify_owner_route(vin, 1, route["count"])
        return {
            "vin": vin,
            "trip_id": trip_id,
            "points": route["count"],
            "geojson": route["geojson"],
        }

    async def async_pull_owner_routes(
        self, vin: str, limit: int | None = None, refetch: bool = False
    ) -> dict:
        """Batch-pull routes for the stored trips in ONE owner session.

        Logs in as the owner account once (one phone bump), then fetches
        trackpoints for each trip in the journey history, caching every route
        by trip id. Already-cached trips are skipped unless ``refetch``; a
        ``limit`` caps how many of the most recent uncached trips to fetch.
        Returns {vin, fetched, failed, cached_total}.
        """
        trips = journey_trips(self._owner_journey.get(vin))
        ordered = sorted(
            (
                t
                for t in trips
                if isinstance(t, dict)
                and t.get("tripId") is not None
                and t.get("reportTime") is not None
            ),
            key=lambda t: t.get("startTime") or 0,
            reverse=True,
        )
        have = set(self._owner_routes.get(vin, {}))
        targets = [
            (t["tripId"], t["reportTime"])
            for t in ordered
            if refetch or route_key(t["tripId"], t["reportTime"]) not in have
        ]
        if limit is not None:
            targets = targets[:limit]
        if not targets:
            return {
                "vin": vin,
                "fetched": 0,
                "failed": 0,
                "cached_total": len(have),
            }

        client = await self.hass.async_add_executor_job(self._build_owner_client)

        def _pull_all() -> tuple[dict, int]:
            client.login()
            vehicle = None
            for veh in client.get_vehicle_list():
                if veh.vin == vin:
                    vehicle = veh
                    break
            if vehicle is None:
                return {}, 0
            out: dict[str, dict] = {}
            failed = 0
            for trip_id, report_time in targets:
                try:
                    raw = vehicle.get_trip_trackpoints(report_time, trip_id)
                except Exception:  # noqa: BLE001 - count and keep going
                    failed += 1
                    continue
                payload = self._route_payload(raw, trip_id, report_time)
                if payload is None:
                    failed += 1
                    continue
                out[route_key(trip_id, report_time)] = payload
            return out, failed

        try:
            await self.request_stats.async_inc_request()
            routes, failed = await self.hass.async_add_executor_job(_pull_all)
        except HomeAssistantError:
            raise
        except Exception as err:
            raise HomeAssistantError(
                f"Owner routes pull failed: {err}"
            ) from err

        for route in routes.values():
            self._store_route(vin, route)
        if routes:
            self._owner_routes_store.async_delay_save(
                self._owner_routes_snapshot, 1
            )
            self.async_update_listeners()
        cached_total = len(self._owner_routes.get(vin, {}))
        self._notify_owner_route(vin, len(routes), None)
        return {
            "vin": vin,
            "fetched": len(routes),
            "failed": failed,
            "cached_total": cached_total,
        }

    def _owner_routes_snapshot(self) -> dict:
        """Serializable snapshot of cached routes for persistence."""
        return {
            "routes": self._owner_routes,
            "last": self._owner_last_trip,
        }

    def cached_route(
        self, vin: str, trip_id: object, trip_report_time: object = None
    ) -> dict | None:
        """A cached route for a VIN + trip.

        Pass ``trip_report_time`` to get exactly that trip (trip ids repeat
        across days). Without it, the most recent route with that trip id is
        returned.
        """
        by_key = self._owner_routes.get(vin, {})
        if trip_report_time is not None:
            return by_key.get(route_key(trip_id, trip_report_time))
        matches = [
            r for r in by_key.values() if str(r.get("trip_id")) == str(trip_id)
        ]
        if not matches:
            return None
        return max(matches, key=lambda r: _int_or_zero(r.get("trip_report_time")))

    def cached_routes(self, vin: str) -> dict:
        """All cached routes for a VIN, keyed by route_key(trip, report)."""
        return dict(self._owner_routes.get(vin, {}))

    def last_route(self, vin: str) -> dict | None:
        """The most recently pulled route for a VIN, if any."""
        last = self._owner_last_trip.get(vin)
        if last is None:
            return None
        by_key = self._owner_routes.get(vin, {})
        if last in by_key:
            return by_key[last]
        # Pre-20261221 "last" values were a bare trip id.
        return self.cached_route(vin, last)

    def _notify_owner_route(
        self, vin: str, routes: int, points: int | None
    ) -> None:
        """Best-effort reminder after an owner route pull (phone signed out)."""
        what = f"a {points}-point route" if points is not None else (
            f"{routes} route(s)"
        )
        message = (
            f"Pulled {what} from the owner account. Your phone has been "
            "signed out of the Zeekr app — sign back in when needed."
        )
        try:
            persistent_notification.async_create(
                self.hass,
                message,
                title="Zeekr route pulled",
                notification_id=f"{DOMAIN}_owner_route_pull",
            )
        except Exception as err:  # noqa: BLE001 - notification is best-effort
            _LOGGER.debug("Could not create owner-route notification: %s", err)

    def _notify_owner_pull(self, summary: dict[str, int]) -> None:
        """Best-effort notification reminding the user to re-login their phone."""
        total = sum(summary.values())
        message = (
            f"Pulled {total} trip(s) from the owner account. Your phone has "
            "been signed out of the Zeekr app — sign back in when you need it. "
            "Home Assistant keeps using the shared account as usual."
        )
        try:
            persistent_notification.async_create(
                self.hass,
                message,
                title="Zeekr journey log pulled",
                notification_id=f"{DOMAIN}_owner_journey_pull",
            )
        except Exception as err:  # noqa: BLE001 - notification is best-effort
            _LOGGER.debug("Could not create owner-pull notification: %s", err)

    def _cache_vtm_status(self, vin: str, status: object) -> None:
        """Remember controls across partial off responses and HA restarts."""
        cached = _cacheable_vtm_status(status)
        if cached is None or self._vtm_cache.get(vin) == cached:
            return
        self._vtm_cache[vin] = cached
        self._vtm_store.async_delay_save(lambda: self._vtm_cache, 1)

    async def _reclaim_session(self) -> None:
        """Re-login to reclaim a session a login elsewhere bumped (079021).

        Serialized and rate-limited: several vehicles failing in the same poll,
        or another client repeatedly grabbing the account, trigger at most one
        re-login per RECLAIM_COOLDOWN_SECONDS. Reclaiming will in turn bump
        whatever took the session, which is intended — HA takes its session
        back rather than silently going unavailable.
        """
        async with self._reclaim_lock:
            now = monotonic()
            if now - self._last_reclaim < RECLAIM_COOLDOWN_SECONDS:
                # A very recent reclaim already refreshed the shared session;
                # the caller's retry can reuse it without logging in again.
                return
            self._last_reclaim = now
            _LOGGER.warning(
                "Session was taken over by a login elsewhere (%s); re-logging "
                "in to reclaim it",
                SESSION_BUMPED_CODE,
            )
            await self.hass.async_add_executor_job(
                lambda: self.client.login(relogin=True)
            )

    async def _fetch_primary_status(self, vehicle: Vehicle) -> dict:
        """Fetch primary status, reclaiming a bumped session once on 079021.

        The single-session cloud bumps our token whenever the same account logs
        in elsewhere (the phone app, another HA instance, a diagnostic run), so
        the next poll fails with 079021. Without recovery every entity goes
        unavailable until some later poll happens to find the session free. On
        that specific error we re-login to reclaim the session and retry once;
        any other error, or a still-failing retry, propagates to the caller's
        carry-forward/stale handling unchanged.
        """
        await self.request_stats.async_inc_request()
        try:
            return await self.hass.async_add_executor_job(vehicle.get_status)
        except Exception as err:
            if not _is_session_bumped(err):
                raise
            await self._reclaim_session()
            await self.request_stats.async_inc_request()
            return await self.hass.async_add_executor_job(vehicle.get_status)

    async def _async_update_vehicle(self, vehicle: Vehicle) -> tuple[str, dict] | None:
        """Fetch data for a single vehicle."""
        try:
            vehicle_data = await self._fetch_primary_status(vehicle)
        except Exception as charge_err:  # noqa: BLE001 - any fetch failure carries data forward
            # Carry forward the last-known data instead of dropping the vehicle.
            # A failed primary-status fetch (cloud briefly unreachable, or the
            # car asleep) would otherwise flip every entity to "unknown" until
            # the next successful poll. This is bounded: after MAX_STALE_UPDATES
            # consecutive failures we stop holding values and return None, so a
            # sustained outage still surfaces (entities go unavailable) rather
            # than the integration silently serving stale data forever.
            last_known = (self.data or {}).get(vehicle.vin)
            stale_count = self._stale_count.get(vehicle.vin, 0) + 1
            if last_known is not None and stale_count <= MAX_STALE_UPDATES:
                self._stale_count[vehicle.vin] = stale_count
                _LOGGER.warning(
                    "Status fetch failed for %s (%s); serving last-known (stale) "
                    "data [%d/%d]",
                    vehicle.vin,
                    charge_err,
                    stale_count,
                    MAX_STALE_UPDATES,
                )
                return vehicle.vin, last_known
            if last_known is not None:
                _LOGGER.error(
                    "Status fetch failed for %s (%s); giving up after %d stale "
                    "updates, vehicle will go unavailable",
                    vehicle.vin,
                    charge_err,
                    MAX_STALE_UPDATES,
                )
            else:
                _LOGGER.error(
                    "Error fetching status for %s: %s", vehicle.vin, charge_err
                )
            return None

        # Primary status fetch succeeded — clear any stale streak for this VIN.
        self._stale_count.pop(vehicle.vin, None)

        now = monotonic()
        if not self.poll_planner.needs_full_poll(vehicle.vin, vehicle_data, now):
            _LOGGER.debug(
                "%s is in deep sleep and unplugged; skipping secondary endpoints",
                vehicle.vin,
            )
            vehicle_data = self._carry_forward_secondary(vehicle.vin, vehicle_data)
            drain = self._drain.update(vehicle.vin, vehicle_data, time())
            if drain is not None:
                vehicle_data["parkedDrain"] = drain
            return vehicle.vin, vehicle_data
        self.poll_planner.mark_full(vehicle.vin, now)

        # Define parallel tasks
        async def fetch_remote_control_state():
            try:
                await self.request_stats.async_inc_request()
                return await self.hass.async_add_executor_job(
                    vehicle.get_remote_control_state
                )
            except Exception as e:  # noqa: BLE001 - optional fetch, degrade to None
                _LOGGER.debug("Error fetching remote control status for %s: %s", vehicle.vin, e)
                return None

        async def fetch_charging_status():
            try:
                await self.request_stats.async_inc_request()
                return await self.hass.async_add_executor_job(
                    vehicle.get_charging_status
                )
            except Exception as e:  # noqa: BLE001 - optional fetch, degrade to None
                _LOGGER.debug("Error fetching charging status for %s: %s", vehicle.vin, e)
                return None

        async def fetch_charging_limit():
            try:
                await self.request_stats.async_inc_request()
                return await self.hass.async_add_executor_job(
                    vehicle.get_charging_limit
                )
            except Exception as e:  # noqa: BLE001 - optional fetch, degrade to None
                _LOGGER.debug("Error fetching charging limit for %s: %s", vehicle.vin, e)
                return None

        async def fetch_charge_plan():
            try:
                await self.request_stats.async_inc_request()
                return await self.hass.async_add_executor_job(
                    vehicle.get_charge_plan
                )
            except Exception as e:  # noqa: BLE001 - optional fetch, degrade to None
                _LOGGER.debug("Error fetching charge plan for %s: %s", vehicle.vin, e)
                return None

        async def fetch_travel_plan():
            try:
                await self.request_stats.async_inc_request()
                return await self.hass.async_add_executor_job(
                    vehicle.get_travel_plan
                )
            except Exception as e:  # noqa: BLE001 - optional fetch, degrade to None
                _LOGGER.debug("Error fetching travel plan for %s: %s", vehicle.vin, e)
                return None

        async def fetch_journey_log():
            if not hasattr(vehicle, "get_journey_log"):
                return None
            try:
                await self.request_stats.async_inc_request()
                return await self.hass.async_add_executor_job(
                    lambda: vehicle.get_journey_log(page_size=50)
                )
            except Exception as e:  # noqa: BLE001 - optional fetch, degrade to None
                _LOGGER.debug("Error fetching journey log for %s: %s", vehicle.vin, e)
                return None

        async def fetch_vtm_status():
            if (
                self._vtm_support.get(vehicle.vin) is False
                or not hasattr(vehicle, "get_vtm_status")
            ):
                return None
            try:
                await self.request_stats.async_inc_request()
                value = await self.hass.async_add_executor_job(
                    vehicle.get_vtm_status
                )
            except Exception as e:  # noqa: BLE001 - optional fetch, degrade to None
                self._vtm_unusable_count.pop(vehicle.vin, None)
                _LOGGER.debug("Error fetching VTM status for %s: %s", vehicle.vin, e)
                return None

            value = _merge_vtm_off_status(
                value,
                self._last_secondary.get(vehicle.vin, {}).get("vtmStatus")
                or self._vtm_cache.get(vehicle.vin),
            )
            if _apply_vtm_pending(
                self._vtm_pending, vehicle.vin, value
            ) is not None:
                self._vtm_support[vehicle.vin] = True
                self._vtm_unusable_count.pop(vehicle.vin, None)
                self._cache_vtm_status(vehicle.vin, value)
                return value
            if isinstance(value, dict) and value.get("activeStatus") == "0":
                self._vtm_unusable_count.pop(vehicle.vin, None)
                return None
            if vehicle.vin not in self._vtm_support:
                count = self._vtm_unusable_count.get(vehicle.vin, 0) + 1
                if count >= MAX_STALE_UPDATES:
                    self._vtm_support[vehicle.vin] = False
                    self._vtm_unusable_count.pop(vehicle.vin, None)
                else:
                    self._vtm_unusable_count[vehicle.vin] = count
            return None

        # Execute parallel tasks
        results = await asyncio.gather(
            fetch_remote_control_state(),
            fetch_charging_status(),
            fetch_charging_limit(),
            fetch_charge_plan(),
            fetch_travel_plan(),
            fetch_journey_log(),
            fetch_vtm_status(),
            return_exceptions=True
        )

        (
            remote_state,
            charging_status,
            charging_limit,
            charge_plan,
            travel_plan,
            journey_log,
            vtm_status,
        ) = results

        # Process results. Each secondary fetch is best-effort, so a single bad
        # response would otherwise leave its key out of this poll's data and
        # flip every entity reading it to unknown (or 0) until the next good
        # poll. The journey log endpoint does this every few minutes on a parked
        # car, making its six sensors flap constantly. Hold the last-known value
        # instead, bounded per endpoint by the same MAX_STALE_UPDATES budget the
        # primary status fetch uses so a dead endpoint still surfaces.
        remote_state = self._fresh_or_last_known(
            vehicle.vin, "remoteControlState", _payload(remote_state, dict)
        )
        charging_status = self._fresh_or_last_known(
            vehicle.vin, "chargingStatus", _payload(charging_status, dict)
        )
        charging_limit = self._fresh_or_last_known(
            vehicle.vin, "chargingLimit", _payload(charging_limit, dict)
        )
        charge_plan = self._fresh_or_last_known(
            vehicle.vin, "chargePlan", _payload(charge_plan, dict)
        )
        travel_plan = self._fresh_or_last_known(
            vehicle.vin, "travelPlan", _payload(travel_plan, dict)
        )
        journey_log = self._fresh_or_last_known(
            vehicle.vin, "journeyLog", _payload(journey_log, (list, dict))
        )
        if self._vtm_support.get(vehicle.vin):
            vtm_status = self._fresh_or_last_known(
                vehicle.vin, "vtmStatus", _payload(vtm_status, dict)
            )

        if remote_state:
            vehicle_data.setdefault("additionalVehicleStatus", {})[
                "remoteControlState"
            ] = remote_state

        if charging_status:
            vehicle_data.setdefault("chargingStatus", {}).update(charging_status)

        if charging_limit:
            vehicle_data["chargingLimit"] = charging_limit

        if charge_plan:
            vehicle_data["chargePlan"] = charge_plan

        if travel_plan:
            vehicle_data["travelPlan"] = travel_plan

        if journey_log:
            vehicle_data["journeyLog"] = journey_log

        # A manual owner-account pull overrides the shared account's journey
        # log, which is auth-refused (079001) for non-owner accounts. It
        # persists until the next pull rather than expiring with the
        # MAX_STALE_UPDATES budget above.
        owner_journey = self._owner_journey.get(vehicle.vin)
        if owner_journey:
            vehicle_data["journeyLog"] = owner_journey
            vehicle_data["journeyLogOwnerPulledAt"] = (
                self._owner_journey_pulled_at.get(vehicle.vin)
            )

        if vtm_status:
            vehicle_data["vtmStatus"] = vtm_status

        vehicle_data.update(await self._async_slow_extras(vehicle.vin))
        drain = self._drain.update(vehicle.vin, vehicle_data, time())
        if drain is not None:
            vehicle_data["parkedDrain"] = drain
        self._fire_mode_events(vehicle.vin, remote_state)
        self._fire_message_events(vehicle.vin, vehicle_data.get("messageInbox"))

        return vehicle.vin, vehicle_data

    def _carry_forward_secondary(self, vin: str, vehicle_data: dict) -> dict:
        """Fill a status-only poll with everything else from the last snapshot.

        Uses the previous coordinator data (not _last_secondary) so optimistic
        values written by entities after a command, the owner journey and the
        slow extras are all kept. Fresh status fields always win.
        """
        previous = (self.data or {}).get(vin) or {}
        for key, value in previous.items():
            if key not in vehicle_data:
                vehicle_data[key] = value
        if isinstance(previous.get("chargingStatus"), dict):
            vehicle_data["chargingStatus"] = {
                **previous["chargingStatus"],
                **(vehicle_data.get("chargingStatus") or {}),
            }
        remote_state = (previous.get("additionalVehicleStatus") or {}).get(
            "remoteControlState"
        )
        if remote_state is not None:
            vehicle_data.setdefault("additionalVehicleStatus", {}).setdefault(
                "remoteControlState", remote_state
            )
        return vehicle_data

    def request_full_poll(self, vin: str) -> None:
        """Make the next poll of this VIN fetch every endpoint."""
        self.poll_planner.request_full(vin)

    def record_heartbeat(self, result: dict) -> None:
        """Keep the last app/hb outcome (shown in diagnostics)."""
        self.last_heartbeat = {**result, "at": datetime.now(UTC).isoformat()}

    def _apply_polling_interval(self, data: dict[str, dict]) -> None:
        """Switch between the driving and normal interval for the next poll.

        DataUpdateCoordinator schedules the next refresh from update_interval
        after each update, so a change here applies to the very next poll.
        """
        interval = self.poll_planner.next_interval(list(data.values()))
        if interval != getattr(self, "update_interval", None):
            _LOGGER.debug("Zeekr polling interval -> %s", interval)
            self.update_interval = interval

    def _fire_mode_events(self, vin: str, remote_state) -> None:
        """Fire zeekr_ev_mode_event when a remoteControlState *EventId changes.

        Each mode (sentry, camping, car wash, visitor, panic alarm, parking
        comfort, ...) carries an ``<x>EventId`` that changes whenever the car
        reports a new event for it. The first poll only records the ids, so a
        restart does not replay old events.
        """
        if not isinstance(remote_state, dict):
            return
        current = {
            k: str(v) for k, v in remote_state.items()
            if k.endswith("EventId") and v not in (None, "")
        }
        previous = self._mode_event_ids.get(vin)
        self._mode_event_ids[vin] = {**(previous or {}), **current}
        if previous is None:
            return
        for key, event_id in current.items():
            if previous.get(key) == event_id:
                continue
            self.hass.bus.async_fire(
                f"{DOMAIN}_mode_event",
                {
                    "vin": vin,
                    "event": key[: -len("EventId")],
                    "event_id": event_id,
                    "state": remote_state,
                },
            )

    def _fire_message_events(self, vin: str, inbox) -> None:
        """Fire zeekr_ev_message for each new VEHICLE notice in the inbox.

        Messages carry a monotonically increasing id. The first poll records
        the highest id and fires nothing (so a restart does not replay the
        backlog); later polls fire an event per message above that id, oldest
        first, and advance the high-water mark.
        """
        if not isinstance(inbox, dict):
            return
        messages = [m for m in (inbox.get("messages") or [])
                    if isinstance(m, dict) and isinstance(m.get("id"), int)]
        if not messages:
            return
        highest = max(m["id"] for m in messages)
        previous = self._seen_message_id.get(vin)
        self._seen_message_id[vin] = (highest if previous is None
                                      else max(previous, highest))
        if previous is None:
            return
        new = sorted((m for m in messages if m["id"] > previous),
                     key=lambda m: m["id"])
        for m in new:
            self.hass.bus.async_fire(
                f"{DOMAIN}_message",
                {
                    "vin": vin,
                    "subtype": m.get("subtype"),
                    "title": m.get("title"),
                    "detail": m.get("detail"),
                    "code": m.get("code"),
                    "title_code": m.get("titleCode"),
                    "time": m["time"].isoformat() if m.get("time") else None,
                },
            )

    async def _async_slow_extras(self, vin: str) -> dict[str, object]:
        """Extra endpoints from extras.EXTRA_FETCHES, each on its own cadence.

        Slow ones (data usage, share info, V2L limit) change over hours, so
        they are fetched at most every SLOW_FETCH_INTERVAL; live ones (power
        mode, seat heating) every poll. A failed fetch keeps the previous value
        for one more interval (so a blip doesn't blank the sensors) and is not
        retried until the interval passes again, so an endpoint that refuses
        this account (e.g. share info on an owner account) costs one request
        per interval.
        """
        out: dict[str, object] = {}
        now = monotonic()
        cache = self._slow_cache.setdefault(vin, {})
        for name, fetch_name, every in extras.EXTRA_FETCHES:
            fetch = getattr(extras, fetch_name)
            interval = every.total_seconds()
            cached = cache.get(name)
            if cached is None or now - cached[0] >= interval:
                try:
                    await self.request_stats.async_inc_request()
                    value = await self.hass.async_add_executor_job(
                        fetch, self.client, vin
                    )
                except Exception as e:  # noqa: BLE001 - best-effort extra
                    _LOGGER.debug("Error fetching %s for %s: %s", name, vin, e)
                    value = None
                if value is not None:
                    cached = (now, value, False)
                elif cached is not None and not cached[2] and cached[1] is not None:
                    cached = (now, cached[1], True)
                else:
                    cached = (now, None, False)
                cache[name] = cached
            if cached[1] is not None:
                out[name] = cached[1]
        return out

    def _fresh_or_last_known(self, vin: str, name: str, value: object | None):
        """Return this poll's payload, or the last-known one if it came up empty.

        Carry-forward is bounded per (VIN, endpoint): after MAX_STALE_UPDATES
        consecutive empty polls we stop holding the value, so an endpoint that
        genuinely went away still drops out instead of being served forever.
        """
        key = (vin, name)
        if value is not None:
            self._last_secondary.setdefault(vin, {})[name] = value
            self._secondary_stale_count.pop(key, None)
            return value

        previous = self._last_secondary.get(vin, {}).get(name)
        if previous is None:
            return None

        stale_count = self._secondary_stale_count.get(key, 0) + 1
        if stale_count > MAX_STALE_UPDATES:
            _LOGGER.warning(
                "%s fetch for %s has returned no data for %d consecutive polls; "
                "dropping it rather than serving stale data",
                name,
                vin,
                stale_count - 1,
            )
            self._last_secondary.get(vin, {}).pop(name, None)
            self._secondary_stale_count.pop(key, None)
            return None

        self._secondary_stale_count[key] = stale_count
        _LOGGER.debug(
            "%s fetch for %s returned no data; serving last-known value [%d/%d]",
            name,
            vin,
            stale_count,
            MAX_STALE_UPDATES,
        )
        return previous

    async def _async_update_data(self) -> dict[str, dict]:
        """Fetch data from API endpoint."""
        acquired_vtm_locks: list[asyncio.Lock] = []
        try:
            # Refresh vehicle list if empty (first run)
            if not self.vehicles:
                await self.request_stats.async_inc_request()
                self.vehicles = await self.hass.async_add_executor_job(
                    self.client.get_vehicle_list
                )

            # Keep writes out until the complete poll snapshot is ready to publish.
            for vehicle in self.vehicles:
                lock = self.vtm_locks.setdefault(vehicle.vin, asyncio.Lock())
                await lock.acquire()
                acquired_vtm_locks.append(lock)

            # Update all vehicles in parallel
            tasks = [self._async_update_vehicle(vehicle) for vehicle in self.vehicles]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            data = {}
            for result in results:
                if isinstance(result, BaseException):
                    _LOGGER.error("Error updating vehicle: %s", result)
                    continue
                if result:
                    vin, vehicle_data = result
                    data[vin] = vehicle_data

            # Update latest poll time on every automatic poll
            self.latest_poll_time = datetime.now().isoformat()
            self._apply_polling_interval(data)

        except Exception as err:
            raise UpdateFailed(f"Error communicating with API: {err}") from err
        else:
            self.data = data
            return data
        finally:
            for lock in reversed(acquired_vtm_locks):
                lock.release()

    async def async_inc_invoke(self):
        # Every command passes through here just before it is sent: keep the
        # next polls full so its result shows up despite smart polling.
        self.poll_planner.note_command(monotonic())
        await self.request_stats.async_inc_invoke()
