// Biggest days ever: your days with the most messages, overall or with one person.
// Open a day to see who it was with, what it was about, and its busiest windows.
//   #/explore/biggest-days?conv=12

import * as api from "../../api.js";
import { avatar, dayLabel, fmt, h, link } from "../../dom.js";
import { card, notice, spinner } from "../../ui.js";
import { dayNotes, peopleChips } from "./day-parts.js";

export async function render(body, { params, isCurrent }) {
  const conv = params.get("conv") ? Number(params.get("conv")) : null;
  const [info, conversations, days] = await Promise.all([
    api.overview(), api.allConversations(), api.get("explore/biggest-days", { limit: 25, conv_id: conv }),
  ]);
  if (!isCurrent()) return;

  const picker = h("select", { class: "select", "aria-label": "Whose biggest days",
    on: { change: (e) => { location.hash = link("/explore/biggest-days", { conv: e.target.value }); } } },
    h("option", { value: "" }, "Everyone"),
    conversations.slice(0, 60).map((c) => h("option", { value: c.conv_id, selected: c.conv_id === conv }, c.title)));
  body.append(h("div", { class: "spread", style: { marginBottom: "14px" } },
    h("p", { class: "muted small", style: { margin: 0 } }, conv ? "The days you texted this conversation the most." : "The days you texted the most, all conversations together."),
    picker));
  if (!days.length) {
    body.append(notice("🫥", "No days yet", "No messages here."));
    return;
  }

  const max = days[0].ranked_messages;
  body.append(card("Your biggest days", `top ${days.length}`,
    h("div", { class: "big-days" }, days.map((d) => dayRow(d, max, info.my_name)))),
  h("p", { class: "muted small" }, "Open a day to see what it was about and read its busiest stretches."));
}

function dayRow(d, max, myName) {
  const notes = h("div", { class: "big-day-body" });
  let loaded = false;
  const row = h("details", { class: "person-row big-day", on: { toggle: async () => {
    if (!row.open || loaded) return;
    loaded = true;
    notes.replaceChildren(peopleChips(d), spinner("Fetching the day…"));
    try {
      const full = await api.get("explore/day", { day: d.day, windows: 4 });
      notes.replaceChildren(peopleChips(full), ...dayNotes(full, myName, { windowsShown: 2 }));
    } catch {
      notes.replaceChildren(peopleChips(d), ...dayNotes(d, myName));
    }
  } } },
  h("summary", {},
    h("span", { class: "board-rank" }, d.rank),
    h("span", { class: "big-day-date" }, dayLabel(d.day)),
    h("span", { class: "board-bar", "aria-hidden": "true" },
      h("span", { class: "bg-sent", style: { width: `${(100 * d.sent) / max}%` } }),
      h("span", { class: "bg-received", style: { width: `${(100 * d.received) / max}%` } })),
    h("span", { class: "board-val" }, fmt(d.ranked_messages)),
    h("span", { class: "big-day-faces", "aria-label": d.people.map((p) => p.title).join(", ") },
      d.people.slice(0, 3).map((p) => avatar(p)))),
  notes);
  return row;
}
