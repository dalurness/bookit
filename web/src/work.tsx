import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router";
import { api, formatUsd, plural, STAGE_LABELS, STAGES, suggestedLimit, type ArticleDetail, type Cost, type Job } from "./api";

// An article being made: how far it is, stopping it, and picking it up again.

const PRIMARY = "rounded-full bg-amber-500 px-5 py-2.5 text-sm font-semibold text-stone-950 hover:bg-amber-400 disabled:opacity-60";
const SECONDARY = "rounded-full border border-white/10 px-4 py-2.5 text-sm hover:bg-white/5 disabled:opacity-60";

function useRefresh(id: string) {
  const qc = useQueryClient();
  return () => {
    qc.invalidateQueries({ queryKey: ["article", id] });
    qc.invalidateQueries({ queryKey: ["articles"] });
    qc.invalidateQueries({ queryKey: ["me"] });
  };
}

export function LimitInput({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  return (
    <div>
      <label className="flex items-center gap-2 text-sm text-stone-300">
        Stop if it reaches $
        <input
          type="number"
          min={0.01}
          max={50}
          step={0.01}
          required
          value={value}
          onChange={(e) => onChange(e.target.value)}
          className="w-24 rounded border border-white/10 bg-white/5 px-2 py-1"
        />
      </label>
      <p className="mt-1 text-xs text-stone-500">It finishes the chapter it is on, so it can end slightly over. Finished chapters are kept.</p>
    </div>
  );
}

export function costLabel(c: Cost | undefined): string {
  if (!c) return "";
  if (!c.priced) return "price unknown";
  return c.usd < 0.01 ? formatUsd(c.usd) : `about ${formatUsd(c.usd)}`;
}

function Stages({ job }: { job: Job }) {
  const current = job.stage ? STAGES.indexOf(job.stage) : -1;
  return (
    <ol className="grid gap-1.5 sm:grid-cols-3">
      {STAGES.map((s, i) => {
        const skipped = job.offline && (s === "images" || s === "listing");
        const state = i < current ? "done" : i === current ? "active" : "todo";
        return (
          <li key={s} className={`flex items-center gap-2 text-sm ${state === "todo" || skipped ? "text-stone-500" : "text-stone-200"}`}>
            <span className={`flex h-4 w-4 items-center justify-center rounded-full text-[10px] ${state === "done" ? "bg-emerald-600" : state === "active" ? "animate-pulse bg-amber-500" : "border border-white/20"}`}>
              {state === "done" ? "✓" : ""}
            </span>
            {STAGE_LABELS[s]}
          </li>
        );
      })}
    </ol>
  );
}

function Log({ job }: { job: Job }) {
  if (!job.log.length) return null;
  return (
    <details className="text-xs text-stone-400">
      <summary className="cursor-pointer select-none">Log</summary>
      <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap rounded-lg bg-black/40 p-3 font-mono">
        {job.log.map((e) => `${e.t.slice(11, 19)}  ${e.msg}`).join("\n")}
      </pre>
    </details>
  );
}

export function WorkProgress({ a, job }: { a: ArticleDetail; job: Job }) {
  const refresh = useRefresh(a.id);
  const cancel = useMutation({ mutationFn: () => api.cancel(a.id), onSettled: refresh });
  const { done, total } = job.progress;
  const counted = done !== undefined && !!total;
  const unit = job.stage === "images" ? "image" : "chapter";
  const heading =
    job.status === "queued" ? "Waiting for its turn"
    : !job.stage ? "Starting"
    : `${STAGE_LABELS[job.stage]}${counted ? `: ${unit} ${Math.min(done + 1, total)} of ${total}` : ""}`;

  return (
    <section className="space-y-4 rounded-xl bg-white/[0.03] p-4">
      <div className="flex items-start gap-4">
        <div className="min-w-0 flex-1" aria-live="polite">
          <p className="font-medium">{heading}</p>
          <p className="text-sm text-stone-400">
            {!job.mine && `${job.by ?? "Someone"} is making this. `}
            {!job.offline && (
              <>
                {formatUsd(job.cost_usd)} spent
                {job.expected_usd ? ` of about ${formatUsd(job.expected_usd)} expected` : ""}
                {job.max_usd ? ` · stops at ${formatUsd(job.max_usd)}` : ""}
              </>
            )}
          </p>
        </div>
        {job.mine && (
          <button onClick={() => cancel.mutate()} disabled={cancel.isPending || job.stopping} className={SECONDARY}>
            {job.stopping ? "Stopping…" : "Stop"}
          </button>
        )}
      </div>
      {counted && (
        <div className="h-1.5 overflow-hidden rounded bg-white/10" role="progressbar" aria-valuenow={done} aria-valuemin={0} aria-valuemax={total}>
          <div className="h-full bg-amber-500 transition-[width]" style={{ width: `${(done / total) * 100}%` }} />
        </div>
      )}
      {job.stopping && <p className="text-sm text-stone-300">Finishing the step it's on, because that is already paid for. Everything done so far is kept.</p>}
      {cancel.error && <p className="text-sm text-red-400">{cancel.error.message}</p>}
      <Stages job={job} />
      <Log job={job} />
    </section>
  );
}

export function ContinueWork({ a }: { a: ArticleDetail }) {
  const refresh = useRefresh(a.id);
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const [picked, setPicked] = useState<string | null>(null);
  const [typed, setTyped] = useState<string | null>(null);
  const resume = useMutation({
    mutationFn: (how: { offline?: boolean; provider?: string; max_usd?: number }) => api.retry(a.id, how),
    onSuccess: refresh,
  });

  const job = a.job;
  const usable = me.data?.providers.filter((p) => p.has_key) ?? [];
  const provider = usable.find((p) => p.id === (picked ?? (job?.mine ? job.provider : null) ?? me.data?.default_provider)) ?? usable[0];
  const cost = a.remaining?.costs.find((c) => c.provider === provider?.id);
  const limit = typed ?? suggestedLimit(cost).toFixed(2);
  const done = a.remaining?.chapters_done ?? 0;
  const total = a.remaining?.chapters_total;

  return (
    <section className="space-y-4 rounded-xl bg-white/[0.03] p-4">
      <div>
        <h2 className="font-medium">{a.status === "stopped" ? "Stopped partway" : "This run failed"}</h2>
        <p className="text-sm text-stone-400">
          {done > 0 && total ? `${done} of ${plural(total, "chapter")} rewritten and kept. ` : "No chapters were finished. "}
          {!a.offline && a.cost_usd > 0 && `${formatUsd(a.cost_usd)} spent so far.`}
        </p>
      </div>
      {job?.error && <p className={`rounded-lg px-3 py-2 text-sm ${a.status === "failed" ? "bg-red-500/10 text-red-300" : "bg-white/5 text-stone-300"}`}>{job.error}</p>}

      {a.offline ? (
        <button onClick={() => resume.mutate({ offline: true })} disabled={resume.isPending} className={PRIMARY}>Continue</button>
      ) : provider ? (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            resume.mutate({ offline: false, provider: provider.id, max_usd: Number(limit) });
          }}
          className="space-y-4"
        >
          <label className="flex flex-wrap items-center gap-3 text-sm text-stone-300">
            Finish with your key for
            <select
              value={provider.id}
              onChange={(e) => {
                setPicked(e.target.value);
                setTyped(null);
              }}
              className="rounded-lg border border-white/10 bg-stone-900 px-3 py-2 outline-none focus:border-amber-500"
            >
              {usable.map((p) => {
                const c = a.remaining?.costs.find((x) => x.provider === p.id);
                return <option key={p.id} value={p.id}>{p.label}{c && ` (${costLabel(c)})`}</option>;
              })}
            </select>
          </label>
          <LimitInput value={limit} onChange={setTyped} />
          <div className="flex flex-wrap gap-2">
            <button disabled={resume.isPending} className={PRIMARY}>{done > 0 ? "Finish it" : "Try again"}{cost && ` · ${costLabel(cost)}`}</button>
            {a.mine && (
              <button type="button" onClick={() => resume.mutate({ offline: true })} disabled={resume.isPending} className={SECONDARY}>
                Finish without AI, free
              </button>
            )}
          </div>
        </form>
      ) : (
        me.data && <p className="text-sm text-amber-400"><Link to="/settings" className="underline">Add an API key</Link> to finish it.</p>
      )}
      {resume.error && <p className="text-sm text-red-400">{resume.error.message}</p>}
      {job && <Log job={job} />}
    </section>
  );
}
