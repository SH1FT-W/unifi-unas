"""Restart, shutdown, data scrubbing, and a quick and an extended SMART test per disk."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import Disk, UnasClient, UnasError
from .const import DOMAIN, SMART_TEST_EXTENDED, SMART_TEST_QUICK
from .coordinator import UnasConfigEntry, UnasCoordinator
from .entity import UnasDiskEntity, UnasEntity, disk_keys, disks_for, track_new_items
from .sensor import pool_scrub_state, pools_in_order

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class UnasButtonDescription(ButtonEntityDescription):
    press_fn: Callable[[UnasCoordinator], Awaitable[None]]
    part: str | None = None  # optional part of the poll it needs (UnasClient.OPTIONAL)


async def _start_scrub(coordinator: UnasCoordinator) -> None:
    """Start data scrubbing on every pool that is not scrubbing already, one after another."""
    pools = pools_in_order(coordinator.data)
    if not pools:
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="no_pool")
    pool_ids = [p.id for p in pools if pool_scrub_state(p) != "in_progress"]
    if not pool_ids:
        return  # already running everywhere
    client: UnasClient = coordinator.client

    async def _start_all() -> None:
        # Try every pool; one that refuses does not keep the others from starting
        error: UnasError | None = None
        for pool_id in pool_ids:
            try:
                await client.start_scrub(pool_id)
            except UnasError as err:
                error = error or err
        if error is not None:
            raise error

    await coordinator.async_command(_start_all)


BUTTONS: tuple[UnasButtonDescription, ...] = (
    UnasButtonDescription(
        key="restart",
        device_class=ButtonDeviceClass.RESTART,
        entity_category=EntityCategory.CONFIG,
        press_fn=lambda c: c.async_command(c.client.reboot),
    ),
    UnasButtonDescription(
        key="shutdown",
        entity_category=EntityCategory.CONFIG,
        # Danach ist die UNAS nur noch per Taste am Gerät wieder einzuschalten
        entity_registry_enabled_default=False,
        press_fn=lambda c: c.async_command(c.client.power_off),
    ),
    UnasButtonDescription(
        key="start_scrub", part="storage", entity_category=EntityCategory.CONFIG, press_fn=_start_scrub
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: UnasConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data

    def _buttons(keys: set[str]) -> list[Entity]:
        return [UnasButton(coordinator, description) for description in BUTTONS if description.key in keys]

    entry.async_on_unload(
        track_new_items(
            coordinator, lambda d: [b.key for b in BUTTONS if b.part not in d.missing], _buttons, async_add_entities
        )
    )

    def _disk_entities(keys: set[str]) -> list[Entity]:
        disks = [d for d in disks_for(coordinator.data, keys) if d.smart_test_supported]
        return [
            SmartTestButton(coordinator, d, key, test_type)
            for d in disks
            for key, test_type in (("smart_test", SMART_TEST_QUICK), ("smart_test_extended", SMART_TEST_EXTENDED))
        ]

    entry.async_on_unload(track_new_items(coordinator, disk_keys, _disk_entities, async_add_entities))


class UnasButton(UnasEntity, ButtonEntity):
    entity_description: UnasButtonDescription

    def __init__(self, coordinator: UnasCoordinator, description: UnasButtonDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    async def async_press(self) -> None:
        await self.entity_description.press_fn(self.coordinator)


class SmartTestButton(UnasDiskEntity, ButtonEntity):
    """Starts a SMART test on the disk: quick (a few minutes) or extended (several hours).

    UniFi Drive shows the result in its health monitor."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: UnasCoordinator, disk: Disk, key: str, test_type: str) -> None:
        super().__init__(coordinator, disk, key)
        self._test_type = test_type

    async def async_press(self) -> None:
        disk = self.disk
        if disk is None:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="disk_missing")
        await self.coordinator.async_command(lambda: self.coordinator.client.run_smart_test(disk.slot, self._test_type))
