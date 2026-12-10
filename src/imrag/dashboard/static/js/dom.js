// Small helpers shared by every screen: building elements, and formatting numbers and dates.
//
// Everything is built with h() and textContent, never innerHTML. Search results and
// answers contain message text, so this keeps any "<" in a message from becoming markup.

/**
 * Create an element. h("a", { href: "#/", class: "chip" }, "Home", otherNode)
 * - attrs: plain attributes, plus `style` (an object), `on` (event handlers) and `dataset`.
 * - children: strings, numbers, elements, arrays of those, or null/false (skipped).
 */
export function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  setAttrs(el, attrs);
  append(el, children);
  return el;
}

/** The same for SVG elements (they need their own namespace). */
export function s(tag, attrs = {}, ...children) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  setAttrs(el, attrs);
  append(el, children);
  return el;
}

function setAttrs(el, attrs) {
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "style") Object.assign(el.style, value);
    else if (key === "on") for (const [event, fn] of Object.entries(value)) el.addEventListener(event, fn);
    else if (key === "dataset") Object.assign(el.dataset, value);
    else el.setAttribute(key, value === true ? "" : String(value));
  }
}

function append(el, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : String(child));
  }
}

/** Replace everything inside `el`. */
export function mount(el, ...children) {
  el.replaceChildren();
  append(el, children);
}

/** Give a list of elements staggered entrance animations. */
export function stagger(elements, stepMs = 40) {
  elements.forEach((el, i) => { el.style.animationDelay = `${Math.min(i * stepMs, 600)}ms`; });
  return elements;
}

// ---------- numbers ----------

const intFormat = new Intl.NumberFormat("en-US");
export const fmt = (n) => intFormat.format(Math.round(n));
export const pct = (part, whole) => (whole ? `${Math.round((100 * part) / whole)}%` : "–");

/** 1234 -> "1.2k", 1500000 -> "1.5M" */
export function compact(n) {
  return new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 }).format(n);
}

/** Seconds -> "45s", "12 min", "3.5 h", "2 days". */
export function duration(seconds) {
  if (seconds === null || seconds === undefined) return "–";
  if (seconds < 60) return `${Math.round(seconds)}s`;
  if (seconds < 3600) return `${Math.round(seconds / 60)} min`;
  if (seconds < 86400) return `${(seconds / 3600).toFixed(seconds < 36000 ? 1 : 0)} h`;
  return `${(seconds / 86400).toFixed(1)} days`;
}

/** Animate a number counting up from 0 into `el`. */
export function countUp(el, target, format = fmt) {
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (reduce || !target) { el.textContent = format(target); return; }
  const start = performance.now();
  const ms = 900;
  const tick = (now) => {
    const t = Math.min(1, (now - start) / ms);
    el.textContent = format(target * (1 - Math.pow(1 - t, 3)));
    if (t < 1) requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}

// ---------- dates ----------
// Timestamps are Unix seconds (UTC). Days, months and hours from the API are already in the
// display timezone, which /api/overview reports; setTimezone() is called once at startup.

let timezone = undefined;
export function setTimezone(tz) { timezone = tz; }

export function date(ts, options = { year: "numeric", month: "short", day: "numeric" }) {
  return new Intl.DateTimeFormat("en-US", { ...options, timeZone: timezone }).format(new Date(ts * 1000));
}
export const dateTime = (ts) =>
  date(ts, { year: "numeric", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });

/** "2024-03" -> "Mar 2024" (no timezone maths: the string is already local). */
export function monthLabel(period, style = "short") {
  const [y, m] = period.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, 1)).toLocaleString("en-US", { month: style, year: "numeric", timeZone: "UTC" });
}

/** "2024-03-05" -> "Tue, Mar 5, 2024" */
export function dayLabel(day) {
  const [y, m, d] = day.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d)).toLocaleString("en-US",
    { weekday: "short", month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });
}

/** The month ("YYYY-MM") a timestamp falls in, in the display timezone. */
export function monthOf(ts) {
  const parts = new Intl.DateTimeFormat("en-CA", { year: "numeric", month: "2-digit", timeZone: timezone })
    .formatToParts(new Date(ts * 1000));
  const get = (type) => parts.find((p) => p.type === type).value;
  return `${get("year")}-${get("month")}`;
}

export const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
export const DAYS_LONG = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
export function hourLabel(hour) {
  if (hour === 0) return "midnight";
  if (hour === 12) return "noon";
  return hour < 12 ? `${hour} am` : `${hour - 12} pm`;
}

// ---------- people and topics ----------

export function initials(title) {
  if (/^[+\d(]/.test(title) || title.includes("@")) return "📱"; // a number or email with no contact name
  const words = title.replace(/^Group:\s*/, "").split(/[\s,]+/).filter((w) => /[A-Za-z0-9]/.test(w));
  if (!words.length) return "?";
  const first = (w) => w.match(/[A-Za-z0-9]/)[0];
  return (first(words[0]) + (words.length > 1 ? first(words[1]) : "")).toUpperCase();
}

/** A stable, pleasant gradient per conversation, so each person keeps "their" color. */
export function avatar(conv, big = false) {
  const hue = (conv.conv_id * 47) % 360;
  return h("span", {
    class: big ? "avatar big" : "avatar",
    "aria-hidden": "true",
    style: { background: `linear-gradient(135deg, hsl(${hue} 70% 55%), hsl(${(hue + 50) % 360} 75% 45%))` },
  }, conv.kind === "group" ? "👥" : initials(conv.title));
}

const TOPIC_EMOJI = {
  "plans and logistics": "🗓️", "work and career": "💼", "school": "🎓", "family": "👪",
  "relationships and dating": "💘", "friends and social life": "🎉", "health and wellbeing": "🩺",
  "money": "💸", "travel": "✈️", "food": "🍜", "entertainment": "🎬", "sports and fitness": "🏀",
  "technology": "💻", "home and housing": "🏠", "shopping": "🛍️", "pets": "🐶",
  "news and politics": "📰", "faith": "🙏", "humor and banter": "😂", "emotional support": "🫂",
  "other": "✨",
};
export const topicEmoji = (topic) => TOPIC_EMOJI[topic] || "💬";
export const topicName = (topic) => topic.charAt(0).toUpperCase() + topic.slice(1);

const TONE_EMOJI = { warm: "🥰", playful: "😜", practical: "🧰", tense: "😬", supportive: "🫶", neutral: "😐" };
export const toneEmoji = (tone) => TONE_EMOJI[tone] || "💭";

/** Read the URL hash's query part: "#/search?q=hi" -> URLSearchParams("q=hi"). */
export function hashParams() {
  const i = location.hash.indexOf("?");
  return new URLSearchParams(i >= 0 ? location.hash.slice(i + 1) : "");
}

export function link(path, params = {}) {
  const query = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== ""));
  const qs = query.toString();
  return `#${path}${qs ? `?${qs}` : ""}`;
}
