import type { Attachment } from "./types";
import type { ComposerDraft } from "./components/Composer";

const prefix = "kdnawork:composer-text-draft:";
const ownerKey = `${prefix}owner`;

type Submission = { sessionId: string; id: string };
type StoredText = { text: string; submission?: Submission };

/** The marker changes on logout, even if the next verified account has the same subject. */
export function setComposerTextDraftOwner(owner?: string): string | undefined {
  try {
    const current = localStorage.getItem(ownerKey);
    if (current && owner) {
      try {
        const parsed = JSON.parse(current);
        if (parsed?.owner === owner && typeof parsed.generation === "string") return current;
      } catch { /* Replace an unreadable ownership record. */ }
    }
    if (!current && !owner) return;
    for (let index = localStorage.length - 1; index >= 0; index--) {
      const key = localStorage.key(index);
      if (key?.startsWith(prefix)) localStorage.removeItem(key);
    }
    if (!owner) return;
    const marker = JSON.stringify({ owner, generation: crypto.randomUUID() });
    localStorage.setItem(ownerKey, marker);
    return marker;
  } catch { /* The existing in-memory draft still works if storage is unavailable. */ }
}

function readStoredText(raw: string | null): StoredText | undefined {
  if (!raw) return;
  const value = JSON.parse(raw) as Partial<StoredText> | null;
  if (typeof value?.text !== "string" || !value.text) return;
  const submission = value.submission;
  if (submission !== undefined && (!submission || typeof submission.id !== "string" || !submission.id ||
      typeof submission.sessionId !== "string" || !submission.sessionId)) return;
  return { text: value.text, submission };
}

/** The existing Composer ref retains the live draft. The local copy is text and a delivery id. */
export class WorkTextDraft {
  private value: ComposerDraft = { text: "", attachments: [] };
  private binding?: { key: string; marker: string; allowed: () => boolean };
  private saved: string | null = null;
  private waiting?: StoredText;
  private submission?: Submission;
  private restoredSubmission = false;
  revision = 0;

  get current(): ComposerDraft { return this.value; }

  set current(next: ComposerDraft) {
    const edited = next.text !== this.value.text || next.attachments !== this.value.attachments;
    this.value = next;
    if (!edited) return;
    // Instant-clear on send empties the live textarea while keeping the in-flight submission
    // persisted in localStorage until the server confirms receipt (or a newer edit replaces it).
    if (
      this.submission &&
      next.pendingSubmissionId === this.submission.id &&
      next.text === "" &&
      next.attachments.length === 0
    ) {
      return;
    }
    this.waiting = undefined;
    this.submission = undefined;
    this.restoredSubmission = false;
    this.persist();
  }

  bind(owner: string, marker: string, slot: readonly string[], allowed: () => boolean) {
    const key = prefix + JSON.stringify([owner, ...slot]);
    if (this.binding?.key === key && this.binding.marker === marker) { this.binding.allowed = allowed; return; }
    this.binding = { key, marker, allowed };
    try {
      if (!this.canUseStorage()) return;
      this.saved = localStorage.getItem(key);
      if (this.value.text) { this.persist(); return; }
      const stored = readStoredText(this.saved);
      if (stored?.submission) this.waiting = stored;
      else if (stored) this.restore(stored.text);
    } catch { /* Treat corrupt or unavailable storage as an empty local copy. */ }
  }

  sent(sessionId: string, id: string, text: string, attachments: Attachment[] = []) {
    if (!this.binding || !this.value.text || this.value.text.trim() !== text.trim()) return;
    if (this.value.attachments !== attachments && JSON.stringify(this.value.attachments) !== JSON.stringify(attachments)) return;
    this.submission = { sessionId, id };
    this.restoredSubmission = false;
    this.persist();
  }

  pendingId(sessionId: string) {
    return this.submission?.sessionId === sessionId ? this.submission.id : undefined;
  }

  observeReceipts(sessionId: string, ids: ReadonlySet<string>, ready: boolean) {
    if ((!this.waiting && !this.submission) || !this.canUseStorage()) return;
    const waiting = this.waiting;
    if (waiting?.submission?.sessionId === sessionId) {
      const accepted = ids.has(waiting.submission.id);
      if (!ready && !accepted) return;
      this.waiting = undefined;
      if (accepted) this.removeSaved();
      else {
        this.submission = waiting.submission;
        this.restoredSubmission = true;
        this.restore(waiting.text);
      }
    }
    if (this.submission?.sessionId !== sessionId || !ids.has(this.submission.id)) return;
    this.removeSaved();
    this.submission = undefined;
    // Live sends still use Composer's existing exact-text and attachment acknowledgement.
    if (this.restoredSubmission) this.restore("");
    this.restoredSubmission = false;
  }

  private restore(text: string) {
    this.value = { ...this.value, text };
    this.revision++;
  }

  private canUseStorage() {
    try {
      return !!this.binding?.allowed() && localStorage.getItem(ownerKey) === this.binding.marker;
    } catch { return false; }
  }

  private persist() {
    if (!this.value.text) { this.removeSaved(); return; }
    const key = this.binding?.key;
    try {
      if (!key || !this.canUseStorage()) return;
      const raw = JSON.stringify({ text: this.value.text, submission: this.submission });
      localStorage.setItem(key, raw);
      this.saved = raw;
    } catch { /* Preserve the live draft. */ }
  }

  private removeSaved() {
    const key = this.binding?.key;
    try {
      // A late receipt or clear must leave a newer edit from another window intact.
      if (key && this.saved && this.canUseStorage() && localStorage.getItem(key) === this.saved) {
        localStorage.removeItem(key);
      }
    } catch { /* Preserve the existing send or clear action. */ }
    this.saved = null;
  }
}
