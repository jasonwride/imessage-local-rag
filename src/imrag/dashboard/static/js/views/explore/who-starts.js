// Who starts: after a silence, who texts first? And who sends a second text before getting a reply?

import * as api from "../../api.js";
import { balanceBar, sentReceivedLegend } from "../../charts.js";
import { avatar, fmt, h, link, pct } from "../../dom.js";
import { card, notice, segmented, stat } from "../../ui.js";

const MIN_FOR_AWARDS = 20; // conversations, so one lucky week can't win an award

export async function render(body, { isCurrent }) {
  const data = await api.get("explore/who-starts", { min_starts: 5, limit: 200 });
  if (!isCurrent()) return;
  if (!data.overall.length) {
    body.append(notice("🧱", "Nothing to show yet", ["Rebuild the tables with ", h("code", {}, ".venv/bin/imrag dashboard build"), " in the macOS Terminal, then reload."]));
    return;
  }
  const sum = (key) => data.overall.reduce((a, y) => a + y[key], 0);
  const mine = sum("my_starts"), theirs = sum("their_starts");

  body.append(h("div", { class: "stats" },
    stat("🙋", mine, "conversations you started"),
    stat("📲", theirs, "they started"),
    stat("🔁", sum("my_double_texts"), "double texts by you"),
    stat("📨", sum("their_double_texts"), "double texts to you")));

  body.append(h("div", { class: "grid grid-2 section" },
    card("Who texts first, year by year", `you start ${pct(mine, mine + theirs)} overall`,
      sentReceivedLegend("They started", "You started"),
      h("div", { class: "yearbars", style: { marginTop: "10px" } }, data.overall.map((y) => yearRow(y))),
      h("p", { class: "muted small" }, "A conversation starts with the first message after at least 6 hours of silence. One-on-one chats only.")),
    awardsCard(data.people)));

  const list = h("div", { class: "board" });
  const sorters = {
    starts: (a, b) => total(b) - total(a),
    you: (a, b) => share(b) - share(a) || total(b) - total(a),
    them: (a, b) => share(a) - share(b) || total(b) - total(a),
    double: (a, b) => (b.my_double_texts + b.their_double_texts) - (a.my_double_texts + a.their_double_texts),
  };
  const draw = (sort) => list.replaceChildren(...[...data.people].sort(sorters[sort]).map(personRow));
  body.append(h("div", { class: "section" }, card("Person by person", "click a name for their years",
    h("div", { class: "spread", style: { marginBottom: "10px" } },
      segmented([["starts", "Most conversations"], ["you", "You text first"], ["them", "They text first"], ["double", "Most double texts"]], "starts", draw, "Sort"),
      sentReceivedLegend("They started", "You started")),
    list,
    h("p", { class: "muted small" }, "A double text is a message sent at least 30 minutes after your own last one, with no reply in between. People with fewer than 5 conversations are left out."))));
  draw("starts");
}

const times = (n) => (n === 1 ? "once" : `${fmt(n)} times`);
const total = (p) => p.my_starts + p.their_starts;
const share = (p) => p.my_starts / Math.max(1, total(p));

function yearRow(y) {
  return h("div", { class: "yearbar" },
    h("span", { class: "yearbar-label" }, y.year),
    balanceBar(y.my_starts, y.their_starts),
    h("span", { class: "yearbar-val" }, `${pct(y.my_starts, y.my_starts + y.their_starts)} you`));
}

function personRow(p) {
  return h("details", { class: "person-row" },
    h("summary", {},
      avatar({ conv_id: p.conv_id, kind: "direct", title: p.title }),
      h("span", { class: "board-name" }, p.title),
      balanceBar(p.my_starts, p.their_starts),
      h("span", { class: "board-val" }, `${pct(p.my_starts, total(p))} you`),
      h("span", { class: "muted small" }, `🔁 ${fmt(p.my_double_texts)} · ${fmt(p.their_double_texts)}`)),
    h("div", { class: "person-years" },
      h("div", { class: "yearbars" }, p.years.map((y) => yearRow(y))),
      h("p", { class: "small muted" },
        `${fmt(total(p))} conversations. You double-texted ${times(p.my_double_texts)}, ${p.title.split(" ")[0]} ${times(p.their_double_texts)}. `,
        h("a", { href: link(`/c/${p.conv_id}`) }, "Open the conversation →"))));
}

function awardsCard(people) {
  const eligible = people.filter((p) => total(p) >= MIN_FOR_AWARDS);
  if (!eligible.length) return card("Awards", null, notice("🏁", "Not enough conversations yet", `Awards need people with at least ${MIN_FOR_AWARDS} conversations.`));
  const best = (score) => eligible.reduce((a, b) => (score(b) > score(a) ? b : a));
  const perMsg = (n, p) => n / Math.max(1, p.messages);
  const awards = [
    ["📲", "Always texts you first", best((p) => 1 - share(p)), (p) => `starts ${pct(p.their_starts, total(p))} of your conversations`],
    ["🙋", "You always text first", best(share), (p) => `you start ${pct(p.my_starts, total(p))} of the time`],
    ["📨", "Double-text champion", best((p) => perMsg(p.their_double_texts, p)), (p) => `${fmt(p.their_double_texts)} double texts to you`],
    ["🔁", "Who you double-text most", best((p) => perMsg(p.my_double_texts, p)), (p) => `${fmt(p.my_double_texts)} double texts from you`],
  ];
  return card("Awards", `among people with ${MIN_FOR_AWARDS}+ conversations`,
    h("div", { class: "awards" }, awards.map(([emoji, title, p, why]) =>
      h("a", { class: "award", href: link(`/c/${p.conv_id}`) },
        h("div", { class: "award-emoji", "aria-hidden": "true" }, emoji),
        h("div", { class: "award-title" }, title),
        h("div", { class: "award-who" }, p.title),
        h("div", { class: "award-why" }, why(p))))),
    h("p", { class: "muted small" }, "Double-text awards are per message, so busy chats don't win just by being busy."));
}
