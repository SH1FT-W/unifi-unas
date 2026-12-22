"""UniFi-OS-Einstellungen der UNAS (Display, Status-LED, Nachtmodus), Produktbild und Erkennung per DHCP/ARP."""

from __future__ import annotations

import copy
from typing import Any

import aiohttp
from homeassistant.config_entries import SOURCE_DHCP
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker, AiohttpClientMockResponse
from yarl import URL

from custom_components.unas.catalog import CATALOG_URL
from custom_components.unas.const import DOMAIN

from .conftest import BASE, ENTRY_DATA, HOST, MAC, calls, fixture, mock_unas

DISPLAY = "light.unas_2_display"
LED = "light.unas_2_status_led"


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, title="UNAS 2", unique_id=MAC, data=ENTRY_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_display_led_night_mode(hass: HomeAssistant, setup: MockConfigEntry, unas: AiohttpClientMocker) -> None:
    display = hass.states.get(DISPLAY)
    # Keine Farbe (kein „Bezel“): Display mit Helligkeit, LED nur an/aus
    assert (
        display is not None and display.state == "on" and display.attributes["supported_color_modes"] == ["brightness"]
    )
    assert display.attributes["brightness"] == 204
    led = hass.states.get(LED)
    assert led is not None and led.state == "on" and led.attributes["supported_color_modes"] == ["onoff"]
    assert hass.states.get("time.unas_2_night_mode_start").state == "22:00:00"
    assert hass.states.get("time.unas_2_night_mode_end").state == "08:00:00"

    for service, entity_id, data in (
        ("light.turn_on", DISPLAY, {"brightness": 128}),
        ("light.turn_off", LED, {}),
        ("time.set_value", "time.unas_2_night_mode_end", {"time": "07:30:00"}),
    ):
        domain, name = service.split(".")
        await hass.services.async_call(domain, name, {ATTR_ENTITY_ID: entity_id, **data}, blocking=True)
    assert [body for body, _headers in calls(unas, "PATCH", "/api/system")] == [
        {"lcmSettings": {"enabled": True, "brightness": 50}},
        {"ledSettings": {"enabled": False}},
        {"nightMode": {"onMinute": 1320, "offMinute": 450}},
    ]


async def test_without_display(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Ohne Display und ohne Admin-Rechte (keine Einstellungen in /api/system): keine Entitäten dafür."""
    system = {k: v for k, v in fixture("system").items() if k not in ("lcmSettings", "ledSettings", "nightMode")}
    mock_unas(aioclient_mock, system=system)
    await _setup(hass)
    for entity_id in (DISPLAY, LED, "time.unas_2_night_mode_start"):
        assert hass.states.get(entity_id) is None


async def test_product_picture(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    catalog: dict[str, Any] = {
        "devices": [{"sysid": "ea62", "icon": {"id": "icon-unas2w", "resolutions": [[257, 257], [512, 512]]}}]
    }
    aioclient_mock.get(CATALOG_URL, json=catalog)
    mock_unas(aioclient_mock, clear=False)
    await _setup(hass)
    for entity_id in ("update.unas_2_unifi_os", "update.unas_2_unifi_drive"):
        assert hass.states.get(entity_id).attributes["entity_picture"].endswith("/icon-unas2w_257x257.png")


async def test_catalog_file_removed_with_the_last_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict[str, Any]
) -> None:
    catalog = {"devices": [{"sysid": "ea62", "icon": {"id": "icon-unas2w", "resolutions": [[257, 257]]}}]}
    aioclient_mock.get(CATALOG_URL, json=catalog)
    mock_unas(aioclient_mock, clear=False)
    entry = await _setup(hass)
    other = MockConfigEntry(domain=DOMAIN, title="UNAS Pro", unique_id="aa:bb:cc:dd:ee:00", data=ENTRY_DATA)
    other.add_to_hass(hass)
    assert f"{DOMAIN}.catalog" in hass_storage
    await hass.config_entries.async_remove(entry.entry_id)
    assert f"{DOMAIN}.catalog" in hass_storage  # still used by the other UNAS
    await hass.config_entries.async_remove(other.entry_id)
    assert f"{DOMAIN}.catalog" not in hass_storage


async def test_product_picture_offline(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(CATALOG_URL, exc=aiohttp.ClientConnectionError("offline"))
    mock_unas(aioclient_mock, clear=False)
    await _setup(hass)
    # Ohne Katalog bleibt das Logo der Integration
    assert "icon-" not in str(hass.states.get("update.unas_2_unifi_os").attributes.get("entity_picture"))


DHCP = DhcpServiceInfo(ip=HOST, hostname="aabbccddeeff", macaddress="aabbccddeeff")


async def test_dhcp_finds_renamed_unas(hass: HomeAssistant, unas: AiohttpClientMocker) -> None:
    """Umbenannt (mDNS heißt nicht mehr „UNAS-…“): die DHCP/ARP-Erkennung findet sie trotzdem."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_DHCP}, data=DHCP)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "zeroconf_confirm"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": "ha-user", "password": "geheim"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == MAC


@pytest.mark.parametrize("system", [{"hardware": {"shortname": "UDR7"}, "mac": "AABBCCDDEEFF"}, None])
async def test_dhcp_other_ubiquiti_device(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, system: Any
) -> None:
    """Router, Access Points und Switches haben dieselben MAC-Präfixe: sie werden still aussortiert."""
    if system is None:
        aioclient_mock.get(f"{BASE}/api/system", status=404)
    else:
        mock_unas(aioclient_mock, system=system)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_DHCP}, data=DHCP)
    assert result["reason"] == "not_unas"


