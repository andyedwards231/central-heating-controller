import assert from "node:assert/strict";
import test from "node:test";
import { createHass, FORECAST, STATUS } from "./fixtures.mjs";

// Enough of a browser to draw the first version of the card.
globalThis.HTMLElement = class {
  attachShadow() { return (this.shadowRoot = { innerHTML: "", querySelector: () => null }); }
};
const registry = new Map();
globalThis.customElements = { define: (name, type) => registry.set(name, type), get: (name) => registry.get(name) };
globalThis.window = globalThis;
await import("../../www/central-heating-controller-card.js");
const Card = registry.get("central-heating-forecast-card");

const point = (minute, demand, target = 20) => ({
  datetime: new Date(Date.UTC(2026, 9, 24, 23, minute)).toISOString(),
  temperature: 18 + minute / 100, target_temperature: target, heating_demand_percent: demand,
});
const forecast = (points = [point(0, 13), point(5, 0)], extra = {}) => ({
  state: "19", attributes: { forecast: points, confidence: "learning", ...extra },
});

/** A drawn card that counts how often it is drawn again. */
function kiosk(state = forecast(), config = {}, hass = {}) {
  const card = new Card();
  const counts = { renders: 0, charts: 0 };
  for (const [name, key] of [["_render", "renders"], ["_buildForecast", "charts"]]) {
    const original = card[name].bind(card);
    card[name] = () => { counts[key] += 1; return original(); };
  }
  card.setConfig({ entity: STATUS, ...config });
  card.hass = createHass({ states: { [FORECAST]: state }, hass });
  const update = (states) => { card.hass = { ...card.hass, states: { ...card.hass.states, ...states } }; };
  return { card, counts, update, html: () => card.shadowRoot.innerHTML };
}

test("shows the temperature now, the target and the chart", () => {
  const { html } = kiosk();
  for (const text of [/16\.8 °C/, /20\.0 °C/, /Early estimate/, /<svg/, /Heating expected/]) assert.match(html(), text);
  assert.doesNotMatch(html(), /<button|undefined|NaN/);
  assert.match(kiosk(forecast(undefined, { confidence: "learned" })).html(), /Estimated heating times/);
});

test("shades only where heating is expected, never across a gap", () => {
  const { html } = kiosk(forecast([
    point(0, 13), point(5, 5), point(10, 0), point(15, 100, null), point(20, null), point(25, 101),
    point(30, 100), point(60, 100), point(65, 0),
  ]));
  assert.equal(html().match(/<rect class="band"/g).length, 2);
  assert.doesNotMatch(html(), /NaN/);
});

test("says so when there is no usable forecast", () => {
  for (const points of [[], [null, { datetime: "invalid", temperature: 20 }], [point(0, 0)]]) {
    assert.match(kiosk(forecast(points)).html(), /Forecast unavailable/);
    assert.doesNotMatch(kiosk(forecast(points)).html(), /<svg|NaN/);
  }
  assert.match(kiosk(null).html(), /Forecast unavailable/);
});

test("supports Fahrenheit and does not invent missing readings", () => {
  const { html, update } = kiosk(forecast(undefined, { temperature_unit: "°F" }));
  assert.match(html(), /16\.8 °F/);
  update({ [STATUS]: undefined });
  assert.match(html(), /class="now">—</);
  assert.match(html(), /<svg/);
});

test("needs a status entity, and takes another forecast entity", () => {
  assert.throws(() => new Card().setConfig({}), /entity is required/);
  const { counts, update, html } = kiosk(forecast([]), { entities: { indoor_temperature_forecast: "sensor.mine" } });
  counts.renders = 0;
  update({ [FORECAST]: forecast() });
  assert.equal(counts.renders, 0);
  update({ "sensor.mine": forecast() });
  assert.equal(counts.renders, 1);
  assert.match(html(), /<svg/);
});

test("draws again only when something it shows has changed", () => {
  const { card, counts, update } = kiosk();
  Object.assign(counts, { renders: 0, charts: 0 });
  update({ "sensor.unrelated": { state: "1" } });
  card.hass = { ...card.hass, locale: undefined };
  assert.deepEqual(counts, { renders: 0, charts: 0 });
  update({ [STATUS]: { state: "comfort", attributes: { current_temperature: 17 } } });
  assert.deepEqual(counts, { renders: 1, charts: 0 });
  update({ [FORECAST]: forecast(undefined, { confidence: "learned" }) });
  assert.deepEqual(counts, { renders: 2, charts: 1 });
});

test("uses the home's clock, and tells the repeated autumn hour apart", () => {
  const night = [0, 60, 120, 180, 240].map((minute) => point(minute, 0));
  const hass = (time_format, time_zone) => ({
    locale: { language: "en-GB", time_format, time_zone: "server" }, config: { time_zone },
  });
  const { card, html } = kiosk(forecast(night), {}, hass("24", "Europe/London"));
  // 23:00 UTC is midnight in London; the clocks go back at 2am.
  assert.match(html(), /Sun 00:00/);
  assert.match(html(), /01:00 BST/);
  assert.match(html(), /01:00 GMT/);
  card.hass = { ...card.hass, ...hass("12", "America/New_York") };
  assert.match(html(), /Sat 07:00 pm/i);
});
