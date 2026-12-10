// Overview: the headline numbers, shuffleable fun facts, awards, and activity over time.

import * as api from "../api.js";
import { calendarChart, hoursChart, leaderboard, sentReceivedLegend, tableView, waveChart } from "../charts.js";
import { DAYS_LONG, compact, date, dayLabel, duration, fmt, h, hourLabel, link, monthLabel, pct, stagger } from "../dom.js";
import { card, noSummaries, segmented, stat } from "../ui.js";

export async function render(main, { isCurrent }) {
  const [info, daily, hours, conversations, replies] = await Promise.all([
    api.overview(),
    api.cached("daily", () => api.get("activity", { granularity: "day" })),
    api.cached("hours", () => api.get("hours")),
    api.allConversations(),
    api.allReplyTimes(),
  ]);
  if (!isCurrent()) return;
  const t = info.totals;
  const years = t.first_ts ? Math.max(1, Math.round((t.last_ts - t.first_ts) / (365.25 * 86400))) : 0;

  main.append(
    h("h1", {}, "You've traded ", h("span", { class: "gradient-text" }, fmt(t.messages)), " messages"),
    h("p", { class: "lede" },
      t.first_ts ? `From ${date(t.first_ts)} to ${date(t.last_ts)}, across ${fmt(t.conversations)} conversations. ` : "",
      h("span", { class: "muted small" }, `Numbers as of ${date(info.built_at)}.`)),
  );

  main.append(h("div", { class: "stats" }, stagger([
    stat("💬", t.messages, "messages"),
    stat("📤", t.sent, `sent by you (${pct(t.sent, t.messages)})`),
    stat("📥", t.received, "sent to you"),
    stat("👥", t.conversations, "conversations"),
    stat("📅", t.active_days, "days with a message"),
    stat("🔥", t.longest_streak, "day longest streak"),
    stat("🗓️", years, years === 1 ? "year of texting" : "years of texting"),
  ])));

  const facts = funFacts(info, daily, hours, conversations, replies);
  const awards = pickAwards(conversations, replies);
  main.append(h("div", { class: "grid grid-2 section" }, factCard(facts), awardsCard(awards)));

  main.append(h("div", { class: "section" }, activityCard(daily)));
  main.append(h("div", { class: "section" }, calendarCard(daily)));

  const busiest = info.busiest_hour;
  main.append(h("div", { class: "grid grid-2 section" },
    card("When you text", busiest ? `Rush hour: ${DAYS_LONG[busiest.dow]}s, ${hourLabel(busiest.hour)}` : null,
      hoursChartBox(hours),
      h("p", { class: "muted small" }, "Stronger color = more messages. Hover a square for the count.")),
    card("Your people", h("a", { class: "chip", href: "#/people" }, "See everyone →"),
      sentReceivedLegend("They sent"),
      h("div", { style: { height: "10px" } }),
      leaderboard(info.top_conversations.map((c) => ({
        label: c.title, href: link(`/c/${c.conv_id}`), sent: c.sent, received: c.received, value: compact(c.messages),
      })))),
  ));

  main.append(h("div", { class: "section" }, coverageCard(info.summaries)));
}

// ---------- fun facts ----------

