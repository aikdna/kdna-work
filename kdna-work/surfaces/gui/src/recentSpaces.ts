// Recent-space hygiene for the "最近使用" list (UI direction D5, owner 2026-09-16).
//
// "最近使用" is a shortcut to folders the user actually chose to work in. Two classes of
// entry are never that, and both used to render as clickable rows:
//
//   1. folders that are gone — the server reports `exists`, but the answer is already stale
//      by the time the picker opens, and a dead row is a dead end the user has to read;
//   2. OS temp locations (`/tmp`, `/private/tmp`, `/var/folders/<…>/T/…`) — a scratch path
//      the system owns, never something a user re-opens as a project.
//
// Kept as a pure function so the filter is testable without a server, and shared by every
// surface that renders recents (the first-screen space popover, the folder gate, the
// Code-persona fallback) so they can never disagree about what "recent" means.

import type { RecentWorkspace } from "./api";

// Temp roots, in the forms macOS reports them (a symlinked /tmp arrives as /private/tmp).
const TEMP_ROOTS = ["/tmp/", "/private/tmp/", "/var/folders/", "/private/var/folders/"];

/** True for an empty path or an OS temp/scratch location that is not a user workspace. */
export function isTemporaryPath(path: string): boolean {
  const p = (path || "").trim();
  if (!p) return true;
  const withSep = p.endsWith("/") ? p : `${p}/`;
  return TEMP_ROOTS.some((root) => withSep.startsWith(root));
}

/** The recents worth showing: real, existing, non-temp folders, de-duplicated, in order. */
export function usableSpaces(list: RecentWorkspace[] | null | undefined): RecentWorkspace[] {
  const seen = new Set<string>();
  const out: RecentWorkspace[] = [];
  for (const w of list || []) {
    if (!w || !w.path || !w.exists) continue;
    if (isTemporaryPath(w.path)) continue;
    if (seen.has(w.path)) continue;
    seen.add(w.path);
    out.push(w);
  }
  return out;
}
