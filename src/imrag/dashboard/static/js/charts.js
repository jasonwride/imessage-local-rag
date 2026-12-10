// Hand-drawn SVG charts. No chart library: each chart is a function that measures its
// container, works out scales (plain arithmetic), and adds <rect>/<path>/<text> elements.
// Every chart redraws itself when its container changes width.
//
// Colors come from CSS classes (.sent, .received, .t1-.t8) so the theme switch recolors them.

import { DAYS, DAYS_LONG, dayLabel, fmt, h, hourLabel, monthLabel, s } from "./dom.js";

// ---------- tooltip (one shared element, positioned next to the pointer) ----------

const tip = () => document.getElementById("tooltip");

export function showTip(event, title, ...lines) {
  const el = tip();
  el.replaceChildren(h("strong", {}, title), ...lines.map((line) => h("div", {}, line)));
  el.hidden = false;
  const pad = 14;
  const box = el.getBoundingClientRect();
  let x = event.clientX + pad;
  let y = event.clientY + pad;
  if (x + box.width > window.innerWidth - 8) x = event.clientX - box.width - pad;
  if (y + box.height > window.innerHeight - 8) y = event.clientY - box.height - pad;
  el.style.left = `${Math.max(8, x)}px`;
  el.style.top = `${Math.max(8, y)}px`;
}
export function hideTip() { tip().hidden = true; }

/** Hover and keyboard focus both show the tooltip, so charts work without a mouse. */
function hover(el, title, ...lines) {
  el.addEventListener("pointermove", (e) => showTip(e, title, ...lines));
  el.addEventListener("pointerleave", hideTip);
  el.addEventListener("focus", () => {
    const r = el.getBoundingClientRect();
    showTip({ clientX: r.right, clientY: r.top }, title, ...lines);
  });
  el.addEventListener("blur", hideTip);
  el.setAttribute("aria-label", [title, ...lines].join(", "));
}

/** Draw `draw(width)` into `container` now and again whenever its width changes. */
function responsive(container, draw) {
  let lastWidth = 0;
  const render = () => {
    const width = Math.floor(container.clientWidth);
    if (width === lastWidth || width === 0) return;
    lastWidth = width;
    container.replaceChildren(draw(width));
  };
  new ResizeObserver(render).observe(container);
  render();
  return container;
}

/** A nice round maximum and tick step for an axis that goes up to `max`. */
function niceScale(max, ticks = 4) {
  if (max <= 0) return { top: 1, step: 1 };
  const raw = max / ticks;
  const magnitude = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * magnitude).find((m) => m >= raw);
  return { top: Math.ceil(max / step) * step, step };
}

const shortNum = (n) => (n >= 1000 ? `${+(n / 1000).toFixed(1)}k` : `${Math.round(n)}`);

// ---------- 1. Sent above, received below: a "conversation wave" over time ----------

/**
 * points: [{period, sent, received}] in order. period is "YYYY-MM" or "YYYY-MM-DD".
 * onPick(point) is called when a bar is clicked (optional).
 */
