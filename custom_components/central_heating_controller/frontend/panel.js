/* The Heating screen. One element, no build step, no outside requests. */

const DOMAIN = "central_heating_controller";
export const WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];
const DAY_MINUTES = 1440;
const SNAP = 15;
const SHORTEST = 30;
const MOST_PER_DAY = 4;
const DAY_SECONDS = 86400;

const ICONS = {
  now: "M3 17 9 10l4 4 8-9M15 5h6v6",
  rooms: "M3 11 12 4l9 7M5 10v10h14V10M12 20v-6",
  times: "M12 7v5l3 2M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z",
  learning: "M4 20V10M10 20V4M16 20v-7M22 20H2",
  menu: "M4 7h16M4 12h16M4 17h16",
  back: "M15 5 8 12l7 7",
  forward: "M9 5l7 7-7 7",
};
const TABS = [["now", "Now"], ["rooms", "Rooms"], ["times", "Comfort times"], ["learning", "Learning"]];
const MODES = [["auto", "Auto"], ["away", "Away"], ["off", "Off"]];
const BOOSTS = [[30, "30 min"], [60, "1 hour"], [120, "2 hours"]];

/* ---------- Words and numbers ---------- */

const ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
export const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ESCAPES[c]);
const has = (value) => typeof value === "number" && Number.isFinite(value);
const cap = (text) => text[0].toUpperCase() + text.slice(1);

/** 20 → "20°", 18.25 → "18.3°". With `fixed`, always one decimal. */
export function degrees(value, fixed = false) {
  if (!has(value)) return "–";
  const rounded = Math.round(value * 10) / 10 || 0;
  return `${fixed ? rounded.toFixed(1) : rounded}°`;
}

export const pounds = (value) => (has(value) ? `£${value.toFixed(2)}` : "–");

/** 195 → "3h 15m". */
export function hoursMinutes(minutes) {
  if (!has(minutes)) return "–";
  const total = Math.round(minutes);
  const [h, m] = [Math.floor(total / 60), total % 60];
  if (!h) return `${m}m`;
  return m ? `${h}h ${m}m` : `${h}h`;
}

/** 29 → "29 min", 180 → "3 hours", 200 → "3h 20m". */
export function spoken(minutes) {
  if (!has(minutes)) return "–";
  const total = Math.round(minutes);
  if (total < 60) return `${total} min`;
  if (total % 60) return hoursMinutes(total);
  return total === 60 ? "1 hour" : `${total / 60} hours`;
}

const clocks = new Map();
/** Clock time of a Unix timestamp in the home's own time zone. */
export function clock(seconds, zone) {
  if (!clocks.has(zone)) {
    clocks.set(zone, new Intl.DateTimeFormat("en-GB", {
      timeZone: zone, hour: "2-digit", minute: "2-digit", hourCycle: "h23",
    }));
  }
  return clocks.get(zone).format(seconds * 1000);
}

const weekday = (seconds, zone) =>
  new Intl.DateTimeFormat("en-GB", { timeZone: zone, weekday: "short" }).format(seconds * 1000);

export const toMinutes = (text) => Number(text.slice(0, 2)) * 60 + Number(text.slice(3, 5));
export const toTime = (minutes) =>
  `${String(Math.floor(minutes / 60)).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;

/* ---------- Comfort times ---------- */

/** {monday: [{start, end}]} → [[ [start, end] in minutes ], …] from Monday. */
export const weekFrom = (stored) => WEEKDAYS.map((day) =>
  (stored?.[day] ?? []).map((p) => [toMinutes(p.start), toMinutes(p.end)]));
export const weekTo = (week) => Object.fromEntries(WEEKDAYS.map((day, i) =>
  [day, week[i].map(([start, end]) => ({ start: toTime(start), end: toTime(end) }))]));

/** Move one edge, or the whole block, without leaving the day or touching a neighbour. */
export function moved(blocks, index, part, by, from = blocks[index]) {
  const low = index ? blocks[index - 1][1] : 0;
  const high = index < blocks.length - 1 ? blocks[index + 1][0] : DAY_MINUTES;
  let [start, end] = from;
  if (part === "start") start = Math.max(low, Math.min(end - SHORTEST, start + by));
  else if (part === "end") end = Math.min(high, Math.max(start + SHORTEST, end + by));
  else {
    const shift = Math.max(low - start, Math.min(high - end, by));
    start += shift;
    end += shift;
  }
  return blocks.map((block, i) => (i === index ? [start, end] : block));
}

/** Add an hour in the free gap closest to midday. Returns [blocks, index] or null. */
export function added(blocks) {
  if (blocks.length >= MOST_PER_DAY) return null;
  let best = null;
  for (let i = 0; i <= blocks.length; i += 1) {
    const low = i ? blocks[i - 1][1] : 0;
    const high = i < blocks.length ? blocks[i][0] : DAY_MINUTES;
    const length = Math.min(60, high - low);
    if (length < SHORTEST) continue;
    const start = Math.max(low, Math.min(high - length, 720));
    const distance = Math.abs(start - 720);
    if (!best || distance < best.distance) best = { i, block: [start, start + length], distance };
  }
  return best && [[...blocks.slice(0, best.i), best.block, ...blocks.slice(best.i)], best.i];
}

/* ---------- Chart geometry ---------- */

/** A tidy range and gridlines for a set of temperatures. */
export function scale(values, { least = 4, above = 0.18, below = 0.1, lines = 4 } = {}) {
  const known = values.filter(has);
  if (!known.length) return null;
  const [min, max] = [Math.min(...known), Math.max(...known)];
  const span = Math.max(least, max - min);
  const middle = (min + max) / 2;
  const high = middle + span / 2 + span * above;
  const low = middle - span / 2 - span * below;
  const step = [1, 2, 5, 10, 20].find((s) => Math.floor(high / s) - Math.ceil(low / s) + 1 <= lines) ?? 50;
  const ticks = [];
  for (let t = Math.ceil(low / step) * step; t <= high; t += step) ticks.push(t || 0);
  return { low, high, ticks, y: (value) => (high - value) / (high - low) };
}

/** A line through [x 0–1, value] points; a missing value breaks it. */
export function path(points, y, { height, steps = false }) {
  let drawing = false;
  let d = "";
  for (const [x, value] of points) {
    if (!has(value)) { drawing = false; continue; }
    const [px, py] = [(x * 1000).toFixed(1), (y(value) * height).toFixed(1)];
    d += !drawing ? `M${px} ${py}` : steps ? `H${px}V${py}` : `L${px} ${py}`;
    drawing = true;
  }
  return d;
}

/** Hour marks every three hours by the home's clock. */
export function hourMarks(start, zone, width, length = DAY_SECONDS) {
  const marks = [];
  for (let t = Math.ceil(start / 1800) * 1800; t < start + length; t += 1800) {
    const text = clock(t, zone);
    const x = (t - start) / length;
    if (text.endsWith(":00") && Number(text.slice(0, 2)) % 3 === 0 && x * width > 56 && (1 - x) * width > 18) {
      marks.push({ x, text, minor: Number(text.slice(0, 2)) % 6 !== 0 });
    }
  }
  return marks;
}

/** What the chart covers: the next 24 hours, or one past day. */
const spanOf = (data, past) => (past ? [past.start, past.end - past.start] : [data.now, DAY_SECONDS]);

/** Times under a chart that ends now: every six hours, or each midnight. */
export function roomMarks(history, zone, width) {
  const { start, end, days } = history;
  const marks = [];
  for (let t = Math.ceil(start / 1800) * 1800; t < end; t += 1800) {
    const text = clock(t, zone);
    const x = (t - start) / (end - start);
    const wanted = days === 1 ? text.endsWith(":00") && Number(text.slice(0, 2)) % 6 === 0 : text === "00:00";
    if (wanted && x * width > 20 && (1 - x) * width > 48) marks.push({ x, text: days === 1 ? text : weekday(t, zone) });
  }
  return marks;
}

/** Heating periods on the chart, with labels that do not collide. */
export function bands(data, width, past = null) {
  const [start, length] = spanOf(data, past);
  const shown = (past ?? data).periods
    .filter((p) => p.end > start && p.start < start + length)
    .map((p) => ({
      from: Math.max(0, (p.start - start) / length),
      to: Math.min(1, (p.end - start) / length),
      start: clock(p.start, data.time_zone), end: clock(p.end, data.time_zone), running: !past && p.start <= data.now,
    }));
  shown.forEach((band, i) => {
    const room = ((i < shown.length - 1 ? shown[i + 1].from : 1) - band.from) * width;
    const short = band.running ? `Until ${band.end}` : band.start;
    const long = band.running ? short : `${band.start}–${band.end}`;
    const needs = (text) => text.length * 7.6 + 10;
    band.label = room >= needs(long) ? long : room >= needs(short) ? short : "";
  });
  return shown;
}

/** The share of each five minutes the boiler ran, as an area from the bottom up. */
export function firing(past, height) {
  const at = (seconds) => ((seconds - past.start) / (past.end - past.start) * 1000).toFixed(1);
  let d = "";
  past.rows.forEach(([time, , , , share], i) => {
    const next = past.rows[i + 1];
    if (!share || !next) return;
    const follows = past.rows[i - 1]?.[4] > 0;
    d += `${follows ? "" : `M${at(time)} ${height}`}V${((1 - share) * height).toFixed(1)}H${at(next[0])}`;
    if (!next[4]) d += `V${height}Z`;
  });
  return d;
}

/* ---------- What to say ---------- */

/** "Today", "Yesterday" or "Monday 21 December". */
export function dayName(date, data) {
  const back = data.days.length - 1 - data.days.findIndex((d) => d.date === date);
  if (back < 2) return back ? "Yesterday" : "Today";
  return new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", weekday: "long", day: "numeric", month: "long" })
    .format(new Date(`${date}T12:00:00Z`)).replace(",", "");
}

const KINDS = {
  boost: "Boost", by_hand: "Set by hand", arriving: "Warming up for your arrival", nobody_home: "Nobody home",
  away: "Away", comfort: "Comfort time", early: "Early start", night: "Night", daytime: "Daytime", off: "Set to off",
};

/** Why the heating was on: ["Comfort time, 20°", "Andy was home"]. */
export function whyText(why) {
  if (!why) return ["", ""];
  const { kind, target, home } = why;
  const holding = ["nobody_home", "away"].includes(kind) ? "keeping " : "";
  const what = `${KINDS[kind]}${has(target) ? `, ${holding}${degrees(target)}` : ""}`;
  if (home === null) return [what, "Location unknown, so treated as home"];
  if (!home.length) return [what, ""];
  const names = home.length > 1 ? `${home.slice(0, -1).join(", ")} and ${home.at(-1)}` : home[0];
  return [what, `${names} ${home.length > 1 ? "were" : "was"} home`];
}

export function statusText(data) {
  const running = data.periods.find((p) => p.state === "now");
  const next = data.periods.find((p) => p.state === "next");
  if (data.status === "unavailable") return { text: "Thermostat not responding" };
  if (data.heating) {
    const until = running && running.end > data.now + 600 ? ` until ${clock(running.end, data.time_zone)}` : "";
    return { text: `Heating now${until}`, warm: true };
  }
  if (data.by_hand) return { text: "Set by hand", resume: true };
  if (data.mode === "off" && !data.boost) return { text: "Heating off" };
  if (running) return { text: "Heating due now", warm: true };
  if (next) {
    const day = next.day === "tomorrow" ? " tomorrow" : "";
    return { text: `Heating on at ${clock(next.start, data.time_zone)}${day}`, warm: true };
  }
  if (data.mode === "away") return { text: "Away" };
  if (data.status === "away") return { text: "Nobody home" };
  return { text: "No heating needed" };
}

const STEP_NAMES = {
  warm_ups: "Warm-ups and cool-downs", response: "Boiler response", holding: "Heat needed to hold",
  ahead_1h: "1 hour ahead", ahead_6h: "6 hours ahead", ahead_24h: "Day ahead",
};

export function stepValue(step) {
  if (step.name === "warm_ups") return `${step.count} of ${step.needed}`;
  if (step.name === "response") return has(step.minutes) ? `${step.minutes} min` : "Not yet";
  if (step.name === "holding") return step.done ? "Learned" : "Not yet";
  if (has(step.needed) && step.count < step.needed) return `${step.count} of ${step.needed}`;
  return has(step.error) ? `${step.error.toFixed(1)}° out` : "Not yet";
}

export function learningHeadline(learning) {
  const done = learning.steps.filter((s) => s.done).length;
  if (learning.ready) {
    if (!learning.enabled) return ["Ready", "Switched off for now"];
    return learning.problem ? ["Paused", learning.problem] : ["Ready", "Starting early so it’s warm on time"];
  }
  if (learning.problem) return ["Waiting", learning.problem];
  const next = learning.steps.find((s) => !s.done);
  if (!next) return ["Nearly ready", `Last check: ${learning.steady_minutes} of 60 min`];
  const title = done >= 4 ? "Nearly ready" : done ? "Learning" : "Just started";
  const collecting = !has(next.needed) || next.count < next.needed;
  const forecast = { ahead_1h: "1 hour", ahead_6h: "6 hour", ahead_24h: "day-ahead" }[next.name];
  const text = {
    warm_ups: "Watching the house warm up and cool down",
    response: "Timing how fast the boiler is felt",
    holding: "Finding the heat needed to hold steady",
  }[next.name] ?? (collecting ? `Checking the ${forecast} forecast` : `The ${forecast} forecast needs to improve`);
  return [title, text];
}

/* ---------- Pieces of the page ---------- */

const icon = (d) => `<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor"
  stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${d}"/></svg>`;