async def test_dhcp_known_unas_updates_host(hass: HomeAssistant, unas: AiohttpClientMocker) -> None:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=MAC, data={**ENTRY_DATA, "host": "192.0.2.99"})
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_DHCP}, data=DHCP)
    assert result["reason"] == "already_configured"
    assert entry.data["host"] == HOST


def _stateful_system(unas: AiohttpClientMocker) -> dict[str, Any]:
    """/api/system keeps what is patched, like a real UNAS."""
    system = copy.deepcopy(fixture("system"))

    async def _get(method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        return AiohttpClientMockResponse(method, url, json=copy.deepcopy(system))

    async def _patch(method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        for key, values in data.items():
            system[key].update(values)
        return AiohttpClientMockResponse(method, url, json={})

    unas.clear_requests()
    unas.get(f"{BASE}/api/system", side_effect=_get)
    unas.patch(f"{BASE}/api/system", side_effect=_patch)
    mock_unas(unas, clear=False)
    return system


async def test_changes_in_a_row_show_at_once_and_keep_each_other(
    hass: HomeAssistant, setup: MockConfigEntry, unas: AiohttpClientMocker
) -> None:
    """Home Assistant polls again at most every 10 s after a command: values changed in a row must not jump back,
    and the second night mode time must not send the old first one (the UNAS takes both times together)."""
    system = _stateful_system(unas)
    for brightness in (128, 51):
        await hass.services.async_call(
            "light", "turn_on", {ATTR_ENTITY_ID: DISPLAY, "brightness": brightness}, blocking=True
        )
        assert hass.states.get(DISPLAY).attributes["brightness"] == brightness
    for entity_id, value in (("time.unas_2_night_mode_start", "23:00:00"), ("time.unas_2_night_mode_end", "06:00:00")):
        await hass.services.async_call("time", "set_value", {ATTR_ENTITY_ID: entity_id, "time": value}, blocking=True)
        assert hass.states.get(entity_id).state == value
    assert (system["nightMode"]["onMinute"], system["nightMode"]["offMinute"]) == (23 * 60, 6 * 60)


async def test_refused_change_is_not_shown(
    hass: HomeAssistant, setup: MockConfigEntry, unas: AiohttpClientMocker
) -> None:
    unas.clear_requests()
    unas.patch(f"{BASE}/api/system", status=403)
    mock_unas(unas, clear=False)
    with pytest.raises(HomeAssistantError, match="lacks the rights"):
        await hass.services.async_call("light", "turn_off", {ATTR_ENTITY_ID: LED}, blocking=True)
    assert hass.states.get(LED).state == "on"


async def test_device_shows_new_firmware_after_update(
    hass: HomeAssistant, setup: MockConfigEntry, unas: AiohttpClientMocker
) -> None:
    """The device page follows a UniFi OS update without a reload of the integration."""
    devices = dr.async_get(hass)
    device = devices.async_get_device_by_identifier((DOMAIN, MAC), setup.entry_id)
    assert device is not None and device.sw_version == "6.0.11"
    mock_unas(unas, device_info={**fixture("device_info"), "firmwareVersion": "6.1.0"})
    await setup.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert devices.async_get(device.id).sw_version == "6.1.0"
