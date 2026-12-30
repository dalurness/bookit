import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router";
import { audioUrl, clock, coverUrl, type Article, type Chapter, type Playable } from "./api";
import { Cover } from "./Cover";
import { useDownloads } from "./downloads";
import { atEnd, findLastPlayed, lastPlayed, rememberLast } from "./last";
import { savePlace } from "./progress";
import { playable, readQueue, useQueue, useQueueActions } from "./queue";

// One <audio> element for the whole app, so playback continues while the
// listener browses. Lock-screen controls come from the Media Session API.

const SPEEDS = [0.8, 1, 1.15, 1.3, 1.5, 1.75, 2, 2.5];
const SLEEP_OPTIONS = [0, 15, 30, 45, 60];

type PlayerState = {
  article: Playable | null;
  upNext: Playable | undefined; // plays by itself after this one
  playing: boolean;
  time: number;
  duration: number;
  rate: number;
  sleepAt: number | null; // epoch ms
  expanded: boolean;
  play: (article: Playable, at?: number) => void;
  /** Goes to the next article now, keeping this one for the end of the queue. */
  playNext: () => void;
  toggle: () => void;
  seek: (t: number) => void;
  skip: (delta: number) => void;
  setRate: (r: number) => void;
  setSleep: (minutes: number) => void;
  setExpanded: (v: boolean) => void;
};

const Ctx = createContext<PlayerState | null>(null);

export function usePlayer(): PlayerState {
  const v = useContext(Ctx);
  if (!v) throw new Error("usePlayer outside PlayerProvider");
  return v;
}

export function chapterAt(chapters: Chapter[], t: number): number {
  let idx = 0;
  chapters.forEach((c, i) => {
    if (t >= c.start - 0.25) idx = i;
  });
  return idx;
}

/** Where Play starts: the saved place, or the beginning once the end was reached. */
export function resumePoint(a: Article): number {
  return a.position_seconds > 5 && !atEnd(a) ? a.position_seconds : 0;
}