const segment = (items, current, action, label) => `<div class="seg" role="group" aria-label="${label}">${items
  .map(([key, name]) => `<button data-do="${action}" data-value="${key}" aria-pressed="${key === current}">${name}</button>`)
  .join("")}</div>`;

function topView(ui, data) {
  const boost = data?.boost;
  return `<div class="top">
    ${ui.menuButton ? `<button class="menu" data-do="sidebar" aria-label="Menu">${icon(ICONS.menu)}</button>` : ""}
    <div class="tabs">${segment(TABS, ui.tab, "tab", "Pages")}</div>
    ${data ? `<div class="controls">
      ${segment(MODES, ui.mode ?? data.mode, "mode", "Heating mode")}
      ${boost
        ? `<button class="boost on" data-do="boost" data-value="0"><span>Stop boost</span><small>${degrees(boost.target)} until ${clock(boost.until, data.time_zone)}</small></button>`
        : `<button class="boost" data-do="boosts" aria-expanded="${ui.boosts}" aria-haspopup="true">Boost<svg width="12" height="8" viewBox="0 0 12 8" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M1 1.5 6 6.5 11 1.5"/></svg></button>`}
      ${ui.boosts && !boost ? `<div class="pop">${BOOSTS.map(([minutes, name]) =>
        `<button data-do="boost" data-value="${minutes}">${name}</button>`).join("")}</div>` : ""}
    </div>` : ""}
  </div>`;
}

/** The temperatures and heating of the next 24 hours, or of a past day. */
export function chartView(data, ui, past = null) {
  const rows = past ? past.rows : data.forecast;
  if (!rows.length) {
    return `<div class="empty">${esc(past ? "Home Assistant has no temperatures for this day."
      : data.forecast_problem === "no_weather"
        ? "Choose a weather forecast in this integration’s settings to see the next 24 hours."
        : data.forecast_problem)}</div>`;
  }
  const [start, length] = spanOf(data, past);
  const at = (seconds) => (seconds - start) / length;
  const inside = scale(rows.flatMap((r) => [r[1], r[3]]));
  const outside = scale(rows.map((r) => r[2]), { above: 0.12, below: 0.12, lines: 2 });
  const line = (column) => rows.map((r) => [Math.min(1, Math.max(0, at(r[0]))), r[column]]);
  const heat = bands(data, ui.width, past);
  const shade = (height) => heat.map((b) =>
    `M${(b.from * 1000).toFixed(1)} 0H${(b.to * 1000).toFixed(1)}V${height}H${(b.from * 1000).toFixed(1)}Z`).join("");
  const grid = (range, height) => range.ticks.map((t) => `M0 ${(range.y(t) * height).toFixed(1)}H1000`).join("");
  const labels = (range) => range.ticks.map((t) =>
    `<span style="top:${(range.y(t) * 100).toFixed(2)}%">${t}°</span>`).join("");
  let tip = "";
  const when = start + ui.hover * length;
  if (has(ui.hover) && when <= rows.at(-1)[0] + 300) {
    const row = rows.reduce((best, r) => (Math.abs(r[0] - when) < Math.abs(best[0] - when) ? r : best));
    const left = `${(ui.hover * 100).toFixed(2)}%`;
    tip = `<div class="cursor" style="left:${left}"></div>
      <div class="tip" style="left:${left};transform:translateX(${ui.hover > 0.6 ? "calc(-100% - 10px)" : "10px"})">
      <b>${clock(when, data.time_zone)}</b><span>Inside ${degrees(row[1], true)}</span>
      <span>Target ${degrees(row[3])}</span><span>Outside ${degrees(row[2], true)}</span>${past ? firedText(past, when) : ""}</div>`;
  }
  const period = past ? dayName(past.date, data).toLowerCase() : "the next 24 hours";
  const spoken24 = heat.length
    ? `${past ? "Heating on" : "Heating likely"} ${heat.map((b) => `${b.running ? "now" : b.start} to ${b.end}`).join(" and ")}.` : past ? "No heating." : "No heating likely.";
  return `<div class="chart">
    <div class="scale plot">${labels(inside)}</div>
    <div class="plot area" data-plot>
      <svg viewBox="0 0 1000 300" preserveAspectRatio="none" role="img" aria-label="Inside temperature and target for ${esc(period)}. ${spoken24}">
        <path d="${shade(300)}" fill="#FFE1C7"/>${past ? `<path d="${firing(past, 300)}" fill="#FFBE8A"/>` : ""}<path d="${grid(inside, 300)}" class="grid"/>
        <path d="${path(line(3), inside.y, { height: 300, steps: true })}" class="target"/>
        <path d="${path(line(1), inside.y, { height: 300 })}" class="inside"/>
      </svg>
      ${heat.filter((b) => b.label).map((b) => `<span class="tag" style="left:${(b.from * 100).toFixed(2)}%">${b.label}</span>`).join("")}
      ${tip}
    </div>
    ${outside ? `<div class="scale lane">${labels(outside)}</div>
    <svg class="lane" viewBox="0 0 1000 90" preserveAspectRatio="none" role="img" aria-label="Outside temperature for ${esc(period)}">
      <path d="${shade(90)}" fill="#FFE1C7"/><path d="${grid(outside, 90)}" class="grid"/>
      <path d="${path(line(2), outside.y, { height: 90 })}" class="outside"/>
    </svg>` : ""}
    <span></span>
    <div class="hours"><b>${past ? "00:00" : "Now"}</b>${hourMarks(start, data.time_zone, ui.width, length).map((m) =>
      `<span class="${m.minor ? "minor" : ""}" style="left:${(m.x * 100).toFixed(2)}%">${m.text}</span>`).join("")}</div>
  </div>`;
}

