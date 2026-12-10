// Ask: a question in, a cited answer out (or an honest "not found"). Needs the local models.
// Follow-ups work: the questions and answers of the current thread go along with the next question,
// and the server rewrites it to stand on its own ("and last summer?" -> "Where did ... last summer?").
// Questions and answers stay in this page's memory only: nothing is saved in the browser.

import * as api from "../api.js";
import { avatar, h, link, monthOf } from "../dom.js";
import { apiProblem, notice, spinner } from "../ui.js";
import { withMedia } from "./search.js";

const EXAMPLES = ["What's the gate code?", "When is my friend's birthday?", "Where did we eat last time?", "What's the wifi password?"];
const THINKING = ["Flipping through old threads…", "Reading the receipts…", "Asking the local model…", "Checking who said what…"];
const SENT_TURNS = 3; // earlier exchanges sent with a follow-up

let thread = []; // [{question, result | error}] of the current topic, oldest first
const earlier = []; // finished threads this visit, newest first

/** What the server needs to understand a follow-up: the thread's answered exchanges. */
function historyFor(entries) {
  return entries.filter((e) => e.result).slice(-SENT_TURNS).map((e) => ({
    question: e.result.asked || e.question,
    answer: e.result.status === "not_found" ? "" : e.result.answer,
  }));
}

export async function render(main, { isCurrent }) {
  const info = await api.overview();
  const input = h("input", { class: "input", name: "question", placeholder: "Ask anything about your messages…", "aria-label": "Question", autocomplete: "off", maxlength: 2000 });
  const button = h("button", { class: "btn", type: "submit" }, "🔮 Ask");
  const fresh = h("button", { class: "btn btn-ghost", type: "button", hidden: true, on: { click: newTopic } }, "✨ New topic");
  const current = h("div", { class: "stack section", "aria-live": "polite" });
  const past = h("div", { class: "stack section" });

  function newTopic() {
    if (thread.length) earlier.unshift(thread);
    thread = [];
    drawThread();
    drawPast();
    input.value = "";
    input.placeholder = "Ask anything about your messages…";
    input.focus();
  }

  async function ask(question) {
    question = question.trim();
    if (!question) return;
    button.disabled = true;
    const status = h("span");
    const loader = spinner("");
    loader.lastChild.replaceWith(status);
    let tick = 0;
    status.textContent = THINKING[0];
    const timer = setInterval(() => { status.textContent = THINKING[++tick % THINKING.length]; }, 1600);
    await drawThread(h("div", { class: "stack" }, h("div", { class: "bubbles" }, h("div", { class: "bubble me", style: { alignSelf: "flex-end" } }, question)), loader));
    let entry;
    try {
      entry = { question, result: await api.post("ask", { question, history: historyFor(thread) }) };
    } catch (err) {
      entry = { question, error: err };
    } finally {
      clearInterval(timer);
      button.disabled = false;
    }
    if (!isCurrent()) return;
    thread.push(entry);
    input.value = "";
    await drawThread();
    input.focus();
  }

  async function drawThread(pending = null) {
    const boxes = [];
    for (const [i, entry] of thread.entries()) boxes.push(await exchange(entry, info.my_name, i < thread.length - 1));
    current.replaceChildren(...boxes, ...(pending ? [pending] : []));
    fresh.hidden = !thread.length;
    input.placeholder = thread.length ? "Ask a follow-up, like “and before that?”…" : "Ask anything about your messages…";
  }

  async function drawPast() {
    const older = earlier.slice(0, 5);
    past.replaceChildren(...(older.length ? [h("h2", {}, "Earlier this visit")] : []));
    for (const entries of older) {
      for (const entry of entries) past.append(await exchange(entry, info.my_name, true));
    }
  }

  main.append(
    h("h1", {}, "Ask your messages"),
    h("p", { class: "lede" }, "Answers come from a model running on your own machines, with the exact messages it used. If it can't find something, it says so. Follow-up questions keep the topic until you start a new one."),
    current,
    h("form", { class: "searchbar section", on: { submit: (e) => { e.preventDefault(); ask(input.value); } } }, input, button, fresh),
    h("div", { class: "chips", style: { marginTop: "12px" } },
      h("span", { class: "muted small" }, "Try:"),
      EXAMPLES.map((x) => h("button", { class: "chip", type: "button", on: { click: () => { if (thread.length) newTopic(); ask(x); } } }, x))),
    past,
  );
  if (thread.length) await drawThread();
  if (earlier.length) drawPast();
  input.focus();
}

async function exchange(entry, myName, compactView = false) {
  const asked = entry.result && entry.result.asked && entry.result.asked !== entry.question ? entry.result.asked : null;
  const box = h("section", { class: "card" },
    h("div", { class: "bubbles" }, h("div", { class: "bubble me" }, entry.question)),
    asked ? h("div", { class: "muted small", style: { marginTop: "6px" } }, `🔁 Searched as: “${asked}”`) : null);
  if (entry.error) {
    box.append(h("div", { style: { marginTop: "12px" } }, apiProblem(entry.error)));
    return box;
  }
  const r = entry.result;
  if (r.status === "not_found") {
    box.append(h("div", { style: { marginTop: "12px" } },
      notice("🤷", "Not found in your messages", "Nothing retrieved was enough to answer that. Try naming the person, or a rough time (\"last spring\").")));
    return box;
  }
  box.append(h("div", { class: "answer-bubble", style: { marginTop: "12px" } }, r.answer));
  if (r.status === "answered_uncited") {
    box.append(h("div", { style: { marginTop: "10px" } },
      notice("⚠️", "No receipts for this one", "The model answered but didn't point to a specific message, so double-check it.", "warn")));
  }
  if (r.citations.length && !compactView) {
    const conversations = await api.allConversations();
    const byTitle = new Map(conversations.map((c) => [c.title, c]));
    box.append(h("h3", { style: { marginTop: "18px" } }, `🧾 Receipts (${r.citations.length})`),
      h("div", { class: "stack" }, r.citations.map((c) => citation(c, byTitle.get(c.conversation), myName))));
  }
  return box;
}

function citation(c, conv, myName) {
  const mine = c.sender === myName;
  return h("div", { class: "row", style: { alignItems: "flex-start" } },
    conv ? avatar(conv) : null,
    h("div", { style: { flex: "1", minWidth: "0" } },
      h("div", { class: "hit-head" },
        `${c.sender === c.conversation ? c.sender : `${c.sender} in ${c.conversation}`} · ${c.when} `,
        conv ? h("a", { href: link(`/c/${conv.conv_id}`, { month: monthOf(c.ts) }) }, "open →") : null),
      h("div", { class: "bubbles" }, h("div", { class: mine ? "bubble me" : "bubble" }, withMedia(c.text)))));
}
