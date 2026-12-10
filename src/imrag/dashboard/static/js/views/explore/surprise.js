// Surprise me: a random stretch of conversation from anywhere in your history.
// Roll again as often as you like; "Similar moments" follows the thread elsewhere in time.

import * as api from "../../api.js";
import { fmt, h, link, monthLabel, toneEmoji } from "../../dom.js";
import { apiProblem, segmented, spinner } from "../../ui.js";
import { windowCard } from "./day-parts.js";

export async function render(body, { isCurrent }) {
  const info = await api.overview();
  if (!isCurrent()) return;
  let size = null; // null = the API's default: the biggest quarter of windows
  const holder = h("div", { class: "stack" });
  const roll = h("button", { type: "button", class: "btn dice", on: { click: () => draw() } }, "🎲 Surprise me");
  body.append(
    h("div", { class: "spread", style: { marginBottom: "14px" } }, roll,
      segmented([["", "Long chats"], ["1", "Any size"]], "", (v) => { size = v || null; draw(); }, "Window size")),
    holder);

  async function draw() {
    holder.replaceChildren(spinner("Rolling…"));
    roll.classList.remove("rolled");
    void roll.offsetWidth; // restart the dice animation
    roll.classList.add("rolled");
    let win;
    try {
      win = await api.get("explore/surprise", { min_messages: size });
    } catch (err) {
      if (isCurrent()) holder.replaceChildren(apiProblem(err));
      return;
    }
    if (!isCurrent()) return;
    holder.replaceChildren(
      windowCard(win, info.my_name,
        h("a", { class: "chip", href: link("/explore/similar", { chunk: win.chunk_id }) }, "🧲 Similar moments")),
      win.month
        ? h("p", { class: "small" }, h("span", { "aria-hidden": "true" }, `${toneEmoji(win.month.tone)} `),
          h("strong", {}, `${monthLabel(win.month.period, "long")} with ${win.month.title}: `), win.month.summary)
        : null,
      h("p", { class: "muted small" }, `One of ${fmt(win.pool)} stretches with ${win.min_messages}+ messages.`));
  }

  await draw();
}
