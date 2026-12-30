import type { ReactNode } from "react";
import { Link, NavLink } from "react-router";
import { ApiError, SlowError, formatDuration, type Article } from "./api";
import { Cover } from "./Cover";
import { useDownloads } from "./downloads";
import { QueueToggle, useQueue } from "./queue";

// The pieces the library, discover, history and downloads pages share.

export function SearchBox({ value, onChange, placeholder }: { value: string; onChange: (v: string) => void; placeholder: string }) {
  return (
    <input
      type="search"
      maxLength={200}
      value={value}
      onChange={(e) => onChange(e.target.value)}
      placeholder={placeholder}
      className="w-full rounded-full border border-white/10 bg-white/5 px-4 py-2 text-sm outline-none focus:border-amber-500"
    />
  );
}

export function SectionTitle({ children }: { children: ReactNode }) {
  return <h2 className="mb-3 text-sm font-semibold uppercase tracking-wider text-stone-400">{children}</h2>;
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="rounded-xl border border-dashed border-white/10 px-6 py-12 text-center text-stone-300">{children}</div>;
}

export function LoadError({ error }: { error: Error }) {
  return <p className="text-red-400">{error instanceof ApiError || error instanceof SlowError ? error.message : "This needs a connection to Bookit."}</p>;
}

export function LibraryTabs() {
  const queued = useQueue().items?.length;
  const tab = ({ isActive }: { isActive: boolean }) =>
    `border-b-2 px-1 pb-2 text-sm ${isActive ? "border-amber-500 text-white" : "border-transparent text-stone-400 hover:text-white"}`;
  return (
    <nav className="flex gap-5 border-b border-white/5">
      <NavLink to="/" end className={tab}>Library</NavLink>
      <NavLink to="/queue" className={tab}>Queue{queued ? ` (${queued})` : ""}</NavLink>
      <NavLink to="/history" className={tab}>History</NavLink>
      <NavLink to="/downloads" className={tab}>Downloads</NavLink>
    </nav>
  );
}

const started = (a: Article) => a.position_seconds > 5 && !!a.duration_seconds && !a.finished;
const percent = (a: Article) => Math.min(100, (a.position_seconds / a.duration_seconds!) * 100);

export function Grid({ articles, showListeners = false }: { articles: Article[]; showListeners?: boolean }) {
  const { saved } = useDownloads();
  const downloaded = new Set(saved.map((d) => d.article.id));
  return (
    <ul className="grid grid-cols-2 gap-x-4 gap-y-6 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5">
      {articles.map((a) => (
        <li key={a.id} className="relative">
          <Link to={`/a/${a.id}`} className="group block">
            <Cover article={a} className="transition group-hover:brightness-110" />
            {started(a) && (
              <div className="mt-1.5 h-1 overflow-hidden rounded bg-white/10">
                <div className="h-full bg-amber-500" style={{ width: `${percent(a)}%` }} />
              </div>
            )}
            <p className="mt-2 line-clamp-2 text-sm font-medium leading-snug">{a.title}</p>
            <p className="mt-0.5 truncate text-xs text-stone-400">
              {[a.author || a.site_name, formatDuration(a.duration_seconds)].filter(Boolean).join(" · ")}
            </p>
            {showListeners && (
              <p className="mt-0.5 text-xs text-stone-400">
                {a.listeners} {a.listeners === 1 ? "listener" : "listeners"}
              </p>
            )}
            <Marks article={a} downloaded={downloaded.has(a.id)} />
          </Link>
          {/* Over the corner of the cover, which is as tall as it is wide. */}
          <div className="pointer-events-none absolute inset-x-0 top-0 flex aspect-square items-end justify-end p-1.5">
            <QueueToggle article={a} className="pointer-events-auto" />
          </div>
        </li>
      ))}
    </ul>
  );
}

function Marks({ article: a, downloaded }: { article: Article; downloaded: boolean }) {
  const marks = [a.max_chapters && "Quick test", a.versions > 1 && `${a.versions} versions`, a.finished && "✓ Read", downloaded && "↓ Downloaded"].filter(Boolean);
  if (!marks.length) return null;
  return <p className="mt-0.5 text-xs text-amber-400">{marks.join(" · ")}</p>;
}

export function Row({ article: a, detail, children }: { article: Article; detail: string; children?: ReactNode }) {
  const state = a.finished ? "Read" : started(a) ? `${Math.round(percent(a))}% listened` : null;
  return (
    <li className="flex items-center hover:bg-white/5">
      <Link to={`/a/${a.id}`} className="flex min-w-0 flex-1 items-center gap-3 px-4 py-3">
        <Cover article={a} className="w-12 shrink-0 rounded-md" />
        <span className="min-w-0">
          <span className="block truncate text-sm font-medium">{a.title}</span>
          <span className="block truncate text-xs text-stone-400">
            {[detail, formatDuration(a.duration_seconds), state].filter(Boolean).join(" · ")}
          </span>
        </span>
      </Link>
      {children}
    </li>
  );
}
