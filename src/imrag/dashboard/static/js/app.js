// The page's entry point: theme, navigation, and picking which screen to draw.
//
// Screens live in js/views/. Each exports render(main, params) and draws itself into <main>.
// The address bar's hash says which screen is showing, so Back/Forward and bookmarks work:
//   #/              overview          #/people        everyone
//   #/c/12?month=   one conversation  #/topics        topics and recurring threads
//   #/search?q=     search            #/ask           ask a question
//   #/photos?c=&q=  photos, videos and voice notes
//   #/explore/<tab> timelines, rhythms, moments, the map (js/views/explore/)

import * as api from "./api.js";
import { hashParams, h, mount, setTimezone } from "./dom.js";
import { hideTip } from "./charts.js";
import { apiProblem, notice } from "./ui.js";
import * as askView from "./views/ask.js";
import * as conversationView from "./views/conversation.js";
import * as exploreView from "./views/explore.js";
import * as overviewView from "./views/overview.js";
import * as peopleView from "./views/people.js";
import * as photosView from "./views/photos.js";
import * as searchView from "./views/search.js";
import * as topicsView from "./views/topics.js";

const main = document.getElementById("main");

const routes = [
  { pattern: /^\/?$/, nav: "home", view: overviewView },
  { pattern: /^\/people$/, nav: "people", view: peopleView },
  { pattern: /^\/c\/(\d+)$/, nav: "people", view: conversationView },
  { pattern: /^\/explore(?:\/([a-z-]+))?$/, nav: "explore", view: exploreView },
  { pattern: /^\/topics$/, nav: "topics", view: topicsView },
  { pattern: /^\/photos$/, nav: "photos", view: photosView },
  { pattern: /^\/search$/, nav: "search", view: searchView },
  { pattern: /^\/ask$/, nav: "ask", view: askView },
];

// ---------- theme: dark by default, remembered per browser ----------

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
}
function savedTheme() {
  try { return localStorage.getItem("bubbles-theme"); } catch { return null; }
}
applyTheme(savedTheme() || (window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark"));
document.getElementById("theme-toggle").addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  applyTheme(next);
  try { localStorage.setItem("bubbles-theme", next); } catch { /* private window: fine */ }
});

// ---------- routing ----------

let renderId = 0;

async function route() {
  hideTip();
  const id = ++renderId;
  const path = location.hash.replace(/^#/, "").split("?")[0];
  const match = routes.map((r) => ({ r, m: r.pattern.exec(path) })).find((x) => x.m);
  for (const link of document.querySelectorAll("[data-nav]")) {
    link.classList.toggle("active", match && link.dataset.nav === match.r.nav);
    if (match && link.dataset.nav === match.r.nav) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  if (!match) {
    mount(main, notice("🧭", "Nothing here", "That page doesn't exist."), h("p", {}, h("a", { href: "#/" }, "Back to the overview")));
    return;
  }

  // Every screen needs the timezone, and every screen needs the tables to be built.
  try {
    const info = await api.overview();
    setTimezone(info.timezone);
  } catch (err) {
    if (id !== renderId) return;
    mount(main, h("h1", {}, "Bubbles"),
      err.status === 503
        ? notice("🧱", "The dashboard tables aren't built yet", [
          "Run ", h("code", {}, ".venv/bin/imrag refresh"), " (or ", h("code", {}, ".venv/bin/imrag dashboard build"),
          ") in the macOS Terminal, then reload this page."], "warn")
        : apiProblem(err));
    return;
  }

  if (id !== renderId) return;
  main.replaceChildren();
  window.scrollTo({ top: 0 });
  try {
    await match.r.view.render(main, { id: match.m[1], params: hashParams(), isCurrent: () => id === renderId });
  } catch (err) {
    console.error(err);
    if (id === renderId) main.append(err instanceof api.ApiError ? apiProblem(err) : notice("🐛", "Something broke on this page", String(err), "bad"));
  }
  if (id === renderId) main.focus({ preventScroll: true });
}

window.addEventListener("hashchange", route);
route();
