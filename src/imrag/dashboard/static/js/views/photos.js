// Photos: every photo, video and voice message, with what the local models saw, read or heard.
// Files come from Messages' own folder through the local server (/api/media/<id>/...), never from anywhere else.
//
//   #/photos?c=12&kind=image&year=2024&q=beach

import * as api from "../api.js";
import { date, fmt, h, link, monthOf } from "../dom.js";
import { card, notice, segmented, spinner } from "../ui.js";

const PAGE = 60;
const KINDS = [["", "All"], ["image", "📷 Photos"], ["video", "🎬 Videos"], ["audio", "🎙️ Voice"]];
const READING_LABEL = { model: "Seen", apple: "Text and labels (Apple Vision)", sound: "Said" };
const EXAMPLES = ["dog", "beach", "receipt", "birthday", "screenshot"];

export async function render(main, { params, isCurrent }) {
  const filters = {
    conv_id: params.get("c") || null,
    kind: params.get("kind") || "",
    year: params.get("year") || "",
    q: params.get("q") || "",
    icloud: params.get("icloud") === "1",
  };
  const conversations = filters.conv_id ? await api.allConversations() : [];
  const conv = conversations.find((c) => String(c.conv_id) === filters.conv_id);

  const go = (changes) => {
    const next = { ...filters, ...changes };
    location.hash = link("/photos", { c: next.conv_id, kind: next.kind, year: next.year, q: next.q, icloud: next.icloud ? "1" : "" });
  };

  const input = h("input", { class: "input", name: "q", value: filters.q, placeholder: "Find in what was seen, read or said…", "aria-label": "Search photos", autocomplete: "off", maxlength: 200 });
  main.append(...[
    conv ? h("p", {}, h("a", { class: "chip", href: link(`/c/${conv.conv_id}`) }, `← ${conv.title}`)) : null,
    h("h1", {}, conv ? `Photos with ${conv.title}` : "Photos, videos and voice notes"),
    h("p", { class: "lede" }, "What a model on your own machines saw in each photo, read off screenshots, and heard in videos and voice messages. Click one to see it bigger."),
    h("form", { class: "searchbar", on: { submit: (e) => { e.preventDefault(); go({ q: input.value.trim(), year: "" }); } } },
      input, h("button", { class: "btn", type: "submit" }, "🔎 Find")),
  ].filter(Boolean));
  if (!filters.q) {
    main.append(h("div", { class: "chips", style: { marginTop: "12px" } },
      h("span", { class: "muted small" }, "Try:"),
      EXAMPLES.map((x) => h("button", { class: "chip", type: "button", on: { click: () => go({ q: x }) } }, x))));
  }

  const controls = h("div", { class: "stack section" });
  const grid = h("div", { class: "media-grid section" });
  const more = h("div", { class: "row section", style: { justifyContent: "center" } });
  main.append(controls, grid, more);

  let offset = 0;
  async function load() {
    more.replaceChildren(spinner("Loading…"));
    const page = await api.get("media", { conv_id: filters.conv_id, kind: filters.kind, year: filters.year, q: filters.q, icloud: filters.icloud || null, limit: PAGE, offset });
    if (!isCurrent()) return;
    if (offset === 0) drawControls(page);
    grid.append(...page.items.map((item) => tile(item)));
    offset += page.items.length;
    more.replaceChildren(...(offset < page.total
      ? [h("button", { class: "btn btn-ghost", type: "button", on: { click: load } }, `Show more (${fmt(page.total - offset)} left)`)]
      : []));
    if (page.total === 0) grid.replaceChildren(emptyState(page));
  }

  function drawControls(page) {
    const all = Object.values(page.kinds).reduce((a, b) => a + b, 0);
    const kindLabel = (value, label) => (value ? `${label} ${fmt(page.kinds[value] || 0)}` : `${label} ${fmt(all)}`);
    const years = Object.entries(page.years);
    controls.replaceChildren(...[
      h("div", { class: "spread" },
        segmented(KINDS.map(([v, label]) => [v, kindLabel(v, label)]), filters.kind, (v) => go({ kind: v }), "Kind"),
        h("span", { class: "muted small" }, `${fmt(page.total)} ${filters.q ? `matching “${filters.q}”` : "in all"}`,
          filters.q ? [" · ", h("a", { href: link("/photos", { c: filters.conv_id, kind: filters.kind }) }, "clear")] : null)),
      years.length > 1
        ? h("div", { class: "chips" },
          h("button", { class: "chip", type: "button", "aria-pressed": String(!filters.year), on: { click: () => go({ year: "" }) } }, "Every year"),
          years.map(([y, n]) => h("button", { class: "chip", type: "button", "aria-pressed": String(filters.year === y), on: { click: () => go({ year: y }) } }, `${y} · ${fmt(n)}`)))
        : null,
      page.icloud_only
        ? h("p", { class: "muted small", style: { margin: "0" } },
          `☁️ ${fmt(page.icloud_only)} more are only in iCloud, so there's nothing to show or read for them. `,
          h("a", { href: "#", on: { click: (e) => { e.preventDefault(); go({ icloud: !filters.icloud }); } } }, filters.icloud ? "Hide them" : "Show them anyway"))
        : null,
    ].filter(Boolean));
  }

  await load();
}

