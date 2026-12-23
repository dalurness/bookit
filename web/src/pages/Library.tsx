import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { api, formatDuration, type Article } from "../api";
import { Cover } from "../Cover";

export function LibraryPage() {
  const [q, setQ] = useState("");
  const articles = useQuery({
    queryKey: ["articles", "search", q],
    queryFn: () => api.articles(q),
    refetchInterval: (query) =>
      query.state.data?.some((a) => a.status === "queued" || a.status === "running") ? 3000 : false,
  });
  const popular = useQuery({ queryKey: ["articles", "popular"], queryFn: () => api.popular(5) });
  const all = articles.data ?? [];
  const pending = all.filter((a) => a.status !== "ready");
  const ready = all.filter((a) => a.status === "ready");
  const listening = ready.filter((a) => a.position_seconds > 5 && !a.finished);

  return (
    <div className="space-y-8">
      <input
        type="search"
        maxLength={200}
        value={q}
        onChange={(e) => setQ(e.target.value)}
        placeholder="Search titles, topics, authors, sites"
        className="w-full rounded-full border border-white/10 bg-white/5 px-4 py-2 text-sm outline-none focus:border-amber-500"
      />
      {articles.error && <p className="text-red-400">{articles.error.message}</p>}

      {pending.length > 0 && (
        <section>
          <h2 className="mb-3 text-sm font-semibold uppercase tracking-wider text-stone-400">Your queue</h2>
          <ul className="divide-y divide-white/5 rounded-xl bg-white/[0.03]">
            {pending.map((a) => (
              <li key={a.id}>
                <Link to={`/a/${a.id}`} className="flex items-center gap-3 px-4 py-3 hover:bg-white/5">
                  <StatusDot status={a.status} />
                  <span className="min-w-0 flex-1 truncate text-sm">{a.title}</span>
                  <span className="shrink-0 text-xs text-stone-400">{a.status === "failed" ? "Failed" : a.status === "queued" ? "Waiting" : "Working"}</span>
                </Link>
              </li>
            ))}
          </ul>
        </section>
      )}

      {listening.length > 0 && !q && (
        <section>
          <h2 className="mb-3 text-sm font-semibold uppercase tracking-wider text-stone-400">Continue listening</h2>
          <Grid articles={listening} />
        </section>
      )}

      {!!popular.data?.length && !q && (
        <section>
          <h2 className="mb-3 text-sm font-semibold uppercase tracking-wider text-stone-400">Popular</h2>
          <Grid articles={popular.data} showListeners />
        </section>
      )}

      <section>
        <h2 className="mb-3 text-sm font-semibold uppercase tracking-wider text-stone-400">{q ? "Results" : "Recently added"}</h2>
        {articles.isPending ? (
          <p className="text-stone-500">Loading…</p>
        ) : ready.length === 0 ? (
          <div className="rounded-xl border border-dashed border-white/10 px-6 py-12 text-center">
            <p className="text-stone-300">{q ? "Nothing matches." : "No audiobooks yet."}</p>
            {!q && (
              <Link to="/add" className="mt-4 inline-block rounded-full bg-amber-500 px-4 py-2 text-sm font-semibold text-stone-950">
                Add an article
              </Link>
            )}
          </div>
        ) : (
          <Grid articles={ready} />
        )}
      </section>
    </div>
  );
}

function Grid({ articles, showListeners = false }: { articles: Article[]; showListeners?: boolean }) {
  return (
    <ul className="grid grid-cols-2 gap-x-4 gap-y-6 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5">
      {articles.map((a) => (
        <li key={a.id}>
          <Link to={`/a/${a.id}`} className="group block">
            <Cover article={a} className="transition group-hover:brightness-110" />
            {a.position_seconds > 5 && a.duration_seconds ? (
              <div className="mt-1.5 h-1 overflow-hidden rounded bg-white/10">
                <div className="h-full bg-amber-500" style={{ width: `${a.finished ? 100 : (a.position_seconds / a.duration_seconds) * 100}%` }} />
              </div>
            ) : null}
            <p className="mt-2 line-clamp-2 text-sm font-medium leading-snug">{a.title}</p>
            <p className="mt-0.5 truncate text-xs text-stone-400">
              {[a.author || a.site_name, formatDuration(a.duration_seconds)].filter(Boolean).join(" · ")}
            </p>
            {showListeners && (
              <p className="mt-0.5 text-xs text-stone-400">
                {a.listeners} {a.listeners === 1 ? "listener" : "listeners"}
              </p>
            )}
          </Link>
        </li>
      ))}
    </ul>
  );
}

export function StatusDot({ status }: { status: string }) {
  const color = status === "failed" ? "bg-red-500" : status === "ready" ? "bg-emerald-500" : "bg-amber-500 animate-pulse";
  return <span className={`h-2 w-2 shrink-0 rounded-full ${color}`} aria-hidden />;
}
