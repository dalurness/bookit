import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { api, ApiError, type Article } from "../api";
import { Empty, Grid, LibraryTabs, LoadError, SearchBox, SectionTitle } from "../lists";
import { DownloadList } from "./Downloads";

export function LibraryPage() {
  const [q, setQ] = useState("");
  const articles = useQuery({
    queryKey: ["articles", "library", q],
    queryFn: () => api.articles("library", q),
    refetchInterval: (query) =>
      query.state.data?.some((a) => a.status === "queued" || a.status === "running") ? 3000 : false,
  });
  const all = articles.data ?? [];
  const pending = all.filter((a) => a.status !== "ready");
  const ready = all.filter((a) => a.status === "ready");
  const listening = ready.filter((a) => a.position_seconds > 5 && !a.finished);

  // Shown from the first failure on, while it goes on trying.
  const failure = articles.error ?? articles.failureReason;
  if (failure && !articles.data && !(failure instanceof ApiError)) {
    return (
      <div className="space-y-6">
        <LibraryTabs />
        <p className="text-sm text-stone-300">Your library needs a connection. These are on this device:</p>
        <DownloadList />
      </div>
    );
  }

  return (
    <div className="space-y-8">
      <LibraryTabs />
      <SearchBox value={q} onChange={setQ} placeholder="Search your library" />
      {articles.error && !articles.data && <LoadError error={articles.error} />}

      {pending.length > 0 && (
        <section>
          <SectionTitle>Being made</SectionTitle>
          <ul className="divide-y divide-white/5 rounded-xl bg-white/[0.03]">
            {pending.map((a) => (
              <li key={a.id}>
                <Link to={`/a/${a.id}`} className="flex items-center gap-3 px-4 py-3 hover:bg-white/5">
                  <StatusDot status={a.status} />
                  <span className="min-w-0 flex-1 truncate text-sm">{a.title}</span>
                  <span className="shrink-0 text-xs text-stone-400">{stateLabel(a)}</span>
                </Link>
              </li>
            ))}
          </ul>
        </section>
      )}

      {listening.length > 0 && !q && (
        <section>
          <SectionTitle>Continue listening</SectionTitle>
          <Grid articles={listening} />
        </section>
      )}

      <section>
        <SectionTitle>{q ? "Results" : "Your library"}</SectionTitle>
        {articles.isPending ? (
          <p className="text-stone-500">Loading…</p>
        ) : ready.length > 0 ? (
          <Grid articles={ready} />
        ) : q ? (
          <Empty>Nothing in your library matches.</Empty>
        ) : (
          <Empty>
            <p>Articles you add, save or listen to are kept here.</p>
            <div className="mt-4 flex justify-center gap-3">
              <Link to="/discover" className="rounded-full bg-amber-500 px-4 py-2 text-sm font-semibold text-stone-950">Discover articles</Link>
              <Link to="/add" className="rounded-full border border-white/10 px-4 py-2 text-sm">Add your own</Link>
            </div>
          </Empty>
        )}
      </section>
    </div>
  );
}

function stateLabel(a: Article): string {
  const chapters = a.chapters_total && a.chapters_done ? ` · ${a.chapters_done} of ${a.chapters_total} chapters` : "";
  return { queued: "Waiting", running: "Working", failed: "Failed", stopped: "Stopped", ready: "" }[a.status] + chapters;
}

function StatusDot({ status }: { status: string }) {
  const color = status === "failed" ? "bg-red-500" : status === "stopped" ? "bg-stone-500" : status === "ready" ? "bg-emerald-500" : "bg-amber-500 animate-pulse";
  return <span className={`h-2 w-2 shrink-0 rounded-full ${color}`} aria-hidden />;
}
