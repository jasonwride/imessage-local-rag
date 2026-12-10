// Closest by year: your top people each year (by messages), who rose and who faded.

import * as api from "../../api.js";
import { bumpChart } from "../../charts.js";
import { compact, fmt, h, link, pct } from "../../dom.js";
import { card, notice, segmented } from "../../ui.js";

export async function render(body, { params, isCurrent }) {
  const state = { kind: params.get("kind") || "direct", top: Number(params.get("top")) || 5 };
  const holder = h("div");
  body.append(
    h("div", { class: "spread", style: { marginBottom: "14px" } },
      segmented([["direct", "People"], ["all", "People and groups"]], state.kind, (v) => { state.kind = v; load(); }, "Who counts"),
      segmented([[5, "Top 5"], [8, "Top 8"]], state.top, (v) => { state.top = v; load(); }, "How many")),
    holder);

  async function load() {
    const years = await api.get("explore/closest", { kind: state.kind, top: state.top });
    if (!isCurrent()) return;
    if (!years.length) {
      holder.replaceChildren(notice("🫥", "Nobody here yet", "No messages of this kind."));
      return;
    }
    const chartBox = h("div", { class: "chart-scroll" });
    holder.replaceChildren(
      card("Your closest people, year by year", "ranked by messages that year",
        chartBox,
        h("p", { class: "muted small" }, "Hover a dot to follow one person across the years; a line means they stayed in the top. Click to open the conversation.")),
      h("div", { class: "grid grid-3 section" }, [...years].reverse().map(yearCard)));
    requestAnimationFrame(() => bumpChart(chartBox, years, { onPick: (p) => { location.hash = link(`/c/${p.conv_id}`); } }));
  }

  await load();
}

function yearCard(y) {
  const firstYear = y.rose.length === 0 && y.top.every((p) => p.last_rank === null);
  const topShare = y.top.reduce((a, p) => a + p.messages, 0);
  return card(y.year, `${compact(y.messages)} messages · top ${y.top.length}: ${pct(topShare, y.messages)}`,
    h("ol", { class: "rank-list" }, y.top.map((p) => h("li", {},
      h("span", { class: "muted small" }, `#${p.rank}`),
      h("a", { href: link(`/c/${p.conv_id}`), title: `${fmt(p.messages)} messages` }, p.title),
      firstYear ? h("span") : move(p)))),
    y.faded.length
      ? h("p", { class: "small", style: { marginBottom: "0" } }, h("span", { class: "muted" }, "Faded: "),
        y.faded.map((p, i) => [i ? ", " : "", h("a", { href: link(`/c/${p.conv_id}`) }, p.title),
          h("span", { class: "muted" }, ` (#${p.last_rank} → ${p.rank ? `#${p.rank}` : "silent"})`)]))
      : null);
}

function move(p) {
  if (p.last_rank === null) return h("span", { class: "move new", title: "No messages the year before" }, "NEW");
  const delta = p.last_rank - p.rank;
  if (delta > 0) return h("span", { class: "move up", title: `#${p.last_rank} last year` }, `▲ ${delta}`);
  if (delta < 0) return h("span", { class: "move down", title: `#${p.last_rank} last year` }, `▼ ${-delta}`);
  return h("span", { class: "move muted", title: "Same place as last year" }, "=");
}
