import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  getProviders,
  removeProvider,
  setProvider,
  verifyProvider,
  type ProviderField as ProviderFieldT,
  type ProviderInfo,
} from "../api";
import { sanitizeProviderError } from "./errorSanitize";
import { openExternal } from "../tauri";
import { useTranslation } from "react-i18next";
import { PROVIDER_LOGOS, providerRank } from "./logos";
import { AsyncNote, type AsyncState } from "../components/AsyncState";

// The provider gallery ⇄ key form, shared by Onboarding step 1 (§39) and
// Settings ▸ Models (UX-021) so the two can never drift apart visually. The hook
// owns the interaction state machine; ProviderCards/ProviderForm own the shared
// markup. Each surface keeps its own frame (fixed-height modal vs scrolling page)
// and passes a testid prefix so both stay independently addressable in e2e.

// Where a non-developer gets an API key — deep link + one line of instructions.
export const KEY_HELP: Record<string, { url: string; label: string }> = {
  anthropic: { url: "https://console.anthropic.com/settings/keys", label: "console.anthropic.com" },
  openai: { url: "https://platform.openai.com/api-keys", label: "platform.openai.com" },
  gemini: { url: "https://aistudio.google.com/apikey", label: "aistudio.google.com" },
  openrouter: { url: "https://openrouter.ai/keys", label: "openrouter.ai" },
  bedrock: { url: "https://console.aws.amazon.com/bedrock/home#/api-keys", label: "the AWS Bedrock console" },
  fireworks: { url: "https://fireworks.ai/account/api-keys", label: "fireworks.ai" },
  together: { url: "https://api.together.xyz/settings/api-keys", label: "together.xyz" },
  zai: { url: "https://z.ai/manage-apikey/apikey-list", label: "z.ai" },
  kimi: { url: "https://platform.moonshot.ai/console/api-keys", label: "platform.moonshot.ai" },
  deepseek: { url: "https://platform.deepseek.com/api_keys", label: "platform.deepseek.com" },
  mistral: { url: "https://console.mistral.ai/api-keys", label: "console.mistral.ai" },
  qwen: { url: "https://modelstudio.console.alibabacloud.com", label: "alibabacloud.com" },
  minimax: { url: "https://platform.minimax.io", label: "platform.minimax.io" },
  xai: { url: "https://console.x.ai", label: "console.x.ai" },
};

export type Verify = { state: "idle" | "testing" | "ok" | "error"; msg?: string; unverified?: boolean };

/** Brand chip: always a light plate so multicolor marks read on any theme. */
export function ProviderMark({ name, title, size = 32 }: { name: string; title: string; size?: number }) {
  const url = PROVIDER_LOGOS[name];
  return (
    <span
      className="rounded-lg border border-line grid place-items-center shrink-0"
      style={{ width: size, height: size, background: "#f6f7f8" }}
    >
      {url ? (
        <img src={url} alt="" style={{ width: size * 0.6, height: size * 0.6 }} />
      ) : (
        <span className="text-[13px] font-semibold text-muted">{title[0]}</span>
      )}
    </span>
  );
}

