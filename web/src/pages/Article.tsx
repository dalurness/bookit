import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate, useParams } from "react-router";
import { api, audioUrl, formatDuration, modelName, STAGE_LABELS, STAGES, type ArticleDetail, type Job } from "../api";
import { Cover } from "../Cover";
import { ChapterList, PlayIcon, usePlayer } from "../player";

export function ArticlePage() {
  const { id = "" } = useParams();
  const article = useQuery({
    queryKey: ["article", id],
    queryFn: () => api.article(id),
    refetchInterval: (q) => (q.state.data && ["queued", "running"].includes(q.state.data.status) ? 2000 : false),
  });

  if (article.isPending) return <p className="text-stone-500">Loading…</p>;
  if (article.error) return <p className="text-red-400">{article.error.message}</p>;
  return <ArticleView a={article.data} />;
}

function ArticleView({ a }: { a: ArticleDetail }) {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const player = usePlayer();
  const isCurrent = player.article?.id === a.id;
  const retry = useMutation({
    mutationFn: (how: Retry) => api.retry(a.id, how),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["article", a.id] });
      qc.invalidateQueries({ queryKey: ["articles"] });
    },
  });
  const remove = useMutation({
    mutationFn: () => api.remove(a.id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["articles"] });
      navigate("/");
    },
  });

  const resumeAt = !a.finished && a.position_seconds > 5 ? a.position_seconds : 0;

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
                {a.offline ? "read without AI" : `rewritten by ${a.models.map(modelName).join(" and ") || "AI"}`}
              </>
            )}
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
              <a href={audioUrl(a.id)} download className="rounded-full border border-white/10 px-4 py-2.5 text-sm hover:bg-white/5">
                Download .m4a
              </a>
            </div>
          )}
        </div>
      </div>

      {a.status !== "ready" && a.job && (
        <Progress job={a.job} status={a.status} onRetry={(how) => retry.mutate(how)} retrying={retry.isPending} retryError={retry.error?.message} />
      )}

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
          {a.status === "ready" && !a.offline && <p className="mb-2">AI cost for this article: ${a.cost_usd.toFixed(4)}</p>}
          <button
            onClick={() => confirm("Delete this audiobook for everyone?") && remove.mutate()}
            className="text-red-400 hover:underline"
          >
            Delete
          </button>
        </div>
      )}
    </div>
  );
}

type Retry = { offline?: boolean; provider?: string };

function Progress({ job, status, onRetry, retrying, retryError }: { job: Job; status: string; onRetry: (how: Retry) => void; retrying: boolean; retryError?: string }) {
  const current = job.stage ? STAGES.indexOf(job.stage) : -1;
  const failed = status === "failed";
  const me = useQuery({ queryKey: ["me"], queryFn: api.me, enabled: failed });
  const usable = me.data?.providers.filter((p) => p.has_key) ?? [];
  const last = usable.find((p) => p.id === job.provider);
  const others = usable.filter((p) => p !== last);
  return (
    <section className="space-y-4 rounded-xl bg-white/[0.03] p-4">
      {status === "queued" && <p className="text-sm text-stone-300">Waiting for the worker…</p>}
      <ol className="grid gap-1.5 sm:grid-cols-3">
        {STAGES.map((s, i) => {
          const skippedAi = job.offline && (s === "images" || s === "listing");
          const state = i < current || (i === current && !failed && status === "ready") ? "done" : i === current ? (failed ? "failed" : "active") : "todo";
          return (
            <li key={s} className={`flex items-center gap-2 text-sm ${state === "todo" || skippedAi ? "text-stone-500" : state === "failed" ? "text-red-400" : "text-stone-200"}`}>
              <span className={`flex h-4 w-4 items-center justify-center rounded-full text-[10px] ${state === "done" ? "bg-emerald-600" : state === "active" ? "animate-pulse bg-amber-500" : state === "failed" ? "bg-red-600" : "border border-white/20"}`}>
                {state === "done" ? "✓" : state === "failed" ? "!" : ""}
              </span>
              {STAGE_LABELS[s]}
            </li>
          );
        })}
      </ol>
      {failed && job.error && <p className="rounded-lg bg-red-500/10 px-3 py-2 text-sm text-red-300">{job.error}</p>}
      {failed && (
        <div className="flex flex-wrap gap-2">
          <button onClick={() => onRetry({ provider: last?.id })} disabled={retrying} className="rounded-full bg-amber-500 px-4 py-2 text-sm font-semibold text-stone-950 hover:bg-amber-400 disabled:opacity-60">
            Try again
          </button>
          {!job.offline && others.map((p) => (
            <button key={p.id} onClick={() => onRetry({ provider: p.id })} disabled={retrying} className="rounded-full border border-white/10 px-4 py-2 text-sm hover:bg-white/5">
              Try again with {p.label}
            </button>
          ))}
          {!job.offline && (
            <button onClick={() => onRetry({ offline: true })} disabled={retrying} className="rounded-full border border-white/10 px-4 py-2 text-sm hover:bg-white/5">
              Try again without AI
            </button>
          )}
          {retryError && <p className="w-full text-sm text-red-400">{retryError}</p>}
        </div>
      )}
      {job.log.length > 0 && (
        <details className="text-xs text-stone-400">
          <summary className="cursor-pointer select-none">Log</summary>
          <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap rounded-lg bg-black/40 p-3 font-mono">
            {job.log.map((e) => `${e.t.slice(11, 19)}  ${e.msg}`).join("\n")}
          </pre>
        </details>
      )}
    </section>
  );
}
