# Changelog

## Unreleased

## 26.12.7 – 22.12.2026

- **Fixed:** Removing the UNAS left its list of product pictures (`.storage/unas.catalog`) and a notice about a changed certificate behind. Both now go with it.

## 26.12.6 – 22.12.2026

- **Fixed:** A UNAS model or Drive version without one of the queried functions, for example the fan control, could not be set up at all ("The UNAS does not answer"). Now only the entities of that function are left out. A function that is missing just because Drive is still starting gets its entities as soon as it answers.
- **Fixed:** An address with a port (for example `unas.example:8443` behind a port forward) ended in "The UNAS does not answer", because the certificate was always read from port 443.

## 26.12.5 – 22.12.2026

- **Changed:** After several wrong passwords UniFi OS locks logins for a short while. The setup now says so instead of "The UNAS does not answer or the certificate was rejected".
- **Fixed:** Changing the display, the status LED or the night mode twice within a few seconds: the new value jumped back until the next poll, and setting both night mode times one after the other (for example in a script) could undo the first one. A change now shows at once.
- **Fixed:** After a UniFi OS update the device page kept showing the old firmware version until the integration was reloaded.

## 26.12.4 – 20.12.2026

- **New:** "Link speed" has the attribute `speed_mbps` with the speed in Mbit/s ("FE", Fast Ethernet, is 100, "GbE" 1000, "2.5 GbE" 2500) and `max_speed` with the top speed of the port. The state stays UniFi's short name as before. FE means the UNAS runs at only 100 Mbit/s, usually a cable or switch port problem; the README has an example that warns when the port falls back to a slower speed.
- **Changed:** Reconfigure and the setup of a discovered UNAS explain the address and the account fields, as the first setup does.

## 26.12.3 – 20.12.2026

- **New:** French, Dutch, Spanish and Italian.
- **New:** A drive renamed in UniFi Drive takes its new name in Home Assistant without a reload. The entity ID stays, a name you set yourself is kept.
- **New:** The usage sensor of a drive deleted in UniFi Drive is removed by itself once the drive has been missing from the list for an hour (over several successful polls, and only while the pool it was on is still there and healthy). A failed poll, an empty list or a pool that is damaged or gone removes nothing. Should the drive come back, its sensor returns.
- **Changed:** Data scrubbing covers all storage pools instead of only the first. "Data scrubbing" shows a scrub running on any pool, "Last data scrubbing" the oldest last run of all pools (unknown while a pool was never checked), both with the attribute `pools` per pool. "Start data scrubbing" starts every pool that is not scrubbing yet, and still tries the others if one refuses. With a single pool nothing changes.

## 26.12.2 – 20.12.2026

- **Fixed:** A completely full storage showed "Storage free" (and an empty one "Storage used") as unknown instead of 0, so an automation on the free space could not fire. Unknown now only means that the UNAS reported no storage pool.
- **Changed:** Setup and Reconfigure also accept the address as copied from the browser (for example `https://unas.local/drive`) or with stray spaces; before, this ended in "The UNAS does not answer".
- **Changed:** Diagnostics also leave out the names of the UNAS and its drives, as personal drives carry the name of their user.
- **Changed:** The setup text and the "lacks the rights" message now also name the display, status LED and night mode, which need UniFi OS admin rights as well.

## 26.12.1 – 03.12.2026

- **Fixed:** After a new password (re-authenticate), Reconfigure or a confirmed certificate change, the integration was loaded twice in a row. It now reloads once, and Home Assistant 2026.12 no longer logs that the integration "has an update listener and should use it for scheduling a reload".
- **Fixed:** Home Assistant 2026.12 logged warnings about dict style device info ("device infos are dataclasses"), which stops working in 2027.12. The UNAS and its disks are now described the new way, older Home Assistant versions keep working.

## 26.11.5 – 20.11.2026

- **Fixed:** If UniFi OS or the Drive file services did not answer yet when Home Assistant started (for example right after the UNAS restarted), the display and status LED lights, the night mode times and the SMB, Time Machine and NFS sensors were missing until the integration was reloaded. They now appear with the next successful status poll (at most 5 minutes later).

## 26.11.4 – 05.11.2026

- README and project page: new layout, shorter and easier to scan, with one table at the core.

## 26.11.3 – 05.11.2026

- **Changed:** The update entities name their software: "UniFi OS" for the firmware and "UniFi Drive" for the Drive app. Home Assistant's update list shows it next to the version, so the firmware update is no longer mistaken for the update of this integration, which has nearly the same name.

