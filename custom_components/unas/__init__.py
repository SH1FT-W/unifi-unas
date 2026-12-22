"""UNAS: UniFi NAS (UNAS 2, UNAS Pro …) locally through UniFi OS and UniFi Drive."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import aiohttp
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME, CONF_VERIFY_SSL, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_create_clientsession, async_get_clientsession
from homeassistant.util.ssl import get_default_no_verify_context

from .api import UnasClient, UnasError
from .catalog import async_remove_catalog
from .const import CONF_FINGERPRINT, DOMAIN
from .coordinator import UnasConfigEntry, UnasCoordinator, cert_issue_id, delete_pool_issues
from .entity import device_info_fields, disk_identifier, entry_key, unas_device_info

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.LIGHT,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.TIME,
    Platform.UPDATE,
]


def create_client(
    hass: HomeAssistant, data: Mapping[str, Any], *, verify_ssl: bool = False, auto_cleanup: bool = False
) -> UnasClient:
    # Self-signed certificate: by default no CA check, only the remembered certificate (fingerprint in entry.data);
    # with the option "verify certificate" the normal CA check.
    # Each client gets its own session without a cookie jar: HA's shared session would keep the TOKEN cookie of a
    # login for host names and send it along, so another login on the same host (config flow, reauth, reconfigure)
    # would swap the session of a running entry (HACS review hacs/default#13228).
    # The entry setup passes auto_cleanup=True: HA then detaches the session when the entry unloads (also after a
    # failed setup). Everywhere else (config flow) call client.detach() when done; HA replaces close() of these
    # sessions with a warning.
    session = async_create_clientsession(
        hass, verify_ssl=verify_ssl, auto_cleanup=auto_cleanup, cookie_jar=aiohttp.DummyCookieJar()
    )
    try:
        return UnasClient(
            session,
            data[CONF_HOST],
            data[CONF_USERNAME],
            data[CONF_PASSWORD],
            verify_ssl=verify_ssl,
            fingerprint=data.get(CONF_FINGERPRINT),
            owns_session=True,
        )
    except Exception:
        session.detach()  # e.g. a broken fingerprint in entry.data
        raise


async def async_read_fingerprint(hass: HomeAssistant, host: str) -> str:
    """Fingerprint of the certificate the UNAS presents right now (to remember at setup or in the repair)."""
    client = UnasClient(async_get_clientsession(hass, verify_ssl=False), host, "", "")
    return await client.certificate_fingerprint(get_default_no_verify_context())


def verify_ssl_option(entry: UnasConfigEntry) -> bool:
    return bool(entry.options.get(CONF_VERIFY_SSL, False))


async def async_setup_entry(hass: HomeAssistant, entry: UnasConfigEntry) -> bool:
    verify_ssl = verify_ssl_option(entry)
    if not verify_ssl and not entry.data.get(CONF_FINGERPRINT):
        # Entries from before pinning: remember the certificate once now
        try:
            fingerprint = await async_read_fingerprint(hass, entry.data[CONF_HOST])
        except UnasError as err:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN, translation_key="unreachable", translation_placeholders={"error": str(err)}
            ) from err
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_FINGERPRINT: fingerprint})
    client = create_client(hass, entry.data, verify_ssl=verify_ssl, auto_cleanup=True)
    # Made in the entry setup: HA detaches the session when the entry unloads (also after a failed setup)
    coordinator = UnasCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, **device_info_fields(unas_device_info(coordinator))
    )
    coordinator.device_id = device.id

    @callback
    def _update_firmware() -> None:
        # The device page follows a UniFi OS update without a reload (no change, no write)
        if firmware := coordinator.data.system.firmware:
            dr.async_get(hass).async_update_device(device.id, sw_version=firmware)

    entry.async_on_unload(coordinator.async_add_listener(_update_firmware))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # The product picture comes from the internet; startup does not wait for it
    entry.async_create_background_task(hass, coordinator.async_load_pictures(), "unas device picture")
    # No update listener: the options flow, config flows and the certificate repair each reload the entry once
    # themselves (a listener reloaded a second time, and HA 2026.12 logs flows that reload with one present).
    return True


async def async_unload_entry(hass: HomeAssistant, entry: UnasConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: UnasConfigEntry) -> None:
    """Removed UNAS: its repair notices would otherwise stay until Home Assistant restarts, the picture list forever."""
    delete_pool_issues(hass, entry)
    ir.async_delete_issue(hass, DOMAIN, cert_issue_id(entry))
    if not any(
        other.entry_id != entry.entry_id for other in hass.config_entries.async_entries(DOMAIN, include_ignore=False)
    ):
        await async_remove_catalog(hass)


async def async_remove_config_entry_device(hass: HomeAssistant, entry: UnasConfigEntry, device: dr.DeviceEntry) -> bool:
    """Removed disks may be deleted, the UNAS itself and installed disks may not."""
    key = entry_key(entry)
    present = {f"{key}_{disk_identifier(d)}" for d in entry.runtime_data.data.disks.values()}
    return not any(domain == DOMAIN and (ident == key or ident in present) for domain, ident in device.identifiers)