export function waveChart(container, points, { onPick, height = 240 } = {}) {
  points = fillMonths(points);
  return responsive(container, (width) => {
    const left = 40, right = 8, top = 8, bottom = 22;
    const plotW = width - left - right, plotH = height - top - bottom;
    const mid = top + plotH / 2;
    const max = Math.max(1, ...points.map((p) => Math.max(p.sent, p.received)));
    const { top: axisMax, step } = niceScale(max, 2);
    const y = (v) => (v / axisMax) * (plotH / 2);
    const slot = plotW / Math.max(1, points.length);
    const barW = Math.max(1, slot - (slot > 6 ? 2 : 0.5));
    const svg = s("svg", { class: "chart", width, height, role: "img",
      "aria-label": "Messages over time: sent above the line, received below" });

    for (let v = step; v <= axisMax; v += step) {
      for (const sign of [-1, 1]) {
        svg.append(s("line", { class: "grid-line", x1: left, x2: width - right, y1: mid + sign * y(v), y2: mid + sign * y(v) }));
        svg.append(s("text", { x: left - 6, y: mid + sign * y(v) + 4, "text-anchor": "end" }, shortNum(v)));
      }
    }

    let lastYear = "";
    points.forEach((p, i) => {
      const x = left + i * slot;
      const year = p.period.slice(0, 4);
      if (year !== lastYear) {
        if (lastYear) svg.append(s("line", { class: "grid-line", x1: x, x2: x, y1: top, y2: height - bottom }));
        svg.append(s("text", { x: x + 2, y: height - 6 }, year));
        lastYear = year;
      }
      const delay = `${Math.min(i * 8, 500)}ms`;
      if (p.sent) svg.append(s("rect", { class: "bar sent grow", x, width: barW, y: mid - y(p.sent) - 1, height: y(p.sent), rx: Math.min(4, barW / 2), style: { animationDelay: delay } }));
      if (p.received) svg.append(s("rect", { class: "bar received grow down", x, width: barW, y: mid + 1, height: y(p.received), rx: Math.min(4, barW / 2), style: { animationDelay: delay } }));
      const band = s("rect", { class: "hover-band", x, width: slot, y: top, height: plotH });
      const hit = s("rect", { class: "hit", x, width: slot, y: top, height: plotH, tabindex: i % 6 === 0 ? 0 : -1 });
      const label = p.period.length === 7 ? monthLabel(p.period, "long") : dayLabel(p.period);
      hover(hit, label, `${fmt(p.sent)} sent`, `${fmt(p.received)} received`);
      hit.addEventListener("pointerenter", () => band.classList.add("on"));
      hit.addEventListener("pointerleave", () => band.classList.remove("on"));
      if (onPick) hit.addEventListener("click", () => onPick(p));
      svg.append(band, hit);
    });
    svg.append(s("line", { class: "axis-line", x1: left, x2: width - right, y1: mid, y2: mid }));
    return svg;
  });
}

/** The API leaves out months with no messages; put them back as zeros so time stays evenly spaced. */
function fillMonths(points) {
  if (!points.length || points[0].period.length !== 7) return points;
  const byPeriod = new Map(points.map((p) => [p.period, p]));
  const out = [];
  let [y, m] = points[0].period.split("-").map(Number);
  const last = points.at(-1).period;
  for (;;) {
    const period = `${y}-${String(m).padStart(2, "0")}`;
    out.push(byPeriod.get(period) || { period, sent: 0, received: 0 });
    if (period >= last) return out;
    m += 1;
    if (m > 12) { m = 1; y += 1; }
  }
}

// ---------- 2. Calendar heatmap: one square per day, one row per weekday ----------

