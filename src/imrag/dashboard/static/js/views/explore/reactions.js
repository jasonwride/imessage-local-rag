// Reactions: who taps back on your messages the most, and your greatest hits.
// The greatest hits show message text: it comes from the local API and stays in this page.

import * as api from "../../api.js";
import { avatar, compact, dateTime, fmt, h, link, monthOf, pct } from "../../dom.js";
import { card, notice, segmented, stat } from "../../ui.js";

const LABEL_EMOJI = { love: "❤️", like: "👍", dislike: "👎", laugh: "😂", emphasize: "‼️", question: "❓", sticker: "🏷️" };
const labelEmoji = (label) => LABEL_EMOJI[label] || label; // an emoji tapback's label is the emoji itself
const MIN_FOR_RATE = 50; // of your messages, before a reaction rate means much

export async function render(body, { isCurrent }) {
  const data = await api.get("explore/reactions", { people: 100, messages: 40 });
  if (!isCurrent()) return;
  if (!data.reactions_received) {
    body.append(notice("🫥", "No tapbacks on your messages yet",
      ["Or the tables need a rebuild: ", h("code", {}, ".venv/bin/imrag dashboard build"), " in the macOS Terminal."]));
    return;
  }

  body.append(h("div", { class: "stats" },
    stat("💖", data.reactions_received, "tapbacks on your messages"),
    stat("👆", data.reactions_given, "tapbacks you gave"),
    stat("🎯", data.my_messages_reacted, `of your messages got one (${pct(data.my_messages_reacted, data.my_messages)})`)));

  const maxLabel = Math.max(...Object.values(data.labels));
  body.append(h("div", { class: "grid grid-2 section" },
    card("What you get", "tapbacks on your messages, by kind",
      h("div", { class: "board" }, Object.entries(data.labels).slice(0, 10).map(([label, n], i) =>
        h("div", { class: "board-row" },
          h("span", { class: "board-rank", style: { fontSize: "20px" }, "aria-hidden": "true" }, labelEmoji(label)),
          h("span", { class: "board-name" }, LABEL_EMOJI[label] ? label : "emoji"),
          h("span", { class: "board-bar", "aria-hidden": "true" },
            h("span", { class: "bg-heat", style: { width: `${(100 * n) / maxLabel}%`, animationDelay: `${i * 50}ms` } })),
          h("span", { class: "board-val" }, fmt(n)))))),
    fansCard(data.people)));

  body.append(h("div", { class: "section" }, hitsCard(data.top_messages)));
}

function fansCard(people) {
  const list = h("div", { class: "board" });
  const draw = (sort) => {
    const rows = sort === "count" ? people
      : people.filter((p) => p.my_messages >= MIN_FOR_RATE).sort((a, b) => rate(b) - rate(a));
    list.replaceChildren(...rows.slice(0, 12).map((p, i) => {
      const top = Object.entries(p.labels).slice(0, 3).map(([l, n]) => `${labelEmoji(l)} ${fmt(n)}`).join("  ");
      return h(p.conv_id ? "a" : "div", { class: "board-row fan", href: p.conv_id ? link(`/c/${p.conv_id}`) : null },
        h("span", { class: "board-rank" }, i + 1),
        h("span", { class: "board-name" }, h("span", { class: "row", style: { gap: "8px", flexWrap: "nowrap" } },
          avatar({ conv_id: p.conv_id || p.person_id, kind: "direct", title: p.name }), p.name)),
        h("span", { class: "muted small" }, top),
        h("span", { class: "board-val" }, sort === "count" ? compact(p.reactions) : `1 in ${Math.max(1, Math.round(1 / rate(p)))}`));
    }));
    if (!rows.length) list.append(h("p", { class: "muted" }, `Nobody has seen ${MIN_FOR_RATE}+ of your messages yet.`));
  };
  draw("count");
  return card("Your biggest fans", segmented([["count", "Most tapbacks"], ["rate", "Most generous"]], "count", draw, "Rank by"),
    list,
    h("p", { class: "muted small" }, `"Most generous" is tapbacks per message of yours they could see (people who saw ${MIN_FOR_RATE}+).`));
}
const rate = (p) => p.reactions / Math.max(1, p.my_messages);

function hitsCard(messages) {
  if (!messages.length) return card("Your greatest hits", null, notice("🎤", "No reacted messages yet", ""));
  return card("Your greatest hits", "your most-reacted messages",
    h("div", { class: "hits" }, messages.map((m) => h("div", { class: "hit" },
      h("div", { class: "bubbles" },
        h("div", { class: "bubble me" }, m.text || `📎 ${m.attachment_kinds || "attachment"}`),
        h("div", { class: "hit-tapbacks" }, Object.entries(m.labels).map(([l, n]) =>
          h("span", { class: "tapback" }, labelEmoji(l), n > 1 ? h("small", {}, ` ${n}`) : null)))),
      h("div", { class: "hit-head" },
        h("a", { href: link(`/c/${m.conv_id}`, { month: monthOf(m.ts) }) }, m.conversation),
        ` · ${dateTime(m.ts)} · ${m.reactions} ${m.reactions === 1 ? "reaction" : "reactions"}`)))),
    h("p", { class: "muted small" }, "Message text comes from your Mac and stays in this page."));
}
