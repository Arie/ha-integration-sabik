import { test } from "node:test";
import assert from "node:assert/strict";

// Regression: as an extra module the card loads before Lovelace has defined
// ha-panel-lovelace, so it must wait instead of reading a missing prototype.
test("card waits for ha-panel-lovelace before defining", async () => {
  const defined = new Map();
  const waiters = [];
  globalThis.customElements = {
    get: (name) => defined.get(name),
    define: (name, ctor) => defined.set(name, ctor),
    whenDefined: (name) =>
      defined.has(name)
        ? Promise.resolve(defined.get(name))
        : new Promise((resolve) => waiters.push({ name, resolve })),
  };
  globalThis.window = { customCards: [] };

  let settled = false;
  const loading = import("../src/sabik-card.js").then(() => {
    settled = true;
  });
  await new Promise((r) => setTimeout(r, 20));

  assert.equal(settled, false, "import must be pending until Lovelace exists");
  assert.equal(defined.has("sabik-card"), false);
  assert.equal(window.customCards.length, 1, "picker entry registered up front");

  class FakeLit {}
  FakeLit.prototype.html = (strings, ...values) => ({ strings, values });
  FakeLit.prototype.css = (strings) => strings;
  class FakePanel extends FakeLit {}
  defined.set("ha-panel-lovelace", FakePanel);
  for (const w of waiters) w.resolve(FakePanel);
  await loading;

  assert.ok(defined.has("sabik-card"));
  assert.ok(defined.has("sabik-card-editor"));
  assert.equal(
    defined.get("sabik-card").getConfigElement.name,
    "getConfigElement"
  );
  assert.equal(window.customCards.length, 1);
});

test("card renders with demand mode and no sensor.demand_reason", async () => {
  const SabikCard = customElements.get("sabik-card");
  const card = Object.create(SabikCard.prototype);
  card.config = {};
  card.loadingStates = {};
  card.fanMenuOpen = true;
  const entity = (platform_key, entity_id) => ({
    entity_id, platform: "sabik", device_id: "d1", translation_key: platform_key,
  });
  card.hass = {
    entities: {
      a: entity("fan_speed", "select.x_fan_speed"),
      b: entity("current_work_mode", "sensor.x_mode"),
    },
    states: {
      "select.x_fan_speed": { state: "demand" },
      "sensor.x_mode": { state: "medium" },
    },
  };
  const out = card.render();
  const text = JSON.stringify(out);
  assert.match(text, /Demand mode: medium/);
  assert.match(text, /fan-chevron-up/);
});
