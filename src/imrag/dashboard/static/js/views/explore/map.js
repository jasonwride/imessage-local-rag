// The map: every window (stretch of conversation) as a dot, placed by meaning. Dots close
// together were about similar things. Positions come from `imrag dashboard build` (t-SNE of the
// search index's vectors); this file only draws them on a <canvas>, which stays fast with
// tens of thousands of dots where SVG would not.
//
// Two views:
//   #/explore/map            everyone. Most of what makes two windows alike is who they are with,
//                            so people form islands; each island is labelled with its name.
//   #/explore/map?conv=ID    one conversation, laid out from its own windows, split into
//                            regions labelled with the words typed most distinctively there.
//
// Pinch, ⌘-scroll or + and − to zoom, drag to move, double-click to reset. Click a dot to read it.

import * as api from "../../api.js";
import { convHue, hideTip, showTip } from "../../charts.js";
import { date, fmt, h, link } from "../../dom.js";
import { apiProblem, card, notice, segmented, spinner } from "../../ui.js";
import { windowCard } from "./day-parts.js";

const COLORED_PEOPLE = 12; // in "By person", the biggest few get their own color; everyone else is grey
const PEOPLE_LABELS = 40; // island names to try to place (the biggest first; overlapping ones are skipped)
const PAD = 14; // pixels around the dots
const HIT_RADIUS = 10; // how close (pixels) the pointer must be to pick a dot
const GREY = "rgb(140, 140, 165)";

export async function render(body, { params, isCurrent }) {
  const conv = params.get("conv");
  if (conv) await renderPerson(body, Number(conv), isCurrent);
  else await renderEveryone(body, isCurrent);
}

// ---------------------------------------------------------------------------------------
// The canvas, shared by both views
// ---------------------------------------------------------------------------------------

/**
 * A zoomable map of points. x and y are 0..1 with the same scale on both axes, so the view
 * keeps that shape: a circle of dots stays a circle whatever the box's size.
 *
 * opts: n, x, y, radius(i), style(i) -> [color, alpha] or null to hide, order (indexes, drawn
 * in that order, last on top), labels() -> [{x, y, text, sub, action}] in priority order,
 * hover(i, event), select(i).
 */
