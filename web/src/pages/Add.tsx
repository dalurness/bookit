import { useState, type ReactNode } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useSearchParams } from "react-router";
import { api, formatDuration, modelName, plural, suggestedLimit, type Scan } from "../api";
import { VersionRows } from "../versions";
import { costLabel, LimitInput } from "../work";

export function AddPage() {
  const [params] = useSearchParams();
  const [url, setUrl] = useState(params.get("url") ?? "");
  const scan = useMutation({ mutationFn: () => api.scan(url) });

  return (
    <div className="mx-auto max-w-xl space-y-6">
      <h1 className="text-2xl font-bold tracking-tight">Add an article</h1>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          scan.mutate();
        }}
      >
        <label htmlFor="url" className="mb-1.5 block text-sm text-stone-400">Link to the article</label>
        <div className="flex gap-2">
          <input
            id="url"
            type="url"
            required
            autoFocus
            value={url}
            onChange={(e) => {
              setUrl(e.target.value);
              scan.reset();
            }}
            placeholder="https://…"
            className="min-w-0 flex-1 rounded-lg border border-white/10 bg-white/5 px-3 py-2.5 outline-none focus:border-amber-500"
          />
          {!scan.data && (
            <button disabled={scan.isPending} className="rounded-full bg-amber-500 px-5 py-2.5 font-semibold text-stone-950 hover:bg-amber-400 disabled:opacity-50">
              {scan.isPending ? "Checking…" : "Check"}
            </button>
          )}
        </div>
        {!scan.data && <p className="mt-2 text-xs text-stone-500">Shows its length and what it would cost. Nothing is spent yet.</p>}
      </form>
      {scan.error && <p className="rounded-lg bg-red-500/10 px-3 py-2 text-sm text-red-300">{scan.error.message}</p>}
      {scan.data && <Scanned key={scan.data.id} scan={scan.data} url={url} />}
    </div>
  );
}