function firedText(past, when) {
  const share = past.rows.findLast((r) => r[0] <= when)?.[4];
  const [what, who] = whyText(past.periods.find((p) => p.start <= when && when < p.end)?.why);
  const fired = !has(share) ? "" : share < 0.05 ? "Boiler off"
    : share > 0.95 ? "Boiler on" : `Boiler on ${Math.round(share * 100)}% of the time`;
  return [fired, what, who].filter(Boolean).map((text) => `<span>${esc(text)}</span>`).join("");
}

export function listView(data) {
  if (!data.periods.length) return '<div class="empty">No heating expected in the next 24 hours.</div>';
  const words = { now: "on now", next: "" };
  return `<div class="list">${data.periods.map((p) => `<div class="row">
    <div><b>${clock(p.start, data.time_zone)} – ${clock(p.end, data.time_zone)}</b>
      <span>${[cap(p.day), words[p.state]].filter(Boolean).join(", ")}</span></div>
    <strong>${hoursMinutes(p.minutes)}</strong>${data.gas.known ? `<span class="cost">${pounds(p.cost)}</span>` : ""}
  </div>`).join("")}</div>`;
}

/** When the boiler ran on a past day, for how long, and why. */
export function pastList(past, data) {
  if (!past.periods.length) return '<div class="empty small">The heating wasn’t on.</div>';
  return `<div class="list">${past.periods.map((p) => {
    const [what, who] = whyText(p.why);
    return `<div class="row"><div><b>${clock(p.start, data.time_zone)} – ${clock(p.end, data.time_zone)}</b>
      <span>${esc(what)}</span>${who ? `<span class="who">${esc(who)}</span>` : ""}</div>
      <strong>${hoursMinutes(p.minutes)}</strong>${data.gas.known ? `<span class="cost">${pounds(p.cost)}</span>` : ""}</div>`;
  }).join("")}</div>`;
}

/** Arrows that step a day at a time: … yesterday, today, the next 24 hours. */
function dayPicker(data, ui) {
  const at = ui.day ? data.days.findIndex((d) => d.date === ui.day) : data.days.length;
  const arrow = (to, shape, name) => `<button data-do="day" data-value="${data.days[to]?.date ?? ""}" aria-label="${name}"${
    to < 0 || to > data.days.length ? " disabled" : ""}>${icon(ICONS[shape])}</button>`;
  return `<div class="picker">${arrow(at - 1, "back", "Day before")}<strong aria-live="polite">${
    ui.day ? dayName(ui.day, data) : "Next 24 hours"}</strong>${arrow(at + 1, "forward", "Day after")}</div>`;
}

function compare(title, soFar, today, yesterday, format) {
  const most = Math.max(today ?? 0, yesterday ?? 0) || 1;
  const share = today ? Math.min(1, (soFar ?? 0) / today) : 0;
  const bar = (value) => `${((value ?? 0) / most * 100).toFixed(1)}%`;
  return `<div class="card stack">
    <div class="quiet">${title}</div>
    <div class="figure"><b>${format(soFar)}</b><span class="quiet">so far</span></div>
    <div class="bars"><span>Today</span>
      <span class="track"><i style="width:${bar(today)}"><i class="spent" style="flex:${share.toFixed(3)}"></i><i class="left" style="flex:${(1 - share).toFixed(3)}"></i></i></span>
      <strong>${format(today)}</strong>
      <span>Yesterday</span><span class="track"><i class="past" style="width:${bar(yesterday)}"></i></span>
      <strong>${format(yesterday)}</strong></div>
  </div>`;
}

export function weekView(data, day = null) {
  const money = data.days.some((d) => has(d.cost));
  const values = data.days.map((d) => (money ? d.cost : d.minutes));
  const known = values.filter(has);
  const most = Math.max(...known, 0.01);
  const total = known.reduce((a, b) => a + b, 0);
  const name = (date) => ["S", "M", "T", "W", "T", "F", "S"][new Date(`${date}T12:00:00Z`).getUTCDay()];
  const small = (v) => (money ? v.toFixed(2) : v < 60 ? `${Math.round(v)}m` : `${Math.round(v / 6) / 10}h`);
  return `<div class="card stack week">
    <div class="between"><span class="quiet">Last 7 days</span><strong>${money ? pounds(total) : hoursMinutes(total)}</strong></div>
    <div class="columns">${data.days.map((d, i) => `<button data-do="day" data-value="${d.date}" data-top="1" aria-pressed="${d.date === day}" aria-label="Show ${dayName(d.date, data)}"><b>${has(values[i]) ? small(values[i]) : "–"}</b>
      <i class="${i === data.days.length - 1 ? "today" : ""}" style="height:${has(values[i]) ? Math.max(2, values[i] / most * 72).toFixed(0) : 0}px"></i>
      <span>${name(d.date)}</span></button>`).join("")}</div>
  </div>`;
}

export function nowView(data, ui) {
  const status = statusText(data);
  const day = ui.day && data.days.find((d) => d.date === ui.day);
  const past = day && ui.past?.date === ui.day ? ui.past : null;
  const last = day === data.days.at(-1);
  const key = (colour, name) => `<span><i style="background:${colour}"></i>${name}</span>`;
  const views = segment([["chart", "Chart"], ["list", "List"]], ui.view, "view", "Show as");
  if (day) {
    const cost = last ? data.gas.so_far : day.cost;
    return `<div class="card stack big">
      <div class="head"><div class="readings">
        <div><span>Boiler on</span><b class="first">${hoursMinutes(last ? data.on.so_far : day.minutes)}</b></div>
        ${has(cost) ? `<div><span>Gas</span><b>${pounds(cost)}</b></div>` : ""}</div>
        <div class="side">${views}</div></div>
      <div class="between wrap centre">${dayPicker(data, ui)}${past && ui.view === "chart" && past.rows.length ? `<span class="keys">
        ${key("#C2410C", "Inside")}${key("#14211F", "Target")}${key("#2F6FDB", "Outside")}${key("#FFBE8A;height:14px", "Boiler")}</span>` : ""}</div>
      ${past ? `${ui.view === "chart" ? chartView(data, ui, past) : ""}${pastList(past, data)}`
        : `<div class="empty tall">${esc(ui.lost ?? "")}</div>`}
    </div>${cardsView(data, ui)}`;
  }
  return `<div class="card stack big">
    <div class="head">
      <div class="readings">
        <div><span><i style="background:#C2410C"></i>Inside</span><b class="first">${degrees(data.inside, true)}</b></div>
        <div><span><svg width="22" height="4" aria-hidden="true"><path d="M0 2H22" stroke="#14211F" stroke-width="3" stroke-dasharray="6 4"/></svg>Target</span><b>${data.mode === "off" && !data.boost ? "–" : degrees(data.target)}</b></div>
        <div><span><i style="background:#2F6FDB"></i>Outside</span><b>${degrees(data.outside, true)}</b></div>
      </div>
      <div class="side">
        <div class="status">${status.warm ? "<i></i>" : ""}${status.text}${status.resume ? '<button class="soft" data-do="mode" data-value="auto">Resume</button>' : ""}</div>
        ${views}
      </div>
    </div>
    ${dayPicker(data, ui)}
    ${ui.view === "list" ? listView(data) : chartView(data, ui)}
  </div>${cardsView(data, ui)}`;
}

/** Why the cost isn't known, in words that say what to do about it. */
const GAS_MISSING = {
  price: "The gas price isn’t available. Check the gas rate sensor in the settings.",
  readings: "The gas sensor doesn’t list half-hourly use. Choose Octopus’s Current Accumulative Consumption Gas in the settings.",
  days: "Needs a few more days of gas readings",
  unclear: "Gas use doesn’t follow the heating clearly enough yet",
};

function cardsView(data, ui) {
  return `<div class="cards">
    ${data.gas.configured ? (data.gas.known ? compare("Gas today", data.gas.so_far, data.gas.today, data.gas.yesterday, pounds)
      : `<div class="card stack"><div class="quiet">Gas today</div><div class="wait">${GAS_MISSING[data.gas.missing] ?? GAS_MISSING.days}</div></div>`) : ""}
    ${compare("Boiler on today", data.on.so_far, data.on.today, data.on.yesterday, hoursMinutes)}
    ${weekView(data, ui.day)}
  </div>`;
}

/* ---------- Rooms ---------- */

const MEASURES = {
  temperature: { column: 1, name: "Temperature", colour: "#C2410C", format: (v) => degrees(v, true), least: 2 },
  humidity: { column: 2, name: "Humidity", colour: "#00897B", format: (v) => (has(v) ? `${Math.round(v)}%` : "–"), least: 10 },
};
const drop = `<svg width="13" height="16" viewBox="0 0 13 16" aria-hidden="true"><path d="M6.5 1C9 4.5 11.5 7 11.5 10a5 5 0 0 1-10 0C1.5 7 4 4.5 6.5 1Z" fill="#00897B"/></svg>`;

/** The warmest and coolest room and the average, once there are two to compare. */
export function houseSummary(rooms) {
  const known = rooms.filter((r) => has(r.temperature));
  if (known.length < 2) return null;
  const sorted = [...known].sort((a, b) => a.temperature - b.temperature);
  return { warmest: sorted.at(-1), coolest: sorted[0], average: known.reduce((sum, r) => sum + r.temperature, 0) / known.length };
}

/** "up" or "down" when a room moved by more than a sensor's flicker in the last hour. */
export function trend(rows) {
  const last = rows?.at(-1);
  const before = last && rows.findLast((r) => r[0] <= last[0] - 3600);
  if (!has(last?.[1]) || !has(before?.[1])) return null;
  const change = last[1] - before[1];
  return Math.abs(change) < 0.3 ? null : change > 0 ? "up" : "down";
}