function funFacts(info, daily, hours, conversations, replies) {
  const facts = [];
  const t = info.totals;
  const add = (emoji, text, sub, href) => facts.push({ emoji, text, sub, href });

  if (info.busiest_hour) {
    const b = info.busiest_hour;
    add("⏰", `Your texting rush hour is ${DAYS_LONG[b.dow]}s at ${hourLabel(b.hour)}.`, `${fmt(b.messages)} messages have landed in that one hour slot.`);
  }
  const byHour = new Array(24).fill(0);
  const byDow = new Array(7).fill(0);
  for (const c of hours) { byHour[c.hour] += c.sent + c.received; byDow[c.dow] += c.sent + c.received; }
  const total = byHour.reduce((a, b) => a + b, 0) || 1;
  const night = byHour.slice(0, 5).reduce((a, b) => a + b, 0);
  add("🦉", `${pct(night, total)} of your messages happen between midnight and 5 am.`,
    night / total > 0.08 ? "Certified night owl." : "You mostly sleep at night. Respect.");
  const morning = byHour.slice(5, 9).reduce((a, b) => a + b, 0);
  add("🌅", `${pct(morning, total)} of your texting happens between 5 and 9 am.`, morning / total > 0.1 ? "Early bird energy." : "Mornings are for coffee, not texting.");
  const weekendAvg = (byDow[5] + byDow[6]) / 2, weekdayAvg = byDow.slice(0, 5).reduce((a, b) => a + b, 0) / 5;
  if (weekdayAvg) {
    const diff = Math.round((100 * (weekendAvg - weekdayAvg)) / weekdayAvg);
    add("🛋️", diff >= 0 ? `You text ${diff}% more on a weekend day than a weekday.` : `You text ${-diff}% less on weekends than on weekdays.`,
      `Quietest day of the week: ${DAYS_LONG[byDow.indexOf(Math.min(...byDow))]}.`);
  }
  if (daily.length) {
    const top = daily.reduce((a, b) => (b.sent + b.received > a.sent + a.received ? b : a));
    add("💥", `Your biggest day ever: ${dayLabel(top.period)}.`, `${fmt(top.sent + top.received)} messages in one day.`);
    const avg = t.messages / Math.max(1, t.active_days);
    add("📈", `On a day you text at all, it's about ${Math.round(avg)} messages.`, `Across ${fmt(t.active_days)} active days.`);
    const months = new Map();
    for (const d of daily) months.set(d.period.slice(0, 7), (months.get(d.period.slice(0, 7)) || 0) + d.sent + d.received);
    const [bestMonth, bestCount] = [...months].reduce((a, b) => (b[1] > a[1] ? b : a));
    add("🏔️", `Your busiest month was ${monthLabel(bestMonth, "long")}.`, `${fmt(bestCount)} messages that month.`);
  }
  const share = t.sent / Math.max(1, t.messages);
  add(share > 0.5 ? "🎤" : "👂", `You send ${pct(t.sent, t.messages)} of all messages.`,
    share > 0.55 ? "You carry the conversation." : share < 0.45 ? "You're more of a listener." : "Pretty even give and take.");
  if (conversations.length >= 3) {
    const top3 = conversations.slice(0, 3).reduce((a, c) => a + c.messages, 0);
    add("🥇", `Your top 3 conversations hold ${pct(top3, t.messages)} of everything.`, conversations.slice(0, 3).map((c) => c.title).join(", "));
  }
  const withTheirs = replies.filter((r) => r.their_median_s);
  if (withTheirs.length) {
    const fast = withTheirs.reduce((a, b) => (b.their_median_s < a.their_median_s ? b : a));
    add("⚡", `${fast.title} replies to you in a median ${duration(fast.their_median_s)}.`, "The fastest replier you have.", link(`/c/${fast.conv_id}`));
  }
  const withMine = replies.filter((r) => r.my_median_s);
  if (withMine.length) {
    const fast = withMine.reduce((a, b) => (b.my_median_s < a.my_median_s ? b : a));
    add("🏃", `You answer ${fast.title} fastest: a median ${duration(fast.my_median_s)}.`, "Favorites? Who's to say.", link(`/c/${fast.conv_id}`));
  }
  const photos = conversations.reduce((a, c) => a + c.attachments, 0);
  if (photos) add("📸", `${fmt(photos)} photos, videos and files traded.`, "That's a lot of memes.");
  const given = conversations.reduce((a, c) => a + c.reactions_given, 0);
  const got = conversations.reduce((a, c) => a + c.reactions_received, 0);
  if (given + got) add("❤️", `You've tapped back ${fmt(given)} times and got ${fmt(got)} tapbacks.`, given > got ? "Generous with the hearts." : "People love your messages.");
  add("🔥", `Your longest streak: ${fmt(t.longest_streak)} days in a row with at least one message.`, "Every single day.");
  return facts;
}