export function PlayerProvider({ username, children }: { username: string; children: ReactNode }) {
  const audio = useRef<HTMLAudioElement | null>(null);
  if (audio.current === null && typeof Audio !== "undefined") {
    audio.current = new Audio();
    audio.current.preload = "metadata";
    // Needed for the service worker to answer Range requests from a download.
    audio.current.crossOrigin = "anonymous";
  }
  const qc = useQueryClient();
  // Starts with what was played last. Its audio is only loaded once it is used.
  const [article, setArticle] = useState(() => lastPlayed(username));
  const [playing, setPlaying] = useState(false);
  const [time, setTime] = useState(() => (article ? resumePoint(article) : 0));
  const [duration, setDuration] = useState(article?.duration_seconds ?? 0);
  const [rate, setRateState] = useState(() => Number(localStorage.getItem("bookit.rate")) || 1);
  const [sleepAt, setSleepAt] = useState<number | null>(null);
  const [expanded, setExpanded] = useState(false);
  const lastSaved = useRef(0);
  const savedTime = useRef<number | null>(null); // of what is loaded
  const loaded = useRef<Playable | null>(null); // what the audio element holds, ahead of rendering
  const { saved: downloads } = useDownloads();
  const { place } = useQueueActions();
  // Until something is loaded here, follow what was played on other devices.
  const { data: last } = useQuery({
    queryKey: ["articles", "last", username],
    queryFn: () => findLastPlayed(username),
    enabled: loaded.current === null,
  });
  useEffect(() => {
    if (last === undefined || loaded.current) return;
    setArticle(last);
    setTime(last ? resumePoint(last) : 0);
    setDuration(last?.duration_seconds ?? 0);
    if (!last) setExpanded(false);
  }, [last]);
  useQueue(); // keeps it up to date while something plays, whatever page is open

  // The first article in the queue that can play now: without a connection,
  // only downloads can.
  const findNext = useCallback(
    (after: string | undefined) => {
      const { items, offline } = readQueue(qc);
      const connected = navigator.onLine && !offline;
      return items.find((a) => a.id !== after && playable(a) && (connected || downloads.some((d) => d.article.id === a.id)));
    },
    [qc, downloads],
  );

  const save = useCallback(
    (force = false) => {
      const el = audio.current;
      const article = loaded.current;
      if (!el || !article) return;
      const now = Date.now();
      if (!force && now - lastSaved.current < 10_000) return;
      lastSaved.current = now;
      savedTime.current = el.currentTime;
      rememberLast(username, { ...article, position_seconds: el.currentTime });
      const finished = el.duration > 0 && el.currentTime >= el.duration - 2;
      void savePlace(article.id, el.currentTime, finished).then(() => {
        if (!force) return;
        qc.invalidateQueries({ queryKey: ["articles"] });
        qc.invalidateQueries({ queryKey: ["article", article.id] });
        if (finished) qc.invalidateQueries({ queryKey: ["queue"] });
      });
    },
    [qc, username],
  );

  useEffect(() => {
    const el = audio.current;
    if (!el) return;
    const onTime = () => {
      setTime(el.currentTime);
      save();
    };
    const onPlay = () => setPlaying(true);
    const onPause = () => {
      setPlaying(false);
      save(true);
    };
    const onMeta = () => setDuration(el.duration);
    // The audio couldn't be loaded, such as without a connection. Back to
    // waiting, so that the next press of Play loads it again.
    const onError = () => {
      if (el.readyState > 0) save(true);
      loaded.current = null;
      setPlaying(false);
    };
    el.addEventListener("error", onError);
    el.addEventListener("timeupdate", onTime);
    el.addEventListener("play", onPlay);
    el.addEventListener("pause", onPause);
    el.addEventListener("loadedmetadata", onMeta);
    return () => {
      el.removeEventListener("error", onError);
      el.removeEventListener("timeupdate", onTime);
      el.removeEventListener("play", onPlay);
      el.removeEventListener("pause", onPause);
      el.removeEventListener("loadedmetadata", onMeta);
    };
  }, [save]);

  const load = useCallback(
    (a: Playable, start: number) => {
      const el = audio.current;
      if (!el) return;
      if (loaded.current && !el.ended) save(true);
      loaded.current = a;
      savedTime.current = null;
      el.src = audioUrl(a.id);
      el.currentTime = start;
      el.playbackRate = rate;
      setTime(start);
      setDuration(a.duration_seconds ?? 0);
      setArticle(a);
      rememberLast(username, { ...a, position_seconds: start });
    },
    [rate, save, username],
  );

  const play = useCallback(
    (a: Playable, at?: number) => {
      const el = audio.current;
      if (!el) return;
      if (loaded.current?.id !== a.id) {
        load(a, at ?? resumePoint(a));
      } else if (at !== undefined) {
        el.currentTime = at;
      }
      el.playbackRate = rate;
      el.play().catch(() => {});
      // What is playing leads the queue, so it is what Play resumes next time.
      const { items } = readQueue(qc);
      if (items.some((x) => x.id === a.id) && items[0].id !== a.id) place(a, items[0].id);
    },
    [rate, load, qc, place],
  );

  const playNext = useCallback(() => {
    const now = loaded.current ?? article;
    const next = findNext(now?.id);
    if (!next) return;
    if (now && readQueue(qc).items.some((a) => a.id === now.id)) place(now);
    play(next);
  }, [article, findNext, place, play, qc]);

  // Straight from the event, without waiting for anything: phones only let a
  // page with the screen off go on playing if the next audio starts at once.
  useEffect(() => {
    const el = audio.current;
    if (!el) return;
    const onEnded = () => {
      save(true);
      const next = findNext(loaded.current?.id);
      if (next) play(next);
    };
    el.addEventListener("ended", onEnded);
    return () => el.removeEventListener("ended", onEnded);
  }, [save, findNext, play]);

  const toggle = useCallback(() => {
    const el = audio.current;
    if (!el || !article) return;
    if (!loaded.current) play(article, time);
    else if (el.paused) el.play().catch(() => {});
    else el.pause();
  }, [article, play, time]);

  const seek = useCallback((t: number) => {
    const el = audio.current;
    if (!el) return;
    if (!loaded.current && article) return load(article, Math.max(0, Math.min(t, article.duration_seconds ?? t)));
    el.currentTime = Math.max(0, Math.min(t, el.duration || t));
    setTime(el.currentTime);
  }, [article, load]);

  const skip = useCallback(
    (d: number) => audio.current && seek((loaded.current ? audio.current.currentTime : time) + d),
    [seek, time],
  );

  const setRate = useCallback((r: number) => {
    setRateState(r);
    localStorage.setItem("bookit.rate", String(r));
    if (audio.current) audio.current.playbackRate = r;
  }, []);

  const setSleep = useCallback((minutes: number) => {
    setSleepAt(minutes ? Date.now() + minutes * 60_000 : null);
  }, []);

  // Sleep timer: fade out over the last 10 seconds, then pause.
  useEffect(() => {
    if (!sleepAt) return;
    const id = window.setInterval(() => {
      const el = audio.current;
      if (!el) return;
      const left = sleepAt - Date.now();
      if (left <= 0) {
        el.pause();
        el.volume = 1;
        setSleepAt(null);
      } else if (left < 10_000) {
        el.volume = Math.max(0.05, left / 10_000);
      }
    }, 500);
    return () => window.clearInterval(id);
  }, [sleepAt]);

  // Lock screen and headphone controls.
  useEffect(() => {
    if (!("mediaSession" in navigator) || !article) return;
    navigator.mediaSession.metadata = new MediaMetadata({
      title: article.title,
      artist: article.author || article.site_name,
      album: article.site_name,
      artwork: article.has_cover ? [{ src: coverUrl(article.id), sizes: "512x512" }] : [{ src: "/icon-512.png", sizes: "512x512", type: "image/png" }],
    });
    const ms = navigator.mediaSession;
    ms.setActionHandler("play", () => audio.current?.play());
    ms.setActionHandler("pause", () => audio.current?.pause());
    ms.setActionHandler("seekbackward", (d) => skip(-(d.seekOffset ?? 15)));
    ms.setActionHandler("seekforward", (d) => skip(d.seekOffset ?? 30));
    ms.setActionHandler("seekto", (d) => d.seekTime !== undefined && seek(d.seekTime));
    const jump = (dir: 1 | -1) => {
      const el = audio.current;
      if (!el) return;
      const i = chapterAt(article.chapters, el.currentTime);
      const target = dir < 0 && el.currentTime - article.chapters[i].start > 3 ? i : i + dir;
      const c = article.chapters[Math.max(0, Math.min(target, article.chapters.length - 1))];
      seek(c.start);
    };
    ms.setActionHandler("previoustrack", () => jump(-1));
    ms.setActionHandler("nexttrack", () => jump(1));
  }, [article, seek, skip]);

  useEffect(() => {
    if (!("mediaSession" in navigator) || !duration || !Number.isFinite(duration)) return;
    try {
      navigator.mediaSession.setPositionState({ duration, position: Math.min(time, duration), playbackRate: rate });
    } catch {
      /* some browsers reject during load */
    }
  }, [time, duration, rate]);

  useEffect(() => {
    // Not again if nothing moved: that would pass off an old place as the
    // newest, over what was played on another device in the meantime.
    const flush = () => {
      if (audio.current?.currentTime !== savedTime.current) save(true);
    };
    window.addEventListener("pagehide", flush);
    return () => window.removeEventListener("pagehide", flush);
  }, [save]);

  return (
    <Ctx.Provider value={{ article, upNext: article ? findNext(article.id) : undefined, playNext, playing, time, duration, rate, sleepAt, expanded, play, toggle, seek, skip, setRate, setSleep, setExpanded }}>
      {children}
    </Ctx.Provider>
  );
}