function mapCanvas(opts) {
  const canvas = h("canvas", { class: "map-canvas", role: "img", "aria-label": opts.ariaLabel });
  const box = h("div", { class: "map-box" }, canvas);
  const ctx = canvas.getContext("2d");
  let width = 0;
  let height = 0;
  let placed = []; // labels drawn last time, with their boxes, for clicking
  let selected = -1;

  // The view: the world point at the middle of the box, and how much of x fits across it.
  const view = { cx: 0.5, cy: 0.5, span: 1 };
  const inner = () => [width - 2 * PAD, height - 2 * PAD];
  const fitSpan = () => { const [w, hh] = inner(); return Math.max(1, w / hh); };
  const ySpan = () => { const [w, hh] = inner(); return (view.span * hh) / w; };
  const toScreen = (x, y) => {
    const [w, hh] = inner();
    return [PAD + ((x - (view.cx - view.span / 2)) / view.span) * w,
      PAD + hh - ((y - (view.cy - ySpan() / 2)) / ySpan()) * hh];
  };

  function draw() {
    ctx.clearRect(0, 0, width, height);
    const grow = Math.min(2.5, Math.sqrt(fitSpan() / view.span));
    for (const i of opts.order) {
      const style = opts.style(i);
      if (!style) continue;
      const [sx, sy] = toScreen(opts.x[i], opts.y[i]);
      if (sx < -5 || sx > width + 5 || sy < -5 || sy > height + 5) continue;
      ctx.globalAlpha = style[1];
      ctx.fillStyle = style[0];
      ctx.beginPath();
      ctx.arc(sx, sy, opts.radius(i) * grow, 0, 2 * Math.PI);
      ctx.fill();
    }
    ctx.globalAlpha = 1;
    if (selected >= 0) {
      const [sx, sy] = toScreen(opts.x[selected], opts.y[selected]);
      ctx.lineWidth = 3;
      ctx.strokeStyle = getComputedStyle(canvas).color;
      ctx.beginPath();
      ctx.arc(sx, sy, 9, 0, 2 * Math.PI);
      ctx.stroke();
    }
    drawLabels();
  }

  /** Labels in priority order; one that would overlap a label already drawn is skipped. */
  function drawLabels() {
    placed = [];
    const ink = getComputedStyle(canvas).color;
    const halo = getComputedStyle(box).backgroundColor;
    const font = getComputedStyle(canvas).fontFamily;
    for (const label of opts.labels()) {
      const [sx, sy] = toScreen(label.x, label.y);
      ctx.font = `600 13px ${font}`;
      const w1 = ctx.measureText(label.text).width;
      ctx.font = `11px ${font}`;
      const w2 = label.sub ? ctx.measureText(label.sub).width : 0;
      const w = Math.max(w1, w2) + 8;
      const hh = label.sub ? 32 : 18;
      const rect = { x0: sx - w / 2, y0: sy - hh / 2, x1: sx + w / 2, y1: sy + hh / 2 };
      if (rect.x0 < 2 || rect.x1 > width - 2 || rect.y0 < 2 || rect.y1 > height - 2) continue;
      if (placed.some((p) => rect.x0 < p.x1 && rect.x1 > p.x0 && rect.y0 < p.y1 && rect.y1 > p.y0)) continue;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.lineJoin = "round";
      ctx.lineWidth = 4;
      ctx.strokeStyle = halo;
      ctx.fillStyle = ink;
      const lines = label.sub ? [[label.text, sy - 7, "600 13px"], [label.sub, sy + 8, "11px"]] : [[label.text, sy, "600 13px"]];
      for (const [text, y, weight] of lines) {
        ctx.font = `${weight} ${font}`;
        ctx.globalAlpha = weight === "11px" ? 0.75 : 1;
        ctx.strokeText(text, sx, y);
        ctx.fillText(text, sx, y);
      }
      ctx.globalAlpha = 1;
      placed.push({ ...rect, action: label.action });
    }
  }

  function resize() {
    const ratio = window.devicePixelRatio || 1;
    const wasFit = view.span >= fitSpan() - 1e-9 || width === 0;
    width = box.clientWidth;
    height = Math.max(340, Math.min(680, Math.round(width * 0.72)));
    canvas.width = width * ratio;
    canvas.height = height * ratio;
    canvas.style.height = `${height}px`;
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    if (wasFit) view.span = fitSpan();
    draw();
  }

  const pointer = (event) => {
    const rect = canvas.getBoundingClientRect();
    return [event.clientX - rect.left, event.clientY - rect.top];
  };

  /** The visible dot nearest the pointer, within HIT_RADIUS pixels, or -1. */
  function nearest(event) {
    const [px, py] = pointer(event);
    let best = -1;
    let bestDistance = HIT_RADIUS * HIT_RADIUS;
    for (let i = 0; i < opts.n; i++) {
      if (!opts.style(i)) continue;
      const [sx, sy] = toScreen(opts.x[i], opts.y[i]);
      const d = (sx - px) ** 2 + (sy - py) ** 2;
      if (d < bestDistance) { bestDistance = d; best = i; }
    }
    return best;
  }

  const labelAt = (event) => {
    const [px, py] = pointer(event);
    return placed.find((p) => p.action && px >= p.x0 && px <= p.x1 && py >= p.y0 && py <= p.y1);
  };

  // ---- zooming and moving ----
  function zoomAt(factor, fx = 0.5, fy = 0.5) {
    // (fx, fy): the point that stays put, as a fraction of the box (0..1, y from the top).
    const ys = ySpan();
    const wx = view.cx - view.span / 2 + fx * view.span;
    const wy = view.cy + ys / 2 - fy * ys;
    view.span = Math.min(fitSpan(), Math.max(0.01, view.span * factor));
    const ys2 = ySpan();
    view.cx = wx - fx * view.span + view.span / 2;
    view.cy = wy + fy * ys2 - ys2 / 2;
    draw();
  }
  function reset() { Object.assign(view, { cx: 0.5, cy: 0.5, span: fitSpan() }); draw(); }
  /** Zoom so the box [x0, x1] x [y0, y1] (world units) fills the view, with a margin. */
  function showArea(x0, x1, y0, y1) {
    const [w, hh] = inner();
    const span = Math.max(x1 - x0, ((y1 - y0) * w) / hh) * 1.3;
    Object.assign(view, { cx: (x0 + x1) / 2, cy: (y0 + y1) / 2, span: Math.min(fitSpan(), Math.max(0.03, span)) });
    draw();
  }

  canvas.addEventListener("wheel", (e) => {
    // Only a pinch (which browsers send as ctrl + wheel) or ⌘/Ctrl-scroll zooms; a plain
    // scroll keeps scrolling the page, so the map never traps you.
    if (!e.ctrlKey && !e.metaKey) return;
    e.preventDefault();
    const [px, py] = pointer(e);
    zoomAt(e.deltaY > 0 ? 1.25 : 0.8, px / width, py / height);
  }, { passive: false });
  canvas.addEventListener("dblclick", reset);

  let drag = null;
  let frame = 0;
  canvas.addEventListener("pointerdown", (e) => {
    drag = { x: e.clientX, y: e.clientY, cx: view.cx, cy: view.cy, moved: false };
    canvas.setPointerCapture(e.pointerId);
  });
  canvas.addEventListener("pointermove", (e) => {
    if (drag) {
      const dx = e.clientX - drag.x;
      const dy = e.clientY - drag.y;
      if (Math.abs(dx) + Math.abs(dy) > 4) drag.moved = true;
      if (drag.moved) {
        const [w, hh] = inner();
        view.cx = drag.cx - (dx / w) * view.span;
        view.cy = drag.cy + (dy / hh) * ySpan();
        hideTip();
        draw();
        return;
      }
    }
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(() => {
      if (labelAt(e)) { canvas.style.cursor = "pointer"; hideTip(); return; }
      const i = nearest(e);
      canvas.style.cursor = i >= 0 ? "pointer" : "grab";
      if (i < 0) hideTip();
      else opts.hover(i, e);
    });
  });
  canvas.addEventListener("pointerleave", hideTip);
  canvas.addEventListener("pointerup", (e) => {
    const wasDrag = drag && drag.moved;
    drag = null;
    if (wasDrag) return;
    const label = labelAt(e);
    if (label) { label.action(); return; }
    const i = nearest(e);
    if (i >= 0) opts.select(i);
  });

  new ResizeObserver(() => { if (box.clientWidth !== width) resize(); }).observe(box);
  requestAnimationFrame(resize);

  const zoomButtons = [
    h("button", { type: "button", class: "btn btn-ghost", "aria-label": "Zoom in", on: { click: () => zoomAt(0.6) } }, "+"),
    h("button", { type: "button", class: "btn btn-ghost", "aria-label": "Zoom out", on: { click: () => zoomAt(1 / 0.6) } }, "−"),
    h("button", { type: "button", class: "btn btn-ghost", on: { click: reset } }, "Reset"),
  ];
  return {
    element: box, zoomButtons, draw, showArea,
    select(i) { selected = i; hideTip(); draw(); },
  };
}