function factCard(facts) {
  let i = Math.floor(Math.random() * facts.length);
  const emoji = h("div", { class: "fact-emoji", "aria-hidden": "true" });
  const text = h("div", { class: "fact-text", "aria-live": "polite" });
  const sub = h("div", { class: "muted" });
  const counter = h("span", { class: "muted small" });
  const show = () => {
    const f = facts[i];
    emoji.textContent = f.emoji;
    text.replaceChildren(f.href ? h("a", { href: f.href }, f.text) : f.text);
    sub.textContent = f.sub || "";
    counter.textContent = `Fact ${i + 1} of ${facts.length}`;
    text.classList.remove("swap"); void text.offsetWidth; text.classList.add("swap");
  };
  show();
  return h("section", { class: "card fact" },
    h("div", { class: "card-head" }, h("h2", {}, "Did you know?"), counter),
    emoji, text, sub,
    h("div", { class: "row", style: { marginTop: "16px" } },
      h("button", { class: "btn", type: "button", on: { click: () => { i = (i + 1) % facts.length; show(); } } }, "🎲 Another one")));
}

// ---------- awards ----------

function pickAwards(conversations, replies) {
  const awards = [];
  const best = (list, score) => list.reduce((a, b) => (score(b) > score(a) ? b : a), list[0]);
  const add = (emoji, title, conv, why) => conv && awards.push({ emoji, title, conv, why });
  const big = conversations.filter((c) => c.messages >= 100);
  if (!conversations.length) return awards;

  add("🏆", "Chattiest", conversations[0], `${fmt(conversations[0].messages)} messages`);
  const streak = best(conversations, (c) => c.longest_streak);
  add("🔥", "Streak master", streak, `${streak.longest_streak} days in a row`);
  const theirs = replies.filter((r) => r.their_median_s);
  if (theirs.length) {
    const fast = best(theirs, (r) => -r.their_median_s);
    add("⚡", "Speed demon", { conv_id: fast.conv_id, title: fast.title }, `replies in ${duration(fast.their_median_s)} (median)`);
    const slow = best(theirs, (r) => r.their_median_s);
    if (slow.conv_id !== fast.conv_id) add("🐢", "Takes their sweet time", { conv_id: slow.conv_id, title: slow.title }, `${duration(slow.their_median_s)} median reply`);
  }
  const photos = best(conversations, (c) => c.attachments);
  if (photos.attachments) add("📸", "Photo dumper", photos, `${fmt(photos.attachments)} attachments`);
  const loved = best(conversations, (c) => c.reactions_received);
  if (loved.reactions_received) add("❤️", "Biggest fan", loved, `${fmt(loved.reactions_received)} tapbacks on your messages`);
  if (big.length) {
    const balanced = best(big, (c) => -Math.abs(c.sent / c.messages - 0.5));
    add("⚖️", "Perfect balance", balanced, `you send ${pct(balanced.sent, balanced.messages)}`);
    const talker = best(big.filter((c) => c.kind === "direct"), (c) => c.sent / c.messages);
    if (talker) add("📣", "You do the talking", talker, `you send ${pct(talker.sent, talker.messages)}`);
  }
  const lastTs = Math.max(...conversations.map((c) => c.last_ts));
  const stillGoing = conversations.filter((c) => c.messages >= 50 && lastTs - c.last_ts < 90 * 86400);
  if (stillGoing.length) {
    const oldest = best(stillGoing, (c) => -c.first_ts);
    add("🌳", "Longest running", oldest, `since ${date(oldest.first_ts, { month: "short", year: "numeric" })}`);
  }
  const groups = conversations.filter((c) => c.kind === "group");
  if (groups.length) add("🎪", "Liveliest group", groups[0], `${fmt(groups[0].messages)} messages`);
  return awards;
}

