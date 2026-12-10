// Reply speed: how fast you and they answer, year by year, overall and person by person.

import * as api from "../../api.js";
import { replyChart, sentReceivedLegend } from "../../charts.js";
import { duration, fmt, h, link } from "../../dom.js";
import { card, notice, segmented } from "../../ui.js";

const MIN_YEAR_REPLIES = 5; // fewer replies than this in a year, and the median says little

export async function render(body, { isCurrent }) {
  const data = await api.get("explore/reply-speed", { min_replies: 20, limit: 60 });
  if (!isCurrent()) return;
  const years = data.overall.filter((y) => y.my_replies + y.their_replies > 0);
  if (!years.length) {
    body.append(notice("🧱", "Nothing to show yet", ["Rebuild the tables with ", h("code", {}, ".venv/bin/imrag dashboard build"), " in the macOS Terminal, then reload."]));
    return;
  }

  const chartBox = h("div");
  body.append(h("div", { class: "grid grid-2" },
    card("Reply speed, year by year", "median, log scale",
      sentReceivedLegend("They replied", "You replied"), chartBox,
      h("p", { class: "muted small" }, "A reply is the next message from the other person within 24 hours, in one-on-one chats. Hover a dot for the numbers.")),
    card("How it changed", `${years[0].year} → ${years.at(-1).year}`,
      trendLine("🏃", "You", years, "my"),
      trendLine("⚡", "They", years, "their"),
      h("div", { class: "yearbars", style: { marginTop: "12px" } }, years.map((y) =>
        h("div", { class: "yearbar wide" },
          h("span", { class: "yearbar-label" }, y.year),
          h("span", {}, `you ${duration(y.my_median_s)}`, h("span", { class: "muted" }, ` (slow: ${duration(y.my_p90_s)})`)),
          h("span", {}, `them ${duration(y.their_median_s)}`, h("span", { class: "muted" }, ` (slow: ${duration(y.their_p90_s)})`))))),
      h("p", { class: "muted small" }, "\"Slow\" is the 90th percentile: nine in ten replies were faster than that."))));
  requestAnimationFrame(() => replyChart(chartBox,
    years.map((y) => ({ period: y.year, mine: y.my_median_s, theirs: y.their_median_s })), { label: (year) => year }));

  if (!data.people.length) return;
  const allYears = years.map((y) => y.year);
  const table = h("div", { class: "chart-scroll" });
  const draw = (side) => table.replaceChildren(speedGrid(data.people, allYears, side));
  body.append(h("div", { class: "section" }, card("Person by person", "median reply time per year",
    h("div", { class: "spread", style: { marginBottom: "10px" } },
      segmented([["my", "How fast you reply"], ["their", "How fast they reply"]], "my", draw, "Whose replies"),
      h("span", { class: "legend" }, h("span", { class: "legend-item" }, h("span", { class: "swatch speed-swatch" }), "brighter = faster"))),
    table,
    h("p", { class: "muted small" }, `Blank means fewer than ${MIN_YEAR_REPLIES} replies that year. People with fewer than 20 replies each way are left out.`))));
  draw("my");
}

function trendLine(emoji, who, years, side) {
  const usable = years.filter((y) => y[`${side}_replies`] >= MIN_YEAR_REPLIES && y[`${side}_median_s`]);
  if (usable.length < 2) return h("p", {}, `${emoji} ${who}: not enough years to compare.`);
  const first = usable[0], last = usable.at(-1);
  const a = first[`${side}_median_s`], b = last[`${side}_median_s`];
  const ratio = b / a;
  const verdict = ratio < 0.85 ? `${(1 / ratio).toFixed(1)}× faster` : ratio > 1.18 ? `${ratio.toFixed(1)}× slower` : "about the same";
  return h("p", { style: { fontSize: "17px", fontWeight: "750", margin: "4px 0" } },
    `${emoji} ${who}: ${duration(a)} in ${first.year} → ${duration(b)} in ${last.year}`,
    h("span", { class: "muted small" }, ` (${verdict})`));
}

/** A table: one row per person, one column per year, each cell colored by speed. */
function speedGrid(people, allYears, side) {
  // Brighter = faster, on a log scale from 30 seconds to 3 hours.
  const strength = (s) => 1 - Math.min(1, Math.max(0, (Math.log(s) - Math.log(30)) / (Math.log(3 * 3600) - Math.log(30))));
  return h("table", { class: "data speed-grid" },
    h("thead", {}, h("tr", {}, h("th", {}, "Person"), allYears.map((y) => h("th", { class: "num" }, y)))),
    h("tbody", {}, people.map((p) => {
      const byYear = new Map(p.years.map((y) => [y.year, y]));
      return h("tr", {},
        h("td", {}, h("a", { href: link(`/c/${p.conv_id}`) }, p.title)),
        allYears.map((year) => {
          const y = byYear.get(year);
          const n = y ? y[`${side}_replies`] : 0;
          const median = y ? y[`${side}_median_s`] : null;
          if (!median || n < MIN_YEAR_REPLIES) return h("td", { class: "num muted" }, "");
          return h("td", {
            class: "num speed-cell",
            title: `${p.title}, ${year}: median ${duration(median)} over ${fmt(n)} replies`,
            style: { background: `color-mix(in oklab, var(--heat) ${Math.round(12 + 70 * strength(median))}%, var(--surface-2))` },
          }, duration(median));
        }));
    })));
}
