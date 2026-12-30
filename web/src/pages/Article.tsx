import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams } from "react-router";
import { api, ApiError, SlowError, audioUrl, formatDuration, modelName, type ArticleDetail } from "../api";
import { Cover } from "../Cover";
import { ContinueWork, WorkProgress } from "../work";
import { andList, creditLine, VersionList } from "../versions";
import { cancelDownload, download, downloadsSupported, formatBytes, removeDownload, savedArticle, updateSaved, useDownloads } from "../downloads";
import { QueueButton } from "../queue";
import { ChapterList, PlayIcon, resumePoint, usePlayer } from "../player";
import { withLocalPlace, withUnsentPlace } from "../progress";

export function ArticlePage() {
  const { id = "" } = useParams();
  const article = useQuery({
    queryKey: ["article", id],
    queryFn: async () => {
      try {
        const a = withUnsentPlace(await api.article(id));
        await updateSaved(a).catch(() => {});
        return a;
      } catch (e) {
        // Offline, or the server is down: use the copy saved with the download.
        const saved = e instanceof ApiError && e.status === 401 ? undefined : await savedArticle(id);
        if (!saved) throw e;
        return withLocalPlace(saved);
      }
    },
    refetchInterval: (q) => (q.state.data && ["queued", "running"].includes(q.state.data.status) ? 2000 : false),
  });

  if (article.isPending) {
    return <p className="text-stone-500">{article.failureReason instanceof SlowError ? "Still loading. The connection is slow…" : "Loading…"}</p>;
  }
  // A refresh that didn't get through leaves the page as it is. An answer from
  // the server, such as that the article is gone, doesn't.
  const refused = article.error instanceof ApiError && article.error.status < 500;
  if (article.error && (refused || !article.data)) {
    return (
      <div className="space-y-3">
        <p className="text-red-400">{article.error.message}</p>
        {!refused && (
          <button onClick={() => article.refetch()} disabled={article.isFetching} className={SECONDARY}>
            {article.isFetching ? "Trying…" : "Try again"}
          </button>
        )}
      </div>
    );
  }
  return <ArticleView a={article.data} />;
}

