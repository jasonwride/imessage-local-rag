// Words and emoji: your words by year, and each person's signature words.
// "Distinctive" means used much more there than elsewhere (a log-odds z-score; see
// src/imrag/dashboard/words.py). The words come from the local API and stay in this page.

import * as api from "../../api.js";
import { avatar, compact, fmt, h, link } from "../../dom.js";
import { card, notice } from "../../ui.js";

const PEOPLE_SHOWN = 12; // person cards before "Show everyone"

export async function render(body, { isCurrent }) {
  const data = await api.get("explore/words", { top: 15, people: 200 });
  if (!isCurrent()) return;
  if (!data.me) {
    body.append(notice("🔤", "No words yet",
      ["Or the tables need a rebuild: ", h("code", {}, ".venv/bin/imrag dashboard build"), " in the macOS Terminal."]));
    return;
  }

  body.append(h("div", { class: "grid grid-2" },
    card("Your favourite emoji", `${compact(data.me.emoji)} emoji in ${compact(data.me.messages)} texts`,
      emojiRow(data.me.top_emoji, 10, true)),
    card("Words that are more you", "than the people who text you",
      cloud(data.me.distinctive_words, "Nothing stands out: you sound like everyone else."))));

  if (data.years.length) {
    body.append(h("div", { class: "section" },
      h("h2", {}, "Your words, year by year"),
      h("p", { class: "muted small" }, "Each year against all your other years: the words and emoji that were new or unusually common then."),
      h("div", { class: "grid grid-3" }, [...data.years].reverse().map((y) =>
        card(y.title, `${compact(y.words)} words`,
          emojiRow(y.top_emoji, 6),
          cloud(y.distinctive_words, "Nothing unusual: a typical year."),
          y.distinctive_emoji.length
            ? h("p", { class: "small muted", style: { marginBottom: 0 } }, "Emoji of the year: ",
              y.distinctive_emoji.slice(0, 5).map((t) => h("span", { class: "emoji-inline", title: tip(t) }, t.token)))
            : null)))));
  }

  if (data.people.length) {
    const grid = h("div", { class: "grid grid-3" });
    const more = h("button", { type: "button", class: "btn btn-ghost" }, `Show all ${data.people.length}`);
    const draw = (all) => {
      grid.replaceChildren(...(all ? data.people : data.people.slice(0, PEOPLE_SHOWN)).map(personCard));
      more.hidden = all || data.people.length <= PEOPLE_SHOWN;
    };
    more.addEventListener("click", () => draw(true));
    draw(false);
    body.append(h("div", { class: "section" },
      h("h2", {}, "Everyone's signature"),
      h("p", { class: "muted small" }, "What each person writes to you, one-on-one, against what everyone else writes to you. People with 500+ words."),
      grid, h("div", { class: "row", style: { justifyContent: "center", marginTop: "12px" } }, more)));
  }
}

function personCard(p) {
  return h("section", { class: "card" },
    h("a", { class: "card-head row", href: link(`/c/${p.conv_id}`), style: { gap: "10px", flexWrap: "nowrap" } },
      avatar({ conv_id: p.conv_id, kind: "direct", title: p.title }),
      h("h2", { class: "person-name" }, p.title),
      h("span", { class: "card-sub" }, `${fmt(p.messages)} texts`)),
    emojiRow(p.top_emoji, 6),
    cloud(p.distinctive_words.slice(0, 12), "Nothing stands out yet."));
}

/** The most-used emoji, biggest first, each with its count. */
function emojiRow(tokens, n, big = false) {
  if (!tokens.length) return h("p", { class: "muted small" }, "No emoji.");
  return h("div", { class: big ? "emoji-row big" : "emoji-row" }, tokens.slice(0, n).map((t) =>
    h("span", { class: "emoji-count", title: `${fmt(t.n)} times` }, t.token, h("small", {}, compact(t.n)))));
}

/** Words sized by how distinctive they are. */
function cloud(tokens, empty) {
  if (!tokens.length) return h("p", { class: "muted small" }, empty);
  const zs = tokens.map((t) => t.z);
  const lo = Math.min(...zs);
  const span = Math.max(...zs) - lo || 1;
  return h("p", { class: "word-cloud" }, tokens.map((t, i) => h("span", {
    title: tip(t),
    style: { fontSize: `${13 + (11 * (t.z - lo)) / span}px`, animationDelay: `${i * 30}ms` },
  }, t.token)));
}

const tip = (t) => `${fmt(t.n)} times · ${t.z.toFixed(1)} on the distinctiveness scale`;
