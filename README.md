# Sabik for Home Assistant

[![Open your Home Assistant instance and add this repository to the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=Arie&repository=ha-integration-sabik&category=integration)

A native Home Assistant integration for the S&P Sabik heat recovery units: the Sabik 210, 350, 500 and 600, including the enthalpy (E) and RF versions. It is tested on a Sabik 350.

- Talks Modbus directly to the unit: over a USB/RS485 adapter on the Home Assistant host, or over the network through ser2net or an RS485 gateway.
- Ships the Sabik dashboard card, which registers itself.
- Replaces the [Ruby Modbus→MQTT bridge](https://github.com/Arie/sabik) and the [separate card](https://github.com/Arie/lovelace-sabik), with a one-click migration that keeps your entity IDs and history.

Requires Home Assistant **2026.11.0** or newer.

![The Sabik card: outdoor, exhaust, extract and supply air temperatures and humidity around the heat exchanger diagram, fan speeds, the room temperature in the middle, and the fan, filter, bypass, defrost and summer mode indicators along the bottom](https://raw.githubusercontent.com/Arie/ha-integration-sabik/master/images/sabik-card.png)

## Contents

1. [Hardware](#hardware)
2. [Install](#install)
3. [Configure](#configure)
4. [Entities](#entities)
5. [Demand mode](#demand-mode)
6. [The Sabik card](#the-sabik-card)
7. [Migrating from the MQTT bridge](#migrating-from-the-mqtt-bridge)
8. [Troubleshooting](#troubleshooting)
9. [Known limitations](#known-limitations)

## Hardware

### Supported units

| Unit | Status |
|---|---|
| Sabik 350 | Tested |
| Sabik 210, 500 and 600 | Same Modbus register list in S&P's manual, not tested |
| Enthalpy (E) and RF versions of all four sizes | Same manual and register list, not tested |

S&P publishes one installation manual for the whole series, with a single Modbus register list. The integration uses only registers from that list.

### Connection

You need an RS485 connection to the unit's Modbus port. That is connector 32 on the main circuit board, the same connector the optional SPCM (Connectair) module uses.

Connect it in one of these ways:

- **USB/RS485 adapter** plugged into the machine that runs Home Assistant (an FTDI-based adapter works well), or
- the same adapter plugged into another machine (a Raspberry Pi, a server) running **ser2net**, or
- a cheap **RS485-to-WiFi/Ethernet gateway**.

The unit's factory settings are Modbus RTU, 19200 baud, 8 data bits, even parity, 1 stop bit (8E1), slave address 1. The integration's defaults match.

**Only one client can use the bus at a time.** If anything else talks to the unit (the old MQTT bridge, a test script), stop it before adding the integration.

## Install

Sabik installs from Home Assistant's built-in Marketplace, as a custom repository.

1. Open the **Marketplace** from **Settings**, open its menu and choose **Custom repositories**. Under **Add from a GitHub link**, enter `https://github.com/Arie/ha-integration-sabik` with type **Integration**. Or click the badge at the top of this page. The Marketplace asks you to connect GitHub first if you haven't yet.
2. Find **Sabik** in the Marketplace and **Install** it.
3. Restart Home Assistant.

New versions show up as an update in Home Assistant (`update.sabik`). Each update needs a restart.

## Configure

Go to **Settings → Devices & services → Add integration** and choose **Sabik**. You are asked how the unit is connected.

### USB / serial port

Pick the adapter from the list. Prefer the `/dev/serial/by-id/...` entry: unlike `/dev/ttyUSB0` it doesn't change when you plug in other USB devices. If no adapter is listed, type the path yourself.

**Advanced settings** (collapsed, defaults are right for a factory unit):

| Setting | Default | Notes |
|---|---|---|
| Slave address | 1 | 1–247, must match the unit |
| Baud rate | 19200 | 4800, 9600, 19200 or 38400 |
| Parity | Even | Even, Odd, or None (None uses 2 stop bits, as the unit expects) |
| Poll interval | 5 s | 2–60 s; a full read takes under a second |

### Network (host:port)

Enter the **Host** and **Port** of the gateway, and pick the **Protocol**:

- **Modbus RTU over TCP (raw gateway):** for ser2net in raw mode and for gateways that pass serial bytes through unchanged. This is what most cheap gateways do.
- **Modbus TCP:** only for gateways that convert to real Modbus TCP themselves.

Advanced settings: slave address and poll interval, as above.

#### ser2net example

On the machine with the adapter, install ser2net (`apt install ser2net`) and replace `/etc/ser2net.yaml` with a single raw connection:

```yaml
%YAML 1.1
---
connection: &sabik
  accepter: tcp,5020
  enable: on
  options:
    kickolduser: true
  connector: serialdev,/dev/serial/by-id/YOUR-ADAPTER,19200e81,local
```

- `accepter: tcp,5020` listens on port 5020 on all interfaces. To listen on one address only, use `tcp,192.0.2.10,5020`. Any free port works.
- Use a plain `tcp` accepter, not `telnet` or RFC2217, and don't add a `banner`: the integration expects raw Modbus bytes.
- ser2net only opens the adapter while a client is connected.
- The Debian package ships example connections on other ports; removing them (as above) avoids exposing ports you don't use.

Restart ser2net (`systemctl restart ser2net`), then add the integration with **Network**, the machine's address, port `5020` and **Modbus RTU over TCP**.

### Test read

Before saving, the integration reads one register from the unit. If that fails you see **"No response from the unit, check wiring and settings"** and can correct the settings. See [Troubleshooting](#troubleshooting).

### Changing settings later

There is no reconfigure option yet. To change the port, host or address, delete the Sabik entry and add it again. Entity IDs and history are kept, because the new entities get the same IDs. The [demand mode](#demand-mode) settings are not kept: the sensor selection and the set points go back to their defaults and demand mode is off, so set them again afterwards.

## Entities

All entities belong to one device, **Sabik**.

**Main control**

| Entity | What it does |
|---|---|
| `fan.sabik` | On/off plus presets low, medium, high, auto, snooze and demand. Off means snooze: the unit can't be switched off fully over Modbus. Use this for voice assistants and simple automations. |

**Controls**

| Entity | What it does |
|---|---|
| `select.sabik_fan_speed` | Low, medium, high, auto or demand. Choosing a speed also leaves snooze. |
| `switch.sabik_boost` | Boost on/off (leaves snooze first). |
| `switch.sabik_snooze` | Snooze on/off. Turning snooze off resumes the previous mode. |
| `switch.sabik_manual_bypass` | Opens the bypass. Refused with a clear message when the temperatures don't allow it (outdoor and extract below their minimums, or the difference too small). |
| `switch.sabik_summer_mode` | Summer mode. Refused when the outdoor temperature is below the bypass minimum. |
| `switch.sabik_allow_automatic_bypass` | Lets the unit open the bypass by itself. |
| `switch.sabik_automatic_work_mode` | Automatic (sensor-driven) vs manual work mode. Either way it leaves snooze first. |
| `number.sabik_min_outdoor_temperature_for_bypass` | 12.0–20.0 °C |
| `number.sabik_min_extract_temperature_for_bypass` | 21.0–30.0 °C |
| `number.sabik_min_temperature_difference_for_bypass` | 3.0–6.0 °C |
| `number.sabik_manual_bypass_timer` | 1–8 h |
| `number.sabik_co2_medium_threshold`, `number.sabik_co2_high_threshold` | Demand mode set points, 400–2000 ppm. See [Demand mode](#demand-mode). |
| `number.sabik_co2_boost_threshold` | Demand mode set point, 0–2000 ppm. 0 turns the CO2 boost off. |
| `number.sabik_humidity_medium_threshold`, `number.sabik_humidity_high_threshold` | Demand mode set points, 40–95 %. |
| `number.sabik_humidity_spike_rise` | Demand mode set point, 0–20 points. 0 turns the spike boost off. |
| `button.sabik_reset_filter_alarm` | Resets the filter alarm. |
| `button.sabik_sync_clock` | Sets the unit's clock to Home Assistant's local time. |

**Sensors**

- Temperatures: extract, exhaust, outdoor, supply air (`sensor.sabik_*_air_temperature`).
- Relative humidity per air stream (`sensor.sabik_rh_extract_air`, `_exhaust_air`, `_outdoor_air`, `_supply_air`).
- Motors: RPM and control voltage, extract and supply (`sensor.sabik_rpm_*_motor`, `sensor.sabik_voltage_*_motor`, 0–10 V).
- State: bypass valve position, current work mode, defrost status, selected air volume, and the three bypass thresholds.
- Demand mode: `sensor.sabik_demand_reason` (why the fan runs at its level), and `sensor.sabik_absolute_humidity_indoor` and `sensor.sabik_absolute_humidity_outdoor` (g/m³).
- Diagnostic, disabled by default: communication error, unit clock.

**Binary sensors**

- Filter alarm, extract fan alarm, supply fan alarm, summer mode, boost status.
- Automatic bypass (the unit opened the bypass itself) and boost contact (a wired boost switch is closed).
- Drying possible (`binary_sensor.sabik_drying_possible`): on when the outdoor air is dry enough for demand mode to count humidity. Unavailable while that can't be worked out.
- Diagnostic, disabled by default: active alarms, and a fault sensor per temperature sensor.

When the unit can't be reached, all entities become unavailable. The integration keeps retrying and recovers by itself.

Entity IDs are English on every Home Assistant language; friendly names follow your language (English and Dutch are included).

## Demand mode

In demand mode the integration picks the fan speed for you, based on the CO2 and humidity in your home. Pick **Demand** on the fan speed select (`select.sabik_fan_speed`), in the fan presets of `fan.sabik`, or on the card's fan menu.

It chooses low, medium or high. It never goes below low and it never snoozes. The unit's own automatic mode is not used while demand mode runs.

The entity IDs in this section can differ on your system. If the Sabik device was already in an area when demand mode arrived with an update, Home Assistant puts that area in front, for example `number.zolder_sabik_co2_medium_threshold` for area *Zolder*. All of them are on the Sabik device page.

### Choose your sensors

Go to **Settings → Devices & services → Sabik → Configure** and pick your sensors. Both lists are optional: leave one empty and demand mode runs on the other, or on the unit's own extract humidity alone.

- **CO2 sensors:** none, one or more. The highest reading counts.
- **Extra humidity sensors:** none, one or more, for example a bathroom. The unit's own extract humidity always counts, so only add sensors for other rooms.

An extra humidity sensor is paired with the temperature sensor on its own device. If it has none, the extract air temperature is used.

CO2 and humidity each ask for a speed. The higher one wins.

### Set points

These are number entities on the Sabik device. The defaults are:

| Entity | Default | Meaning |
|---|---|---|
| `number.sabik_co2_medium_threshold` | 800 ppm | Medium speed from here |
| `number.sabik_co2_high_threshold` | 1000 ppm | High speed from here |
| `number.sabik_co2_boost_threshold` | 0 (off) | Boost from here. See [Busy house: CO2 boost](#busy-house-co2-boost). |
| `number.sabik_humidity_medium_threshold` | 70 % | Medium speed from here |
| `number.sabik_humidity_high_threshold` | 80 % | High speed from here |
| `number.sabik_humidity_spike_rise` | 6 points | Rise that counts as a spike. 0 turns spike boost off. |

The high threshold must be above the medium one, and the CO2 boost threshold above the CO2 high one unless it is 0.

### Speeding up and slowing down

The fan speeds up at once. It slows down only after the reading is well under the threshold (100 ppm for CO2, 5 points for humidity) and the speed has been held for at least 10 minutes. This keeps the fan from switching back and forth.

If a CO2 sensor stops reporting, its last request is kept for 15 minutes. After that it no longer counts. A humidity sensor that stops reporting stops counting at once.

### Humidity only counts when it helps

Ventilating only dries your home when the outdoor air holds less water than the indoor air. Demand mode compares the water per cubic metre of air (the absolute humidity). Humidity counts when outdoor air holds at least 1.0 g/m³ less than the indoor air. It stops counting when the gap falls under 0.5 g/m³.

For example, 30 °C at 80 % outside is about 24 g/m³. That is wetter than almost any indoor air, so ventilating harder would not dry anything. Demand mode then ignores humidity and follows CO2 only.

`binary_sensor.sabik_drying_possible` shows the result for the unit's extract air. `sensor.sabik_absolute_humidity_indoor` and `sensor.sabik_absolute_humidity_outdoor` show the two values. `sensor.sabik_demand_reason` tells why the fan runs at its speed: none, CO2, humidity, CO2 and humidity, humidity spike, or CO2 boost.

### Busy house: CO2 boost

High speed is the most demand mode asks for by default. With many people in the house that may not be enough, and CO2 keeps rising. Set `number.sabik_co2_boost_threshold` to let demand mode switch boost on from that level, for example 1200 ppm. Boost stops when CO2 is 100 ppm under the threshold, and the fan goes back to high.

Pick a value your home doesn't reach on a normal day, because boost is loud and uses the most power. It is off (0) by default.

If you switch boost off yourself, demand mode leaves it off until CO2 has dropped to 100 ppm under the threshold.

### Showers: spike boost

If humidity rises by 6 points or more within 10 minutes (a shower), demand mode switches boost on. Boost stops when humidity is back within 3 points of where it started, or after 30 minutes at most. Set the spike set point to 0 to turn this off. A spike only counts when drying is possible.

If you switch boost off yourself during a spike, demand mode leaves it off until that spike is over.

Saving the options dialog or restarting Home Assistant ends a running shower boost. For 5 minutes after that the drying check is paused, so humidity doesn't count and no new spike is seen.

### What ends demand mode

- Picking low, medium, high or auto.
- Switching the automatic work mode on or off.
- Changing the speed on the unit's own remote.

Snooze and boost only pause it. Demand mode picks up again when you end the snooze or the boost.

A boost you switch on yourself pauses demand mode until you switch it off, even though the fan speed select still shows demand.

## The Sabik card

The card comes with the integration. There's nothing to install and no resource to add.

**Add it:** edit a dashboard, **Add card**, search for **Sabik**. In YAML dashboards `type: custom:sabik-card` works.

**Options**, all set in the visual editor:

| Option | Meaning |
|---|---|
| Device | Which Sabik unit. Only asked for when you have more than one. |
| Room temperature sensor | Optional. Shown at the top of the middle column. |
| Room humidity sensor | Optional. Shown under the room temperature. |

YAML equivalent:

```yaml
type: custom:sabik-card
room_temperature_entity: sensor.living_room_temperature
room_humidity_entity: sensor.living_room_humidity
```

The card's buttons use the integration's entities: the fan menu sets the fan speed (including demand mode), the icons toggle boost, snooze, bypass and summer mode. Bypass and summer mode are greyed out when the temperatures don't allow them. When the unit opened the bypass itself, the bypass tooltip says so, and a click turns on the manual bypass instead of doing nothing. Errors appear as a notification at the bottom of the screen.

## Migrating from the MQTT bridge

If you used the Ruby bridge ([Arie/sabik](https://github.com/Arie/sabik)) and the old card ([Arie/lovelace-sabik](https://github.com/Arie/lovelace-sabik)), the integration moves you over in one step. Your entity IDs stay the same, so dashboards, automations, history and long-term statistics keep working.

**What is carried over** from each old entity: its entity ID (also if you renamed it), name, icon, area, labels, voice-assistant aliases, Assist exposure, hidden or disabled state, and display precision or unit you set yourself. The old device's area and name are copied to the new Sabik device.

**What is not carried over:** the old `climate` entity ("Sabik Ventilation"). It had no real climate function; use `fan.sabik` instead.

### Steps

1. **Make a backup** (Settings → System → Backups).
2. **Stop and disable the bridge**, so it doesn't start again after a reboot:
   - Docker: `docker compose down` in the bridge folder.
   - systemd: `systemctl --user disable --now sabik-mqtt.service` (or whatever you named the service).
3. **Install and configure the integration** as described above. If the bridge had the adapter, use the same adapter path; or point the integration at ser2net.

   Right after setup you'll see the new entities with a `_2` suffix (for example `sensor.sabik_extract_air_temperature_2`), because the old MQTT entities still hold the original IDs. That's expected; the next step fixes it.
4. **Run the migration.** Go to **Settings → System → Repairs** and open **Migrate from the Sabik MQTT bridge**.
   - The first step checks that the bridge is really stopped. If it published anything in the last 30 seconds you get "The bridge still looks like it is running"; stop it, wait half a minute and try again.
   - The confirm step clears the bridge's MQTT discovery topics, removes the old MQTT entities and devices, and gives the new entities the old IDs.
   - The summary shows how many entities were renamed and removed, and lists any that couldn't be renamed.
5. **Remove the old card**, or it may load instead of the new one:
   - In the Marketplace, uninstall **Sabik Card**.
   - In **Settings → Dashboards → ⋮ → Resources**, delete any remaining `sabik-card.js` resource (for example `/local/lovelace-sabik/sabik-card.js` if you installed it by hand).
   - If your resources are in YAML (`lovelace:` → `resources:` in `configuration.yaml`), that page can't edit them. Remove the `sabik-card.js` line from the YAML and restart Home Assistant.
   - If you installed the card by hand, you can delete the leftover `config/www/lovelace-sabik/` folder. Nothing loads it once the resource is gone.
   - Reload the dashboard with a hard refresh (Ctrl+Shift+R); in the companion app, use **Reload resources** or restart the app.
   - To check which card is loaded, edit a Sabik card. The new card opens a visual editor with the room sensor fields; the old card only offers YAML. If you still see the old one, a resource is left over.
6. **Set the room sensors on your cards.** The old card had the room temperature sensor hardcoded; the new one asks for it. Edit each Sabik card and pick the room temperature (and optionally humidity) sensor. An old `entity:` line on the card can be removed; it's not used.
7. **Update automations** that used the old climate entity (`climate.sabik_ventilation`, or `climate.sabik_ventilation_sabik_ventilation` depending on your setup) to use `fan.sabik`, `select.sabik_fan_speed` or the switches.

### What to expect afterwards

- Home Assistant's log shows a burst of recorder messages at the moment of migration, like *"Cannot rename statistic_id `sensor.sabik_..._2` … already in use"* and *"Cannot migrate history for entity_id …"*. These are harmless: they mean Home Assistant kept the existing history on the original IDs and dropped the few minutes of `_2` history.
- **Motor voltage** now reports real volts (0–10 V) instead of the raw 0–100 value, so its long-term statistics show one jump at the switch-over. The card still shows the motors as a percentage, as before.
- **Fan speed** shows *unknown* when the unit reports a value it doesn't map, instead of pretending it's *medium*.
- **Entities added by later updates** may get the area in their ID. The migration copies the old device's area to the Sabik device, and Home Assistant puts that area in front of the ID of any entity added to the device later (for example `binary_sensor.zolder_sabik_automatic_bypass` for area *Zolder*). The migrated entities keep their IDs. To match the rest, rename the new entity in its settings (⚙ → Entity ID). The card finds entities by device, so it works either way.

### If the old MQTT entities come back

If MQTT wasn't running during the migration, the bridge's discovery topics couldn't be cleared and the summary says so. If the old `sabik` MQTT entities reappear later, restart Home Assistant and run the repair again. It's safe to run more than once.

## Troubleshooting

**"No response from the unit, check wiring and settings"**

- Make sure nothing else uses the adapter (the bridge, another integration, a script).
- Serial: check the adapter path, baud rate 19200, parity Even, slave address 1. Swap the RS485 A/B wires if you've never had a response.
- Network: check host and port, and that the protocol matches the gateway (ser2net raw → **Modbus RTU over TCP**). From another machine, `nc -vz HOST PORT` should connect.

**Entities are unavailable after it worked before.** The unit or the gateway stopped answering. The integration retries every poll interval and recovers by itself; the log shows one "Error fetching sabik data" line and a "Fetching sabik data recovered" line.

**The dashboard still shows the old card.** An old `sabik-card.js` resource is still loaded. See migration step 5.

**Debug logging.** The integration keeps pymodbus quiet during outages so the log doesn't fill up. For the integration's own debug messages, use Settings → Devices & services → Sabik → ⋮ → **Enable debug logging**. To also see pymodbus' low-level messages, set both loggers in `configuration.yaml` and restart Home Assistant:

```yaml
logger:
  logs:
    custom_components.sabik: debug
    pymodbus: debug
```

## Known limitations

- No reconfigure option yet: delete and re-add the entry to change connection settings. This resets the demand mode settings.
- Week programs and other registers the old bridge didn't use aren't exposed.
- Silencing pymodbus applies to the whole process, so it also quiets Home Assistant's built-in Modbus integration if you use that too. Enabling debug logging from the UI later doesn't undo this; use the `configuration.yaml` example under [Troubleshooting](#troubleshooting).

## Credits

The card is based on [wichers/lovelace-comfoair](https://github.com/wichers/lovelace-comfoair). Released under the MIT license.
