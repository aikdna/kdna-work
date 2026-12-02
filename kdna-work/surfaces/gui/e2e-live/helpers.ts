import { lstatSync, readdirSync } from "fs";
import { basename, join } from "path";
import type { Page } from "@playwright/test";
import { loadLiveEnvironment } from "./environment.ts";

// Shared helpers for the LIVE smoke specs (real backend + real model). Kept out of the hermetic
// suite (separate dir/config); see e2e/README.md.

export const BACKEND = loadLiveEnvironment().backend;

/** Fetch from the live sidecar with its per-launch authentication token. */
export function backendFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  const environment = loadLiveEnvironment();
  if (!path.startsWith("/v1/") || path.includes("\\")) throw new Error("NOT_RUN: invalid live API path");
  headers.set("X-Kdna-Work-Token", environment.token);
  return fetch(`${environment.backend}${path}`, { ...init, headers, redirect: "error",
    signal: init.signal ?? AbortSignal.timeout(5000) });
}

/** Missing models are NOT_RUN failures, never a successful all-skipped live suite. */
export async function scratchBaseIfReady(): Promise<string> {
  const environment = loadLiveEnvironment();
  const res = await backendFetch("/v1/settings");
  const settings = await res.json();
  if (!res.ok || settings.scratch_base !== environment.scratch) {
    throw new Error("NOT_RUN: isolated backend settings mismatch");
  }
  if (!settings.model_ready) throw new Error("NOT_RUN: no authorized live model ready");
  return environment.scratch;
}

/** Newest `name` file across the per-session scratch dirs (each live session gets its own). */
export function newestFile(scratchBase: string, name: string): string | null {
  if (scratchBase !== loadLiveEnvironment().scratch || basename(name) !== name || name === "." || name === "..") {
    throw new Error("NOT_RUN: artifact lookup outside isolated scratch");
  }
  let best: { path: string; mtime: number } | null = null;
  let dirs: string[];
  try {
    dirs = readdirSync(scratchBase);
  } catch {
    return null;
  }
  for (const d of dirs) {
    const f = join(scratchBase, d, name);
    try {
      if (!lstatSync(join(scratchBase, d)).isDirectory() || lstatSync(join(scratchBase, d)).isSymbolicLink()) continue;
      const st = lstatSync(f);
      if (!st.isFile() || st.isSymbolicLink()) continue;
      if (!best || st.mtimeMs > best.mtime) best = { path: f, mtime: st.mtimeMs };
    } catch {
      /* not in this session dir */
    }
  }
  return best?.path ?? null;
}

/** Open a fresh Cowork session via the split button's persona menu. */
export async function startCoworkSession(page: Page) {
  await page.goto("/");
  await page.getByRole("button", { name: "Choose a persona" }).click();
  await page.getByText(/Produce a deliverable/).click();
}

/** Switch the composer's permission mode from the default "Ask me before each step". */
export async function selectMode(page: Page, label: "Full access" | "Plan" | "Discuss") {
  await page.getByText("Ask me before each step").click();
  await page.getByText(label, { exact: true }).click();
}

/** Type a task and send it. */
export async function sendTask(page: Page, text: string) {
  await page.getByPlaceholder(/Turn these materials/).fill(text);
  // exact — "Send" is a substring of the Inbox control's "Sending approvals…" title when unattended.
  await page.getByRole("button", { name: "Send", exact: true }).click();
}
