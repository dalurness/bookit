import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import { Empty, Grid, LoadError, SearchBox, SectionTitle } from "../lists";

export function DiscoverPage() {
  const [q, setQ] = useState("");
  const articles = useQuery({ queryKey: ["articles", "shared", q], queryFn: () => api.articles("shared", q) });
  const popular = useQuery({ queryKey: ["articles", "popular"], queryFn: () => api.popular(5) });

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
    </div>
  );
}
