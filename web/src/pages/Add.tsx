import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useSearchParams } from "react-router";
import { api, modelName } from "../api";

export function AddPage() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const [url, setUrl] = useState(params.get("url") ?? "");
  const [mode, setMode] = useState<"ai" | "offline">("ai");
  const [quick, setQuick] = useState(false);
  const [chapters, setChapters] = useState(2);

  const [picked, setPicked] = useState<string | null>(null);

  const usable = me.data?.providers.filter((p) => p.has_key) ?? [];
  const provider = usable.find((p) => p.id === (picked ?? me.data?.default_provider)) ?? usable[0];
  const hasKey = provider !== undefined;
  const offline = mode === "offline" || !hasKey;
  const submit = useMutation({
    mutationFn: () => api.submit(url, offline, quick ? chapters : null, offline ? null : provider!.id),
    onSuccess: (res) => {
      qc.invalidateQueries({ queryKey: ["articles"] });
      qc.invalidateQueries({ queryKey: ["me"] });
      navigate(`/a/${res.article.id}`);
    },
  });

  return (
    <div className="mx-auto max-w-xl">
      <h1 className="mb-6 text-2xl font-bold tracking-tight">Add an article</h1>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          submit.mutate();
        }}
        className="space-y-6"
      >
        <div>
          <label htmlFor="url" className="mb-1.5 block text-sm text-stone-400">Link to the article</label>
          <input
            id="url"
            type="url"
            required
            autoFocus
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            placeholder="https://…"
            className="w-full rounded-lg border border-white/10 bg-white/5 px-3 py-2.5 outline-none focus:border-amber-500"
          />
        </div>

        <fieldset className="space-y-2">
          <legend className="mb-1.5 text-sm text-stone-400">Narration</legend>
          <Choice checked={!offline} onChange={() => setMode("ai")} title="Rewritten for listening" disabled={!hasKey}>
            Tables become comparisons, code and images are described, and links and lists are smoothed out.
            {provider && ` Uses your ${provider.label} key (${provider.models.map(modelName).join(" and ")}).`}
            {me.data && !hasKey && (
              <span className="mt-1 block text-amber-400">
                <Link to="/settings" className="underline">Add an API key</Link> from Anthropic, OpenAI, Google Gemini, xAI or OpenRouter to use this.
              </span>
            )}
          </Choice>
          {!offline && usable.length > 1 && (
            <label className="flex items-center gap-3 px-1 text-sm text-stone-300">
              AI provider
              <select
                value={provider?.id}
                onChange={(e) => setPicked(e.target.value)}
                className="rounded-lg border border-white/10 bg-stone-900 px-3 py-2 outline-none focus:border-amber-500"
              >
                {usable.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
              </select>
            </label>
          )}
          <Choice checked={offline} onChange={() => setMode("offline")} title="Read as is, without AI">
            Free. Prose is read straight through; code and tables are only announced.
          </Choice>
        </fieldset>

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
        {quick && <p className="-mt-3 text-xs text-stone-500">Quick tests are private: only you see them, and they don't replace the full article.</p>}

        {submit.error && <p className="rounded-lg bg-red-500/10 px-3 py-2 text-sm text-red-300">{submit.error.message}</p>}
        <div className="flex items-center gap-4">
          <button disabled={submit.isPending || (!hasKey && !offline)} className="rounded-full bg-amber-500 px-5 py-2.5 font-semibold text-stone-950 hover:bg-amber-400 disabled:opacity-50">
            {submit.isPending ? "Adding…" : "Make the audiobook"}
          </button>
          {me.data && (
            <span className="text-xs text-stone-500">{me.data.submitted_today} of {me.data.daily_limit} today</span>
          )}
        </div>
      </form>
    </div>
  );
}

function Choice({ checked, onChange, title, disabled = false, children }: { checked: boolean; onChange: () => void; title: string; disabled?: boolean; children: React.ReactNode }) {
  return (
    <label className={`flex cursor-pointer gap-3 rounded-xl border px-4 py-3 ${checked ? "border-amber-500 bg-amber-500/5" : "border-white/10"} ${disabled ? "cursor-not-allowed opacity-70" : ""}`}>
      <input type="radio" checked={checked} onChange={onChange} disabled={disabled} className="mt-1 accent-amber-500" />
      <span>
        <span className="block font-medium">{title}</span>
        <span className="mt-0.5 block text-sm text-stone-400">{children}</span>
      </span>
    </label>
  );
}
