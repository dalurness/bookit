import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { api } from "../api";
import { Empty, Grid, LoadError, SearchBox, SectionTitle } from "../lists";

export function DiscoverPage() {
  const [q, setQ] = useState("");
  const articles = useQuery({ queryKey: ["articles", "shared", q], queryFn: () => api.articles("shared", q) });
  const popular = useQuery({ queryKey: ["articles", "popular"], queryFn: () => api.popular(5) });
  const unfinished = useQuery({ queryKey: ["articles", "unfinished", q], queryFn: () => api.articles("unfinished", q) });

  return (
    <div className="space-y-8">
      <SearchBox value={q} onChange={setQ} placeholder="Search everyone's articles: titles, topics, authors, sites" />
      {!!popular.data?.length && !q && (
        <section>
          <SectionTitle>Popular</SectionTitle>
          <Grid articles={popular.data} showListeners />
        </section>
      )}
      <section>
        <SectionTitle>{q ? "Results" : "Recently added"}</SectionTitle>
        {articles.data ? (
          articles.data.length ? <Grid articles={articles.data} /> : <Empty>{q ? "Nothing matches." : "No audiobooks yet."}</Empty>
        ) : articles.error ? (
          <LoadError error={articles.error} />
        ) : (
          <p className="text-stone-500">Loading…</p>
        )}
      </section>
      {!!unfinished.data?.length && (
        <section>
          <SectionTitle>Unfinished</SectionTitle>
          <p className="-mt-2 mb-3 text-sm text-stone-400">Started by someone and stopped partway. You can finish one with your own key and pay only for what's left.</p>
          <ul className="divide-y divide-white/5 rounded-xl bg-white/[0.03]">
            {unfinished.data.map((a) => (
              <li key={a.id}>
                <Link to={`/a/${a.id}`} className="flex items-center gap-3 px-4 py-3 hover:bg-white/5">
                  <span className="min-w-0 flex-1 truncate text-sm">{a.title}</span>
                  <span className="shrink-0 text-xs text-stone-400">{a.chapters_done} of {a.chapters_total} chapters done</span>
                </Link>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