/** A panel that shows the window behind a clicked dot. */
function windowPanel(info, isCurrent) {
  const panel = h("div", { class: "stack section", "aria-live": "polite" });
  let wanted = null;
  async function open(chunkId, ...chips) {
    wanted = chunkId;
    panel.replaceChildren(spinner("Opening that moment…"));
    try {
      const win = await api.get("explore/window", { chunk_id: chunkId });
      if (!isCurrent() || wanted !== chunkId) return;
      panel.replaceChildren(windowCard(win, info.my_name, [...chips,
        h("a", { class: "chip", href: link("/explore/similar", { chunk: win.chunk_id }) }, "🧲 Similar moments")]));
      panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (err) {
      panel.replaceChildren(apiProblem(err));
    }
  }
  return { element: panel, open };
}

const sizeOf = (messages) => Math.min(4, 1.1 + Math.sqrt(messages) * 0.3);
const yearsOf = (from, to) => {
  const a = new Date(from * 1000).getFullYear();
  const b = new Date(to * 1000).getFullYear();
  return a === b ? `${a}` : `${a}–${String(b).slice(-2)}`;
};

// ---------------------------------------------------------------------------------------
// Everyone
// ---------------------------------------------------------------------------------------

async function renderEveryone(body, isCurrent) {
  const [info, data] = await Promise.all([api.overview(), api.get("explore/map")]);
  if (!isCurrent()) return;
  const n = data.chunk_id.length;
  if (!n) {
    body.append(notice("🗺️", "No map yet", ["It needs the search index. In the macOS Terminal: ",
      h("code", {}, ".venv/bin/imrag refresh"), ", then reload this page."]));
    return;
  }

  const years = data.ts.map((ts) => new Date(ts * 1000).getFullYear());
  const firstYear = Math.min(...years);
  const lastYear = Math.max(...years);
  const yearColor = (year) => `hsl(${250 - (220 * (year - firstYear)) / Math.max(1, lastYear - firstYear)} 80% 60%)`;
  const top = data.conversations.slice(0, COLORED_PEOPLE);
  const topIds = new Set(top.map((c) => c.conv_id));
  const byId = new Map(data.conversations.map((c) => [c.conv_id, c]));
  const colors = {
    person: data.conv_id.map((id) => (topIds.has(id) ? `hsl(${convHue(id)} 75% 58%)` : GREY)),
    year: years.map(yearColor),
  };
  const state = { mode: "person", focus: null };
  const all = data.chunk_id.map((_, i) => i);
  const anchors = islandAnchors(data);

  const map = mapCanvas({
    n, x: data.x, y: data.y, ariaLabel: `${fmt(n)} conversation windows placed by meaning. Click a dot to read it.`,
    radius: (i) => sizeOf(data.messages[i]),
    order: all,
    style: (i) => {
      if (state.focus === null) return [colors[state.mode][i], colors[state.mode][i] === GREY ? 0.35 : 0.65];
      return data.conv_id[i] === state.focus ? [colors[state.mode][i] === GREY ? "hsl(210 70% 55%)" : colors[state.mode][i], 0.9] : [GREY, 0.08];
    },
    labels: () => data.conversations.slice(0, PEOPLE_LABELS)
      .filter((c) => state.focus === null || c.conv_id === state.focus)
      .map((c) => ({ ...anchors.get(c.conv_id), text: c.title,
        sub: c.has_map ? `${fmt(c.points)} windows · open map` : `${fmt(c.points)} windows`,
        action: c.has_map ? () => { location.hash = link("/explore/map", { conv: c.conv_id }); } : () => setFocus(c.conv_id) })),
    hover: (i, e) => {
      const c = byId.get(data.conv_id[i]);
      showTip(e, c ? c.title : "?", `${date(data.ts[i])} · ${fmt(data.messages[i])} messages`, "Click to read");
    },
    select: (i) => openDot(i),
  });
  function openDot(i) {
    map.select(i);
    const c = byId.get(data.conv_id[i]);
    panel.open(data.chunk_id[i], c && c.has_map
      ? h("a", { class: "chip", href: link("/explore/map", { conv: c.conv_id }) }, `🗺️ ${c.title}'s map`) : null);
  }
  const panel = windowPanel(info, isCurrent);

  // ---- controls and legend ----
  const legend = h("div", { class: "map-legend" });
  function drawLegend() {
    if (state.mode === "year") {
      const span = [];
      for (let y = firstYear; y <= lastYear; y++) span.push(y);
      legend.replaceChildren(h("div", { class: "chips" }, span.map((y) =>
        h("span", { class: "chip" }, h("span", { class: "map-swatch", style: { background: yearColor(y) } }), y))));
    } else {
      legend.replaceChildren(h("div", { class: "chips" },
        top.map((c) => h("button", { type: "button", class: state.focus === c.conv_id ? "chip on" : "chip",
          on: { click: () => setFocus(state.focus === c.conv_id ? null : c.conv_id) } },
        h("span", { class: "map-swatch", style: { background: `hsl(${convHue(c.conv_id)} 75% 58%)` } }), c.title)),
        h("span", { class: "chip" }, h("span", { class: "map-swatch", style: { background: GREY } }), "everyone else")));
    }
  }
  const openLink = h("a", { class: "btn btn-ghost", hidden: true }, "");
  const picker = h("select", { class: "select map-focus", "aria-label": "Find a person on the map",
    on: { change: (e) => setFocus(e.target.value ? Number(e.target.value) : null) } },
  h("option", { value: "" }, "Find someone…"),
  data.conversations.map((c) => h("option", { value: c.conv_id }, `${c.title} (${fmt(c.points)})`)));

  function setFocus(convId) {
    state.focus = convId;
    picker.value = convId === null ? "" : String(convId);
    const c = convId === null ? null : byId.get(convId);
    openLink.hidden = !(c && c.has_map);
    if (c && c.has_map) {
      openLink.href = link("/explore/map", { conv: c.conv_id });
      openLink.textContent = `🗺️ Open ${c.title}'s map`;
    }
    drawLegend();
    if (convId === null) { map.draw(); return; }
    // Zoom to where most of their dots are (the middle 80% each way, so a few strays don't count).
    const xs = [];
    const ys = [];
    for (let i = 0; i < n; i++) if (data.conv_id[i] === convId) { xs.push(data.x[i]); ys.push(data.y[i]); }
    const q = (values, p) => values.sort((a, b) => a - b)[Math.floor(p * (values.length - 1))];
    map.showArea(q(xs, 0.1), q(xs, 0.9), q(ys, 0.1), q(ys, 0.9));
  }

  const withMaps = data.conversations.filter((c) => c.has_map).length;
  body.append(
    card("Everyone, by meaning", `${fmt(n)} windows`,
      h("div", { class: "spread", style: { marginBottom: "10px" } },
        segmented([["person", "By person"], ["year", "By year"]], "person", (v) => { state.mode = v; drawLegend(); map.draw(); }, "Color dots"),
        h("div", { class: "row" }, picker, openLink, ...map.zoomButtons,
          h("button", { type: "button", class: "btn btn-ghost", on: { click: () => {
            const pool = state.focus === null ? all : all.filter((i) => data.conv_id[i] === state.focus);
            openDot(pool[Math.floor(Math.random() * pool.length)]);
          } } }, "🎲 Random dot"))),
      map.element,
      legend,
      h("p", { class: "muted small" },
        "Each dot is a stretch of conversation; dots close together were about similar things, and bigger dots are longer stretches. ",
        "Who you were talking with is most of what makes two stretches alike, so people form islands. ",
        "Neighbours are what the map gets right: how far apart two islands sit means little. ",
        withMaps ? `Click a name to open that person's own map (${fmt(withMaps)} people have one). ` : "",
        "Pinch, ⌘-scroll or + and − to zoom, drag to move, double-click to reset.")),
    panel.element);
  drawLegend();
}

/**
 * Where to write each person's name: the middle of the densest patch of their dots (a 40x40
 * grid), so a person whose dots form two islands is named on the bigger one.
 */
function islandAnchors(data) {
  const GRID = 40;
  const cells = new Map(); // conv_id -> Map(cell -> [count, sumX, sumY])
  for (let i = 0; i < data.x.length; i++) {
    const cell = Math.min(GRID - 1, Math.floor(data.x[i] * GRID)) * GRID + Math.min(GRID - 1, Math.floor(data.y[i] * GRID));
    let mine = cells.get(data.conv_id[i]);
    if (!mine) cells.set(data.conv_id[i], (mine = new Map()));
    const c = mine.get(cell) || [0, 0, 0];
    mine.set(cell, [c[0] + 1, c[1] + data.x[i], c[2] + data.y[i]]);
  }
  const anchors = new Map();
  for (const [conv, mine] of cells) {
    let best = null;
    for (const c of mine.values()) if (!best || c[0] > best[0]) best = c;
    anchors.set(conv, { x: best[1] / best[0], y: best[2] / best[0] });
  }
  return anchors;
}

// ---------------------------------------------------------------------------------------
// One person
// ---------------------------------------------------------------------------------------

async function renderPerson(body, convId, isCurrent) {
  let data;
  let info;
  try {
    [info, data] = await Promise.all([api.overview(), api.get("explore/map/person", { conv_id: convId })]);
  } catch (err) {
    if (!isCurrent()) return;
    body.append(notice("🗺️", "No map for this conversation", [
      "Only conversations with enough stretches of conversation get their own map. ",
      h("a", { href: link("/explore/map") }, "Back to everyone")]));
    return;
  }
  if (!isCurrent()) return;
  const n = data.chunk_id.length;
  const first = Math.min(...data.ts);
  const last = Math.max(...data.ts);
  const timeColor = (ts) => `hsl(${250 - (220 * (ts - first)) / Math.max(1, last - first)} 80% 58%)`;
  const regionHue = (r) => (r * 137.5 + 20) % 360; // golden-angle steps: neighbours in the list differ a lot
  const regionWords = (r) => (data.regions[r].words.length ? data.regions[r].words.join(" · ") : "(no words stand out)");
  const state = { mode: "time", focus: null };
  // Draw oldest first so the latest sit on top.
  const order = data.ts.map((_, i) => i).sort((a, b) => data.ts[a] - data.ts[b]);

  const map = mapCanvas({
    n, x: data.x, y: data.y, ariaLabel: `${fmt(n)} stretches of your conversation with ${data.title}, placed by meaning.`,
    radius: (i) => sizeOf(data.messages[i]) * 1.2,
    order,
    style: (i) => {
      const color = state.mode === "time" ? timeColor(data.ts[i]) : `hsl(${regionHue(data.region[i])} 70% 56%)`;
      if (state.focus === null) return [color, 0.75];
      return data.region[i] === state.focus ? [color, 0.95] : [GREY, 0.1];
    },
    labels: () => data.regions
      .filter((r) => state.focus === null || r.region === state.focus)
      .map((r) => ({ x: r.x, y: r.y, text: regionWords(r.region),
        sub: `${yearsOf(r.from_ts, r.to_ts)} · ${fmt(r.windows)}`,
        action: () => setFocus(state.focus === r.region ? null : r.region) })),
    hover: (i, e) => showTip(e, date(data.ts[i]), `${fmt(data.messages[i])} messages`, regionWords(data.region[i]), "Click to read"),
    select: (i) => { map.select(i); panel.open(data.chunk_id[i]); },
  });
  const panel = windowPanel(info, isCurrent);

  const legend = h("div", { class: "map-legend" });
  function drawLegend() {
    if (state.mode === "time") {
      const a = new Date(first * 1000).getFullYear();
      const b = new Date(last * 1000).getFullYear();
      const stops = [0, 0.25, 0.5, 0.75, 1].map((f) => timeColor(first + f * (last - first))).join(", ");
      legend.replaceChildren(h("div", { class: "row small muted" }, `${a}`,
        h("span", { class: "map-gradient", style: { background: `linear-gradient(90deg, ${stops})` } }), `${b}`));
    } else {
      legend.replaceChildren(h("div", { class: "chips" }, data.regions.map((r) =>
        h("button", { type: "button", class: state.focus === r.region ? "chip on" : "chip",
          on: { click: () => setFocus(state.focus === r.region ? null : r.region) } },
        h("span", { class: "map-swatch", style: { background: `hsl(${regionHue(r.region)} 70% 56%)` } }),
        regionWords(r.region)))));
    }
  }
  function setFocus(region) {
    state.focus = region;
    drawLegend();
    map.draw();
  }

  body.append(
    h("p", {}, h("a", { href: link("/explore/map") }, "← Everyone")),
    card(`${data.title}, by meaning`, `${fmt(n)} windows`,
      h("div", { class: "spread", style: { marginBottom: "10px" } },
        segmented([["time", "By time"], ["region", "By region"]], "time", (v) => { state.mode = v; drawLegend(); map.draw(); }, "Color dots"),
        h("div", { class: "row" }, ...map.zoomButtons,
          h("a", { class: "btn btn-ghost", href: link(`/c/${data.conv_id}`) }, "Their page"),
          h("button", { type: "button", class: "btn btn-ghost", on: { click: () => {
            const pool = order.filter((i) => state.focus === null || data.region[i] === state.focus);
            const i = pool[Math.floor(Math.random() * pool.length)];
            map.select(i);
            panel.open(data.chunk_id[i]);
          } } }, "🎲 Random dot"))),
      map.element,
      legend,
      h("p", { class: "muted small" },
        "Only your conversation with them, laid out on its own. Dots close together were about similar things; ",
        "each region is named by the words used far more there than in the rest of this conversation, with the years most of it comes from. ",
        "Click a region's name to pick it out, a dot to read it.")),
    panel.element);
  drawLegend();
}
