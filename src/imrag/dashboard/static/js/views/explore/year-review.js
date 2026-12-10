// Year in review: one year of your texting on one page. Totals against the year before,
// your people and the new ones, your biggest day, rhythm, style, words, topics, the
// marathon of the year, and a few highlights from the month summaries.
//   #/explore/year?y=2023

import * as api from "../../api.js";
import { avatar, countUp, date, dayLabel, fmt, h, link, monthLabel, monthOf } from "../../dom.js";
import { apiProblem, card } from "../../ui.js";
import { clock, span } from "./rhythms.js";

const pct = (x) => `${Math.round(100 * x)}%`;

export async function render(body, { params, isCurrent }) {
  let data;
  try {
    data = await api.get("explore/year", { year: params.get("y") || undefined });
  } catch (err) {
    if (isCurrent()) body.append(apiProblem(err));
    return;
  }
  if (!isCurrent()) return;
  const y = data.year;

  const parts = [
    h("div", { class: "chips", style: { marginBottom: "16px" } }, data.years.map((year) =>
      h("a", { class: year === y ? "chip on" : "chip", href: link("/explore/year", { y: year }) }, year))),
    hero(data),
    h("div", { class: "grid grid-2 section" },
      peopleCard(data), monthsCard(data)),
    h("div", { class: "grid grid-3 section" },
      dayCard(data), rhythmCard(data), startsCard(data)),
    h("div", { class: "grid grid-2 section" },
      wordsCard(data), styleCard(data)),
    newPeopleCard(data),
    marathonCard(data),
    momentsCard(data),
  ];
  body.append(...parts.filter(Boolean)); // a card with nothing to show is null
}

// ---- the headline numbers ------------------------------------------------------------
function hero(data) {
  const t = data.totals;
  const p = data.previous;
  const change = (now, before) => {
    if (!before) return null;
    const delta = (now - before) / before;
    if (Math.abs(delta) < 0.005) return h("div", { class: "year-delta" }, `same as ${Number(data.year) - 1}`);
    return h("div", { class: `year-delta ${delta >= 0 ? "up" : "down"}` },
      `${delta >= 0 ? "▲" : "▼"} ${pct(Math.abs(delta))} on ${Number(data.year) - 1}`);
  };
  const big = (value, label, before) => {
    const el = h("div", { class: "stat-value" }, "0");
    countUp(el, value);
    return h("div", { class: "stat" }, el, h("div", { class: "stat-label" }, label), change(value, before));
  };
  return h("section", { class: "card year-hero" },
    h("h2", { class: "year-title" }, h("span", { class: "gradient-text" }, data.year), " in texts"),
    h("p", { class: "muted" }, `You sent ${pct(t.sent / t.messages)} of them.`),
    h("div", { class: "stats" },
      big(t.messages, "messages", p && p.messages),
      big(t.active_days, "days with a message", p && p.active_days),
      big(t.conversations, "conversations", p && p.conversations)));
}

// ---- people ------------------------------------------------------------------------------
function peopleCard(data) {
  const move = (p) => {
    if (p.last_rank === null) return h("span", { class: "year-move new" }, "new in top");
    const d = p.last_rank - p.rank;
    if (d === 0) return h("span", { class: "year-move" }, "same as last year");
    return h("span", { class: `year-move ${d > 0 ? "up" : "down"}` }, `${d > 0 ? "▲" : "▼"} ${Math.abs(d)} (was #${p.last_rank})`);
  };
  return card("Your people", `top ${data.people.length}`,
    h("div", { class: "board" }, data.people.map((p) => h("a", { class: "board-row year-person", href: link(`/c/${p.conv_id}`) },
      h("span", { class: "board-rank" }, p.rank), avatar(p),
      h("div", {}, h("div", { class: "board-name" }, p.title), data.previous ? move(p) : null),
      h("span", { class: "board-val" }, fmt(p.messages))))));
}

function monthsCard(data) {
  const max = Math.max(1, ...data.months.map((m) => m.messages));
  const busiest = data.months.reduce((a, b) => (b.messages > a.messages ? b : a), data.months[0]);
  return card("Month by month", busiest ? `busiest: ${monthLabel(busiest.period, "long")}` : null,
    h("div", { class: "year-months", role: "img", "aria-label": "Messages per month" }, data.months.map((m) =>
      h("a", { class: m === busiest ? "year-month top" : "year-month", href: link("/explore/biggest-days"),
        title: `${monthLabel(m.period, "long")}: ${fmt(m.messages)} messages` },
      h("span", { class: "year-bar", style: { height: `${Math.max(3, (100 * m.messages) / max)}%` } }),
      h("span", { class: "muted small" }, monthLabel(m.period).slice(0, 1))))));
}

