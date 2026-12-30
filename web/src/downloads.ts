// Audiobooks saved on this device, for listening without a connection.
//
// Each download is three entries in one Cache: the audio and the cover under
// their API addresses, which the service worker answers from here (see
// vite.config.ts), and a small JSON record, written last, that marks the
// download as complete. The browser keeps all of it or none of it.
//
// What someone is listening to is saved the same way without being asked for,
// so a poor connection doesn't interrupt it. Those copies are marked `auto` and
// deleted a day after they were last played.

import { useEffect, useSyncExternalStore } from "react";
import { audioUrl, coverUrl, type ArticleDetail, type Playable } from "./api";

const CACHE = "bookit-downloads";
const recordUrl = (id: string) => `/downloads/${id}.json`;

export type Download = { article: ArticleDetail; bytes: number; savedAt: string; auto?: { usedAt: string } };
export type Active = { received: number; total: number | null };
type State = {
  ready: boolean; // the saved list has been read
  saved: Download[]; // the ones asked for, newest first
  kept: Download[]; // the ones saved while listening
  active: Record<string, Active>;
  errors: Record<string, string>;
};

// Browsers only offer Cache on https:// and localhost.
export const downloadsSupported = "caches" in globalThis;

let state: State = { ready: !downloadsSupported, saved: [], kept: [], active: {}, errors: {} };
const listeners = new Set<() => void>();
const running = new Map<string, { abort: AbortController; auto: boolean }>();
const all = () => [...state.saved, ...state.kept];

function set(patch: Partial<State>) {
  state = { ...state, ...patch };
  listeners.forEach((l) => l());
}

function without<T>(record: Record<string, T>, id: string): Record<string, T> {
  const { [id]: _, ...rest } = record;
  return rest;
}

