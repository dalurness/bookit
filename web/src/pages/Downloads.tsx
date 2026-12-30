import { useQuery } from "@tanstack/react-query";
import { cancelDownload, downloadsSupported, formatBytes, removeAllDownloads, removeDownload, storageEstimate, useDownloads } from "../downloads";
import { Empty, LibraryTabs, Row } from "../lists";
import { withLocalPlace } from "../progress";

export function DownloadsPage() {
  return (
    <div className="space-y-6">
      <LibraryTabs />
      <DownloadList />
    </div>
  );
}

export function DownloadList() {
  const { ready, saved, kept, active } = useDownloads();
  const total = saved.reduce((sum, d) => sum + d.bytes, 0);
  const keptBytes = kept.reduce((sum, d) => sum + d.bytes, 0);
  const storage = useQuery({ queryKey: ["storage", total + keptBytes], queryFn: storageEstimate, placeholderData: (old) => old });

  if (!downloadsSupported) return <Empty>Downloads need a secure address: https://, or localhost on this computer.</Empty>;
  if (!ready) return <p className="text-stone-500">Loading…</p>;
  const { usage = null, quota = null, persisted = false } = storage.data ?? {};
  const inProgress = Object.entries(active);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
        <p className="mr-auto text-stone-300">
          <span className="font-medium text-stone-100">{saved.length ? formatBytes(total) : "Nothing"} downloaded</span>
          {quota !== null && usage !== null && ` · up to ${formatBytes(Math.max(0, quota - usage))} more allowed by this browser`}
        </p>
        {saved.length > 1 && (
          <button onClick={() => confirm("Delete all downloads from this device?") && removeAllDownloads()} className="text-red-400 hover:underline">
            Delete all
          </button>
        )}
      </div>
      {inProgress.map(([id, a]) => (
        <div key={id} className="flex items-center gap-4 rounded-xl bg-white/[0.03] px-4 py-3 text-sm">
          <span className="flex-1">Downloading… {formatBytes(a.received)}{a.total ? ` of ${formatBytes(a.total)}` : ""}</span>
          <button onClick={() => cancelDownload(id)} className="text-stone-400 hover:text-white">Cancel</button>
        </div>
      ))}
      {saved.length > 0 ? (
        <ul className="divide-y divide-white/5 rounded-xl bg-white/[0.03]">
          {saved.map((d) => (
            <Row key={d.article.id} article={withLocalPlace(d.article)} detail={formatBytes(d.bytes)}>
              <button
                onClick={() => removeDownload(d.article.id)}
                aria-label={`Delete the download of ${d.article.title}`}
                className="shrink-0 px-4 py-3 text-sm text-red-400 hover:underline"
              >
                Delete
              </button>
            </Row>
          ))}
        </ul>
      ) : (
        inProgress.length === 0 && <Empty>Open an article and choose Download to listen to it without a connection.</Empty>
      )}
      {kept.length > 0 && (
        <p className="text-xs text-stone-500">
          What you listened to in the last day also takes {formatBytes(keptBytes)}, so it plays smoothly on a poor connection. It is deleted by itself.
        </p>
      )}
      <p className="text-xs text-stone-500">
        The limit is the browser's own estimate, based on the size of the disk, so the free space may be less.
        {saved.length > 0 && !persisted && " This browser may clear downloads if the disk fills up or Bookit goes unused for a while. Installing Bookit as an app makes that less likely."}
      </p>
    </div>
  );
}
