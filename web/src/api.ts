// A small typed client for the Bookit API. Cookies carry the session.

export type Section = { title: string; start: number };
export type Chapter = { title: string; start: number; end: number; sections: Section[] };
export type LogEntry = { t: string; msg: string };
export type Job = {
  id: string;
  status: "queued" | "running" | "done" | "failed" | "stopped";
  stage: string | null;
  progress: { done?: number; total?: number };
  stopping: boolean;
  expected_usd: number | null;
  max_usd: number | null;
  by: string | null;
  error: string | null;
  cost_usd: number;
  mine: boolean;
  offline: boolean;
  provider: string | null;
  log: LogEntry[];
  created_at: string;
  finished_at: string | null;
};
export type Status = "queued" | "running" | "ready" | "failed" | "stopped";
export type Article = {
  id: string;
  url: string;
  status: Status;
  title: string;
  author: string;
  site_name: string;
  published: string;
  blurb: string;
  tags: string[];
  duration_seconds: number | null;
  offline: boolean;
  cost_usd: number;
  models: string[];
  has_cover: boolean;
  mine: boolean;
  created_at: string;
  position_seconds: number;
  finished: boolean;
  listeners: number; // filled in by the list only
  listened_at: string | null; // null: not in the listening history
  in_library: boolean;
  audio_bytes: number | null;
  max_chapters: number | null; // a private quick test of the first chapters
  words: number | null;
  chapters_done: number;
  chapters_total: number | null;
  versions: number; // filled in by the list only
};
export type Credit = { name: string | null; me: boolean; chapters: number; provider: string | null };
/** One narration of a page. Several can exist, each with its own audio. */
export type Version = {
  id: string;
  status: Status;
  created_at: string;
  duration_seconds: number | null;
  offline: boolean;
  models: string[];
  cost_usd: number;
  words: number | null;
  chapters_done: number;
  chapters_total: number | null;
  same_text: boolean | null; // null: can't be told
  credits: Credit[];
};
export type Cost = { provider: string; usd: number; high_usd: number; priced: boolean };
export type Estimate = { chapters_total: number; chapters_done: number; audio_seconds: number; costs: Cost[] };
export type Scan = {
  id: string;
  url: string;
  title: string;
  author: string;
  site_name: string;
  words: number;
  chapters: number;
  code_blocks: number;
  tables: number;
  images: number;
  demos: number;
  few_words: boolean;
  max_words: number | null;
  estimate: Estimate;
  versions: Version[];
};
export type ArticleDetail = Article & {
  chapters: Chapter[];
  job: Job | null;
  // Missing from downloads saved by an earlier version of the app.
  credits?: Credit[];
  all_versions?: Version[]; // this one first
  remaining?: Estimate | null;
};
/** What the player needs to know about an article. */
export type Playable = Article & { chapters: Chapter[] };
export type QueueItem = Playable & {
  queued_at: string;
  position_at: string | null; // when position_seconds was reached
};
export type Provider = {
  id: string;
  label: string;
  keys_url: string;
  placeholder: string;
  note: string;
  models: string[];
  has_key: boolean;
  key_hint: string | null;
};
export type Me = {
  username: string;
  has_password: boolean; // false: an account from before passwords, still to choose one
  name: string | null;
  providers: Provider[];
  default_provider: string | null;
  submitted_today: number;
  daily_limit: number;
};

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

/** A read that took too long. */
export class SlowError extends Error {
  constructor() {
    super("The connection is very slow.");
  }
}

// Offline phones often hang rather than fail, so reads are given up on. After
// one that took too long the next ones get longer, for connections that are only slow.
const PATIENCE = 8000;
let patience = PATIENCE;

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  if (method !== "GET") return send<T>(method, path, body);
  try {
    const answer = await send<T>(method, path, body, AbortSignal.timeout(patience));
    patience = PATIENCE;
    return answer;
  } catch (e) {
    if (!(e instanceof DOMException && (e.name === "TimeoutError" || e.name === "AbortError"))) throw e;
    patience = 20_000;
    throw new SlowError();
  }
}

