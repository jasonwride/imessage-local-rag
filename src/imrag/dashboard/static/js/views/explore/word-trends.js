// Word trends: type a word or phrase (or up to four, separated by commas) and see how often it
// came up each month, who uses it with you, and who said it first.
//   #/explore/word-trend?q=lol,haha&rate=1

import * as api from "../../api.js";
import { hideTip, showTip } from "../../charts.js";
import { avatar, date, fmt, h, link, monthLabel, monthOf, s } from "../../dom.js";
import { apiProblem, card, segmented, spinner } from "../../ui.js";

const HUES = [250, 15, 160, 45]; // one color per word, in the order typed
const color = (i) => `hsl(${HUES[i % HUES.length]} 75% 55%)`;

export async function render(body, { params, isCurrent }) {
  const q = params.get("q") || "";
  const rate = params.get("rate") === "1";
  const go = (query, asRate = rate) => { location.hash = link("/explore/word-trend", { q: query, rate: asRate ? 1 : "" }); };

  const input = h("input", { class: "input", type: "search", value: q, placeholder: "a word, or a few to compare: lol, haha, lmao",
    "aria-label": "Words to look up", maxlength: 180 });
  const form = h("form", { class: "searchbar", on: { submit: (e) => { e.preventDefault(); if (input.value.trim()) go(input.value.trim()); } } },
    input, h("button", { class: "btn", type: "submit" }, "Look up"));
  body.append(form);

  const suggestions = api.get("explore/word-trend/suggestions").catch(() => []);
  if (!q) {
    const words = await suggestions;
    if (!isCurrent()) return;
    body.append(card("Try one of yours", "your words of each year",
      h("p", { class: "muted small" }, "Each year's most distinctive words of yours (from Words & emoji). Click one to see its whole story, or type your own."),
      h("div", { class: "chips" }, words.map((w) => h("a", { class: "chip", href: link("/explore/word-trend", { q: w.token }) },
        w.token, h("span", { class: "muted small" }, ` ${w.year}`))))));
    input.focus();
    return;
  }

  const loading = spinner("Counting…");
  body.append(loading);
  let data;
  try {
    data = await api.get("explore/word-trend", { q });
  } catch (err) {
    loading.replaceWith(apiProblem(err));
    return;
  }
  if (!isCurrent()) return;
  loading.remove();

  const chartBox = h("div", { class: "trend-chart" });
  body.append(card(data.terms.map((t) => `“${t.term}”`).join(" vs "), rate ? "per 1,000 messages, by month" : "messages, by month",
    h("div", { class: "spread", style: { marginBottom: "8px" } },
      h("div", { class: "chips" }, data.terms.map((t, i) => h("span", { class: "chip" },
        h("span", { class: "map-swatch", style: { background: color(i) } }), `${t.term} · ${fmt(t.total)}`))),
      segmented([["count", "Count"], ["rate", "Per 1,000"]], rate ? "rate" : "count", (v) => go(q, v === "rate"), "Show as")),
    chartBox,
    h("p", { class: "muted small" }, rate
      ? "Messages containing each word per 1,000 messages that month, so busy months don't win by volume alone."
      : "Messages containing each word, each month (a message counts once however many times it says it). Whole words only: “art” doesn't count “party”.")));
  trendChart(chartBox, data, rate);

  body.append(h("div", { class: "grid grid-2 section" }, data.terms.map((t, i) => termCard(t, i, data))));
}

