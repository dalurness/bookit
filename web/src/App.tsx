import { useEffect } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, Navigate, NavLink, Route, Routes, useLocation } from "react-router";
import { api, ApiError } from "./api";
import { confirmMe, rememberedMe } from "./device";
import { FullPlayer, MiniPlayer, PlayerProvider, usePlayer } from "./player";
import { LoginPage } from "./pages/Login";
import { DiscoverPage } from "./pages/Discover";
import { DownloadsPage } from "./pages/Downloads";
import { HistoryPage } from "./pages/History";
import { LibraryPage } from "./pages/Library";
import { QueuePage } from "./pages/Queue";
import { AddPage } from "./pages/Add";
import { ArticlePage } from "./pages/Article";
import { SettingsPage } from "./pages/Settings";

export function App() {
  const location = useLocation();
  const qc = useQueryClient();
  const me = useQuery({
    queryKey: ["me"],
    queryFn: api.me,
    staleTime: 60_000,
    // Open straight away with who was signed in last, connection or not.
    initialData: rememberedMe,
    initialDataUpdatedAt: 0,
    refetchInterval: (q) => (q.state.status === "error" ? 15_000 : false),
  });
  const confirmed = me.isFetchedAfterMount && me.isSuccess ? me.data : undefined;
  useEffect(() => {
    // First load, and again whenever the connection comes back.
    if (confirmed) void confirmMe(confirmed).then(() => {
      qc.invalidateQueries({ queryKey: ["articles"] });
      qc.invalidateQueries({ queryKey: ["queue"] });
    });
  }, [confirmed, qc]);

  if (location.pathname === "/login") return <LoginPage />;
  if (me.isPending) return <div className="p-8 text-stone-500">Loading…</div>;
  if (me.error instanceof ApiError && me.error.status === 401) return <Navigate to="/login" replace />;
  if (me.error && !me.data) return <div className="p-8 text-red-400">Couldn't reach Bookit: {me.error.message}</div>;

  return (
    <PlayerProvider username={me.data.username}>
      <Shell offline={me.isError} needsPassword={me.data?.has_password === false}>
        <Routes>
          <Route path="/" element={<LibraryPage />} />
          <Route path="/discover" element={<DiscoverPage />} />
          <Route path="/queue" element={<QueuePage />} />
          <Route path="/history" element={<HistoryPage />} />
          <Route path="/downloads" element={<DownloadsPage />} />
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

function Shell({ offline, needsPassword, children }: { offline: boolean; needsPassword: boolean; children: React.ReactNode }) {
  const { article } = usePlayer();
  const { pathname } = useLocation();
  const tab = ({ isActive }: { isActive: boolean }) =>
    `rounded-full px-2.5 py-1.5 sm:px-3 text-sm ${isActive ? "bg-white/10 text-white" : "text-stone-400 hover:text-white"}`;
  return (
    <div className={`min-h-dvh pt-[env(safe-area-inset-top)] ${article ? "pb-24" : "pb-8"}`}>
      <header className="sticky top-0 z-20 border-b border-white/5 bg-stone-950/90 backdrop-blur">
        <div className="mx-auto flex max-w-5xl items-center gap-2 px-4 py-3">
          <Link to="/" className="mr-auto flex items-center gap-2 text-lg font-bold tracking-tight">
            <img src="/icon.svg" alt="" className="h-7 w-7" /> <span className="max-sm:sr-only">Bookit</span>
          </Link>
          <NavLink to="/" className={() => tab({ isActive: ["/", "/queue", "/history", "/downloads"].includes(pathname) })}>Library</NavLink>
          <NavLink to="/discover" className={tab}>Discover</NavLink>
          <NavLink to="/settings" className={tab}>Settings</NavLink>
          <Link to="/add" className="ml-1 rounded-full bg-amber-500 px-3.5 py-1.5 text-sm font-semibold text-stone-950 hover:bg-amber-400">
            + Add
          </Link>
        </div>
        {offline && (
          <p className="bg-white/5 px-4 py-1.5 text-center text-xs text-stone-300">
            Can't reach Bookit. <Link to="/downloads" className="underline">Downloads</Link> still play, and your place is saved.
          </p>
        )}
        {needsPassword && pathname !== "/settings" && (
          <p className="bg-amber-500/15 px-4 py-2 text-center text-sm text-amber-200">
            Your account has no password yet. <Link to="/settings" className="font-semibold underline">Choose one</Link> so you can sign in again.
          </p>
        )}
      </header>
      <main className="mx-auto max-w-5xl px-4 py-6">{children}</main>
    </div>
  );
}
