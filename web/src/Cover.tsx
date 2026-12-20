import { coverUrl, type Article } from "./api";

// Cover art: the article's lead image when it has one, otherwise a
// typographic cover in a color picked from the title.
const PALETTE = [
  ["#7c2d12", "#f59e0b"],
  ["#1e3a8a", "#38bdf8"],
  ["#14532d", "#a3e635"],
  ["#581c87", "#f472b6"],
  ["#134e4a", "#5eead4"],
  ["#7f1d1d", "#fb7185"],
];

function hash(s: string): number {
  let h = 0;
  for (const c of s) h = (h * 31 + c.charCodeAt(0)) | 0;
  return Math.abs(h);
}

export function Cover({ article, className = "" }: { article: Pick<Article, "id" | "title" | "site_name" | "has_cover">; className?: string }) {
  if (article.has_cover) {
    return (
      // Lead images are usually wide (social cards), so show the whole image
      // over a blurred copy of itself rather than cropping it to a square.
      <div className={`relative aspect-square overflow-hidden rounded-lg bg-stone-800 ${className}`}>
        <img src={coverUrl(article.id)} alt="" aria-hidden className="absolute inset-0 h-full w-full scale-125 object-cover opacity-60 blur-xl" loading="lazy" />
        <img src={coverUrl(article.id)} alt="" className="relative h-full w-full object-contain" loading="lazy" />
      </div>
    );
  }
  const [bg, fg] = PALETTE[hash(article.title || article.id) % PALETTE.length];
  return (
    <div
      className={`flex aspect-square flex-col justify-between overflow-hidden rounded-lg p-3 ${className}`}
      style={{ background: `linear-gradient(150deg, ${bg}, #0c0a09)` }}
    >
      <p className="line-clamp-4 text-sm font-bold leading-snug" style={{ color: fg }}>
        {article.title}
      </p>
      <p className="truncate text-[10px] uppercase tracking-wider text-white/60">{article.site_name}</p>
    </div>
  );
}
