// One conversation: stats, rhythm, reply times, and (when summarized) what you talk about.

import * as api from "../api.js";
import { balanceBar, hoursChart, replyChart, sentReceivedLegend, tableView, waveChart } from "../charts.js";
import {
  DAYS_LONG, avatar, compact, date, dateTime, duration, fmt, h, hourLabel, monthLabel, pct, stagger, toneEmoji,
  topicEmoji, topicName,
} from "../dom.js";
import { card, noSummaries, notice, stat } from "../ui.js";
import { strip as photoStrip } from "./photos.js";

export async function render(main, { id, params, isCurrent }) {
  const [detail, hours] = await Promise.all([
    api.get(`conversations/${id}`),
    api.get("hours", { conv_id: id }),
  ]);
  if (!isCurrent()) return;
  const c = detail.conversation;
  const theirName = c.kind === "group" ? "Everyone else" : c.title.split(" ")[0];

  // ---- header ----
  main.append(
    h("p", {}, h("a", { class: "chip", href: "#/people" }, "← Everyone")),
    h("div", { class: "row", style: { gap: "18px", marginBottom: "18px" } },
      avatar(c, true),
      h("div", { style: { minWidth: "0" } },
        h("h1", {}, c.title),
        h("p", { class: "muted", style: { margin: "0" } },
          c.kind === "group" ? `Group chat with ${c.members.join(", ")}` : "One-on-one",
          ` · ${date(c.first_ts)} → ${date(c.last_ts)}`))),
  );

  main.append(h("div", { class: "stats" }, stagger([
    stat("💬", c.messages, "messages"),
    stat("📅", c.active_days, "days with a message"),
    stat("🔥", c.longest_streak, "day longest streak"),
    stat("📎", c.attachments, "photos and files"),
    stat("💖", c.reactions_given, "tapbacks you gave"),
    stat("🌟", c.reactions_received, "tapbacks you got"),
  ])));

  // ---- who talks more ----
  const share = c.sent / Math.max(1, c.messages);
  main.append(h("div", { class: "section" }, card("Who talks more?", null,
    h("p", { style: { fontSize: "18px", fontWeight: "750", marginTop: "0" } },
      share > 0.55 ? `You do: ${pct(c.sent, c.messages)} of the messages are yours. 🎤`
        : share < 0.45 ? `${theirName} ${c.kind === "group" ? "do" : "does"}: you send ${pct(c.sent, c.messages)}. 👂`
          : `Dead even: you send ${pct(c.sent, c.messages)}. ⚖️`),
    balanceBar(c.sent, c.received),
    h("div", { class: "spread small muted", style: { marginTop: "6px" } },
      h("span", {}, `You: ${fmt(c.sent)}`), h("span", {}, `${theirName}: ${fmt(c.received)}`)))));

  // ---- activity and hours ----
  const monthsById = new Map(detail.months.map((m) => [m.period, m]));
  const waveBox = h("div");
  main.append(h("div", { class: "section" }, card("Your history together", "Click a month to read its summary",
    sentReceivedLegend(theirName), h("div", { style: { height: "8px" } }), waveBox,
    tableView(["Month", "You", theirName], detail.activity.map((p) => [p.period, fmt(p.sent), fmt(p.received)])))));
  requestAnimationFrame(() => waveChart(waveBox, detail.activity, { onPick: (p) => focusMonth(p.period, monthsById.has(p.period)) }));

  const hoursBox = h("div", { class: "chart-scroll" });
  const top = hours.reduce((a, b) => (b.sent + b.received > a.sent + a.received ? b : a), { sent: 0, received: 0 });
  const totalH = hours.reduce((a, b) => a + b.sent + b.received, 0) || 1;
  const night = hours.filter((x) => x.hour < 5).reduce((a, b) => a + b.sent + b.received, 0);
  main.append(h("div", { class: "grid grid-2 section" },
    card("When you two text", top.dow !== undefined ? `Peak: ${DAYS_LONG[top.dow]}s, ${hourLabel(top.hour)}` : null,
      hoursBox,
      h("p", { class: "muted small" }, night / totalH > 0.08 ? `🦉 ${pct(night, totalH)} after midnight. Night owls.` : `🌙 Only ${pct(night, totalH)} after midnight.`)),
    replyCard(c, detail.response_times, theirName)));
  requestAnimationFrame(() => hoursChart(hoursBox, hours));

  // ---- photos and voice notes (filled in when they arrive; nothing if there are none) ----
  const photosBox = h("div", { class: "section" });
  main.append(photosBox);
  photoStrip(c.conv_id).then((strip) => { if (strip && isCurrent()) photosBox.append(strip); }).catch(() => { /* the rest of the page still works */ });

  // ---- generated: profile, topics, months, threads ----
  main.append(h("div", { class: "grid grid-2 section" }, profileCard(c), topicsCard(c)));
  const monthsCard = monthsTimeline(detail.months);
  main.append(h("div", { class: "section" }, monthsCard));
  main.append(h("div", { class: "section" }, threadsCard(detail.threads)));

  const focus = params.get("month");
  // Wait until the charts above have drawn (they change the page height), then jump.
  if (focus) {
    setTimeout(() => isCurrent() && focusMonth(focus, monthsById.has(focus)), 350);
    setTimeout(() => isCurrent() && scrollToMonth(focus), 900); // once more, in case anything still moved
  }

  function scrollToMonth(period) {
    const el = monthsCard.querySelector(`[data-period="${CSS.escape(period)}"]`) || monthsCard;
    el.scrollIntoView({ block: "center" });
  }

  function focusMonth(period, hasSummary) {
    const el = monthsCard.querySelector(`[data-period="${CSS.escape(period)}"]`);
    if (!el) {
      const note = monthsCard.querySelector(".month-note");
      if (note) note.textContent = hasSummary ? "" : `${monthLabel(period, "long")} has no summary (too few messages, or not summarized yet).`;
      monthsCard.scrollIntoView({ block: "start" });
      return;
    }
    el.open = true;
    el.classList.remove("focus"); void el.offsetWidth; el.classList.add("focus");
    el.scrollIntoView({ block: "center" });
  }
}

