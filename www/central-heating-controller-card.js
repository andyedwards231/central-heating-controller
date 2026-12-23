/* A read-only 24-hour temperature chart for a wall tablet. */

const NAME = "central-heating-forecast-card";
const FORECAST = "indoor_temperature_forecast";

class CentralHeatingForecastCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = null;
    this._hass = null;
  }

  setConfig(config) {
    if (!config || !config.entity) throw new Error("entity is required");
    this._config = config;
    const [, objectId = ""] = config.entity.split(".");
    this._forecastId = config.entities?.[FORECAST] || `sensor.${objectId.replace(/_status$/, "")}_${FORECAST}`;
    this._requestRender(true);
  }

  set hass(hass) {
    this._hass = hass;
    this._requestRender();
  }

  get hass() { return this._hass; }

  getCardSize() { return 4; }

  getGridOptions() { return { columns: 12, rows: 6, min_columns: 6, min_rows: 5 }; }

  _requestRender(force = false) {
    if (!this._config) return;
    // Home Assistant replaces changed State objects, so comparing them is enough
    // to ignore the many updates that have nothing to do with this card.
    const inputs = [
      Boolean(this._hass), this._hass?.language, JSON.stringify(this._hass?.locale), this._hass?.config?.time_zone,
      this._state(this._config.entity), this._forecastId, this._state(this._forecastId),
    ];
    if (!force && this._inputs?.every((value, index) => value === inputs[index])) return;
    this._render();
    this._inputs = inputs;
  }

  _state(entityId) { return this._hass?.states?.[entityId] || null; }

  _dateFormatters() {
    const locale = this._hass?.locale;
    const language = locale?.language || this._hass?.language || undefined;
    const timeFormat = locale?.time_format;
    const timeZone = locale?.time_zone === "server" ? this._hass?.config?.time_zone : undefined;
    const key = JSON.stringify([language, timeFormat, timeZone]);
    if (this._cachedDateFormatters?.key !== key) {
      const options = { hour: "2-digit", minute: "2-digit", timeZone };
      if (timeFormat === "12") options.hourCycle = "h12";
      if (timeFormat === "24") options.hourCycle = "h23";
      this._cachedDateFormatters = {
        key,
        time: new Intl.DateTimeFormat(timeFormat === "system" ? undefined : language, options),
        language: timeFormat === "system" ? undefined : language,
        timeOptions: options,
        day: new Intl.DateTimeFormat(language, { weekday: "short", timeZone }),
      };
    }
    return this._cachedDateFormatters;
  }

  _formatNumber(value, unit) { return `${value.toFixed(1)} ${unit}`; }

  _forecastRows() {
    const state = this._state(this._forecastId);
    return Array.isArray(state?.attributes?.forecast) ? state.attributes.forecast
      .filter(point => point && typeof point === "object")
      .map(point => ({ time: new Date(point.datetime).getTime(), temperature: this._finiteNumber(point.temperature),
        target: this._finiteNumber(point.target_temperature), demand: this._finiteNumber(point.heating_demand_percent) }))
      .filter(point => Number.isFinite(point.time) && point.temperature !== null)
      .sort((a, b) => a.time - b.time) : [];
  }

  _timeLabel(value) {
    const date = new Date(value);
    const formats = this._dateFormatters();
    const time = formats.time.format(date), day = formats.day.format(date);
    // During the autumn clock change, two different instants share one clock
    // label. Include the zone only for that repeated hour.
    const repeated = [-3600000, 3600000].some(offset => {
      const other = new Date(date.getTime() + offset);
      return formats.day.format(other) === day && formats.time.format(other) === time;
    });
    if (!repeated) return time;
    formats.event ||= new Intl.DateTimeFormat(formats.language, {...formats.timeOptions, timeZoneName: "short"});
    return formats.event.format(date);
  }

  _renderForecast() {
    const state = this._state(this._forecastId);
    const key = this._dateFormatters().key;
    if (this._chart?.state !== state || this._chart.key !== key) {
      this._chart = { state, key, markup: this._buildForecast() };
    }
    return this._chart.markup;
  }

  _buildForecast() {
    const rows = this._forecastRows();
    if (rows.length < 2) return '<div class="empty">Forecast unavailable</div>';
    const unit = this._state(this._forecastId).attributes.temperature_unit || "°C";
    const width = 600, height = 220, left = 48, right = 12, top = 12, bottom = 34;
    const values = rows.flatMap((p) => p.target === null ? [p.temperature] : [p.temperature, p.target]);
    const tMin = rows[0].time, tMax = rows.at(-1).time;
    let vMin = Math.min(...values), vMax = Math.max(...values);
    const pad = Math.max((vMax - vMin) * 0.15, 0.5);
    vMin -= pad; vMax += pad;
    const x = (time) => left + (time - tMin) / (tMax - tMin || 1) * (width - left - right);
    const y = (value) => top + (vMax - value) / (vMax - vMin) * (height - top - bottom);
    const pathFor = (key, step = false) => {
      const chunks = [];
      let prior = null;
      for (const point of rows) {
        const value = point[key];
        if (value === null) { prior = null; continue; }
        const px = x(point.time).toFixed(1), py = y(value).toFixed(1);
        if (!prior) chunks.push(`M${px},${py}`);
        else if (step) chunks.push(`L${px},${y(prior[key]).toFixed(1)} L${px},${py}`);
        else chunks.push(`L${px},${py}`);
        prior = point;
      }
      return chunks.join(" ");
    };
    const ticks = [0, 1, 2].map((i) => {
      const value = vMin + (vMax - vMin) * i / 2, yy = y(value);
      return `<g><line x1="${left}" y1="${yy}" x2="${width - right}" y2="${yy}" class="grid"/><text x="${left - 7}" y="${yy + 4}" text-anchor="end">${value.toFixed(1)} ${this._escape(unit)}</text></g>`;
    }).join("");
    const bands = rows.slice(0, -1).map((point, index) => {
      const next = rows[index + 1];
      // Demand describes the interval beginning at this point; do not bridge gaps.
      if (point.target === null || point.demand === null || point.demand <= 5 || point.demand > 100
          || next.time <= point.time || next.time - point.time > 10 * 60 * 1000) return "";
      return `<rect class="band" x="${x(point.time)}" y="${top}" width="${x(next.time) - x(point.time)}" height="${height - top - bottom}"/>`;
    }).join("");
    const dayOf = (time) => this._dateFormatters().day.format(new Date(time));
    const label = (time) => `${dayOf(time)} ${this._timeLabel(time)}`;
    const timeTicks = [0, 1, 2, 3, 4].map((i) => {
      const quarter = (tMax - tMin) / 4, time = tMin + quarter * i;
      const showDay = i % 4 === 0 || dayOf(time) !== dayOf(time - quarter);
      const anchor = i === 4 ? "end" : i ? "middle" : "start";
      return `<g><line x1="${x(time)}" y1="${top}" x2="${x(time)}" y2="${height - bottom}" class="grid vertical"/><text x="${x(time)}" y="${height - 17}" text-anchor="${anchor}">${this._escape(showDay ? label(time) : this._timeLabel(time))}</text></g>`;
    }).join("");
    return `<svg viewBox="0 0 ${width} ${height}" role="img" aria-labelledby="title desc">
        <title id="title">Indoor temperature forecast for the next 24 hours</title>
        <desc id="desc">Predicted indoor temperature and target temperature, in ${this._escape(unit)}, from ${this._escape(label(tMin))} to ${this._escape(label(tMax))} local time.</desc>
        <g>${bands}</g><g>${ticks}</g><g>${timeTicks}</g>
        <path d="${pathFor("temperature")}" class="line indoor"/><path d="${pathFor("target", true)}" class="line target"/>
      </svg><div class="legend"><span><i class="indoor"></i>Forecast</span><span><i class="target"></i>Target</span><span><i class="heating"></i>Heating expected</span></div>`;
  }

  _finiteNumber(value) {
    if (value === null || value === undefined || value === "" || typeof value === "boolean") return null;
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
  }

  _escape(value) {
    return String(value).replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  _syncChartChildren(current, incoming) {
    // Keep the SVG and its layers/paths mounted. Only changed attributes, text
    // and added/removed children are patched when new forecast data arrives.
    for (let index = 0; index < incoming.childNodes.length; index++) {
      const next = incoming.childNodes[index];
      const prior = current.childNodes[index];
      if (!prior) {
        current.appendChild(next.cloneNode(true));
      } else if (prior.nodeType !== next.nodeType || prior.nodeName !== next.nodeName
                 || prior.namespaceURI !== next.namespaceURI) {
        current.replaceChild(next.cloneNode(true), prior);
      } else if (next.nodeType === 3 || next.nodeType === 8) {
        if (prior.nodeValue !== next.nodeValue) prior.nodeValue = next.nodeValue;
      } else {
        for (const attribute of [...prior.attributes]) {
          if (!next.hasAttribute(attribute.name)) prior.removeAttribute(attribute.name);
        }
        for (const attribute of next.attributes) {
          if (prior.getAttribute(attribute.name) !== attribute.value) {
            prior.setAttribute(attribute.name, attribute.value);
          }
        }
        this._syncChartChildren(prior, next);
      }
    }
    while (current.childNodes.length > incoming.childNodes.length) {
      current.removeChild(current.lastChild);
    }
  }

  _render() {
    const status = this._state(this._config.entity);
    const attributes = this._state(this._forecastId)?.attributes || {};
    const available = status && !["unknown", "unavailable"].includes(status.state);
    const reading = (name) => {
      const value = available ? this._finiteNumber(status.attributes?.[name]) : null;
      return value === null ? "—" : this._formatNumber(value, attributes.temperature_unit || "°C");
    };
    const now = reading("current_temperature"), target = reading("effective_target_temperature");
    const chart = this._renderForecast();
    const caption = attributes.confidence === "learning" ? "Early estimate" : "Estimated heating times";
    if (this.shadowRoot.querySelector("ha-card")) {
      for (const [selector, value] of [[".now", now], [".aim", target], [".caption", caption]]) {
        const element = this.shadowRoot.querySelector(selector);
        if (element.textContent !== value) element.textContent = value;
      }
      if (chart !== this._drawn) {
        const template = document.createElement("template");
        template.innerHTML = chart;
        this._syncChartChildren(this.shadowRoot.querySelector(".forecast"), template.content);
        this._drawn = chart;
      }
      return;
    }
    this.shadowRoot.innerHTML = `<style>
      :host { display: block; }
      ha-card { display: block; padding: 18px 20px 14px; overflow: hidden; }
      .header { display: flex; justify-content: space-between; gap: 16px; align-items: baseline; margin-bottom: 12px; }
      .now { font-size: clamp(32px, 4vw, 46px); font-weight: 700; line-height: 1.1; white-space: nowrap; }
      .to { font-size: 20px; white-space: nowrap; }
      .label { font-size: 14px; color: var(--secondary-text-color); margin-right: 8px; }
      svg { display: block; width: 100%; height: clamp(180px, 25vw, 260px); overflow: visible; color: var(--secondary-text-color, #667085); font-family: inherit; font-size: 12px; }
      text { fill: currentColor; }
      .grid { stroke: var(--divider-color, rgba(127, 127, 127, 0.25)); stroke-width: 1; }
      .vertical { stroke-dasharray: 2 4; opacity: 0.65; }
      .line { fill: none; stroke-linecap: round; stroke-linejoin: round; }
      .line.indoor { stroke: var(--primary-color, #03a9f4); stroke-width: 4; }
      .line.target { stroke: var(--secondary-text-color, #667085); stroke-width: 2; stroke-dasharray: 6 5; }
      .band { fill: #ed962a; opacity: .19; }
      .legend { display: flex; flex-wrap: wrap; gap: 10px 18px; color: var(--secondary-text-color, #667085); font-size: 13px; }
      .legend span { display: inline-flex; align-items: center; gap: 5px; }
      .legend i { display: inline-block; width: 15px; border-top: 3px solid var(--primary-color, #03a9f4); }
      .legend .target { border-color: var(--secondary-text-color, #667085); border-top-style: dashed; }
      .legend .heating { width: 14px; height: 10px; border: 0; background: #ed962a; opacity: .5; border-radius: 2px; }
      .footer { display: flex; justify-content: space-between; gap: 10px; font-size: 12px; color: var(--secondary-text-color); margin-top: 10px; }
      .empty { min-height: 180px; display: grid; place-items: center; color: var(--secondary-text-color); }
      @media(max-width: 400px) { ha-card { padding: 14px 10px; } .to { font-size: 17px; } }
    </style><ha-card aria-label="House temperature forecast">
      <div class="header"><div><span class="label">Now</span><strong class="now">${this._escape(now)}</strong></div>
      <div class="to"><span class="label">Target</span><span class="aim">${this._escape(target)}</span></div></div>
      <div class="forecast">${chart}</div>
      <div class="footer"><span>Next 24 hours</span><span class="caption">${caption}</span></div>
    </ha-card>`;
    this._drawn = chart;
  }
}

if (!customElements.get(NAME)) customElements.define(NAME, CentralHeatingForecastCard);

window.customCards = window.customCards || [];
window.customCards.push({
  type: NAME,
  name: "House Temperature Forecast",
  description: "A compact 24-hour temperature chart with expected heating periods.",
});
