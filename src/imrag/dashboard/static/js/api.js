// Talking to the local API. The page is served by the same server, so every URL is relative
// ("/api/..."): nothing here can reach any other machine.

export class ApiError extends Error {
  constructor(status, detail) {
    super(detail || `HTTP ${status}`);
    this.status = status;
    this.detail = detail;
  }
  /** 503 = not ready (tables not built, index not built, model host asleep); 502 = model call failed. */
  get notReady() { return this.status === 503; }
  get modelFailed() { return this.status === 502; }
}

async function request(path, options) {
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new ApiError(0, "Can't reach the imrag server. Is `imrag serve` still running?");
  }
  if (!response.ok) {
    let detail = "";
    try { detail = (await response.json()).detail; } catch { /* not JSON */ }
    throw new ApiError(response.status, typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return response.json();
}

/** GET /api/<path> with query parameters (null/undefined ones are left out). */
export function get(path, params = {}) {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== null && value !== undefined && value !== "") query.set(key, value);
  }
  const qs = query.toString();
  return request(`/api/${path}${qs ? `?${qs}` : ""}`);
}

export function post(path, body) {
  return request(`/api/${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

// The overview never changes while the page is open (tables are rebuilt only by `imrag refresh`),
// so several screens share one copy of it and of the conversation list.
const cache = new Map();
export function cached(key, load) {
  if (!cache.has(key)) cache.set(key, load().catch((err) => { cache.delete(key); throw err; }));
  return cache.get(key);
}

export const overview = () => cached("overview", () => get("overview", { top: 10 }));
export const allConversations = () => cached("conversations", () => get("conversations", { limit: 500 }));
export const allReplyTimes = () => cached("reply-times", () => get("response-times", { limit: 500 }));