function replyCard(c, rows, theirName) {
  if (c.kind === "group") {
    return card("Reply times", null, notice("👥", "Group chats have no reply times", "Reply times are only measured in one-on-one conversations."));
  }
  const all = rows.find((r) => r.period === "all");
  if (!all || (!all.my_median_s && !all.their_median_s)) {
    return card("Reply times", null, notice("⏳", "Not enough back-and-forth yet", "There aren't enough replies under 24 hours to measure."));
  }
  const monthly = rows.filter((r) => r.period !== "all").map((r) => ({ period: r.period, mine: r.my_median_s, theirs: r.their_median_s }));
  const box = h("div");
  requestAnimationFrame(() => replyChart(box, monthly));
  const mine = all.my_median_s || Infinity, theirs = all.their_median_s || Infinity;
  const faster = Math.abs(mine - theirs) <= 0.15 * Math.min(mine, theirs) ? "Neck and neck. 🤝"
    : mine < theirs ? "You reply faster. 🏃" : `${theirName} replies faster. ⚡`;
  return card("Reply times", "median, with the slow 10% in brackets",
    h("div", { class: "grid grid-2", style: { gap: "10px" } },
      h("div", { class: "stat" }, h("div", { class: "stat-label" }, "You reply in"),
        h("div", { class: "stat-value" }, duration(all.my_median_s)),
        h("div", { class: "small muted" }, `(${duration(all.my_p90_s)}) · ${fmt(all.my_replies)} replies`)),
      h("div", { class: "stat" }, h("div", { class: "stat-label" }, `${theirName} replies in`),
        h("div", { class: "stat-value" }, duration(all.their_median_s)),
        h("div", { class: "small muted" }, `(${duration(all.their_p90_s)}) · ${fmt(all.their_replies)} replies`))),
    h("p", { style: { fontWeight: "700" } }, faster),
    monthly.length > 1 ? [sentReceivedLegend(theirName), box] : null,
    h("p", { class: "muted small" }, "A reply is the next message from the other person within 24 hours. Rough signal: it can't tell whether a message needed an answer."));
}

function profileCard(c) {
  if (!c.profile) return card("The story so far", null, noSummaries("This conversation's profile isn't ready yet"));
  return card("The story so far", h("span", { class: "gen-tag" }, "✨ generated"),
    h("p", { style: { marginTop: "0" } }, c.profile.summary),
    h("h3", {}, "Lately"),
    h("p", { class: "muted" }, c.profile.recent),
    h("div", { class: "chips" }, c.profile.topics.map((t) => h("a", { class: "chip", href: `#/topics?topic=${encodeURIComponent(t)}` }, topicEmoji(t), " ", t))));
}

function topicsCard(c) {
  if (!c.top_topics.length) return card("What you talk about", null, noSummaries("Topics aren't ready yet"));
  const max = Math.max(...c.top_topics.map((t) => t.messages));
  return card("What you talk about", h("span", { class: "gen-tag" }, "✨ generated"),
    h("div", { class: "board" }, c.top_topics.map((t, i) =>
      h("a", { class: "board-row", href: `#/topics?topic=${encodeURIComponent(t.topic)}` },
        h("span", { class: "board-rank", "aria-hidden": "true" }, topicEmoji(t.topic)),
        h("span", { class: "board-name" }, topicName(t.topic)),
        h("span", { class: "board-bar", "aria-hidden": "true" },
          h("span", { class: "bg-heat", style: { width: `${(100 * t.messages) / max}%`, animationDelay: `${i * 60}ms` } })),
        h("span", { class: "board-val" }, compact(t.messages))))),
    h("p", { class: "muted small" }, "Messages per topic, from the monthly summaries (a month with two topics counts half to each)."));
}

function monthsTimeline(months) {
  const note = h("p", { class: "muted small month-note" });
  if (!months.length) return card("Month by month", null, noSummaries("Monthly summaries aren't ready yet"), note);
  return card("Month by month", h("span", { class: "gen-tag" }, `✨ ${months.length} generated summaries`),
    note,
    h("div", { class: "months" }, months.map((m, i) =>
      h("details", { class: "month", dataset: { period: m.period }, open: i < 2 },
        h("summary", {},
          h("span", {}, `${monthLabel(m.period, "long")}`),
          h("span", { class: "muted small" }, `${toneEmoji(m.tone)} ${m.tone} · ${fmt(m.messages)} msgs`)),
        h("p", {}, m.summary),
        m.highlights.length ? h("ul", {}, m.highlights.map((x) => h("li", {}, x))) : null,
        h("div", { class: "chips", style: { marginTop: "8px" } }, m.topics.map((t) => h("span", { class: "chip" }, topicEmoji(t), " ", t)))))),
    h("p", { class: "muted small" }, "Summaries and tone are written by a local model and can be wrong. Tone is the least reliable."));
}

function threadsCard(threads) {
  if (!threads.length) return card("Recent threads", null, noSummaries("Recent threads aren't ready yet"));
  return card("Recent threads", h("span", { class: "gen-tag" }, "✨ generated"),
    h("div", {}, threads.map((t) => h("div", { class: "thread" },
      h("div", { class: "spread" }, h("strong", {}, t.title), h("span", { class: "muted small" }, `${dateTime(t.start_ts)} · ${t.messages} msgs`)),
      h("div", { class: "muted" }, t.summary)))));
}
