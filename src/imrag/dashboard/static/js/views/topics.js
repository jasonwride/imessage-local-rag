// Topics: what your conversations are about over time, who you talk to about what,
// and the threads that keep coming back.

import * as api from "../api.js";
import { stackedChart, tableView } from "../charts.js";
import { avatar, compact, dateTime, fmt, h, link, monthLabel, stagger, topicEmoji, topicName } from "../dom.js";
import { card, noSummaries, segmented } from "../ui.js";

const SLOTS = 7; // the 7 biggest topics get their own color; the rest share "Other" (the 8th)

export async function render(main, { params, isCurrent }) {
  const [info, byMonth, summaries, threads, conversations] = await Promise.all([
    api.overview(),
    api.get("topics", { granularity: "month" }),
    api.cached("summaries", () => api.get("summaries", { limit: 500 })),
    api.get("threads/recent", { limit: 30 }),
    api.allConversations(),
  ]);
  if (!isCurrent()) return;

  main.append(
    h("h1", {}, "What you talk about"),
    h("p", { class: "lede" }, "Each summarized month of each conversation is tagged with 1 to 4 topics by the local model, and its messages are split evenly between them."),
  );
  if (!byMonth.length) {
    main.append(noSummaries("Topics aren't ready yet"));
    return;
  }

  const s = info.summaries;
  if (s.month_summaries < s.months_eligible) {
    main.append(h("p", { class: "muted small" },
      `Covers ${fmt(s.month_summaries)} of ${fmt(s.months_eligible)} summarizable conversation-months so far.`));
  }

  // Totals per topic decide the colors (biggest first), so a topic keeps its color everywhere on this page.
  const totals = new Map();
  for (const row of byMonth) totals.set(row.topic, (totals.get(row.topic) || 0) + row.messages);
  const ranked = [...totals].sort((a, b) => b[1] - a[1]).map(([topic]) => topic);
  const colorOf = (topic) => {
    const i = ranked.indexOf(topic);
    return i >= 0 && i < SLOTS ? `t${i + 1}` : "t8";
  };

  const state = { granularity: "quarter", focus: params.get("topic") || null };

  // ---- topic bubbles: click one to focus it everywhere ----
  const maxTotal = Math.max(...totals.values());
  const cloud = h("div", { class: "topic-cloud" });
  const drawCloud = () => cloud.replaceChildren(...stagger(ranked.map((topic) => {
    const size = 13 + 13 * Math.sqrt(totals.get(topic) / maxTotal);
    return h("button", {
      class: "topic-pill", type: "button", "aria-pressed": String(state.focus === topic),
      style: { fontSize: `${size}px` },
      on: { click: () => setFocus(state.focus === topic ? null : topic) },
    }, h("span", { class: `swatch ${colorOf(topic)}`, "aria-hidden": "true" }), " ", topicEmoji(topic), " ", topicName(topic), " ",
      h("span", { class: "muted small" }, compact(Math.round(totals.get(topic)))));
  }), 25));

  // ---- stacked chart over time ----
  const chartBox = h("div");
  const legend = h("div", { class: "legend" });
  const tableBox = h("div");
  function drawChart() {
    const rows = state.granularity === "month" ? byMonth : regroup(byMonth, state.granularity);
    const periods = [...new Set(rows.map((r) => r.period))].sort();
    const index = new Map(periods.map((p, i) => [p, i]));
    const keys = [...ranked.slice(0, SLOTS), "other"];
    const values = new Map(keys.map((k) => [k, new Array(periods.length).fill(0)]));
    for (const r of rows) {
      const key = ranked.indexOf(r.topic) < SLOTS ? r.topic : "other";
      values.get(key)[index.get(r.period)] += r.messages;
    }
    const series = keys.map((k, i) => ({ key: k, cls: `t${i + 1}`, label: k === "other" ? "Everything else" : topicName(k), values: values.get(k) }));
    const focus = state.focus && ranked.indexOf(state.focus) < SLOTS ? state.focus : state.focus ? "other" : null;
    stackedChart(chartBox, periods, series, { focus, onPick: (key) => key !== "other" && setFocus(key) });
    legend.replaceChildren(...series.map((ser) => h("span", { class: "legend-item" }, h("span", { class: `swatch ${ser.cls}` }), ser.label)));
    tableBox.replaceChildren(tableView(["Period", ...series.map((x) => x.label)],
      periods.map((p, i) => [p, ...series.map((x) => fmt(x.values[i]))])));
  }

  // ---- details for the focused topic ----
  const detail = h("div");
  function drawDetail() {
    if (!state.focus) {
      detail.replaceChildren(card("Pick a topic", null, h("p", { class: "muted" }, "Click a bubble above to see who you talk about it with and the months it came up.")));
      return;
    }
    const topic = state.focus;
    const months = summaries.filter((m) => m.topics.includes(topic));
    const perConv = new Map();
    for (const m of months) perConv.set(m.conv_id, (perConv.get(m.conv_id) || 0) + 1);
    const convById = new Map(conversations.map((c) => [c.conv_id, c]));
    const people = [...perConv].sort((a, b) => b[1] - a[1]).slice(0, 8);
    detail.replaceChildren(h("div", { class: "grid grid-2" },
      card(`${topicEmoji(topic)} ${topicName(topic)}: who with`, "months it came up",
        people.length ? h("div", { class: "board" }, people.map(([convId, n]) => {
          const c = convById.get(convId) || { conv_id: convId, title: `Conversation ${convId}`, kind: "direct" };
          return h("a", { class: "board-row", href: link(`/c/${convId}`) },
            avatar(c), h("span", { class: "board-name" }, c.title),
            h("span", { class: "board-bar", "aria-hidden": "true" }, h("span", { class: colorOf(topic), style: { width: `${(100 * n) / people[0][1]}%` } })),
            h("span", { class: "board-val" }, `${n} mo`));
        })) : h("p", { class: "muted" }, "No summarized months with this topic in the latest 500 summaries.")),
      card("When it came up", `${months.length} months`,
        h("div", { class: "months" }, months.slice(0, 12).map((m) =>
          h("a", { class: "month", href: link(`/c/${m.conv_id}`, { month: m.period }), style: { display: "block", textDecoration: "none" } },
            h("div", { class: "spread" }, h("strong", {}, m.title), h("span", { class: "muted small" }, monthLabel(m.period))),
            h("div", { class: "muted small" }, m.summary)))),
        months.length > 12 ? h("p", { class: "muted small" }, `…and ${months.length - 12} more.`) : null)));
  }

  function setFocus(topic) {
    state.focus = topic;
    history.replaceState(null, "", link("/topics", { topic }));
    drawCloud(); drawChart(); drawDetail();
  }

  main.append(
    card("Topic bubbles", "bigger = more messages", cloud),
    h("div", { class: "section" }, card("Topics over time",
      segmented([["month", "Months"], ["quarter", "Quarters"], ["year", "Years"]], state.granularity,
        (v) => { state.granularity = v; drawChart(); }, "Group by"),
      legend, h("div", { style: { height: "8px" } }), chartBox, tableBox)),
    h("div", { class: "section" }, detail),
    h("div", { class: "section" }, threadsCard(threads)),
  );
  drawCloud(); drawDetail();
  requestAnimationFrame(drawChart);
}

/** "2024-03" rows -> quarter ("2024-Q1") or year ("2024") rows. */
function regroup(rows, granularity) {
  const sums = new Map();
  for (const r of rows) {
    const year = r.period.slice(0, 4);
    const period = granularity === "year" ? year : `${year}-Q${Math.ceil(Number(r.period.slice(5, 7)) / 3)}`;
    const key = `${period}|${r.topic}`;
    sums.set(key, { period, topic: r.topic, messages: (sums.get(key)?.messages || 0) + r.messages });
  }
  return [...sums.values()];
}

function threadsCard(threads) {
  if (!threads.length) return card("Recent threads", null, noSummaries("Recent threads aren't ready yet"));
  return card("Recent threads", h("span", { class: "gen-tag" }, "✨ generated"),
    h("p", { class: "muted small", style: { marginTop: "0" } }, "Recent back-and-forths, each with a title and a one-line summary."),
    h("div", {}, threads.map((t) => h("div", { class: "thread" },
      h("div", { class: "spread" },
        h("strong", {}, t.title),
        h("span", { class: "muted small" }, h("a", { href: link(`/c/${t.conv_id}`) }, t.conversation), ` · ${dateTime(t.start_ts)}`)),
      h("div", { class: "muted" }, t.summary)))));
}