function emptyState(page) {
  const box = page.icloud_only
    ? notice("☁️", "Nothing on this Mac matches", "The matching items are only in iCloud.")
    : notice("🖼️", "Nothing here", "No photos, videos or voice messages match. Try fewer words, another year, or All.");
  box.style.gridColumn = "1 / -1";
  return box;
}

function firstReading(item) {
  return item.readings[0] ? item.readings[0].text : "";
}

function tile(item) {
  const label = `${item.kind === "audio" ? "Voice message" : item.kind === "video" ? "Video" : "Photo"} from ${item.sender}, ${date(item.ts)}`;
  let picture;
  if (!item.on_disk) {
    picture = h("div", { class: "media-thumb media-placeholder", "aria-hidden": "true" }, "☁️");
  } else if (item.kind === "audio") {
    picture = h("div", { class: "media-thumb media-voice" },
      h("span", { class: "media-voice-icon", "aria-hidden": "true" }, "🎙️"),
      h("span", { class: "media-voice-text" }, firstReading(item) || "Not transcribed yet"));
  } else {
    picture = h("div", { class: "media-thumb" },
      h("img", { src: `/api/media/${item.att_id}/thumb`, alt: firstReading(item) || label, loading: "lazy", decoding: "async",
        on: { error: (e) => e.target.replaceWith(h("span", { class: "media-broken", "aria-hidden": "true" }, "🖼️")) } }),
      item.kind === "video" ? h("span", { class: "media-badge", "aria-hidden": "true" }, "▶") : null);
  }
  return h("button", { class: "media-tile", type: "button", "aria-label": label, on: { click: () => open(item) } },
    picture,
    h("span", { class: "media-meta" },
      h("span", { class: "media-who" }, item.from_me ? "You" : item.sender),
      h("span", { class: "muted" }, ` · ${date(item.ts)}`)),
    item.kind !== "audio" && firstReading(item) ? h("span", { class: "media-line" }, firstReading(item)) : null);
}

function open(item) {
  let body;
  if (!item.on_disk) body = notice("☁️", "Only in iCloud", "This one isn't on this Mac, so there's nothing to show.");
  else if (item.kind === "video") body = h("video", { class: "media-full", src: `/api/media/${item.att_id}/file`, controls: true, autoplay: true, playsinline: true, poster: `/api/media/${item.att_id}/thumb` });
  else if (item.kind === "audio") body = h("audio", { class: "media-audio", src: `/api/media/${item.att_id}/file`, controls: true, autoplay: true });
  else body = h("img", { class: "media-full", src: `/api/media/${item.att_id}/file`, alt: firstReading(item) || "Photo" });

  const readings = item.readings.length
    ? item.readings.map((r) => h("div", { class: "media-reading" },
      h("div", { class: "gen-tag" }, READING_LABEL[r.by] || r.by, h("span", { class: "muted" }, ` · ${r.model}`)),
      h("p", { style: { margin: "4px 0 0" } }, r.text)))
    : [h("p", { class: "muted" }, item.on_disk ? "Not read by a model yet. The next caption run on the PC reads new ones." : "")];

  const dialog = h("dialog", { class: "media-dialog", "aria-label": "Photo details", on: { close: () => dialog.remove(), click: (e) => { if (e.target === dialog) dialog.close(); } } },
    h("div", { class: "media-dialog-body" },
      h("div", { class: "media-stage" }, body),
      h("div", { class: "media-side" },
        card(item.from_me ? `You → ${item.conversation}` : `${item.sender}${item.sender === item.conversation ? "" : ` in ${item.conversation}`}`,
          date(item.ts, { year: "numeric", month: "long", day: "numeric", hour: "numeric", minute: "2-digit" }),
          h("div", { class: "stack", style: { gap: "12px" } }, readings),
          h("div", { class: "row", style: { marginTop: "16px" } },
            h("a", { class: "chip", href: link(`/c/${item.conv_id}`, { month: monthOf(item.ts) }), on: { click: () => dialog.close() } }, "Open the conversation →"),
            h("button", { class: "btn btn-ghost", type: "button", on: { click: () => dialog.close() } }, "Close"))))));
  document.body.append(dialog);
  dialog.showModal();
}

/** A strip of a conversation's latest photos for its page, linking to the full gallery. */
export async function strip(convId) {
  const page = await api.get("media", { conv_id: convId, limit: 8 });
  if (!page.total && !page.icloud_only) return null;
  const counts = [["image", "photo"], ["video", "video"], ["audio", "voice note"]]
    .filter(([k]) => page.kinds[k]).map(([k, word]) => `${fmt(page.kinds[k])} ${word}${page.kinds[k] === 1 ? "" : "s"}`).join(" · ");
  return card("Photos and voice notes", h("a", { href: link("/photos", { c: convId }) }, `${counts || "See all"} →`),
    page.items.length
      ? h("div", { class: "media-grid media-grid-small" }, page.items.map((item) => tile(item)))
      : h("p", { class: "muted" }, `☁️ All ${fmt(page.icloud_only)} are only in iCloud.`));
}
