import assert from "node:assert/strict";
import test from "node:test";
import * as panel from "../../custom_components/central_heating_controller/frontend/panel.js";

const NOW = Date.UTC(2026, 0, 20, 6, 0) / 1000;  // 6am in London, a Tuesday.
const HOUR = 3600;
const step = (name, done, extra = {}) => ({ name, done, ...extra });
const STEPS = ["warm_ups", "response", "holding", "ahead_1h", "ahead_6h", "ahead_24h"];

function snapshot(changes = {}) {
  return {
    now: NOW, time_zone: "Europe/London", unit: "°C", mode: "auto", status: "comfort", by_hand: false,
    heating: false, boost: null, inside: 18.25, target: 20, outside: 4,
    forecast: Array.from({ length: 289 }, (_, i) => [NOW + i * 300, 18 + (i % 50) / 25, 4 + i / 100, i > 12 && i < 48 ? 20 : 17]),
    forecast_problem: null,
    periods: [
      { start: NOW - 5 * HOUR, end: NOW - 4 * HOUR, minutes: 60, cost: 0.7, state: "done", day: "today" },
      { start: NOW + HOUR, end: NOW + 3 * HOUR, minutes: 120, cost: 1.4, state: "next", day: "today" },
    ],
    gas: { configured: true, known: true, so_far: 0.7, today: 2.1, yesterday: 2.8 },
    on: { so_far: 60, today: 180, yesterday: 240 },
    days: Array.from({ length: 7 }, (_, i) => ({ date: `2026-01-${14 + i}`, cost: i ? i / 2 : null, minutes: i ? i * 40 : null })),
    times: {
      week: Object.fromEntries(panel.WEEKDAYS.map((day) => [day, [{ start: "07:00", end: "09:00" }, { start: "17:00", end: "22:00" }]])),
      night_start: "23:00", night_end: "07:00",
    },
    temperatures: { comfort: 20, daytime: 17, night: 16, away: 14, min: 5, max: 25, step: 0.5 },
    learning: {
      ready: false, enabled: true, problem: null, steady_minutes: 0,
      steps: STEPS.map((name) => step(name, true, { count: 40, needed: 24, error: 0.2, minutes: 21 })),
      facts: { warm_minutes: 29, cool_minutes: 66, delay_minutes: 21 }, actual: [], expected: [],
    },
    ...changes,
  };
}
const ui = (changes = {}) => ({
  tab: "now", view: "chart", boosts: false, hover: null, selected: [1, 0], changes: {}, width: 1000,
  mode: null, early: null, problem: null, waiting: "", menuButton: false, ...changes,
});

test("numbers read naturally", () => {
  assert.deepEqual([20, 18.25, -0.04, null].map((v) => panel.degrees(v)), ["20°", "18.3°", "0°", "–"]);
  assert.equal(panel.degrees(20, true), "20.0°");
  assert.deepEqual([1.4, null].map(panel.pounds), ["£1.40", "–"]);
  assert.deepEqual([0, 45, 60, 195].map(panel.hoursMinutes), ["0m", "45m", "1h", "3h 15m"]);
  assert.deepEqual([29, 60, 180, 200].map(panel.spoken), ["29 min", "1 hour", "3 hours", "3h 20m"]);
  assert.equal(panel.clock(Date.UTC(2026, 6, 1, 23, 5) / 1000, "Europe/London"), "00:05");
  assert.deepEqual(["00:00", "06:45", "24:00"].map((t) => panel.toTime(panel.toMinutes(t))), ["00:00", "06:45", "24:00"]);
});

test("comfort times survive the trip to the screen and back", () => {
  const { week } = snapshot().times;
  assert.deepEqual(panel.weekTo(panel.weekFrom(week)), week);
  assert.deepEqual(panel.weekFrom({}), Array(7).fill([]));
});

test("dragging stays inside the day and never crosses a neighbour", () => {
  const blocks = [[420, 540], [600, 720], [1200, 1320]];
  assert.deepEqual(panel.moved(blocks, 0, "end", 300)[0], [420, 600]);
  assert.deepEqual(panel.moved(blocks, 0, "start", 300)[0], [510, 540]);
  assert.deepEqual(panel.moved(blocks, 0, "whole", -600)[0], [0, 120]);
  assert.deepEqual(panel.moved(blocks, 1, "whole", 1000)[1], [1080, 1200]);
  assert.deepEqual(panel.moved(blocks, 2, "end", 1000)[2], [1200, 1440]);
  assert.deepEqual(blocks[0], [420, 540]);
});

