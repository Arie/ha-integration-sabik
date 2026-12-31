// Pure helpers (no DOM, no Lit) so they can be unit tested under plain node.

// Entities are found by device and translation_key, never by entity_id, so
// renamed entities and a second unit both keep working.
export function findSabikDevices(hass) {
  const ids = new Set();
  for (const entity of Object.values(hass.entities || {})) {
    if (entity.platform === "sabik" && entity.device_id) {
      ids.add(entity.device_id);
    }
  }
  return [...ids];
}

export function resolveEntities(hass, deviceId) {
  const map = {};
  for (const entity of Object.values(hass.entities || {})) {
    if (
      entity.platform === "sabik" &&
      entity.device_id === deviceId &&
      entity.translation_key
    ) {
      map[`${entity.entity_id.split(".")[0]}.${entity.translation_key}`] = entity.entity_id;
    }
  }
  return map;
}

export function pickDevice(hass, config) {
  const devices = findSabikDevices(hass);
  const wanted = config && config.device_id;
  if (wanted) {
    return devices.includes(wanted) ? wanted : null;
  }
  return devices.length === 1 ? devices[0] : null;
}

// Rounded like the integration's bypass check, so 16.4 - 11.4 counts as 5.0.
export function temperatureDifference(extract, outdoor) {
  return Math.round((extract - outdoor) * 10) / 10;
}

// The click follows the manual bypass switch, not the valve: when the unit
// opened the valve itself, turning the manual bypass off would do nothing.
export function bypassState(valve, manual, automatic) {
  const manualOn = manual === "on";
  return {
    open: valve === "open",
    automatic: valve === "open" && !manualOn && automatic === "on",
    turnOn: !manualOn,
  };
}

const DEMAND_REASONS = {
  co2: "CO2",
  humidity: "humidity",
  co2_and_humidity: "CO2 and humidity",
  humidity_spike: "humidity spike",
  co2_boost: "CO2",
};

// selected: select.fan_speed; reason: sensor.demand_reason, which is absent on
// an older integration and "none"/"unavailable" when there is nothing to say.
export function demandState(selected, reason, workMode) {
  const active = selected === "demand";
  const why = DEMAND_REASONS[reason];
  const level = workMode ? `: ${workMode}` : "";
  return { active, tooltip: `Demand mode${level}${why ? ` (${why})` : ""}` };
}
