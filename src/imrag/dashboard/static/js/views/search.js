// Search: find the conversation windows closest to what you type, shown as chat bubbles,
// each linking to that conversation and month. Needs the local embedding model.

import * as api from "../api.js";
import { avatar, date, h, link, monthOf } from "../dom.js";
import { apiProblem, notice, spinner } from "../ui.js";

const EXAMPLES = ["dinner plans", "birthday", "flight", "the dog", "rent", "movie night"];

export async function render(main, { params, isCurrent }) {
  const info = await api.overview();
  const q = params.get("q") || "";
  const input = h("input", { class: "input", type: "search", name: "q", value: q, placeholder: "Search your messages…", "aria-label": "Search", autocomplete: "off" });
  const go = (text) => { if (text.trim()) location.hash = link("/search", { q: text.trim() }); };
  const results = h("div", { class: "stack section", "aria-live": "polite" });

  main.append(
    h("h1", {}, "Search"),
    h("p", { class: "lede" }, "Finds the stretches of conversation closest in meaning to what you type, not just exact words."),
    h("form", { class: "searchbar", on: { submit: (e) => { e.preventDefault(); go(input.value); } } },
      input, h("button", { class: "btn", type: "submit" }, "🔎 Search")),
    h("div", { class: "chips", style: { marginTop: "12px" } },
      h("span", { class: "muted small" }, "Try:"),
      EXAMPLES.map((x) => h("button", { class: "chip", type: "button", on: { click: () => go(x) } }, x))),
    results,
  );
  if (!q) { input.focus(); return; }

  results.append(spinner("Searching…"));
  let hits;
  try {
    hits = await api.get("search", { q, k: 12 });
  } catch (err) {
    if (!isCurrent()) return;
    results.replaceChildren(apiProblem(err));
    return;
  }
  if (!isCurrent()) return;
  if (!hits.length) {
    results.replaceChildren(notice("🫥", "Nothing close", "Try different words, a name, or a rough date like \"last summer\"."));
    return;
  }
  const conversations = await api.allConversations();
  const byId = new Map(conversations.map((c) => [c.conv_id, c]));
  results.replaceChildren(
    h("p", { class: "muted small" }, `${hits.length} best matches, closest first.`),
    ...hits.map((hit, i) => hitCard(hit, byId.get(hit.conv_id), info.my_name, i)));
}

function hitCard(hit, conv, myName, i) {
  const month = monthOf(hit.start_ts);
  const who = conv || { conv_id: hit.conv_id, title: hit.conversation, kind: "direct" };
  const el = h("article", { class: "card" },
    h("div", { class: "spread", style: { marginBottom: "10px" } },
      h("div", { class: "row" }, avatar(who),
        h("div", {},
          h("strong", {}, hit.conversation),
          h("div", { class: "hit-head" }, `${date(hit.start_ts, { weekday: "short", year: "numeric", month: "short", day: "numeric" })} · ${hit.messages} messages`))),
      h("a", { class: "chip", href: link(`/c/${hit.conv_id}`, { month }) }, "Open in conversation →")),
    bubbles(hit.text, myName));
  el.style.animationDelay = `${i * 50}ms`;
  return el;
}

/**
 * Search windows are plain text: a header line, then one "Sender: text" line per message.
 * Turn them into bubbles; your own lines go on the right.
 */
export function bubbles(text, myName) {
  const lines = text.split("\n");
  if (lines.length && /^(Chat with |Group chat: )/.test(lines[0])) lines.shift(); // the header line
  const messages = [];
  for (const line of lines) {
    const m = /^([^:]{1,60}): (.*)$/.exec(line);
    if (m) messages.push({ sender: m[1], text: m[2] });
    else if (messages.length) messages.at(-1).text += `\n${line}`;
    else messages.push({ sender: "", text: line });
  }
  const out = h("div", { class: "bubbles" });
  let lastSender = null;
  for (const msg of messages) {
    const mine = msg.sender === myName;
    if (msg.sender !== lastSender && !mine && msg.sender) out.append(h("div", { class: "bubble-who" }, msg.sender));
    out.append(h("div", { class: mine ? "bubble me" : "bubble" }, withMedia(msg.text)));
    lastSender = msg.sender;
  }
  return out;
}

// "[photo: a red door]", "[video]", "[voice message: see you at 7]", "[2 photos]": what the
// windows say about attachments, including what a photo shows or a voice message says.
const MEDIA = /\[(photo|video|voice message|audio message|\d+ (?:photos|videos|audio messages))(?:: ([^\]]*))?\]/g;
const MEDIA_ICON = { photo: "📷", video: "🎬", voice: "🎙️", audio: "🎙️" };

/** Message text with its attachment markers shown as small media chips. */
export function withMedia(text) {
  const out = [];
  let last = 0;
  for (const m of text.matchAll(MEDIA)) {
    if (m.index > last) out.push(text.slice(last, m.index));
    const label = m[1];
    const icon = MEDIA_ICON[label.replace(/^\d+ /, "").split(" ")[0].replace(/s$/, "")] || "📎";
    out.push(h("span", { class: "media-chip", title: m[2] ? `${label}, as read by a local model` : label },
      h("span", { "aria-hidden": "true" }, icon), " ",
      m[2] ? h("span", { class: "media-caption" }, m[2]) : h("span", { class: "muted" }, label)));
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}