/** A line per word over the months, drawn to the box's width. */
function trendChart(box, data, rate) {
  const values = data.terms.map((t) => t.months.map((n, j) => (rate ? (data.messages[j] ? (1000 * n) / data.messages[j] : 0) : n)));
  const max = Math.max(1e-9, ...values.flat());
  const n = data.periods.length;
  function draw() {
    const width = box.clientWidth || 600;
    const height = 220;
    const left = 36, right = 8, top = 10, bottom = 22;
    const x = (j) => left + (n <= 1 ? 0 : (j / (n - 1)) * (width - left - right));
    const y = (v) => top + (1 - v / max) * (height - top - bottom);
    const svg = s("svg", { class: "chart", width, height, role: "img", "aria-label": "Use of each word by month" });
    // Gridlines at 0, the middle and the top; whole numbers when counting messages.
    const ticks = [...new Set([0, rate ? max / 2 : Math.round(max / 2), max])];
    for (const v of ticks) {
      svg.append(s("line", { x1: left, x2: width - right, y1: y(v), y2: y(v), stroke: "currentColor", "stroke-opacity": 0.1 }),
        s("text", { x: 0, y: y(v) + 4 }, rate ? v.toFixed(max < 10 ? 1 : 0) : fmt(v)));
    }
    let lastYear = "";
    data.periods.forEach((p, j) => {
      if (p.slice(0, 4) !== lastYear && p.slice(5) === "01") {
        svg.append(s("text", { x: x(j) - 12, y: height - 4 }, p.slice(0, 4)));
        lastYear = p.slice(0, 4);
      }
    });
    values.forEach((series, i) => {
      const d = series.map((v, j) => `${j ? "L" : "M"}${x(j).toFixed(1)},${y(v).toFixed(1)}`).join("");
      svg.append(s("path", { d, fill: "none", stroke: color(i), "stroke-width": 2, "stroke-linejoin": "round" }));
    });
    // One invisible column per month for the tooltip.
    const step = n <= 1 ? width : (width - left - right) / (n - 1);
    data.periods.forEach((p, j) => {
      const col = s("rect", { x: x(j) - step / 2, y: top, width: step, height: height - top - bottom, fill: "transparent" });
      col.addEventListener("pointerenter", (e) => showTip(e, monthLabel(p, "long"),
        ...data.terms.map((t, i) => `${t.term}: ${rate ? values[i][j].toFixed(1) : fmt(t.months[j])}`), `${fmt(data.messages[j])} messages that month`));
      col.addEventListener("pointerleave", hideTip);
      svg.append(col);
    });
    box.replaceChildren(svg);
  }
  new ResizeObserver(() => draw()).observe(box);
  draw();
}

function termCard(t, i, data) {
  if (!t.total) {
    return card(`“${t.term}”`, null, h("p", { class: "muted" }, "Never came up. Check the spelling, or try a shorter form."));
  }
  const peak = t.months.indexOf(Math.max(...t.months));
  const max = t.people.length ? t.people[0].uses : 1;
  return card(h("span", {}, h("span", { class: "map-swatch", style: { background: color(i), marginRight: "8px" } }), `“${t.term}”`),
    `${fmt(t.total)} messages`,
    h("p", {}, `You sent ${Math.round((100 * t.mine) / t.total)}% of them. Busiest month: `,
      h("strong", {}, monthLabel(data.periods[peak], "long")), ` (${fmt(t.months[peak])}).`),
    t.first ? h("p", {}, "First seen ", h("strong", {}, date(t.first.ts)), t.first.by_me ? ", and you said it, with " : ", when they said it: ",
      h("a", { href: link(`/c/${t.first.conv_id}`, { month: monthOf(t.first.ts) }) }, t.first.title), ".") : null,
    h("div", { class: "board" }, t.people.map((p) => h("a", { class: "board-row trend-person", href: link(`/c/${p.conv_id}`) },
      avatar(p),
      h("span", { class: "board-name" }, p.title),
      h("span", { class: "board-bar", "aria-hidden": "true" },
        h("span", { class: "bg-sent", style: { width: `${(100 * p.mine) / max}%` } }),
        h("span", { class: "bg-received", style: { width: `${(100 * (p.uses - p.mine)) / max}%` } })),
      h("span", { class: "board-val" }, fmt(p.uses))))),
    h("p", { class: "muted small" }, "Who it comes up with most; bars show you and them."));
}