test("a new time goes in the gap nearest midday", () => {
  assert.deepEqual(panel.added([]), [[[720, 780]], 0]);
  assert.deepEqual(panel.added([[420, 540], [1020, 1320]]), [[[420, 540], [720, 780], [1020, 1320]], 1]);
  assert.deepEqual(panel.added([[600, 900]]), [[[540, 600], [600, 900]], 0]);
  assert.equal(panel.added([[0, 1430]]), null);
  assert.equal(panel.added([[0, 60], [120, 180], [240, 300], [360, 420]]), null);
});

test("chart scales have few, whole gridlines and lines break at missing readings", () => {
  for (const values of [[18, 20], [17.2, 17.3], [-3, 12], [60, 72], [0, 100]]) {
    const range = panel.scale(values);
    assert.ok(range.low < Math.min(...values) && range.high > Math.max(...values));
    assert.ok(range.ticks.length >= 2 && range.ticks.length <= 4, `${values}: ${range.ticks}`);
    assert.ok(range.ticks.every(Number.isInteger));
  }
  assert.equal(panel.scale([null, undefined]), null);
  const y = (value) => 1 - value;
  assert.equal(panel.path([[0, 1], [0.1, 0], [0.2, null], [0.3, 1]], y, { height: 100 }), "M0.0 0.0L100.0 100.0M300.0 0.0");
  assert.equal(panel.path([[0, 1], [0.1, 0]], y, { height: 100, steps: true }), "M0.0 0.0H100.0V100.0");
});

test("hours follow the home's clock through a clock change", () => {
  const texts = panel.hourMarks(Date.UTC(2026, 2, 28, 20, 0) / 1000, "Europe/London", 1000).map((m) => m.text);
  assert.deepEqual(texts, ["00:00", "03:00", "06:00", "09:00", "12:00", "15:00", "18:00"]);
});

test("heating labels shorten, then go, before they collide", () => {
  assert.deepEqual(panel.bands(snapshot(), 1000).map((b) => b.label), ["07:00–09:00"]);
  const pair = snapshot({ periods: [
    { start: NOW - HOUR, end: NOW + HOUR, state: "now", day: "today" },
    { start: NOW + 3 * HOUR, end: NOW + 4 * HOUR, state: "next", day: "today" },
    { start: NOW + 5 * HOUR, end: NOW + 30 * HOUR, state: "next", day: "today" },
  ] });
  assert.deepEqual(panel.bands(pair, 330).map((b) => b.label), ["", "", "11:00–12:00"]);
  assert.deepEqual(panel.bands(pair, 1000).map((b) => b.label), ["Until 07:00", "09:00", "11:00–12:00"]);
  assert.equal(panel.bands(pair, 1000)[2].to, 1);
});

test("one short line says what the heating is doing", () => {
  const says = (changes) => panel.statusText(snapshot(changes)).text;
  const running = [{ start: NOW - HOUR, end: NOW + HOUR, state: "now", day: "today" }];
  assert.equal(says(), "Heating on at 07:00");
  assert.equal(says({ heating: true, periods: running }), "Heating now until 07:00");
  assert.equal(says({ heating: true, periods: [] }), "Heating now");
  assert.equal(says({ periods: running }), "Heating due now");
  assert.equal(says({ periods: [{ start: NOW + 20 * HOUR, end: NOW + 21 * HOUR, state: "next", day: "tomorrow" }] }), "Heating on at 02:00 tomorrow");
  assert.equal(says({ periods: [] }), "No heating needed");
  assert.equal(says({ periods: [], mode: "away" }), "Away");
  assert.equal(says({ periods: [], status: "away" }), "Nobody home");
  assert.equal(says({ mode: "off" }), "Heating off");
  assert.equal(says({ status: "unavailable", heating: true }), "Thermostat not responding");
  assert.equal(panel.statusText(snapshot({ by_hand: true })).resume, true);
});

test("learning says one clear thing at every stage", () => {
  const learning = (done, extra = {}) => ({
    ...snapshot().learning, steps: STEPS.map((name, i) => step(name, i < done, { count: i < done ? 50 : 3, needed: 40 })), ...extra,
  });
  assert.deepEqual(panel.learningHeadline(learning(0)), ["Just started", "Watching the house warm up and cool down"]);
  assert.deepEqual(panel.learningHeadline(learning(3)), ["Learning", "Checking the 1 hour forecast"]);
  assert.deepEqual(panel.learningHeadline(learning(6, { steady_minutes: 12 })), ["Nearly ready", "Last check: 12 of 60 min"]);
  assert.equal(panel.learningHeadline(learning(6, { ready: true }))[0], "Ready");
  assert.deepEqual(panel.learningHeadline(learning(6, { ready: true, enabled: false })), ["Ready", "Switched off for now"]);
  assert.deepEqual(panel.learningHeadline(learning(2, { problem: "No outdoor reading" })), ["Waiting", "No outdoor reading"]);
  const poor = learning(4);
  poor.steps[4] = step("ahead_6h", false, { count: 40, needed: 24, error: 1.4 });
  assert.equal(panel.learningHeadline(poor)[1], "The 6 hour forecast needs to improve");
  assert.equal(panel.stepValue(poor.steps[4]), "1.4° out");
  assert.equal(panel.stepValue(step("warm_ups", false, { count: 3, needed: 40 })), "3 of 40");
});