/** byDay: Map("YYYY-MM-DD" -> {sent, received}); year: number. */
export function calendarChart(container, byDay, year) {
  return responsive(container, (width) => {
    const left = 30, top = 18;
    const first = new Date(Date.UTC(year, 0, 1));
    const offset = (first.getUTCDay() + 6) % 7; // Monday = 0
    const days = (Date.UTC(year + 1, 0, 1) - first.getTime()) / 86400000;
    const weeks = Math.ceil((days + offset) / 7);
    const cell = Math.max(9, Math.min(18, Math.floor((width - left) / weeks) - 2));
    const gap = 2;
    const svgW = left + weeks * (cell + gap);
    const svg = s("svg", { class: "chart", width: svgW, height: top + 7 * (cell + gap), role: "img",
      "aria-label": `Messages per day in ${year}` });

    const counts = [];
    for (const [day, v] of byDay) if (day.startsWith(`${year}-`)) counts.push(v.sent + v.received);
    const max = Math.max(1, ...counts);

    [0, 2, 4].forEach((d) => svg.append(s("text", { x: 0, y: top + d * (cell + gap) + cell - 1 }, DAYS[d])));
    let lastMonth = -1;
    for (let i = 0; i < days; i++) {
      const date = new Date(first.getTime() + i * 86400000);
      const key = date.toISOString().slice(0, 10);
      const slotIndex = i + offset;
      const x = left + Math.floor(slotIndex / 7) * (cell + gap);
      const yPos = top + (slotIndex % 7) * (cell + gap);
      if (date.getUTCMonth() !== lastMonth) {
        lastMonth = date.getUTCMonth();
        svg.append(s("text", { x, y: 11 }, date.toLocaleString("en-US", { month: "short", timeZone: "UTC" })));
      }
      const v = byDay.get(key);
      const total = v ? v.sent + v.received : 0;
      const rect = s("rect", { class: "cell", x, y: yPos, width: cell, height: cell, rx: 3 });
      // sqrt keeps a few huge days from washing everything else out
      const share = total ? 18 + 82 * Math.sqrt(total / max) : 0;
      rect.style.fill = total ? `color-mix(in oklab, var(--heat) ${share}%, var(--surface-2))` : "var(--surface-2)";
      hover(rect, dayLabel(key), total ? `${fmt(total)} messages` : "No messages",
        ...(total ? [`${fmt(v.sent)} sent · ${fmt(v.received)} received`] : []));
      svg.append(rect);
    }
    return svg;
  });
}

// ---------- 3. Weekday x hour grid ----------

/** cells: [{dow, hour, sent, received}] (missing cells are zero). */
export function hoursChart(container, cells) {
  const grid = new Map(cells.map((c) => [`${c.dow}-${c.hour}`, c]));
  const max = Math.max(1, ...cells.map((c) => c.sent + c.received));
  return responsive(container, (width) => {
    const left = 36, top = 18, gap = 3;
    const cell = Math.max(10, Math.min(30, Math.floor((width - left) / 24) - gap));
    const svg = s("svg", { class: "chart", width: left + 24 * (cell + gap), height: top + 7 * (cell + gap),
      role: "img", "aria-label": "Messages by weekday and hour" });
    for (let hr = 0; hr < 24; hr += 3) {
      svg.append(s("text", { x: left + hr * (cell + gap), y: 11 }, hr === 0 ? "12a" : hr === 12 ? "12p" : hr < 12 ? `${hr}a` : `${hr - 12}p`));
    }
    for (let d = 0; d < 7; d++) {
      svg.append(s("text", { x: 0, y: top + d * (cell + gap) + cell * 0.7 }, DAYS[d]));
      for (let hr = 0; hr < 24; hr++) {
        const c = grid.get(`${d}-${hr}`) || { sent: 0, received: 0 };
        const total = c.sent + c.received;
        const rect = s("rect", { class: "cell", x: left + hr * (cell + gap), y: top + d * (cell + gap), width: cell, height: cell, rx: 4 });
        rect.style.fill = total ? `color-mix(in oklab, var(--heat) ${15 + 85 * (total / max)}%, var(--surface-2))` : "var(--surface-2)";
        hover(rect, `${DAYS_LONG[d]}s at ${hourLabel(hr)}`, `${fmt(total)} messages`, `${fmt(c.sent)} sent · ${fmt(c.received)} received`);
        svg.append(rect);
      }
    }
    return svg;
  });
}

// ---------- 4. Two lines on a log scale: reply times by month ----------

