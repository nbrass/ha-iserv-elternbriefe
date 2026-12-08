"""IServ Elternbriefe: parent letters of an IServ school server in Home Assistant."""

from __future__ import annotations

import aiohttp
from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.storage import Store

from .api import IServClient
from .const import DOMAIN, STORAGE_VERSION
from .coordinator import ElternbriefeConfigEntry, ElternbriefeCoordinator

PLATFORMS = [Platform.CALENDAR, Platform.SENSOR]


def create_client(hass: HomeAssistant, url: str, username: str, password: str) -> IServClient:
    """Create a client with its own cookie jar (the IServ session lives in cookies)."""
    session = async_create_clientsession(hass, cookie_jar=aiohttp.CookieJar())
    return IServClient(session, url, username, password)


async def async_setup_entry(hass: HomeAssistant, entry: ElternbriefeConfigEntry) -> bool:
    """Set up one IServ account."""
    client = create_client(
        hass, entry.data[CONF_URL], entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD]
    )
    coordinator = ElternbriefeCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ElternbriefeConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ElternbriefeConfigEntry) -> None:
    """Remove the remembered letters when the entry is deleted."""
    await Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}").async_remove()
