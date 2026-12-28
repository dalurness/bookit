import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router";
import { api, modelName, type Provider } from "../api";
import { forgetDevice } from "../device";
import { useDownloads } from "../downloads";
import { syncPlaces } from "../progress";

export function SettingsPage() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const { saved } = useDownloads();
  const logout = useMutation({
    mutationFn: async () => {
      await syncPlaces();
      await api.logout();
      await forgetDevice();
    },
    onSuccess: () => {
      qc.clear();
      navigate("/login");
    },
  });

  return (
    <div className="mx-auto max-w-xl space-y-10">
      <h1 className="text-2xl font-bold tracking-tight">Settings</h1>

      <section className="space-y-4">
        <div>
          <h2 className="text-lg font-semibold">AI providers</h2>
          <p className="mt-1 text-sm text-stone-400">
            Articles you add are rewritten with your own API key, so the cost lands on your account with that provider.
            One key is enough. Add more and you can choose between them for each article.
            Keys are encrypted before they are stored, only decrypted while your articles run, and never shown again.
          </p>
        </div>
        <ul className="divide-y divide-white/10 rounded-xl border border-white/10">
          {me.data?.providers.map((p) => <ProviderKey key={p.id} p={p} />)}
        </ul>
      </section>

      <section className="space-y-3">
        <h2 className="text-lg font-semibold">Account</h2>
        <p className="text-sm text-stone-400">Signed in as <span className="text-stone-200">{me.data?.username}</span></p>
        {me.data && <NameForm key={me.data.name} name={me.data.name ?? ""} />}
        {me.data && <PasswordForm username={me.data.username} hasPassword={me.data.has_password} />}
        <button onClick={() => (!saved.length || confirm("Signing out also deletes the downloads on this device. Sign out?")) && logout.mutate()} className="rounded-full border border-white/10 px-4 py-2 text-sm hover:bg-white/5">
          Sign out
        </button>
        {logout.error && <p className="text-sm text-red-400">Couldn't sign out: {logout.error.message}</p>}
      </section>
    </div>
  );
}

function NameForm({ name: saved }: { name: string }) {
  const qc = useQueryClient();
  const [name, setName] = useState(saved);
  const save = useMutation({
    mutationFn: () => api.saveName(name),
    onSuccess: () => qc.invalidateQueries(),
  });
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
      className="space-y-1.5"
    >
      <label htmlFor="name" className="block text-sm text-stone-400">Your name on audiobooks you help make</label>
      <div className="flex gap-2">
        <input
          id="name"
          maxLength={40}
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="Anonymous"
          className="min-w-0 flex-1 rounded-lg border border-white/10 bg-white/5 px-3 py-2 text-sm outline-none focus:border-amber-500"
        />
        <button disabled={save.isPending || name.trim() === saved} className="rounded-full border border-white/10 px-4 py-2 text-sm hover:bg-white/5 disabled:opacity-50">Save</button>
      </div>
      <p className="text-xs text-stone-500">Everyone signed in can see it. Your username is never shown to them.</p>
      {save.error && <p className="text-sm text-red-400">{save.error.message}</p>}
    </form>
  );
}

function PasswordForm({ username, hasPassword }: { username: string; hasPassword: boolean }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [current, setCurrent] = useState("");
  const [password, setPassword] = useState("");
  const save = useMutation({
    mutationFn: () => api.savePassword(current, password),
    onSuccess: () => {
      setOpen(false);
      setCurrent("");
      setPassword("");
      return qc.invalidateQueries({ queryKey: ["me"] });
    },
  });
  const input = "w-full rounded-lg border border-white/10 bg-white/5 px-3 py-2 text-base outline-none focus:border-amber-500 sm:text-sm";

  if (hasPassword && !open) {
    return (
      <div className="space-y-1.5">
        <button onClick={() => { save.reset(); setOpen(true); }} className="rounded-full border border-white/10 px-4 py-2 text-sm hover:bg-white/5">Change password</button>
        {save.isSuccess && <p className="text-sm text-stone-300">Password saved. Other devices have to sign in again.</p>}
      </div>
    );
  }
  return (
    <form
      id="password"
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
      className={`space-y-3 rounded-xl border p-4 ${hasPassword ? "border-white/10" : "border-amber-500/50"}`}
    >
      <h3 className="font-medium">{hasPassword ? "Change password" : "Choose a password"}</h3>
      {!hasPassword && (
        <p className="text-sm text-stone-400">Sign-in links are gone. From now on you sign in as {username} with this password.</p>
      )}
      <input type="text" autoComplete="username" value={username} readOnly hidden />
      {hasPassword && (
        <label className="block space-y-1.5 text-sm text-stone-400">
          <span>Current password</span>
          <input type="password" required autoFocus autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} className={input} />
        </label>
      )}
      <label className="block space-y-1.5 text-sm text-stone-400">
        <span>New password, at least 10 characters</span>
        <input type="password" required minLength={10} maxLength={200} autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} className={input} />
      </label>
      <div className="flex gap-2">
        <button disabled={save.isPending} className="rounded-full bg-amber-500 px-4 py-2 text-sm font-semibold text-stone-950 hover:bg-amber-400 disabled:opacity-60">
          {save.isPending ? "Saving…" : "Save password"}
        </button>
        {hasPassword && (
          <button type="button" onClick={() => setOpen(false)} className="rounded-full px-4 py-2 text-sm text-stone-400 hover:bg-white/10">Cancel</button>
        )}
      </div>
      <p className="text-xs text-stone-500">Saving signs out your other devices.</p>
      {save.error && <p className="text-sm text-red-400">{save.error.message}</p>}
    </form>
  );
}

