// Pieces several Explore tabs share: one day (who you talked to, its threads, month
// summaries and windows), and one window (a stretch of conversation from the index).
// Window text comes from the local API and stays in this page.

import { avatar, date, fmt, h, link, monthLabel, monthOf, toneEmoji } from "../../dom.js";
import { bubbles } from "../search.js";

/** Who you talked to that day, as chips linking to each conversation on that month. */
export function peopleChips(detail) {
  return h("div", { class: "chips" }, detail.people.map((p) =>
    h("a", { class: "chip day-person", href: link(`/c/${p.conv_id}`, { month: detail.day.slice(0, 7) }) },
      avatar(p), p.title, h("small", {}, fmt(p.messages)))));
}

/** Threads, month summaries and windows of one day, whichever exist. */
export function dayNotes(detail, myName, { windowsShown = 1 } = {}) {
  const parts = [];
  if (detail.threads.length) {
    parts.push(h("div", { class: "day-threads" }, detail.threads.map((t) => h("div", { class: "thread" },
      h("strong", {}, t.title), " ",
      h("span", { class: "muted small" }, `with ${t.conversation} · ${fmt(t.messages)} messages`),
      h("p", { class: "small" }, t.summary)))));
  }
  if (detail.months.length) {
    parts.push(h("details", { class: "day-months" },
      h("summary", { class: "small muted" }, `What ${monthLabel(detail.day.slice(0, 7), "long")} was about`),
      detail.months.map((m) => h("p", { class: "small" },
        h("span", { "aria-hidden": "true" }, `${toneEmoji(m.tone)} `),
        h("a", { href: link(`/c/${m.conv_id}`, { month: m.period }) }, m.title), ": ", m.summary))));
  }
  if (detail.windows.length) {
    const shown = detail.windows.slice(0, windowsShown).map((w) => windowCard(w, myName));
    const rest = detail.windows.slice(windowsShown);
    parts.push(h("div", { class: "stack" }, shown,
      rest.length ? h("details", {}, h("summary", { class: "small muted" }, `${rest.length} more from that day`),
        h("div", { class: "stack" }, rest.map((w) => windowCard(w, myName)))) : null));
  }
  return parts;
}

/** One window as chat bubbles, with where and when it happened. `actions` go in the header. */
export function windowCard(win, myName, actions = null) {
  return h("article", { class: "window" },
    h("div", { class: "spread window-head" },
      h("div", { class: "row", style: { gap: "8px", flexWrap: "nowrap" } },
        avatar({ conv_id: win.conv_id, kind: "direct", title: win.conversation }),
        h("div", {},
          h("strong", {}, win.conversation),
          h("div", { class: "muted small" },
            `${date(win.start_ts, { weekday: "short", year: "numeric", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })} · ${win.messages} messages`))),
      h("div", { class: "row" }, actions,
        h("a", { class: "chip", href: link(`/c/${win.conv_id}`, { month: monthOf(win.start_ts) }) }, "Open →"))),
    bubbles(win.text, myName));
}
