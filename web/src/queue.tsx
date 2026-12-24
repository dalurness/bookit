// The listening queue: kept on the server, so it is the same on every device,
// with the last answer remembered here for when there is no connection.

import { useCallback } from "react";
import { useIsMutating, useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { api, ApiError, type Article, type QueueItem } from "./api";
import { finishedSince, withNewestPlace } from "./progress";

type Queue = { items: QueueItem[]; offline: boolean };
type Change = { id: string; before: string | null } | { id: string; remove: true };

const KEY = ["queue"];
const STORE = "bookit.queue";

function remembered(): QueueItem[] | undefined {
  try {
    return JSON.parse(localStorage.getItem(STORE) ?? "null") ?? undefined;
  } catch {
    return undefined;
  }
}

export const forgetQueue = () => localStorage.removeItem(STORE);

async function load(): Promise<Queue> {
  try {
    const items = await api.queue();
    try {
      localStorage.setItem(STORE, JSON.stringify(items));
    } catch {
      /* storage is full; it just won't be there offline */
    }
    return { items, offline: false };
  } catch (e) {
    const items = e instanceof ApiError ? undefined : remembered();
    if (!items) throw e;
    return { items, offline: true };
  }
}

/** Leaves out what was finished here but the server doesn't know about yet. */
const current = (items: QueueItem[]) => items.filter((a) => !finishedSince(a.id, a.queued_at)).map(withNewestPlace);

export const beingMade = (a: Article) => a.status === "queued" || a.status === "running";
export const playable = (a: QueueItem) => a.status === "ready" && a.chapters.length > 0;

export function useQueue() {
  const query = useQuery({
    queryKey: KEY,
    queryFn: load,
    // Notice when an article is ready to play, or the connection is back.
    refetchInterval: (q) => (q.state.data?.offline ? 15_000 : q.state.data?.items.some(beingMade) ? 5000 : false),
  });
  return { ...query, items: query.data && current(query.data.items), offline: query.data?.offline ?? false };
}

/** The queue as it is right now, for code that runs outside of rendering. */
export function readQueue(qc: QueryClient): Queue {
  const data = qc.getQueryData<Queue>(KEY);
  return { items: current(data?.items ?? []), offline: data?.offline ?? false };
}

export function useQueueActions() {
  const qc = useQueryClient();
  const { mutate, error } = useMutation({
    mutationKey: KEY,
    scope: { id: "queue" }, // in the order they were made
    mutationFn: (c: Change) => ("remove" in c ? api.removeFromQueue(c.id) : api.placeInQueue(c.id, c.before)),
    // Also undoes the change on screen if the server never got it.
    onSettled: () => {
      if (qc.isMutating({ mutationKey: KEY }) === 1) return qc.invalidateQueries({ queryKey: KEY });
    },
  });

  // Shown straight away, before the server has answered.
  const show = useCallback(
    (update: (items: QueueItem[]) => QueueItem[]) => {
      void qc.cancelQueries({ queryKey: KEY });
      qc.setQueryData<Queue>(KEY, (old) => old && { ...old, items: update(old.items) });
    },
    [qc],
  );

  /** Adds an article, or moves it: in front of `before`, or to the end. */
  const place = useCallback(
    (a: Article, before: string | null = null) => {
      show((items) => {
        const item = items.find((x) => x.id === a.id) ?? { chapters: [], ...a, queued_at: new Date().toISOString(), position_at: null };
        const others = items.filter((x) => x.id !== a.id);
        const at = others.findIndex((x) => x.id === before);
        return at < 0 ? [...others, item] : [...others.slice(0, at), item, ...others.slice(at)];
      });
      mutate({ id: a.id, before });
    },
    [show, mutate],
  );

  const remove = useCallback(
    (id: string) => {
      show((items) => items.filter((x) => x.id !== id));
      mutate({ id, remove: true });
    },
    [show, mutate],
  );

  return { place, remove, error };
}

export function QueueButton({ article, className }: { article: Article; className: string }) {
  const { items } = useQueue();
  const { place, remove, error } = useQueueActions();
  const saving = useIsMutating({ mutationKey: KEY }) > 0;
  const queued = items?.some((x) => x.id === article.id);
  return (
    <>
      <button onClick={() => (queued ? remove(article.id) : place(article))} disabled={!items} className={className}>
        {queued ? "✓ In queue · remove" : "Add to queue"}
      </button>
      {error && !saving && <p className="order-last w-full text-sm text-red-400">Couldn't change the queue: {error.message}</p>}
    </>
  );
}

/** The small round version, for lists and covers. */
export function QueueToggle({ article, className = "" }: { article: Article; className?: string }) {
  const { items } = useQueue();
  const { place, remove } = useQueueActions();
  if (!items) return null;
  const queued = items.some((x) => x.id === article.id);
  return (
    <button
      onClick={() => (queued ? remove(article.id) : place(article))}
      aria-pressed={queued}
      aria-label={`${queued ? "Remove from" : "Add to"} queue: ${article.title}`}
      title={queued ? "Remove from queue" : "Add to queue"}
      className={`flex h-10 w-10 items-center justify-center rounded-full ${queued ? "bg-amber-500 text-stone-950" : "bg-stone-950/75 text-stone-100 hover:bg-stone-800"} ${className}`}
    >
      <svg viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
        {queued ? <path d="M5 12.5l4.5 4.5L19 7.5" /> : <path d="M4 6h16M4 12h9M4 18h9M18 11v8M14 15h8" />}
      </svg>
    </button>
  );
}
