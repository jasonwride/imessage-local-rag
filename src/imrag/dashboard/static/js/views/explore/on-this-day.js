// On this day: what was happening on today's date 1, 2 and 5 years ago (or every year).
//   #/explore/on-this-day?day=2025-06-10&every=1

import * as api from "../../api.js";
import { dayLabel, fmt, h, link } from "../../dom.js";
import { card, segmented } from "../../ui.js";
import { dayNotes, peopleChips } from "./day-parts.js";

export async function render(body, { params, isCurrent }) {
  const every = params.get("every") === "1";
  const go = (changes) => {
    const next = { day: params.get("day"), every: every ? "1" : null, ...changes };
    location.hash = link("/explore/on-this-day", next);
  };

  // First ask with the default years to learn today's date and how far back the messages go.
  const [info, first] = await Promise.all([
    api.overview(),
    api.get("explore/on-this-day", { day: params.get("day"), windows: 3 }),
  ]);
  let data = first;
  if (every && first.first_day) {
    const span = Number(first.day.slice(0, 4)) - Number(first.first_day.slice(0, 4));
    const query = new URLSearchParams({ day: first.day, windows: "3" });
    for (let n = 1; n <= Math.min(span, 30); n++) query.append("years_ago", String(n));
    data = await api.get(`explore/on-this-day?${query}`);
  }
  if (!isCurrent()) return;

  const dateInput = h("input", { class: "input", type: "date", value: data.day, "aria-label": "Day to look back from",
    on: { change: (e) => { if (e.target.value) go({ day: e.target.value }); } } });
  body.append(h("div", { class: "spread", style: { marginBottom: "14px" } },
    h("div", { class: "row" },
      h("button", { type: "button", class: "btn btn-ghost", "aria-label": "Day before", on: { click: () => go({ day: shift(data.day, -1) }) } }, "◀"),
      dateInput,
      h("button", { type: "button", class: "btn btn-ghost", "aria-label": "Day after", on: { click: () => go({ day: shift(data.day, 1) }) } }, "▶"),
      params.get("day") ? h("a", { class: "chip", href: link("/explore/on-this-day", { every: every ? "1" : null }) }, "Today") : null),
    segmented([["0", "1, 2 and 5 years ago"], ["1", "Every year"]], every ? "1" : "0", (v) => go({ every: v === "1" ? "1" : null }), "Which years")));

  const busy = data.moments.filter((m) => m.messages);
  body.append(h("p", { class: "muted small" }, busy.length
    ? `${dayLabel(data.day).replace(/, \d{4}$/, "")} in years past: ${busy.length} of ${data.moments.length} had messages.`
    : "Nothing on this date in those years. Try another day or every year."));
  body.append(h("div", { class: "stack" }, data.moments.map((m) => momentCard(m, info.my_name))));
}

function momentCard(m, myName) {
  const title = m.years_ago === 1 ? "1 year ago" : `${m.years_ago} years ago`;
  if (!m.messages) {
    return card(title, dayLabel(m.day), h("p", { class: "muted small", style: { margin: 0 } }, "A quiet day: no messages."));
  }
  return card(title, `${dayLabel(m.day)} · ${fmt(m.messages)} messages`,
    peopleChips(m),
    h("div", { class: "stack", style: { marginTop: "12px" } }, dayNotes(m, myName)));
}

/** "2025-06-10" moved by `days` days. */
function shift(day, days) {
  const [y, mo, d] = day.split("-").map(Number);
  return new Date(Date.UTC(y, mo - 1, d + days)).toISOString().slice(0, 10);
}
