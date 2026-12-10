// Building blocks the screens share: stat tiles, cards, notices, toggles.

import { countUp, fmt, h } from "./dom.js";

/** A headline number that counts up when it appears. */
export function stat(emoji, value, label, format = fmt) {
  const valueEl = h("div", { class: "stat-value" }, "0");
  countUp(valueEl, value, format);
  return h("div", { class: "stat" },
    h("div", { class: "stat-emoji", "aria-hidden": "true" }, emoji), valueEl, h("div", { class: "stat-label" }, label));
}

/** A card with a title, an optional subtitle or control on the right, and a body. */
export function card(title, aside, ...body) {
  return h("section", { class: "card" },
    h("div", { class: "card-head" }, h("h2", {}, title), aside ? (typeof aside === "string" ? h("span", { class: "card-sub" }, aside) : aside) : null),
    ...body);
}

/** A friendly box for empty states and problems. kind: "" | "warn" | "bad". */
export function notice(emoji, title, text, kind = "") {
  return h("div", { class: `notice ${kind}`, role: kind ? "alert" : null },
    h("div", { class: "notice-emoji", "aria-hidden": "true" }, emoji),
    h("div", {}, h("strong", {}, title), text ? h("p", {}, text) : null));
}

/** Used wherever generated summaries or topics would go but none exist yet. */
export function noSummaries(title = "Summaries aren't ready yet") {
  return notice("🌱", title, [
    "They appear after the local summarizer has run. In the macOS Terminal: ",
    h("code", {}, ".venv/bin/imrag refresh"),
    " (or ", h("code", {}, ".venv/bin/imrag summarize run"), " then ",
    h("code", {}, ".venv/bin/imrag dashboard build"), "), then reload this page.",
  ]);
}

/** The model host (Ollama) is asleep or unreachable: only search and ask need it. */
export function hostDown(err) {
  return notice("😴", "The model host isn't reachable right now", [
    err.detail ? `${err.detail} ` : "",
    "Search and Ask need the local Ollama models. Everything else on this dashboard still works. ",
    "Check with ", h("code", {}, ".venv/bin/imrag models --check"), " in the macOS Terminal.",
  ], "warn");
}

/** Show the right message for an API error. */
export function apiProblem(err) {
  if (err.status === 503 && /host|reachable/i.test(err.detail || "")) return hostDown(err);
  if (err.status === 503) return notice("🧱", "Not ready yet", err.detail, "warn");
  if (err.status === 502) return notice("🤕", "The model call failed", `${err.detail} Try again in a moment.`, "bad");
  if (err.status === 0) return notice("🔌", "Lost the server", err.detail, "bad");
  return notice("🐛", "Something went wrong", err.message, "bad");
}

/** A row of toggle buttons. options: [[value, label]]; onChange(value). */
export function segmented(options, current, onChange, label) {
  const group = h("div", { class: "seg", role: "group", "aria-label": label });
  for (const [value, text] of options) {
    group.append(h("button", {
      type: "button", "aria-pressed": String(value === current),
      on: { click: () => {
        for (const b of group.children) b.setAttribute("aria-pressed", "false");
        group.querySelector(`[data-v="${CSS.escape(String(value))}"]`).setAttribute("aria-pressed", "true");
        onChange(value);
      } },
      dataset: { v: String(value) },
    }, text));
  }
  return group;
}

export function spinner(text) {
  return h("div", { class: "row", role: "status" },
    h("span", { class: "spinner", "aria-hidden": "true" }, h("span"), h("span"), h("span")),
    h("span", { class: "muted" }, text));
}

export function sectionHeader(title, aside) {
  return h("div", { class: "spread" }, h("h2", {}, title), aside || null);
}
