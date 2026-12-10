// Rhythms: when in the day you text and how that changed by year, your longest silences
// with people and how they ended, and your marathon conversations.
//   #/explore/rhythms?conv=12   (silences and marathons with one conversation)

import * as api from "../../api.js";
import { hideTip, showTip } from "../../charts.js";
import { avatar, date, fmt, h, hourLabel, link, monthOf } from "../../dom.js";
import { card, notice } from "../../ui.js";

// Hours in the order a day is lived: 5 am first, the small hours last (a night runs until 5 am).
const HOURS = [...Array(24).keys()].map((i) => (i + 5) % 24);
const pct = (x) => `${Math.round(100 * x)}%`;

/** Minutes after 5 am -> "12:40 am". */
export function clock(minutesAfter5) {
  const m = (300 + minutesAfter5) % 1440;
  const hr = Math.floor(m / 60);
  const min = String(m % 60).padStart(2, "0");
  return `${hr % 12 === 0 ? 12 : hr % 12}:${min} ${hr < 12 ? "am" : "pm"}`;
}

/** "3 h 20 min", "45 min". */
export function span(seconds) {
  const minutes = Math.max(1, Math.round(seconds / 60));
  const hours = Math.floor(minutes / 60);
  return hours ? `${hours} h ${minutes % 60} min` : `${minutes} min`;
}

export async function render(body, { params, isCurrent }) {
  const conv = params.get("conv") ? Number(params.get("conv")) : null;
  const [conversations, data] = await Promise.all([
    api.allConversations(), api.get("explore/rhythms", { limit: 15, conv_id: conv }),
  ]);
  if (!isCurrent()) return;
  if (!data.years.length) {
    body.append(notice("🫥", "No messages yet", "Nothing to show here."));
    return;
  }
  body.append(dayCard(data.years));

  const picker = h("select", { class: "select", "aria-label": "Whose silences and marathons",
    on: { change: (e) => { location.hash = link("/explore/rhythms", { conv: e.target.value }); } } },
  h("option", { value: "" }, "Everyone"),
  conversations.slice(0, 60).map((c) => h("option", { value: c.conv_id, selected: c.conv_id === conv }, c.title)));
  body.append(h("div", { class: "spread section", style: { marginBottom: "14px" } },
    h("p", { class: "muted small", style: { margin: 0 } }, conv ? "Silences and marathons with one person." : "Silences and marathons with everyone."),
    picker));
  body.append(h("div", { class: "grid grid-2" }, silenceCard(data), marathonCard(data.marathons)));
}

// ---- 1. your day, by year -----------------------------------------------------------
function dayCard(years) {
  const measured = years.filter((y) => y.days >= 20); // a year needs enough days to say something
  const latest = measured.reduce((a, b) => (b.last_min > (a ? a.last_min : -1) ? b : a), null);
  const earliest = measured.reduce((a, b) => (b.first_min < (a ? a.first_min : 1e9) ? b : a), null);
  const owl = years.reduce((a, b) => (b.late_share > a.late_share ? b : a));

  const highlights = h("div", { class: "stats", style: { marginBottom: "16px" } },
    latest ? highlight("🦉", latest.year, `latest nights: your last text was usually around ${clock(latest.last_min)}`) : null,
    earliest ? highlight("🐓", earliest.year, `earliest starts: your first text of the day was usually around ${clock(earliest.first_min)}`) : null,
    owl.late_share > 0 ? highlight("🌙", pct(owl.late_share), `of your texts in ${owl.year} were sent between midnight and 5 am`) : null);

  const rows = years.map((y) => {
    const total = y.sent.reduce((a, b) => a + b, 0) || 1;
    const peak = Math.max(1, ...y.sent);
    return h("div", { class: "rhythm-row" },
      h("span", { class: "rhythm-year" }, y.year),
      h("div", { class: "rhythm-cells" }, HOURS.map((hr) => {
        const share = y.sent[hr] / peak;
        return h("span", { class: "rhythm-cell",
          style: { background: y.sent[hr] ? `color-mix(in oklab, var(--heat) ${12 + 88 * share}%, var(--surface-2))` : "var(--surface-2)" },
          on: { pointerenter: (e) => showTip(e, `${y.year}, ${hourLabel(hr)}`, `${fmt(y.sent[hr])} sent (${pct(y.sent[hr] / total)} of the year)`, `${fmt(y.received[hr])} received`),
            pointerleave: hideTip } });
      })),
      h("span", { class: "rhythm-times muted small" },
        y.days ? `${clock(y.first_min)} → ${clock(y.last_min)}` : "too few days"));
  });
  const axis = h("div", { class: "rhythm-row rhythm-axis muted small" }, h("span"),
    h("div", { class: "rhythm-cells" }, HOURS.map((hr) => h("span", {}, hr % 6 === 5 ? hourLabel(hr).replace(" ", "") : ""))),
    h("span", { class: "rhythm-times" }, "first → last"));

  return card("Night owl or early bird?", `${years.length} years`,
    highlights,
    h("div", { class: "rhythm-grid", role: "img", "aria-label": "Your messages by hour of the day, one row per year" }, axis, ...rows),
    h("p", { class: "muted small" },
      "Each row is a year of your own texts, from 5 am on the left to 4 am on the right; darker means more of that year's texts. ",
      "On the right, your typical first and last text of the day (the median over days you sent at least 3). A night runs until 5 am, so a last text at 1 am counts as late, not early."));
}

