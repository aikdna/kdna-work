import type { Attachment } from "./types";

export const MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024;
export const MAX_ATTACHMENT_TEXT = 200000;
const TEXT_RE =
  /\.(txt|md|markdown|csv|tsv|json|ya?ml|log|ini|toml|py|js|ts|tsx|jsx|rs|go|java|c|h|cpp|sh|html?|css|sql|xml)$/i;

export type AttachmentReadFailure = "unsupported" | "oversize" | "readerror" | "text_limit";
export type AttachmentReadResult =
  | { ok: true; attachment: Attachment }
  | { ok: false; reason: AttachmentReadFailure };

// Local preparation only: success does not imply server receipt or model consumption.
export const isPdfFile = (file: File) =>
  file.type === "application/pdf" || /\.pdf$/i.test(file.name);

export function readFileResult(file: File): Promise<AttachmentReadResult> {
  const isImage = file.type.startsWith("image/");
  const isPdf = isPdfFile(file);
  const isText = !isPdf && (file.type.startsWith("text/") || TEXT_RE.test(file.name));
  if (!isImage && !isPdf && !isText) return Promise.resolve({ ok: false, reason: "unsupported" });
  if (file.size > MAX_ATTACHMENT_BYTES) return Promise.resolve({ ok: false, reason: "oversize" });
  return new Promise((resolve) => {
    const reader = new FileReader();
    const fail = () => resolve({ ok: false, reason: "readerror" });
    reader.onerror = fail;
    reader.onabort = fail;
    reader.onload = () => {
      if (typeof reader.result !== "string") { fail(); return; }
      // Match Python's WS validator: Unicode code points, not UTF-16 code units.
      if (isText && !isImage) {
        let characters = 0;
        for (const _ of reader.result) {
          if (++characters > MAX_ATTACHMENT_TEXT) {
            resolve({ ok: false, reason: "text_limit" });
            return;
          }
        }
      }
      resolve({
        ok: true,
        attachment: isImage
          ? { kind: "image", name: file.name || "image", mime: file.type, data_url: reader.result }
          : isPdf
            ? { kind: "pdf", name: file.name || "file.pdf", mime: "application/pdf", data_url: reader.result }
            : { kind: "text", name: file.name || "file.txt", mime: file.type, text: reader.result },
      });
    };
    try {
      if (isImage || isPdf) reader.readAsDataURL(file);
      else reader.readAsText(file);
    } catch { fail(); }
  });
}

// Preserve the existing nullable contract for callers outside the composer.
export async function readFile(file: File): Promise<Attachment | null> {
  const result = await readFileResult(file);
  return result.ok ? result.attachment : null;
}
