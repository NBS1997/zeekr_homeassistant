# Zeekr EV Integration for Home Assistant

This is a custom integration for Zeekr Electric Vehicles for Home Assistant. It uses the [zeekr_ev_api](https://github.com/Fryyyyy/zeekr_ev_api) library.

> **About this fork:** this is a fork of [Fryyyyy/zeekr_homeassistant](https://github.com/Fryyyyy/zeekr_homeassistant), developed and tested against an Australian Zeekr 7X. It adds extra sensors, more reliable remote commands, diagnostics and an owner-account journey-log pull. See [What this fork adds](#what-this-fork-adds) below.

## Features

- **Climate**: Control Heating / Cooling Vents & Seats and Steering Wheel.
- **Sensors**: Battery Level, Range, Odometer, Trip Distances (incl. Trip 1), Vehicle Speed, Gear, Altitude, Interior Temperature, Interior PM2.5, Tire Pressures, 12V Battery Voltage, Service Countdown (distance and days), Charging Power, Voltage, Speed, Power Mode, Seat Heating Levels, V2L Limit and Output, Parked Battery Drain, Car Data Plan, Share Expiry, Journey Log, Places (dwell time), Last Route, Routes Cached.
- **Binary Sensors**: Charging Status, Plugged In Status, Doors, Tyre Warnings, AC Vent Running, Battery Pre-heating, and mode states (Camping, Car Wash, Visitor, Panic Alarm, Overheat Protection, Parking Comfort, Trip Recording).
- **Covers**: Open the Front Hood and control the Sunshade and All Windows.
- **Buttons**: Flash blinkers, ventilate windows, enable/disable Sentry Mode, Pull Journey Log (Owner).
- **AC Vent**: One switch row with always-available Turn on and Turn off actions, plus independent AC Vent Running feedback.
- **Locks**: Door and Trunk Lock.
- **Device Tracker**: Location tracking.
- **Diagnostics**: Download redacted raw payloads from the integration or device page.
- **Zeekr Trips page**: A sidebar page (also available as a dashboard card) with a map and a searchable, sortable list of every trip; click one to see its route.

## What this fork adds

### New sensors

| Entity | Source / notes |
| --- | --- |
| Gear | `gearAutoStatus`: Park, Reverse, Neutral, Drive |
| Trip 1 Distance, Vehicle Speed, Altitude | Already in the status payload, now exposed |
| Distance to Service, Days to Service | `maintenanceStatus` |
| Power Mode, Seat Heating Levels | Polled every update from endpoints used by the 1.5.5 app |
| V2L Limit | Discharge cut-off SoC, refreshed every 6 hours |
| V2L Output Voltage / Current / Power | From the discharge fields in the status payload |
| Data Plan Remaining / Used / Total (GB) | The car's mobile data plan, refreshed every 6 hours |
| Share Expires | When a shared account's access ends (diagnostic). Owner/recipient personal details are dropped |
| Interior PM2.5 | Cabin air quality |
| Parked Battery Drain (%/day) | State-of-charge fall while parked, measured over at least 3 hours. Resets on driving, charging or a SoC rise |

Numeric fields the car leaves blank now read `unknown` instead of failing validation.

### Mode states and events

Binary sensors for Camping, Car Wash, Visitor, Panic Alarm, Overheat Protection, Parking Comfort and Trip Recording modes, plus Battery Pre-heating.

When one of these modes changes, the integration fires a `zeekr_ev_mode_event` event that you can use as an automation trigger.

### More reliable remote commands

- **Rejected commands are reported.** If the Zeekr cloud refuses a command, it is logged as a warning with Zeekr's code and message, and buttons, covers, locks, the charge limit and climate/seat selects show an error instead of pretending it worked.
- **Climate and Sentry Mode no longer flip back.** The car can take seconds to minutes to report a new state. The requested state is now held for up to 5 minutes until the car confirms it, with follow-up refreshes in that window, so an accepted command no longer looks ignored.
- **Session recovery.** If a poll fails because the account was "logged in elsewhere" (code 079021), the integration logs in again once and retries, instead of going unavailable. This is rate-limited to once per minute.

### Owner-account journey log

Zeekr only gives the trip history to the car's **owner** account. A shared account (the recommended setup, see [Tips & Tricks](#tips--tricks)) is refused, so the journey sensors stay empty.

You can fill them on demand:

1. Go to the integration's **Configure** options and enter the **owner account username and password**.
2. Press the **Pull Journey Log (Owner)** button, or call the `zeekr_ev.refresh_journey_owner` service (optional `vin`).

The integration logs in once as the owner, fetches the trip log, and keeps it until the next pull. Regular polling still uses the shared account. The Journey Log sensor has an `owner_pulled_at` attribute showing when it was last pulled.

> **Note:** Zeekr allows one session per account, so a pull **signs the owner's phone out of the Zeekr app**. A persistent notification reminds you to log back in.

The pull walks back through the full history (up to a year), and pulled trips are stored, so they survive a restart without another pull.

### Places & dwell time

The **Places** sensor groups where trips end (within ~150 m) and adds up the time parked between trips, so you can see where the car spends its time. Its state is the number of places; the `places` attribute lists each with `visits`, `total_dwell_min`, `avg_dwell_min` and its location, most time first. It's worked out from the journey log, so it fills in after an owner pull.

### Routes and the Trips page

Trip routes (GPS trackpoints) are owner-only too. **Pull All Routes** fetches the route of every stored trip in **one** owner login (one phone sign-out) and stores them, so you can browse them later with no further pulls. Call `zeekr_ev.pull_owner_routes`, or use the button on the Trips card.

A **Zeekr Trips** page appears in the sidebar automatically — nothing to install or configure. It shows a map and a table of every stored trip that you can search, filter (minimum distance, date range) and sort. Click a trip to draw its route on the map (green dot = start, red = end); trips with a stored route have a green dot in the table. The map tiles (OpenStreetMap) and the Leaflet map library (unpkg) are loaded from the internet. **kWh used** is an estimate (Zeekr doesn't report energy per trip): the car's whole-number average kWh/100 km × the trip distance, with the GPS route refining the car's whole-km distance by up to ±0.5 km. The status line totals km and kWh for whatever is currently filtered. Dates and times follow your Home Assistant profile (**Profile → Date format / Time format / Time zone**); pick **Day-Month-Year** for `dd/mm/yyyy`.

The same view is also available as a dashboard card if you'd rather put it on a dashboard: **Add card → search "Zeekr Trips"**, or in YAML:

```yaml
type: custom:zeekr-trips-card
vin: YOUR_VIN        # optional, defaults to the first vehicle
title: Zeekr Trips   # optional
```

The **Last Route** sensor holds the most recently pulled route (points and GeoJSON), and **Routes Cached** counts the stored routes.

### Diagnostics

**Settings → Devices & Services → Zeekr EV → ⋮ → Download diagnostics** (also on each vehicle device) gives you the raw status, charging and plan payloads from the last poll alongside every entity's state. Use it to find fields the integration doesn't expose yet.

It makes no API calls. VINs, credentials, location, contact details and hardware identifiers are redacted, the journey log is cut to the last three trips, and the device tracker state is withheld. Still, check the file before sharing it.

## Installation

### Marketplace

Home Assistant 2026.11 replaced HACS with the built-in **Marketplace** (existing HACS installs were migrated automatically). On older Home Assistant versions, the same steps work in HACS.

1. Open **Settings → Marketplace**.
2. Add `https://github.com/NBS1997/zeekr_homeassistant` as a custom repository (Integration).
3. Search for "Zeekr EV Integration" and install.
4. Restart Home Assistant.

Updates appear in the Marketplace whenever a new version is released.

### Manual

1. Copy the `custom_components/zeekr_ev` folder to your Home Assistant `config/custom_components/` directory.
2. Restart Home Assistant.

## Configuration

1. Go to Settings -> Devices & Services.
2. Click "Add Integration".
3. Search for "Zeekr EV".
4. Enter your Zeekr account email and password.

Optional owner-account credentials for the journey log are set later under the integration's **Configure** options.

### Operation durations

AC, seat heating and ventilation, and steering wheel heating durations are stored locally in Home Assistant. They are not synchronized with the mobile app because the car does not report these settings. Each command uses the duration configured in the client that starts it.

New entities default to 15 minutes for AC and seats, and 8 minutes for steering wheel heating. Existing Home Assistant values are carried over to every car during migration (a previous value of 0 becomes 1 minute, the new minimum) and may therefore differ from the mobile app defaults.

## Services

| Service | What it does |
| --- | --- |
| `zeekr_ev.get_trip_trackpoints` | Fetch GPS trackpoints for one trip with the shared account (`vin`, `trip_id`, `trip_report_time`). Zeekr usually refuses this for shared accounts; use the owner services below. |
| `zeekr_ev.refresh_journey_owner` | Pull the journey log with the owner account (optional `vin`) |
| `zeekr_ev.pull_owner_trackpoints` | Pull one trip's route with the owner account (`vin`, `trip_id`, `trip_report_time`); returns points + GeoJSON |
| `zeekr_ev.pull_owner_routes` | Pull every stored trip's route in one owner login (optional `vin`, `limit`, `refetch`) |
| `zeekr_ev.get_journey_trips` | Return all stored trips (optional `vin`); no pull |
| `zeekr_ev.get_routes` | Return stored routes (`vin`, optional `trip_id`); no pull |

Services marked "owner" log in as the owner account, which signs the owner's phone out of the Zeekr app.

## Tips & Tricks

- **Account**: Create a new account and share your car with the new account to avoid "The account is currently logged in elsewhere".
- **Secrets**: Get the secrets by decompiling the Android app.
- **Display**: Use vehicle-status-card for a good quality dashboard.

## Issues

For problems with features added in this fork, use the [fork's issue tracker](https://github.com/NBS1997/zeekr_homeassistant/issues). For everything else, see the [upstream issue tracker](https://github.com/Fryyyyy/zeekr_homeassistant/issues).

### Region lookup errors

A region lookup error does not always mean that a country is unsupported. Older
API library versions also produce it when an EU lookup request is rejected.