export function useDownloads(): State {
  return useSyncExternalStore(
    (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    () => state,
  );
}

async function readSaved(): Promise<Download[]> {
  const cache = await caches.open(CACHE);
  const records = (await cache.keys()).filter((r) => new URL(r.url).pathname.startsWith("/downloads/"));
  const saved = await Promise.all(records.map(async (r) => (await cache.match(r))?.json() as Promise<Download | undefined>));
  return saved.filter((d) => d !== undefined).sort((a, b) => b.savedAt.localeCompare(a.savedAt));
}

export async function refreshDownloads(): Promise<void> {
  if (!downloadsSupported) return;
  const found = await readSaved().catch(() => []);
  set({ saved: found.filter((d) => !d.auto), kept: found.filter((d) => d.auto), ready: true });
}

/** Whether an article can be played without a connection. */
export const onDevice = (id: string) => all().some((d) => d.article.id === id);

export async function savedArticle(id: string): Promise<ArticleDetail | undefined> {
  if (!downloadsSupported) return undefined;
  const hit = await (await caches.open(CACHE)).match(recordUrl(id));
  return hit ? ((await hit.json()) as Download).article : undefined;
}

/** Keeps a download's record in step with the server: place, read mark, library. */
export async function updateSaved(article: ArticleDetail): Promise<void> {
  const old = all().find((d) => d.article.id === article.id);
  if (!old) return;
  await putRecord({ ...old, article });
  await refreshDownloads();
}

async function putRecord(d: Download) {
  const cache = await caches.open(CACHE);
  await cache.put(recordUrl(d.article.id), new Response(JSON.stringify(d), { headers: { "Content-Type": "application/json" } }));
}

export async function download(article: ArticleDetail): Promise<void> {
  const { id } = article;
  const kept = state.kept.find((d) => d.article.id === id);
  if (kept) {
    // It is already here from listening to it, so only stop it from being deleted.
    navigator.storage?.persist?.().catch(() => {});
    await putRecord({ article, bytes: kept.bytes, savedAt: new Date().toISOString() });
    return refreshDownloads();
  }
  const job = running.get(id);
  if (job) job.auto = false; // being saved while listening: carry on, but show it
  else await save(article, false);
}

async function save(article: ArticleDetail, auto: boolean): Promise<void> {
  const { id } = article;
  if (!downloadsSupported || running.has(id)) return;
  const abort = new AbortController();
  const job = { abort, auto };
  running.set(id, job);
  let received = 0;
  const total = article.audio_bytes;
  const show = () => job.auto || set({ active: { ...state.active, [id]: { received, total } } });
  set({ errors: without(state.errors, id) });
  show();
  try {
    // Ask the browser not to clear downloads when the disk fills up. It may say no.
    if (!auto) navigator.storage?.persist?.().catch(() => {});
    const { usage, quota } = await storageEstimate();
    if (total && quota !== null && usage !== null && total > quota - usage) throw new DOMException("", "QuotaExceededError");

    const cache = await caches.open(CACHE);
    // The query keeps the service worker out of the way of the download itself.
    const res = await fetch(`${audioUrl(id)}?download`, { signal: abort.signal, priority: auto ? "low" : "auto" });
    if (!res.ok || !res.body) throw new Error(`The server answered ${res.status}.`);
    let shown = 0;
    const counted = res.body.pipeThrough(
      new TransformStream<Uint8Array, Uint8Array>({
        transform(chunk, out) {
          received += chunk.byteLength;
          if (Date.now() - shown > 200) {
            shown = Date.now();
            show();
          }
          out.enqueue(chunk);
        },
      }),
    );
    // The same tag as the server gives it, as a player may switch to this copy midway.
    const headers = new Headers({ "Content-Type": "audio/mp4" });
    const etag = res.headers.get("ETag");
    if (etag) headers.set("ETag", etag);
    // Streamed to disk, so a long audiobook never has to fit in memory.
    await cache.put(audioUrl(id), new Response(counted, { headers }));
    if (total && received !== total) throw new Error("The download was cut short.");
    let bytes = received;
    if (article.has_cover) {
      const cover = await fetch(`${coverUrl(id)}?download`, { signal: abort.signal });
      if (cover.ok) {
        const image = await cover.blob();
        bytes += image.size;
        await cache.put(coverUrl(id), new Response(image));
      }
    }
    abort.signal.throwIfAborted();
    const savedAt = new Date().toISOString();
    await putRecord({ article, bytes, savedAt, ...(job.auto && { auto: { usedAt: savedAt } }) });
  } catch (e) {
    await dropEntries(id).catch(() => {});
    if (!abort.signal.aborted && !job.auto) set({ errors: { ...state.errors, [id]: describe(e) } });
  } finally {
    running.delete(id);
    set({ active: without(state.active, id) });
    await refreshDownloads();
  }
}

function describe(e: unknown): string {
  if (e instanceof DOMException && e.name === "QuotaExceededError") {
    return "There isn't enough space for this one. Delete some downloads and try again.";
  }
  if (e instanceof TypeError) return "The connection dropped. Try again when you're back online.";
  return e instanceof Error ? e.message : String(e);
}

async function dropEntries(id: string) {
  const cache = await caches.open(CACHE);
  await Promise.all([recordUrl(id), audioUrl(id), coverUrl(id)].map((u) => cache.delete(u)));
}

export const cancelDownload = (id: string) => running.get(id)?.abort.abort();

export async function removeDownload(id: string): Promise<void> {
  await dropEntries(id);
  await refreshDownloads();
}

export async function removeAllDownloads(): Promise<void> {
  running.forEach((job) => job.abort.abort());
  if (downloadsSupported) await caches.delete(CACHE);
  await refreshDownloads();
}

const KEEP_MS = 24 * 3600_000;
const MAX_TRIES = 3; // each one starts from the beginning, so don't use up someone's data
const tries = new Map<string, number>();

async function keep(article: Playable): Promise<void> {
  const { id } = article;
  if (!state.ready || state.saved.some((d) => d.article.id === id)) return;
  const kept = state.kept.find((d) => d.article.id === id);
  if (kept?.auto) {
    if (Date.now() - Date.parse(kept.auto.usedAt) > 10 * 60_000) {
      await putRecord({ ...kept, auto: { usedAt: new Date().toISOString() } });
      await refreshDownloads();
    }
    return;
  }
  const { connection } = navigator as { connection?: { saveData?: boolean } };
  if (connection?.saveData || !navigator.onLine || running.has(id)) return;
  const n = tries.get(id) ?? 0;
  if (n >= MAX_TRIES) return;
  tries.set(id, n + 1);
  await save({ job: null, ...article }, true);
  if (state.kept.some((d) => d.article.id === id)) tries.delete(id);
}

/** Deletes copies that haven't been played for a day, other than the current one. */
async function expireKept(current: string | undefined): Promise<void> {
  const old = state.kept.filter((d) => d.article.id !== current && Date.now() - Date.parse(d.auto!.usedAt) > KEEP_MS);
  if (!old.length) return;
  await Promise.all(old.map((d) => dropEntries(d.article.id)));
  await refreshDownloads();
}

/** Saves what is playing to this device, and clears out what no longer is. */
export function useKeepWhileListening(article: Playable | null, playing: boolean): void {
  const id = article?.id;
  const { ready } = useDownloads();
  useEffect(() => {
    // Only what is being listened to is worth the connection.
    running.forEach((job, other) => {
      if (!job.auto || other === id) return;
      job.abort.abort();
      tries.delete(other); // it didn't fail
    });
    if (!ready) return;
    void expireKept(id);
    const timer = window.setInterval(() => void expireKept(id), 3600_000);
    return () => window.clearInterval(timer);
  }, [id, ready]);
  useEffect(() => {
    if (!article || !playing) return;
    // Not straight away: the player gets the connection to itself first, and
    // trying out a few articles or versions doesn't save them all.
    const again = () => void keep(article);
    const first = window.setTimeout(again, 10_000);
    const timer = window.setInterval(again, 60_000);
    return () => {
      window.clearTimeout(first);
      window.clearInterval(timer);
    };
  }, [id, playing]);
}

/** What the browser says about space. The quota is an upper limit, not a promise. */
export async function storageEstimate(): Promise<{ usage: number | null; quota: number | null; persisted: boolean }> {
  const [estimate, persisted] = await Promise.all([
    navigator.storage?.estimate?.().catch(() => undefined),
    navigator.storage?.persisted?.().catch(() => false),
  ]);
  return { usage: estimate?.usage ?? null, quota: estimate?.quota ?? null, persisted: persisted ?? false };
}

export function formatBytes(n: number): string {
  if (n < 1e6) return `${Math.max(1, Math.round(n / 1e3))} KB`;
  if (n < 1e9) return `${(n / 1e6).toFixed(n < 1e7 ? 1 : 0)} MB`;
  return `${(n / 1e9).toFixed(n < 1e10 ? 1 : 0)} GB`;
}

void refreshDownloads();
