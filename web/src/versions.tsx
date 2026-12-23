import { Link } from "react-router";
import { formatDuration, formatUsd, modelName, plural, type Credit, type Version } from "./api";

// Versions of one page are told apart by the models that made them and when,
// with the people who paid for them credited underneath.

const personName = (c: Credit) => c.name ?? (c.me ? "you" : "someone");
export const andList = (items: string[]) => new Intl.ListFormat("en").format(items);

export function creditLine(credits: Credit[], withChapters = false): string {
  const names = credits.map((c) => (withChapters && credits.length > 1 ? `${personName(c)} (${plural(c.chapters, "chapter")})` : personName(c)));
  return andList([...new Set(names)]);
}

export function versionLabel(v: Version): string {
  if (v.status === "queued" || v.status === "running") return "Being made now";
  if (v.status !== "ready") return "Unfinished";
  if (v.offline) return "Read as is, without AI";
  return andList(v.models.map(modelName)) || "AI";
}

function VersionRow({ v, here }: { v: Version; here: boolean }) {
  const date = new Date(v.created_at).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
  const facts = [
    v.status === "ready" ? formatDuration(v.duration_seconds) : v.chapters_total && `${v.chapters_done} of ${plural(v.chapters_total, "chapter")} done`,
    v.words && plural(v.words, "word"),
    v.cost_usd > 0 && formatUsd(v.cost_usd),
  ].filter(Boolean);
  const body = (
    <>
      <span className="min-w-0 flex-1">
        <span className="block text-sm font-medium">
          {versionLabel(v)} <span className="font-normal text-stone-400">· {date}</span>
        </span>
        <span className="block text-xs text-stone-400">{facts.join(" · ")}</span>
        <span className="block text-xs text-stone-400">
          By {creditLine(v.credits, true)}
          {v.same_text === false && <span className="text-amber-400"> · different article text</span>}
        </span>
      </span>
      <span className="shrink-0 text-xs text-stone-400">{here ? "This one" : v.status === "ready" ? "Open" : "See progress"}</span>
    </>
  );
  const row = "flex items-center gap-3 px-4 py-3";
  return <li>{here ? <div className={`${row} bg-white/5`}>{body}</div> : <Link to={`/a/${v.id}`} className={`${row} hover:bg-white/5`}>{body}</Link>}</li>;
}

export function VersionRows({ versions, here }: { versions: Version[]; here?: string }) {
  return (
    <ul className="divide-y divide-white/5 overflow-hidden rounded-xl bg-white/[0.03]">
      {versions.map((v) => <VersionRow key={v.id} v={v} here={v.id === here} />)}
    </ul>
  );
}

/** On the article page. The first version is the one being shown. */
export function VersionList({ versions, url }: { versions: Version[]; url: string }) {
  return (
    <section>
      <div className="mb-2 flex items-baseline justify-between gap-4">
        <h2 className="text-sm font-semibold uppercase tracking-wider text-stone-400">{versions.length > 1 ? "Versions" : "Version"}</h2>
        <Link to={`/add?url=${encodeURIComponent(url)}`} className="text-sm text-amber-400 hover:underline">Make a new version</Link>
      </div>
      <VersionRows versions={versions} here={versions[0].id} />
    </section>
  );
}