function PlayIcon({ playing, className = "h-6 w-6" }: { playing: boolean; className?: string }) {
  return playing ? (
    <svg viewBox="0 0 24 24" className={className} fill="currentColor">
      <rect x="6" y="5" width="4" height="14" rx="1" />
      <rect x="14" y="5" width="4" height="14" rx="1" />
    </svg>
  ) : (
    <svg viewBox="0 0 24 24" className={className} fill="currentColor">
      <path d="M8 5.5v13a1 1 0 0 0 1.5.86l11-6.5a1 1 0 0 0 0-1.72l-11-6.5A1 1 0 0 0 8 5.5z" />
    </svg>
  );
}

function SkipButton({ seconds, onClick }: { seconds: number; onClick: () => void }) {
  return (
    <button onClick={onClick} className="relative flex h-12 w-12 items-center justify-center rounded-full text-stone-200 hover:bg-white/10" aria-label={`${seconds < 0 ? "Back" : "Forward"} ${Math.abs(seconds)} seconds`}>
      <svg viewBox="0 0 24 24" className={`h-8 w-8 ${seconds < 0 ? "" : "-scale-x-100"}`} fill="none" stroke="currentColor" strokeWidth="1.8">
        <path d="M4 12a8 8 0 1 0 2.5-5.8" strokeLinecap="round" />
        <path d="M4 4v4h4" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
      <span className="absolute text-[10px] font-semibold">{Math.abs(seconds)}</span>
    </button>
  );
}