test("temperatures cannot be set past each other", () => {
  const { temperatures } = snapshot();
  assert.deepEqual(panel.limits(temperatures, temperatures), {
    comfort: [17, 25], daytime: [14, 20], night: [5, 20], away: [5, 17],
  });
  const html = panel.timesView(snapshot({ temperatures: { ...temperatures, night: 20 } }), ui({ tab: "times" }));
  assert.match(html, /aria-label="Raise Night" disabled/);
  assert.doesNotMatch(html, /aria-label="Lower Night" disabled/);
});

test("unsaved edits show straight away on top of the saved times", () => {
  const now = panel.edited(snapshot(), { night_temperature: 15, weekly_schedule: { monday: [{ start: "05:00", end: "06:00" }] } });
  assert.deepEqual([now.temperatures.night, now.temperatures.comfort], [15, 20]);
  assert.deepEqual(now.week.slice(0, 2), [[[300, 360]], []]);
});

test("every page draws for every situation, with no leftovers", () => {
  const { learning } = snapshot();
  const curve = Array.from({ length: 145 }, (_, i) => [i * 10, 18 + (i % 9) / 10]);
  const situations = {
    normal: {},
    "learning done": { learning: { ...learning, ready: true, actual: curve, expected: curve } },
    "first minutes": {
      forecast: [], forecast_problem: "no_weather", periods: [], inside: null, target: null, outside: null,
      gas: { configured: false, known: false, so_far: null, today: null, yesterday: null },
      on: { so_far: 0, today: 0, yesterday: null }, days: snapshot().days.map((d) => ({ ...d, cost: null, minutes: null })),
      learning: { ...learning, steps: STEPS.map((name) => step(name, false, { count: 0, needed: 24, error: null, minutes: null })), facts: { warm_minutes: null, cool_minutes: null, delay_minutes: null } },
    },
    "gas not known yet": { gas: { configured: true, known: false, so_far: null, today: null, yesterday: null } },
    boosting: { boost: { until: NOW + 1800, target: 21 }, status: "heat_blast", heating: true },
    off: { mode: "off" },
    "no outside forecast": { forecast: snapshot().forecast.map((r) => [r[0], r[1], null, null]) },
  };
  for (const [name, changes] of Object.entries(situations)) {
    for (const tab of ["now", "times", "learning"]) {
      for (const view of ["chart", "list"]) {
        const html = panel.pageView(snapshot(changes), ui({ tab, view, hover: 0.4, boosts: true }));
        assert.doesNotMatch(html, /undefined|NaN|\bnull\b|\[object|Infinity/, `${name}, ${tab}`);
        for (const tag of ["div", "button", "svg", "span"]) {
          assert.equal(html.split(`<${tag}`).length, html.split(`</${tag}>`).length, `${name}, ${tab}: <${tag}>`);
        }
      }
    }
  }
  assert.match(panel.pageView(null, ui({ waiting: "Starting up…" })), /Starting up…/);
});

test("text from Home Assistant cannot become page code", () => {
  const bad = '<img src=x onerror="alert(1)">';
  const html = ["now", "learning"].map((tab) => panel.pageView(snapshot({
    forecast: [], forecast_problem: bad, learning: { ...snapshot().learning, problem: bad },
  }), ui({ tab, problem: bad }))).join("");
  assert.doesNotMatch(html, /<img/);
  assert.match(html, /&lt;img/);
});

test("boost shows a menu, then a button to stop it", () => {
  assert.doesNotMatch(panel.pageView(snapshot(), ui()), /30 min/);
  assert.match(panel.pageView(snapshot(), ui({ boosts: true })), /30 min.*1 hour.*2 hours/s);
  const on = panel.pageView(snapshot({ boost: { until: NOW + 1800, target: 21 } }), ui());
  assert.match(on, /Stop boost.*21° until 06:30/s);
});
