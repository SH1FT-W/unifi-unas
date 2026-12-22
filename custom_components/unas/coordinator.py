"""Fragt die UNAS alle 30 s ab; Firmware-Stand, Dienste und Speicher-Durchsatz nur alle 5 Minuten."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    Pool,
    UnasAuthError,
    UnasCertificateError,
    UnasClient,
    UnasData,
    UnasError,
    UnasPermissionError,
    format_fingerprint,
)
from .catalog import async_load_pictures
from .const import CONF_FINGERPRINT, DOMAIN, SLOW_EVERY, UPDATE_INTERVAL

_LOGGER = logging.getLogger(__name__)

type UnasConfigEntry = ConfigEntry[UnasCoordinator]


def cert_issue_id(entry: ConfigEntry) -> str:
    return f"cert_changed_{entry.entry_id}"


def pool_issue_prefix(entry: ConfigEntry) -> str:
    return f"pool_damaged_{entry.entry_id}_"


def delete_pool_issues(hass: HomeAssistant, entry: ConfigEntry, keep: set[str] | None = None) -> None:
    """Delete the pool notices of this entry, except those in `keep`."""
    prefix = pool_issue_prefix(entry)
    for domain, issue_id in list(ir.async_get(hass).issues):
        if domain == DOMAIN and issue_id.startswith(prefix) and issue_id not in (keep or set()):
            ir.async_delete_issue(hass, DOMAIN, issue_id)


class UnasCoordinator(DataUpdateCoordinator[UnasData]):
    config_entry: UnasConfigEntry

    def __init__(self, hass: HomeAssistant, entry: UnasConfigEntry, client: UnasClient) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=UPDATE_INTERVAL)
        self.client = client
        self._round = 0
        self._cert_issue = False
        # Gerät der UNAS (in async_setup_entry angelegt); Festplatten hängen darunter
        self.device_id: str | None = None
        # Produktbilder je sysid (catalog.py), im Hintergrund nach dem Start geladen
        self.pictures: dict[str, str] = {}
        # Last pool status that could not be interpreted, per pool (logged once per change)
        self._unknown_pool_status: dict[str, str] = {}

    async def async_load_pictures(self) -> None:
        self.pictures = await async_load_pictures(self.hass)
        self.async_update_listeners()

    @property
    def picture(self) -> str | None:
        sysid = self.data.sysid if self.data else ""
        return self.pictures.get(sysid) if sysid else None

    async def _async_update_data(self) -> UnasData:
        old = self.data
        try:
            data = await self.client.fetch()
            if old is not None:
                # Last slow values stay until a slow round reads them again, also if that round fails
                data.keep_slow(old)
            if self._round % SLOW_EVERY == 0 or old is None:
                await self.client.fetch_slow(data)
        except UnasAuthError as err:
            raise ConfigEntryAuthFailed(translation_domain=DOMAIN, translation_key="auth_failed") from err
        except UnasCertificateError as err:
            self._raise_cert_issue(err)
            raise UpdateFailed(translation_domain=DOMAIN, translation_key="cert_changed") from err
        except UnasError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="unreachable", translation_placeholders={"error": str(err)}
            ) from err
        if self._cert_issue or old is None:
            # Also after a reload (e.g. once the repair accepted the new certificate), as in udr7
            ir.async_delete_issue(self.hass, DOMAIN, cert_issue_id(self.config_entry))
            self._cert_issue = False
        self._update_pool_issues(data)
        self._round += 1
        return data

    @property
    def _removed(self) -> bool:
        """Entry deleted: a poll or command still running must not bring its files or repair notices back."""
        return self.hass.config_entries.async_get_entry(self.config_entry.entry_id) is None

    def _update_pool_issues(self, data: UnasData) -> None:
        """One repair notice per damaged pool; it goes away by itself once the pool is healthy again.

        A pool in an unknown state keeps whatever notice it has: no new alarm, but no all-clear either."""
        if self._removed:
            return
        if not data.pools:
            # No pools in the answer (e.g. while Drive starts up): no all-clear for notices of earlier polls
            return
        prefix = pool_issue_prefix(self.config_entry)
        keep: set[str] = set()
        for pool in data.pools.values():
            issue_id = f"{prefix}{pool.id}"
            damaged = pool.damaged
            if damaged is None:
                keep.add(issue_id)
                if self._unknown_pool_status.get(pool.id) != pool.status:
                    _LOGGER.debug(
                        "Pool %s reports unknown status %r, not treated as a problem", pool.number, pool.status
                    )
                self._unknown_pool_status[pool.id] = pool.status
                continue
            self._unknown_pool_status.pop(pool.id, None)
            if damaged:
                keep.add(issue_id)
                self._raise_pool_issue(issue_id, data, pool)
        # Pools that are healthy or gone; also notices left over from before a reload
        delete_pool_issues(self.hass, self.config_entry, keep)

    def _raise_pool_issue(self, issue_id: str, data: UnasData, pool: Pool) -> None:
        # Disks of this pool that UniFi Drive no longer lists as optimal (a failed disk may also be missing entirely)
        disks = sorted(
            (d for d in data.disks.values() if d.pool_id == pool.id and d.state != "optimal"),
            key=lambda d: d.slot,
        )
        placeholders = {
            "name": self.config_entry.title,
            "pool": str(pool.number),
            "raid": pool.raid_level.upper() or "?",
            "current": "?" if pool.protection is None else str(pool.protection),
            "expected": "?" if pool.expected_protection is None else str(pool.expected_protection),
        }
        if disks:
            placeholders["disks"] = ", ".join(f"{d.slot} ({d.state})" for d in disks)
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="pool_damaged_disks" if disks else "pool_damaged",
            translation_placeholders=placeholders,
        )

    def _raise_cert_issue(self, err: UnasCertificateError) -> None:
        """Reparatur-Hinweis mit altem und neuem Fingerabdruck; bestätigt der Nutzer, gilt das neue Zertifikat."""
        entry = self.config_entry
        if self._removed:
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            cert_issue_id(entry),
            is_fixable=True,
            is_persistent=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="cert_changed",
            translation_placeholders={
                "name": entry.title,
                "old": format_fingerprint(str(entry.data.get(CONF_FINGERPRINT, ""))),
                "new": format_fingerprint(err.fingerprint),
            },
            data={"entry_id": entry.entry_id},
        )
        self._cert_issue = True

    async def async_os_command(self, changes: dict[str, Any]) -> None:
        """Change UniFi OS settings; they belong to the slow poll, so the next poll includes it."""
        self._round = 0

        async def _change() -> None:
            await self.client.set_os(changes)
            # Show the change at once: after a command HA polls at most every 10 s, until then the value would jump
            # back, and the night mode (both times are sent together) would undo a time set just before
            settings = self.data.os_settings
            for key, values in changes.items():
                settings[key] = {**(settings.get(key) or {}), **values}
            self.async_update_listeners()

        await self.async_command(_change)

    async def async_command(self, command: Callable[[], Awaitable[None]]) -> None:
        """Befehl an die UNAS schicken und danach (gebündelt) neu abfragen."""
        try:
            await command()
        except UnasAuthError as err:
            self.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="auth_failed") from err
        except UnasPermissionError as err:
            # Passwort stimmt, nur die Rechte fehlen: kein Reauth
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="no_permission") from err
        except UnasCertificateError as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="cert_changed") from err
        except UnasError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        await self.async_request_refresh()
