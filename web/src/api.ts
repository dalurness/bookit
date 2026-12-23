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
};
export type ArticleDetail = Article & { chapters: Chapter[]; job: Job | null };
export type Me = {
  email: string;
  has_anthropic_key: boolean;
  anthropic_key_hint: string | null;
  anthropic_key_updated_at: string | null;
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
  saveKey: (key: string) =>
    request<{ saved: boolean; anthropic_key_hint: string; warning: string | null }>("PUT", "/api/me/anthropic-key", { key }),
  deleteKey: () => request<void>("DELETE", "/api/me/anthropic-key"),
  articles: (q = "") => request<Article[]>("GET", `/api/articles${q ? `?q=${encodeURIComponent(q)}` : ""}`),
  popular: (limit: number) => request<Article[]>("GET", `/api/articles?sort=popular&limit=${limit}`),
  article: (id: string) => request<ArticleDetail>("GET", `/api/articles/${id}`),
  submit: (url: string, offline: boolean, max_chapters: number | null) =>
    request<{ article: Article; existing: boolean }>("POST", "/api/articles", { url, offline, max_chapters }),
  retry: (id: string, offline?: boolean) => request<Article>("POST", `/api/articles/${id}/retry`, { offline }),
  remove: (id: string) => request<void>("DELETE", `/api/articles/${id}`),
  saveProgress: (id: string, position_seconds: number, finished = false) =>
    request<void>("PUT", `/api/articles/${id}/progress`, { position_seconds, finished }),
};

export const audioUrl = (id: string) => `/api/articles/${id}/audio`;
export const coverUrl = (id: string) => `/api/articles/${id}/cover`;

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