## 26.11.2 – 03.11.2026

- **Fixed:** The integration now logs in to UniFi OS on its own HTTP session without cookies instead of Home Assistant's shared one. With the UNAS set up by host name (for example `unas.local`), the login cookie landed in the shared session, so adding, re-authenticating or reconfiguring with another account could silently swap the session of the running integration. Sessions used while setting up are released afterwards.

## 26.11.1 – 02.11.2026

- **New:** "Storage pool 1" (one per pool) is a problem sensor that turns on when the RAID is damaged, that is when the pool can no longer lose as many disks as it is set up for (a disk failed or was removed). As long as a pool is damaged, Settings → Repairs shows a notice naming the pool and the affected disks; it goes away by itself once the pool is healthy again. A pool state the integration does not know yet is shown as unknown (and written to the debug log) instead of raising an alarm.
- **New:** "Run extended SMART test" per disk, next to the quick test. The extended test reads the whole disk and takes several hours; UniFi Drive shows the result.
- **Fixed:** If only the slow status poll failed (firmware, display and LED settings, services, storage throughput, every 5 minutes), these values became unknown until the next slow poll. Now they keep their last known values.
- **Fixed:** After the integration was reloaded, an old "certificate changed" repair could stay in Settings → Repairs although the UNAS answered normally again. The first successful poll now removes it.

## 26.10.3 – 22.10.2026

- **New:** The UNAS display as a light (on/off and brightness), the status LED (on/off) and the night mode start and end, as in UniFi OS. Changing them needs an account with admin rights in UniFi OS.
- **New:** The UniFi OS and UniFi Drive updates show the product picture of your UNAS model, from Ubiquiti's public device catalog (fetched at most once a week; without internet there is simply no picture).
- **New:** A UNAS that was renamed (no longer "UNAS-…") is still discovered, through Home Assistant's DHCP discovery.

## 26.10.2 – 19.10.2026

- **New: the certificate is remembered.** At setup the integration remembers the certificate the UNAS presents and from then on sends the password only to exactly that one. Existing entries remember it on their next start. If the UNAS later presents a different one (for example after a reset), Settings → Repairs shows a notice with the old and the new fingerprint; once confirmed, the new one applies.
- **New:** "Storage read" and "Storage write" (all disks, average of the last 5 minutes), "Disks at risk" and "Hottest disk".
- **New:** "Storage problem" also turns on when a pool has lost its redundancy (attribute `redundancy`). Drives additionally show quota, members and remote backup as attributes.
- **Changed:** "Health score" is now called "Health" and shows **Good** (Drive value 5) or **Check** (below) instead of the bare number; the number is kept as "5 / 5" in the attribute `score`. The entity ID stays the same.
- **Fixed:** If the account lacked UniFi OS admin rights, Home Assistant asked for a new password after restart, shutdown or an update. Now it says that the account lacks the rights.
- **Fixed:** While the UNAS was restarting or installing an update, Home Assistant could wrongly ask for new credentials and stop polling. Now the values are briefly unavailable; Home Assistant only asks for the password when the UNAS itself rejects the login.
- **Fixed:** Empty bays (UNAS models with free slots) would have shown up as a disk with a problem.
- **Fixed:** When the session expired, all five parallel requests logged in again at the same time and UniFi OS briefly locked the account (HTTP 429). Now only the first one logs in, the others use the new session.
- **Fixed:** Disks without a serial number added while running got no entities; now the bay is used, as for the device.
- **New:** Option "Verify certificate" (off by default) at setup and under Configure, for a UNAS with a certificate from a trusted authority.

## 26.10.1 – 16.10.2026

- **New version numbers:** versions now count **year.month.release of the month**: `26.10.1` is the first release in October 2026, the next month starts again at `.1` (for example `26.11.1`). The jump from `1.0.1` to `26.10.1` is intended, Home Assistant recognises `26.10.1` as newer.

## 1.0.1 – 13.10.2026

- Display name "UniFi UNAS" (domain `unas`, entity IDs and device name stay the same).

## 1.0.0 – 13.10.2026

First version: UNAS 2 locally through UniFi OS and UniFi Drive.

- Storage (used, free, capacity, usage, status, problem), data scrubbing, usage per Drive share
- System: CPU, temperature, memory, start time, network throughput, link speed, services
- One sub-device per disk: temperature, power-on hours, sectors, health score, problem, SMART quick test
- Fan profile, restart, shut down, start data scrubbing, updates for UniFi OS and UniFi Drive
- Reauthentication, reconfigure, diagnostics, quality scale (self-assessed)
