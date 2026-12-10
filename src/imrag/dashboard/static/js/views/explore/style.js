// Style: how you and the people you text actually type. Your own style year by year, then
// leaderboards: paragraph writers, rapid-fire texters, question askers, photo senders and more.
//   #/explore/style

import * as api from "../../api.js";
import { avatar, fmt, h, link } from "../../dom.js";
import { card, notice } from "../../ui.js";

const MIN_TEXTS = 50; // a side needs this many messages before its averages mean much
const TOP = 6;
const pct = (x) => `${Math.round(100 * x)}%`;
const one = (x) => x.toFixed(1);

export async function render(body, { isCurrent }) {
  const data = await api.get("explore/style", { people: 200 });
  if (!isCurrent()) return;
  if (!data.years.length) {
    body.append(notice("🫥", "No messages yet", "Nothing to show here."));
    return;
  }
  body.append(yearsCard(data.years));

  const people = data.people.filter((p) => p.me.messages >= MIN_TEXTS && p.them.messages >= MIN_TEXTS);
  if (!people.length) {
    body.append(notice("🫥", "Not enough to compare yet", "Leaderboards need one-on-one conversations with at least 200 messages."));
    return;
  }
  const boards = [
    board("✍️", "Paragraph writers", "longest messages on average", people, (p) => p.them.avg_chars,
      (p) => `${Math.round(p.them.avg_chars)} chars`, (p) => `you: ${Math.round(p.me.avg_chars)}`),
    board("⚡", "Rapid-fire texters", "most messages in a row before you answer", people, (p) => p.them.per_turn,
      (p) => `${one(p.them.per_turn)} in a row`, (p) => `you: ${one(p.me.per_turn)}`),
    board("❓", "Question askers", "share of their texts with a question mark", people, (p) => p.them.question_share,
      (p) => pct(p.them.question_share), (p) => `you: ${pct(p.me.question_share)}`),
    board("📸", "Photo senders", "photos sent to you", people, (p) => p.them.photos,
      (p) => fmt(p.them.photos), (p) => `you sent ${fmt(p.me.photos)}`),
    board("🔗", "Link sharers", "share of their texts with a link", people, (p) => p.them.link_share,
      (p) => pct(p.them.link_share), (p) => `you: ${pct(p.me.link_share)}`),
    board("🎙️", "Voice notes", "voice messages sent to you", people, (p) => p.them.voice,
      (p) => fmt(p.them.voice), (p) => `you sent ${fmt(p.me.voice)}`),
    board("📝", "Who you write longest to", "your longest messages on average", people, (p) => p.me.avg_chars,
      (p) => `${Math.round(p.me.avg_chars)} chars`, (p) => `them: ${Math.round(p.them.avg_chars)}`),
    board("🪞", "Texting twins", "message length closest to yours, in both directions", people,
      (p) => -Math.abs(Math.log((p.me.avg_chars || 1) / (p.them.avg_chars || 1))),
      (p) => `${Math.round(p.them.avg_chars)} vs ${Math.round(p.me.avg_chars)}`, () => "them vs you"),
  ].filter(Boolean);
  body.append(h("div", { class: "grid grid-2 section" }, boards),
    h("p", { class: "muted small" },
      `One-on-one conversations with at least 200 messages, and at least ${MIN_TEXTS} from each side. `,
      "“In a row” counts messages before the other person answers (or 6 hours pass)."));
}

function yearsCard(years) {
  const best = (f) => years.filter((y) => y.me.messages >= 200).reduce((a, b) => (!a || f(b) > f(a) ? b : a), null);
  const wordiest = best((y) => y.me.avg_chars);
  const rapid = best((y) => y.me.per_turn);
  const curious = best((y) => y.me.question_share);
  const highlight = (emoji, y, text) => (y ? h("div", { class: "stat" },
    h("div", { class: "stat-emoji", "aria-hidden": "true" }, emoji), h("div", { class: "stat-value" }, y.year),
    h("div", { class: "stat-label" }, text)) : null);

  const cell = (mine, theirs) => h("td", {}, mine, h("div", { class: "muted small" }, theirs));
  return card("Your style, year by year", "you, and others to you",
    h("div", { class: "stats", style: { marginBottom: "16px" } },
      highlight("✍️", wordiest, wordiest && `your wordiest year: ${Math.round(wordiest.me.avg_chars)} characters a message`),
      highlight("⚡", rapid, rapid && `most rapid-fire: ${one(rapid.me.per_turn)} messages in a row`),
      highlight("❓", curious, curious && `most curious: ${pct(curious.me.question_share)} of your texts asked something`)),
    h("div", { class: "chart-scroll" }, h("table", { class: "style-table" },
      h("thead", {}, h("tr", {}, ["Year", "Length", "In a row", "Questions", "Long texts", "Links", "Photos", "Voice"].map((t) => h("th", {}, t)))),
      h("tbody", {}, years.map((y) => h("tr", {},
        h("th", {}, y.year),
        cell(`${Math.round(y.me.avg_chars)}`, `${Math.round(y.them.avg_chars)}`),
        cell(one(y.me.per_turn), one(y.them.per_turn)),
        cell(pct(y.me.question_share), pct(y.them.question_share)),
        cell(pct(y.me.long_share), pct(y.them.long_share)),
        cell(pct(y.me.link_share), pct(y.them.link_share)),
        cell(fmt(y.me.photos), fmt(y.them.photos)),
        cell(fmt(y.me.voice), fmt(y.them.voice))))))),
    h("p", { class: "muted small" }, "Each cell: you on top, everyone texting you below. Length is average characters per text; long texts are 200+ characters."));
}

function board(emoji, title, subtitle, people, score, value, note) {
  const ranked = people.filter((p) => score(p) > -Infinity).sort((a, b) => score(b) - score(a)).slice(0, TOP);
  if (!ranked.length || (score(ranked[0]) <= 0 && title !== "Texting twins")) return null;
  return card(`${emoji} ${title}`, subtitle,
    h("div", { class: "board" }, ranked.map((p, i) => h("a", { class: "board-row style-row", href: link(`/c/${p.conv_id}`) },
      h("span", { class: "board-rank" }, i + 1),
      avatar(p),
      h("span", { class: "board-name" }, p.title),
      h("span", { class: "style-val" }, h("strong", {}, value(p)), h("div", { class: "muted small" }, note(p)))))));
}
