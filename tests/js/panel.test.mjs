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
    rooms: [],
    ...changes,
  };
}
const ui = (changes = {}) => ({
  tab: "now", view: "chart", boosts: false, hover: null, selected: [1, 0], changes: {}, width: 1000,
  mode: null, early: null, problem: null, waiting: "", menuButton: false, day: null, past: null, lost: null,
  room: null, span: 1, roomDay: null, week: null, admin: true, ...changes,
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

const MIDNIGHT = NOW - 30 * HOUR;  // Monday 19 January
const home = (kind, target, names = ["Andy"]) => ({ kind, target, home: names });
const monday = (changes = {}) => ({
  date: "2026-01-19", start: MIDNIGHT, end: MIDNIGHT + 24 * HOUR,
  rows: Array.from({ length: 289 }, (_, i) => [MIDNIGHT + i * 300, 18, 4, 17, i >= 72 && i < 84 ? 1 : i >= 84 && i < 96 ? 0.25 : 0]),
  periods: [
    { start: MIDNIGHT + 6 * HOUR, end: MIDNIGHT + 7 * HOUR, minutes: 60, cost: 0.7, why: home("comfort", 20) },
    { start: MIDNIGHT + 7 * HOUR, end: MIDNIGHT + 8 * HOUR, minutes: 15, cost: 0.18, why: home("nobody_home", 14, []) },
  ],
  ...changes,
});

test("the reason for heating is said in plain words", () => {
  assert.deepEqual(panel.whyText(home("comfort", 20)), ["Comfort time, 20°", "Andy was home"]);
  assert.deepEqual(panel.whyText(home("night", 16.5, ["Andy", "Sam", "Jo"])), ["Night, 16.5°", "Andy, Sam and Jo were home"]);
  assert.deepEqual(panel.whyText(home("nobody_home", 14, [])), ["Nobody home, keeping 14°", ""]);
  assert.deepEqual(panel.whyText(home("daytime", 18, null)), ["Daytime, 18°", "Location unknown, so treated as home"]);
  assert.deepEqual(panel.whyText(null), ["", ""]);
});

test("days are named the way people say them", () => {
  const names = ["2026-01-20", "2026-01-19", "2026-01-18"].map((d) => panel.dayName(d, snapshot()));
  assert.deepEqual(names, ["Today", "Yesterday", "Sunday 18 January"]);
});

test("the boiler area is as tall as the share of time it ran", () => {
  assert.equal(panel.firing(monday(), 100).match(/M/g).length, 1);
  assert.match(panel.firing(monday(), 100), /^M250\.0 100V0\.0H253\.5/);
  assert.match(panel.firing(monday(), 100), /V75\.0H333\.3V100Z$/);
  assert.equal(panel.firing(monday({ rows: [] }), 100), "");
});

test("a past day shows its chart, its totals and why the heating was on", () => {
  const view = (changes) => panel.nowView(snapshot(), ui({ day: "2026-01-19", past: monday(), ...changes }));
  const chart = view();
  for (const text of ["Yesterday", "06:00 – 07:00", "Comfort time, 20°", "Andy was home", "Nobody home, keeping 14°", "£0.18"]) {
    assert.ok(chart.includes(text), text);
  }
  assert.ok(chart.includes("data-plot") && !view({ view: "list" }).includes("data-plot"));
  assert.ok(view({ hover: 0.3 }).includes("Boiler on 25% of the time"));
  // Another day's answer is never shown under this day's name.
  assert.ok(!view({ day: "2026-01-18" }).includes("06:00 – 07:00"));
  assert.ok(view({ past: null, lost: "Try again" }).includes("Try again"));
  assert.ok(view({ past: monday({ rows: [], periods: [] }) }).includes("The heating wasn’t on"));
  assert.ok(!view({ past: monday({ periods: [{ ...monday().periods[0], why: home("comfort", 20, ["<b>x"]) }] }) }).includes("<b>x"));
});

test("the arrows stop at the oldest day and at the next 24 hours", () => {
  const arrows = (day) => [...panel.nowView(snapshot(), ui({ day })).matchAll(/data-do="day" data-value="([^"]*)" aria-label="Day (?:before|after)"( disabled)?/g)]
    .map((m) => (m[2] ? "stop" : m[1]));
  assert.deepEqual(arrows(null), ["2026-01-20", "stop"]);
  assert.deepEqual(arrows("2026-01-20"), ["2026-01-19", ""]);
  assert.deepEqual(arrows("2026-01-14"), ["stop", "2026-01-15"]);
});

const room = (id, name, temperature, humidity) => ({ id, name, temperature, humidity,
  measures: [temperature !== undefined && "temperature", humidity !== undefined && "humidity"].filter(Boolean) });
const ROOMS = [room("a", "Bedroom", 18.5, 55), room("b", "Kitchen", 21, undefined), room("c", "Loft", undefined, 70)];
const stat = (low, high) => ({ low, low_at: NOW - 3 * HOUR, average: (low + high) / 2, high, high_at: NOW - HOUR });
const readings = (days = 1) => ({
  days, start: NOW - days * 24 * HOUR, end: NOW,
  rooms: Object.fromEntries(ROOMS.map((r) => [r.id, {
    temperature: r.measures.includes("temperature") ? stat(17, 19) : null, humidity: r.measures.includes("humidity") ? stat(50, 60) : null,
    rows: Array.from({ length: 144 }, (_, i) => [NOW - days * (24 * HOUR - i * 600), r.temperature === undefined ? null : 17 + i / 72, r.humidity === undefined ? null : 50]),
  }])),
});

test("rooms are compared only when there are two temperatures", () => {
  const { warmest, coolest, average } = panel.houseSummary(ROOMS);
  assert.deepEqual([warmest.name, coolest.name, average], ["Kitchen", "Bedroom", 19.75]);
  assert.equal(panel.houseSummary([ROOMS[0], ROOMS[2], room("d", "Hall", null)]), null);
});

test("a room is rising or falling only beyond a sensor's flicker", () => {
  const rows = (then, now) => [[0, then], [1800, then], [3600, now], [5400, now]];
  assert.deepEqual([[18, 18.2], [18, 18.5], [18, 17], [null, 18]].map(([a, b]) => panel.trend(rows(a, b))), [null, "up", "down", null]);
  assert.equal(panel.trend(undefined), null);
});

test("the rooms page shows every room, and says how to add the first", () => {
  const empty = panel.roomsView(snapshot(), ui({ tab: "rooms" }));
  assert.ok(empty.includes("No rooms yet") && empty.includes('data-do="setup"'));
  // Only an administrator can change settings, so nobody else gets the button.
  assert.ok(!panel.roomsView(snapshot(), ui({ admin: false })).includes("setup"));
  const page = panel.roomsView(snapshot({ rooms: ROOMS }), ui({ roomDay: readings() }));
  for (const text of ["Warmest", "Bedroom", "18.5°", "55%", "Kitchen", "Loft", "70%", "17.0° – 19.0°", "50% – 60%"]) assert.ok(page.includes(text), text);
  assert.equal(page.match(/class="spark" viewBox/g).length, 3);
  // Before the history arrives the readings are there already.
  assert.ok(panel.roomsView(snapshot({ rooms: ROOMS }), ui()).includes("18.5°"));
  assert.ok(!panel.roomsView(snapshot({ rooms: [room("a", "<img>", 18)] }), ui()).includes("<img>"));
  assert.ok(!page.includes("NaN") && !page.includes("undefined"));
});

test("one room shows a day or a week, with low, average and high", () => {
  const view = (changes) => panel.roomsView(snapshot({ rooms: ROOMS }), ui({ room: "a", roomDay: readings(), ...changes }));
  for (const text of ["Bedroom", "Humidity", "Average", "17.0°", "03:00", "Now"]) assert.ok(view().includes(text), text);
  assert.ok(view({ hover: 0.5 }).includes("<b>18:00</b>"));
  const week = view({ span: 7, week: readings(7), hover: 0.5 });
  assert.ok(week.includes("Tue 03:00") && week.includes("Fri 18:00") && week.includes(">Sat</span>"));
  // The day is never drawn as if it were the week.
  assert.ok(!view({ span: 7 }).includes("data-plot"));
  assert.ok(!view({ room: "b" }).includes("Humidity") && !view({ room: "c" }).includes("Temperature"));
  assert.ok(view({ room: "gone" }).includes("Warmest"));
});

test("a missing gas cost says what to do about it", () => {
  const card = (missing) => panel.pageView(snapshot({ gas: { configured: true, known: false, missing, so_far: null, today: null, yesterday: null } }), ui());
  for (const [missing, text] of [["price", "gas price isn’t available"], ["readings", "Current Accumulative Consumption Gas"], ["days", "a few more days"], ["unclear", "clearly enough"], [undefined, "a few more days"]]) {
    assert.ok(card(missing).includes(text), String(missing));
  }
});