async function send<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const res = await fetch(path, {
    signal,
    method,
    credentials: "same-origin",
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    let message = res.statusText;
    try {
      const data = await res.json();
      if (typeof data.detail === "string") message = data.detail;
      else if (Array.isArray(data.detail)) message = data.detail.map((d: { msg: string }) => d.msg).join("; ");
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, message);
  }
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

export const api = {
  authOptions: () => request<{ signup: boolean }>("GET", "/api/auth/options"),
  signIn: (username: string, password: string) => request<void>("POST", "/api/auth/login", { username, password }),
  signUp: (username: string, password: string) => request<void>("POST", "/api/auth/signup", { username, password }),
  savePassword: (current: string, password: string) => request<void>("PUT", "/api/me/password", { current, new: password }),
  logout: () => request<void>("POST", "/api/auth/logout"),
  me: () => request<Me>("GET", "/api/me"),
  saveKey: (provider: string, key: string) =>
    request<{ saved: boolean; key_hint: string; warning: string | null }>("PUT", `/api/me/keys/${provider}`, { key }),
  deleteKey: (provider: string) => request<void>("DELETE", `/api/me/keys/${provider}`),
  articles: (view: "shared" | "library" | "history" | "unfinished", q = "") =>
    request<Article[]>("GET", `/api/articles?view=${view}&q=${encodeURIComponent(q)}`),
  popular: (limit: number) => request<Article[]>("GET", `/api/articles?sort=popular&limit=${limit}`),
  article: (id: string) => request<ArticleDetail>("GET", `/api/articles/${id}`),
  scan: (url: string) => request<Scan>("POST", "/api/scans", { url }),
  estimate: (scanId: string, max_chapters: number) => request<Scan>("GET", `/api/scans/${scanId}?max_chapters=${max_chapters}`),
  submit: (body: { url: string; scan_id: string; offline: boolean; provider: string | null; max_chapters: number | null; max_usd: number | null; new_version: boolean; queue: boolean }) =>
    request<{ article: Article; existing: boolean }>("POST", "/api/articles", body),
  retry: (id: string, how: { offline?: boolean; provider?: string; max_usd?: number }) =>
    request<Article>("POST", `/api/articles/${id}/retry`, how),
  cancel: (id: string) => request<void>("POST", `/api/articles/${id}/cancel`),
  saveName: (name: string) => request<void>("PUT", "/api/me/name", { name }),
  remove: (id: string) => request<void>("DELETE", `/api/articles/${id}`),
  saveProgress: (id: string, place: { position_seconds: number; finished: boolean; at: string }) =>
    request<void>("PUT", `/api/articles/${id}/progress`, place),
  updateMine: (id: string, change: { in_library?: boolean; finished?: boolean }) =>
    request<void>("PATCH", `/api/articles/${id}/mine`, change),
  queue: () => request<QueueItem[]>("GET", "/api/queue"),
  /** Adds or moves an article: in front of `before`, or to the end. */
  placeInQueue: (id: string, before: string | null) => request<void>("PUT", `/api/queue/${id}`, { before }),
  removeFromQueue: (id: string) => request<void>("DELETE", `/api/queue/${id}`),
};

export const audioUrl = (id: string) => `/api/articles/${id}/audio`;
export const coverUrl = (id: string) => `/api/articles/${id}/cover`;

/** "claude-sonnet-5-5" and "anthropic/claude-sonnet-5.5" both read "Claude Sonnet 5.5". */
export function modelName(m: string): string {
  return m
    .replace(/^[^/]+\//, "")
    .replace(/-(\d+)-(\d+)$/, "-$1.$2")
    .replace(/^gpt-/, "GPT ")
    .split(/[- ]/)
    .map((w) => w.charAt(0).toUpperCase() + w.slice(1))
    .join(" ")
    .replace(/^GPT /, "GPT-");
}

export function formatUsd(usd: number): string {
  if (usd > 0 && usd < 0.01) return "under $0.01";
  return `$${usd.toFixed(2)}`;
}

/** A spending limit to suggest: a little over the high end of the estimate. */
export function suggestedLimit(cost: Cost | undefined): number {
  if (!cost?.priced) return 1;
  return Math.min(50, Math.max(0.05, Math.ceil(cost.high_usd * 20) / 20));
}

export const plural = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : many}`;

export function formatDuration(seconds: number | null | undefined): string {
  if (!seconds && seconds !== 0) return "";
  const s = Math.round(seconds);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (h) return `${h} h ${m} min`;
  if (m) return `${m} min`;
  return `${s} s`;
}

export function clock(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${sec}` : `${m}:${sec}`;
}

export const STAGES = ["fetch", "extract", "chapters", "triage", "images", "adapt", "listing", "speech", "package"];
export const STAGE_LABELS: Record<string, string> = {
  fetch: "Fetching the page",
  extract: "Extracting the article",
  chapters: "Splitting into chapters",
  triage: "Planning the narration",
  images: "Describing images",
  adapt: "Rewriting for listening",
  listing: "Writing the blurb",
  speech: "Recording the voice",
  package: "Packaging the audiobook",
};
