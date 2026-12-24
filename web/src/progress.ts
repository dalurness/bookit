// The listener's place in each article. It is written to this device first and
// then to the server, so nothing is lost offline; whatever the server hasn't
// confirmed is sent again once it can be reached. Confirmed places stay until
// the article is loaded again, because a download's own record is older.

import { api, ApiError, type Article, type QueueItem } from "./api";

type Place = { position_seconds: number; finished: boolean; at: string; synced?: boolean };
const KEY = "bookit.progress";

function read(): Record<string, Place> {
  try {
    return JSON.parse(localStorage.getItem(KEY) ?? "{}");
  } catch {
    return {};
  }
}

function write(places: Record<string, Place>) {
  try {
    localStorage.setItem(KEY, JSON.stringify(places));
  } catch {
    /* storage is full; the server still gets it */
  }
}

async function send(id: string, { position_seconds, finished, at }: Place) {
  let gone = false;
  try {
    await api.saveProgress(id, { position_seconds, finished, at });
  } catch (e) {
    // Keep it for later, unless the article is gone.
    gone = e instanceof ApiError && e.status === 404;
    if (!gone) return;
  }
  const places = read();
  if (places[id]?.at !== at) return; // a newer place was saved meanwhile
  if (gone) delete places[id];
  else places[id].synced = true;
  write(places);
}

export function savePlace(id: string, position_seconds: number, finished: boolean): Promise<void> {
  const places = read();
  const unsent = places[id] && !places[id].synced ? places[id] : undefined;
  const place = { position_seconds, finished: finished || (unsent?.finished ?? false), at: new Date().toISOString() };
  write({ ...places, [id]: place });
  return send(id, place);
}

export async function syncPlaces(): Promise<void> {
  await Promise.all(Object.entries(read()).filter(([, place]) => !place.synced).map(([id, place]) => send(id, place)));
}

/** An article from the server, with any place the server doesn't have yet. */
export function withUnsentPlace<T extends Article>(a: T): T {
  const places = read();
  if (places[a.id]?.synced) {
    delete places[a.id]; // the server's answer is at least as new
    write(places);
  }
  return withLocalPlace(a);
}

/** An article from a download's record, with the last place saved on this device. */
export function withLocalPlace<T extends Article>(a: T): T {
  const place = read()[a.id];
  return place ? { ...a, position_seconds: place.position_seconds, finished: a.finished || place.finished } : a;
}

/** An article in the queue, with whichever place is newer: the server's or this device's. */
export function withNewestPlace(a: QueueItem): QueueItem {
  const place = read()[a.id];
  return place && (!a.position_at || Date.parse(place.at) > Date.parse(a.position_at)) ? { ...a, position_seconds: place.position_seconds } : a;
}

/** Whether an article was played to the end on this device after `since`. */
export function finishedSince(id: string, since: string): boolean {
  const place = read()[id];
  return !!place?.finished && Date.parse(place.at) >= Date.parse(since);
}

export const clearPlaces = () => localStorage.removeItem(KEY);