/** How many degrees every small chart covers, so a steeper line is a bigger change. */
function widest(rooms, history, key) {
  const spans = rooms.map((r) => history?.rooms[r.id]?.[key]).filter(Boolean).map((s) => s.high - s.low);
  return Math.max(MEASURES[key].least, ...spans);
}

function spark(rows, key, span) {
  const { column, colour } = MEASURES[key];
  const range = scale(rows.map((r) => r[column]), { least: span, above: 0.08, below: 0.08 });
  if (!range) return '<div class="spark"></div>';
  const points = rows.map((r, i) => [rows.length > 1 ? i / (rows.length - 1) : 1, r[column]]);
  return `<svg class="spark" viewBox="0 0 1000 56" preserveAspectRatio="none" aria-hidden="true">
    <path d="${path(points, range.y, { height: 56 })}" stroke="${colour}"/></svg>`;
}

export function roomCard(room, history, spans) {
  const main = room.measures[0];
  const own = history?.rooms[room.id];
  const { format } = MEASURES[main];
  const moving = main === "temperature" ? trend(own?.rows) : null;
  const range = own?.[main];
  return `<button class="card room" data-do="room" data-value="${esc(room.id)}">
    <span class="between"><strong>${esc(room.name)}</strong>${main === "temperature" && room.measures.includes("humidity")
      ? `<span class="humid" aria-label="Humidity ${MEASURES.humidity.format(room.humidity)}">${drop}${MEASURES.humidity.format(room.humidity)}</span>` : ""}</span>
    <span class="reading"><b>${format(room[main])}</b>${moving ? `<svg width="18" height="18" viewBox="0 0 18 18" role="img" aria-label="${moving === "up" ? "Rising" : "Falling"}">
      <path d="${moving === "up" ? "M4 14 14 4M6 4h8v8" : "M4 4l10 10M14 6v8H6"}" fill="none" stroke="#4A5956" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>` : ""}</span>
    ${own ? spark(own.rows, main, spans[main]) : '<div class="spark"></div>'}
    <span class="quiet low">${range ? `${format(range.low)} – ${format(range.high)}` : history ? "No readings" : "&nbsp;"}</span>
  </button>`;
}

function roomChart(room, history, data, ui) {
  const { rows } = history.rooms[room.id];
  const [start, length] = [history.start, history.end - history.start];
  const at = (seconds) => (seconds - start) / length;
  const lanes = room.measures.map((key, i) => ({
    key, ...MEASURES[key], height: i ? 90 : 300,
    range: scale(rows.map((r) => r[MEASURES[key].column]), i ? { least: 20, above: 0.12, below: 0.12, lines: 2 } : { least: key === "humidity" ? 20 : 4 }),
  })).filter((lane) => lane.range);
  if (!lanes.length) return '<div class="empty">Home Assistant has no readings for this time.</div>';
  const marks = roomMarks(history, data.time_zone, ui.width);
  const midnights = history.days === 1 ? [] : marks;
  let tip = "";
  if (has(ui.hover)) {
    const when = start + ui.hover * length;
    const row = rows.reduce((best, r) => (Math.abs(r[0] - when) < Math.abs(best[0] - when) ? r : best));
    const left = `${(ui.hover * 100).toFixed(2)}%`;
    const day = history.days === 1 ? "" : `${weekday(row[0], data.time_zone)} `;
    tip = `<div class="cursor${lanes.length > 1 ? "" : " only"}" style="left:${left}"></div>
      <div class="tip" style="left:${left};transform:translateX(${ui.hover > 0.6 ? "calc(-100% - 10px)" : "10px"})">
      <b>${day}${clock(row[0], data.time_zone)}</b>${lanes.map((l) => `<span>${l.name} ${l.format(row[l.column])}</span>`).join("")}</div>`;
  }
  const svg = (lane) => `<svg class="${lane.height === 90 ? "lane" : ""}" viewBox="0 0 1000 ${lane.height}" preserveAspectRatio="none" role="img"
      aria-label="${lane.name} in ${esc(room.name)} over the last ${history.days === 1 ? "24 hours" : "7 days"}">
      <path d="${lane.range.ticks.map((t) => `M0 ${(lane.range.y(t) * lane.height).toFixed(1)}H1000`).join("")}${
        midnights.map((m) => `M${(m.x * 1000).toFixed(1)} 0V${lane.height}`).join("")}" class="grid"/>
      <path d="${path(rows.map((r) => [at(r[0]), r[lane.column]]), lane.range.y, { height: lane.height })}" class="line" stroke="${lane.colour}"/></svg>`;
  const labels = (lane) => lane.range.ticks.map((t) =>
    `<span style="top:${(lane.range.y(t) * 100).toFixed(2)}%">${t}${lane.key === "humidity" ? "%" : "°"}</span>`).join("");
  const [first, second] = lanes;
  return `<div class="chart">
    <div class="scale plot">${labels({ ...first })}</div>
    <div class="plot area" data-plot>${svg({ ...first, height: 300 })}${tip}</div>
    ${second ? `<div class="scale lane">${labels(second)}</div>${svg(second)}` : ""}
    <span></span><div class="hours">${marks.map((m) =>
      `<span style="left:${(m.x * 100).toFixed(2)}%">${m.text}</span>`).join("")}<b class="end">Now</b></div>
  </div>`;
}

/** Low, average and high of each measure, with when they were. */
function roomStats(room, history, zone) {
  const own = history.rooms[room.id];
  const when = (seconds) => `${history.days === 1 ? "" : `${weekday(seconds, zone)} `}${clock(seconds, zone)}`;
  const cell = (text, note = "") => `<div><b>${text}</b>${note ? `<span>${note}</span>` : ""}</div>`;
  return `<div class="stats"><span></span><span>Low</span><span>Average</span><span>High</span>${room.measures.map((key) => {
    const [{ name, format, colour }, s] = [MEASURES[key], own[key]];
    return `<span class="what"><i style="background:${colour}"></i>${name}</span>${s
      ? cell(format(s.low), when(s.low_at)) + cell(format(s.average)) + cell(format(s.high), when(s.high_at))
      : cell("–") + cell("–") + cell("–")}`;
  }).join("")}</div>`;
}

function roomView(room, data, ui) {
  const history = ui.span === 7 ? ui.week : ui.roomDay;
  const ready = history?.rooms[room.id];
  return `<div class="card stack big">
    <div class="between centre"><button class="back" data-do="room" data-value="">${icon(ICONS.back)}<h2>${esc(room.name)}</h2></button></div>
    <div class="head"><div class="readings">${room.measures.map((key, i) => `<div>
      <span><i style="background:${MEASURES[key].colour}"></i>${MEASURES[key].name}</span><b${i ? "" : ' class="first"'}>${MEASURES[key].format(room[key])}</b></div>`).join("")}</div>
      <div class="side">${segment([["1", "24 hours"], ["7", "7 days"]], String(ui.span), "span", "Show")}</div></div>
    ${ready ? roomChart(room, history, data, ui) + roomStats(room, history, data.time_zone)
      : `<div class="empty tall">${esc(ui.lost ?? "")}</div>`}
  </div>`;
}

export function roomsView(data, ui) {
  const { rooms } = data;
  const setup = (name) => (ui.admin ? `<button class="soft white" data-do="setup">${name}</button>` : "");
  if (!rooms.length) {
    return `<div class="card empty rooms-empty"><h2>No rooms yet</h2>
      <div>Add a room to see its temperature and humidity here.</div>${ui.admin
        ? '<button class="boost" data-do="setup">Add a room</button>' : ""}</div>`;
  }
  const room = rooms.find((r) => r.id === ui.room);
  if (room) return roomView(room, data, ui);
  const house = houseSummary(rooms);
  const fact = (name, value, where) => `<div class="card"><div class="quiet">${name}</div><b>${degrees(value, true)}</b>
    <div class="quiet where">${esc(where)}</div></div>`;
  const spans = Object.fromEntries(Object.keys(MEASURES).map((key) => [key, widest(rooms, ui.roomDay, key)]));
  return `${house ? `<div class="facts house">${fact("Warmest", house.warmest.temperature, house.warmest.name)}${
    fact("Coolest", house.coolest.temperature, house.coolest.name)}${fact("Average", house.average, "All rooms")}</div>` : ""}
    <div class="rooms">${rooms.map((r) => roomCard(r, ui.roomDay, spans)).join("")}</div>
    <div class="between centre foot-note"><span class="quiet">${esc(ui.lost ?? "Last 24 hours")}</span>${setup("Add or edit rooms")}</div>`;
}

/** Current settings with any edits not saved yet on top. */
export function edited(data, changes) {
  const temperature = (key) => changes[`${key}_temperature`] ?? data.temperatures[key];
  return {
    week: weekFrom(changes.weekly_schedule ?? data.times.week),
    nightStart: changes.night_start ?? data.times.night_start,
    nightEnd: changes.night_end ?? data.times.night_end,
    temperatures: Object.fromEntries(["comfort", "daytime", "night", "away"].map((k) => [k, temperature(k)])),
  };
}

/** The range each temperature can move in without passing the others. */
export function limits(temps, bounds) {
  const [min, max] = [bounds.min ?? 5, bounds.max ?? 30];
  return {
    comfort: [Math.max(temps.daytime, temps.night), max],
    daytime: [temps.away, temps.comfort],
    night: [min, temps.comfort],
    away: [min, temps.daytime],
  };
}

