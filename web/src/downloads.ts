// Audiobooks saved on this device, for listening without a connection.
//
// Each download is three entries in one Cache: the audio and the cover under
// their API addresses, which the service worker answers from here (see
// vite.config.ts), and a small JSON record, written last, that marks the
// download as complete. The browser keeps all of it or none of it.

import { useSyncExternalStore } from "react";
import { audioUrl, coverUrl, type ArticleDetail } from "./api";

const CACHE = "bookit-downloads";
const recordUrl = (id: string) => `/downloads/${id}.json`;

export type Download = { article: ArticleDetail; bytes: number; savedAt: string };
export type Active = { received: number; total: number | null };
type State = {
  ready: boolean; // the saved list has been read
  saved: Download[]; // newest first
  active: Record<string, Active>;
  errors: Record<string, string>;
};

// Browsers only offer Cache on https:// and localhost.
export const downloadsSupported = "caches" in globalThis;

let state: State = { ready: !downloadsSupported, saved: [], active: {}, errors: {} };
const listeners = new Set<() => void>();
const aborts = new Map<string, AbortController>();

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
  set({ saved: await readSaved().catch(() => []), ready: true });
}

export async function savedArticle(id: string): Promise<ArticleDetail | undefined> {
  if (!downloadsSupported) return undefined;
  const hit = await (await caches.open(CACHE)).match(recordUrl(id));
  return hit ? ((await hit.json()) as Download).article : undefined;
}

/** Keeps a download's record in step with the server: place, read mark, library. */
export async function updateSaved(article: ArticleDetail): Promise<void> {
  const old = state.saved.find((d) => d.article.id === article.id);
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
  if (!downloadsSupported || state.active[id]) return;
  const abort = new AbortController();
  aborts.set(id, abort);
  let received = 0;
  const total = article.audio_bytes;
  set({ active: { ...state.active, [id]: { received, total } }, errors: without(state.errors, id) });
  try {
    // Ask the browser not to clear downloads when the disk fills up. It may say no.
    navigator.storage?.persist?.().catch(() => {});
    const { usage, quota } = await storageEstimate();
    if (total && quota !== null && usage !== null && total > quota - usage) throw new DOMException("", "QuotaExceededError");

    const cache = await caches.open(CACHE);
    // The query keeps the service worker out of the way of the download itself.
    const res = await fetch(`${audioUrl(id)}?download`, { signal: abort.signal });
    if (!res.ok || !res.body) throw new Error(`The server answered ${res.status}.`);
    let shown = 0;
    const counted = res.body.pipeThrough(
      new TransformStream<Uint8Array, Uint8Array>({
        transform(chunk, out) {
          received += chunk.byteLength;
          if (Date.now() - shown > 200) {
            shown = Date.now();
            set({ active: { ...state.active, [id]: { received, total } } });
          }
          out.enqueue(chunk);
        },
      }),
    );
    // Streamed to disk, so a long audiobook never has to fit in memory.
    await cache.put(audioUrl(id), new Response(counted, { headers: { "Content-Type": "audio/mp4" } }));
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
    await putRecord({ article, bytes, savedAt: new Date().toISOString() });
  } catch (e) {
    await dropEntries(id).catch(() => {});
    if (!abort.signal.aborted) set({ errors: { ...state.errors, [id]: describe(e) } });
  } finally {
    aborts.delete(id);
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

export const cancelDownload = (id: string) => aborts.get(id)?.abort();

export async function removeDownload(id: string): Promise<void> {
  await dropEntries(id);
  await refreshDownloads();
}

export async function removeAllDownloads(): Promise<void> {
  aborts.forEach((a) => a.abort());
  if (downloadsSupported) await caches.delete(CACHE);
  await refreshDownloads();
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