/** rows: [{period, mine, theirs}] with seconds or null. label(period) names a point in its tooltip. */
export function replyChart(container, rows, { height = 220, label = (period) => monthLabel(period, "long") } = {}) {
  return responsive(container, (width) => {
    const left = 46, right = 10, top = 10, bottom = 22;
    const plotW = width - left - right, plotH = height - top - bottom;
    const values = rows.flatMap((r) => [r.mine, r.theirs]).filter((v) => v);
    const lo = Math.max(1, Math.min(...values, 30)), hi = Math.max(...values, 600);
    const ticks = [10, 60, 300, 1800, 3600 * 3, 86400].filter((t) => t >= lo / 2 && t <= hi * 2);
    const yMin = Math.log(Math.min(lo, ticks[0] || lo)), yMax = Math.log(Math.max(hi, ticks.at(-1) || hi));
    const y = (v) => top + plotH - ((Math.log(v) - yMin) / (yMax - yMin || 1)) * plotH;
    const x = (i) => left + (rows.length < 2 ? plotW / 2 : (i / (rows.length - 1)) * plotW);
    const svg = s("svg", { class: "chart", width, height, role: "img", "aria-label": "Median reply time by month, log scale" });
    const tickLabel = { 10: "10s", 60: "1m", 300: "5m", 1800: "30m", 10800: "3h", 86400: "1d" };
    for (const t of ticks) {
      svg.append(s("line", { class: "grid-line", x1: left, x2: width - right, y1: y(t), y2: y(t) }));
      svg.append(s("text", { x: left - 6, y: y(t) + 4, "text-anchor": "end" }, tickLabel[t]));
    }
    let lastYear = "";
    rows.forEach((r, i) => {
      const year = r.period.slice(0, 4);
      if (year !== lastYear) { svg.append(s("text", { x: x(i), y: height - 6 }, year)); lastYear = year; }
    });
    for (const [key, cls] of [["theirs", "received"], ["mine", "sent"]]) {
      let d = "";
      rows.forEach((r, i) => { if (r[key]) d += `${d && rows[i - 1]?.[key] ? "L" : "M"}${x(i).toFixed(1)},${y(r[key]).toFixed(1)}`; });
      svg.append(s("path", { class: `line-${cls}`, d }));
      rows.forEach((r, i) => {
        if (!r[key]) return;
        const dot = s("circle", { class: `dot-${cls}`, cx: x(i), cy: y(r[key]), r: 4, tabindex: -1 });
        hover(dot, label(r.period), `You: ${fmtSeconds(r.mine)}`, `Them: ${fmtSeconds(r.theirs)}`);
        svg.append(dot);
      });
    }
    return svg;
  });
}
const fmtSeconds = (v) => (v ? (v < 60 ? `${v}s` : v < 3600 ? `${Math.round(v / 60)} min` : `${(v / 3600).toFixed(1)} h`) : "–");

// ---------- 5. Stacked bars: topics per period ----------

/**
 * periods: ["2023", ...]; series: [{key, cls, label, values: [number per period]}].
 * focus: a series key to highlight (others fade), or null.
 */
export function stackedChart(container, periods, series, { height = 260, focus = null, onPick } = {}) {
  return responsive(container, (width) => {
    const left = 40, right = 8, top = 8, bottom = 22;
    const plotW = width - left - right, plotH = height - top - bottom;
    const totals = periods.map((_, i) => series.reduce((sum, ser) => sum + ser.values[i], 0));
    const { top: axisMax, step } = niceScale(Math.max(1, ...totals), 4);
    const y = (v) => (v / axisMax) * plotH;
    const slot = plotW / Math.max(1, periods.length);
    const barW = Math.max(2, Math.min(56, slot * 0.72));
    const svg = s("svg", { class: "chart", width, height, role: "img", "aria-label": "Topics over time, stacked" });
    for (let v = 0; v <= axisMax; v += step) {
      svg.append(s("line", { class: "grid-line", x1: left, x2: width - right, y1: top + plotH - y(v), y2: top + plotH - y(v) }));
      svg.append(s("text", { x: left - 6, y: top + plotH - y(v) + 4, "text-anchor": "end" }, shortNum(v)));
    }
    const labelEvery = Math.ceil(periods.length / Math.max(1, Math.floor(plotW / 54)));
    periods.forEach((period, i) => {
      const x = left + i * slot + (slot - barW) / 2;
      let base = top + plotH;
      series.forEach((ser) => {
        const v = ser.values[i];
        if (!v) return;
        const hgt = Math.max(0, y(v) - 2); // 2px gap between stacked segments
        const rect = s("rect", { class: `bar ${ser.cls}${focus && focus !== ser.key ? " dim" : ""}`, x, width: barW, y: base - hgt, height: hgt, rx: 3, tabindex: -1 });
        hover(rect, `${ser.label} · ${period}`, `${fmt(v)} messages (${Math.round((100 * v) / totals[i])}% of that period)`);
        if (onPick) { rect.style.cursor = "pointer"; rect.addEventListener("click", () => onPick(ser.key)); }
        svg.append(rect);
        base -= y(v);
      });
      if (i % labelEvery === 0) svg.append(s("text", { x: x + barW / 2, y: height - 6, "text-anchor": "middle" }, period));
    });
    return svg;
  });
}

