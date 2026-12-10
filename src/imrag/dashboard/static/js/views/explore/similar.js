// Similar moments: stretches of conversation from other times that were about the same thing.
// Starts from a random window (or ?chunk=); "More like this" hops from match to match.
//   #/explore/similar?chunk=123&conversation=other

import * as api from "../../api.js";
import { h, link } from "../../dom.js";
import { apiProblem, card, notice, segmented } from "../../ui.js";
import { windowCard } from "./day-parts.js";

export async function render(body, { params, isCurrent }) {
  const conversation = params.get("conversation") || "any";
  let chunk = params.get("chunk");
  const info = await api.overview();
  let data;
  try {
    if (!chunk) {
      // No window chosen yet: start from a random one, and put it in the address so Back works.
      chunk = String((await api.get("explore/surprise")).chunk_id);
      if (!isCurrent()) return;
      history.replaceState(null, "", link("/explore/similar", { chunk, conversation: conversation === "any" ? null : conversation }));
    }
    data = await api.get("explore/similar", { chunk_id: chunk, k: 8, conversation });
  } catch (err) {
    if (isCurrent()) body.append(apiProblem(err));
    return;
  }
  if (!isCurrent()) return;

  const go = (changes) => {
    location.hash = link("/explore/similar", { chunk, conversation: conversation === "any" ? null : conversation, ...changes });
  };
  body.append(
    h("div", { class: "spread", style: { marginBottom: "14px" } },
      h("a", { class: "btn btn-ghost", href: link("/explore/similar", { conversation: conversation === "any" ? null : conversation }) }, "🎲 Start somewhere else"),
      segmented([["any", "Anyone"], ["same", "Same chat"], ["other", "Other chats"]], conversation,
        (v) => go({ conversation: v === "any" ? null : v }), "Where to look")),
    card("This moment", null, windowCard(data.source, info.my_name)),
    h("h2", { class: "section" }, "Like it, at other times"),
    h("p", { class: "muted small" }, "Closest in meaning first, at least two months away, one per chat and month. Similarity comes from the search index's embeddings."));

  if (!data.matches.length) {
    body.append(notice("🧭", "Nothing similar here", "Try “Anyone”, or start from another moment."));
    return;
  }
  body.append(h("div", { class: "stack" }, data.matches.map((m) =>
    windowCard(m, info.my_name, [
      h("span", { class: "chip similarity", title: "Cosine similarity of the two windows" }, `${Math.round(m.score * 100)}% alike`),
      h("a", { class: "chip", href: link("/explore/similar", { chunk: m.chunk_id, conversation: conversation === "any" ? null : conversation }) }, "🧲 More like this"),
    ]))));
}
