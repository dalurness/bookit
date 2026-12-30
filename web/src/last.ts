// What was played last, so the player bar is there again when the app opens.
// This device's record shows straight away, with or without a connection; the
// server then says whether another device has played something since.

import { api, ApiError, type Article, type Playable } from "./api";

type Last = { username: string; article: Playable; at: string };
const KEY = "bookit.last";

export const forgetLast = () => localStorage.removeItem(KEY);

export function rememberLast(username: string, article: Playable, at = new Date().toISOString()) {
  try {
    localStorage.setItem(KEY, JSON.stringify({ username, article, at } satisfies Last));
  } catch {
    /* storage is full; the server still knows */
  }
}

function read(username: string): Last | undefined {
  try {
    const last = JSON.parse(localStorage.getItem(KEY) ?? "null") as Last | null;
    return last?.username === username ? last : undefined;
  } catch {
    return undefined;
  }
}

export const atEnd = (a: Article) => !!a.duration_seconds && a.position_seconds >= a.duration_seconds - 5;

export function lastPlayed(username: string): Playable | null {
  const last = read(username);
  return last && !atEnd(last.article) ? last.article : null;
}

/** What to offer according to the server, or null when there is nothing to go on with. */
export async function findLastPlayed(username: string): Promise<Playable | null> {
  const [latest] = await api.articles("history");
  const here = read(username); // after waiting, so it is as new as can be
  const newer = (listened: string | null | undefined) => !!listened && (!here || Date.parse(listened) > Date.parse(here.at));
  const id = newer(latest?.listened_at) ? latest.id : here?.article.id;
  if (!id) return null;

  let article: Playable;
  try {
    article = await api.article(id);
  } catch (e) {
    if (!(e instanceof ApiError && e.status === 404)) throw e;
    if (here?.article.id === id) forgetLast(); // deleted
    return null;
  }
  const mine = here?.article.id === id ? here.article : undefined;
  if (mine && !newer(article.listened_at)) article = { ...article, position_seconds: mine.position_seconds };
  // Marked as read since. One that was read before and is played again stays.
  const markedRead = article.finished && !mine?.finished;
  if (article.status !== "ready" || atEnd(article) || markedRead) {
    if (mine) forgetLast();
    return null;
  }
  if (newer(article.listened_at)) rememberLast(username, article, article.listened_at!);
  return article;
}