export { PlayIcon };

export function MiniPlayer() {
  const p = usePlayer();
  if (!p.article) return null;
  const c = p.article.chapters[chapterAt(p.article.chapters, p.time)];
  const pct = p.duration ? (p.time / p.duration) * 100 : 0;
  return (
    <div className="fixed inset-x-0 bottom-0 z-30 border-t border-white/10 bg-stone-900/95 pb-[env(safe-area-inset-bottom)] backdrop-blur">
      <div className="h-0.5 bg-white/10">
        <div className="h-full bg-amber-500" style={{ width: `${pct}%` }} />
      </div>
      <div className="mx-auto flex max-w-5xl items-center gap-3 px-3 py-2">
        <button onClick={() => p.setExpanded(true)} className="flex min-w-0 flex-1 items-center gap-3 text-left">
          <Cover article={p.article} className="w-11 shrink-0 rounded-md" />
          <div className="min-w-0">
            <p className="truncate text-sm font-medium">{p.article.title}</p>
            <p className="truncate text-xs text-stone-400">{c?.title}</p>
          </div>
        </button>
        <SkipButton seconds={-15} onClick={() => p.skip(-15)} />
        <button onClick={p.toggle} className="flex h-11 w-11 items-center justify-center rounded-full bg-amber-500 text-stone-950" aria-label={p.playing ? "Pause" : "Play"}>
          <PlayIcon playing={p.playing} />
        </button>
      </div>
    </div>
  );
}

