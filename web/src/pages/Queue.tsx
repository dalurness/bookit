import { useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { Link } from "react-router";
import { formatDuration, plural, type QueueItem } from "../api";
import { Cover } from "../Cover";
import { Empty, LibraryTabs, LoadError } from "../lists";
import { PlayIcon, usePlayer } from "../player";
import { beingMade, playable, useQueue, useQueueActions } from "../queue";

const ROW = 72; // px; every row is this tall, so a drag knows which one it is over

export function QueuePage() {
  const { items, error, offline } = useQueue();
  return (
    <div className="space-y-6">
      <LibraryTabs />
      {items ? (
        items.length ? (
          <QueueList items={items} offline={offline} />
        ) : (
          <Empty>
            <p>Your queue is empty. Add articles to it, and they play one after another.</p>
            <div className="mt-4 flex justify-center gap-3">
              <Link to="/discover" className="rounded-full bg-amber-500 px-4 py-2 text-sm font-semibold text-stone-950">Discover articles</Link>
              <Link to="/add" className="rounded-full border border-white/10 px-4 py-2 text-sm">Add a link</Link>
            </div>
          </Empty>
        )
      ) : error ? (
        <LoadError error={error} />
      ) : (
        <p className="text-stone-500">Loading…</p>
      )}
    </div>
  );
}

const secondsLeft = (a: QueueItem) => {
  const total = a.duration_seconds ?? 0;
  return a.position_seconds < total - 5 ? total - a.position_seconds : total;
};

function QueueList({ items, offline }: { items: QueueItem[]; offline: boolean }) {
  const player = usePlayer();
  const { place, remove, error } = useQueueActions();
  const [drag, setDrag] = useState<{ id: string; from: number; dy: number } | null>(null);
  const startY = useRef(0);

  const playing = items.find((a) => a.id === player.article?.id);
  const first = playing ?? items.find(playable);
  const left = items.reduce((sum, a) => sum + secondsLeft(a), 0);
  const to = drag && Math.max(0, Math.min(items.length - 1, drag.from + Math.round(drag.dy / ROW)));

  const move = (from: number, target: number) => {
    if (target < 0 || target >= items.length || target === from) return;
    const others = items.filter((_, i) => i !== from);
    place(items[from], others[target]?.id ?? null);
  };

  const handle = (a: QueueItem, i: number) => ({
    onPointerDown: (e: PointerEvent) => {
      if (e.button !== 0) return;
      e.currentTarget.setPointerCapture(e.pointerId);
      startY.current = e.pageY;
      setDrag({ id: a.id, from: i, dy: 0 });
    },
    onPointerMove: (e: PointerEvent) => {
      if (drag?.id !== a.id) return;
      if (e.clientY > window.innerHeight - 130) window.scrollBy(0, 12);
      else if (e.clientY < 130) window.scrollBy(0, -12);
      setDrag({ ...drag, dy: e.pageY - startY.current });
    },
    onPointerUp: () => {
      if (drag?.id !== a.id) return;
      // Found again by id, because the list may have changed during the drag.
      const from = items.findIndex((x) => x.id === a.id);
      if (from >= 0 && to !== null) move(from, to);
      setDrag(null);
    },
    onPointerCancel: () => setDrag(null),
    onKeyDown: (e: KeyboardEvent) => {
      if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
      e.preventDefault();
      move(i, e.key === "ArrowUp" ? i - 1 : i + 1);
    },
  });

  // How far a row steps aside for the one being dragged.
  const shift = (i: number) => {
    if (!drag || to === null) return 0;
    if (i === drag.from) return drag.dy;
    if (i > drag.from && i <= to) return -ROW;
    if (i < drag.from && i >= to) return ROW;
    return 0;
  };

  return (
    <>
      <div className="flex items-center gap-4">
        <button
          onClick={() => first && (playing ? player.toggle() : player.play(first))}
          disabled={!first}
          className="flex items-center gap-2 rounded-full bg-amber-500 px-5 py-2.5 font-semibold text-stone-950 hover:bg-amber-400 disabled:opacity-50"
        >
          <PlayIcon playing={!!playing && player.playing} className="h-5 w-5" />
          {playing && player.playing ? "Pause" : "Play"}
        </button>
        <p className="text-sm text-stone-400">
          {plural(items.length, "article")}
          {left > 0 && ` · ${formatDuration(left)} left`}
        </p>
      </div>
      {offline && <p className="text-sm text-stone-300">No connection. Downloaded articles still play in this order; changing the queue has to wait.</p>}
      {error && <p className="text-sm text-red-400">Couldn't change the queue: {error.message}</p>}
      <ol className="rounded-xl bg-white/[0.03]">
        {items.map((a, i) => {
          const here = a.id === playing?.id;
          const dragged = drag?.id === a.id;
          return (
            <li
              key={a.id}
              style={{ height: ROW, transform: `translateY(${shift(i)}px)` }}
              className={`flex items-center ${dragged ? "relative z-10 rounded-xl bg-stone-800 shadow-xl" : drag ? "transition-transform" : ""}`}
            >
              <button
                {...handle(a, i)}
                aria-label={`Move ${a.title}, number ${i + 1}. Use the up and down arrow keys.`}
                className="flex h-full w-11 shrink-0 cursor-grab touch-none items-center justify-center text-stone-500 hover:text-stone-200 active:cursor-grabbing"
              >
                <svg viewBox="0 0 24 24" className="h-5 w-5" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M5 9h14M5 15h14" /></svg>
              </button>
              <button
                onClick={() => (here ? player.toggle() : player.play(a))}
                disabled={!playable(a)}
                aria-label={`${here && player.playing ? "Pause" : "Play"} ${a.title}`}
                className="group relative w-12 shrink-0"
              >
                <Cover article={a} className="rounded-md" />
                {playable(a) && (
                  <span className="absolute inset-0 flex items-center justify-center rounded-md bg-black/45 text-white group-hover:bg-black/60">
                    <PlayIcon playing={here && player.playing} className="h-6 w-6" />
                  </span>
                )}
              </button>
              <Link to={`/a/${a.id}`} className="min-w-0 flex-1 px-3 py-2">
                <span className={`block truncate text-sm font-medium ${here ? "text-amber-400" : ""}`}>{a.title}</span>
                <span className="block truncate text-xs text-stone-400">{describe(a)}</span>
              </Link>
              <button onClick={() => remove(a.id)} aria-label={`Remove ${a.title} from the queue`} className="flex h-full w-11 shrink-0 items-center justify-center text-stone-500 hover:text-stone-200">
                <svg viewBox="0 0 24 24" className="h-5 w-5" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M6 6l12 12M18 6L6 18" /></svg>
              </button>
            </li>
          );
        })}
      </ol>
      <p className="text-xs text-stone-500">Articles leave the queue when you finish them. Ones without audio yet are skipped until they're ready.</p>
    </>
  );
}

function describe(a: QueueItem): string {
  if (beingMade(a)) return a.chapters_total ? `Being made · ${a.chapters_done} of ${plural(a.chapters_total, "chapter")}` : "Being made";
  if (a.status !== "ready") return a.status === "failed" ? "Failed. Open it to try again." : "Stopped. Open it to continue.";
  const started = a.position_seconds > 5 && secondsLeft(a) < (a.duration_seconds ?? 0);
  return [a.author || a.site_name, started ? `${formatDuration(secondsLeft(a))} left` : formatDuration(a.duration_seconds)].filter(Boolean).join(" · ");
}