export function timesView(data, ui) {
  const now = edited(data, ui.changes);
  const share = (minutes) => `${(minutes / DAY_MINUTES * 100).toFixed(3)}%`;
  const [ns, ne] = [toMinutes(now.nightStart), toMinutes(now.nightEnd)];
  const night = (ns < ne ? [[ns, ne]] : [[0, ne], [ns, DAY_MINUTES]]).filter(([a, b]) => b > a)
    .map(([a, b]) => `<i class="night" style="left:${share(a)};width:${share(b - a)}"></i>`).join("");
  const [day, index] = ui.selected;
  const chosen = now.week[day]?.[index];
  const rows = now.week.map((blocks, d) => {
    const name = cap(WEEKDAYS[d]);
    return `<div class="day"><span class="name">${name.slice(0, 3)}<span class="long">${name.slice(3)}</span></span>
      <div class="lane24" data-lane>${night}${blocks.map(([a, b], i) => {
        const on = d === day && i === index;
        return `<button class="block${on ? " chosen" : ""}" data-do="choose" data-day="${d}" data-index="${i}" aria-pressed="${on}"
          aria-label="${name} ${toTime(a)} to ${toTime(b)}" style="left:${share(a)};width:${share(b - a)}"><i></i><i></i></button>`;
      }).join("")}</div>
      <button class="add" data-do="add" data-day="${d}" aria-label="Add a time on ${name}"${added(blocks) ? "" : " disabled"}>+</button></div>`;
  }).join("");
  const edge = (part, label, value) => `<div class="edge">
    <button data-do="nudge" data-value="${part}" data-by="-${SNAP}" aria-label="${label} earlier">−</button><b>${toTime(value)}</b>
    <button data-do="nudge" data-value="${part}" data-by="${SNAP}" aria-label="${label} later">+</button></div>`;
  const range = limits(now.temperatures, data.temperatures);
  const step = data.temperatures.step;
  const temperature = (key, name, note) => {
    const value = now.temperatures[key];
    const [low, high] = range[key];
    return `<div class="card temp"><div><div class="quiet">${name}</div><b>${degrees(value)}</b></div>
      <div class="pair"><button data-do="warmth" data-value="${key}" data-by="-${step}" aria-label="Lower ${name}"${value - step < low - 1e-6 ? " disabled" : ""}>−</button>
      <button data-do="warmth" data-value="${key}" data-by="${step}" aria-label="Raise ${name}"${value + step > high + 1e-6 ? " disabled" : ""}>+</button></div>
      <div class="note">${note}</div></div>`;
  };
  return `<div class="card times">
    <div class="day ruler"><span class="name"></span><div>${[0, 6, 12, 18, 24].map((h) =>
      `<span style="left:${h / 24 * 100}%;transform:translateX(${h === 0 ? "0" : h === 24 ? "-100%" : "-50%"})">${String(h).padStart(2, "0")}</span>`).join("")}</div><span class="add"></span></div>
    ${rows}
    <div class="editor"><strong>${cap(WEEKDAYS[day])}</strong>
      ${chosen ? edge("start", "Start", chosen[0]) + edge("end", "End", chosen[1]) : ""}
      <div class="tools"><button class="soft" data-do="copy" data-value="5">Copy to weekdays</button>
        <button class="soft" data-do="copy" data-value="7">Copy to all</button>
        ${chosen ? '<button class="remove" data-do="remove">Remove</button>' : ""}</div></div>
  </div>
  <div class="four">
    ${temperature("comfort", "Comfort", "At the times above")}
    ${temperature("daytime", "Daytime", "In between")}
    ${temperature("night", "Night", `<input type="time" data-field="night_start" aria-label="Night starts" value="${now.nightStart}">–<input type="time" data-field="night_end" aria-label="Night ends" value="${now.nightEnd}">`)}
    ${temperature("away", "Away", "When nobody’s home")}
  </div>`;
}

function yesterdayView(learning) {
  const curves = [learning.actual, learning.expected];
  const range = scale(curves.flat().map((p) => p[1]), { above: 0.1, below: 0.1, lines: 3 });
  if (!range) return `<div class="card stack"><strong>Yesterday</strong><div class="empty small">Shows here from tomorrow</div></div>`;
  const line = (rows) => path(rows.map(([minute, v]) => [minute / DAY_MINUTES, v]), range.y, { height: 200 });
  const key = (colour, name) => `<span><i style="background:${colour}"></i>${name}</span>`;
  return `<div class="card stack"><div class="between wrap"><strong>Yesterday</strong><span class="keys">
      ${learning.actual.length ? key("#C2410C", "Actual") : ""}${learning.expected.length ? key("#8FA09C", "Forecast") : ""}</span></div>
    <div class="chart yesterday"><div class="scale">${range.ticks.map((t) =>
      `<span style="top:${(range.y(t) * 100).toFixed(2)}%">${t}°</span>`).join("")}</div>
    <svg viewBox="0 0 1000 200" preserveAspectRatio="none" role="img" aria-label="Yesterday’s real temperature compared with the forecast">
      <path d="${range.ticks.map((t) => `M0 ${(range.y(t) * 200).toFixed(1)}H1000`).join("")}" class="grid"/>
      <path d="${line(learning.expected)}" class="expected"/><path d="${line(learning.actual)}" class="inside"/></svg>
    <span></span><div class="between hours24"><span>00:00</span><span>06:00</span><span>12:00</span><span>18:00</span><span>24:00</span></div></div>
  </div>`;
}

export function learningView(data, ui) {
  const learning = data.learning;
  const done = learning.steps.filter((s) => s.done).length;
  const all = learning.steps.length;
  const [title, text] = learningHeadline(learning);
  const on = ui.early ?? learning.enabled;
  const round = 2 * Math.PI * 45;
  const facts = [["warm_minutes", "to warm 1°"], ["cool_minutes", "to lose 1°"], ["delay_minutes", "before you feel it"]];
  return `<div class="two">
    <div class="card stack learn">
      <div class="ring"><svg width="108" height="108" viewBox="0 0 108 108" role="img" aria-label="${done} of ${all} steps done">
        <circle cx="54" cy="54" r="45" fill="none" stroke="#E3EAE8" stroke-width="13"/>
        ${done ? `<circle cx="54" cy="54" r="45" fill="none" stroke="#C2410C" stroke-width="13" stroke-linecap="${done < all ? "round" : "butt"}"
          stroke-dasharray="${(round * done / all).toFixed(1)} ${round.toFixed(1)}" transform="rotate(-90 54 54)"/>` : ""}
        <text x="54" y="63" text-anchor="middle" font-size="26" font-weight="700" fill="#14211F">${done}/${all}</text></svg>
        <div><h2>${title}</h2><div class="quiet">${esc(text)}</div></div></div>
      <div class="steps">${learning.steps.map((s) => `<div><svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true">
        <circle cx="12" cy="12" r="11" fill="${s.done ? "#14211F" : "#fff"}" stroke="${s.done ? "#14211F" : "#A9B8B4"}" stroke-width="2"/>
        <path d="${s.done ? "M7 12.5l3.5 3.5L17 9" : ""}" fill="none" stroke="#fff" stroke-width="2.5"/></svg>
        <span>${STEP_NAMES[s.name]}</span><span class="quiet">${stepValue(s)}</span></div>`).join("")}</div>
      <button class="switch" role="switch" aria-checked="${on}" data-do="early"><span>Start early to be warm on time</span><i><i></i></i></button>
    </div>
    <div class="column">${yesterdayView(learning)}
      ${facts.some(([key]) => has(learning.facts[key])) ? `<div class="facts">${facts.map(([key, name]) =>
        `<div class="card"><b>${spoken(learning.facts[key])}</b><div class="quiet">${name}</div></div>`).join("")}</div>` : ""}
    </div>
  </div>`;
}

export function pageView(data, ui) {
  const views = { now: nowView, rooms: roomsView, times: timesView, learning: learningView };
  return `<div class="page">${topView(ui, data)}
    ${data ? views[ui.tab](data, ui) : `<div class="card empty">${esc(ui.waiting)}</div>`}
    ${ui.problem ? `<div class="toast" role="alert">${esc(ui.problem)}</div>` : ""}
    <nav class="foot">${TABS.map(([key, name]) => `<button data-do="tab" data-value="${key}" aria-pressed="${key === ui.tab}">${icon(ICONS[key])}${name}</button>`).join("")}</nav>
  </div>`;
}

/* ---------- Style ---------- */

