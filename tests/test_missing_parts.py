"""Models or Drive versions without one of the endpoints: only that part is left out."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.unas.const import DOMAIN

from .conftest import ENTRY_DATA, MAC, V2, mock_unas

PARTS = {
    "storage": (
        f"{V2}/storage",
        {
            "sensor.unas_2_storage_used",
            "sensor.unas_2_storage_status",
            "sensor.unas_2_data_scrubbing",
            "sensor.unas_2_disk_1_temperature",
            "binary_sensor.unas_2_storage_problem",
            "button.unas_2_start_data_scrubbing",
        },
    ),
    "drives": (f"{V2}/drives", {"sensor.unas_2_media_used"}),
    "network": (f"{V2}/systems/network-io", {"sensor.unas_2_network_receive", "sensor.unas_2_network_transmit"}),
    "fan": (f"{V2}/systems/fan-control", {"select.unas_2_fan_profile"}),
}
ALL = set().union(*(entities for _, entities in PARTS.values()))


def _without(mock: AiohttpClientMocker, part: str, status: int = 404) -> None:
    mock.clear_requests()
    mock.get(PARTS[part][0], status=status)
    mock_unas(mock, clear=False)


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, title="UNAS 2", unique_id=MAC, data=ENTRY_DATA)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _poll(hass: HomeAssistant, entry: Any) -> None:
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


@pytest.mark.parametrize("part", PARTS)
async def test_only_the_missing_part_is_left_out(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, part: str
) -> None:
    _without(aioclient_mock, part)
    with patch("custom_components.unas.api._LOGGER.info") as info:
        entry = await _setup(hass)
        await _poll(hass, entry)
    assert info.call_count == 1  # said once, not with every poll
    assert entry.state is ConfigEntryState.LOADED
    gone = PARTS[part][1]
    present = {entity_id for entity_id in ALL if hass.states.get(entity_id)}
    assert present == ALL - gone
    assert hass.states.get("sensor.unas_2_cpu_load").state != STATE_UNAVAILABLE


async def test_part_that_answers_later_gets_its_entities(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Home Assistant started while Drive was still starting."""
    _without(aioclient_mock, "storage")
    entry = await _setup(hass)
    mock_unas(aioclient_mock)
    await _poll(hass, entry)
    assert {entity_id for entity_id in ALL if hass.states.get(entity_id)} == ALL


async def test_known_part_does_not_vanish(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """A 404 from a part that has answered before is an outage: unavailable, as before, not "no storage"."""
    mock_unas(aioclient_mock)
    entry = await _setup(hass)
    _without(aioclient_mock, "storage")
    await _poll(hass, entry)
    assert not entry.runtime_data.last_update_success
    assert hass.states.get("sensor.unas_2_storage_used").state == STATE_UNAVAILABLE
    mock_unas(aioclient_mock)
    await _poll(hass, entry)
    assert hass.states.get("sensor.unas_2_storage_used").state != STATE_UNAVAILABLE


async def test_other_errors_still_fail_the_setup(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    _without(aioclient_mock, "fan", status=500)
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_form_accepts_unas_without_fan_control(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    _without(aioclient_mock, "fan")
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], ENTRY_DATA)
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
