// What this device remembers about the signed-in person, so the app opens
// without a connection. It belongs to one account at a time.

import type { Me } from "./api";
import { removeAllDownloads } from "./downloads";
import { forgetLast } from "./last";
import { clearPlaces, syncPlaces } from "./progress";
import { forgetQueue } from "./queue";

const KEY = "bookit.me";

export function rememberedMe(): Me | undefined {
  try {
    return JSON.parse(localStorage.getItem(KEY) ?? "null") ?? undefined;
  } catch {
    return undefined;
  }
}

export async function forgetDevice(): Promise<void> {
  localStorage.removeItem(KEY);
  clearPlaces();
  forgetQueue();
  forgetLast();
  await removeAllDownloads();
}

/** The server confirmed who is signed in: clear anything left by someone else, then sync. */
export async function confirmMe(me: Me): Promise<void> {
  const before = rememberedMe();
  // Before passwords, what is now the username was saved as the email.
  const was = before && (before.username ?? (before as { email?: string }).email);
  if (before && was !== me.username) await forgetDevice();
  localStorage.setItem(KEY, JSON.stringify(me));
  await syncPlaces();
}