const STYLE = `
:host{display:block;container-type:inline-size;min-height:100vh;min-height:100dvh;background:#EEF2F1;color:#14211F;color-scheme:light;
  font:400 16px/1.35 "Figtree Heating",system-ui,sans-serif;-webkit-text-size-adjust:100%;-webkit-font-smoothing:antialiased}
*{box-sizing:border-box}
.page{max-width:1240px;margin:0 auto;display:flex;flex-direction:column;gap:20px;min-height:100vh;min-height:100dvh;
  padding:calc(24px + var(--safe-area-inset-top,env(safe-area-inset-top,0px))) calc(32px + var(--safe-area-inset-right,env(safe-area-inset-right,0px))) 32px calc(32px + var(--safe-area-inset-left,env(safe-area-inset-left,0px)))}
button{font:inherit;color:inherit;border:0;background:none;cursor:pointer;min-height:44px;padding:0 16px;border-radius:12px;-webkit-tap-highlight-color:transparent;touch-action:manipulation}
button:disabled{opacity:.35;cursor:default}
button:focus-visible,input:focus-visible{outline:3px solid #2F6FDB;outline-offset:2px}
h2{margin:0;font-size:26px;font-weight:700;line-height:1.15}
.quiet{color:#4A5956}div.quiet,.between>.quiet{font-weight:500}.ring .quiet,.facts .quiet{font-weight:400}
.top{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.menu{padding:0;width:44px;flex:none;display:grid;place-items:center}
.controls{display:flex;gap:12px;position:relative;margin-left:auto;min-width:0}
.seg{display:flex;gap:4px;padding:4px;background:#DFE7E5;border-radius:16px}
.seg button{color:#445350;font-weight:600}
.seg button[aria-pressed=true]{background:#fff;color:#14211F;box-shadow:0 1px 3px #14211f26}
.boost{min-height:52px;background:#14211F;color:#fff;font-weight:600;border-radius:16px;display:flex;align-items:center;justify-content:center;gap:10px;flex:none}
.boost.on{background:#C2410C;flex-direction:column;gap:0;line-height:1.2;font-variant-numeric:tabular-nums}
.boost small{font-size:14px;font-weight:500}
.pop{position:absolute;right:0;top:60px;z-index:5;background:#fff;border-radius:16px;padding:6px;box-shadow:0 12px 32px #14211f33;display:flex;flex-direction:column;min-width:170px}
.pop button{text-align:left;font-weight:500}
@media(hover:hover){.pop button:hover{background:#EEF2F1}}
.card{background:#fff;border-radius:22px;padding:24px;min-width:0}
.stack{display:flex;flex-direction:column;gap:16px}.big{gap:20px}
.between{display:flex;justify-content:space-between;gap:8px}.wrap{flex-wrap:wrap}
.head{display:flex;flex-wrap:wrap;align-items:flex-end;justify-content:space-between;gap:16px}
.readings{display:flex;flex-wrap:wrap;align-items:flex-end;gap:14px 36px;font-variant-numeric:tabular-nums}
.readings span{display:flex;align-items:center;gap:8px;color:#4A5956;font-weight:500}
.readings i,.keys i{width:20px;height:4px;border-radius:2px}
.readings b{display:block;font-size:34px;font-weight:600;line-height:1.15}
.readings .first{font-size:64px;font-weight:700;line-height:1;letter-spacing:-.03em}
.side{display:flex;flex-wrap:wrap;align-items:center;gap:12px}
.status{display:flex;align-items:center;gap:8px;font-weight:600;padding-right:8px}
.status>i{width:14px;height:14px;border-radius:4px;background:#FFD2AE;flex:none}
.soft{background:#EEF2F1;font-weight:600}
.chart{display:grid;grid-template-columns:34px minmax(0,1fr);font-size:14px;color:#4A5956;font-variant-numeric:tabular-nums}
.plot{position:relative;height:300px}
.area{touch-action:pan-y;user-select:none;-webkit-user-select:none}
.chart svg{display:block;width:100%;height:100%;border-radius:12px}
.scale{position:relative}.scale span{position:absolute;left:0;transform:translateY(-50%)}
.lane{height:90px!important;margin-top:8px}
.chart path{vector-effect:non-scaling-stroke}
.grid{stroke:#DCE4E2;stroke-width:1;fill:none}
.target{stroke:#14211F;stroke-width:2;stroke-dasharray:6 5;fill:none}
.inside{stroke:#C2410C;stroke-width:3.5;stroke-linejoin:round;fill:none}
.outside{stroke:#2F6FDB;stroke-width:3;stroke-linejoin:round;fill:none}
.expected{stroke:#8FA09C;stroke-width:3;stroke-linejoin:round;fill:none}
.tag{position:absolute;top:10px;padding-left:8px;color:#8A2F08;font-weight:600;white-space:nowrap;pointer-events:none}
.cursor{position:absolute;top:0;bottom:-98px;border-left:2px solid #14211F;pointer-events:none}
.tip{position:absolute;top:8px;background:#14211F;color:#fff;border-radius:12px;padding:10px 14px;pointer-events:none;white-space:nowrap;z-index:2;display:flex;flex-direction:column}
.hours{position:relative;height:20px;margin-top:8px}.hours span{position:absolute;transform:translateX(-50%)}.hours b{color:#14211F}
.empty{min-height:160px;display:grid;place-items:center;text-align:center;color:#4A5956;padding:24px}
.empty.small{min-height:120px}.empty.tall{min-height:420px}
.centre{align-items:center}
.picker{display:flex;align-items:center;gap:4px;margin:-6px 0 -6px -10px}.picker button{width:44px;padding:0;display:grid;place-items:center}
.picker strong{font-size:18px;font-weight:600}
.row .who{display:block}
.row{display:grid;grid-template-columns:minmax(0,1fr) auto auto;align-items:center;gap:16px;padding:16px 0;border-top:1px solid #DCE4E2;font-variant-numeric:tabular-nums}
.row b{display:block;font-size:22px;font-weight:600}.row span{color:#4A5956}.row strong{font-weight:600}.row .cost{width:64px;text-align:right}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:20px;font-variant-numeric:tabular-nums}
.figure{display:flex;align-items:baseline;gap:8px}.figure b{font-size:40px;font-weight:700;line-height:1;letter-spacing:-.02em}
.wait{font-size:20px;font-weight:600;max-width:14em}
.bars{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:10px;align-items:center}.bars strong{text-align:right}
.track{display:block;height:18px}.track>i{display:flex;height:100%;gap:2px;border-radius:6px;overflow:hidden}
.spent{background:#C2410C}.left{background:#FFD2AE}.past{background:#A9B8B4}
.week{gap:12px}
.columns{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:8px;height:124px;text-align:center;font-size:14px}
.columns button{display:flex;flex-direction:column;justify-content:flex-end;align-items:stretch;gap:4px;padding:0;min-width:0;border-radius:8px}
.columns [aria-pressed=true] span{color:#14211F;font-weight:700;text-decoration:underline;text-underline-offset:3px}
.columns b{font-weight:600}.columns i{background:#A9B8B4;border-radius:6px}.columns .today{background:#C2410C}.columns span{color:#4A5956}
.times{display:flex;flex-direction:column;gap:10px}
.day{display:flex;align-items:center;gap:12px}
.name{width:96px;flex:none;font-weight:600}
.add{width:44px;flex:none;padding:0;font-size:24px;color:#4A5956}
.ruler{font-size:14px;color:#4A5956}.ruler div{position:relative;height:20px;flex:1}.ruler div span{position:absolute}
.lane24{position:relative;flex:1;height:48px;background:#EEF2F1;border-radius:12px;min-width:0;overflow:hidden}
.night{position:absolute;top:0;bottom:0;background:#DDE5E3}
.block{position:absolute;top:4px;bottom:4px;min-height:0;padding:0;border-radius:9px;background:#D9571C;display:flex;align-items:center;justify-content:space-between;cursor:grab;overflow:hidden}
.block.chosen{background:#8A2F08;touch-action:none}
.block:focus-visible{outline-offset:-3px;outline-color:#fff}
.block i{width:3px;height:16px;border-radius:2px;background:#ffffffb3;margin:0 5px;flex:none}
.block i+i{margin-left:0}
.editor{display:flex;flex-wrap:wrap;align-items:center;gap:12px 24px;padding-top:16px;margin-top:6px;border-top:1px solid #DCE4E2}
.editor>strong{min-width:92px;font-size:18px}
.edge{display:flex;align-items:center;gap:6px;font-variant-numeric:tabular-nums}
.edge b{font-size:22px;min-width:66px;text-align:center}
.edge button{width:44px;padding:0;background:#EEF2F1;font-size:22px}
.tools{display:flex;flex-wrap:wrap;gap:8px}
.remove{color:#A3300A;font-weight:600}
.four{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:20px}
.temp{display:grid;grid-template-columns:1fr auto;align-items:center;gap:10px 8px;padding:20px}
.temp b{font-size:32px;line-height:1.1}
.pair{display:flex;gap:8px}.pair button{width:44px;height:44px;padding:0;background:#EEF2F1;font-size:24px}
.note{grid-column:1/-1;color:#4A5956;font-size:14px;display:flex;align-items:center;gap:6px;min-height:36px}
.note input{font:600 16px/1 "Figtree Heating",system-ui,sans-serif;color:#14211F;background:#EEF2F1;border:0;border-radius:10px;height:36px;padding:0 8px;min-width:0;width:0;flex:1;text-align:center}
.note input::-webkit-calendar-picker-indicator{display:none}
.two{display:grid;grid-template-columns:minmax(0,5fr) minmax(0,7fr);gap:20px;align-items:start}
.column{display:flex;flex-direction:column;gap:20px;min-width:0}
.learn{gap:22px}.ring{display:flex;align-items:center;gap:20px}.ring svg{flex:none}
.steps>div{display:grid;grid-template-columns:24px minmax(0,1fr) auto;gap:12px;align-items:center;padding:11px 0;border-top:1px solid #E3EAE8}
.steps span{font-weight:500}.steps .quiet{font-weight:400;font-variant-numeric:tabular-nums}
.switch{display:flex;align-items:center;justify-content:space-between;gap:16px;padding:14px 16px;background:#EEF2F1;border-radius:16px;text-align:left;width:100%}
.switch span{font-weight:600}
.switch>i{flex:none;width:52px;height:32px;padding:4px;border-radius:16px;background:#8FA09C;transition:background .15s}
.switch>i>i{display:block;width:24px;height:24px;border-radius:50%;background:#fff;transition:transform .15s}
.switch[aria-checked=true]>i{background:#C2410C}.switch[aria-checked=true]>i>i{transform:translateX(20px)}
.keys{display:flex;flex-wrap:wrap;align-items:center;gap:6px 18px;color:#4A5956}.keys span{display:flex;align-items:center;gap:8px}
.yesterday svg{height:200px}.hours24{margin-top:8px}
.facts{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:20px}.facts .card{padding:20px}.facts b{font-size:28px;line-height:1.2}
.rooms{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:20px}
.room{text-align:left;display:flex;flex-direction:column;gap:8px;min-height:0;font-variant-numeric:tabular-nums}
@media(hover:hover){.room:hover{box-shadow:0 4px 16px #14211f1f}}
.room>.between{align-items:center;min-height:22px}.room strong{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:600}
.humid{display:flex;align-items:center;gap:5px;flex:none;color:#4A5956;font-weight:500}
.reading{display:flex;align-items:center;gap:8px}.reading b{font-size:40px;font-weight:700;line-height:1.05;letter-spacing:-.02em}
.spark{display:block;width:100%;height:56px}.spark path,.chart .line{fill:none;stroke-width:3;stroke-linejoin:round;vector-effect:non-scaling-stroke}.spark path{stroke-width:2.5}
.low{font-size:14px}
.house b{font-variant-numeric:tabular-nums}.where{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.white{background:#fff}.rooms-empty{gap:12px;min-height:320px;align-content:center}
.back{display:flex;align-items:center;gap:8px;padding:0 12px 0 0;margin:-6px 0 -6px -8px;text-align:left}
.cursor.only{bottom:0}.hours .end{position:absolute;right:0}
.stats{display:grid;grid-template-columns:minmax(0,1.3fr) repeat(3,minmax(0,1fr));gap:14px 12px;padding-top:18px;border-top:1px solid #DCE4E2;font-variant-numeric:tabular-nums}
.stats>span,.stats div span{color:#4A5956}.stats b{display:block;font-size:22px;font-weight:600;line-height:1.2}.stats div span{font-size:14px}
.stats .what{display:flex;align-items:center;gap:8px;color:#14211F;font-weight:500}.what i{width:14px;height:4px;border-radius:2px;flex:none}
.toast{position:fixed;left:50%;bottom:calc(24px + env(safe-area-inset-bottom,0px));transform:translateX(-50%);background:#14211F;color:#fff;border-radius:14px;padding:14px 18px;z-index:9;width:max-content;max-width:min(520px,calc(100% - 32px));font-weight:500}
.foot{display:none}
@container (max-width:980px){.four{grid-template-columns:repeat(2,minmax(0,1fr))}}
@container (max-width:760px){
  .page{gap:12px;padding:calc(12px + var(--safe-area-inset-top,env(safe-area-inset-top,0px))) calc(12px + var(--safe-area-inset-right,env(safe-area-inset-right,0px))) 0 calc(12px + var(--safe-area-inset-left,env(safe-area-inset-left,0px)))}
  .tabs,.minor,.long{display:none}
  .top{flex-wrap:nowrap;gap:4px}.controls{flex:1;gap:8px}.controls .seg{flex:1}.controls .seg button{flex:1;padding:0 6px}.boost{padding:0 14px}
  .card{padding:18px;border-radius:18px}.cards,.four{gap:12px}.two{grid-template-columns:minmax(0,1fr);gap:12px}.column{gap:12px}
  .head{gap:14px}.readings{gap:10px 22px}.readings .first{font-size:48px}.readings b{font-size:26px}
  .side{width:100%;justify-content:space-between}
  .plot{height:230px}
  .big .keys{gap:6px 12px;font-size:14px}.big .keys span{gap:6px}.big .keys i{width:14px}
  .name{width:36px}.day{gap:8px}.times{padding:14px 10px 18px 14px}.add{width:40px}
  .editor{gap:12px}.editor>strong{flex:1 1 100%}.edge{gap:2px;flex:1}.tools{gap:4px;font-size:15px}.tools button{padding:0 12px}.edge b{min-width:56px;font-size:20px;flex:1}
  .temp{padding:14px;grid-template-columns:minmax(0,1fr)}.pair button{flex:1}.temp b{font-size:28px}
  .note input{padding:0}
  .facts{gap:12px}.facts .card{padding:14px;font-size:14px}.facts b{font-size:20px}
  .rooms{grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.room{padding:14px}.reading b{font-size:32px}.spark{height:48px}
  .stats{gap:12px 8px;font-size:14px}.stats b{font-size:18px}.stats .what i{display:none}
  .house .where{font-size:14px}
  .foot{display:flex;position:sticky;bottom:0;z-index:4;margin:auto -12px 0;background:#fff;border-top:1px solid #DCE4E2;padding:6px 8px calc(6px + var(--safe-area-inset-bottom,env(safe-area-inset-bottom,0px)))}
  .foot button{flex:1 1 auto;min-height:56px;padding:0;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:3px;font-size:14px;font-weight:600;color:#4A5956}
  .foot button[aria-pressed=true]{color:#A3300A}
  .toast{bottom:calc(88px + env(safe-area-inset-bottom,0px))}
}
@media(prefers-reduced-motion:reduce){*{transition:none!important}}
`;

