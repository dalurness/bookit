// A small typed client for the Bookit API. Cookies carry the session.

export type Section = { title: string; start: number };
export type Chapter = { title: string; start: number; end: number; sections: Section[] };
export type LogEntry = { t: string; msg: string };
export type Job = {
  id: string;
  status: "queued" | "running" | "done" | "failed";
  stage: string | null;
  error: string | null;
  cost_usd: number;
  mine: boolean;
  offline: boolean;
  provider: string | null;
  log: LogEntry[];
  created_at: string;
  finished_at: string | null;
};
export type Article = {
  id: string;
  url: string;
  status: "queued" | "running" | "ready" | "failed";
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
};
export type ArticleDetail = Article & { chapters: Chapter[]; job: Job | null };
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
  email: string;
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

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    // Offline phones often hang rather than fail, so give up on reads.
    signal: method === "GET" ? AbortSignal.timeout(8000) : undefined,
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
  requestLink: (email: string) => request<{ sent: boolean; dev_link?: string }>("POST", "/api/auth/request", { email }),
  logout: () => request<void>("POST", "/api/auth/logout"),
  me: () => request<Me>("GET", "/api/me"),
  saveKey: (provider: string, key: string) =>
    request<{ saved: boolean; key_hint: string; warning: string | null }>("PUT", `/api/me/keys/${provider}`, { key }),
  deleteKey: (provider: string) => request<void>("DELETE", `/api/me/keys/${provider}`),
  articles: (view: "shared" | "library" | "history", q = "") =>
    request<Article[]>("GET", `/api/articles?view=${view}&q=${encodeURIComponent(q)}`),
  popular: (limit: number) => request<Article[]>("GET", `/api/articles?sort=popular&limit=${limit}`),
  article: (id: string) => request<ArticleDetail>("GET", `/api/articles/${id}`),
  submit: (url: string, offline: boolean, max_chapters: number | null, provider: string | null) =>
    request<{ article: Article; existing: boolean }>("POST", "/api/articles", { url, offline, max_chapters, provider }),
  retry: (id: string, how: { offline?: boolean; provider?: string } = {}) =>
    request<Article>("POST", `/api/articles/${id}/retry`, how),
  remove: (id: string) => request<void>("DELETE", `/api/articles/${id}`),
  saveProgress: (id: string, place: { position_seconds: number; finished: boolean; at: string }) =>
    request<void>("PUT", `/api/articles/${id}/progress`, place),
  updateMine: (id: string, change: { in_library?: boolean; finished?: boolean }) =>
    request<void>("PATCH", `/api/articles/${id}/mine`, change),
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
