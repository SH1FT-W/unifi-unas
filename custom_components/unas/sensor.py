"""Sensors: storage, system, network, per disk and per Drive drive."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from time import monotonic
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfDataRate,
    UnitOfInformation,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .api import Disk, Pool, UnasData, link_mbps
from .const import DOMAIN
from .coordinator import UnasConfigEntry, UnasCoordinator
from .entity import UnasDiskEntity, UnasEntity, disk_keys, disks_for, entry_key, track_new_items

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0

# A drive missing from the drive list counts as deleted only after this long and this many successful polls in a
# row; a failed poll or an empty list (Drive still starting) is no evidence either way
DRIVE_GONE_AFTER = timedelta(hours=1)
DRIVE_GONE_POLLS = 3

POOL_STATES = ["ok", "degraded", "rebuilding", "initializing", "error", "other"]
SCRUB_STATES = ["idle", "in_progress", "paused", "other"]
# Drive health score: 5 = healthy; Drive does not say what 1 to 4 mean, so anything below is "check"
HEALTH_STATES = ["good", "check"]
HEALTH_SCORE_MAX = 5


def _health_attributes(disk: Disk) -> dict[str, Any]:
    return {"score": f"{disk.health_score} / {HEALTH_SCORE_MAX}"} if disk.health_score is not None else {}


def _link_attributes(data: UnasData) -> dict[str, Any]:
    """The state keeps UniFi's label ("FE", "GbE"); the speed and the port's top speed in Mbit/s go here."""
    attributes: dict[str, Any] = {"speed_mbps": link_mbps(data.system.link_speed)}
    if (max_speed := link_mbps(data.system.max_link_speed)) is not None:
        attributes["max_speed"] = max_speed
    return attributes


def disk_health(disk: Disk) -> str | None:
    if disk.health_score is None:
        return None
    return "good" if disk.health_score >= HEALTH_SCORE_MAX else "check"


def pool_state(status: str) -> str:
    """Map Drive states ("fullyOperational", "degraded…") to a few fixed values."""
    s = status.lower()
    if s in ("fullyoperational", "healthy", "optimal"):
        return "ok"
    for needle, state in (
        ("degrad", "degraded"),
        ("rebuild", "rebuilding"),
        ("resync", "rebuilding"),
        ("expand", "rebuilding"),
        ("init", "initializing"),
        ("fail", "error"),
        ("error", "error"),
        ("crash", "error"),
    ):
        if needle in s:
            return state
    return "other"


def worst_pool_state(data: UnasData) -> str | None:
    states = [pool_state(p.status) for p in data.pools.values()]
    for state in ("error", "degraded", "rebuilding", "initializing", "other", "ok"):
        if state in states:
            return state
    return None


def pools_in_order(data: UnasData) -> list[Pool]:
    return sorted(data.pools.values(), key=lambda p: p.number)


def pool_scrub_state(pool: Pool) -> str:
    return {"idle": "idle", "inProgress": "in_progress", "paused": "paused"}.get(pool.scrub_status, "other")


def _scrub_state(data: UnasData) -> str | None:
    """Over all pools: running beats paused beats unknown beats idle."""
    states = {pool_scrub_state(p) for p in data.pools.values()}
    return next((s for s in ("in_progress", "paused", "other", "idle") if s in states), None)


def _scrub_last_run(data: UnasData) -> datetime | None:
    """Oldest last run over all pools, i.e. when the pool checked longest ago was last checked.

    Unknown as long as any pool was never checked, so a reminder on this value does not skip that pool."""
    runs = [p.scrub_last_run for p in data.pools.values()]
    if not runs or None in runs:
        return None
    return min(r for r in runs if r is not None)


def _scrub_state_attributes(data: UnasData) -> dict[str, Any]:
    return {"pools": {f"pool_{p.number}": pool_scrub_state(p) for p in pools_in_order(data)}}


def _scrub_last_run_attributes(data: UnasData) -> dict[str, Any]:
    return {
        "pools": {
            f"pool_{p.number}": p.scrub_last_run.isoformat() if p.scrub_last_run else None for p in pools_in_order(data)
        }
    }


def _used_percent(data: UnasData) -> float | None:
    capacity = sum(p.capacity for p in data.pools.values())
    return round(sum(p.used for p in data.pools.values()) / capacity * 100, 1) if capacity else None


def _hottest_disk(data: UnasData) -> float | None:
    return max((d.temperature for d in data.disks.values() if d.temperature is not None), default=None)


def _memory_percent(data: UnasData) -> float | None:
    s = data.system
    if not s.memory_total or s.memory_available is None:
        return None
    return round((s.memory_total - s.memory_available) / s.memory_total * 100, 1)


@dataclass(frozen=True, kw_only=True)
class UnasSensorDescription(SensorEntityDescription):
    part: str | None = None  # optional part of the poll it needs (UnasClient.OPTIONAL)
    value_fn: Callable[[UnasData], StateType | datetime]
    attributes_fn: Callable[[UnasData], dict[str, Any]] | None = None


@dataclass(frozen=True, kw_only=True)
class DiskSensorDescription(SensorEntityDescription):
    value_fn: Callable[[Disk], StateType]
    attributes_fn: Callable[[Disk], dict[str, Any]] | None = None


SENSORS: tuple[UnasSensorDescription, ...] = (
    UnasSensorDescription(
        key="storage_used",
        part="storage",
        value_fn=lambda d: sum(p.used for p in d.pools.values()) if d.pools else None,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    UnasSensorDescription(
        key="storage_free",
        part="storage",
        value_fn=lambda d: sum(max(p.capacity - p.used, 0) for p in d.pools.values()) if d.pools else None,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    UnasSensorDescription(
        key="storage_capacity",
        part="storage",
        value_fn=lambda d: sum(p.capacity for p in d.pools.values()) if d.pools else None,
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    UnasSensorDescription(
        key="storage_used_percent",
        part="storage",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=_used_percent,
    ),
    UnasSensorDescription(
        key="storage_status",
        part="storage",
        device_class=SensorDeviceClass.ENUM,
        options=POOL_STATES,
        value_fn=worst_pool_state,
    ),
    UnasSensorDescription(
        key="disks_at_risk",
        part="storage",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: sum(1 for disk in d.disks.values() if disk.at_risk),
    ),
    UnasSensorDescription(
        key="hottest_disk",
        part="storage",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=_hottest_disk,
    ),
    UnasSensorDescription(
        key="storage_read",
        value_fn=lambda d: d.storage_read_kbps,
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.KILOBYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABYTES_PER_SECOND,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    UnasSensorDescription(
        key="storage_write",
        value_fn=lambda d: d.storage_write_kbps,
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.KILOBYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABYTES_PER_SECOND,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    UnasSensorDescription(
        key="scrub_status",
        part="storage",
        device_class=SensorDeviceClass.ENUM,
        options=SCRUB_STATES,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_scrub_state,
        attributes_fn=_scrub_state_attributes,
    ),
    UnasSensorDescription(
        key="scrub_last_run",
        part="storage",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_scrub_last_run,
        attributes_fn=_scrub_last_run_attributes,
    ),
    UnasSensorDescription(
        key="cpu_load",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.system.cpu_load,
    ),
    UnasSensorDescription(
        key="cpu_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.system.cpu_temperature,
    ),
    UnasSensorDescription(
        key="memory_used",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_memory_percent,
    ),
    UnasSensorDescription(
        key="started",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.system.started,
    ),
    UnasSensorDescription(
        key="network_receive",
        part="network",
        value_fn=lambda d: d.receive_kbps,
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.KILOBYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    UnasSensorDescription(
        key="network_transmit",
        part="network",
        value_fn=lambda d: d.transmit_kbps,
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.KILOBYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    UnasSensorDescription(
        key="link_speed",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.system.link_speed or None,
        attributes_fn=_link_attributes,
    ),
    UnasSensorDescription(
        key="drive_version",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda d: d.system.drive_version or None,
    ),
)

DISK_SENSORS: tuple[DiskSensorDescription, ...] = (
    DiskSensorDescription(
        key="temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda d: d.temperature,
    ),
    DiskSensorDescription(
        key="power_on_hours",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.HOURS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.power_on_hours,
    ),
    DiskSensorDescription(
        key="bad_sectors",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.bad_sectors,
    ),
    DiskSensorDescription(
        key="uncorrectable_sectors",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda d: d.uncorrectable_sectors,
    ),
    DiskSensorDescription(
        # Key stays health_score (unique_id); shown is "Good"/"Check" instead of the bare number
        key="health_score",
        device_class=SensorDeviceClass.ENUM,
        options=HEALTH_STATES,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=disk_health,
        attributes_fn=lambda d: (
            {"score": f"{d.health_score} / {HEALTH_SCORE_MAX}"} if d.health_score is not None else {}
        ),
    ),
    DiskSensorDescription(
        key="disk_read",
        entity_registry_enabled_default=False,
        value_fn=lambda d: d.read_kbps,
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.KILOBYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DiskSensorDescription(
        key="disk_write",
        entity_registry_enabled_default=False,
        value_fn=lambda d: d.write_kbps,
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.KILOBYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: UnasConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data

    def _sensors(keys: set[str]) -> list[Entity]:
        return [UnasSensor(coordinator, description) for description in SENSORS if description.key in keys]

    def _disk_entities(keys: set[str]) -> list[Entity]:
        disks = disks_for(coordinator.data, keys)
        return [UnasDiskSensor(coordinator, disk, description) for disk in disks for description in DISK_SENSORS]

    def _drive_entities(ids: set[str]) -> list[Entity]:
        return [DriveUsageSensor(coordinator, drive_id) for drive_id in ids]

    # A part that was not there at startup (Drive still starting) gets its sensors once it answers
    entry.async_on_unload(
        track_new_items(
            coordinator, lambda d: [s.key for s in SENSORS if s.part not in d.missing], _sensors, async_add_entities
        )
    )
    known_drives: set[str] = set()
    entry.async_on_unload(track_new_items(coordinator, disk_keys, _disk_entities, async_add_entities))
    entry.async_on_unload(
        track_new_items(coordinator, lambda d: d.drives.keys(), _drive_entities, async_add_entities, known_drives)
    )
    entry.async_on_unload(track_deleted_drives(hass, coordinator, known_drives))


def track_deleted_drives(hass: HomeAssistant, coordinator: UnasCoordinator, known: set[str]) -> Callable[[], None]:
    """Remove the usage sensor of a drive that is no longer listed (deleted in UniFi Drive, or no longer visible to
    the account) from the entity registry.

    Only a drive list from a successful poll that names other drives counts, and only for a drive whose storage pool
    (as last seen while the drive was listed) is still in the answer and reports healthy: the drives of a pool that
    is damaged, importing or gone altogether might be left out. The drive must then be missing for DRIVE_GONE_POLLS
    polls in a row spanning DRIVE_GONE_AFTER (measured on the monotonic clock, so a jump of the wall clock does not
    shorten it). A sensor whose drive was never seen since the entry was loaded (e.g. deleted while Home Assistant
    was off) has no known pool and stays. Should the drive come back, it gets a new sensor (HA restores entity ID
    and settings of the removed one)."""
    entry = coordinator.config_entry
    prefix = f"{entry_key(entry)}_drive_"
    # drive id -> (monotonic time of the first poll it was missing in, number of polls in a row it was missing in)
    missing: dict[str, tuple[float, int]] = {}
    # drive id -> storage pool it was last listed on
    pool_of: dict[str, str] = {}
    last_data: list[UnasData | None] = [None]

    @callback
    def _check() -> None:
        data = coordinator.data
        # Listeners also run after failed polls and for the product picture: count each new poll result once
        if not coordinator.last_update_success or data is last_data[0]:
            return
        last_data[0] = data
        pool_of.update({drive.id: drive.pool_id for drive in data.drives.values() if drive.pool_id})
        if not data.drives:
            # No evidence: nothing listed (e.g. while Drive starts up)
            missing.clear()
            return
        registry = er.async_get(hass)
        sensors = {
            reg.unique_id.removeprefix(prefix): reg.entity_id
            for reg in er.async_entries_for_config_entry(registry, entry.entry_id)
            if reg.domain == "sensor"
            and reg.platform == DOMAIN
            and reg.translation_key == "drive_usage"
            and reg.unique_id.startswith(prefix)
        }
        now = monotonic()
        for drive_id in list(missing):
            if drive_id in data.drives or drive_id not in sensors:
                del missing[drive_id]
        for drive_id, entity_id in sensors.items():
            if drive_id in data.drives:
                continue
            pool = data.pools.get(pool_of.get(drive_id, ""))
            if pool is None or pool.damaged is not False:
                # Pool unknown, gone or not healthy: its drives might just not be listed, start counting anew
                missing.pop(drive_id, None)
                continue
            since, polls = missing.get(drive_id, (now, 0))
            polls += 1
            if polls >= DRIVE_GONE_POLLS and now - since >= DRIVE_GONE_AFTER.total_seconds():
                _LOGGER.debug("Drive %s is gone, removing %s", drive_id, entity_id)
                registry.async_remove(entity_id)
                known.discard(drive_id)
                del missing[drive_id]
                pool_of.pop(drive_id, None)
            else:
                missing[drive_id] = (since, polls)

    _check()
    return coordinator.async_add_listener(_check)


class UnasSensor(UnasEntity, SensorEntity):
    entity_description: UnasSensorDescription

    def __init__(self, coordinator: UnasCoordinator, description: UnasSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> StateType | datetime:
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        attributes_fn = self.entity_description.attributes_fn
        return attributes_fn(self.coordinator.data) if attributes_fn else None


class UnasDiskSensor(UnasDiskEntity, SensorEntity):
    entity_description: DiskSensorDescription

    def __init__(self, coordinator: UnasCoordinator, disk: Disk, description: DiskSensorDescription) -> None:
        super().__init__(coordinator, disk, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> StateType:
        disk = self.disk
        return self.entity_description.value_fn(disk) if disk else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        disk = self.disk
        attributes_fn = self.entity_description.attributes_fn
        return attributes_fn(disk) if disk and attributes_fn else None


class DriveUsageSensor(UnasEntity, SensorEntity):
    """Usage of a Drive drive (shared or personal), e.g. "TimeMachine used"."""

    _attr_device_class = SensorDeviceClass.DATA_SIZE
    _attr_native_unit_of_measurement = UnitOfInformation.BYTES
    _attr_suggested_unit_of_measurement = UnitOfInformation.GIGABYTES
    _attr_suggested_display_precision = 1
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: UnasCoordinator, drive_id: str) -> None:
        super().__init__(coordinator, f"drive_{drive_id}")
        drive = coordinator.data.drives[drive_id]
        self._drive_id = drive_id
        self._attr_translation_key = "drive_usage"
        self._attr_translation_placeholders = {"drive": drive.name}

    @property
    def available(self) -> bool:
        return super().available and self._drive_id in self.coordinator.data.drives

    @callback
    def _handle_coordinator_update(self) -> None:
        drive = self.coordinator.data.drives.get(self._drive_id)
        if drive is not None and drive.name != self.translation_placeholders.get("drive"):
            # Drive renamed in UniFi Drive: take the new name without a reload. The entity ID stays.
            self._attr_translation_placeholders = {"drive": drive.name}
            # name is a cached property of Entity that the placeholders do not invalidate
            self.__dict__.pop("name", None)
            if self.registry_entry is not None:
                # Original name in the registry (shown in the entity settings) follows as well
                er.async_get(self.hass).async_update_entity(self.entity_id, original_name=self.name)
        super()._handle_coordinator_update()

    @property
    def native_value(self) -> int | None:
        drive = self.coordinator.data.drives.get(self._drive_id)
        return drive.usage if drive else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        drive = self.coordinator.data.drives.get(self._drive_id)
        if drive is None:
            return {}
        return {
            "type": drive.type,
            # Quota in bytes, None = unlimited
            "quota": drive.quota,
            "members": drive.members,
            "snapshots": drive.snapshot_enabled,
            "remote_backup": drive.remote_backup_enabled,
        }
