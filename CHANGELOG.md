# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.3.0] - 2026-12-31

### Added
- CO2 boost: a new set point, `number.sabik_co2_boost_threshold`, lets demand mode switch boost on when CO2 keeps rising at high speed. It is off (0) by default.
- The README lists the supported units: Sabik 210, 350, 500 and 600, including the enthalpy (E) and RF versions.

### Changed
- The minimum Home Assistant version is now 2026.11.0, the first release that always ships pyserial, which the setup dialog needs to list serial ports.

## [0.2.2] - 2026-12-21

### Changed
- The integration icon now shows the card's crossing air ducts.

## [0.2.1] - 2026-12-21

### Added
- An icon for the integration, shown in Home Assistant and HACS.

## [0.2.0] - 2026-12-21

### Added
- Demand mode: a fifth fan speed choice that sets low, medium or high from CO2 and humidity. It is available on the fan speed select, the fan presets and the card.
- An options dialog (Settings → Devices & services → Sabik → Configure) to pick the CO2 sensors and extra humidity sensors for demand mode.
- Five set points for demand mode: CO2 medium and high, humidity medium and high, and the humidity spike rise.
- Spike boost: demand mode switches boost on during a humidity spike, such as a shower.
- Sensors for demand mode: the reason for the current speed, indoor and outdoor absolute humidity, and a drying possible binary sensor.
- A demand mode button on the card.

## [0.1.0]

First release: a native Home Assistant integration that replaces the MQTT
bridge and the separate Sabik Card.

### Added
- Direct Modbus connection over USB/serial, RTU over TCP (ser2net or a gateway) or Modbus TCP, set up in the UI.
- Fan, sensors, switches, selects, numbers and buttons for the unit.
- Binary sensors for automatic bypass (DI 15) and the boost contact (DI 28), which the bridge read but never published.
- Sabik card built into the integration, with an optional room temperature and humidity line.
- One-click repair, "Migrate from the Sabik MQTT bridge", that moves the old MQTT entities to the new integration, keeping their entity IDs, history and customisations (name, icon, area, labels, aliases, hidden or disabled, voice exposure, display precision and unit).

### Changed
- Voltage sensors now report volts (raw value divided by 10). Their long-term statistics jump once at the switch-over.
- Boost status: confirmed on hardware that DI 29 = 1 means boost is active, although the register documentation says the opposite. The behaviour is unchanged from the bridge.
- Fan speed shows unknown instead of falling back to "medium".
- The bypass temperature-difference threshold accepts 3.0 and 6.0.
- Switching the automatic work mode on or off also leaves snooze, as the bridge's mode command did.
- The card's bypass button follows the manual bypass switch instead of the valve position, and its tooltip shows when the unit opened the bypass itself.

### Fixed
- Clock sync works. It is written as six single-register writes, because the unit applies a multi-register write but never answers it.

### Known issues
- After migration the Home Assistant log shows "Cannot rename statistic_id ... already in use" recorder errors. This is expected and harmless: history stays on the old entity IDs.
- If the Sabik device has an area (the migration copies the old device's area), entities added by later updates get the area in their entity ID, for example `binary_sensor.zolder_sabik_automatic_bypass`. Rename them by hand if you want them to match.

[0.3.0]: https://github.com/Arie/ha-integration-sabik/releases/tag/v0.3.0
[0.2.2]: https://github.com/Arie/ha-integration-sabik/releases/tag/v0.2.2
[0.2.1]: https://github.com/Arie/ha-integration-sabik/releases/tag/v0.2.1
[0.2.0]: https://github.com/Arie/ha-integration-sabik/releases/tag/v0.2.0
[0.1.0]: https://github.com/Arie/ha-integration-sabik/releases/tag/v0.1.0