/** "2h ago"-style label for a provider's last completion (null when never used). */
export function relTime(
  epoch?: number | null,
  t?: (key: string, opts?: Record<string, unknown>) => string,
): string | null {
  if (!epoch) return null;
  const secs = Math.max(0, Math.floor(Date.now() / 1000 - epoch));
  if (secs < 90) return t ? t("common.relJustNow") : "just now";
  const mins = Math.floor(secs / 60);
  if (mins < 60) return t ? t("common.relMinsAgo", { count: mins }) : `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 48) return t ? t("common.relHoursAgo", { count: hrs }) : `${hrs}h ago`;
  const days = Math.floor(hrs / 24);
  return t ? t("common.relDaysAgo", { count: days }) : `${days}d ago`;
}

export interface ProviderSetupState {
  providers: ProviderInfo[];
  providersState: AsyncState;
  ordered: ProviderInfo[];
  refreshProviders: () => Promise<void>;
  sel: string | null;
  info: ProviderInfo | undefined;
  fields: Record<string, string>;
  setFieldValue: (key: string, value: string) => void;
  dirty: boolean;
  verify: Verify;
  showEndpoint: boolean;
  setShowEndpoint: (v: boolean) => void;
  keylessOk: Set<string>;
  credentialed: boolean;
  savedState: boolean;
  secretFilled: boolean;
  openProvider: (name: string) => void;
  backToGallery: () => void;
  runTestAndSave: () => Promise<boolean>;
  runSaveWithoutVerify?: () => Promise<boolean>;
  removeKey: () => Promise<void>;
  cancelBackTimer: () => void;
  statusFor: (p: ProviderInfo, opts?: { lastUsed?: boolean }) => ReactNode;
  // Blur-save for non-secret fields on an already-configured provider (the Test button is
  // the KEY's save path; extras like anthropic's thinking_budget must not need a re-test —
  // owner-hit 2026-07-23: the budget silently never saved).
  saveField: (key: string) => Promise<boolean>;
  saveDirtyFields: () => Promise<boolean>;
  secretChanged: boolean;
  fieldSaved: string | null; // field key flashing "✓ Saved"
}

const safeProviderErr = (raw?: string): string => {
  const s = (raw || "").trim();
  if (!s) return "";
  return typeof sanitizeProviderError === "function" ? sanitizeProviderError(s) : s;
};

export function useProviderSetup(opts?: { onSaved?: () => void }): ProviderSetupState {
  const { t } = useTranslation();
  const [providers, setProviders] = useState<ProviderInfo[]>([]);
  const [providersState, setProvidersState] = useState<AsyncState>("loading");
  // null = the gallery; a provider name = that provider's key form.
  const [sel, setSel] = useState<string | null>(null);
  const [fields, setFields] = useState<Record<string, string>>({});
  const [dirty, setDirty] = useState(false);
  const [showEndpoint, setShowEndpoint] = useState(false);
  const [verify, setVerify] = useState<Verify>({ state: "idle" });
  // Keyless providers (Ollama) report configured without proving anything runs —
  // a passing Detect this session is what marks them live.
  const [keylessOk, setKeylessOk] = useState<Set<string>>(new Set());
  // Unsaved per-provider input survives switching cards (owner complaint 2026-07-16).
  const [drafts, setDrafts] = useState<Record<string, Record<string, string>>>({});
  const backTimer = useRef<number | null>(null);
  // Which non-secret field just blur-saved (flashes "✓ Saved" in the input).
  const [fieldSaved, setFieldSaved] = useState<string | null>(null);
  const fieldSavedTimer = useRef<number | null>(null);
  // Form-revision guard: every interaction that changes which form/values a deferred
  // verify/save belongs to (open provider, back to gallery, edit a field, blur-save) bumps
  // this counter. An in-flight Test round trips after a bump MUST treat itself as stale:
  // it cannot save the old snapshot, clear the new dirty state, call the completion
  // callback, or auto-return — otherwise late results confirm cancelled input (W1 R3).
  const opSeq = useRef(0);
  const bumpOp = () => {
    opSeq.current += 1;
  };
  // W1-second F1: the async closures capture the RENDER-TIME `sel`; that value cannot prove
  // "the UI is still on this provider" at completion time. Keep a live mirror of the current
  // selection that every in-flight operation reads at each await boundary.
  const selRef = useRef<string | null>(null);
  const updateSel = (v: string | null) => {
    selRef.current = v;
    setSel(v);
  };
  // Alive until this hook's component unmounts. Unmounting invalidates every in-flight
  // operation: it must not start a save, fire the completion callback, mutate state or run an
  // auto-return timer for a form that no longer exists. (A request already sent is what it is;
  // we only stop client-side completion, never claim the server write was reversed.)
  const aliveRef = useRef(true);
  // Live mirror of the current form values, read at each await boundary (a render-time
  // closure cannot tell whether an edit landed while a write was in flight).
  const fieldsRef = useRef<Record<string, string>>(fields);
  fieldsRef.current = fields;
  // Lifecycle guard: bumped ONLY when a form is opened or left (not on a field edit). A field
  // write belongs to the form lifecycle it was started in; another field's edit must NOT
  // invalidate it, but back/reopen must. (W1-fourth H3)
  const formSeqRef = useRef(0);
  // Concurrent Test-and-save submissions coalesce only within the SAME provider AND revision:
  // a changed revision (new secret typed) is a new request, never merged into an obsolete run.
  const testRunsRef = useRef<Map<string, { rev: number; promise: Promise<boolean> }>>(new Map());
  const removingRef = useRef<Set<string>>(new Set());

  // ---- Unified ordered write model (W1-fifth) -------------------------------------------
  // ONE FIFO intent queue per provider. Every user write — a field blur, a full-form Test, a
  // removal — becomes an intent with its own identity (scope + form lifecycle + revision) and
  // its own resolvers. A single pump sends intents strictly in enqueue order, re-validating
  // each one at SEND time. This replaces the old field-level queue + provider chain split that
  // let a queued field save overtake an enqueued removal and let an old drain swallow a new
  // lifecycle request. Facts: `info.values` (server) is the only persisted-value authority; no
  // private "confirmed" cache is kept.
  type Intent = {
    provider: string;
    kind: "field" | "full" | "remove";
    scope: string; // "field:<key>" | "full" | "remove"
    key?: string;
    value?: string;
    snapshot?: Record<string, string>;
    formToken: number;
    revToken: number;
    error?: string;
    cancelled: boolean;
    settled: boolean;
    resolvers: ((ok: boolean) => void)[];
  };
  const intentsRef = useRef<Map<string, Intent[]>>(new Map());
  const sentRef = useRef<Map<string, Intent | null>>(new Map());
  const pumpingRef = useRef<Set<string>>(new Set());

  const settleIntent = (intent: Intent, ok: boolean) => {
    if (intent.settled) return;
    intent.settled = true;
    const rs = intent.resolvers;
    intent.resolvers = [];
    rs.forEach((r) => r(ok));
  };
  // The most recent intent still able to act for a scope: the last QUEUED one, else the one
  // currently SENT. A settled intent is not pending — so an explicit retry after failure (or a
  // value change after a full-form write) is a new intent, never swallowed by history (J1).
  const latestPendingForScope = (provider: string, scope: string): Intent | undefined => {
    const q = intentsRef.current.get(provider) || [];
    const qSame = q.filter((i) => !i.settled && !i.cancelled && i.scope === scope);
    if (qSame.length) return qSame[qSame.length - 1];
    const sent = sentRef.current.get(provider);
    if (sent && !sent.settled && !sent.cancelled && sent.scope === scope) return sent;
    return undefined;
  };
  const hasPendingForScope = (provider: string, scope: string) =>
    !!latestPendingForScope(provider, scope);
  // A full-form intent (queued or sent) may change the SAME field the field path is about to
  // judge. Its snapshot is another writer of that field, so an old server reading must not be
  // trusted while it is outstanding (K1b).
  const hasPendingFull = (provider: string): boolean => {
    const q = intentsRef.current.get(provider) || [];
    if (q.some((i) => !i.settled && !i.cancelled && i.kind === "full")) return true;
    const sent = sentRef.current.get(provider);
    return !!(sent && !sent.settled && sent.kind === "full");
  };

  const sendIntent = async (intent: Intent): Promise<boolean> => {
    const provider = intent.provider;
    // Completion ownership is RE-DERIVED here, never cached across an await. The boundary is
    // per-scope: a removal / full-form keeps its whole-form revision isolation (opSeq), while a
    // single field is judged by ITS OWN current target and lifecycle — editing another field must
    // not revoke a valid field result (M1). Unmount, back/reopen and a newer draft still revoke.
    const owned = () =>
      aliveRef.current &&
      selRef.current === provider &&
      formSeqRef.current === intent.formToken &&
      opSeq.current === intent.revToken;
    const fieldOwned = (key: string, value: string) =>
      aliveRef.current &&
      selRef.current === provider &&
      formSeqRef.current === intent.formToken &&
      (fieldsRef.current[key] || "").trim() === value;
    if (intent.kind === "remove") {
      const res = await removeProvider(provider).catch(() => ({ ok: false, error: t("providerSetup.errRemoveKey") }));
      if (res.ok) {
        // The key really is gone: refresh the persisted fact even when this stale removal has no
        // right to close the current form (a reopened form must not keep a stale reading).
        if (aliveRef.current) await refreshFact();
        // Re-check AFTER the write and refresh; a pre-await boolean would let a stale removal fire
        // callbacks on an unmounted form, close a reopened one, or wipe a newer draft (L1).
        if (!owned()) return true;
        setDrafts((d) => ({ ...d, [provider]: {} }));
        setKeylessOk((s) => {
          const n = new Set(s);
          n.delete(provider);
          return n;
        });
        opts?.onSaved?.();
        updateSel(null);
        setVerify({ state: "idle" });
        return true;
      }
      if (owned()) setVerify({ state: "error", msg: safeProviderErr(res.error) || t("providerSetup.errRemoveKey") });
      return false;
    }
    if (intent.kind === "full") {
      const res = await setProvider(provider, intent.snapshot ?? {}).catch(() => ({ ok: false, error: t("providerSetup.errUnreachable") }));
      if (res.ok) {
        // A successful write updates the persisted fact even if this snapshot became stale
        // (edit/reopen): fact freshness is separate from UI completion (K1).
        if (aliveRef.current) await refreshFact();
      } else {
        intent.error = safeProviderErr(res.error) || t("providerSetup.errSave");
      }
      return res.ok === true;
    }
    // field
    const res = await setProvider(provider, { [intent.key!]: intent.value! }).catch(() => ({
      ok: false,
      error: t("providerSetup.errSave"),
    }));
    if (!res.ok) {
      // A late failure for an earlier value must not put an edited draft into error (H3/K3b); the
      // field's own value + lifecycle decide ownership, not another field's edit (M1).
      if (fieldOwned(intent.key!, intent.value!)) {
        setVerify({ state: "error", msg: safeProviderErr(res.error) || t("providerSetup.errSave") });
      }
      return false;
    }
    // The write happened: refresh the fact even if the UI completion is stale, so a later
    // saveField never judges "already persisted" from an old server reading (K1a).
    if (aliveRef.current) await refreshFact();
    if (!fieldOwned(intent.key!, intent.value!)) return false; // superseded by a newer edit of THIS field
    opts?.onSaved?.();
    setFieldSaved(intent.key!);
    if (fieldSavedTimer.current) window.clearTimeout(fieldSavedTimer.current);
    fieldSavedTimer.current = window.setTimeout(() => setFieldSaved(null), 1400);
    return true;
  };

  const pump = async (provider: string) => {
    if (pumpingRef.current.has(provider)) return;
    pumpingRef.current.add(provider);
    try {
      for (;;) {
        const q = intentsRef.current.get(provider) || [];
        if (!q.length) break;
        const intent = q[0];
        const valid =
          aliveRef.current &&
          !intent.cancelled &&
          (intent.kind === "remove" ||
            (!removingRef.current.has(provider) &&
              intent.formToken === formSeqRef.current &&
              (intent.kind !== "full" || intent.revToken === opSeq.current)));
        q.shift();
        if (!valid) {
          settleIntent(intent, false);
          continue;
        }
        sentRef.current.set(provider, intent);
        const ok = await sendIntent(intent);
        sentRef.current.set(provider, null);
        settleIntent(intent, ok);
      }
    } finally {
      pumpingRef.current.delete(provider);
    }
  };

  const enqueueIntent = (intent: Intent): Promise<boolean> => {
    const q = intentsRef.current.get(intent.provider) || [];
    if (!intentsRef.current.has(intent.provider)) intentsRef.current.set(intent.provider, q);
    q.push(intent);
    void pump(intent.provider);
    return new Promise((res) => intent.resolvers.push(res));
  };
  // A read is a usable snapshot only when it is BOTH successful AND still the newest read of
  // the provider list. A late older response must not overwrite a newer confirmed fact, and a
  // failed read must not keep licensing the "already persisted" shortcut (L2). `factConfirmed`
  // says the current `providers` snapshot is a usable server fact; callers must not report
  // "no save needed" while it is false.
  const refreshTokenRef = useRef(0);
  const factConfirmedRef = useRef(false);
  // The SAME fact the UI shows, kept in a ref so an already-running async loop can read the
  // current server snapshot instead of a stale render closure (N1). Updated only in sync with a
  // successful, still-newest read — never a predicted value and never a private write ledger.
  const providerInfoRef = useRef<Map<string, ProviderInfo>>(new Map());
  const refreshFact = async (): Promise<boolean> => {
    const token = ++refreshTokenRef.current;
    if (aliveRef.current) setProvidersState("loading");
    // A read in flight is NOT yet a usable fact. Until the newest read succeeds, a previous list
    // must not keep licensing "no save needed" (M2); "superseded response" and "newer read still
    // pending" are not the same as "confirmed". Only a successful, still-newest read re-confirms.
    factConfirmedRef.current = false;
    try {
      const list = await getProviders();
      if (token !== refreshTokenRef.current) return true; // superseded: discard, never a fact
      if (!Array.isArray(list)) throw new Error("invalid-provider-list");
      if (aliveRef.current) { setProviders(list); setProvidersState(list.length ? "ready" : "empty"); }
      const facts = new Map<string, ProviderInfo>();
      for (const p of list) facts.set(p.name, p);
      providerInfoRef.current = facts;
      factConfirmedRef.current = true;
      return true;
    } catch {
      if (token === refreshTokenRef.current) {
        factConfirmedRef.current = false;
        if (aliveRef.current) setProvidersState("error");
      }
      return false;
    }
  };
  const refreshProviders = (): Promise<void> => refreshFact().then(() => undefined);
  useEffect(() => {
    aliveRef.current = true;
    refreshProviders();
    return () => {
      aliveRef.current = false;
      opSeq.current += 1; // every in-flight operation is stale once unmounted
      if (backTimer.current) window.clearTimeout(backTimer.current);
      if (fieldSavedTimer.current) window.clearTimeout(fieldSavedTimer.current);
    };
  }, []);

  const info = providers.find((p) => p.name === sel);
  const credentialed = !!info?.configured && !!info?.needs_key;

  const openProvider = (name: string) => {
    const p = providers.find((x) => x.name === name);
    if (sel) setDrafts((d) => ({ ...d, [sel]: fields }));
    const draft = drafts[name];
    const next: Record<string, string> = {};
    for (const f of p?.fields || []) next[f.key] = draft?.[f.key] || p?.values?.[f.key] || f.default || "";
    if (backTimer.current) window.clearTimeout(backTimer.current);
    updateSel(name);
    setFields(next);
    setDirty(!!draft && Object.values(draft).some(Boolean));
    setVerify({ state: "idle" });
    setShowEndpoint(false);
    formSeqRef.current += 1;
    bumpOp();
  };

  const backToGallery = () => {
    // Stash only UNSAVED input (state-restore bug, owner catch 2026-07-19).
    if (sel) setDrafts((d) => ({ ...d, [sel]: dirty ? fields : {} }));
    if (backTimer.current) window.clearTimeout(backTimer.current);
    updateSel(null);
    setVerify({ state: "idle" });
    formSeqRef.current += 1;
    bumpOp();
  };

  // Test = verify AND save AND return (§39: a passing Test auto-saves and takes
  // you back to the gallery, where the card now wears its ✓ — no extra clicks).
  // W1 R3 + W1-second F1: the whole round trip is bound to the form-revision token captured
  // up front, the CURRENT selection (live mirror, not a render-time closure), and the hook's
  // alive state. Starting an operation, editing, navigating, removing the key, or unmounting
  // all invalidate an in-flight round trip so it cannot touch the current form — it never
  // starts a save, clears the new dirty state, fires onSaved, or auto-returns. A second
  // concurrent submit for the same provider coalesces into the same single save.
  const clearSecretFields = (targetInfo?: ProviderInfo) => {
    const secretKeys = new Set((targetInfo?.fields || []).filter((f) => f.secret).map((f) => f.key));
    if (secretKeys.size === 0) return;
    setFields((cur) => {
      const next = { ...cur };
      for (const k of secretKeys) next[k] = "";
      return next;
    });
  };

  const runTestAndSave = async (): Promise<boolean> => {
    if (!sel) return false;
    const provider = sel;
    // No revision bump here: two submits for the same unchanged draft share ONE run (and thus
    // ONE verify + ONE save). An edit/navigation bumps opSeq and makes any earlier run stale.
    const rev = opSeq.current;
    const existing = testRunsRef.current.get(provider);
    if (existing && existing.rev === rev) return existing.promise;
    if (removingRef.current.has(provider)) {
      setVerify({ state: "error", msg: t("providerSetup.errRemoving") });
      return false;
    }
    const formToken = formSeqRef.current;
    const snapshot = fields;
    const currentInfo = info;
    const wasConfigured = !!info?.configured;
    const needsKey = info?.needs_key;
    setVerify({ state: "testing" });
    const run = (async () => {
      const res = await verifyProvider(provider, snapshot).catch(() => ({ ok: false, error: t("providerSetup.errUnreachable") }));
      if (!aliveRef.current || opSeq.current !== rev || selRef.current !== provider) return false;
      if (!res.ok) {
        setVerify({ state: "error", msg: safeProviderErr(res.error) || t("providerSetup.errVerify") });
        return false;
      }
      // Test-and-save: the key's save path is this explicit action. A failed save must NOT
      // read as "verified & saved" — keep the draft, keep the dirty state, surface the error.
      // The full-form write is one intent in the same provider order as field writes/removal;
      // its revision is re-checked at SEND time so a queued old snapshot never starts.
      if (dirty || !wasConfigured) {
        const fullIntent: Intent = {
          provider,
          kind: "full",
          scope: "full",
          snapshot,
          formToken,
          revToken: rev,
          cancelled: false,
          settled: false,
          resolvers: [],
        };
        const saved = await enqueueIntent(fullIntent);
        if (!saved) {
          // Only the OWNER of this revision may report its failure; a cancelled/superseded save
          // must not paint an error onto an edited or reopened draft (K3b).
          const owned =
            aliveRef.current &&
            selRef.current === provider &&
            opSeq.current === rev &&
            formSeqRef.current === formToken;
          if (owned) setVerify({ state: "error", msg: safeProviderErr(fullIntent.error) || t("providerSetup.errSave") });
          return false;
        }
        if (!aliveRef.current || opSeq.current !== rev || selRef.current !== provider) return false;
      }
      if (!needsKey) setKeylessOk((s) => new Set(s).add(provider));
      clearSecretFields(currentInfo);
      setVerify({ state: "ok", unverified: false });
      setDirty(false);
      setDrafts((d) => ({ ...d, [provider]: {} }));
      await refreshFact();
      if (!aliveRef.current || opSeq.current !== rev || selRef.current !== provider) return false;
      opts?.onSaved?.();
      // Let the in-field "✓ Tested & saved" register, then slide home. The timeout closure
      // captures the revision so a late fire can never confirm a DIFFERENT form as saved.
      backTimer.current = window.setTimeout(() => {
        if (!aliveRef.current || opSeq.current !== rev || selRef.current !== provider) return;
        setDrafts((d) => ({ ...d, [provider]: {} }));
        updateSel(null);
        setVerify({ state: "idle" });
      }, 900);
      return true;
    })();
    testRunsRef.current.set(provider, { rev, promise: run });
    try {
      return await run;
    } finally {
      const cur = testRunsRef.current.get(provider);
      if (cur && cur.promise === run) testRunsRef.current.delete(provider);
    }
  };

  // Explicit skip-verification save: persists credentials via the same ordered FIFO queue
  // without issuing a live connectivity probe, then immediately clears plaintext secret state.
  const runSaveWithoutVerify = async (): Promise<boolean> => {
    if (!sel) return false;
    const provider = sel;
    const rev = opSeq.current;
    if (removingRef.current.has(provider)) {
      setVerify({ state: "error", msg: t("providerSetup.errRemoving") });
      return false;
    }
    const formToken = formSeqRef.current;
    const snapshot = fields;
    const currentInfo = info;
    setVerify({ state: "testing" });
    const fullIntent: Intent = {
      provider,
      kind: "full",
      scope: "full",
      snapshot,
      formToken,
      revToken: rev,
      cancelled: false,
      settled: false,
      resolvers: [],
    };
    const saved = await enqueueIntent(fullIntent);
    if (!saved) {
      const owned =
        aliveRef.current &&
        selRef.current === provider &&
        opSeq.current === rev &&
        formSeqRef.current === formToken;
      if (owned) setVerify({ state: "error", msg: safeProviderErr(fullIntent.error) || t("providerSetup.errSave") });
      return false;
    }
    if (!aliveRef.current || opSeq.current !== rev || selRef.current !== provider) return false;
    clearSecretFields(currentInfo);
    setVerify({ state: "ok", unverified: true });
    setDirty(false);
    setDrafts((d) => ({ ...d, [provider]: {} }));
    await refreshFact();
    if (!aliveRef.current || opSeq.current !== rev || selRef.current !== provider) return false;
    opts?.onSaved?.();
    return true;
  };

  // Blur-save for non-secret fields when the provider is already configured: extras like
  // anthropic's thinking_budget must persist without a key re-test (owner-hit 2026-07-23 —
  // typed, left Settings, silently never saved). Secrets keep the explicit Test-to-save
  // contract; unconfigured providers save everything on their first Test.
  //
  // Each call becomes a field intent in the provider's ordered queue. Identical *pending*
  // intents coalesce; a newer value supersedes older not-yet-sent intents for the same field;
  // a failed/settled intent is history, so an explicit retry sends again (J1). "Already
  // persisted" is judged against the CURRENT server fact for that provider — read from
  // `providerInfoRef`, so it is the same snapshot the fresh `factConfirmed` flag describes and
  // never a stale render closure (N1).
  const saveField = async (key: string): Promise<boolean> => {
    const provider = sel;
    const cur = (provider && providerInfoRef.current.get(provider)) || info;
    if (!provider || !cur?.configured) return true;
    if (removingRef.current.has(provider)) return false; // never re-write a provider being removed
    const spec = cur.fields.find((f) => f.key === key);
    if (!spec || spec.secret) return true;
    const value = (fieldsRef.current[key] ?? fields[key] ?? "").trim();
    const scope = "field:" + key;
    const latest = latestPendingForScope(provider, scope);
    // Merge only with an intent that can serve THIS call: same lifecycle, not cancelled, not
    // settled, same target. An old form's same-value request must not swallow a new form's
    // explicit request (K2) — it would be dropped by the pump and the new save lost.
    if (
      latest &&
      !latest.cancelled &&
      !latest.settled &&
      latest.formToken === formSeqRef.current &&
      latest.value === value
    ) {
      return new Promise((res) => latest.resolvers.push(res));
    }
    // "Already persisted" is trustworthy only with a confirmed server fact and no outstanding
    // writer of this field — neither a newer same-field intent nor a full-form snapshot that still
    // includes it. A failed/superseded read leaves the fact unconfirmed (L2), and a fact that
    // became fresh mid-loop must be compared with the value it actually carried (N1).
    if (
      !latest &&
      !hasPendingFull(provider) &&
      factConfirmedRef.current &&
      value === (cur.values?.[key] ?? "").trim()
    )
      return true;
    // Supersede any older not-yet-sent intent for this field (the sent one is ordered, not lost).
    for (const i of intentsRef.current.get(provider) || []) {
      if (!i.settled && i.scope === scope) i.cancelled = true;
    }
    return enqueueIntent({
      provider,
      kind: "field",
      scope,
      key,
      value,
      formToken: formSeqRef.current,
      revToken: opSeq.current,
      cancelled: false,
      settled: false,
      resolvers: [],
    });
  };

  // Save the NON-SECRET edits on a configured provider without re-verifying the stored
  // credentials (W1-second F2). A field is outstanding when its value differs from a CONFIRMED
  // server snapshot, when it has a queued/in-flight field intent, or when a full-form intent may
  // still change it — so an old full snapshot can never be skipped by the upper layer (L3). The
  // same criteria are consumed by saveField, saveDirtyFields and Next; distinct fields stay
  // independent.
  const saveDirtyFields = async (): Promise<boolean> => {
    const provider = sel;
    const cur = (provider && providerInfoRef.current.get(provider)) || info;
    if (!provider || !cur?.configured) return true;
    const formToken = formSeqRef.current;
    // A single field confirming success does NOT mean THIS Next still owns the whole current form.
    // Capture the form revision at entry and re-check it after every await (and before the final
    // advance): an edit made while Next waits (another field, a choice, or a secret) invalidates
    // this round and must be handled by a new explicit Next, keeping the draft (O1). This is the
    // upper form layer only — it must NOT be pushed into per-field completion (M1).
    const rev = opSeq.current;
    const stillCurrent = () => aliveRef.current && formSeqRef.current === formToken && opSeq.current === rev;
    const fullPending = hasPendingFull(provider);
    const keys = (cur.fields || [])
      .filter((f) => !f.secret)
      .map((f) => f.key)
      .filter(
        (k) =>
          fullPending ||
          !factConfirmedRef.current ||
          hasPendingForScope(provider, "field:" + k) ||
          (fieldsRef.current[k] || "").trim() !== (cur.values?.[k] || "").trim(),
      );
    for (const key of keys) {
      if (!(await saveField(key))) return false;
      if (!stillCurrent()) return false;
    }
    return stillCurrent();
  };
  // A genuine secret-field edit vs. the hidden-stored-key state: compare against the CONFIRMED
  // persisted value (`info.values`), never against a restored unsaved draft. A non-empty secret
  // field is a real edit (the server never returns stored secret bytes); an empty one on a
  // configured provider is the normal hidden key, not an edit (W1-third G3).
  const secretChanged = (info?.fields || []).some(
    (f) => f.secret && (fields[f.key] || "").trim() !== (info?.values?.[f.key] || "").trim(),
  );

  // Settings-only: forget the stored key; the card reverts to "Not set up". Removal is an
  // intent in the same provider order: it cancels every NOT-YET-SENT save for this provider and
  // is enqueued after the currently-sent write, so the removal is the LAST write (G1) and a
  // queued field save can never run after it (J2a). A FAILED remove keeps the form draft and
  // surfaces a controlled error instead of clearing the draft, returning or firing onSaved.
  const removeKey = async () => {
    if (!sel) return;
    const provider = sel;
    opSeq.current += 1; // this removal owns the revision — stale verifies/edits can't run after it
    removingRef.current.add(provider); // block/refuse new saves for this provider while removing
    for (const i of intentsRef.current.get(provider) || []) {
      if (!i.settled && i.kind !== "remove") i.cancelled = true;
    }
    await enqueueIntent({
      provider,
      kind: "remove",
      scope: "remove",
      formToken: formSeqRef.current,
      revToken: opSeq.current,
      cancelled: false,
      settled: false,
      resolvers: [],
    });
    removingRef.current.delete(provider);
  };

  const statusFor = (p: ProviderInfo, o?: { lastUsed?: boolean }) => {
    if (p.configured && p.needs_key) {
      const used = o?.lastUsed ? relTime(p.last_used_at, t) : null;
      return (
        <span className="block text-caption text-ok font-medium truncate">
          {t("providerSetup.connected")}{used ? <span className="text-muted font-normal">{t("providerSetup.usedAt", { time: used })}</span> : ""}
        </span>
      );
    }
    if (!p.needs_key)
      return (
        <span className="block text-caption text-faint truncate">
          {keylessOk.has(p.name) ? <span className="text-ok font-medium">{t("providerSetup.running")}</span> : t("providerSetup.noKeyNeeded")}
        </span>
      );
    return <span className="block text-caption text-faint truncate">{t("providerSetup.notSetUp")}</span>;
  };

  return {
    providers,
    providersState,
    ordered: [...providers].sort((a, b) => providerRank(a.name) - providerRank(b.name)),
    refreshProviders,
    sel,
    info,
    fields,
    setFieldValue: (key, value) => {
      setFields((cur) => ({ ...cur, [key]: value }));
      setDirty(true);
      setVerify({ state: "idle" });
      bumpOp();
    },
    dirty,
    verify,
    showEndpoint,
    setShowEndpoint,
    keylessOk,
    credentialed,
    // The in-field saved state (§39): green border + pill INSIDE the key box — shown
    // for stored credentials and fresh test-passes alike; typing clears it.
    savedState: (credentialed && !dirty) || verify.state === "ok",
    // Only REQUIRED secrets gate the Test button — cloud providers (Bedrock, Vertex)
    // have optional key fields whose credentials may live in ~/.aws or ADC instead.
    secretFilled: (info?.fields || []).every(
      (f) => !f.secret || !f.required || (fields[f.key] || "").trim(),
    ),
    openProvider,
    backToGallery,
    runTestAndSave,
    runSaveWithoutVerify,
    removeKey,
    saveField,
    saveDirtyFields,
    secretChanged,
    fieldSaved,
    cancelBackTimer: () => {
      if (backTimer.current) window.clearTimeout(backTimer.current);
    },
    statusFor,
  };
}

function ProviderReadStatus({ ps, tp }: { ps: ProviderSetupState; tp: string }) {
  if (ps.providersState === "ready") return null;
  return <AsyncNote kind={ps.providersState} onRetry={ps.providersState === "error" ? ps.refreshProviders : undefined} testId={`${tp}-providers-${ps.providersState}`} />;
}

/** The gallery: one card per provider, each wearing its own state. */
export function ProviderCards({
  ps,
  tp,
  gridClass = "grid grid-cols-2 gap-2.5",
  lastUsed = false,
}: {
  ps: ProviderSetupState;
  tp: string; // testid prefix ("ob" onboarding, "set" settings)
  gridClass?: string;
  lastUsed?: boolean;
}) {
  const card =
    "flex items-center gap-2.5 rounded-xl border border-line bg-panel px-3 py-2.5 text-left hover:border-lineStrong transition-colors";
  return (
    <>
    <ProviderReadStatus ps={ps} tp={tp} />
    <div className={gridClass}>
      {ps.ordered.map((p) => (
        <button
          key={p.name}
          className={card}
          data-testid={`${tp}-provider-${p.name}`}
          onClick={() => ps.openProvider(p.name)}
        >
          <ProviderMark name={p.name} title={p.title} />
          <span className="min-w-0 flex-1">
            <span className="block text-[13px] font-semibold leading-tight truncate">{p.title}</span>
            {ps.statusFor(p, { lastUsed })}
          </span>
          <span className="text-faint text-[14px]">›</span>
        </button>
      ))}
    </div>
    </>
  );
}

/** One provider's key form: crumb, brand head, fields (endpoint behind a quiet
 * disclosure), in-field saved pill, Test/Detect, key help, fixed error line.
 * `footer` renders after the error line (Settings adds "Remove key…" there). */
export function ProviderForm({
  ps,
  tp,
  footer,
}: {
  ps: ProviderSetupState;
  tp: string;
  footer?: ReactNode;
}) {
  const { t } = useTranslation();
  const { info, sel } = ps;
  const [replacingKeys, setReplacingKeys] = useState<Record<string, boolean>>({});
  const [maskedInput, setMaskedInput] = useState<Record<string, boolean>>({});
  useEffect(() => {
    setReplacingKeys({});
    setMaskedInput({});
  }, [sel]);
  useEffect(() => {
    if (ps.savedState && !ps.dirty) {
      setReplacingKeys({});
    }
  }, [ps.savedState, ps.dirty]);
  const label = "block text-caption text-muted mt-3 mb-1";
  const input =
    "w-full px-3 py-2 rounded-tok border bg-panel text-body text-ink outline-none focus:border-accent transition-colors duration-fast ease-tok";
  const fieldsAll = info?.fields || [];
  const keyed = fieldsAll.some((x) => x.secret);
  // Cloud providers declare a segmented auth-method choice; the selected method's
  // credential fields render inside a panel with its own Test & save footer.
  const choice = fieldsAll.find((f) => f.choices && f.choices.length);
  const method = choice ? ps.fields[choice.key] || choice.default || "" : "";
  const selected = choice?.choices?.find((c) => c.value === method);
  const methodFields = choice
    ? fieldsAll.filter(
        (f) =>
          f.show_when &&
          Object.entries(f.show_when).every(([k, v]) => (ps.fields[k] || "") === v),
      )
    : [];
  // Without a choice control, Test lives next to the required secret (the API key), or
  // the first field for keyless providers (Ollama's Detect).
  const requiredSecret = fieldsAll.find((x) => x.secret && x.required);
  const testKey = requiredSecret ? requiredSecret.key : fieldsAll[0]?.key;
  if (!sel) return null;

  const isSavedMaskedSecret = (f: ProviderFieldT): boolean =>
    f.secret &&
    ps.credentialed &&
    !replacingKeys[f.key] &&
    !(ps.fields[f.key] || "").trim();

  const handleClearSecret = () => {
    if (window.confirm(t("models.removeKeyConfirm", { title: info?.title ?? "" }))) {
      void ps.removeKey();
    }
  };

  const fieldRow = (f: ProviderFieldT, testable: boolean) => {
    const lockedMasked = isSavedMaskedSecret(f);
    const hideWhileTyping = Boolean(maskedInput[f.key]);
    const showSkipVerify =
      testable &&
      f.secret &&
      Boolean(ps.runSaveWithoutVerify) &&
      (!ps.credentialed || Boolean(replacingKeys[f.key]) || Boolean((ps.fields[f.key] || "").trim()));

    if (lockedMasked) {
      const unverified = ps.verify.state === "ok" && ps.verify.unverified === true;
      return (
        <div key={f.key}>
          <label className={label}>{f.label}</label>
          <div className="flex flex-wrap items-center gap-2">
            <div
              className="aik-masked-credential flex-1 min-w-0 flex items-center justify-between gap-2 px-3 py-2 rounded-tok border border-okLine bg-paper/70"
              data-testid={`${tp}-masked-${f.key}`}
            >
              <span className="font-mono text-body tracking-widest text-muted select-none" aria-label={t("providerSetup.storedMaskedHint")}>
                ••••••••••••
              </span>
              {ps.savedState && (
                <span
                  className={
                    "text-micro font-medium rounded-pill px-2 py-0.5 shrink-0 " +
                    (unverified
                      ? "bg-panel text-muted border border-line"
                      : "bg-okSoft text-ok border border-okLine")
                  }
                  data-testid={`${tp}-saved-pill`}
                >
                  {unverified ? t("providerSetup.savedUnverified") : t("providerSetup.verifiedBadge")}
                </span>
              )}
            </div>
            <button
              type="button"
              className="aik-btn px-3 py-2 rounded-tok border border-line bg-panel text-caption font-medium text-ink hover:border-lineStrong shrink-0"
              data-testid={`${tp}-replace-${f.key}`}
              onClick={() => {
                setReplacingKeys((cur) => ({ ...cur, [f.key]: true }));
                setMaskedInput((cur) => ({ ...cur, [f.key]: false }));
              }}
            >
              {t("providerSetup.replaceKey")}
            </button>
            <button
              type="button"
              className="aik-btn px-3 py-2 rounded-tok border border-danger/30 bg-panel text-caption font-medium text-danger hover:border-danger shrink-0"
              data-testid={`${tp}-clear-${f.key}`}
              onClick={handleClearSecret}
            >
              {t("providerSetup.clearKey")}
            </button>
          </div>
          <p className="text-caption text-faint mt-1">{t("providerSetup.storedMaskedHint")}</p>
        </div>
      );
    }

    return (
      <div key={f.key}>
        <label className={label}>{f.label}</label>
        <div className="flex gap-2">
          <div className="relative flex-1 min-w-0">
            <input
              className={
                input +
                (ps.savedState && testable
                  ? " border-ok pr-32"
                  : f.secret
                    ? " border-line pr-14"
                    : " border-line")
              }
              type={f.secret ? (hideWhileTyping ? "password" : "text") : "text"}
              autoComplete="off"
              spellCheck={false}
              placeholder={f.secret && ps.credentialed && !ps.dirty ? "••••••••••••" : f.placeholder}
              value={ps.fields[f.key] || ""}
              data-testid={`${tp}-field-${f.key}`}
              onChange={(e) => ps.setFieldValue(f.key, e.target.value)}
              onBlur={f.secret ? undefined : () => void ps.saveField(f.key)}
            />
            {f.secret && !(ps.savedState && testable) && (
              <button
                type="button"
                className="absolute right-2 top-1/2 -translate-y-1/2 text-micro text-muted hover:text-ink px-1.5 py-0.5 rounded"
                data-testid={`${tp}-toggle-visibility-${f.key}`}
                onClick={() =>
                  setMaskedInput((cur) => ({ ...cur, [f.key]: !cur[f.key] }))
                }
              >
                {hideWhileTyping ? t("providerSetup.showKey") : t("providerSetup.hideKey")}
              </button>
            )}
            {ps.fieldSaved === f.key && (
              <span
                className="absolute right-2 top-1/2 -translate-y-1/2 text-micro font-medium text-ok bg-okSoft rounded-pill px-2 py-0.5 pointer-events-none"
                data-testid={`${tp}-field-saved-${f.key}`}
              >
                {t("providerSetup.saved")}
              </span>
            )}
            {/* §39: state lives IN the field — no status lines below. */}
            {ps.savedState && testable && (
              <span
                className="absolute right-2 top-1/2 -translate-y-1/2 text-micro font-medium text-ok bg-okSoft rounded-pill px-2 py-0.5 pointer-events-none"
                data-testid={`${tp}-saved-pill`}
              >
                {info?.needs_key
                  ? ps.verify.unverified
                    ? t("providerSetup.savedUnverified")
                    : t("providerSetup.testedSaved")
                  : t("providerSetup.detected")}
              </span>
            )}
          </div>
          {testable && (
            <button
              type="button"
              className="px-4 rounded-tok border border-accent bg-accent text-caption font-medium text-white hover:opacity-90 shrink-0 disabled:opacity-40 transition-opacity duration-fast ease-tok"
              onClick={() => ps.runTestAndSave()}
              disabled={ps.verify.state === "testing" || (!ps.secretFilled && !ps.credentialed)}
              data-testid={`${tp}-test`}
            >
              {ps.verify.state === "testing" ? "…" : info?.needs_key ? t("providerSetup.test") : t("providerSetup.detect")}
            </button>
          )}
        </div>
        {(showSkipVerify || replacingKeys[f.key]) && (
          <div className="flex flex-wrap items-center gap-3 mt-2">
            {showSkipVerify && (
              <button
                type="button"
                className="text-caption text-muted hover:text-ink underline decoration-line underline-offset-2 disabled:opacity-40"
                disabled={ps.verify.state === "testing" || !ps.secretFilled}
                data-testid={`${tp}-save-unverified`}
                onClick={() => void ps.runSaveWithoutVerify?.()}
              >
                {t("providerSetup.saveWithoutVerify")}
              </button>
            )}
            {replacingKeys[f.key] && (
              <button
                type="button"
                className="text-caption text-muted hover:text-ink"
                data-testid={`${tp}-cancel-replace-${f.key}`}
                onClick={() => {
                  ps.setFieldValue(f.key, "");
                  setReplacingKeys((cur) => ({ ...cur, [f.key]: false }));
                }}
              >
                {t("providerSetup.cancelReplace")}
              </button>
            )}
          </div>
        )}
        {f.help && <p className="text-caption text-faint mt-1">{f.help}</p>}
      </div>
    );
  };

  return (
    <div>
      <ProviderReadStatus ps={ps} tp={tp} />
      <button className="text-caption text-muted hover:text-ink" onClick={ps.backToGallery} data-testid={`${tp}-back`}>
        {t("providerSetup.allProviders")}
      </button>
      <div className="flex items-center gap-3 mt-3 mb-1">
        <ProviderMark name={info?.name || ""} title={info?.title || ""} size={36} />
        <span className="min-w-0">
          <span className="block text-body font-semibold leading-tight">{info?.title}</span>
          {info ? ps.statusFor(info) : null}
        </span>
      </div>
      {info?.blurb && <p className="text-caption text-faint mt-1">{info.blurb}</p>}

      {fieldsAll
        .filter(
          (f) =>
            !f.show_when &&
            !(f.choices && f.choices.length) &&
            !(f.key === "base_url" && keyed),
        )
        .map((f) => fieldRow(f, !choice && f.key === testKey))}

      {/* Auth-method segmented control + the selected method's panel (owner call
          2026-07-26): one joined track, then a soft inset card holding only that
          method's description, fields, and its own Test & save footer. */}
      {choice && (
        <div>
          <label className={label}>{choice.label}</label>
          <div
            className="inline-flex gap-0.5 rounded-[10px] border border-line bg-line/40 p-[3px]"
            role="radiogroup"
            aria-label={choice.label}
          >
            {(choice.choices || []).map((c) => {
              const active = method === c.value;
              return (
                <button
                  key={c.value}
                  role="radio"
                  aria-checked={active}
                  className={
                    "flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-caption whitespace-nowrap transition-colors " +
                    (active
                      ? "bg-panel text-ink font-medium shadow-sm ring-1 ring-line"
                      : "text-muted hover:text-ink")
                  }
                  data-testid={`${tp}-choice-${choice.key}-${c.value}`}
                  onClick={() => ps.setFieldValue(choice.key, c.value)}
                >
                  {c.label}
                  {c.tag && (
                    <span className="text-micro font-semibold uppercase tracking-wide text-accent bg-accentSoft rounded-pill px-1.5 py-px">
                      {c.tag}
                    </span>
                  )}
                </button>
              );
            })}
          </div>

          <div className="mt-2.5 rounded-tokcard border border-line bg-paper/60 px-4 pb-3.5 pt-3">
            {selected?.desc && <p className="text-caption text-muted">{selected.desc}</p>}
            {selected?.command && (
              <button
                className="mt-2.5 inline-flex items-center gap-2 rounded-tok border border-line bg-panel px-2.5 py-1.5 text-caption font-mono text-ink hover:border-lineStrong"
                onClick={() => void navigator.clipboard?.writeText(selected.command || "")}
                title={t("providerSetup.copyCommand")}
                data-testid={`${tp}-cmd-copy`}
              >
                {selected.command}
                <span className="font-sans text-micro text-faint">⧉</span>
              </button>
            )}
            {methodFields.map((f) => fieldRow(f, false))}
            <div className="mt-3.5 flex flex-wrap items-center justify-between gap-3 border-t border-line pt-3">
              {ps.savedState ? (
                <span className="text-caption font-medium text-ok" data-testid={`${tp}-saved-pill`}>
                  {ps.verify.unverified ? t("providerSetup.savedUnverified") : t("providerSetup.testedSaved")}
                </span>
              ) : (
                <span className="text-caption text-faint">
                  {t("providerSetup.testHint")}
                </span>
              )}
              <div className="flex items-center gap-2">
                {ps.runSaveWithoutVerify && (
                  <button
                    type="button"
                    className="shrink-0 rounded-tok border border-line bg-panel px-3 py-1.5 text-caption font-medium text-muted hover:text-ink hover:border-lineStrong disabled:opacity-40"
                    onClick={() => void ps.runSaveWithoutVerify?.()}
                    disabled={ps.verify.state === "testing"}
                    data-testid={`${tp}-save-unverified`}
                  >
                    {t("providerSetup.saveWithoutVerify")}
                  </button>
                )}
                <button
                  type="button"
                  className="shrink-0 rounded-tok border border-accent bg-accent px-4 py-1.5 text-caption font-medium text-white hover:opacity-90 disabled:opacity-40"
                  onClick={() => ps.runTestAndSave()}
                  disabled={ps.verify.state === "testing"}
                  data-testid={`${tp}-test`}
                >
                  {ps.verify.state === "testing" ? "…" : <>{t("providerSetup.testSave")}</>}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {info?.needs_key && KEY_HELP[sel] && (
        <p className="text-caption text-faint mt-2">
          {t("providerSetup.noKeyYet")}{" "}
          <button
            type="button"
            className="text-muted underline decoration-line underline-offset-2 hover:text-ink"
            onClick={() => openExternal(KEY_HELP[sel].url)}
          >
            {t("providerSetup.createKeyAt", { label: KEY_HELP[sel].label })}
          </button>{" "}
          {t("providerSetup.takesMinute")}
        </p>
      )}
      {info && !info.needs_key && (
        <p className="text-caption text-faint mt-2">
          {t("providerSetup.ollamaNoKey")}{" "}
          <button
            type="button"
            className="text-muted underline decoration-line underline-offset-2 hover:text-ink"
            onClick={() => openExternal("https://ollama.com/download")}
          >
            {t("providerSetup.installOllama")}
          </button>
        </p>
      )}

      {/* Custom endpoint (keyed providers only): a quiet disclosure BELOW the key help,
          with enough separation to read as its own advanced row — no explainer copy
          (owner calls 2026-07-18 + 2026-07-19). */}
      {(() => {
        const keyed = (info?.fields || []).some((x) => x.secret);
        const ep = keyed ? (info?.fields || []).find((f) => f.key === "base_url") : undefined;
        if (!ep) return null;
        if (!ps.showEndpoint)
          return (
            <button
              type="button"
              className="block self-start text-caption text-muted hover:text-ink mt-4"
              onClick={() => ps.setShowEndpoint(true)}
              data-testid={`${tp}-endpoint-link`}
            >
              {t("providerSetup.customEndpoint")}
            </button>
          );
        return (
          <div className="mt-4">
            <label className={label}>{ep.label}</label>
            <div className="relative">
              <input
                className={input + " border-line"}
                type="text"
                placeholder={ep.placeholder}
                value={ps.fields[ep.key] || ""}
                data-testid={`${tp}-field-${ep.key}`}
                onChange={(e) => ps.setFieldValue(ep.key, e.target.value)}
                onBlur={() => void ps.saveField(ep.key)}
              />
              {ps.fieldSaved === ep.key && (
                <span
                  className="absolute right-2 top-1/2 -translate-y-1/2 text-micro font-medium text-ok bg-okSoft rounded-pill px-2 py-0.5 pointer-events-none"
                  data-testid={`${tp}-field-saved-${ep.key}`}
                >
                  {t("providerSetup.saved")}
                </span>
              )}
            </div>
            {ep.help && <p className="text-caption text-faint mt-1">{ep.help}</p>}
          </div>
        );
      })()}

      {/* Error line: fixed height so failures never reflow the form. */}
      <div className="mt-3 min-h-[19px] text-caption">
        {ps.verify.state === "error" && <span className="text-warnInk" role="alert">{ps.verify.msg}</span>}
      </div>
      {footer}
    </div>
  );
}