function ProviderKey({ p }: { p: Provider }) {
  const qc = useQueryClient();
  const [key, setKey] = useState("");
  const [editing, setEditing] = useState(false);
  const refresh = () => qc.invalidateQueries({ queryKey: ["me"] });

  const save = useMutation({
    mutationFn: () => api.saveKey(p.id, key),
    onSuccess: () => {
      setKey("");
      setEditing(false);
      refresh();
    },
  });
  const remove = useMutation({
    mutationFn: () => api.deleteKey(p.id),
    onSuccess: () => {
      save.reset();
      refresh();
    },
  });
  const close = () => {
    setKey("");
    save.reset();
    setEditing(false);
  };
  const error = save.error ?? remove.error;

  return (
    <li className="space-y-3 px-4 py-3">
      <div className="flex items-center gap-2">
        <div className="min-w-0 flex-1">
          <h3 className="font-medium">{p.label}</h3>
          <p className="text-xs text-stone-500">{p.models.map(modelName).join(" and ")}</p>
        </div>
        {p.has_key && <span className="font-mono text-sm text-stone-300">…{p.key_hint}</span>}
        {!editing && (
          <button
            onClick={() => setEditing(true)}
            aria-label={`${p.has_key ? "Replace" : "Add"} ${p.label} key`}
            className="rounded-full px-3 py-1.5 text-sm text-amber-400 hover:bg-white/10"
          >
            {p.has_key ? "Replace" : "Add key"}
          </button>
        )}
        {p.has_key && !editing && (
          <button
            onClick={() => remove.mutate()}
            disabled={remove.isPending}
            aria-label={`Remove ${p.label} key`}
            className="rounded-full px-3 py-1.5 text-sm text-red-400 hover:bg-white/10"
          >
            Remove
          </button>
        )}
      </div>

      {save.data?.warning && p.has_key && (
        <p className="rounded-lg bg-amber-500/10 px-3 py-2 text-sm text-amber-300">{save.data.warning}</p>
      )}

      {editing && (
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
            autoFocus
            aria-label={`${p.label} API key`}
            value={key}
            onChange={(e) => setKey(e.target.value)}
            placeholder={p.placeholder}
            className="w-full rounded-lg border border-white/10 bg-white/5 px-3 py-2.5 font-mono text-sm outline-none focus:border-amber-500"
          />
          <p className="text-xs text-stone-500">
            <a href={p.keys_url} target="_blank" rel="noreferrer" className="underline hover:text-stone-300">Create a key at {p.label}</a>.
            {" "}Saving checks it there first.{p.note && ` ${p.note}`}
          </p>
          <div className="flex gap-2">
            <button disabled={save.isPending} className="rounded-full bg-amber-500 px-4 py-2 text-sm font-semibold text-stone-950 hover:bg-amber-400 disabled:opacity-60">
              {save.isPending ? "Checking…" : "Save key"}
            </button>
            <button type="button" onClick={close} className="rounded-full px-4 py-2 text-sm text-stone-400 hover:bg-white/10">
              Cancel
            </button>
          </div>
        </form>
      )}
      {error && <p className="text-sm text-red-400">{error.message}</p>}
    </li>
  );
}
