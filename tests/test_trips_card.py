"""Tests for the bundled Trips card auto-registration."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

pytest.importorskip("homeassistant.components.frontend")
pytest.importorskip("homeassistant.components.panel_custom")

from custom_components.zeekr_ev import (  # noqa: E402
    DOMAIN,
    TRIPS_CARD_FILENAME,
    TRIPS_PANEL_URL_PATH,
    _async_register_trips_card,
)


@pytest.mark.asyncio
async def test_trips_card_registered_once_with_cache_busting_url():
    """The card is served and added as a frontend module exactly once."""
    hass = MagicMock()
    hass.data = {}
    hass.http.async_register_static_paths = AsyncMock()

    with patch(
        "homeassistant.components.frontend.add_extra_js_url"
    ) as add_js, patch(
        "homeassistant.components.panel_custom.async_register_panel",
        new=AsyncMock(),
    ) as reg_panel:
        await _async_register_trips_card(hass)
        await _async_register_trips_card(hass)

    hass.http.async_register_static_paths.assert_awaited_once()
    add_js.assert_called_once()
    url = add_js.call_args.args[1]
    assert url.startswith(f"/{DOMAIN}/{TRIPS_CARD_FILENAME}?v=")
    assert hass.data[f"{DOMAIN}_trips_card"] is True

    # The sidebar page reuses the same module URL, so the file loads once.
    reg_panel.assert_awaited_once()
    kwargs = reg_panel.await_args.kwargs
    assert kwargs["webcomponent_name"] == "zeekr-trips-panel"
    assert kwargs["frontend_url_path"] == TRIPS_PANEL_URL_PATH
    assert kwargs["sidebar_title"] == "Zeekr Trips"
    assert kwargs["module_url"] == url


@pytest.mark.asyncio
async def test_trips_page_failure_keeps_the_card():
    """If the sidebar page can't be registered, the card still is."""
    hass = MagicMock()
    hass.data = {}
    hass.http.async_register_static_paths = AsyncMock()

    with patch(
        "homeassistant.components.frontend.add_extra_js_url"
    ) as add_js, patch(
        "homeassistant.components.panel_custom.async_register_panel",
        new=AsyncMock(side_effect=RuntimeError("no panels")),
    ):
        await _async_register_trips_card(hass)

    add_js.assert_called_once()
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