function newPeopleCard(data) {
  if (!data.new_people.length) return null;
  return card("New this year", "first message ever",
    h("div", { class: "chips" }, data.new_people.map((p) => h("a", { class: "chip", href: link(`/c/${p.conv_id}`) },
      avatar(p), ` ${p.title} · since ${date(p.first_ts, { month: "short", day: "numeric" })} · ${fmt(p.messages)} messages`))));
}

// ---- the small cards -------------------------------------------------------------------
function fact(emoji, title, value, ...lines) {
  return h("section", { class: "card year-fact" },
    h("div", { class: "stat-emoji", "aria-hidden": "true" }, emoji),
    h("div", { class: "muted small" }, title),
    h("div", { class: "year-fact-value" }, value), ...lines.filter(Boolean).map((l) => h("p", { class: "small" }, l)));
}

function dayCard(data) {
  const d = data.biggest_day;
  if (!d) return null;
  return fact("🎆", "Biggest day", dayLabel(d.day), `${fmt(d.messages)} messages`,
    h("span", {}, "with ", d.people.map((p, i) => [i ? ", " : "", h("a", { href: link(`/c/${p.conv_id}`, { month: d.day.slice(0, 7) }) }, p.title)])));
}

function rhythmCard(data) {
  const r = data.rhythm;
  if (!r) return null;
  return fact("🦉", "Your day", `${clock(r.first_min)} → ${clock(r.last_min)}`,
    "your typical first and last text", `${pct(r.late_share)} sent after midnight`);
}

function startsCard(data) {
  const all = data.my_starts + data.their_starts;
  if (!all) return null;
  return fact("🙋", "Who reached out", pct(data.my_starts / all),
    "of one-on-one conversations were started by you", `${fmt(data.my_starts)} by you, ${fmt(data.their_starts)} by them`);
}

function wordsCard(data) {
  if (!data.words.length && !data.topics.length) return null;
  return card("What it sounded like", null,
    data.words.length ? h("p", { class: "muted small" }, "Your words of the year") : null,
    h("div", { class: "chips" }, data.words.map((w) => h("a", { class: "chip", href: link("/explore/word-trend", { q: w }) }, w)),
      data.emoji.map((e) => h("span", { class: "chip" }, e))),
    data.topics.length ? h("p", { class: "muted small", style: { marginTop: "12px" } }, "What came up most") : null,
    h("div", { class: "chips" }, data.topics.map((t) => h("span", { class: "chip" }, t))));
}

function styleCard(data) {
  const s = data.style;
  if (!s) return null;
  return card("How you texted", null,
    h("div", { class: "stats" },
      h("div", { class: "stat" }, h("div", { class: "stat-value" }, fmt(Math.round(s.avg_chars))), h("div", { class: "stat-label" }, "characters a message")),
      h("div", { class: "stat" }, h("div", { class: "stat-value" }, s.per_turn.toFixed(1)), h("div", { class: "stat-label" }, "messages in a row")),
      h("div", { class: "stat" }, h("div", { class: "stat-value" }, pct(s.question_share)), h("div", { class: "stat-label" }, "were questions")),
      h("div", { class: "stat" }, h("div", { class: "stat-value" }, fmt(s.photos)), h("div", { class: "stat-label" }, "photos sent"))));
}

function marathonCard(data) {
  const m = data.marathon;
  if (!m) return null;
  return card("Marathon of the year", "no 20-minute break",
    h("a", { class: "board-row year-person", href: link(`/c/${m.conv_id}`, { month: monthOf(m.start_ts) }) },
      h("span", { class: "board-rank" }, "🏃"), avatar(m),
      h("div", {}, h("div", { class: "board-name" }, m.title),
        h("div", { class: "muted small" }, `${date(m.start_ts, { weekday: "long", month: "long", day: "numeric" })} · ${span(m.end_ts - m.start_ts)}`)),
      h("span", { class: "board-val" }, `${fmt(m.messages)} messages`)));
}

function momentsCard(data) {
  if (!data.moments.length) return null;
  return card("Moments", "from the month summaries",
    h("div", { class: "grid grid-2" }, data.moments.map((m) => h("a", { class: "year-moment", href: link(`/c/${m.conv_id}`, { month: m.period }) },
      h("div", { class: "row" }, avatar(m), h("strong", {}, m.title), h("span", { class: "muted small" }, monthLabel(m.period, "long"))),
      h("p", {}, m.text),
      m.tone ? h("span", { class: "muted small" }, m.tone) : null))),
    h("p", { class: "muted small" }, "Each of your top people's busiest month that year, in one line written by the local model."));
}
