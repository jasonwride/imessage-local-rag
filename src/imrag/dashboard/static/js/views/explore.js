// Explore: things to wander through rather than look up. A row of tabs, one per idea;
// each tab is its own file in js/views/explore/ and draws below the tabs.
//   #/explore              the starting page: a tile per tab
//   #/explore/<tab>?...    one tab (each reads its own options from the hash)

import { h, link } from "../dom.js";
import { notice } from "../ui.js";
import * as biggestDays from "./explore/biggest-days.js";
import * as closest from "./explore/closest.js";
import * as map from "./explore/map.js";
import * as onThisDay from "./explore/on-this-day.js";
import * as reactions from "./explore/reactions.js";
import * as replySpeed from "./explore/reply-speed.js";
import * as rhythms from "./explore/rhythms.js";
import * as similar from "./explore/similar.js";
import * as style from "./explore/style.js";
import * as surprise from "./explore/surprise.js";
import * as timelines from "./explore/timelines.js";
import * as whoStarts from "./explore/who-starts.js";
import * as wordTrends from "./explore/word-trends.js";
import * as words from "./explore/words.js";
import * as yearReview from "./explore/year-review.js";

// [slug, emoji, name, one-line pitch, module]
export const TABS = [
  ["year", "🎁", "Year in review", "One year on one page: your people, your biggest day, how you texted, what it was about.", yearReview],
  ["timelines", "📈", "Timelines", "How each relationship rose and fell, and what the big months were about.", timelines],
  ["who-starts", "🙋", "Who starts", "After a silence, who texts first? And who double-texts?", whoStarts],
  ["reply-speed", "⚡", "Reply speed", "Are you getting faster or slower at replying? And who answers you quickest?", replySpeed],
  ["rhythms", "🦉", "Rhythms", "Night owl or early bird, year by year. Your longest silences, and your marathon chats.", rhythms],
  ["style", "✍️", "Style", "Who writes paragraphs, who fires off ten texts in a row, who asks the most questions. And your style by year.", style],
  ["closest", "🏆", "Closest by year", "Your top people each year: who rose, who faded.", closest],
  ["reactions", "💖", "Reactions", "Who taps back on your texts the most, and your greatest hits.", reactions],
  ["words", "🔤", "Words & emoji", "Your words of each year, and everyone's signature words and emoji.", words],
  ["word-trend", "📊", "Word trends", "Any word or phrase over the years: when it took off, who uses it with you, who said it first.", wordTrends],
  ["on-this-day", "📅", "On this day", "Today's date 1, 2 and 5 years ago: who you were talking to, and about what.", onThisDay],
  ["biggest-days", "🎆", "Biggest days", "The days you texted the most, ever, and what was going on.", biggestDays],
  ["surprise", "🎲", "Surprise me", "A random stretch of conversation from anywhere in your history.", surprise],
  ["similar", "🧲", "Similar moments", "Pick a moment, find others like it from different times, and keep hopping.", similar],
  ["map", "🗺️", "The map", "Every conversation as dots placed by meaning. Wander, zoom, click to read.", map],
];

export async function render(main, { id, params, isCurrent }) {
  const tab = TABS.find((t) => t[0] === id);
  main.append(
    h("h1", {}, "Explore"),
    h("p", { class: "lede" }, "No questions needed. Poke around your texting history and see what turns up."),
    h("nav", { class: "tabs", "aria-label": "Explore" }, TABS.map(([slug, emoji, name]) =>
      h("a", { class: "tab", href: link(`/explore/${slug}`), "aria-current": slug === id ? "page" : null },
        h("span", { "aria-hidden": "true" }, emoji), " ", name))),
  );
  // On a phone the tabs are one sideways-scrolling row: bring the current one into view.
  requestAnimationFrame(() => main.querySelector('.tab[aria-current="page"]')?.scrollIntoView({ block: "nearest", inline: "center" }));
  const body = h("div", { class: "section" });
  main.append(body);

  if (!id) {
    body.append(h("div", { class: "awards" }, TABS.map(([slug, emoji, name, pitch]) =>
      h("a", { class: "award", href: link(`/explore/${slug}`) },
        h("div", { class: "award-emoji", "aria-hidden": "true" }, emoji),
        h("div", { class: "award-who" }, name),
        h("div", { class: "award-why" }, pitch)))));
    return;
  }
  if (!tab) {
    body.append(notice("🧭", "Nothing here", "That Explore tab doesn't exist."));
    return;
  }
  await tab[4].render(body, { params, isCurrent });
}