function ArticleView({ a }: { a: ArticleDetail }) {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const player = usePlayer();
  const isCurrent = player.article?.id === a.id;
  const remove = useMutation({
    mutationFn: () => api.remove(a.id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["articles"] });
      qc.invalidateQueries({ queryKey: ["queue"] });
      if (downloadsSupported) void removeDownload(a.id);
      navigate("/");
    },
  });

  const mine = useMutation({
    mutationFn: (change: { in_library?: boolean; finished?: boolean }) => api.updateMine(a.id, change),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["article", a.id] });
      qc.invalidateQueries({ queryKey: ["articles"] });
      qc.invalidateQueries({ queryKey: ["queue"] }); // reading an article takes it out
    },
  });

  const resumeAt = resumePoint(a);

  return (
    <div className="space-y-8">
      <div className="flex flex-col gap-6 sm:flex-row">
        <Cover article={a} className="w-48 shrink-0 self-center shadow-xl sm:self-start" />
        <div className="min-w-0 flex-1 space-y-3">
          <h1 className="text-2xl font-bold leading-tight tracking-tight">{a.title}</h1>
          <p className="text-stone-300">
            {[a.author, a.site_name, a.published].filter(Boolean).join(" · ")}
          </p>
          <p className="text-sm text-stone-400">
            <a href={a.url} target="_blank" rel="noreferrer" className="break-all underline decoration-white/20 hover:text-stone-200">
              Read the original
            </a>
            {a.status === "ready" && (
              <>
                {" · "}
                {formatDuration(a.duration_seconds)}
                {" · "}
                {a.offline ? "read without AI" : `rewritten by ${andList(a.models.map(modelName)) || "AI"}`}
              </>
            )}
            {!!a.credits?.length && !a.max_chapters && ` · made by ${creditLine(a.credits)}`}
          </p>
          {a.blurb && <p className="text-stone-300">{a.blurb}</p>}
          {a.tags.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {a.tags.map((t) => (
                <span key={t} className="rounded-full bg-white/5 px-2.5 py-0.5 text-xs text-stone-300">{t}</span>
              ))}
            </div>
          )}
          {a.status === "ready" && (
            <div className="flex flex-wrap items-center gap-3 pt-2">
              <button
                onClick={() => (isCurrent ? player.toggle() : player.play(a))}
                className="flex items-center gap-2 rounded-full bg-amber-500 px-5 py-2.5 font-semibold text-stone-950 hover:bg-amber-400"
              >
                <PlayIcon playing={isCurrent && player.playing} className="h-5 w-5" />
                {isCurrent && player.playing ? "Pause" : resumeAt && !isCurrent ? "Resume" : "Play"}
              </button>
              <QueueButton article={a} className={SECONDARY} />
              <DownloadButton a={a} />
              {!a.max_chapters && (
                <button onClick={() => mine.mutate({ in_library: !a.in_library })} disabled={mine.isPending} className={SECONDARY}>
                  {a.in_library ? "Remove from library" : "Add to library"}
                </button>
              )}
              <button onClick={() => mine.mutate({ finished: !a.finished })} disabled={mine.isPending} className={SECONDARY}>
                {a.finished ? "✓ Read · mark unread" : "Mark as read"}
              </button>
            </div>
          )}
          {a.status !== "ready" && (
            <div className="flex flex-wrap items-center gap-3 pt-2">
              <QueueButton article={a} className={SECONDARY} />
            </div>
          )}
          {mine.error && <p className="text-sm text-red-400">Couldn't save that: {mine.error.message}</p>}
          {a.max_chapters && (
            <p className="text-sm text-stone-400">
              Quick test of the first {a.max_chapters === 1 ? "chapter" : `${a.max_chapters} chapters`}, visible only to you.{" "}
              <Link to={`/add?url=${encodeURIComponent(a.url)}`} className="underline hover:text-stone-200">Make the full audiobook</Link>
            </p>
          )}
        </div>
      </div>

      {(a.status === "queued" || a.status === "running") && a.job && <WorkProgress a={a} job={a.job} />}
      {(a.status === "failed" || a.status === "stopped") && <ContinueWork a={a} />}

      {!!a.all_versions?.length && (a.status === "ready" || a.all_versions.length > 1) && <VersionList versions={a.all_versions} url={a.url} />}

      {a.status === "ready" && a.chapters.length > 0 && (
        <section>
          <h2 className="mb-2 text-sm font-semibold uppercase tracking-wider text-stone-400">Chapters</h2>
          <div className="rounded-xl bg-white/[0.03] py-1">
            <ChapterList article={a} current={isCurrent ? player.time : -1} onJump={(t) => player.play(a, t)} />
          </div>
        </section>
      )}

      {a.mine && a.status !== "running" && (
        <div className="border-t border-white/5 pt-6 text-sm text-stone-500">
          <button
            onClick={() => confirm(a.max_chapters ? "Delete this quick test?" : "Delete this version for everyone?") && remove.mutate()}
            className="text-red-400 hover:underline"
          >
            Delete
          </button>
          {remove.error && <p className="mt-2 text-red-400">{remove.error.message}</p>}
        </div>
      )}
    </div>
  );
}

const SECONDARY = "rounded-full border border-white/10 px-4 py-2.5 text-sm hover:bg-white/5 disabled:opacity-60";

function DownloadButton({ a }: { a: ArticleDetail }) {
  const { saved, active, errors } = useDownloads();
  const done = saved.find((d) => d.article.id === a.id);
  const running = active[a.id];
  if (!downloadsSupported) {
    return <a href={audioUrl(a.id)} download className={SECONDARY}>Save .m4a file</a>;
  }
  if (running) {
    const pct = running.total ? Math.floor((running.received / running.total) * 100) : null;
    return (
      <button onClick={() => cancelDownload(a.id)} className={SECONDARY}>
        Downloading {pct === null ? formatBytes(running.received) : `${pct}%`} · cancel
      </button>
    );
  }
  if (done) {
    return (
      <button onClick={() => removeDownload(a.id)} className={SECONDARY}>
        ↓ Downloaded · delete ({formatBytes(done.bytes)})
      </button>
    );
  }
  return (
    <>
      <button onClick={() => download(a)} className={SECONDARY}>
        Download{a.audio_bytes ? ` (${formatBytes(a.audio_bytes)})` : ""}
      </button>
      {errors[a.id] && <p className="order-last w-full text-sm text-red-400">{errors[a.id]}</p>}
    </>
  );
}

