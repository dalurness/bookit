import { useQuery } from "@tanstack/react-query";
import { Link, Navigate, NavLink, Route, Routes, useLocation } from "react-router";
import { api, ApiError } from "./api";
import { FullPlayer, MiniPlayer, PlayerProvider, usePlayer } from "./player";
import { LoginPage } from "./pages/Login";
import { LibraryPage } from "./pages/Library";
import { AddPage } from "./pages/Add";
import { ArticlePage } from "./pages/Article";
import { SettingsPage } from "./pages/Settings";

export function App() {
  const location = useLocation();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me, staleTime: 60_000 });

  if (location.pathname === "/login") return <LoginPage />;
  if (me.isPending) return <div className="p-8 text-stone-500">Loading…</div>;
  if (me.error instanceof ApiError && me.error.status === 401) return <Navigate to="/login" replace />;
  if (me.error) return <div className="p-8 text-red-400">Couldn't reach Bookit: {me.error.message}</div>;

  return (
    <PlayerProvider>
      <Shell>
        <Routes>
          <Route path="/" element={<LibraryPage />} />
          <Route path="/add" element={<AddPage />} />
          <Route path="/a/:id" element={<ArticlePage />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </Shell>
      <MiniPlayer />
      <FullPlayer />
    </PlayerProvider>
  );
}

function Shell({ children }: { children: React.ReactNode }) {
  const { article } = usePlayer();
  const tab = ({ isActive }: { isActive: boolean }) =>
    `rounded-full px-3 py-1.5 text-sm ${isActive ? "bg-white/10 text-white" : "text-stone-400 hover:text-white"}`;
  return (
    <div className={`min-h-dvh pt-[env(safe-area-inset-top)] ${article ? "pb-24" : "pb-8"}`}>
      <header className="sticky top-0 z-20 border-b border-white/5 bg-stone-950/90 backdrop-blur">
        <div className="mx-auto flex max-w-5xl items-center gap-2 px-4 py-3">
          <Link to="/" className="mr-auto flex items-center gap-2 text-lg font-bold tracking-tight">
            <img src="/icon.svg" alt="" className="h-7 w-7" /> Bookit
          </Link>
          <NavLink to="/" end className={tab}>Library</NavLink>
          <NavLink to="/settings" className={tab}>Settings</NavLink>
          <Link to="/add" className="ml-1 rounded-full bg-amber-500 px-3.5 py-1.5 text-sm font-semibold text-stone-950 hover:bg-amber-400">
            + Add
          </Link>
        </div>
      </header>
      <main className="mx-auto max-w-5xl px-4 py-6">{children}</main>
    </div>
  );
}
