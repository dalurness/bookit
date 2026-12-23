import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router";
import { api } from "../api";

export function SettingsPage() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const [key, setKey] = useState("");
  const [editing, setEditing] = useState(false);

  const save = useMutation({
    mutationFn: () => api.saveKey(key),
    onSuccess: () => {
      setKey("");
      setEditing(false);
      qc.invalidateQueries({ queryKey: ["me"] });
    },
  });
  const remove = useMutation({
    mutationFn: api.deleteKey,
    onSuccess: () => {
      save.reset();
      qc.invalidateQueries({ queryKey: ["me"] });
    },
  });
  const logout = useMutation({
    mutationFn: api.logout,
    onSuccess: () => {
      qc.clear();
      navigate("/login");
    },
  });

  const m = me.data;
  const showForm = editing || (m && !m.has_anthropic_key);

  return (
    <div className="mx-auto max-w-xl space-y-10">
      <h1 className="text-2xl font-bold tracking-tight">Settings</h1>

      <section className="space-y-4">
        <div>
          <h2 className="text-lg font-semibold">Anthropic API key</h2>
          <p className="mt-1 text-sm text-stone-400">
            Articles you add are rewritten by Claude using your own key, so the cost lands on your Anthropic account.
            The key is encrypted before it is stored and is only decrypted by the worker while it runs your articles.
            It is never shown again, here or anywhere else.
          </p>
        </div>

        {m?.has_anthropic_key && !editing && (
          <div className="flex items-center gap-3 rounded-xl border border-white/10 px-4 py-3">
            <span className="flex-1 font-mono text-sm">sk-ant-…{m.anthropic_key_hint}</span>
            <button onClick={() => setEditing(true)} className="rounded-full px-3 py-1.5 text-sm text-amber-400 hover:bg-white/10">Replace</button>
            <button onClick={() => remove.mutate()} disabled={remove.isPending} className="rounded-full px-3 py-1.5 text-sm text-red-400 hover:bg-white/10">Remove</button>
          </div>
        )}
        {save.data?.warning && <p className="rounded-lg bg-amber-500/10 px-3 py-2 text-sm text-amber-300">{save.data.warning}</p>}

        {showForm && (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              save.mutate();
            }}
            className="space-y-3"
          >
            <input
              type="password"
              autoComplete="off"
              spellCheck={false}
              required
              value={key}
              onChange={(e) => setKey(e.target.value)}
              placeholder="sk-ant-api03-…"
              className="w-full rounded-lg border border-white/10 bg-white/5 px-3 py-2.5 font-mono text-sm outline-none focus:border-amber-500"
            />
            <p className="text-xs text-stone-500">
              Create one in the Claude Console under API keys. Saving checks it with Anthropic first.
            </p>
            {save.error && <p className="text-sm text-red-400">{save.error.message}</p>}
            <div className="flex gap-2">
              <button disabled={save.isPending} className="rounded-full bg-amber-500 px-4 py-2 text-sm font-semibold text-stone-950 hover:bg-amber-400 disabled:opacity-60">
                {save.isPending ? "Checking…" : "Save key"}
              </button>
              {editing && (
                <button type="button" onClick={() => setEditing(false)} className="rounded-full px-4 py-2 text-sm text-stone-400 hover:bg-white/10">
                  Cancel
                </button>
              )}
            </div>
          </form>
        )}
      </section>

      <section className="space-y-3">
        <h2 className="text-lg font-semibold">Account</h2>
        <p className="text-sm text-stone-400">Signed in as <span className="text-stone-200">{m?.email}</span></p>
        <button onClick={() => logout.mutate()} className="rounded-full border border-white/10 px-4 py-2 text-sm hover:bg-white/5">
          Sign out
        </button>
      </section>
    </div>
  );
}
