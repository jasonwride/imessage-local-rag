// Timelines: one ridge per person, messages per month, with each person's peak months.
// Click a peak (or a name) to read what those months were about.

import * as api from "../../api.js";
import { markRidge, ridgelineChart } from "../../charts.js";
import { avatar, fmt, h, link, monthLabel, toneEmoji, topicEmoji } from "../../dom.js";
import { card, noSummaries, notice, segmented } from "../../ui.js";

export async function render(body, { params, isCurrent }) {
  const state = {
    kind: params.get("kind") || "",
    limit: Number(params.get("limit")) || 12,
    scale: "own",
    selected: Number(params.get("c")) || null,
  };
  const chartBox = h("div");
  const detail = h("div", { class: "section" });
  let rows = [];

  body.append(card("Relationship timelines", "messages per month",
    h("div", { class: "spread", style: { marginBottom: "12px" } },
      segmented([["", "Everyone"], ["direct", "1-on-1"], ["group", "Groups"]], state.kind, (v) => { state.kind = v; load(); }, "Kind"),
      segmented([[8, "Top 8"], [12, "Top 12"], [24, "Top 24"]], state.limit, (v) => { state.limit = v; load(); }, "How many"),
      segmented([["own", "Each their own scale"], ["shared", "Same scale"]], state.scale, (v) => { state.scale = v; draw(); }, "Scale")),
    chartBox,
    h("p", { class: "muted small" },
      "Each ridge is one conversation. Dots mark its biggest months (at least three months apart). ",
      "\"Each their own scale\" shows the shape of every relationship; \"Same scale\" shows who you really talked to most.")),
    detail);

  async function load() {
    rows = await api.get("explore/timelines", { kind: state.kind, limit: state.limit });
    if (!isCurrent()) return;
    if (!rows.some((r) => r.conv_id === state.selected)) state.selected = rows[0]?.conv_id ?? null;
    draw();
  }

  function draw() {
    if (!rows.length) {
      chartBox.replaceChildren(notice("🫥", "Nobody here", "No conversations of this kind."));
      detail.replaceChildren();
      return;
    }
    // A fresh box each time: the chart keeps redrawing itself into its box when the width changes.
    const box = h("div", { dataset: { selected: state.selected } });
    chartBox.replaceChildren(box);
    ridgelineChart(box, rows, { shared: state.scale === "shared", onPick: (row) => select(box, row) });
    showPeaks(detail, rows.find((r) => r.conv_id === state.selected));
  }

  function select(box, row) {
    state.selected = row.conv_id;
    markRidge(box, row.conv_id);
    showPeaks(detail, row);
    detail.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  await load();
}

function showPeaks(detail, row) {
  if (!row) { detail.replaceChildren(); return; }
  const summarized = row.peaks.filter((p) => p.summary).length;
  detail.replaceChildren(card(
    h("span", { class: "row" }, avatar(row), h("span", {}, `${row.title}'s biggest months`)),
    h("a", { class: "chip", href: link(`/c/${row.conv_id}`) }, "Open the conversation →"),
    summarized ? null : noSummaries("These months haven't been summarized yet"),
    h("div", { class: "grid grid-3" }, row.peaks.map((p, i) => h("div", { class: "month" },
      h("div", { class: "spread" },
        h("strong", {}, `${["🥇", "🥈", "🥉"][i] || "⭐"} ${monthLabel(p.period, "long")}`),
        h("span", { class: "muted small" }, `${fmt(p.messages)} msgs`)),
      p.summary
        ? [h("p", {}, p.summary),
          p.highlights.length ? h("ul", {}, p.highlights.slice(0, 3).map((x) => h("li", {}, x))) : null,
          h("div", { class: "chips", style: { marginTop: "8px" } },
            h("span", { class: "chip" }, toneEmoji(p.tone), " ", p.tone),
            p.topics.map((t) => h("span", { class: "chip" }, topicEmoji(t), " ", t)))]
        : h("p", { class: "muted small" }, "No summary for this month yet."),
      h("p", { class: "small", style: { marginBottom: "0" } },
        h("a", { href: link(`/c/${row.conv_id}`, { month: p.period }) }, "Read this month →"))))),
    summarized ? h("p", { class: "muted small" }, "✨ Summaries are written by a local model and can be wrong.") : null,
  ));
}