/* ---------- The element ---------- */

/** Change the page to match new markup, keeping focus and drags alive. */
export function morph(from, to) {
  const [old, fresh] = [[...from.childNodes], [...to.childNodes]];
  fresh.forEach((node, i) => {
    const current = old[i];
    if (!current) { from.append(node); return; }
    if (current.nodeType !== node.nodeType || current.nodeName !== node.nodeName) { current.replaceWith(node); return; }
    if (node.nodeType !== 1) {
      if (current.data !== node.data) current.data = node.data;
      return;
    }
    for (const { name } of [...current.attributes]) if (!node.hasAttribute(name)) current.removeAttribute(name);
    for (const { name, value } of node.attributes) if (current.getAttribute(name) !== value) current.setAttribute(name, value);
    if (node.nodeName === "INPUT" && !current.matches(":focus") && current.value !== node.value) current.value = node.value;
    morph(current, node);
  });
  old.slice(fresh.length).forEach((node) => node.remove());
}

let fontLoaded = false;
function loadFont() {
  if (fontLoaded || typeof FontFace === "undefined") return;
  fontLoaded = true;
  const face = new FontFace("Figtree Heating", `url(${new URL("figtree.woff2", import.meta.url)})`, { weight: "300 900", display: "swap" });
  face.load().then((font) => document.fonts.add(font), () => { fontLoaded = false; });
}

const Base = typeof HTMLElement === "undefined" ? class {} : HTMLElement;

export class HeatingPanel extends Base {
  constructor() {
    super();
    this._ui = {
      tab: "now", view: "chart", boosts: false, hover: null, selected: [0, 0], changes: {}, width: 900,
      mode: null, early: null, problem: null, waiting: "", menuButton: false,
      day: null, past: null, lost: null,
      room: null, span: 1, roomDay: null, week: null, admin: false,
    };
    this._data = null;
    this._unsubscribe = null;
  }

  set hass(hass) {
    const changed = this._hass?.connection !== hass?.connection;
    this._hass = hass;
    this._ui.admin = Boolean(hass?.user?.is_admin);
    this._updateMenuButton();
    if (changed && this.isConnected) this._connect();
  }

  get hass() { return this._hass; }

  set narrow(value) { this._narrow = value; this._updateMenuButton(); }

  set panel(panel) {
    const changed = this._entry !== panel?.config?.entry_id;
    this._entry = panel?.config?.entry_id;
    if (changed && this.isConnected) { this._data = null; this._connect(); }
  }

  _updateMenuButton() {
    const show = Boolean(this._narrow || this._hass?.dockedSidebar === "always_hidden");
    if (show !== this._ui.menuButton) this._set({ menuButton: show });
  }

  connectedCallback() {
    if (!this.shadowRoot) this._build();
    loadFont();
    this._sizes = new ResizeObserver(() => {
      const width = this._body.querySelector("[data-plot]")?.clientWidth;
      if (width && Math.abs(width - this._ui.width) > 4) this._set({ width });
    });
    this._sizes.observe(this);
    this._waiting = setTimeout(() => this._set({ waiting: "Starting up…" }), 1500);
    this._render();
    this._connect();
  }

  disconnectedCallback() {
    this._save();
    this._sizes?.disconnect();
    clearTimeout(this._waiting);
    clearTimeout(this._retry);
    this._disconnect();
  }

  _build() {
    const root = this.attachShadow({ mode: "open" });
    root.innerHTML = `<style>${STYLE}</style><div></div>`;
    this._body = root.lastElementChild;
    root.addEventListener("click", (event) => this._click(event));
    root.addEventListener("change", (event) => this._field(event));
    root.addEventListener("keydown", (event) => { if (event.key === "Escape" && this._ui.boosts) this._set({ boosts: false }); });
    root.addEventListener("pointerdown", (event) => { this._scrub(event); this._grab(event); });
    root.addEventListener("pointermove", (event) => { if (!this._drag) this._scrub(event); this._pull(event); });
    for (const name of ["pointerup", "pointercancel"]) root.addEventListener(name, (event) => this._drop(event));
    root.addEventListener("pointerout", (event) => {
      if (this._ui.hover !== null && !event.relatedTarget?.closest?.("[data-plot]")) this._set({ hover: null });
    });
  }

  /* ----- Live data ----- */

  _disconnect() {
    this._link = null;
    this._ready?.();
    this._ready = null;
    this._unsubscribe?.();
    this._unsubscribe = null;
  }

  async _connect() {
    this._disconnect();
    clearTimeout(this._retry);
    const connection = this._hass?.connection;
    if (!connection || !this._entry) return;
    const link = this._link = {};
    const again = () => this._connect();
    connection.addEventListener("ready", again);
    this._ready = () => connection.removeEventListener("ready", again);
    const retry = () => {
      if (this._link !== link) return;
      clearTimeout(this._retry);
      this._retry = setTimeout(again, 2000);
    };
    try {
      const unsubscribe = await connection.subscribeMessage((data) => {
        if (this._link !== link) return;
        if (data) this._receive(data);
        else retry();
      }, { type: `${DOMAIN}/subscribe`, entry_id: this._entry }, { resubscribe: false });
      const stop = () => { try { Promise.resolve(unsubscribe()).catch(() => {}); } catch { /* already gone */ } };
      if (this._link === link) this._unsubscribe = stop;
      else stop();
    } catch {
      retry();
    }
  }

