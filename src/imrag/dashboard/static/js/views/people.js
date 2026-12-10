// People: every conversation as a card you can filter, sort and click into.

import * as api from "../api.js";
import { balanceBar } from "../charts.js";
import { avatar, date, fmt, h, link, pct, stagger, topicEmoji } from "../dom.js";
import { segmented } from "../ui.js";

const PAGE = 48;

export async function render(main, { isCurrent }) {
  const conversations = await api.allConversations();
  if (!isCurrent()) return;

  const state = { q: "", kind: "all", sort: "messages", shown: PAGE };
  const grid = h("div", { class: "people" });
  const count = h("p", { class: "muted small" });
  const more = h("button", { class: "btn btn-ghost", type: "button", on: { click: () => { state.shown += PAGE; draw(); } } }, "Show more");

  const sorters = {
    messages: (a, b) => b.messages - a.messages,
    recent: (a, b) => b.last_ts - a.last_ts,
    streak: (a, b) => b.longest_streak - a.longest_streak,
    name: (a, b) => a.title.localeCompare(b.title),
  };

  function draw() {
    const q = state.q.trim().toLowerCase();
    const list = conversations
      .filter((c) => state.kind === "all" || c.kind === state.kind)
      .filter((c) => !q || c.title.toLowerCase().includes(q) || c.members.some((m) => m.toLowerCase().includes(q)))
      .sort(sorters[state.sort]);
    count.textContent = `${fmt(list.length)} of ${fmt(conversations.length)} conversations`;
    grid.replaceChildren(...stagger(list.slice(0, state.shown).map(personCard), 25));
    if (!list.length) grid.append(h("p", { class: "muted" }, "Nobody matches that."));
    more.hidden = list.length <= state.shown;
  }

  main.append(
    h("h1", {}, "Your people"),
    h("p", { class: "lede" }, "Everyone you text, one card each. Blue is you, orange is them. Click a card for the full story."),
    h("div", { class: "stack" },
      h("input", { class: "input", type: "search", placeholder: "Find someone…", "aria-label": "Filter by name",
        on: { input: (e) => { state.q = e.target.value; state.shown = PAGE; draw(); } } }),
      h("div", { class: "spread" },
        segmented([["all", "Everyone"], ["direct", "1-on-1"], ["group", "Groups"]], "all", (v) => { state.kind = v; state.shown = PAGE; draw(); }, "Kind"),
        segmented([["messages", "Most messages"], ["recent", "Recent"], ["streak", "Streaks"], ["name", "A–Z"]], "messages", (v) => { state.sort = v; draw(); }, "Sort")),
      count, grid, h("div", { class: "row" }, more)),
  );
  if (conversations.length >= 500) {
    main.append(h("p", { class: "muted small" }, "Showing your 500 busiest conversations."));
  }
  draw();
}

function personCard(c) {
  const topics = c.top_topics.slice(0, 2);
  return h("a", { class: "person", href: link(`/c/${c.conv_id}`) },
    h("div", { class: "row" }, avatar(c),
      h("div", { style: { minWidth: "0", flex: "1" } },
        h("div", { class: "person-name" }, c.title),
        h("div", { class: "person-meta" }, `${fmt(c.messages)} messages · ${c.kind === "group" ? `group of ${c.members.length + 1}` : `since ${date(c.first_ts, { month: "short", year: "numeric" })}`}`))),
    balanceBar(c.sent, c.received),
    h("div", { class: "spread small muted" },
      h("span", {}, `you ${pct(c.sent, c.messages)}`),
      h("span", {}, `🔥 ${c.longest_streak}d`),
      h("span", {}, `last ${date(c.last_ts, { month: "short", day: "numeric", year: "2-digit" })}`)),
    topics.length ? h("div", { class: "chips", style: { marginTop: "10px" } },
      topics.map((t) => h("span", { class: "chip" }, topicEmoji(t.topic), " ", t.topic))) : null);
}
