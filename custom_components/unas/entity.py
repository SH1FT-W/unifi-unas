"""Common base: one device for the UNAS, one sub-device per disk (by serial number)."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any, cast

from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import Disk, UnasData
from .const import DOMAIN, MANUFACTURER
from .coordinator import UnasConfigEntry, UnasCoordinator


def entry_key(entry: UnasConfigEntry) -> str:
    """Unique key of the entry for unique_ids and devices: the MAC, otherwise the entry ID."""
    return entry.unique_id or entry.entry_id


def unas_device_info(coordinator: UnasCoordinator) -> DeviceInfo:
    system = coordinator.data.system
    return DeviceInfo(
        identifiers={(DOMAIN, entry_key(coordinator.config_entry))},
        connections={(dr.CONNECTION_NETWORK_MAC, system.mac)} if system.mac else set(),
        manufacturer=MANUFACTURER,
        name=system.name,
        model=system.model,
        sw_version=system.firmware,
        configuration_url=f"https://{coordinator.client.host}/drive",
    )


def device_info_fields(info: DeviceInfo) -> Mapping[str, Any]:
    """The set fields of a device info, as keyword arguments for the device registry.

    DeviceInfo is a dataclass since HA 2026.12 (unpacking it is deprecated, use `as_dict()`), a TypedDict before."""
    as_dict = getattr(info, "as_dict", None)
    if as_dict is not None:
        return cast("dict[str, Any]", as_dict())
    return cast("Mapping[str, Any]", info)


def disk_identifier(disk: Disk) -> str:
    """Key of a disk: its serial number, without one the bay."""
    return f"disk_{disk.serial or disk.slot}"


def disk_keys(data: UnasData) -> Iterable[str]:
    return (disk_identifier(d) for d in data.disks.values())


def disks_for(data: UnasData, keys: set[str]) -> list[Disk]:
    return [d for d in data.disks.values() if disk_identifier(d) in keys]


class UnasEntity(CoordinatorEntity[UnasCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: UnasCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry_key(coordinator.config_entry)}_{key}"
        self._attr_device_info = unas_device_info(coordinator)


class UnasDiskEntity(CoordinatorEntity[UnasCoordinator]):
    """Belongs to a disk; once it is removed, the entity is unavailable."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: UnasCoordinator, disk: Disk, key: str) -> None:
        super().__init__(coordinator)
        self._serial = disk.serial
        self._slot = disk.slot
        self._attr_translation_key = key
        ident = disk_identifier(disk)
        self._attr_unique_id = f"{entry_key(coordinator.config_entry)}_{ident}_{key}"
        # The UNAS device is registered in async_setup_entry before the platforms create any entity
        assert coordinator.device_id is not None
        # All fields through the constructor: setting an item on a DeviceInfo is deprecated since HA 2026.12
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry_key(coordinator.config_entry)}_{ident}")},
            model=disk.model or disk.type,
            translation_key="ssd" if disk.type == "SSD" else "disk",
            translation_placeholders={"name": coordinator.data.system.name, "slot": disk.slot},
            serial_number=disk.serial or None,
            sw_version=disk.firmware or None,
            via_device_id=coordinator.device_id,
        )

    @property
    def disk(self) -> Disk | None:
        disk = self.coordinator.data.disks.get(self._slot)
        if disk is not None and disk.serial == self._serial:
            return disk
        if not self._serial:
            return None  # without a serial number only the bay counts
        # disk moved to another bay
        return next((d for d in self.coordinator.data.disks.values() if d.serial == self._serial), None)

    @property
    def available(self) -> bool:
        return super().available and self.disk is not None


def track_new_items(
    coordinator: UnasCoordinator,
    keys: Callable[[UnasData], Iterable[str]],
    create: Callable[[set[str]], list[Entity]],
    add: Callable[[list[Entity]], None],
    known: set[str] | None = None,
) -> Callable[[], None]:
    """Add entities for disks/drives that show up later (also while running).

    `known` may be passed in so a caller can forget a key again (removed drive) and have it added anew."""
    seen: set[str] = set() if known is None else known

    @callback
    def _check() -> None:
        new = set(keys(coordinator.data)) - seen
        if new:
            seen.update(new)
            add(create(new))

    _check()
    return coordinator.async_add_listener(_check)