export function FullPlayer() {
  const p = usePlayer();
  const [showChapters, setShowChapters] = useState(false);
  if (!p.article || !p.expanded) return null;
  const a = p.article;
  const ci = chapterAt(a.chapters, p.time);
  const c = a.chapters[ci];
  const sleepLeft = p.sleepAt ? Math.max(0, Math.round((p.sleepAt - Date.now()) / 60_000)) : 0;
  return (
    <div className="fixed inset-0 z-40 flex flex-col bg-stone-950 pt-[env(safe-area-inset-top)] pb-[env(safe-area-inset-bottom)]">
      <div className="flex items-center justify-between px-4 py-3">
        <button onClick={() => p.setExpanded(false)} className="rounded-full p-2 hover:bg-white/10" aria-label="Close player">
          <svg viewBox="0 0 24 24" className="h-6 w-6" fill="none" stroke="currentColor" strokeWidth="2">
            <path d="M6 9l6 6 6-6" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </button>
        <p className="truncate px-4 text-xs uppercase tracking-wider text-stone-400">{a.site_name}</p>
        <button onClick={() => setShowChapters((v) => !v)} className="rounded-full px-3 py-1.5 text-sm text-amber-400 hover:bg-white/10">
          {showChapters ? "Player" : "Chapters"}
        </button>
      </div>

      {showChapters ? (
        <ChapterList article={a} current={p.time} onJump={(t) => { p.seek(t); setShowChapters(false); }} className="mx-auto max-w-2xl flex-1 px-2 pb-6" />
      ) : (
        <div className="mx-auto flex min-h-0 w-full max-w-md flex-1 flex-col justify-center-safe gap-5 overflow-y-auto px-6 pb-3">
          <Cover article={a} className="mx-auto w-full max-w-[min(18rem,30dvh)] shrink-0 shadow-2xl" />
          <div className="text-center">
            <h2 className="line-clamp-2 text-lg font-semibold">{a.title}</h2>
            <p className="mt-1 truncate text-sm text-stone-400">{a.author || a.site_name}</p>
            <p className="mt-2 truncate text-sm text-amber-400">{c?.title}</p>
          </div>
          <div>
            <input
              type="range"
              min={0}
              max={p.duration || 0}
              step={1}
              value={p.time}
              onChange={(e) => p.seek(Number(e.target.value))}
              className="w-full"
              aria-label="Position"
            />
            <div className="flex justify-between text-xs tabular-nums text-stone-400">
              <span>{clock(p.time)}</span>
              <span>-{clock((p.duration - p.time) / p.rate)}</span>
            </div>
          </div>
          <div className="flex items-center justify-center gap-4">
            <button onClick={() => p.seek(ci > 0 && p.time - c.start < 3 ? a.chapters[ci - 1].start : c.start)} className="rounded-full p-2 text-stone-300 hover:bg-white/10" aria-label="Previous chapter">
              <svg viewBox="0 0 24 24" className="h-6 w-6" fill="currentColor"><path d="M6 5h2v14H6zM20 5.5v13a1 1 0 0 1-1.5.86L9 13.7a2 2 0 0 1 0-3.4l9.5-5.66A1 1 0 0 1 20 5.5z" /></svg>
            </button>
            <SkipButton seconds={-15} onClick={() => p.skip(-15)} />
            <button onClick={p.toggle} className="flex h-16 w-16 items-center justify-center rounded-full bg-amber-500 text-stone-950" aria-label={p.playing ? "Pause" : "Play"}>
              <PlayIcon playing={p.playing} className="h-8 w-8" />
            </button>
            <SkipButton seconds={30} onClick={() => p.skip(30)} />
            <button onClick={() => ci < a.chapters.length - 1 && p.seek(a.chapters[ci + 1].start)} className="rounded-full p-2 text-stone-300 hover:bg-white/10" aria-label="Next chapter">
              <svg viewBox="0 0 24 24" className="h-6 w-6 -scale-x-100" fill="currentColor"><path d="M6 5h2v14H6zM20 5.5v13a1 1 0 0 1-1.5.86L9 13.7a2 2 0 0 1 0-3.4l9.5-5.66A1 1 0 0 1 20 5.5z" /></svg>
            </button>
          </div>
          <div className="flex items-center justify-center gap-3 text-sm">
            <label className="flex items-center gap-2 rounded-full bg-white/5 px-3 py-1.5">
              <span className="text-stone-400">Speed</span>
              <select value={p.rate} onChange={(e) => p.setRate(Number(e.target.value))} className="bg-transparent font-medium text-stone-100 outline-none">
                {SPEEDS.map((s) => (
                  <option key={s} value={s} className="bg-stone-900">{s}×</option>
                ))}
              </select>
            </label>
            <label className="flex items-center gap-2 rounded-full bg-white/5 px-3 py-1.5">
              <span className="text-stone-400">Sleep</span>
              <select value={p.sleepAt ? -1 : 0} onChange={(e) => p.setSleep(Number(e.target.value))} className="bg-transparent font-medium text-stone-100 outline-none">
                {p.sleepAt ? <option value={-1} className="bg-stone-900">{sleepLeft} min left</option> : null}
                {SLEEP_OPTIONS.map((m) => (
                  <option key={m} value={m} className="bg-stone-900">{m ? `${m} min` : "Off"}</option>
                ))}
              </select>
            </label>
          </div>
          {p.upNext && (
            <div className="flex items-center rounded-xl bg-white/5 text-sm">
              <Link to="/queue" onClick={() => p.setExpanded(false)} className="min-w-0 flex-1 px-4 py-2.5">
                <span className="block text-xs text-stone-400">Up next in your queue</span>
                <span className="block truncate font-medium">{p.upNext.title}</span>
              </Link>
              <button onClick={p.playNext} className="shrink-0 px-4 py-3 text-amber-400 hover:text-amber-300">Play now</button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export function ChapterList({ article, current, onJump, className = "" }: { article: Playable; current: number; onJump: (t: number) => void; className?: string }) {
  const ci = current < 0 ? -1 : chapterAt(article.chapters, current);
  return (
    <ol className={`w-full overflow-y-auto ${className}`}>
      {article.chapters.map((c, i) => (
        <li key={i}>
          <button onClick={() => onJump(c.start)} className={`flex w-full items-baseline gap-3 rounded-lg px-3 py-2.5 text-left hover:bg-white/5 ${i === ci ? "text-amber-400" : ""}`}>
            <span className="w-6 shrink-0 text-right text-xs tabular-nums text-stone-500">{i + 1}</span>
            <span className="flex-1 font-medium">{c.title}</span>
            <span className="text-xs tabular-nums text-stone-500">{clock(c.start)}</span>
          </button>
          {c.sections.length > 0 && (
            <ul className="mb-1 ml-9 border-l border-white/10">
              {c.sections.map((s, j) => (
                <li key={j}>
                  <button onClick={() => onJump(s.start)} className="flex w-full items-baseline gap-3 px-3 py-1.5 text-left text-sm text-stone-300 hover:bg-white/5">
                    <span className="flex-1">{s.title}</span>
                    <span className="text-xs tabular-nums text-stone-500">{clock(s.start)}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </li>
      ))}
    </ol>
  );
}