function highlight(emoji, value, label) {
  return h("div", { class: "stat" }, h("div", { class: "stat-emoji", "aria-hidden": "true" }, emoji),
    h("div", { class: "stat-value" }, value), h("div", { class: "stat-label" }, label));
}

// ---- 2. long silences ------------------------------------------------------------------
function silenceCard(data) {
  if (!data.silences.length) {
    return card("Longest silences", null, h("p", { class: "muted" }, "No silences of 30 days or more here."));
  }
  const share = data.silence_count ? data.silences_broken_by_me / data.silence_count : 0;
  return card("Longest silences", `${fmt(data.silence_count)} of 30+ days`,
    h("p", { class: "small" }, `You broke ${pct(share)} of them; they broke the rest.`),
    h("div", { class: "board" }, data.silences.map((s) => h("a", { class: "board-row silence-row", href: link(`/c/${s.conv_id}`, { month: monthOf(s.end_ts) }) },
      avatar(s),
      h("div", {},
        h("div", { class: "board-name" }, s.title),
        h("div", { class: "muted small" }, `${date(s.start_ts)} → ${date(s.end_ts)}`),
        h("div", { class: "small" }, s.broken_by_me ? "🙋 You broke it" : "📨 They broke it",
          " · ", s.week_after > 1 ? `${fmt(s.week_after)} messages that week` : "then quiet again")),
      h("span", { class: "silence-days" }, fmt(s.days), h("span", { class: "muted small" }, " days"))))),
    h("p", { class: "muted small" }, "Only one-on-one conversations with at least 100 messages. Open one to read how it picked back up."));
}

// ---- 3. marathons ------------------------------------------------------------------------
function marathonCard(marathons) {
  if (!marathons.length) return card("Marathons", null, h("p", { class: "muted" }, "No marathons here."));
  const max = marathons[0].messages;
  return card("Marathons", "no 20-minute break",
    h("div", { class: "board" }, marathons.map((m, i) => h("a", { class: "board-row marathon-row", href: link(`/c/${m.conv_id}`, { month: monthOf(m.start_ts) }) },
      h("span", { class: "board-rank" }, i + 1),
      avatar(m),
      h("div", {},
        h("div", { class: "board-name" }, m.title),
        h("div", { class: "muted small" }, `${date(m.start_ts, { weekday: "short", year: "numeric", month: "short", day: "numeric" })} · ${span(m.end_ts - m.start_ts)}`),
        h("span", { class: "board-bar", "aria-hidden": "true" },
          h("span", { class: "bg-sent", style: { width: `${(100 * m.mine) / max}%` } }),
          h("span", { class: "bg-received", style: { width: `${(100 * (m.messages - m.mine)) / max}%` } }))),
      h("span", { class: "board-val" }, fmt(m.messages))))),
    h("p", { class: "muted small" }, "Your longest runs of back-and-forth, by messages, with no pause of 20 minutes or more. Bars show you and them."));
}
