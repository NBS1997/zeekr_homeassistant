"""Tests for the bundled Trips card auto-registration."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

pytest.importorskip("homeassistant.components.frontend")

from custom_components.zeekr_ev import (  # noqa: E402
    DOMAIN,
    TRIPS_CARD_FILENAME,
    _async_register_trips_card,
)


@pytest.mark.asyncio
async def test_trips_card_registered_once_with_cache_busting_url():
    """The card is served and added as a frontend module exactly once."""
    hass = MagicMock()
    hass.data = {}
    hass.http.async_register_static_paths = AsyncMock()

    with patch("homeassistant.components.frontend.add_extra_js_url") as add_js:
        await _async_register_trips_card(hass)
        await _async_register_trips_card(hass)

    hass.http.async_register_static_paths.assert_awaited_once()
    add_js.assert_called_once()
    url = add_js.call_args.args[1]
    assert url.startswith(f"/{DOMAIN}/{TRIPS_CARD_FILENAME}?v=")
    assert hass.data[f"{DOMAIN}_trips_card"] is True


@pytest.mark.asyncio
async def test_trips_card_registration_failure_is_swallowed():
    """A frontend/http failure never stops the integration from loading."""
    hass = MagicMock()
    hass.data = {}
    hass.http.async_register_static_paths = AsyncMock(
        side_effect=RuntimeError("http not ready")
    )

    await _async_register_trips_card(hass)

    assert f"{DOMAIN}_trips_card" not in hass.data