// ---------- 6. HTML pieces: leaderboard rows and the sent/received balance ----------

/** rows: [{label, href, sent, received, value}]; the bar shows sent + received split. */
export function leaderboard(rows) {
  const max = Math.max(1, ...rows.map((r) => r.sent + r.received));
  return h("div", { class: "board" }, rows.map((r, i) =>
    h("a", { class: "board-row", href: r.href },
      h("span", { class: "board-rank" }, i + 1),
      h("span", { class: "board-name" }, r.label),
      h("span", { class: "board-bar", "aria-hidden": "true" },
        h("span", { class: "bg-sent", style: { width: `${(100 * r.sent) / max}%`, animationDelay: `${i * 50}ms` } }),
        h("span", { class: "bg-received", style: { width: `${(100 * r.received) / max}%`, animationDelay: `${i * 50}ms` } })),
      h("span", { class: "board-val" }, r.value))));
}

export function balanceBar(sent, received) {
  const total = Math.max(1, sent + received);
  return h("div", { class: "balance", role: "img", "aria-label": `${Math.round((100 * sent) / total)}% sent by you` },
    h("span", { class: "bg-sent", style: { width: `${(100 * sent) / total}%` } }),
    h("span", { class: "bg-received", style: { width: `${(100 * received) / total}%` } }));
}

export function sentReceivedLegend(theirLabel = "Received", myLabel = "You sent") {
  return h("div", { class: "legend" },
    h("span", { class: "legend-item" }, h("span", { class: "swatch bg-sent" }), myLabel),
    h("span", { class: "legend-item" }, h("span", { class: "swatch bg-received" }), theirLabel));
}

/** A collapsible table under a chart, so every number is readable without the colors. */
export function tableView(headers, rows, label = "Show as a table") {
  return h("details", { class: "table-view" },
    h("summary", {}, label),
    h("div", { class: "chart-scroll" },
      h("table", { class: "data" },
        h("thead", {}, h("tr", {}, headers.map((x, i) => h("th", { class: i ? "num" : "" }, x)))),
        h("tbody", {}, rows.map((r) => h("tr", {}, r.map((cell, i) => h("td", { class: i ? "num" : "" }, cell))))))));
}

// ---------- 7. Ridgelines: one softly overlapping area per conversation ----------

/** Every "YYYY-MM" from `first` to `last`, inclusive. */
export function monthRange(first, last) {
  const out = [];
  let [y, m] = first.split("-").map(Number);
  for (;;) {
    const period = `${y}-${String(m).padStart(2, "0")}`;
    out.push(period);
    if (period >= last) return out;
    m += 1;
    if (m > 12) { m = 1; y += 1; }
  }
}

/** The color a conversation gets everywhere (the same hue as its avatar). */
export const convHue = (convId) => (convId * 47) % 360;

/**
 * rows: [{conv_id, title, months: [{period, messages}], peaks: [{period, messages}]}].
 * shared: one y scale for every row (true) or each row scaled to its own busiest month.
 * onPick(row) when a name, ridge or peak is clicked. The conversation in container.dataset.selected
 * is drawn bold; change it later with markRidge() (no redraw, so nothing re-animates).
 */
