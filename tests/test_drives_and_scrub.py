"""Drive drives renamed or deleted in UniFi Drive, and data scrubbing over all storage pools."""

from __future__ import annotations

import copy
from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.unas.sensor import DRIVE_GONE_AFTER

from .conftest import POOL_ID, V2, calls, fixture, mock_unas

TIME_MACHINE = "sensor.unas_2_timemachine_used"
TIME_MACHINE_ID = "04145243-2ff2-4f14-98ca-0e67e9596ba4"
POOL2_ID = "0d6b3c1e-2f57-4a8e-9c41-7b1f2e3d4c5a"


async def _tick(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


def _drives(*, without: str | None = None, rename: tuple[str, str] | None = None) -> dict[str, Any]:
    drives = copy.deepcopy(fixture("drives"))
    drives["drives"] = [d for d in drives["drives"] if d["id"] != without]
    for drive in drives["drives"]:
        if rename and drive["id"] == rename[0]:
            drive["name"] = rename[1]
    return drives


def _registered(hass: HomeAssistant, entity_id: str) -> bool:
    return er.async_get(hass).async_get(entity_id) is not None


async def test_renamed_drive_takes_new_name_without_reload(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    assert hass.states.get(TIME_MACHINE).attributes["friendly_name"] == "UNAS 2 TimeMachine used"
    mock_unas(aioclient_mock, drives=_drives(rename=(TIME_MACHINE_ID, "Backups")))
    await _tick(hass, setup)
    # Same entity (the ID stays), new name in the state and in the registry
    assert hass.states.get(TIME_MACHINE).attributes["friendly_name"] == "UNAS 2 Backups used"
    assert er.async_get(hass).async_get(TIME_MACHINE).original_name == "Backups used"


async def test_renamed_drive_keeps_name_set_by_user(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    er.async_get(hass).async_update_entity(TIME_MACHINE, name="My backups")
    await hass.async_block_till_done()
    # HA 2026.11 puts the device name in front of a name set by the user ("UNAS 2 My backups"), older versions do not
    shown = hass.states.get(TIME_MACHINE).attributes["friendly_name"]
    assert shown in ("My backups", "UNAS 2 My backups")
    mock_unas(aioclient_mock, drives=_drives(rename=(TIME_MACHINE_ID, "Backups")))
    await _tick(hass, setup)
    assert hass.states.get(TIME_MACHINE).attributes["friendly_name"] == shown
    entry = er.async_get(hass).async_get(TIME_MACHINE)
    assert (entry.name, entry.original_name) == ("My backups", "Backups used")


async def test_deleted_drive_removed_after_an_hour_and_added_again_when_back(
    hass: HomeAssistant,
    setup: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    mock_unas(aioclient_mock, drives=_drives(without=TIME_MACHINE_ID))
    await _tick(hass, setup)
    # Missing once: only unavailable
    assert hass.states.get(TIME_MACHINE).state == STATE_UNAVAILABLE
    assert _registered(hass, TIME_MACHINE)
    # Many polls in a short time are not enough
    for _ in range(5):
        freezer.tick(timedelta(seconds=30))
        await _tick(hass, setup)
    assert _registered(hass, TIME_MACHINE)
    freezer.tick(DRIVE_GONE_AFTER)
    await _tick(hass, setup)
    assert not _registered(hass, TIME_MACHINE)
    assert hass.states.get(TIME_MACHINE) is None
    # The other drives stay
    assert _registered(hass, "sensor.unas_2_media_used")
    # The drive comes back (e.g. restored): it gets a sensor again
    mock_unas(aioclient_mock)
    await _tick(hass, setup)
    assert hass.states.get(TIME_MACHINE) is not None
    assert hass.states.get(TIME_MACHINE).state != STATE_UNAVAILABLE


async def test_failed_polls_and_empty_drive_list_remove_nothing(
    hass: HomeAssistant,
    setup: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    # Drive answers with an empty list (e.g. while it starts up) for hours
    mock_unas(aioclient_mock, drives={"drives": []})
    for _ in range(4):
        freezer.tick(DRIVE_GONE_AFTER)
        await _tick(hass, setup)
    # Then the drive list fails for hours
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{V2}/drives", status=500)
    mock_unas(aioclient_mock, clear=False)
    for _ in range(4):
        freezer.tick(DRIVE_GONE_AFTER)
        await _tick(hass, setup)
    assert not setup.runtime_data.last_update_success
    # One successful poll without the drive after all that is not enough either
    mock_unas(aioclient_mock, drives=_drives(without=TIME_MACHINE_ID))
    await _tick(hass, setup)
    assert _registered(hass, TIME_MACHINE)
    assert _registered(hass, "sensor.unas_2_home_used")


async def test_listener_calls_without_new_poll_do_not_count(
    hass: HomeAssistant,
    setup: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    mock_unas(aioclient_mock, drives=_drives(without=TIME_MACHINE_ID))
    await _tick(hass, setup)
    freezer.tick(DRIVE_GONE_AFTER)
    # e.g. the product picture arriving: listeners run, but there is no new drive list
    for _ in range(5):
        setup.runtime_data.async_update_listeners()
    await hass.async_block_till_done()
    assert _registered(hass, TIME_MACHINE)


async def test_drive_deleted_while_home_assistant_was_off_stays(
    hass: HomeAssistant,
    setup: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    await hass.config_entries.async_unload(setup.entry_id)
    await hass.async_block_till_done()
    mock_unas(aioclient_mock, drives=_drives(without=TIME_MACHINE_ID))
    assert await hass.config_entries.async_setup(setup.entry_id)
    await hass.async_block_till_done()
    # Left over in the registry from before; its pool is not known, so it is never counted as gone
    for _ in range(4):
        freezer.tick(DRIVE_GONE_AFTER)
        await _tick(hass, setup)
    assert _registered(hass, TIME_MACHINE)


async def test_drive_of_vanished_pool_stays(
    hass: HomeAssistant,
    setup: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    # Time Machine lives on a second pool; that pool vanishes from the answer together with its drive
    drives = _drives()
    for drive in drives["drives"]:
        if drive["id"] == TIME_MACHINE_ID:
            drive["storagePoolId"] = POOL2_ID
    mock_unas(aioclient_mock, drives=drives, storage=_two_pools())
    await _tick(hass, setup)
    mock_unas(aioclient_mock, drives=_drives(without=TIME_MACHINE_ID))
    for _ in range(4):
        freezer.tick(DRIVE_GONE_AFTER)
        await _tick(hass, setup)
    # The remaining pool is healthy, but the drive's own pool is gone: no evidence the drive was deleted
    assert _registered(hass, TIME_MACHINE)


async def test_wall_clock_jump_does_not_shorten_the_wait(
    hass: HomeAssistant,
    setup: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    mock_unas(aioclient_mock, drives=_drives(without=TIME_MACHINE_ID))
    with patch("custom_components.unas.sensor.monotonic", return_value=1000.0):
        for _ in range(4):
            # The wall clock jumps (e.g. NTP correction), the monotonic clock does not move
            freezer.tick(DRIVE_GONE_AFTER)
            await _tick(hass, setup)
    assert _registered(hass, TIME_MACHINE)


async def test_damaged_pool_suspends_drive_removal(
    hass: HomeAssistant,
    setup: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    # A damaged pool might leave its drives out of the list: no drive counts as gone meanwhile
    storage = copy.deepcopy(fixture("storage"))
    storage["pools"][0]["raidGroups"][0]["currentProtection"] = 0
    mock_unas(aioclient_mock, drives=_drives(without=TIME_MACHINE_ID), storage=storage)
    for _ in range(4):
        freezer.tick(DRIVE_GONE_AFTER)
        await _tick(hass, setup)
    assert _registered(hass, TIME_MACHINE)
    # Healthy again: the count starts anew
    mock_unas(aioclient_mock, drives=_drives(without=TIME_MACHINE_ID))
    await _tick(hass, setup)
    assert _registered(hass, TIME_MACHINE)


def _two_pools(*, status1: str = "idle", status2: str = "idle", last1: Any = None, last2: Any = None) -> dict[str, Any]:
    storage = copy.deepcopy(fixture("storage"))
    pool2 = copy.deepcopy(storage["pools"][0])
    pool2.update(id=POOL2_ID, number=2, activeRaidGroupId="g2")
    pool2["raidGroups"][0]["id"] = "g2"
    storage["pools"].append(pool2)
    for pool, status, last in ((storage["pools"][0], status1, last1), (pool2, status2, last2)):
        pool["dataScrubbing"].update(status=status, lastTaskRun=last)
    return storage


async def test_scrub_sensors_cover_all_pools(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    mock_unas(
        aioclient_mock,
        storage=_two_pools(
            status2="inProgress",
            last1={"endTime": "2026-12-01T03:00:00Z"},
            last2={"endTime": "2026-11-01T03:00:00Z"},
        ),
    )
    await _tick(hass, setup)
    scrub = hass.states.get("sensor.unas_2_data_scrubbing")
    # Pool 2 runs: the sensor says so, although pool 1 is idle
    assert scrub.state == "in_progress"
    assert scrub.attributes["pools"] == {"pool_1": "idle", "pool_2": "in_progress"}
    last = hass.states.get("sensor.unas_2_last_data_scrubbing")
    # The pool checked longest ago
    assert last.state == "2026-11-01T03:00:00+00:00"
    assert last.attributes["pools"] == {"pool_1": "2026-12-01T03:00:00+00:00", "pool_2": "2026-11-01T03:00:00+00:00"}


async def test_scrub_sensors_single_pool_unchanged(hass: HomeAssistant, setup: MockConfigEntry) -> None:
    assert hass.states.get("sensor.unas_2_data_scrubbing").state == "idle"
    assert hass.states.get("sensor.unas_2_data_scrubbing").attributes["pools"] == {"pool_1": "idle"}
    assert hass.states.get("sensor.unas_2_last_data_scrubbing").state == "unknown"


@pytest.mark.parametrize(
    ("status1", "status2", "started"),
    [("idle", "idle", [POOL_ID, POOL2_ID]), ("idle", "inProgress", [POOL_ID]), ("inProgress", "inProgress", [])],
)
async def test_start_scrub_on_all_pools(
    hass: HomeAssistant,
    setup: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    status1: str,
    status2: str,
    started: list[str],
) -> None:
    mock_unas(aioclient_mock, storage=_two_pools(status1=status1, status2=status2))
    aioclient_mock.post(f"{V2}/storage/pools/{POOL2_ID}/data-scrubbing/start", json={})
    await _tick(hass, setup)
    await hass.services.async_call(
        "button", "press", {ATTR_ENTITY_ID: "button.unas_2_start_data_scrubbing"}, blocking=True
    )
    for pool_id in (POOL_ID, POOL2_ID):
        expected = 1 if pool_id in started else 0
        assert len(calls(aioclient_mock, "POST", f"/storage/pools/{pool_id}/data-scrubbing/start")) == expected


async def test_start_scrub_without_pool(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    storage = copy.deepcopy(fixture("storage"))
    storage["pools"] = []
    mock_unas(aioclient_mock, storage=storage)
    await _tick(hass, setup)
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "button", "press", {ATTR_ENTITY_ID: "button.unas_2_start_data_scrubbing"}, blocking=True
        )


async def test_last_scrub_unknown_while_a_pool_was_never_checked(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    mock_unas(aioclient_mock, storage=_two_pools(last1={"endTime": "2026-12-01T03:00:00Z"}))
    await _tick(hass, setup)
    last = hass.states.get("sensor.unas_2_last_data_scrubbing")
    assert last.state == "unknown"
    assert last.attributes["pools"] == {"pool_1": "2026-12-01T03:00:00+00:00", "pool_2": None}


async def test_start_scrub_tries_every_pool_when_one_refuses(
    hass: HomeAssistant, setup: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.clear_requests()
    aioclient_mock.post(f"{V2}/storage/pools/{POOL_ID}/data-scrubbing/start", status=500)
    aioclient_mock.post(f"{V2}/storage/pools/{POOL2_ID}/data-scrubbing/start", json={})
    mock_unas(aioclient_mock, clear=False, storage=_two_pools())
    await _tick(hass, setup)
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "button", "press", {ATTR_ENTITY_ID: "button.unas_2_start_data_scrubbing"}, blocking=True
        )
    assert len(calls(aioclient_mock, "POST", f"/storage/pools/{POOL2_ID}/data-scrubbing/start")) == 1