  _receive(data) {
    this._data = data;
    if (this._ui.day && !data.days.some((d) => d.date === this._ui.day)) this._ui.day = null;
    // Today is still happening. Days that are over do not change.
    if (this._ui.day === data.days.at(-1).date && data.now - (this._loaded ?? 0) >= 60) this._load();
    if (this._ui.room && !data.rooms.some((r) => r.id === this._ui.room)) this._ui.room = null;
    if (this._ui.tab === "rooms") this._loadRooms();
    const [day, index] = this._ui.selected;
    if (!this._touched) {
      // Start on today, on the period that matters now or next.
      const today = (new Date(`${data.days.at(-1).date}T12:00:00Z`).getUTCDay() + 6) % 7;
      this._ui.selected = [today, 0];
    } else {
      const blocks = edited(data, this._ui.changes).week[day];
      if (index >= blocks.length) this._ui.selected = [day, Math.max(0, blocks.length - 1)];
    }
    this._render();
  }

  async _send(type, fields = {}) {
    try {
      this._receive(await this._hass.connection.sendMessagePromise({ type: `${DOMAIN}/${type}`, entry_id: this._entry, ...fields }));
      return true;
    } catch (error) {
      this._complain(error?.message || "That didn’t reach Home Assistant. Try again.");
      return false;
    }
  }

  _complain(problem) {
    clearTimeout(this._complaint);
    this._set({ problem });
    this._complaint = setTimeout(() => this._set({ problem: null }), 6000);
  }

  /* ----- Drawing ----- */

  _set(changes) {
    Object.assign(this._ui, changes);
    this._render();
  }

  _render() {
    if (!this._body) return;
    const template = document.createElement("template");
    template.innerHTML = pageView(this._data, this._ui);
    morph(this._body, template.content);
  }

  /* ----- Taps ----- */

  _click(event) {
    const button = event.target.closest?.("[data-do]");
    if (!button) {
      if (this._ui.boosts) this._set({ boosts: false });
      return;
    }
    const { do: action, value, by, day, index, top } = button.dataset;
    if (this._ui.boosts && action !== "boosts") this._ui.boosts = false;
    this[`_do_${action}`]({ value, by: Number(by), day: Number(day), index: Number(index), top });
  }

  _do_sidebar() { this.dispatchEvent(new Event("hass-toggle-menu", { bubbles: true, composed: true })); }
  _do_tab({ value }) {
    this._set({ tab: value, hover: null, lost: null, room: null, span: 1 });
    if (value === "rooms" && this._data) this._loadRooms();
    this._top();
  }
  _top() { (this.ownerDocument.scrollingElement ?? this).scrollTo?.(0, 0); }
  _do_view({ value }) { this._set({ view: value, hover: null }); }
  _do_day({ value, top }) {
    this._set({ day: value || null, hover: null, lost: null });
    if (value) this._load();
    if (top) this._body.querySelector(".big")?.scrollIntoView({ block: "nearest" });
  }

  async _load() {
    const { day } = this._ui;
    this._loaded = this._data.now;
    try {
      const past = await this._hass.connection.sendMessagePromise({ type: `${DOMAIN}/past_day`, entry_id: this._entry, date: day });
      if (this._ui.day === day) this._set({ past, lost: null });
    } catch {
      if (this._ui.day === day) this._set({ lost: "That day couldn’t be loaded. Try again." });
    }
  }

  /* ----- Rooms ----- */

  _do_room({ value }) {
    this._set({ room: value || null, span: 1, week: null, hover: null });
    this._top();
  }

  _do_span({ value }) {
    this._set({ span: Number(value), hover: null });
    this._loadRooms();
  }

  _do_setup() {
    history.pushState(null, "", `/config/integrations/integration/${DOMAIN}`);
    window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: false } }));
  }

  /** Fetch what the open page needs: every few minutes, or when the rooms change. */
  async _loadRooms() {
    const { room, span } = this._ui;
    const days = room && span === 7 ? 7 : 1;
    const wanted = JSON.stringify([days, days === 7 ? room : this._data.rooms.map((r) => [r.id, r.measures])]);
    const fresh = this._asked?.wanted === wanted && this._data.now - this._asked.at < (days === 7 ? 1800 : 300);
    if (!this._data.rooms.length || fresh) return;
    const asked = this._asked = { wanted, at: this._data.now };
    try {
      const history = await this._hass.connection.sendMessagePromise({
        type: `${DOMAIN}/rooms`, entry_id: this._entry, days, ...(days === 7 ? { room } : {}) });
      if (days === 1) this._set({ roomDay: history, lost: null });
      else if (this._ui.room === room) this._set({ week: history, lost: null });
    } catch {
      if (this._asked === asked) this._asked = null;
      this._set({ lost: "The readings couldn’t be loaded" });
    }
  }

  _do_boosts() { this._set({ boosts: !this._ui.boosts }); }

  async _do_mode({ value }) {
    this._set({ mode: value });
    await this._send("set_mode", { mode: value });
    this._set({ mode: null });
  }

  async _do_boost({ value }) {
    this._render();
    await this._send("boost", { minutes: Number(value) });
  }

  async _do_early() {
    const enabled = !(this._ui.early ?? this._data.learning.enabled);
    this._set({ early: enabled });
    await this._send("early_start", { enabled });
    this._set({ early: null });
  }

  /* ----- Comfort times ----- */

  _edit(changes, selected = this._ui.selected) {
    this._touched = true;
    this._set({ changes: { ...this._ui.changes, ...changes }, selected });
    clearTimeout(this._saving);
    if (!this._drag) this._saving = setTimeout(() => this._save(), 700);
  }

  async _save() {
    clearTimeout(this._saving);
    const changes = this._ui.changes;
    if (!Object.keys(changes).length || this._sending) return;
    this._sending = true;
    const saved = await this._send("set_times", { changes });
    this._sending = false;
    if (this._ui.changes === changes || !saved) this._set({ changes: {} });
    else this._save();
  }

  _week() { return edited(this._data, this._ui.changes).week; }
  _editDay(day, blocks, index) {
    const week = this._week();
    week[day] = blocks;
    this._edit({ weekly_schedule: weekTo(week) }, [day, index]);
  }

  _do_choose({ day, index }) { this._touched = true; this._set({ selected: [day, index] }); }
  _do_add({ day }) {
    const result = added(this._week()[day]);
    if (result) this._editDay(day, ...result);
  }
  _do_nudge({ value, by }) {
    const [day, index] = this._ui.selected;
    this._editDay(day, moved(this._week()[day], index, value, by), index);
  }
  _do_remove() {
    const [day, index] = this._ui.selected;
    this._editDay(day, this._week()[day].filter((_, i) => i !== index), Math.max(0, index - 1));
  }
  _do_copy({ value }) {
    const week = this._week();
    const from = week[this._ui.selected[0]];
    this._edit({ weekly_schedule: weekTo(week.map((blocks, i) => (i < Number(value) ? from : blocks))) });
  }
  _do_warmth({ value, by }) {
    const temps = edited(this._data, this._ui.changes).temperatures;
    this._edit({ [`${value}_temperature`]: Math.round((temps[value] + by) * 100) / 100 });
  }
  _field(event) {
    const { field } = event.target.dataset;
    if (!field || !/^\d\d:\d\d/.test(event.target.value)) return;
    this._edit({ [field]: event.target.value.slice(0, 5) });
  }

  _grab(event) {
    const block = event.target.closest?.(".block");
    if (!block || event.button) return;
    const [day, index] = [Number(block.dataset.day), Number(block.dataset.index)];
    const [d, i] = this._ui.selected;
    // A finger scrolling past must not move anything: tap a block first, then drag it.
    if (event.pointerType !== "mouse" && !(d === day && i === index)) return;
    const box = block.getBoundingClientRect();
    const reach = Math.min(16, box.width / 3);
    const x = event.clientX - box.left;
    this._drag = {
      day, index, x: event.clientX, width: block.parentElement.clientWidth, from: this._week()[day][index],
      part: x < reach ? "start" : x > box.width - reach ? "end" : "both", id: event.pointerId,
    };
    block.setPointerCapture(event.pointerId);
    clearTimeout(this._saving);
    this._do_choose({ day, index });
  }

  _pull(event) {
    const drag = this._drag;
    if (!drag || drag.id !== event.pointerId) return;
    const by = Math.round((event.clientX - drag.x) / drag.width * DAY_MINUTES / SNAP) * SNAP;
    if (by === (drag.by ?? 0)) return;
    drag.by = by;
    this._editDay(drag.day, moved(this._week()[drag.day], drag.index, drag.part, by, drag.from), drag.index);
  }

  _drop(event) {
    if (!this._drag || this._drag.id !== event.pointerId) return;
    this._drag = null;
    if (Object.keys(this._ui.changes).length) this._edit({});
  }

  /* ----- Reading the chart ----- */

  _scrub(event) {
    const plot = event.target.closest?.("[data-plot]");
    if (!plot) return;
    const box = plot.getBoundingClientRect();
    this._set({ hover: Math.max(0, Math.min(1, (event.clientX - box.left) / box.width)) });
  }
}

if (typeof customElements !== "undefined" && !customElements.get("central-heating-panel")) {
  customElements.define("central-heating-panel", HeatingPanel);
}
