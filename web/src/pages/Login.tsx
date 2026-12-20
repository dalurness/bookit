import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { useSearchParams } from "react-router";
import { api } from "../api";

export function LoginPage() {
  const [params] = useSearchParams();
  const [email, setEmail] = useState("");
  const send = useMutation({ mutationFn: (e: string) => api.requestLink(e) });

  return (
    <div className="flex min-h-dvh items-center justify-center px-6">
      <div className="w-full max-w-sm">
        <div className="mb-8 flex items-center gap-3">
          <img src="/icon.svg" alt="" className="h-12 w-12" />
          <div>
            <h1 className="text-2xl font-bold tracking-tight">Bookit</h1>
            <p className="text-sm text-stone-400">Articles, narrated.</p>
          </div>
        </div>
        {params.get("error") && !send.data && (
          <p className="mb-4 rounded-lg bg-red-500/10 px-3 py-2 text-sm text-red-300">That sign-in link has expired or was already used. Ask for a new one.</p>
        )}
        {send.data ? (
          send.data.dev_link ? (
            <div className="space-y-4">
              <p className="text-sm text-stone-300">This instance has no email server, so here is your sign-in link:</p>
              <a href={send.data.dev_link} className="block rounded-lg bg-amber-500 px-4 py-3 text-center font-semibold text-stone-950 hover:bg-amber-400">
                Sign in as {email.trim().toLowerCase()}
              </a>
            </div>
          ) : (
            <p className="text-stone-300">
              Check <span className="font-medium text-white">{email}</span> for a sign-in link. It works once, for 15 minutes.
            </p>
          )
        ) : (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              send.mutate(email);
            }}
            className="space-y-3"
          >
            <label className="block text-sm text-stone-400" htmlFor="email">Email</label>
            <input
              id="email"
              type="email"
              required
              autoFocus
              autoComplete="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              className="w-full rounded-lg border border-white/10 bg-white/5 px-3 py-2.5 outline-none focus:border-amber-500"
              placeholder="you@example.com"
            />
            {send.error && <p className="text-sm text-red-400">{send.error.message}</p>}
            <button disabled={send.isPending} className="w-full rounded-lg bg-amber-500 px-4 py-2.5 font-semibold text-stone-950 hover:bg-amber-400 disabled:opacity-60">
              {send.isPending ? "Sending…" : "Email me a sign-in link"}
            </button>
            <p className="text-xs text-stone-500">New here? The same link creates your account.</p>
          </form>
        )}
      </div>
    </div>
  );
}