export function ridgelineChart(container, rows, { shared = false, onPick } = {}) {
  const periods = monthRange(
    rows.map((r) => r.months[0]?.period).filter(Boolean).sort()[0],
    rows.map((r) => r.months.at(-1)?.period).filter(Boolean).sort().at(-1));
  const index = new Map(periods.map((p, i) => [p, i]));
  const globalMax = Math.max(1, ...rows.flatMap((r) => r.months.map((m) => m.messages)));
  const rowH = 38, rise = 1.7 * rowH; // a ridge may climb into the row above, like a mountain range

  return responsive(container, (width) => {
    const left = Math.min(170, Math.max(90, width * 0.22)), right = 12, top = rise - rowH + 6, bottom = 22;
    const plotW = width - left - right;
    const height = top + rows.length * rowH + bottom;
    const x = (i) => left + (periods.length < 2 ? plotW / 2 : (i / (periods.length - 1)) * plotW);
    const svg = s("svg", { class: "chart ridges", width, height, role: "img",
      "aria-label": "Messages per month for each conversation, one ridge each" });

    let lastYear = "";
    periods.forEach((p, i) => {
      const year = p.slice(0, 4);
      if (year === lastYear) return;
      lastYear = year;
      svg.append(s("line", { class: "grid-line", x1: x(i), x2: x(i), y1: 0, y2: height - bottom }));
      svg.append(s("text", { x: x(i) + 3, y: height - 6 }, year));
    });

    rows.forEach((row, r) => {
      const base = top + (r + 1) * rowH;
      const max = shared ? globalMax : Math.max(1, ...row.months.map((m) => m.messages));
      const values = new Array(periods.length).fill(0);
      for (const m of row.months) values[index.get(m.period)] = m.messages;
      const y = (v) => base - (v / max) * rise;
      let d = `M${x(0).toFixed(1)},${base}`;
      values.forEach((v, i) => { d += `L${x(i).toFixed(1)},${y(v).toFixed(1)}`; });
      d += `L${x(periods.length - 1).toFixed(1)},${base}Z`;
      const hue = convHue(row.conv_id);
      const on = String(row.conv_id) === container.dataset.selected;
      const g = s("g", { class: `ridge${on ? " on" : ""}`, dataset: { conv: row.conv_id },
        style: { animationDelay: `${Math.min(r * 40, 600)}ms` } });
      g.append(s("path", { d, style: { fill: `hsl(${hue} 70% 55%)`, stroke: `hsl(${hue} 75% 62%)` } }));

      // Hovering anywhere on the ridge's row says which month and how many.
      const hit = s("rect", { class: "hit", x: left, y: base - rowH, width: plotW, height: rowH });
      hit.addEventListener("pointermove", (e) => {
        const box = svg.getBoundingClientRect();
        const i = Math.round(((e.clientX - box.left - left) / plotW) * (periods.length - 1));
        const p = periods[Math.max(0, Math.min(periods.length - 1, i))];
        showTip(e, row.title, `${monthLabel(p, "long")}: ${fmt(values[index.get(p)])} messages`);
      });
      hit.addEventListener("pointerleave", hideTip);
      if (onPick) hit.addEventListener("click", () => onPick(row));
      g.append(hit);

      row.peaks.forEach((peak, k) => {
        const i = index.get(peak.period);
        const dot = s("circle", { class: "peak", cx: x(i), cy: y(values[i]), r: k === 0 ? 5 : 3.5, tabindex: -1,
          style: { fill: `hsl(${hue} 80% 65%)` } });
        hover(dot, `${row.title} · ${monthLabel(peak.period, "long")}`, `${fmt(peak.messages)} messages`,
          peak.summary ? "Click to read what it was about" : "Not summarized yet");
        if (onPick) dot.addEventListener("click", () => onPick(row, peak));
        g.append(dot);
      });

      const label = s("text", { class: "ridge-label", x: left - 10, y: base - 4, "text-anchor": "end", tabindex: 0 },
        row.title.length > 22 ? `${row.title.slice(0, 21)}…` : row.title);
      if (onPick) {
        label.addEventListener("click", () => onPick(row));
        label.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onPick(row); } });
      }
      g.append(label);
      svg.append(g);
    });
    return svg;
  });
}