function Scanned({ scan, url }: { scan: Scan; url: string }) {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const [picked, setPicked] = useState<string | null>(null); // a provider, or "offline"
  const [quick, setQuick] = useState(false);
  const [chapters, setChapters] = useState(2);
  const [queue, setQueue] = useState(() => localStorage.getItem("bookit.addToQueue") !== "no");
  const [typed, setTyped] = useState<string | null>(null);

  const validTest = quick && chapters >= 1 && chapters <= 200;
  const short = useQuery({
    queryKey: ["scan", scan.id, chapters],
    queryFn: () => api.estimate(scan.id, chapters),
    enabled: validTest,
    placeholderData: keepPreviousData,
  });
  const estimate = (validTest && short.data?.estimate) || scan.estimate;

  const usable = me.data?.providers.filter((p) => p.has_key) ?? [];
  const provider = picked === "offline" ? undefined : usable.find((p) => p.id === (picked ?? me.data?.default_provider)) ?? usable[0];
  const cost = estimate.costs.find((c) => c.provider === provider?.id);
  const limit = typed ?? suggestedLimit(cost).toFixed(2);
  const again = scan.versions.length > 0;

  const submit = useMutation({
    mutationFn: () =>
      api.submit({
        url,
        scan_id: scan.id,
        offline: !provider,
        provider: provider?.id ?? null,
        max_chapters: quick ? chapters : null,
        max_usd: provider ? Number(limit) : null,
        new_version: again && !quick,
        queue,
      }),
    onSuccess: (res) => {
      qc.invalidateQueries({ queryKey: ["articles"] });
      qc.invalidateQueries({ queryKey: ["me"] });
      qc.invalidateQueries({ queryKey: ["queue"] });
      navigate(`/a/${res.article.id}`);
    },
  });

  const extras = [
    scan.code_blocks && plural(scan.code_blocks, "code block"),
    scan.tables && plural(scan.tables, "table"),
    scan.images && plural(scan.images, "image"),
    scan.demos && plural(scan.demos, "interactive demo"),
  ].filter(Boolean);

  return (
    <div className="space-y-6">
      <section className="rounded-xl bg-white/[0.03] p-4">
        <h2 className="font-semibold leading-snug">{scan.title}</h2>
        <p className="text-sm text-stone-400">{[scan.author, scan.site_name].filter(Boolean).join(" · ")}</p>
        <p className="mt-3 text-sm">
          {plural(scan.words, "word")} · {plural(scan.chapters, "chapter")} · about {formatDuration(scan.estimate.audio_seconds)} of audio
        </p>
        {extras.length > 0 && <p className="text-sm text-stone-400">{extras.join(" · ")}</p>}
        {scan.few_words && <p className="mt-3 text-sm text-amber-400">That's very little text. The page may need a sign-in, or load its article in a way Bookit can't read.</p>}
        {scan.max_words && <p className="mt-3 text-sm text-red-300">This is too long to narrate: the limit is {plural(scan.max_words, "word")}.</p>}
      </section>

      {again && (
        <section>
          <h2 className="mb-2 text-sm text-stone-400">Already in Bookit. Open one, finish one that's unfinished, or make a new version below.</h2>
          <VersionRows versions={scan.versions} />
        </section>
      )}

      {!scan.max_words && (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            submit.mutate();
          }}
          className="space-y-6"
        >
          <fieldset className="space-y-2">
            <legend className="mb-1.5 text-sm text-stone-400">Narration</legend>
            {usable.map((p) => (
              <Choice
                key={p.id}
                checked={provider?.id === p.id}
                onChange={() => {
                  setPicked(p.id);
                  setTyped(null);
                }}
                title={`Rewritten by ${p.label}`}
                price={costLabel(estimate.costs.find((c) => c.provider === p.id))}
              >
                {p.models.map(modelName).join(" and ")}, on your key
              </Choice>
            ))}
            {me.data && usable.length === 0 && (
              <p className="rounded-xl border border-white/10 px-4 py-3 text-sm text-amber-400">
                <Link to="/settings" className="underline">Add an API key</Link> to have articles rewritten for listening: tables become comparisons, and code and images are described.
              </p>
            )}
            <Choice checked={!provider} onChange={() => setPicked("offline")} title="Read as is, without AI" price="free">
              Prose is read straight through; code and tables are only announced.
            </Choice>
          </fieldset>

          <div>
            <label className="flex items-center gap-3 text-sm text-stone-300">
              <input type="checkbox" checked={quick} onChange={(e) => setQuick(e.target.checked)} className="h-4 w-4 accent-amber-500" />
              Quick test: only the first
              <input
                type="number"
                min={1}
                max={200}
                value={chapters}
                onChange={(e) => setChapters(Number(e.target.value))}
                disabled={!quick}
                className="w-16 rounded border border-white/10 bg-white/5 px-2 py-1 disabled:opacity-40"
              />
              chapters
            </label>
            {quick && <p className="mt-1 text-xs text-stone-500">Quick tests are private: only you see them, and they don't replace the full article.</p>}
          </div>

          <label className="flex items-center gap-3 text-sm text-stone-300">
            <input
              type="checkbox"
              checked={queue}
              onChange={(e) => {
                setQueue(e.target.checked);
                localStorage.setItem("bookit.addToQueue", e.target.checked ? "yes" : "no");
              }}
              className="h-4 w-4 accent-amber-500"
            />
            Add it to my listening queue
          </label>

          {provider && <LimitInput value={limit} onChange={setTyped} />}

          {submit.error && <p className="rounded-lg bg-red-500/10 px-3 py-2 text-sm text-red-300">{submit.error.message}</p>}
          <div className="flex items-center gap-4">
            <button disabled={submit.isPending || !me.data} className="rounded-full bg-amber-500 px-5 py-2.5 font-semibold text-stone-950 hover:bg-amber-400 disabled:opacity-50">
              {submit.isPending ? "Adding…" : quick ? "Run the test" : again ? "Make a new version" : "Make the audiobook"}
              {provider && cost && ` · ${costLabel(cost)}`}
            </button>
            {me.data && <span className="text-xs text-stone-500">{me.data.submitted_today} of {me.data.daily_limit} today</span>}
          </div>
        </form>
      )}
    </div>
  );
}

function Choice({ checked, onChange, title, price, children }: { checked: boolean; onChange: () => void; title: string; price: string; children: ReactNode }) {
  return (
    <label className={`flex cursor-pointer gap-3 rounded-xl border px-4 py-3 ${checked ? "border-amber-500 bg-amber-500/5" : "border-white/10"}`}>
      <input type="radio" name="narration" checked={checked} onChange={onChange} className="mt-1 accent-amber-500" />
      <span className="min-w-0 flex-1">
        <span className="block font-medium">{title}</span>
        <span className="mt-0.5 block text-sm text-stone-400">{children}</span>
      </span>
      <span className="shrink-0 text-sm text-stone-200">{price}</span>
    </label>
  );
}
