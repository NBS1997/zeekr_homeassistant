# Zeekr EV Integration for Home Assistant

This is a custom integration for Zeekr Electric Vehicles for Home Assistant. It uses the [zeekr_ev_api](https://github.com/Fryyyyy/zeekr_ev_api) library.

> **About this fork:** this is a fork of [Fryyyyy/zeekr_homeassistant](https://github.com/Fryyyyy/zeekr_homeassistant), developed and tested against an Australian Zeekr 7X (OS 2.1.1e). It adds extra sensors, more reliable remote commands, diagnostics, the owner-only trip history and GPS routes, a Places (dwell time) sensor, and a **Zeekr Trips** sidebar page with a map. See [What this fork adds](#what-this-fork-adds) below.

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
- **Zeekr Trips page**: A sidebar page (also available as a dashboard card) with a map and a searchable, sortable list of every trip. Click one to see its route. Shows estimated kWh used per trip and totals for the filtered trips.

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
- **Online-device heartbeat.** Before each command, the integration tells Zeekr that Home Assistant is the account's online device (`app/hb`), as the official app does. The car may only act on cloud commands from the online device. The heartbeat is per account, so it doesn't affect the owner's phone. Turn it off under **Configure** if it causes trouble. (From [stormshaker's fork](https://github.com/stormshaker/zeekr_homeassistant/tree/command-result).)
- **Charge limit confirmed by the car.** After setting the charge limit, the integration re-reads it from the car about 15 and 30 seconds later, as the official app does. The Charging Limit entity's `last_command_*` attributes show whether the car confirmed it, and a `zeekr_ev_command_result` event is fired with the outcome. If the car doesn't confirm, the entity goes back to what the car reports.

### Adaptive polling

- **Faster while driving.** While the car is on or moving, it's polled every 60 seconds (set under **Configure**; 0 turns it off, minimum 15 s), so location, speed and battery follow the drive. It goes back to the normal interval once parked. (Idea from [DD007De's fork](https://github.com/DD007De/zeekr_homeassistant).)
- **Lighter while asleep.** Each poll is a status request plus about seven others (charging, plans, journey log, remote state and so on). While the car is in deep sleep and unplugged none of those can change, so only the status is fetched and the rest is reused. Everything is still refreshed on the way into sleep, after any command, when you press **Poll Vehicle Data**, and at least every 60 minutes. Turn it off under **Configure**. (From [roebenk's fork](https://github.com/roebenk/zeekr_homeassistant/tree/smart-polling).)

### Owner-account journey log

Zeekr only gives the trip history to the car's **owner** account. A shared account (the recommended setup, see [Tips & Tricks](#tips--tricks)) is refused, so the journey sensors stay empty.

You can fill them on demand:

1. Go to the integration's **Configure** options (the cog on the integration page, not **Reconfigure**) and enter the **owner account username and password**.
2. Press the **Pull Journey Log (Owner)** button, or call `zeekr_ev.refresh_journey_owner` (optional `vin`).
3. Then press **Pull All Routes** on the [Zeekr Trips page](#routes-and-the-zeekr-trips-page) to fetch every trip's GPS route.

Do steps 2 and 3 back to back. Zeekr allows one session per account, so each owner pull **signs the owner's phone out of the Zeekr app**. Doing both together means signing back in once. A persistent notification reminds you.

The integration logs in once as the owner, fetches the trip log and logs out. Regular polling still uses the shared account. The pull walks back through up to a year of history (the API ignores page numbers, so it pages by date), and pulled trips are stored, so a restart doesn't need another pull. The Journey Log sensor's `owner_pulled_at` attribute shows when it was last pulled, and `total_trips` shows how many the server has.

### Places & dwell time

The **Places** sensor groups where trips end (within ~150 m) and adds up the time parked between trips, so you can see where the car spends its time. Its state is the number of places; the `places` attribute lists each with `visits`, `total_dwell_min`, `avg_dwell_min` and its location, most time first. It's worked out from the journey log, so it fills in after an owner pull.

### Routes and the Zeekr Trips page

Trip routes (GPS trackpoints) are owner-only too. **Pull All Routes** fetches the route of every stored trip in **one** owner login (one phone sign-out) and stores them, so you can browse them later with no further pulls. Trips that already have a route are skipped, so running it again after new trips only fetches the new ones. Use the button on the Zeekr Trips page or call `zeekr_ev.pull_owner_routes`.

The **Zeekr Trips** page is added to the sidebar automatically when the integration loads. There's nothing to install or configure.

- **Map:** opens on the car's last known position. Click a trip to draw its route, with a green dot at the start and a red dot at the end.
- **Table:** every stored trip, sortable by any column. Filter by date text, minimum km, and a date range. A green dot on a row means its route is stored.
- **Columns:** start, km, duration, average km/h, average kWh/100 km, and kWh used.
- **Totals:** the line under the table shows trips, km and kWh used for whatever is currently filtered.
- **kWh used** is an estimate. Zeekr doesn't report energy per trip, only a whole-number average kWh/100 km and whole-number km. kWh used = average kWh/100 km × distance ÷ 100, where the distance is the car's km refined by the GPS route length within ±0.5 km. Average kWh/100 km is shown to one decimal place, but the car only gives whole numbers.
- **Dates and times** follow your Home Assistant profile (**Profile → Date format / Time format / Time zone**). Pick **Day-Month-Year** for `dd/mm/yyyy`. "System" uses the browser's format, which in Chrome is often US month-first.
- **Internet:** the map tiles come from OpenStreetMap and the Leaflet map library from unpkg.

The same view is also available as a dashboard card: **Add card → search "Zeekr Trips"**, or in YAML:

```yaml
type: custom:zeekr-trips-card
vin: YOUR_VIN        # optional, defaults to the first vehicle
title: Zeekr Trips   # optional
```

The **Last Route** sensor holds the most recently pulled route (points and GeoJSON). **Routes Cached** counts the stored routes, with their keys in the `route_keys` attribute.

> **Trip IDs repeat.** Zeekr's `tripId` is a per-day counter that restarts at 1 each day, so it doesn't identify a trip on its own. A trip is the pair (`reportTime`, `tripId`), and routes are stored under `"<reportTime>_<tripId>"`. Pass `trip_report_time` with `trip_id` to the route services to get the right trip. Routes stored by versions before 20261221 are re-keyed automatically on startup.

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

### Updating

1. **Settings → Marketplace**, find **Zeekr EV Integration**, then **⋮ → Refresh information**. The Marketplace only re-reads GitHub on its own schedule, so a new release can take a while to appear without this.
2. Install the update and restart Home Assistant.
3. **Reload any open browser tab** (F5) after the restart. Home Assistant reconnects without reloading the page, so an open tab keeps running the old Zeekr Trips page code until you do.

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
| `zeekr_ev.get_routes` | Return stored routes (`vin`, optional `trip_id` and `trip_report_time`); no pull |

Services with "owner" in the name log in as the owner account, which signs the owner's phone out of the Zeekr app. `trip_id` restarts at 1 each day, so pass `trip_report_time` with it; both are in each trip from `get_journey_trips` or the Journey Log `trips` attribute.

## Tips & Tricks

- **Account**: Create a new account and share your car with the new account to avoid "The account is currently logged in elsewhere".
- **Secrets**: Get the secrets by decompiling the Android app.
- **Display**: Use vehicle-status-card for a good quality dashboard.

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| A new version doesn't show in the Marketplace | It hasn't re-read GitHub yet. **⋮ → Refresh information** on the Zeekr EV Integration row |
| Zeekr Trips map tiles scattered or misaligned after an update | The tab is still running the old page code. Reload it (F5) |
| Zeekr Trips map blank, or tiles say "Access blocked" | Versions before 20261219 were blocked by OpenStreetMap. Update. Otherwise check the browser can reach `tile.openstreetmap.org` and `unpkg.com` |
| Only 50 trips, or Journey Log `total_trips` is higher than its state | The history was pulled before 20261219, which only fetched the newest page. Press **Pull Journey Log (Owner)** again |
| A trip shows the wrong route (wrong length, start or end) | Routes stored before 20261221 could collide because trip IDs repeat daily. Update, then **Pull All Routes** to fetch any routes that were overwritten |
| Dates show month-first (`12/6/2026`) | Set **Profile → Date format → Day-Month-Year** |
| Journey Log, Places and routes are empty | They need the owner account. Set the owner credentials in **Configure** and run the owner pulls |
| "The account is currently logged in elsewhere" (079021) | Something else is using the same account. Use a separate shared account for Home Assistant (see Tips & Tricks); the integration retries once a minute |

## Issues

For problems with features added in this fork, use the [fork's issue tracker](https://github.com/NBS1997/zeekr_homeassistant/issues). For everything else, see the [upstream issue tracker](https://github.com/Fryyyyy/zeekr_homeassistant/issues).

### Region lookup errors

A region lookup error does not always mean that a country is unsupported. Older
API library versions also produce it when an EU lookup request is rejected.
