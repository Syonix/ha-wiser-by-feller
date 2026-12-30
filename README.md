# Wiser by Feller for Home Assistant

[![Testing & Linting](https://github.com/Syonix/ha-wiser-by-feller/actions/workflows/test.yml/badge.svg)](https://github.com/Syonix/ha-wiser-by-feller/actions/workflows/test.yml)
![HA Installs](https://img.shields.io/badge/dynamic/json?color=41BDF5&logo=home-assistant&label=Installs%20(opt-in%20analytics)&cacheSeconds=15600&url=https://analytics.home-assistant.io/custom_integrations.json&query=$.wiser_by_feller.total)
[![GitHub Downloads (all assets, all releases)](https://img.shields.io/github/downloads/Syonix/ha-wiser-by-feller/total?logo=github&label=GitHub%20Downloads)](https://github.com/Syonix/ha-wiser-by-feller/releases)

Use your Wiser by Feller smart light switches, cover controls and scene buttons in Home Assistant. Note that this is an unofficial integration that is not affiliated with Feller AG. All brand and product names are courtesy of Feller AG.

> [!IMPORTANT]
> This integration implements [Wiser by Feller](https://wiser.feller.ch) and not [Wiser by Schneider Electric](https://www.se.com/de/de/product-range/65635-wiser/), which is a competing Smart Home platform (and is not compatible). It es even more confusing, as Feller (the company) is a local subsidiary of Schneider Electric, catering only to the Swiss market.

## 📦 Installation
### Using the Home Assistant Marketplace
[![Open this integration in the Marketplace of your Home Assistant instance.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=Syonix&repository=ha-wiser-by-feller&category=integration)

**Click the button above** or perform the following steps:
1. Go to **Settings → Marketplace**.
2. Search for **Wiser by Feller** and open it.

> [!NOTE]
> The Marketplace requires Home Assistant 2026.11 or newer. On older versions, install the integration via [HACS](https://www.hacs.xyz/docs/use/).

### Manual installation
Copy the directory `custom_components/wiser_by_feller` into your `custom_components` directory.
If it does not exist yet, you can create it in the home assistant installation directory.

## ⚙️ Setup
> [!WARNING]
> Please make sure your Wiser setup has been fully configured by your electrician before adding it to Home Assistant. Otherwise, naming and categorizing all the devices can be very time-consuming and confusing.

Home Assistant should ✨automagically✨ discover your µGateway and suggest to set it up. If not, you can follow these steps to connect manually:

1. Go to Settings → Devices & services and click **"Add Integration"**.
2. Search for **Wiser by Feller**
3. Enter the **IP address** of your µGateway.\
   ***Important:** If you have multiple home assistant installations or other applications that connect to your µGateway, make sure to use a unique username (e.g. `homeassistant` and `ha-testbench`) for each installation. Connecting with the same username on a second installation leads to the first one being de-authorized.*
4. Fill in the **username** you would like home assistant to claim with the Gateway.
5. The buttons on your µGateway should start **flashing purple and pink**. Press one of them within 30 seconds

> [!TIP]
> When you connect your gateway, all your settings (room and device names, scenes, etc.) are copied over from the user you pick (for a normal install that's either the installer (`installer`, via Wiser eSetup app) or the end user (`admin`, via Wiser Home app).
>
> If you add more scenes with the Wiser eSetup or Wiser Home app, you need to reconnect the user (Note: This is currently under development).

### Configuration
#### Allow missing µGateway data
By default, the setup fails, if fields like `fw_version` or `serial_nr` are missing for devices in the API response. Enable this option for debug purposes to disable the check. See [this Wiser API GitHub issue for more details](https://github.com/Feller-AG/wiser-api/issues/43).

> [!CAUTION]
> Use with caution, this can affect entity IDs and functionality! You should always check the actual API output manually before checking this checkbox.

#### Rain, hail & window sensor platform (`binary_sensor_domain`)
Controls whether rain, hail, and window sensors are exposed under `binary_sensor` (default for new installations) or kept under `sensor` (legacy compatibility). Existing v1 installations that already have `sensor.*` rain, hail, or window entities are automatically migrated to `sensor` so automations and dashboards never break. Changing this option removes stale entities from the previous platform and reloads the integration automatically.

## 🗑️ Removal
To remove the integration from Home Assistant:

1. Go to **Settings → Devices & services**.
2. Find **Wiser by Feller** and click on it.
3. Click the three-dot menu (⋮) in the top-right corner and select **Delete**.

This removes all entities, devices, and configuration associated with this integration. Your Wiser setup is not affected, devices continue to work normally through the Wiser app.

If you installed via the Marketplace and want to remove the files:
1. Go to **Settings → Marketplace** and open **Wiser by Feller**.
2. Click the three-dot menu (⋮) in the top-right corner and select **Uninstall**.
3. Restart Home Assistant if prompted.

## 🧰 Basic functionality
Wiser by Feller devices always consist of two parts: The control front and the base module. There are switching base modules (for light switches and cover controllers) and non-switching base modules (for scene buttons and secondary controls).

Learn more about Wiser devices on the [official website](https://wiser.feller.ch) and [API documentation](https://github.com/Feller-AG/wiser-tutorial).

## 🚀 Features
Here's what the integration currently supports:

### ✨ Seamless setup & autodiscovery
After you've installed the integration, Home Assistant will autodetect your µGateway and suggest installing it. Based on your network it might be possible that you have to manually enter its hostname or IP address.

You can also give your installation a unique username and select from which user you want to copy scenes and settings from. Room assignments are automatically suggested on setup, as long as their names match between Home Assistant and Wiser.

### 💡 Devices and Entities
A Wiser device is a physical piece of hardware in your installation, such as a light switch or a cover controller. A load is the thing it controls, e.g. a light, an awning, or a heating valve. A single Wiser device can have one load, two loads, or six loads in the case of the heating controller.

In Home Assistant, each load is represented as its own device. This means a Wiser light switch with two loads will appear as two separate Home Assistant devices.

Some Wiser devices have no loads at all, such as scene buttons or secondary switches ("Nebenstellen"). These are still represented as a single Home Assistant device. They only have the identify entity but are also selectable in the status LED service (see [below](#-status-leds)).

### 🕹️ Identify buttons for devices
You can ping (identify) any device, which makes their button illumination flash for a short amount of time.

### 🌅 Trigger Wiser scenes
Wiser scenes are integrated as native Home Assistant scenes, allowing to trigger them like any other scene as well as use them in automations.

### 🔄 Websocket Updates
The integration listens to state changes via a Websocket, leading to near-instant updates in Home Assistant

### 🚨 Status LEDs
Wiser by Feller devices have customizable status LEDs that can indicate load states or system status. The integration supports two ways to control these LEDs. For detailed information on both methods, including examples and advanced features, see the [LED Control documentation](docs/led-control.md).

### 🎛️ Button Events
Physical button presses fire a Home Assistant event you can use in automations (click, long press, release). For detailed information, see the [Button Events documentation](docs/button-triggers.md).

### 🚩 System Flags
System flags are user-defined booleans on the µGateway that can be used in Wiser jobs and conditions (e.g. a holiday mode). They appear as switches in Home Assistant, and the integration provides actions to create, rename and delete them, as well as to assign them to Wiser scenes so scene button LEDs reflect the flag state. For detailed information, see the [System Flags documentation](docs/system-flags.md).

### ⬆️ Firmware Updates
The µGateway regularly checks the Feller cloud for new firmware and downloads it in the background. Once new firmware is ready to install, the µGateway's **Firmware** update entity shows it in Home Assistant's update list, including which device types will be updated. Its release notes list the installed and new firmware per device type, followed by [Feller's changelog](https://github.com/Feller-AG/wiser-api/blob/main/CHANGELOG.md) for all µGateway versions since the installed one. Installing it updates the µGateway and all devices with new firmware at once. The µGateway reboots during the update, and the affected devices are briefly unavailable.

The **Firmware release channel** select on the µGateway device switches between the official and the preview release channel.

### ⚠️ Device Faults
Devices report faults of their outputs, such as an over-current, a short circuit on the DALI bus or a blind that does not reach its end position. Each load has a **Fault** problem sensor (with the fault codes as attribute), and every pending fault is also shown as a repair in Home Assistant. Faults clear automatically once the device reports the output without the error. Requires µGateway firmware 6.0.50 or newer.

### 📱 Touch Display Settings
Devices with a touch display, such as the touch thermostat, expose their display settings as configuration entities: display brightness, display timeout and touch lock, plus the CO₂ warning and alarm levels and waking the display on a CO₂ warning on devices with a CO₂ sensor. The settings are read when the integration starts. Changes made in Home Assistant are applied immediately; changes made elsewhere (e.g. in the Wiser eSetup app) show up after reloading the integration.

### 🌡️ Heating and Cooling Operation
HVAC groups with a thermostat get a **Heating/cooling** select to allow heating and cooling, heating only or cooling only. This is useful to block heating in summer or cooling in winter, e.g. with an automation that follows the season.

### 🧩 Use Cases
Recipes that combine several features into something useful: toggling a non-Wiser light (e.g. a Hue lamp) with a Wiser button including LED feedback, turning button LEDs into a status display, night orientation lighting, long-press and double-tap gestures, weather-aware shading and a garage door that shows whether it's open. See the [Use Cases documentation](docs/use-cases.md).

### 🧰 Housekeeping
The integration automatically prompts you to re-connect if there is any authentication error.

## 📱 Supported devices
| Feature / module | Gen A (`µGW` API v5) | Gen B (`µGW` API v6) |
| --- | :---: | :---: |
| On/off & dimming lights (`light`) | ✅ | ✅ |
| DALI, tunable white & RGBW lights (`light`) | ✅ | ✅ |
| Switches & system flags (`switch`) | ✅ | ✅ |
| Motors, shades, awnings & venetian blinds (`cover`) | ✅ | ✅ |
| Impulse switches & identify buttons (`button`) | ✅ | ✅ |
| Wiser native scenes (`scene`) | ✅ | ✅ |
| µGateway health sensors (`sensor`) | ✅ (except `core_temp`) | ✅ |
| Room & weather sensors (temperature, illuminance, humidity, CO₂, wind, rain, hail, window) | ❌ | ✅ |
| HVAC groups & heating/cooling operation (`climate`, `select`) | ❌ | ✅ |
| Touch display settings (`number`, `switch`) | ❌ | ✅ |
| Device fault memory (`binary_sensor`, repairs) | ❌ | ✅ (fw 6.0.50+) |
| Firmware updates & release channel (`update`, `select`) | ❌ | ✅ |
| Button events & LED overrides | ❌ | ✅ (fw 6.0.41/42+) |
| Optional API capabilities (westgroups, schedulers, timers, conditions, scripts, GPS time, cover protection) | ❌ | ✅ (auto-detected, disabled by default) |

## 🔁 Data updates
- **Real-time push (WebSocket):** Load, sensor, HVAC group, system flag, device fault, button press, weather protection (`westgroup`), topology (`database_hash`), and firmware updater events arrive immediately over the µGateway WebSocket connection using Home Assistant's shared aiohttp session.
- **Fallback poll (every 30 seconds):** Refreshes live states and reconnects the WebSocket if it went idle.
- **Diagnostic poll (every 10 minutes):** Refreshes system health, pending device faults, Gen B diagnostics, device `last_seen`, and optional GPS time config (404 responses are cached so unsupported endpoints are not re-probed).
- **Hourly poll (every 1 hour):** Fetches firmware update status and the active firmware release channel independently.
- **Setup / topology refresh only:** Static metadata (loads, rooms, devices, impulse subtypes, scenes, jobs, touch display settings, HVAC group operation exclusions, and managed buttons) is loaded at setup and re-fetched when the gateway emits a `database_hash` change or the integration is reloaded.

## 🩺 Troubleshooting
- **Enable debug logging:** Add the following to `configuration.yaml` (or enable debug logging on the integration card in **Settings → Devices & services → Wiser by Feller**):
  ```yaml
  logger:
    default: warning
    logs:
      custom_components.wiser_by_feller: debug
      aiowiserbyfeller: debug
  ```
- **WebSocket disconnects or stale states:** The integration logs a warning when the WebSocket becomes idle and an info message once it reconnects. Check `websocket_connected` in the diagnostics download and verify the µGateway is reachable over TCP/HTTP without VLAN or firewall blocking.
- **Download diagnostics:** Open **Settings → Devices & services → Wiser by Feller → (⋮) → Download diagnostics** (or on any device page). Sensitive fields (`token`, serial numbers, host/IP, username, `import_user`, MAC/BSSID, titles, and names) are automatically redacted.
- **Incomplete device data or missing µGateway:** See the FAQ below and use the repair flow on firmware `6.0.40+` before resorting to *Allow missing µGateway data*.

## 🛣️ Roadmap
All planned features have been implemented 🎉

Let me know if you are missing any functionality by [opening an issue](https://github.com/Syonix/ha-wiser-by-feller/issues/new?template=feature_request.yml).

## 🛟 Frequently asked questions
### Setup error `Invalid API response: Device 00012345 has an empty field c.comm_ref!`
This is a known bug in the Wiser µGateway firmware. The integration will now offer to fix the issue with one click (requires µGateway firmware version 6.0.40 or newer).
Refer to issue [#48](https://github.com/Syonix/ha-wiser-by-feller/issues/48) and [Feller-AG/wiser-api#43](https://github.com/Feller-AG/wiser-api/issues/43) for more in-depth information.

### Setup error `The API returned the error 'no site info'.`
This happens if your Wiser system has not been finalized by an electrician / installer.
This process includes naming all the loads, setting up rooms, assigning loads to rooms, etc.
To resolve this, please ask your electrician / installer to finalize the setup using the [Wiser eSetup app](https://www.feller.ch/de/feller-apps),
or refer to https://github.com/Feller-AG/wiser-api/issues/49 for more information on using the API to finalize the system.

## ⚠️ Known issues
- As of right now, the µGateway API only supports Rest and Websockets. MQTT is implemented, [but only for the proprietary app](https://github.com/Feller-AG/wiser-api/issues/23).
- While Home Assistant supports updating the state of multiple devices at once, it does not support controlling multiple devices together. Home Assistant scenes will therefore always update one device after another, while Wiser native scenes will update all devices in parallel. For an optimal experience it is therefore recommended to maintain scenes in Wiser and trigger them with Home Assistant.
- By default, a heating controller is exposed to HA as a heating device. If your heating source also supports cooling, HA will dynamically update the supported modes from heating and off to cooling and off. This was decided because unlike a split system, a heating system like this will not be able to quickly switch between heating and cooling, thus the mode heating/cooling is not correct. Switching between modes currently requires you to reload the dashboard.
- The Wiser API allows for custom blink pattern, duration and color for load (e.g. light outputs) pinging. For load-less devices (sensor-only or secondary controls), the API currently only supports pinging by blinking once in yellow.
