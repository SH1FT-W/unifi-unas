# HA-Annahmen

<!-- Vorlage aus repo-vorlagen/vorlagen/ha-annahmen.md. Liegt im Repo als docs/ha-annahmen.md.
     Der HA-Beta-Bericht (repo-vorlagen/ha-beta-bericht.md) gleicht diese Liste jeden Monat mit den
     Neuerungen der HA-Beta ab. Nur festhalten, was bei einer Änderung in HA still kaputtginge. -->

Worauf sich dieses Repo bei Home Assistant verlässt. Bei jeder Änderung am Code mitpflegen.

**Getestet mit:** HA 2026.9.3 (Tests), 2026.11.2 (Tests, 20.11.2026, ohne Warnungen aus dem eigenen Code), 2026.12.3 (Tests, 22.12.2026, ohne Warnungen aus dem eigenen Code) · **Mindestversion:** 2026.9.0 (`hacs.json`)

## Annahmen

| Annahme | Wo im Code | Abgesichert durch |
|---|---|---|
| `DeviceInfo` kennt `via_device_id` (Geräte-ID) und `translation_key`/`translation_placeholders` für Gerätenamen | `entity.py` `UnasDiskEntity` | `tests/test_setup.py::test_devices_and_values` |
| `DeviceInfo` ist seit 2026.12 eine Dataclass (davor TypedDict); Zugriff wie auf ein Dict (Entpacken, `info[…] = …`) loggt HA und endet mit 2027.12. Darum alle Felder über den Konstruktor und für die Geräte-Registry `as_dict()`, falls vorhanden (`device_info_fields`) | `entity.py`, `__init__.py` `async_setup_entry` | `tests/test_setup.py::test_device_info_without_mapping_access` |
| Zeroconf-Matcher `_smb._tcp` mit `name: unas*` startet `async_step_zeroconf` | `manifest.json`, `config_flow.py` | `tests/test_config_flow.py::test_zeroconf` |
| DHCP-Matcher (nur `macaddress`) startet `async_step_dhcp` auch aus HAs ARP-Scan; HA lädt die Integration dafür ohne Eintrag | `manifest.json`, `config_flow.py` | `tests/test_os_features.py::test_dhcp_finds_renamed_unas` (der ARP-Scan selbst nur am echten HA) |
| `_abort_if_unique_id_configured(updates=…)` übernimmt eine neue Adresse | `config_flow.py` | `test_config_flow.py`, `test_os_features.py` |
| Kein Update-Listener: HA lädt den Eintrag selbst neu, nach geänderten Optionen (`OptionsFlowWithReload`, ab 2025.8; verträgt keinen Update-Listener), nach Reauth/Neu konfigurieren (`async_update_reload_and_abort`) und bei neuer Adresse aus der Erkennung (`_abort_if_unique_id_configured`, nur geladen oder SETUP_RETRY); die Zertifikat-Reparatur plant es selbst ein. Ein Listener lud doppelt, und seit 2026.12 loggt HA Flows, die einen Eintrag mit Listener neu laden | `__init__.py` `async_setup_entry`, `config_flow.py`, `repairs.py` | `tests/test_config_flow.py::test_reauth`, `::test_reconfigure`, `::test_options_flow_verify_ssl`, `tests/test_features.py::test_certificate_changed_creates_repair_and_fix_accepts_it` (je genau ein Setup) |
| Update-Entitäten zeigen `entity_picture`; ohne eigenes Bild das Logo der Integration | `update.py` | `test_os_features.py::test_product_picture` |
| `async_create_clientsession(verify_ssl=…)` liefert eine eigene Session (ohne CA-Prüfung bei `False`), `aiohttp.Fingerprint` pinnt je Anfrage; das Lesen des Zertifikats (`certificate_fingerprint`) geht über eine eigene Socket-Verbindung, nicht über die Session | `__init__.py` `create_client`, `async_read_fingerprint`, `api.py` | `test_features.py` (Zertifikat), `tests/test_config_flow.py::test_user_flow_verify_ssl` |
| HAs gemeinsame Session hat einen normalen Cookie-Speicher: das `TOKEN` einer Anmeldung bliebe dort für Hostnamen (nicht für IP-Adressen) und ginge mit jeder Anfrage mit, eine zweite Anmeldung am selben Host tauschte die Sitzung des laufenden Eintrags. Darum je Client eine eigene Session (`async_create_clientsession`) mit `aiohttp.DummyCookieJar`. Im Setup angelegt, löst HA sie beim Entladen des Eintrags selbst (`current_entry`, auch nach fehlgeschlagenem Setup); im Config-Flow mit `auto_cleanup=False` und danach `detach()`, denn HA ersetzt `close()` dieser Sessions durch eine Warnung. Eine Anfrage auf einer gelösten Session (auch mitten im Verbindungsaufbau) endet als eigener Fehler statt aiohttps `RuntimeError`/`AttributeError` (HACS-Review hacs/default#13228) | `__init__.py` `create_client`, `api.py` `detach`/`_check_open`, `config_flow.py` | `tests/test_setup.py::test_login_cookie_stays_out_of_shared_session`, `::test_flow_session_released_and_closed_session_reported`, `::test_session_detached_while_connecting_gives_own_error`, `tests/test_config_flow.py::test_user_flow_verify_ssl` (Flow `auto_cleanup=False`, Setup `True`), `::test_entry_session_released_on_unload_and_failed_setup` (führt HAs Aufräum-Haken selbst aus, den `aioclient_mock` sonst verwirft). Grenzfall: scheitert das Entladen der Plattformen (FAILED_UNLOAD), arbeitet HA die Entlade-Haken nicht ab, die Session bleibt dann bis zum Stopp |
| `RepairsFlow` mit `async_create_fix_flow(hass, issue_id, data)`; `issue_id` setzt HA selbst (von außen setzen ist seit 2026.12 abgekündigt, Core #182221, der Flow liest es nicht) | `repairs.py` | `test_features.py` |
| Nicht dauerhafte Reparaturhinweise (`is_persistent=False`) überleben das Neuladen eines Eintrags bis zum HA-Neustart; der erste erfolgreiche Abruf nach dem Laden löscht sie deshalb | `coordinator.py` `_async_update_data` | `test_features.py::test_stale_certificate_repair_removed_after_reload` |
| Nicht dauerhafte Reparaturhinweise ohne Fix-Flow (`is_fixable=False`, `is_persistent=False`) je beschädigtem Pool; `ir.async_get(hass).issues` ist ein Dict mit Schlüsseln `(domain, issue_id)`, über das veraltete Hinweise (Pool gesund, gelöscht oder vor dem Neuladen angelegt) gefunden und gelöscht werden | `coordinator.py` `_update_pool_issues` | `tests/test_pool_health.py` |
| `async_remove_entry` läuft beim Entfernen eines Eintrags; nicht dauerhafte Hinweise blieben sonst bis zum HA-Neustart stehen | `__init__.py` `async_remove_entry` | `tests/test_pool_health.py::test_damaged_pool_keeps_notice_across_reload_and_removal_clears_it` |
| Binärsensor `device_class: problem` mit `is_on = None` erscheint als „unbekannt“ (unbekannter Pool-Zustand löst keinen Alarm aus) | `binary_sensor.py` `PoolProblem` | `tests/test_pool_health.py::test_unknown_status_is_no_alarm` |
| Entitätsname aus `translation_key` mit `translation_placeholders` („Storage pool {pool}“) | `binary_sensor.py` `PoolProblem` | `tests/test_pool_health.py::test_healthy_pool` |
| `ConfigEntry.async_create_background_task` für den Bilder-Katalog | `__init__.py` | `test_os_features.py` |
| Die Update-Liste in HA (Einstellungen › Updates) zeigt oben den Gerätenamen, darunter `Bereich · title latest_version` (Frontend `ha-config-updates.ts`); Casora nimmt `title` als Namen. Darum `title` „UniFi OS“ und „UniFi Drive“, sonst sähe das Firmware-Update aus wie das gleichnamige Update der Integration | `update.py` `FirmwareUpdate`, `DriveUpdate` | `tests/test_control.py::test_updates` (nur das Attribut, die Anzeige liegt im Frontend) |
| `Entity.name` und `translation_placeholders` sind gecachte Eigenschaften; `_attr_translation_placeholders` setzen leert nur den Cache der Platzhalter, den von `name` leert der Code selbst (`__dict__.pop("name")`, wie HAs eigene `_attr_`-Setter). Der Anzeigename wird bei jedem Schreiben des Zustands aus `name` neu gebildet, ein vom Nutzer gesetzter Registry-Name hat Vorrang (seit 2026.11 stellt HA auch ihm den Gerätenamen voran, bei schon vorher vergebenen Namen bleibt der alte Anzeigename über `compat_name`, auch wenn sich `original_name` ändert); `async_update_entity(original_name=…)` zieht den Namen in der Registry nach | `sensor.py` `DriveUsageSensor._handle_coordinator_update` | `tests/test_drives_and_scrub.py::test_renamed_drive_takes_new_name_without_reload`, `::test_renamed_drive_keeps_name_set_by_user` |
| Registry-Einträge tragen `translation_key`; `async_entries_for_config_entry` liefert auch Einträge ohne laufende Entität (nach Neustart; solche bleiben, da ihr Pool unbekannt ist); `EntityRegistry.async_remove` entfernt eine laufende Entität mit, merkt sie unter `deleted_entities` und stellt Entity-ID und Einstellungen wieder her, wenn dieselbe unique_id zurückkommt | `sensor.py` `track_deleted_drives` | `tests/test_drives_and_scrub.py::test_deleted_drive_removed_after_an_hour_and_added_again_when_back`, `::test_drive_deleted_while_home_assistant_was_off_stays`, `::test_drive_of_vanished_pool_stays`, `::test_wall_clock_jump_does_not_shorten_the_wait` (Frist auf `time.monotonic`) |
| Coordinator-Listener laufen auch nach fehlgeschlagenen Abrufen (`last_update_success` False, `data` bleibt das alte Objekt) und bei `async_update_listeners()`; ein neuer Abruf liefert ein neues `UnasData`-Objekt | `sensor.py` `track_deleted_drives` | `tests/test_drives_and_scrub.py::test_failed_polls_and_empty_drive_list_remove_nothing`, `::test_listener_calls_without_new_poll_do_not_count` |

## Fremde Integrationen

Keine; Entitäten anderer Integrationen werden nicht gelesen.

## Prüfbefehl

```sh
.venv/bin/python -m pytest -q -p no:logging
```
