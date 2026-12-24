import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import { QueueToggle } from "../queue";
import { Empty, LibraryTabs, LoadError, Row } from "../lists";

export function HistoryPage() {
  const history = useQuery({ queryKey: ["articles", "history"], queryFn: () => api.articles("history") });
  return (
    <div className="space-y-6">
      <LibraryTabs />
      {history.data ? (
        history.data.length ? (
          <ul className="divide-y divide-white/5 rounded-xl bg-white/[0.03]">
            {history.data.map((a) => (
              <Row key={a.id} article={a} detail={`Last listened ${new Date(a.listened_at!).toLocaleDateString(undefined, { dateStyle: "medium" })}`}>
                <QueueToggle article={a} className="mr-3 shrink-0" />
              </Row>
            ))}
          </ul>
        ) : (
          <Empty>Articles you listen to show up here.</Empty>
        )
      ) : history.error ? (
        <LoadError error={history.error} />
      ) : (
        <p className="text-stone-500">Loading…</p>
      )}
    </div>
  );
}
