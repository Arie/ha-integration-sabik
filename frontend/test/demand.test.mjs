import { test } from "node:test";
import assert from "node:assert/strict";
import { demandState } from "../src/resolve.js";

test("CO2 reason names the reason and the level", () => {
  const d = demandState("demand", "co2", "medium");
  assert.equal(d.active, true);
  assert.equal(d.tooltip, "Demand mode: medium (CO2)");
});

test("humidity spike reason", () => {
  assert.equal(demandState("demand", "humidity_spike", "boost").tooltip, "Demand mode: boost (humidity spike)");
});

test("CO2 boost reason", () => {
  assert.equal(demandState("demand", "co2_boost", "boost").tooltip, "Demand mode: boost (CO2)");
});

test("combined and humidity reasons", () => {
  assert.equal(demandState("demand", "co2_and_humidity", "high").tooltip, "Demand mode: high (CO2 and humidity)");
  assert.equal(demandState("demand", "humidity", "high").tooltip, "Demand mode: high (humidity)");
});

test("reason none shows only the level", () => {
  const d = demandState("demand", "none", "low");
  assert.equal(d.active, true);
  assert.equal(d.tooltip, "Demand mode: low");
});

test("another speed is not demand mode", () => {
  assert.equal(demandState("medium", "unavailable", "medium").active, false);
});

test("missing reason (older integration) does not throw", () => {
  const d = demandState("demand", undefined, "low");
  assert.equal(d.active, true);
  assert.equal(d.tooltip, "Demand mode: low");
});

test("unavailable reason is ignored", () => {
  assert.equal(demandState("demand", "unavailable", "low").tooltip, "Demand mode: low");
});
