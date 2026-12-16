// Finder "Open With" & cold/hot launch `.kdna` handover bridge. The Rust shell
// receives OS file-open events (Apple Event `RunEvent::Opened`, cold CLI argv,
// and single-instance argv forwarding) and emits sanitized opaque `selectionId`
// records on `kdna:pending-open` (never raw host filesystem paths).
// In the browser this is inert (single-codebase rule): no listener, no event.
//
// Opening a `.kdna` file in the built-in Reader is strictly read-only inspection:
// activation and library installation still remain explicit user actions.

import type { ClaimedKdnaFile } from "./tauri";
import { resolveTauriListen } from "./tauriBridge";

export const MAX_KDNA_DROP_BYTES = 16 * 1024 * 1024;

export function listenPendingOpenKdna(handler: (files: ClaimedKdnaFile[]) => void): () => void {
  const listen = resolveTauriListen();
  if (!listen) return () => {};
  let unlisten: (() => void) | undefined;
  listen("kdna:pending-open", (e: { payload?: unknown }) => {
    const payload = e?.payload;
    if (!Array.isArray(payload)) return;
    const valid = payload.filter(
      (item): item is ClaimedKdnaFile =>
        Boolean(
          item &&
            typeof item === "object" &&
            typeof (item as ClaimedKdnaFile).selectionId === "string" &&
            (item as ClaimedKdnaFile).selectionId.length > 0 &&
            typeof (item as ClaimedKdnaFile).fileName === "string" &&
            (item as ClaimedKdnaFile).fileName.length > 0,
        ),
    );
    if (valid.length) handler(valid);
  })
    .then((u: () => void) => {
      unlisten = u;
    })
    .catch(() => {});
  return () => unlisten?.();
}

/** Last path component, for display only — never used to build or resolve a path. */
export function fileNameOf(path: string): string {
  const parts = path.split(/[\\/]/).filter((p) => p.length > 0);
  return parts.length ? parts[parts.length - 1] : path;
}

export function isKdnaFileName(name: string): boolean {
  return typeof name === "string" && /\.kdna$/i.test(name.trim());
}

/** Read dropped or picker-selected `.kdna` File objects into bounded in-memory bytes. */
export async function readDroppedKdnaFiles(
  fileList: FileList | File[],
): Promise<Array<{ name: string; bytes: Uint8Array }>> {
  const files = Array.from(fileList || []).filter((file) => isKdnaFileName(file?.name));
  const out: Array<{ name: string; bytes: Uint8Array }> = [];
  for (const file of files) {
    if (file.size <= 0 || file.size > MAX_KDNA_DROP_BYTES) continue;
    const buf = await file.arrayBuffer();
    if (buf.byteLength > 0 && buf.byteLength <= MAX_KDNA_DROP_BYTES) {
      out.push({ name: fileNameOf(file.name), bytes: new Uint8Array(buf) });
    }
  }
  return out;
}