/** Make conversation `convId` the bold ridge without redrawing the chart. */
export function markRidge(container, convId) {
  container.dataset.selected = String(convId);
  for (const g of container.querySelectorAll(".ridge")) g.classList.toggle("on", g.dataset.conv === String(convId));
}

// ---------- 8. Bump chart: everyone's rank, year by year ----------

/**
 * years: [{year, top: [{conv_id, title, rank, messages}]}], in order. A line joins a person's
 * places in consecutive years when they stay in the top. Hovering a person lights up all of
 * their places; onPick(person) when one is clicked.
 */
export function bumpChart(container, years, { onPick } = {}) {
  const ranks = Math.max(1, ...years.map((y) => y.top.length));
  return responsive(container, (width) => {
    const left = 30, right = 70, top = 26, rowH = 50, bottom = 8;
    const height = top + (ranks - 1) * rowH + bottom + 20;
    const plotW = width - left - right;
    const x = (i) => left + (years.length < 2 ? plotW / 2 : (i / (years.length - 1)) * plotW);
    const y = (rank) => top + (rank - 1) * rowH;
    const svg = s("svg", { class: "chart bump", width, height, role: "img", "aria-label": "Your top people by year, ranked" });
    for (let r = 1; r <= ranks; r++) svg.append(s("text", { x: 0, y: y(r) + 4, class: "bump-rank" }, `#${r}`));
    years.forEach((yr, i) => svg.append(s("text", { x: x(i), y: 12, "text-anchor": "middle", class: "bump-year" }, yr.year)));

    const lines = s("g"), nodes = s("g");
    years.forEach((yr, i) => {
      const next = years[i + 1];
      for (const p of yr.top) {
        const hue = convHue(p.conv_id);
        const later = next?.top.find((q) => q.conv_id === p.conv_id);
        if (later) {
          const x1 = x(i), x2 = x(i + 1), y1 = y(p.rank), y2 = y(later.rank), mid = (x1 + x2) / 2;
          lines.append(s("path", { class: "bump-line", dataset: { conv: p.conv_id },
            d: `M${x1},${y1} C${mid},${y1} ${mid},${y2} ${x2},${y2}`, style: { stroke: `hsl(${hue} 75% 60%)` } }));
        }
        const g = s("g", { class: "bump-node", dataset: { conv: p.conv_id }, tabindex: 0 });
        g.append(s("circle", { cx: x(i), cy: y(p.rank), r: 7, style: { fill: `hsl(${hue} 75% 58%)` } }));
        const name = p.title.startsWith("Group") ? p.title.slice(0, 12) + "…" : p.title.split(" ")[0];
        g.append(s("text", { x: x(i), y: y(p.rank) + 21, "text-anchor": "middle" }, name));
        hover(g, `${p.title} · ${yr.year}`, `#${p.rank} with ${fmt(p.messages)} messages`);
        const light = (on) => svg.querySelectorAll(`[data-conv="${p.conv_id}"]`).forEach((el) => el.classList.toggle("lit", on));
        g.addEventListener("pointerenter", () => { svg.classList.add("lighting"); light(true); });
        g.addEventListener("pointerleave", () => { svg.classList.remove("lighting"); light(false); });
        if (onPick) {
          g.addEventListener("click", () => onPick(p));
          g.addEventListener("keydown", (e) => { if (e.key === "Enter") onPick(p); });
        }
        nodes.append(g);
      }
    });
    svg.append(lines, nodes);
    return svg;
  });
}