function awardsCard(awards) {
  return card("Awards", "Click one to visit",
    h("div", { class: "awards" }, stagger(awards.map((a) =>
      h("a", { class: "award card", href: link(`/c/${a.conv.conv_id}`) },
        h("div", { class: "award-emoji", "aria-hidden": "true" }, a.emoji),
        h("div", { class: "award-title" }, a.title),
        h("div", { class: "award-who" }, a.conv.title),
        h("div", { class: "award-why" }, a.why))), 60)));
}

// ---------- activity ----------

function activityCard(daily) {
  const box = h("div");
  const tableBox = h("div");
  const draw = (granularity) => {
    const points = granularity === "day" ? daily : rollUp(daily, granularity);
    waveChart(box, points);
    tableBox.replaceChildren(tableView(["Period", "Sent", "Received"], points.map((p) => [p.period, fmt(p.sent), fmt(p.received)])));
  };
  const toggle = segmented([["month", "Months"], ["week", "Weeks"]], "month", draw, "Group by");
  const result = card("The conversation wave", toggle,
    h("p", { class: "muted small" }, "Your messages above the line, everyone else's below."),
    sentReceivedLegend(), h("div", { style: { height: "8px" } }), box, tableBox);
  requestAnimationFrame(() => draw("month"));
  return result;
}

/** Sum daily points into months or weeks (weeks labeled by their Monday). */
function rollUp(daily, granularity) {
  const sums = new Map();
  for (const d of daily) {
    let key = d.period.slice(0, 7);
    if (granularity === "week") {
      const [y, m, day] = d.period.split("-").map(Number);
      const dt = new Date(Date.UTC(y, m - 1, day));
      dt.setUTCDate(dt.getUTCDate() - ((dt.getUTCDay() + 6) % 7));
      key = dt.toISOString().slice(0, 10);
    }
    const s = sums.get(key) || { period: key, sent: 0, received: 0 };
    s.sent += d.sent; s.received += d.received;
    sums.set(key, s);
  }
  return [...sums.values()].sort((a, b) => a.period.localeCompare(b.period));
}

function calendarCard(daily) {
  const byDay = new Map(daily.map((d) => [d.period, d]));
  const years = [...new Set(daily.map((d) => Number(d.period.slice(0, 4))))].sort();
  if (!years.length) return card("Every day", null, h("p", { class: "muted" }, "No messages yet."));
  const box = h("div", { class: "chart-scroll" });
  const summary = h("p", { class: "muted small" });
  const draw = (year) => {
    calendarChart(box, byDay, year);
    const inYear = daily.filter((d) => d.period.startsWith(`${year}-`));
    const total = inYear.reduce((a, d) => a + d.sent + d.received, 0);
    summary.textContent = `${fmt(total)} messages on ${inYear.length} days in ${year}.`;
  };
  const latest = years.at(-1);
  const result = card("Every day, at a glance", segmented(years.map((y) => [y, String(y)]), latest, draw, "Year"), box, summary);
  requestAnimationFrame(() => draw(latest));
  return result;
}

function hoursChartBox(hours) {
  const box = h("div", { class: "chart-scroll" });
  requestAnimationFrame(() => hoursChart(box, hours));
  return box;
}

function coverageCard(summaries) {
  const done = summaries.month_summaries, eligible = summaries.months_eligible;
  if (!done) return card("Summaries and topics", null, noSummaries("Summaries and topics aren't ready yet"));
  const share = eligible ? done / eligible : 1;
  return card("Summaries and topics", summaries.model ? `Generated locally by ${summaries.model}` : null,
    h("p", {}, `${fmt(done)} of ${fmt(eligible)} conversation-months are summarized (${Math.round(100 * share)}%), with ${fmt(summaries.profiles)} conversation profiles and ${fmt(summaries.threads)} recent threads.`),
    h("div", { class: "balance", role: "img", "aria-label": `${Math.round(100 * share)}% summarized` },
      h("span", { class: "t7", style: { width: `${100 * share}%` } })),
    h("p", { class: "muted small" }, "Months with fewer than 6 messages are never summarized. Summaries are model output and can be wrong."),
    h("div", { class: "row" }, h("a", { class: "chip", href: "#/topics" }, "🧭 Explore topics →")));
}
