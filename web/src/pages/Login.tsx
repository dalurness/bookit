import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router";
import { api } from "../api";

export function LoginPage() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [creating, setCreating] = useState(false);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [shown, setShown] = useState(false);
  const options = useQuery({ queryKey: ["auth-options"], queryFn: api.authOptions });
  const enter = useMutation({
    mutationFn: () => (creating ? api.signUp : api.signIn)(username, password),
    onSuccess: async () => {
      await qc.resetQueries({ queryKey: ["me"] }); // it still holds the "not signed in" answer
      navigate("/", { replace: true });
    },
  });
  const input = "w-full rounded-lg border border-white/10 bg-white/5 px-3 py-2.5 outline-none focus:border-amber-500";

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
        <form
          onSubmit={(e) => {
            e.preventDefault();
            enter.mutate();
          }}
          className="space-y-4"
        >
          <div className="space-y-1.5">
            <label className="block text-sm text-stone-400" htmlFor="username">Username</label>
            <input
              id="username"
              name="username"
              required
              autoFocus
              autoComplete="username"
              autoCapitalize="none"
              autoCorrect="off"
              spellCheck={false}
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              className={input}
            />
          </div>
          <div className="space-y-1.5">
            <label className="block text-sm text-stone-400" htmlFor="password">Password{creating && ", at least 10 characters"}</label>
            <div className="relative">
              <input
                id="password"
                name="password"
                type={shown ? "text" : "password"}
                required
                minLength={creating ? 10 : undefined}
                maxLength={200}
                autoComplete={creating ? "new-password" : "current-password"}
                autoCapitalize="none"
                spellCheck={false}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                className={`${input} pr-16`}
              />
              <button type="button" onClick={() => setShown(!shown)} aria-label={shown ? "Hide password" : "Show password"} className="absolute inset-y-0 right-0 px-3 text-sm text-stone-400 hover:text-white">
                {shown ? "Hide" : "Show"}
              </button>
            </div>
          </div>
          {enter.error && <p role="alert" className="text-sm text-red-400">{enter.error.message}</p>}
          <button disabled={enter.isPending} className="w-full rounded-lg bg-amber-500 px-4 py-2.5 font-semibold text-stone-950 hover:bg-amber-400 disabled:opacity-60">
            {creating ? "Create account" : "Sign in"}
          </button>
        </form>
        {options.data?.signup && (
          <p className="mt-6 text-center text-sm text-stone-400">
            {creating ? "Already have an account?" : "New here?"}{" "}
            <button
              onClick={() => {
                setCreating(!creating);
                enter.reset();
              }}
              className="text-amber-400 hover:underline"
            >
              {creating ? "Sign in" : "Create an account"}
            </button>
          </p>
        )}
      </div>
    </div>
  );
}
