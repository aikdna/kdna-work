import {SessionGrants} from "./SessionGrants";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import type { Attachment, SessionUsage, UserSubmission } from "../types";
import { isPdfFile, readFileResult, type AttachmentReadFailure } from "../attach";
import {
  getRecentWorkspaces,
  getSettings,
  inspectPdf,
  sessionSkills,
  type RecentWorkspace,
  type SessionSkillRow,
} from "../api";
import { formatTokens, totalTokens } from "../usage";
import { usableSpaces } from "../recentSpaces";
import { Dropdown, type Option } from "./Dropdown";
import { Icon } from "./Icon";
import { Toggle } from "./Toggle";
import {
  cancelDictation,
  readDictationResult,
  acknowledgeDictationResult,
  chooseFolder,
  getDictationLevel,
  getDictationStatus,
  isTauri,
  startDictation,
  stopDictation,
  type DictationStatus,
} from "../tauri";

import { applyVoiceResult, conversationVoiceOwner } from "../dictationDraft";

// Plan + Custom hidden for this release (owner ask 2026-07-22): Plan's approval flow isn't
// polished enough to ship, and Custom (config.toml auto-allow rules) is a power-user mode
// with no in-app explanation. The server still honors both — a session already in one of
// those modes keeps working; the picker just doesn't offer them.
type PermissionOption = { value: string; labelKey: string; descKey: string };
const PERMISSION_OPTIONS: PermissionOption[] = [
  { value: "discuss", labelKey: "composer.modeDiscuss", descKey: "composer.modeDiscussDesc" },
  { value: "interactive", labelKey: "composer.modeAsk", descKey: "composer.modeAskDesc" },
  { value: "auto", labelKey: "composer.modeAuto", descKey: "composer.modeAutoDesc" },
];

// Step 14 (D26, 2026-09-17): how the composer degrades when the column gets narrow.
// The owner's report came with a screenshot of the row exploded: dragging the side panel wide
// leaves the conversation column ~410px, and the box's own row ("+ / 空间：默认空间 / 权限：每步先问我
// / model / send") has nowhere to go. Two things were happening at once: the two settings were
// `shrink-0` so they could not give up any width, and the permission control's label was a bare
// text node inside a flex button, so it wrapped ONE CJK CHARACTER PER LINE and ran over the model
// picker.
//
// The fix is a three-step degradation measured off the CARD's own width (the rail is the user's to
// drag, so the window width says nothing about how much room the box has):
//   full  (>= 640px) - "空间：默认空间 ⌄" / "权限：每步先问我 ⌄"  (the shipped form)
//   label (>= 520px) - "默认空间 ⌄"      / "每步先问我 ⌄"        (drop the field prefixes)
//   icon  (<  520px) - glyph + caret; the name moves to aria-label/title, so nothing is lost
// At EVERY step the labels are single-line: each carries `truncate` (nowrap + ellipsis) and the
// controls may shrink (`min-width: 0`), which is what makes "one character per line" impossible
// rather than merely unlikely. The send button never shrinks.
type ComposerWidth = "full" | "label" | "icon";
const COMPOSER_WIDTH_FULL = 640;
const COMPOSER_WIDTH_LABEL = 520;

function bucketFor(width: number): ComposerWidth {
  if (width >= COMPOSER_WIDTH_FULL) return "full";
  if (width >= COMPOSER_WIDTH_LABEL) return "label";
  return "icon";
}

// No hardcoded model fallback: until the server supplies the list (a few seconds after a
// cold app boot), the picker renders a disabled "Loading models…" chip. A baked-in list
// goes stale and silently offers ids the backend never confirmed (caught 2026-07-21).

// Drop the provider prefix for display (anthropic:claude-opus-4-8 → claude-opus-4-8); full id on hover.
const shortModel = (m: string) => (m.includes(":") ? m.split(":").slice(1).join(":") : m);

const MAX_ATTACHMENTS = 8;
// At most eight payload comparisons; avoid lossy name/length keys or large string copies.
const sameAttachment = (a: Attachment, b: Attachment) =>
  a.kind === b.kind && a.name === b.name && a.mime === b.mime &&
  (a.kind === "text" ? a.text === b.text : a.data_url === b.data_url);
type AttachIssue = {
  id: number;
  name: string;
  reason: AttachmentReadFailure | "count_limit" | "pdf_size" | "pdf_pages" | "pdf_failed" | "pdf_unchecked";
  values?: Record<string, string | number>;
  file?: File;
  attachment?: Attachment;
};

export type ComposerDraft = {text:string;attachments:Attachment[];voiceReceipts?:number[];pendingSubmissionId?:string;
  judgment?: import("./TaskJudgmentPicker").TaskJudgmentDraft};

interface Props {
  minimal?:boolean;
  settingsTarget?:HTMLElement|null;
  settingsActive?:boolean;
  retainedDraft?: {current:ComposerDraft};
  /** Stable member identity while the initial real conversation binding arrives. */
  draftIdentity?: string;
  prominentVoice?: boolean;
  dictationOwner?: string;
  onDictationStart?: () => void;
  onReturnToDictation?: (owner:string) => void;
  canReturnToDictation?: (owner:string) => boolean;
  mode: string;
  /** The displayed identity cannot change session configuration while binding or read-only. */
  configurationDisabled?: boolean;
  modeReady?: boolean;
  // Presentation only: entry gates are not permission negotiation. Sending still requires modeReady.
  modeStatusVisible?: boolean;
  modePending?: boolean;
  modeError?: string | null;
  onModeReconnect?: () => void;
  model: string;
  models?: string[];
  modelLabels?: Record<string, string>; // curated display names (raw id when absent)
  // The session can change models between turns; an active turn keeps its model.
  running: boolean;
  stopping?: boolean;
  connected: boolean;
  // False when the default model's provider has no key — the composer shows a "connect a model"
  // banner and routes sends to setup (preserving the draft) instead of dropping them.
  modelReady?: boolean;
  onConnectModel?: () => void;
  onConfigureVoiceInput?: () => void;
  onSend: (text: string, attachments?: Attachment[], skill?: string) => void|boolean|Promise<boolean>;
  // WF-33: while the turn is parked on a pending prompt (or anything else answered by a person),
  // the running-state button is *stop*. A person who types a message and hits send/Enter meant to
  // send it: that must be one explicit action, never a silent no-op and never a silent stop.
  pendingPrompt?: number;
  onSendWhilePending?: (text: string, attachments?: Attachment[], skill?: string) => void|boolean|Promise<boolean>;
  acceptedSubmission?:UserSubmission;
  /** Keep draft text visible in the textarea until acceptedSubmission arrives (used by modal-like forms without a transcript). */
  retainTextUntilAccepted?: boolean;
  // Feeds the "/" force-run popup (SKILLS-SPEC §4.1 #3): the popup lists this session's
  // effective skill menu. Absent (e.g. tests without sessions) → the popup never opens.
  sessionId?: string;
  onInterrupt: () => void;
  onModeChange: (mode: string) => void;
  onModelChange: (model: string) => void;
  // When set (Code/Cowork), the Mode menu is shown. The folder/roots + branch controls left the
  // composer for the Session settings drawer (§22) — folder access is standing session config.
  workspace?: string;
  // Unattended / send-approvals-to-Inbox — folded into the Mode menu (§22): "who approves, and
  // when" is one mental model. Absent handler = no toggle (e.g. Chat).
  unattended?: boolean;
  onUnattendedChange?: (on: boolean) => void;
  approvalSlot?: ReactNode;
  judgmentSlot?: ReactNode;
  ephemeral?: boolean;
  onToggleEphemeral?: () => void;
  soulMuted?: boolean;
  onToggleSoulMuted?: () => void;
  // App binds each request to a conversation and consumes it after application;
  // a remounted composer must not replay a previous quote over a retained draft.
  prefill?: { sessionId?: string; text: string; attachments?: Attachment[]; nonce: number };
  onPrefillConsumed?: (nonce: number) => void;
  // 立项入口（"＋"里的"把这次对话立成项目"）：由 App 挂弹窗。缺省 ⇒ 菜单里不出现该项。
  onPromoteToProject?: () => void;
  // Changes when the active conversation changes; clears any unsent draft.
  resetKey?: string;
  // Surface-specific hint shown in the empty textarea.
  placeholder?: string;
  // Per-session token usage (OPE-42) — absent/empty hides the usage chip entirely
  // (older servers, backends that don't report usage, fresh sessions).
  usage?: SessionUsage;
  // Context-window size (tokens) of the ACTIVE model, from the curated matrix;
  // undefined hides the fill meter (unverified/custom models) but keeps the counts.
  contextWindow?: number;
  // Settings toggle (default off): true shows the fill bar instead of the session total.
  contextBar?: boolean;
  // ── First screen (owner UI direction 2026-09-16: D2–D4) ──────────────────────────────
  // App supplies these only while the conversation is EMPTY (the first screen), which is the
  // screen the owner settled: the box, and the light strip of 空间/权限 under it (step 8/D18).
  // They are presentation for state App already owns — the 权限 picker is the same permission
  // mode as the in-box chip, never a second source of truth. The 任务 | KDNA segment control is
  // NOT here: step 8 moved it up into `SessionIntro`, above the starter chips.
  firstScreen?: {
    // 空间 as the user should read it: the default space, or the chosen folder's name.
    spaceLabel: string;
    // Validate + adopt a folder through the EXISTING setWorkspace path; resolves to a
    // user-facing error string, or null on success.
    onPickSpace: (path: string) => Promise<string | null>;
  };
  // The space picker AFTER the first screen (owner decision 2026-09-16, D6 rev): 空间 is a
  // status line under the box for the whole session now that the right rail no longer carries
  // a permanent Space section. Same control, same state, same adoption path as the first
  // screen's — never a second source of truth. `repo` marks a space the server confirmed as a
  // git repository (the code form's binding, D11).
  space?: {
    label: string;
    repo?: boolean;
    onPick?: (path: string) => Promise<string | null>;
  };
}

export function Composer(props: Props) {
  const { t } = useTranslation();
  const [text, setText] = useState(props.retainedDraft?.current.text || "");
  const textRef=useRef(text);textRef.current=text;
  const [sending,setSending]=useState(false),[sendError,setSendError]=useState(false);
  const submissionTicket=useRef(0),submitting=useRef(false);
  const inFlightDraftRef = useRef<{
    ticket: number;
    text: string;
    attachments: Attachment[];
    skill: SessionSkillRow | null;
  } | null>(null);
  useEffect(()=>()=>{submissionTicket.current++;submitting.current=false;inFlightDraftRef.current=null;},[]);
  const [voiceHint,setVoiceHint]=useState(false);
  const [attachments, setAttachments] = useState<Attachment[]>(props.retainedDraft?.current.attachments || []);
  // Step 14 (D26): the row's degradation step, measured off the card itself. It starts at "full"
  // so the very first paint (and every non-DOM test environment) renders the shipped form.
  const cardRef = useRef<HTMLDivElement | null>(null);
  const [composerWidth, setComposerWidth] = useState<ComposerWidth>("full");
  useEffect(() => {
    const el = cardRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const measure = () => setComposerWidth(bucketFor(el.getBoundingClientRect().width));
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  // "/" force-run (SKILLS-SPEC §4.1 #3). The popup derives from the draft: it is open while
  // the text is a bare "/query" (no whitespace yet) and no skill is picked. Selecting a row
  // inserts "/name " INLINE in the box (Claude-Code style — the slash text IS the state);
  // the user keeps typing after it, and on send the prefix is stripped while the skill name
  // rides the user_message as its own field. Editing the prefix away un-picks the skill.
  const [pendingSkill, setPendingSkill] = useState<SessionSkillRow | null>(null);
  const [slashSkills, setSlashSkills] = useState<SessionSkillRow[] | null>(null);
  const [slashIndex, setSlashIndex] = useState(0);
  const prefixIntact =
    pendingSkill !== null &&
    (text === `/${pendingSkill.name}` || text.startsWith(`/${pendingSkill.name} `));
  useEffect(() => {
    if (pendingSkill && !prefixIntact) setPendingSkill(null);
  }, [pendingSkill, prefixIntact]);
  const slashQuery =
    !prefixIntact && props.sessionId && text.startsWith("/") && !/\s/.test(text.slice(1))
      ? text.slice(1).toLowerCase()
      : null;
  const slashMatches = (slashSkills ?? []).filter((s) =>
    s.name.toLowerCase().includes(slashQuery ?? ""),
  );
  useEffect(() => {
    // Fetch on each popup open (fresh menu); drop when closed.
    if (slashQuery === null) {
      setSlashSkills(null);
      setSlashIndex(0);
      return;
    }
    if (slashSkills === null && props.sessionId) {
      sessionSkills(props.sessionId, props.workspace)
        .then((all) => setSlashSkills(all.filter((s) => s.enabled)))
        .catch(() => setSlashSkills([]));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [slashQuery === null]);
  const pickSkill = (s: SessionSkillRow) => {
    setPendingSkill(s);
    setText(`/${s.name} `);
    textareaRef.current?.focus();
  };
  const [dragging, setDragging] = useState(false);
  const [attachMenuOpen, setAttachMenuOpen] = useState(false);
  const [usageOpen, setUsageOpen] = useState(false);
  const attachTrigger=useRef<HTMLButtonElement>(null),usageTrigger=useRef<HTMLButtonElement>(null);
  const attachRoom=useComposerMenuRoom(attachMenuOpen,attachTrigger,180);
  const closeAttachments=()=>{setAttachMenuOpen(false);attachTrigger.current?.focus();};
  const closeUsage=()=>{setUsageOpen(false);usageTrigger.current?.focus();};
  useComposerMenuEscape(usageOpen,usageTrigger,closeUsage);
  useComposerMenuEscape(attachMenuOpen,attachTrigger,closeAttachments);
  const [dictation, setDictation] = useState<DictationStatus | null>(null);
  // Stable sentinel: "transcribing" | "mic" (never a display string), so the
  // busy label can be localised without breaking the equality checks below.
  const [dictationBusy, setDictationBusy] = useState<"transcribing" | "mic" | null>(null);
  const [dictationError, setDictationError] = useState<string | null>(null);
  const [recordingSeconds, setRecordingSeconds] = useState(0);
  const [attachIssues, setAttachIssues] = useState<AttachIssue[]>([]);
  const [pendingReads, setPendingReads] = useState(0);
  const pendingReadsRef = useRef(0);
  const attachmentsRef = useRef<Attachment[]>(props.retainedDraft?.current.attachments || []);
  const draftGeneration = useRef(0);
  const issueId = useRef(0);
  const fileInput = useRef<HTMLInputElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const replaceAttachments = (next: Attachment[]) => {
    attachmentsRef.current = next;
    setAttachments(next);
  };
  const reportAttachIssue = (issue: Omit<AttachIssue, "id">) => {
    setAttachIssues((all) => [...all, { ...issue, id: ++issueId.current }]);
  };
  const acceptAttachment = (attachment: Attachment, file?: File) => {
    const current = attachmentsRef.current;
    if (current.some((a) => sameAttachment(a, attachment))) return true;
    if (current.length >= MAX_ATTACHMENTS) {
      // A File can be reread on retry. Do not retain an unsendable base64 payload as well.
      reportAttachIssue({ name: attachment.name, reason: "count_limit", file, attachment: file ? undefined : attachment });
      return false;
    }
    replaceAttachments([...current, attachment]);
    return true;
  };
  const invalidateReads = () => {
    draftGeneration.current++;
    pendingReadsRef.current = 0;
    setPendingReads(0);
  };

  useLayoutEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    let lastWidth: number | null = null;
    const measure = () => {
      const width = el.getBoundingClientRect().width;
      // Hidden columns have no useful wrapping geometry. Keep their last height;
      // reset the width marker so restoring the same width still measures again.
      if (width <= 0) { lastWidth = null; return; }
      if (width === lastWidth) return;
      lastWidth = width;
      el.style.height = "auto";
      // Preserve the shared eight-line limit; larger drafts remain scrollable.
      const lineHeight = parseFloat(getComputedStyle(el).lineHeight);
      const max = (Number.isFinite(lineHeight) && lineHeight > 0 ? lineHeight : 22) * 8;
      const height = el.scrollHeight;
      el.style.height = `${Math.max(Math.min(height, max), 24)}px`;
      el.style.overflowY = height > max ? "auto" : "hidden";
    };
    measure();
    // Observe the textarea itself: layout can change its wrapping width without
    // changing the composer's coarse control-density bucket. Height-only events
    // are ignored above, so our own height update cannot feed back into itself.
    const observer = typeof ResizeObserver === "undefined" ? undefined : new ResizeObserver(measure);
    observer?.observe(el);
    return () => observer?.disconnect();
  }, [text]);

  // Clear the draft when the conversation changes, so a half-typed message / picked file doesn't
  // bleed from one session into another. Declared BEFORE the prefill effect: when both fire in
  // the same render (the Skills doorway starts a new session AND prefills it), effects run in
  // declaration order — clear first, then the prefill lands on the fresh session.
  const draftIdentity=props.draftIdentity || JSON.stringify([props.resetKey,props.sessionId]);
  const draftContext = useRef<string|null>(null);
  useLayoutEffect(() => {
    invalidateReads();
    submissionTicket.current++;submitting.current=false;inFlightDraftRef.current=null;setSending(false);setSendError(false);
    const previous=draftContext.current;
    if(previous!==draftIdentity){
      draftContext.current=draftIdentity;
      setText(props.retainedDraft?.current.text || "");
      replaceAttachments(props.retainedDraft?.current.attachments || []);
      setAttachIssues([]);setPendingSkill(null);
    }
    return()=>{draftGeneration.current++;};
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[draftIdentity]);

  // Commit the edit to its retained slot before repaint, including the verified Work text copy.
  useLayoutEffect(()=>{if(props.retainedDraft)props.retainedDraft.current={...props.retainedDraft.current,text,attachments};},[text,attachments,props.retainedDraft]);
  useEffect(()=>{
    const confirmed=props.acceptedSubmission;if(!confirmed)return;
    // A receipt belongs to one submitted draft, not every later draft with matching text.
    if(props.retainedDraft){
      if(props.retainedDraft.current.pendingSubmissionId!==confirmed.id)return;
      const {pendingSubmissionId: _receipt,...draft}=props.retainedDraft.current;
      props.retainedDraft.current=draft;
    }
    const shown=confirmed.skill?`/${confirmed.skill}${confirmed.text?` ${confirmed.text}`:""}`:confirmed.text;
    // A late acknowledgement may arrive after the user started another draft.
    // Clear only the exact original text and attachments, never those later edits.
    if(textRef.current.trim()===shown.trim()&&JSON.stringify(attachmentsRef.current)===JSON.stringify(confirmed.attachments||[])){
      invalidateReads();setText("");replaceAttachments([]);setPendingSkill(null);setAttachIssues([]);
    }
    setSendError(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[props.acceptedSubmission?.id]);

  // Apply a prefill (text + attachments) pushed from outside, then focus the composer. Applied at
  // most once per nonce (a ref guards against StrictMode/re-render double-fires), and attachments
  // are de-duplicated so the same file never lands twice.
  const appliedNonce = useRef<number>(-1);
  useEffect(() => {
    const p = props.prefill;
    if (!p || (p.sessionId !== undefined && p.sessionId !== props.sessionId) || p.nonce === appliedNonce.current) return;
    appliedNonce.current = p.nonce;
    invalidateReads();
    setText(p.text);
    p.attachments?.forEach((a) => acceptAttachment(a));
    if (props.retainedDraft) props.retainedDraft.current = { ...props.retainedDraft.current, text: p.text, attachments: attachmentsRef.current };
    textareaRef.current?.focus();
    props.onPrefillConsumed?.(p.nonce);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.prefill?.nonce, props.sessionId]);

  const voiceOwner = props.dictationOwner ?? (props.sessionId ? conversationVoiceOwner("",props.sessionId) : "");
  const localVoiceDrafts = useRef(new Map<string,{current:ComposerDraft}>());
  if(!localVoiceDrafts.current.has(voiceOwner))localVoiceDrafts.current.set(voiceOwner,{current:{text,attachments}});
  const voiceDraft = props.retainedDraft || localVoiceDrafts.current.get(voiceOwner)!;
  useEffect(()=>{voiceDraft.current={...voiceDraft.current,text,attachments};},[text,attachments,voiceDraft]);
  const voiceContext = useRef({owner:voiceOwner,generation:0});
  useLayoutEffect(()=>{voiceContext.current={owner:voiceOwner,generation:voiceContext.current.generation+1};return()=>{voiceContext.current.generation++;};},[voiceOwner]);
  const ownVoice = !!voiceOwner && dictation?.owner === voiceOwner;
  const voiceOccupied = !!dictation && (!!dictation.recording || (!!dictation.phase && dictation.phase !== "idle"));
  const foreignVoice = voiceOccupied && !ownVoice;
  const ownRecording = ownVoice && !!dictation?.recording;
  const nativeBusy = ownVoice && (dictation?.phase === "transcribing" || dictation?.phase === "starting");
  useEffect(()=>{if(ownVoice)props.onDictationStart?.();},[ownVoice,dictation]);
  const refreshVoice = async () => { const status=await getDictationStatus();if(status)setDictation(status);return status; };
  // Two mounts for A may overlap while the native claim is pending. Share only the exact
  // original draft reference, so A2 sees A1's late result and B cannot consume this notice.
  useLayoutEffect(()=>{
    const sync=(event:Event)=>{
      const update=(event as CustomEvent<{owner:string;draft:{current:ComposerDraft}}>).detail;
      if(update?.owner!==voiceOwner||update.draft!==voiceDraft)return;
      setText(voiceDraft.current.text);setDictationError(null);
    };
    window.addEventListener("coworker:voice-draft-updated",sync);
    return()=>window.removeEventListener("coworker:voice-draft-updated",sync);
  },[voiceOwner,voiceDraft]);
  const claimVoice = async () => {
    props.onDictationStart?.();
    const owner=voiceOwner, generation=voiceContext.current.generation, draft=voiceDraft;
    const receiptsBefore=draft.current.voiceReceipts?.length||0;
    let result;
    try { result=await readDictationResult(owner); }
    catch(error){
      const latest=await getDictationStatus();
      // Another mount of this exact draft already received and acknowledged the result.
      if((draft.current.voiceReceipts?.length||0)>receiptsBefore || (draft.current.voiceReceipts?.length && latest?.phase==="idle")){
        if(voiceContext.current.owner===owner&&voiceContext.current.generation===generation){
          setText(draft.current.text);setDictationError(null);if(latest)setDictation(latest);
        }
        return;
      }
      throw error;
    }
    applyVoiceResult(draft,result);
    window.dispatchEvent(new CustomEvent("coworker:voice-draft-updated",{detail:{owner,draft}}));
    // Even a duplicate receipt must synchronize the live A2 input, not only its retained object.
    if(voiceContext.current.owner===owner&&voiceContext.current.generation===generation){
      setText(draft.current.text);
      if(result.error)setDictationError(t("composer.transcribeFailed"));
    }
    await acknowledgeDictationResult(owner,result.id);
    await refreshVoice();
  };
  const claimingVoice = useRef(false);
  useEffect(()=>{
    if(!ownVoice||dictation?.phase!=="ready"||claimingVoice.current)return;
    claimingVoice.current=true;
    void claimVoice().catch(()=>setDictationError(t("composer.transcribeFailed"))).finally(()=>{claimingVoice.current=false;});
    // The native result is retained until applied; repeated reads are idempotent by receipt id.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[ownVoice,dictation]);

  // Query native ownership on every mount. Reload cannot claim another conversation's recording.
  useEffect(() => {
    if (!isTauri()) return;
    let active=true;
    const refresh=()=>{void getDictationStatus().then(status=>{if(active&&status)setDictation(status);});};
    refresh();
    window.addEventListener("coworker:voice-input-changed",refresh);
    return()=>{active=false;window.removeEventListener("coworker:voice-input-changed",refresh);};
  }, [voiceOwner]);
  useEffect(()=>{
    if(!voiceOccupied)return;
    const timer=window.setInterval(()=>{void refreshVoice();},1000);
    return()=>window.clearInterval(timer);
  },[voiceOccupied]);

  useEffect(() => {
    if (!ownRecording) {
      setRecordingSeconds(0);
      return;
    }
    const started = Date.now();
    const timer = window.setInterval(() => {
      setRecordingSeconds(Math.floor((Date.now() - started) / 1000));
    }, 250);
    return () => window.clearInterval(timer);
  }, [ownRecording, voiceOwner]);

  // Live waveform: poll mic loudness at ~10Hz while recording; the bars scroll left so the
  // trace reads as a real input meter (owner catch on DMG #28 — the first cut's bars were
  // decorative constants and read as fake).
  const [levels, setLevels] = useState<number[]>([]);
  useEffect(() => {
    if (!ownRecording) {
      setLevels([]);
      return;
    }
    const timer = window.setInterval(() => {
      getDictationLevel().then((level) => {
        if (typeof level === "number") setLevels((cur) => [...cur.slice(-13), level]);
      });
    }, 100);
    return () => window.clearInterval(timer);
  }, [ownRecording, voiceOwner]);

  useEffect(() => {
    if (!ownRecording) return;
    const cancelOnEscape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      void cancelDictation(voiceOwner)
        .catch(() => undefined)
        .finally(() => {
          void getDictationStatus().then((status) => status && setDictation(status));
        });
    };
    window.addEventListener("keydown", cancelOnEscape);
    return () => window.removeEventListener("keydown", cancelOnEscape);
  }, [ownRecording, voiceOwner]);

  const voiceReady = !!dictation?.supported && !!dictation?.model_verified && !!dictation?.test_passed;
  const recordingTime = `${Math.floor(recordingSeconds / 60)}:${String(recordingSeconds % 60).padStart(2, "0")}`;

  // Attach-time PDF thresholds (Settings → Token savings): a PDF over the user's page or
  // size limit is REJECTED with a visible notice — never attached, never silently dropped.
  // The rationale is token cost: a big PDF re-rides every turn of the conversation.
  const addFiles = async (files: FileList | File[]) => {
    const list = Array.from(files);
    if (!list.length) return;
    if (attachmentsRef.current.length >= MAX_ATTACHMENTS) {
      list.forEach((file) => reportAttachIssue({ name: file.name, reason: "count_limit", file }));
      return;
    }
    const generation = draftGeneration.current;
    const current = () => generation === draftGeneration.current;
    pendingReadsRef.current += list.length;
    setPendingReads(pendingReadsRef.current);
    try {
      let maxPages = 20;
      let maxMb = 10;
      if (list.some(isPdfFile)) {
        try {
          const s = await getSettings();
          if (s.pdf_max_pages) maxPages = s.pdf_max_pages;
          if (s.pdf_max_mb) maxMb = s.pdf_max_mb;
        } catch {
          /* offline settings fetch — fall back to defaults */
        }
      }
      if (!current()) return;
      for (const file of list) {
        if (!current()) return;
        // At capacity, keep only retryable File handles; do not decode all remaining files.
        // A duplicate picked at capacity also asks the user to remove an item before retrying.
        if (attachmentsRef.current.length >= MAX_ATTACHMENTS) {
          reportAttachIssue({ name: file.name, reason: "count_limit", file });
          continue;
        }
        if (isPdfFile(file) && file.size > maxMb * 1024 * 1024) {
          reportAttachIssue({ name: file.name, reason: "pdf_size", values: { max: maxMb }, file });
          continue;
        }
        const result = await readFileResult(file).catch(() => ({ ok: false, reason: "readerror" } as const));
        if (!current()) return;
        if (!result.ok) {
          reportAttachIssue({ name: file.name, reason: result.reason, file });
          continue;
        }
        const a = result.attachment;
        let pdfUnchecked = false;
        if (a.kind === "pdf" && a.data_url) {
          const info = await inspectPdf(a.data_url).catch(() => null);
          if (!current()) return;
          if (info?.ok && (info.pages ?? 0) > maxPages) {
            reportAttachIssue({ name: a.name, reason: "pdf_pages", values: { pages: info.pages!, max: maxPages }, file });
            continue;
          }
          if (info?.ok === false) {
            reportAttachIssue({ name: a.name, reason: "pdf_failed", values: { error: info.error || t("composer.couldNotReadPdf") }, file });
            continue;
          }
          if (!info?.ok || typeof info.pages !== "number") pdfUnchecked = true;
        }
        if (acceptAttachment(a, file) && pdfUnchecked) {
          reportAttachIssue({ name: a.name, reason: "pdf_unchecked", file, attachment: a });
        }
      }
    } finally {
      if (current()) {
        pendingReadsRef.current -= list.length;
        setPendingReads(pendingReadsRef.current);
      }
    }
  };

  // The "+" menu offers typed shortcuts; each just narrows the OS picker's filter.
  const pickFiles = (accept: string) => {
    setAttachMenuOpen(false);
    if (fileInput.current) {
      fileInput.current.accept = accept;
      fileInput.current.click();
    }
  };

  const needsModel = props.modelReady === false;
  const [grantsOpen,setGrantsOpen]=useState(false);
  const modeErrorRef = useRef<HTMLDivElement>(null);
  useEffect(() => { if (props.modeError) modeErrorRef.current?.focus({ preventScroll: true }); }, [props.modeError]);
  const modeCheckingNow =
    props.modeStatusVisible !== false &&
    !props.modeError &&
    !props.modePending &&
    props.modeReady === false;
  const [modeCheckingSlow, setModeCheckingSlow] = useState(false);
  useEffect(() => {
    setModeCheckingSlow(false);
    if (!modeCheckingNow) return;
    const timer = window.setTimeout(() => setModeCheckingSlow(true), 2500);
    return () => window.clearTimeout(timer);
  }, [modeCheckingNow, props.sessionId]);

  const submit = () => {
    // While the "/" popup is open the draft is a query, not a message — never send it.
    if (slashQuery !== null) return;
    // The visible "/name " prefix is UI state, not message text — strip it for the send;
    // the skill rides as its own field.
    const skill = prefixIntact ? pendingSkill!.name : undefined;
    const t = (skill ? text.slice(skill.length + 1) : text).trim();
    if (!t && attachments.length === 0 && !skill) return;
    if (props.running) {
      // WF-33: the turn is parked waiting for a person. Sending now means abandoning that pending
      // request — the caller owns the confirmation and the follow-through, but it must never be
      // swallowed here (returning silently was the defect: the click looked like a no-op and the
      // pending card was retired without a word).
      if ((props.pendingPrompt ?? 0) > 0 && props.onSendWhilePending) {
        void props.onSendWhilePending(t, attachments, skill);
      }
      return;
    }
    if (
      submitting.current ||
      !props.connected || props.modePending || props.modeReady === false ||
      pendingReadsRef.current > 0 ||
      ownRecording ||
      dictationBusy || nativeBusy
    )
      return;
    // No model connected: keep the draft (don't drop it) and send the user to setup instead.
    if (needsModel) {
      props.onConnectModel?.();
      return;
    }
    const originalText = text;
    const originalAttachmentsList = [...attachments];
    const originalAttachments = JSON.stringify(attachments);
    const originalSkill = pendingSkill;
    const ticket = ++submissionTicket.current;
    const immediateClear = !props.retainTextUntilAccepted;
    const finish = (accepted: boolean) => {
      if (ticket !== submissionTicket.current) return;
      const backup = inFlightDraftRef.current?.ticket === ticket ? inFlightDraftRef.current : null;
      if (backup) inFlightDraftRef.current = null;
      submitting.current = false;
      setSending(false);
      setSendError(!accepted);
      if (accepted) {
        if (
          textRef.current === originalText &&
          JSON.stringify(attachmentsRef.current) === originalAttachments
        ) {
          invalidateReads();
          setText("");
          replaceAttachments([]);
          setAttachIssues([]);
          setPendingSkill(null);
        }
      } else if (backup && textRef.current === "" && attachmentsRef.current.length === 0) {
        // Restore unsent draft only if the user hasn't started typing a new message.
        setText(backup.text);
        replaceAttachments(backup.attachments);
        setPendingSkill(backup.skill);
      }
    };
    try {
      const result = props.onSend(t, attachments, skill);
      setSendError(false);
      if (result && typeof result === "object" && "then" in result) {
        submitting.current = true;
        setSending(true);
        if (immediateClear) {
          inFlightDraftRef.current = {
            ticket,
            text: originalText,
            attachments: originalAttachmentsList,
            skill: originalSkill,
          };
          invalidateReads();
          setText("");
          replaceAttachments([]);
          setAttachIssues([]);
          setPendingSkill(null);
        }
        void result.then(
          (value) => finish(value !== false),
          () => finish(false),
        );
      } else {
        finish(result !== false);
      }
    } catch {
      finish(false);
    }
  };

  const onKey = (e: React.KeyboardEvent) => {
    if (slashQuery !== null) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        setSlashIndex((i) => Math.min(i + 1, Math.max(slashMatches.length - 1, 0)));
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        setSlashIndex((i) => Math.max(i - 1, 0));
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        setText("");
        return;
      }
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        const chosen = slashMatches[slashIndex];
        if (chosen) pickSkill(chosen);
        return;
      }
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      submit();
    }
  };

  const onPaste = (e: React.ClipboardEvent) => {
    const imgs = Array.from(e.clipboardData.items)
      .filter((it) => it.kind === "file" && it.type.startsWith("image/"))
      .map((it) => it.getAsFile())
      .filter(Boolean) as File[];
    if (imgs.length) {
      e.preventDefault();
      addFiles(imgs);
    }
  };

  const toggleDictation = async () => {
    if (!isTauri() || dictationBusy || nativeBusy) return;
    setDictationError(null);
    try {
      const status=await refreshVoice();
      if(!status)throw new Error(t("composer.dictationUnavailable"));
      if(status.recording || (status.phase && status.phase!=="idle")){
        if(!voiceOwner || status.owner!==voiceOwner){setDictationError(t("composer.voiceOtherOwner"));return;}
        if(status.phase==="ready"){await claimVoice();return;}
        if(!status.recording)return;
        setDictationBusy("transcribing");
        setDictation(await stopDictation(voiceOwner));
        return;
      }
      if(!status.supported||!status.model_verified||!status.test_passed){props.onConfigureVoiceInput?.();return;}
      if(!voiceOwner)throw new Error(t("composer.voiceUnknownOwner"));
      props.onDictationStart?.();
      // Keep the original draft reference before asynchronous microphone permission.
      if(!props.retainedDraft)voiceDraft.current={...voiceDraft.current,text:textRef.current,attachments:attachmentsRef.current};
      setDictationBusy("mic");
      setDictation(await startDictation(voiceOwner));
    } catch(error){
      setDictationError(error instanceof Error?error.message:t("composer.dictationUnavailable"));
      await refreshVoice();
    } finally {setDictationBusy(null);}
  };

  const modelsLoaded = !!(props.models && props.models.length);
  const uniqueModels = Array.from(
    new Set([props.model, ...(props.models || [])].filter(Boolean)),
  );
  const providerTagOf = (id: string, raw?: string): string => {
    const dot = raw?.match(/\s*·\s*([^·]+)$/);
    if (dot) return dot[1].trim();
    const colon = id.indexOf(":");
    return colon > 0 ? id.slice(0, colon) : "";
  };
  const distinctProviders = new Set(
    uniqueModels.map((m) => providerTagOf(m, props.modelLabels?.[m])).filter(Boolean),
  );
  const stripProviderLabel = (id: string, raw?: string): string => {
    const base = (raw || shortModel(id)).replace(/\s*·\s*[^·]+$/, "").trim();
    return base.replace(/^(?:ollama|anthropic|openai|google|deepseek|openrouter|groq|mistral|xai|kimi|qwen|minimax|zai|bedrock|vertex):/i, "");
  };
  const modelOptions: Option[] = uniqueModels.map((m) => {
    const provider = providerTagOf(m, props.modelLabels?.[m]);
    return {
      value: m,
      label: stripProviderLabel(m, props.modelLabels?.[m]),
      description: distinctProviders.size > 1 && provider ? provider : undefined,
    };
  });

  const iconBtn =
    "w-7 h-7 grid place-items-center rounded-md text-muted hover:text-ink hover:bg-paper shrink-0";

  // One space control for the whole session (D4 first screen / D6 rev afterwards) — same label,
  // same adoption path, never rendered twice. `space` wins when supplied (it carries the
  // repository flag the first screen must show too); `firstScreen` alone still works.
  const spacePick = props.space
    ? { label: props.space.label, repo: !!props.space.repo, onPick: props.space.onPick }
    : props.firstScreen
      ? { label: props.firstScreen.spaceLabel, repo: false, onPick: props.firstScreen.onPickSpace }
      : null;

  // 空间 and 权限 — one control each throughout the session. On the first screen they share
  // the composer's bottom layer; in a conversation they stay in the action row's left group.
  // 权限 belongs to every workspace-bearing surface; Chat has neither.
  // Step 14 (D26): the SAME two controls, at the degradation step the row has room for. The
  // first-screen strip keeps the full form (it is its own row and may wrap); only the row inside
  // the box steps down.
  const spacePermissions = (compact: ComposerWidth) => (
    <>
      {spacePick && (spacePick.onPick ? (
        <SpaceMenu
          label={spacePick.label}
          repo={spacePick.repo}
          onPick={spacePick.onPick}
          compact={compact}
        />
      ) : <span className="composer-bound-space" title={t("composer.spaceLabel", {space:spacePick.label})}>
        <Icon name="folder" size={14} />{compact !== "icon" && <span className="truncate">{spacePick.label}</span>}
      </span>)}
      {(props.firstScreen || props.workspace !== undefined) && (
        <ModeMenu
          mode={props.mode}
          disabled={props.configurationDisabled}
          onModeChange={props.onModeChange}
          pending={props.modePending}
          unattended={props.unattended}
          onUnattendedChange={props.onUnattendedChange}
          prefixed={compact === "full"}
          compact={compact}
        />
      )}
    </>
  );

  // Step 4 (D13): the two discovery prefixes (@ 引用材料 / / 调用工具) used to be a line of text
  // under the box. They now ride INSIDE the placeholder, which is what let the footer shrink to
  // exactly the two pickers. Only the first screen (the surface that carries those pickers) gets
  // the suffix — Chat has neither the pickers nor the prefixes.
  const placeholder =
    (props.placeholder || t("composer.placeholder")) +
    (props.firstScreen
      ? t("composer.placeholderHints", {
          mention: t("composer.hintMention"),
          slash: t("composer.hintSlash"),
        })
      : "");

  // The send button is accent only when there's something to send — subtle grey otherwise, so the
  // composer isn't carrying a constant blue dot.
  // A pinned /skill is sendable content on its own (tester catch 2026-07-26: the arrow
  // stayed grey after picking a skill, reading as "stuck").
  const hasContent = text.trim().length > 0 || attachments.length > 0 || !!pendingSkill;
  // Unified bottom context bar inside the composer card whenever on the first screen OR when
  // judgment controls are active in a regular Work session (no dangling controls below the box).
  const hasFooterStrip = Boolean(props.firstScreen || (!props.minimal && props.judgmentSlot));

  // The Dropdown renders inline, including when this whole control is portaled into
  // assistant preferences. Only this fieldset remounts when access changes, closing
  // an already-open model menu without remounting the composer or its draft.
  const modelControl = <fieldset key={props.configurationDisabled ? "configuration-readonly" : "configuration-editable"}
    disabled={props.configurationDisabled} className="m-0 min-w-0 border-0 p-0">
    {needsModel ? <button className="pill model-warn chip" onClick={()=>props.onConnectModel?.()} title={t("composer.connectModel")} aria-label={t("composer.noModelAria")}><span className="pill-label">{t("composer.noModel")}</span></button>
      : modelsLoaded ? <Dropdown value={props.model} placeholder={t("composer.chooseModel")} options={modelOptions} onChange={props.onModelChange} align="right"
          footerAction={props.onConnectModel ? { label: t("composer.manageModels"), onClick: props.onConnectModel, testId: "model-manage-providers" } : undefined} />
      : <button className="pill chip text-faint" disabled data-testid="models-loading">{t("composer.modelsLoading")}</button>}
  </fieldset>;

  // `data-cw` is the row's degradation step (D26), published for the same reason `--rail-w` is:
  // the gate has to be able to read the state the user is actually in rather than infer it.
  return (
    <div className={`composer-wrap px-6 pb-5 pt-4${props.minimal?" assistant-composer":""}`}  data-cw={composerWidth} data-testid="composer-wrap" data-draft-active={hasContent || pendingReads > 0 || sending || !!ownRecording || !!dictationBusy || nativeBusy || attachIssues.length > 0}>
      {foreignVoice && <div className="text-caption text-muted mb-2" role="status" data-testid="dictation-other-owner">
        {t(dictation?.owner?"composer.voiceOtherOwner":"composer.voiceUnknownOwner")}
        {dictation?.owner && props.canReturnToDictation?.(dictation.owner) && <button className="btn ml-2" onClick={()=>props.onReturnToDictation?.(dictation.owner!)}>{t("composer.voiceReturnOwner")}</button>}
      </div>}
      {props.prominentVoice && voiceHint && <p role="status" className="text-caption text-muted mb-2">{t("assistantDesk.voiceHelp")}</p>}
      {props.minimal && props.settingsActive && props.settingsTarget && createPortal(<section className="assistant-session-settings" aria-label={t("assistantDesk.sessionSettings")}>
        <h2>{t("assistantDesk.sessionSettings")}</h2>
        <div className="assistant-setting-row"><span>{t("assistantDesk.model")}</span><fieldset disabled={props.running}>{modelControl}</fieldset></div>
        <div className="assistant-setting-row"><span>{t("assistantDesk.permissions")}</span><ModeMenu mode={props.mode} disabled={props.configurationDisabled} onModeChange={props.onModeChange} pending={props.modePending} compact="full"/></div>
        <details onToggle={event=>setGrantsOpen(event.currentTarget.open)}><summary>{t("sessionGrants.title")}</summary>{grantsOpen&&props.sessionId&&<SessionGrants sessionId={props.sessionId}/>}</details>
        <button className="assistant-text-button" onClick={props.onConfigureVoiceInput}>{t("composer.configureVoice")}</button>
        {props.usage && totalTokens(props.usage)>0 && <details><summary>{t("composer.usageAndContext")}</summary><UsageDetails usage={props.usage} contextWindow={props.contextWindow} contextBar={props.contextBar} model={props.model} modelLabels={props.modelLabels}/></details>}
      </section>,props.settingsTarget)}
      {/* Step 8 (D18): the 任务 | KDNA segment control moved OUT of here and up into
          `SessionIntro`, so the first screen reads title → segment → chips → box. The composer
          keeps only the box. */}
      {props.approvalSlot}

      {props.modeStatusVisible !== false && (props.modePending || props.modeError || modeCheckingSlow) && (
        <div className="max-w-3xl mx-auto mb-2 px-1 text-caption" data-testid="permission-mode-status"
          ref={modeErrorRef} tabIndex={-1} role={props.modeError ? "alert" : "status"} aria-live="polite">
          <span>{props.modeError || t(props.modePending ? "composer.modeWait" : "composer.modeChecking")}</span>
          {props.modeError && props.onModeReconnect && <button className="btn ml-2" type="button" onClick={props.onModeReconnect}>
            {t("composer.modeReconnect")}
          </button>}
        </div>
      )}

      {sendError && (
        <div
          role="alert"
          className="composer-ephemeral-banner mb-1.5 flex items-center justify-between gap-2 px-3 py-1 text-caption text-muted"
          data-testid="message-send-error"
        >
          <span>{t("composer.sendUnconfirmed")}</span>
          {props.connected && !props.running && hasContent && (
            <button
              type="button"
              className="text-caption font-medium text-accent hover:underline shrink-0"
              data-testid="message-send-retry"
              onClick={submit}
            >
              {t("common.retry")}
            </button>
          )}
        </div>
      )}
      {dictationError && (
        <div className="max-w-3xl mx-auto mb-2 px-1 text-caption text-red-600" role="alert">
          {dictationError}
        </div>
      )}

      {/* Draft-local preflight results, retained until retried, dismissed or draft reset. */}
      {pendingReads > 0 && <div className="max-w-3xl mx-auto mb-1.5 text-sm text-faint" role="status" aria-live="polite">
        {t("composer.attachReading", { count: pendingReads })}
      </div>}
      {attachIssues.length > 0 && (
        <div
          data-testid="attach-notice"
          aria-live="polite"
          className="max-w-3xl mx-auto mb-1.5 rounded-lg border border-warnInk/30 bg-warnSoft px-3 py-1.5 text-sm text-warnInk"
        >
          <p>{t("composer.attachLocalCheck")}</p>
          <ul>
            {attachIssues.map((issue) => <li key={issue.id} className="flex items-center gap-2">
              <span className="min-w-0 flex-1 break-words">{issue.name} — {t(`composer.attachReason_${issue.reason}`, issue.values)}</span>
              {(issue.file || issue.attachment) && <button type="button" className="min-h-6 px-1 underline disabled:opacity-50"
                disabled={pendingReads > 0} aria-label={t("composer.attachRetryName", { name: issue.name })}
                onClick={() => {
                  setAttachIssues((all) => all.filter((a) => a.id !== issue.id));
                  // A failed recheck must not leave the previously unchecked PDF sendable.
                  if (issue.reason === "pdf_unchecked" && issue.attachment) {
                    replaceAttachments(attachmentsRef.current.filter((a) => !sameAttachment(a, issue.attachment!)));
                  }
                  if (issue.file) void addFiles([issue.file]);
                  else if (issue.attachment) acceptAttachment(issue.attachment);
                }}>{t("composer.attachRetry")}</button>}
              <button type="button" className="min-h-6 min-w-6 shrink-0" aria-label={t("composer.attachDismissName", { name: issue.name })}
                onClick={() => setAttachIssues((all) => all.filter((a) => a.id !== issue.id))}>✕</button>
            </li>)}
          </ul>
        </div>
      )}

      {/* Ephemeral (临时对话) banner — aligned to the exact composer width. */}
      {props.ephemeral && (
        <div
          className="composer-ephemeral-banner mb-1.5 flex items-center justify-between gap-2 rounded-xl border border-accent/35 bg-accentSoft/60 px-3 py-1.5 text-caption text-ink"
          role="status"
          data-testid="ephemeral-banner"
        >
          <span className="flex items-center gap-1.5 min-w-0">
            <Icon name="shield" size={13} className="text-accent shrink-0" />
            <span className="truncate">
              {t(props.soulMuted ? "composer.ephemeralBannerMuted" : "composer.ephemeralBanner")}
            </span>
          </span>
          <span className="flex items-center gap-2.5 shrink-0">
            {props.onToggleSoulMuted && (
              <button
                type="button"
                className="text-caption text-muted hover:text-ink underline"
                data-testid="ephemeral-soul-mute-toggle"
                onClick={props.onToggleSoulMuted}
              >
                {t(props.soulMuted ? "composer.ephemeralSoulRestore" : "composer.ephemeralSoulMute")}
              </button>
            )}
            {props.onToggleEphemeral && (
              <button
                type="button"
                className="text-caption font-medium text-accent hover:underline"
                data-testid="ephemeral-exit"
                onClick={props.onToggleEphemeral}
              >
                {t("composer.ephemeralExit")}
              </button>
            )}
          </span>
        </div>
      )}

      {/* Attachments preview — a strip ABOVE the input box (mock/Claude-style). */}
      {attachments.length > 0 && (
        <div className="max-w-3xl mx-auto mb-1.5 flex flex-wrap gap-2">
          {attachments.map((a, i) => (
            <AttachChip key={i} a={a} onRemove={() => replaceAttachments(attachmentsRef.current.filter((_, j) => j !== i))} />
          ))}
        </div>
      )}

      <div
        ref={cardRef}
        className={
          // Step 15 (D28): `rounded-2xl` (16px) → 18px, the radius measured off the reference
          // card's top-left corner arc. See `.composer textarea` in styles.css for the rest of
          // the body-parity work.
          "composer max-w-3xl mx-auto rounded-[18px] border border-line bg-panel shadow-sm" +
          (dragging ? " dragging" : "")
        }
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragging(false);
          if (e.dataTransfer.files.length) addFiles(e.dataTransfer.files);
        }}
      >
        {/* "/" force-run popup — in-flow above the textarea; rows are the session's
            effective menu only (muted/disabled skills never appear). */}
        {slashQuery !== null && (
          <div className="px-2 pt-2" data-testid="skill-popup" role="listbox" aria-label={t("composer.skills")}>
            {slashSkills === null ? (
              <div className="px-2 py-1.5 text-caption text-faint">{t("composer.skillsLoading")}</div>
            ) : slashMatches.length === 0 ? (
              <div className="px-2 py-1.5 text-caption text-faint">{t("composer.skillsNone")}</div>
            ) : (
              slashMatches.map((s, i) => (
                <button
                  key={s.name}
                  role="option"
                  aria-selected={i === slashIndex}
                  className={
                    "w-full text-left flex items-center gap-2 px-2 py-1.5 rounded-lg " +
                    (i === slashIndex ? "bg-paper" : "hover:bg-paper")
                  }
                  onMouseEnter={() => setSlashIndex(i)}
                  onClick={() => pickSkill(s)}
                >
                  <span className="text-[13px] font-medium text-accent shrink-0">/{s.name}</span>
                  <span className="text-caption text-faint truncate flex-1">{s.description}</span>
                  <span className="text-micro px-1.5 py-0.5 rounded-full border border-line text-faint shrink-0">
                    {s.scope}
                  </span>
                </button>
              ))
            )}
          </div>
        )}
        {/* Owner 20:4x 界面定稿（b·③）：**"未连接模型"不许再挤在输入框那一行里**——
            它挪到输入框**上方**独立一行（同一枚控件、同样的字，不新增文案），
            输入框保持可用：可以先写需求、先建项目、先配人。 */}
        {needsModel && !props.minimal && (
          <div className="px-[18px] pt-3" data-testid="composer-model-hint">{modelControl}</div>
        )}
        <textarea
          ref={textareaRef}
          // Step 15 (D28): horizontal padding 14 → 18px, the reference's placeholder inset
          // (its ink starts 18.5px in from the card's left edge). Vertical padding is unchanged.
          className="w-full block px-[18px] pt-3.5 pb-1.5 text-[14.5px]"
          placeholder={placeholder}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={onKey}
          onPaste={onPaste}
          rows={1}
        />

        {/* Step 5 (D16): the box's own row is two groups — what goes IN (＋ / 空间 / 权限) on the
            left, and what happens NEXT (更多 / 模型 / 发送) on the right. Before this step the row
            carried six standing controls and 空间 lived alone on a line below the box; WorkBuddy's
            composer is the reference: one left group, one right group, one round send. */}
        <div className="composer-row px-2.5 pb-2.5 pt-1 flex items-center gap-1.5" data-testid="composer-row">
          <div className="composer-row-left flex items-center gap-1.5 min-w-0">
            {/* + attach menu */}
            <div className="relative" onKeyDownCapture={event=>{if(attachMenuOpen&&event.key==="Escape"){event.preventDefault();event.stopPropagation();closeAttachments();}}}
              onBlur={event=>{if(event.relatedTarget&&!event.currentTarget.contains(event.relatedTarget as Node))setAttachMenuOpen(false);}}>
              <button ref={attachTrigger}
                className={iconBtn + (attachMenuOpen ? " bg-paper text-ink" : "")}
                title={t("composer.attach")}
                aria-label={t("composer.attach")}
                onClick={event => {event.currentTarget.focus({preventScroll:true});setAttachMenuOpen((v) => !v);setUsageOpen(false);}}
              >
                <Icon name="plus" size={17} />
              </button>
              {attachMenuOpen && (
                <>
                  <div className="fixed inset-0 z-30" data-testid="composer-attach-backdrop" onClick={closeAttachments} />
                  <div role="menu" style={attachRoom} className="absolute z-40 bottom-full mb-1 left-0 min-w-[180px] rounded-xl border border-line bg-panel shadow-2xl py-1.5">
                    {attachItem("image", t("composer.attachImage"), () => pickFiles("image/*"))}
                    {attachItem("file", t("composer.attachPdf"), () => pickFiles("application/pdf,.pdf"))}
                    {attachItem(
                      "fileCode",
                      t("composer.attachOther"),
                      () => pickFiles("text/*,text/plain,.txt,.md,.csv,.json,.yaml,.yml,.log,.py,.ts,.tsx,.js,.rs,.go,.toml"),
                    )}
                    {/* 立项＝一条会话的升格（定稿 §四／§9.2）：入口就在"＋"里。
                        **"新任务"按钮上不出现该选项**（那条路只负责开会话，见 `Sidebar.tsx` 的新任务行）。 */}
                    {props.onPromoteToProject && attachItem("branch", t("projects.promoteEntry"), () => {
                      setAttachMenuOpen(false);
                      // The menu item unmounts; cancellation belongs back at the persistent +.
                      attachTrigger.current?.focus({preventScroll:true});
                      props.onPromoteToProject!();
                    })}
                  </div>
                </>
              )}
            </div>
            <input
              ref={fileInput}
              type="file"
              multiple
              style={{ display: "none" }}
              onChange={(e) => {
                if (e.target.files) addFiles(e.target.files);
                e.target.value = "";
              }}
            />

            {/* Listening replaces the quiet left controls with a LIVE waveform (mic RMS,
                polled ~10Hz, scrolling left) + elapsed time (§37). */}
            {ownRecording ? (
              <div className="voice-wave-row flex-1 flex items-center gap-2 ml-1" aria-hidden="true">
                <span className="voice-wave-line" />
                <span className="voice-wave-bars">
                  {Array.from({ length: 14 }, (_, index) => {
                    const level = levels[levels.length - 14 + index] ?? 0;
                    return <i key={index} style={{ height: Math.round(4 + level * 24) }} />;
                  })}
                </span>
                <span className="text-caption text-muted tabular-nums">{recordingTime}</span>
              </div>
            ) : (
              <>
                {/* Step 8 (D18): on the FIRST screen these two move down into the light strip
                    under the box (WorkBuddy's shape), so the box's own row carries only what
                    goes in (＋) and what happens next (模型 / 发送). In a conversation they stay
                    exactly where step 5 put them. One control either way — never two. */}
                {!props.minimal && !hasFooterStrip && spacePermissions(composerWidth)}
                {props.onToggleEphemeral && (
                  <button
                    type="button"
                    className={
                      "inline-flex items-center gap-1 px-2 py-1 rounded-full border text-caption transition-colors shrink-0 " +
                      (props.ephemeral
                        ? "border-accent bg-accentSoft text-accent font-medium"
                        : "border-line bg-paper text-muted hover:text-ink hover:border-lineStrong")
                    }
                    data-testid="composer-ephemeral-toggle"
                    aria-pressed={Boolean(props.ephemeral)}
                    title={t("composer.ephemeralTitle")}
                    onClick={props.onToggleEphemeral}
                  >
                    <Icon name="clock" size={12} className="shrink-0" />
                    <span>{t("composer.ephemeralToggle")}</span>
                  </button>
                )}
                {!props.minimal && !props.firstScreen && props.usage && totalTokens(props.usage) > 0 && (() => {
                  const total = totalTokens(props.usage);
                  const pct = props.contextWindow
                    ? Math.min(100, Math.round((props.usage.context / props.contextWindow) * 100))
                    : null;
                  const ringR = 5.2;
                  const ringC = 2 * Math.PI * ringR;
                  const ringOffset = ringC * (1 - (pct ?? 0) / 100);
                  const pctText = pct !== null ? `${pct}%` : formatTokens(total);
                  return (
                    <div
                      className="relative"
                      onKeyDownCapture={(event) => {
                        if (usageOpen && event.key === "Escape") {
                          event.preventDefault();
                          event.stopPropagation();
                          closeUsage();
                        }
                      }}
                      onBlur={(event) => {
                        if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget as Node)) {
                          setUsageOpen(false);
                        }
                      }}
                    >
                      <button
                        ref={usageTrigger}
                        type="button"
                        className="composer-ctx-btn"
                        data-testid="usage-chip"
                        data-turn-cost-limit={
                          props.usage.turn_cost_limit_usd != null
                            ? String(props.usage.turn_cost_limit_usd)
                            : undefined
                        }
                        aria-haspopup="dialog"
                        aria-expanded={usageOpen}
                        aria-label={pct !== null ? t("composer.contextLabel", { pct }) : t("composer.tokenUsage")}
                        title={pct !== null ? t("composer.contextLabel", { pct }) : t("composer.totalTokensCount", { count: formatTokens(total) })}
                        onClick={(event) => {
                          event.currentTarget.focus({ preventScroll: true });
                          setUsageOpen((v) => !v);
                          setAttachMenuOpen(false);
                        }}
                      >
                        <svg width="14" height="14" viewBox="0 0 14 14" className="composer-ctx-ring" aria-hidden="true">
                          <circle cx="7" cy="7" r={ringR} fill="none" stroke="var(--line-strong)" strokeWidth="1.6" />
                          {pct !== null && pct > 0 && (
                            <circle
                              cx="7"
                              cy="7"
                              r={ringR}
                              fill="none"
                              stroke="currentColor"
                              strokeWidth="1.6"
                              strokeLinecap="round"
                              strokeDasharray={ringC}
                              strokeDashoffset={ringOffset}
                            />
                          )}
                        </svg>
                        <span>{pctText}</span>
                      </button>
                      {usageOpen && (
                        <>
                          <div className="fixed inset-0 z-30" data-testid="usage-popover-backdrop" onClick={closeUsage} />
                          <div className="composer-ctx-popover" data-testid="usage-popover" role="dialog" aria-label={t("composer.usageAndContext")}>
                            {pct !== null && (
                              <div className="composer-ctx-popover-head">
                                <span>{t("composer.contextLabel", { pct })}</span>
                                <span className="text-faint font-normal tabular-nums">{formatTokens(total)}</span>
                              </div>
                            )}
                            <UsageDetails
                              usage={props.usage}
                              contextWindow={props.contextWindow}
                              contextBar={props.contextBar}
                              model={props.model}
                              modelLabels={props.modelLabels}
                            />
                          </div>
                        </>
                      )}
                    </div>
                  );
                })()}
              </>
            )}

            {(dictationBusy === "transcribing" || (ownVoice && dictation?.phase === "transcribing")) && <span className="text-caption text-accent">{t("composer.transcribing")}</span>}
          </div>

          <span className="ml-auto" />

          <div className="composer-row-right flex items-center gap-1.5 min-w-0">
            {props.prominentVoice && !ownRecording && <button className={iconBtn} data-testid="assistant-microphone" disabled={!!dictationBusy || nativeBusy || foreignVoice}
              aria-label={t("composer.voiceInput")} title={t(isTauri() ? "composer.startDictation" : "assistantDesk.voiceNative")}
              onClick={()=>{if(isTauri())void toggleDictation();else setVoiceHint(v=>!v);}}><Icon name="mic" size={16}/></button>}

            {/* model — clean model name only; dropdown includes 1-click jump to Model Settings. */}
            {!props.minimal && !ownRecording && !needsModel && modelControl}

            {/* Direct microphone icon in composer bottom bar: starts recording when ready,
                or navigates cleanly to Voice Input settings when not configured yet. */}
            {isTauri() && !props.minimal && !props.prominentVoice && !ownRecording && (
              <button
                type="button"
                className={iconBtn + (!voiceReady ? " opacity-70" : "")}
                data-testid="composer-voice-btn"
                disabled={!!dictationBusy || nativeBusy || foreignVoice}
                title={
                  (dictationBusy === "transcribing"
                    ? t("composer.transcribing")
                    : dictationBusy === "mic"
                      ? t("composer.startingMic")
                      : "") ||
                  (voiceReady ? t("composer.startDictation") : t("composer.configureVoice"))
                }
                aria-label={voiceReady ? t("composer.ariaStartDictation") : t("composer.configureVoice")}
                aria-disabled={!voiceReady}
                onClick={() => void toggleDictation()}
              >
                <Icon name="mic" size={16} />
              </button>
            )}

          {/* mic — only while a recording is live (stop must never be behind a menu). Starting
              one is the 更多 item above (D16: the mic no longer stands in the row). */}
          {isTauri() && ownRecording && (
            <button
              className={
                iconBtn +
                (dictationBusy ? " opacity-60" : "") +
                " bg-red-50 text-red-600 hover:bg-red-100"
              }
              onClick={() => void toggleDictation()}
              disabled={!!dictationBusy || nativeBusy || foreignVoice}
              title={
                (dictationBusy === "transcribing"
                  ? t("composer.transcribing")
                  : dictationBusy === "mic"
                    ? t("composer.startingMic")
                    : "") ||
                t("composer.stopAndTranscribe")
              }
              aria-label={t("composer.ariaStopDictation")}
            >
              <Icon name="stop" size={16} />
            </button>
          )}

          {/* send / stop */}
          {props.running ? (
            <>
              {/* WF-33: with a request still waiting on the person, "send this message" gets its own
                  target instead of being read as the stop button — one click, with the consequence
                  named on the button. */}
              {props.pendingPrompt && props.onSendWhilePending && (text.trim() || attachments.length > 0) ? (
                <button
                  className="btn"
                  data-testid="composer-send-while-pending"
                  onClick={submit}
                  title={t("composer.sendAnywayTitle")}
                >
                  {props.minimal
                    ? <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M12 19V5M5 12l7-7 7 7" /></svg>
                    : <>{t("composer.sendAnyway")}</>}
                </button>
              ) : null}
              <button
                // WF-24/R3 (2026-09-25, V's composer-stop-state-crop): minimal mode keeps the
                // exact square, centred shape. Out-of-band kill switch remains clickable even
                // when `!props.connected && props.running` because HTTP `/v1/sessions/{id}/stop`
                // bypasses WebSocket backpressure or disconnect.
                className={(props.minimal ? "w-7 h-7 rounded-full grid place-items-center shrink-0 " : "") + "btn danger"}
                data-testid="composer-stop"
                onClick={props.onInterrupt}
                aria-busy={props.stopping || undefined}
                title={t("composer.stopTitle")}
                aria-label={props.stopping ? t("composer.stopping") : t("composer.stop")}
              >
                {props.minimal
                  ? <Icon name="stop" size={16}/>
                  : <>⏹ {props.stopping ? t("composer.stopping") : t("composer.stop")}</>}
              </button>
            </>
          ) : (
            <button
              className={
                "w-7 h-7 rounded-full grid place-items-center shrink-0 transition-colors " +
                (hasContent && props.connected && !ownRecording && !dictationBusy && !nativeBusy && !pendingReads
                  ? "bg-accent text-white hover:brightness-105"
                  : "bg-paper border border-line text-faint")
              }
              onClick={submit}
              disabled={sending || !props.connected || props.modePending || props.modeReady === false || !!ownRecording || !!dictationBusy || nativeBusy || pendingReads > 0}
              title={needsModel ? t("composer.connectToSend") : undefined}
              aria-label={t("composer.send")}
            >
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M12 19V5M5 12l7-7 7 7" />
              </svg>
            </button>
          )}
          </div>
        </div>
        {/* Context settings and judgment mode toggle live together inside the composer's
            bottom bar on both New Task landing and active Work sessions — never dangling outside. */}
        {hasFooterStrip && (
          <div className="composer-strip" data-testid="composer-strip">
            {spacePermissions(props.firstScreen ? "full" : composerWidth)}
            {props.judgmentSlot}
          </div>
        )}
      </div>
      <span className="sr-only" role="status" aria-live="polite">
        {ownRecording
          ? t("composer.listening", { time: recordingTime })
          : dictationBusy === "transcribing"
            ? t("composer.transcribing")
            : dictationBusy === "mic"
              ? t("composer.startingMic")
              : ""}
      </span>
    </div>
  );
}

// Token usage (OPE-42), as the BODY of the 更多 menu (step 5, D16). It used to be a standing
// chip in the composer row; the owner's read was that a live counter sitting beside the send
// button is noise, so the row no longer carries one. The numbers themselves are unchanged —
// tokens only, never dollars (true cost is unknowable client-side: discounted pricing,
// per-provider cache billing) — and the row in the menu wears the same session total.
function UsageDetails({
  usage,
  contextWindow,
  contextBar,
  model,
  modelLabels,
}: {
  usage: SessionUsage;
  contextWindow?: number;
  contextBar?: boolean;
  model: string;
  modelLabels?: Record<string, string>;
}) {
  const { t } = useTranslation();
  const total = totalTokens(usage);
  const pct = contextWindow
    ? Math.min(100, Math.round((usage.context / contextWindow) * 100))
    : null;
  const labelFor = (id: string) =>
    id === "unknown"
      ? t("composer.unknownModel")
      : (modelLabels?.[id] || shortModel(id)).replace(/\s*·\s*[^·]+$/, "").trim();
  // One field per line, session-summed (owner ask 2026-07-28). Values are cumulative
  // across the whole session, never just the last turn; "Input" is the fresh
  // (uncached) share — the cached share sits in the cache rows at its own price.
  const stat = (label: string, value: number) => (
    <div className="flex items-baseline justify-between text-caption leading-snug">
      <span className="text-faint">{label}</span>
      <span className="text-ink tabular-nums">{formatTokens(value)}</span>
    </div>
  );
  return (
    <div className="composer-usage" role="group">
      {/* The bar is the context-window fill; pairing it with the session TOTAL read as
          "total is N% of the window", which it never was. */}
      {pct !== null && contextBar === true ? (
        <div className="mb-2.5">
          <div className="text-micro uppercase tracking-[0.06em] text-faint font-semibold mb-1">
            {t("composer.contextWindowHeading")}
          </div>
          <div className="h-1.5 rounded-full bg-line overflow-hidden">
            <div className="h-full bg-accent transition-all" style={{ width: `${pct}%` }} />
          </div>
          <div className="mt-1 text-caption text-muted tabular-nums">
            {t("composer.contextOfTotal", {
              used: formatTokens(usage.context),
              total: formatTokens(contextWindow as number),
              pct,
            })}
          </div>
        </div>
      ) : contextWindow ? (
        <div className="mb-2.5">
          <div className="text-micro uppercase tracking-[0.06em] text-faint font-semibold mb-1">
            {t("composer.contextWindowHeading")}
          </div>
          <div className="text-caption text-muted tabular-nums">
            {t("composer.contextOfTotal", {
              used: formatTokens(usage.context),
              total: formatTokens(contextWindow),
              pct: pct ?? 0,
            })}
          </div>
        </div>
      ) : usage.context > 0 ? (
        <div className="mb-2.5 text-caption text-muted tabular-nums">
          {t("composer.inContextNow", { tokens: formatTokens(usage.context) })}
        </div>
      ) : null}
      <div className="text-micro uppercase tracking-[0.06em] text-faint font-semibold mb-1">
        {t("composer.sessionTotalsHeading")}
      </div>
      <div className="flex flex-col gap-1.5">
        {Object.entries(usage.byModel).map(([id, u]) => (
          <div key={id}>
            <div className="text-caption text-ink font-medium truncate" title={id}>
              {labelFor(id)}
            </div>
            <div className="mt-0.5 flex flex-col gap-0.5">
              {u.cache_read + u.cache_write > 0 ? (
                <>
                  {stat(t("composer.uncachedInput"), u.input)}
                  {stat(t("composer.cacheReads"), u.cache_read)}
                  {stat(t("composer.cacheWrites"), u.cache_write)}
                  {stat(t("composer.totalInput"), u.input + u.cache_read + u.cache_write)}
                </>
              ) : (
                stat(t("composer.plainInput"), u.input)
              )}
              {stat(t("composer.plainOutput"), u.output)}
            </div>
          </div>
        ))}
      </div>
      <div className="mt-2 pt-2 border-t border-line flex items-baseline justify-between text-caption">
        <span className="text-faint">{t("composer.total")}</span>
        <span className="text-ink tabular-nums">
          {t("composer.totalTokensCount", { count: formatTokens(total) })}
        </span>
      </div>
      {model && !modelLabels?.[model] && contextWindow === undefined && (
        <div className="mt-1 text-micro text-faint leading-snug">
          {t("composer.customModelNoMeter")}
        </div>
      )}
    </div>
  );
}

// First screen (D4): the 空间 picker. A small popover — never a modal, never a wizard:
// the current space, then "选择文件夹…" and the folders the user actually used recently.
// Picking anything goes through App's existing setWorkspace/chooseWorkspace path, so the
// session, the server's anchor and the rail's Space section all move together.
function SpaceMenu({
  label,
  repo = false,
  onPick,
  compact = "full",
}: {
  label: string;
  // The server confirmed this space is a git repository (D11) — the session runs in the code
  // form, and the chip says so. Never inferred: an unconfirmed folder stays unmarked.
  repo?: boolean;
  onPick: (path: string) => Promise<string | null>;
  // Step 14 (D26): how much of the control the box's row has room for. See `ComposerWidth`.
  compact?: ComposerWidth;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [folderPath, setFolderPath] = useState<string | null>(null);
  const [browsing, setBrowsing] = useState(false);
  const browseRequest = useRef<{ abandoned: boolean } | null>(null);
  const trigger=useRef<HTMLButtonElement>(null);
  const menuRoom=useComposerMenuRoom(open,trigger,300);
  const abandonBrowse = () => { if (browseRequest.current) browseRequest.current.abandoned = true; };
  const dismiss = () => { abandonBrowse(); setOpen(false); setFolderPath(null); };
  const close=()=>{dismiss();trigger.current?.focus();};
  useComposerMenuEscape(open,trigger,close);
  const [recents, setRecents] = useState<RecentWorkspace[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => () => { browseRequest.current = null; }, []);

  // Fetch fresh every time it opens: "最近使用" is exactly the list that goes stale while
  // the app sits open (the folder was deleted, the temp dir was swept).
  useEffect(() => {
    if (!open) return;
    getRecentWorkspaces()
      .then((all) => setRecents(usableSpaces(all)))
      .catch(() => setRecents([]));
  }, [open]);

  const pick = async (path: string) => {
    abandonBrowse();
    setError("");
    setBusy(true);
    try {
      const failure = await onPick(path);
      if (failure) setError(failure);
      else close();
    } finally {
      setBusy(false);
    }
  };

  // The native picker: on the desktop it is the Tauri dialog, in a browser it asks the local
  // sidecar to open it. Either way the user gets real absolute paths — a browser file input
  // cannot supply a folder path, which is the whole reason this goes through the app.
  const browse = async () => {
    if (busy || browseRequest.current) return;
    const request = { abandoned: false };
    browseRequest.current = request;
    setBrowsing(true);
    setError("");
    const picked = await chooseFolder(true).catch(() => {
      if (browseRequest.current === request && !request.abandoned) setError(t("composer.spacePickerFailed"));
      return null;
    });
    if (browseRequest.current !== request) return;
    browseRequest.current = null;
    setBrowsing(false);
    if (picked && !request.abandoned) await pick(picked);
  };

  return (
    <div className="relative" onKeyDownCapture={event=>{if(open&&event.key==="Escape"){event.preventDefault();event.stopPropagation();close();}}} onBlur={event=>{if(event.relatedTarget&&!event.currentTarget.contains(event.relatedTarget as Node))dismiss();}}>
      <button ref={trigger}
        className="composer-setting-trigger inline-flex items-center gap-1 px-2 py-1 rounded-lg text-caption text-muted hover:text-ink hover:bg-paper max-w-[240px] min-w-0"
        onClick={event => {event.currentTarget.focus({preventScroll:true}); if (open) dismiss(); else setOpen(true);}}
        aria-haspopup={folderPath === null ? "menu" : "dialog"}
        aria-expanded={open}
        aria-label={t("composer.spaceLabel", { space: label })}
        title={t("composer.spaceLabel", { space: label })}
        data-testid="space-menu"
      >
        {compact === "icon" ? (
          <Icon name="folder" size={14} className="shrink-0" />
        ) : (
          // The VALUE is the same string at both steps — only the "空间：" field prefix drops.
          <span className="truncate">
            {compact === "label" ? label : t("composer.spaceLabel", { space: label })}
          </span>
        )}
        {repo && compact !== "icon" && (
          <span
            className="px-1.5 rounded-full border border-line text-faint shrink-0"
            data-testid="space-repo"
          >
            {t("composer.spaceRepo")}
          </span>
        )}
        <Icon name="chevronDown" size={11} className="text-faint shrink-0" />
      </button>
      {open && (
        <>
          <div className="fixed inset-0 z-30" data-testid="space-menu-backdrop" onClick={close} />
          <div
            style={menuRoom}
            className="absolute z-40 bottom-full mb-1 left-0 w-[300px] rounded-xl border border-line bg-panel shadow-2xl p-1.5"
            role={folderPath === null ? "menu" : "dialog"}
            aria-label={folderPath === null ? undefined : t("tasks.createWorkspacePath")}
            data-testid="space-popover"
          >
            {folderPath !== null ? (
              <form className="p-t2" onSubmit={event => { event.preventDefault(); if (!busy && folderPath.trim()) void pick(folderPath); }}>
                <label className="block text-caption text-muted">
                  {t("tasks.createWorkspacePath")}
                  <input type="text" autoFocus spellCheck={false} value={folderPath}
                    className="mt-t1 w-full rounded-lg border border-line bg-paper px-t2 py-t1 text-ink"
                    placeholder={t("access.folderPathPlaceholder")}
                    onChange={event => setFolderPath(event.target.value)} data-testid="space-folder-path" />
                </label>
                <div className="mt-t2 flex justify-end gap-t2">
                  <button type="button" className="btn" disabled={busy} onClick={close}>{t("common.cancel")}</button>
                  <button type="submit" className="btn primary" disabled={busy || !folderPath.trim()}>{t("access.gateOpen")}</button>
                </div>
              </form>
            ) : <>
            <button
              type="button"
              className="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-left text-caption text-ink hover:bg-paper"
              disabled={busy || browsing}
              onClick={() => void browse()}
              data-testid="space-choose-folder"
            >
              <Icon name="folder" size={14} className="shrink-0 text-muted" />
              {t("composer.spaceChoose")}
            </button>
            <button type="button" className="w-full px-2.5 py-1.5 rounded-lg text-left text-caption text-ink hover:bg-paper"
              disabled={busy} onClick={() => { abandonBrowse(); setError(""); setFolderPath(""); }} data-testid="space-enter-path">
              {t("tasks.createWorkspacePath")}
            </button>
            <div className="mt-1 px-2.5 py-1 text-caption uppercase tracking-[0.06em] text-faint">
              {t("composer.spaceRecent")}
            </div>
            {recents.length === 0 ? (
              <div className="px-2.5 pb-1.5 text-caption text-faint" data-testid="space-recent-empty">
                {t("composer.spaceRecentEmpty")}
              </div>
            ) : (
              recents.map((w) => (
                <button
                  key={w.path}
                  className="w-full flex flex-col items-start px-2.5 py-1.5 rounded-lg text-left hover:bg-paper"
                  disabled={busy}
                  onClick={() => void pick(w.path)}
                  title={w.path}
                  data-testid="space-recent"
                >
                  <span className="text-caption text-ink truncate w-full">{w.name}</span>
                  <span className="text-caption text-faint truncate w-full">{w.path}</span>
                </button>
              ))
            )}
            </>}
            {error && (
              <div className="mt-1 px-2.5 pb-1 text-caption text-danger" role="alert">
                {error}
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}

// The composer's Mode menu (§22): a quiet "Mode ⌄" chip opening the five permission options with
// the current one marked, plus — when the session supports it — the "Send approvals to Inbox"
// toggle at the bottom (the old standalone InboxControl, folded in).
function ModeMenu({
  mode,
  disabled = false,
  onModeChange,
  pending,
  unattended,
  onUnattendedChange,
  prefixed,
  compact = "full",
}: {
  mode: string;
  disabled?: boolean;
  onModeChange: (mode: string) => void;
  pending?: boolean;
  unattended?: boolean;
  onUnattendedChange?: (on: boolean) => void;
  // First-screen footer form (D4): "权限：每步先问我 ⌄" instead of the bare chip. Same menu,
  // same options, same handler — only the label reads as a labelled picker.
  prefixed?: boolean;
  // Step 14 (D26): the row's degradation step. `icon` draws the shield alone; the chosen mode is
  // still the accessible name and the tooltip, so nothing is hidden from a screen reader or a
  // hovering user — only from the 12px-wide budget the row no longer has.
  compact?: ComposerWidth;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  useEffect(() => { if (disabled) setOpen(false); }, [disabled]);
  const shown = open && !disabled;
  const trigger=useRef<HTMLButtonElement>(null);
  const menuRoom=useComposerMenuRoom(shown,trigger,260);
  useComposerMenuEscape(shown,trigger,()=>{setOpen(false);trigger.current?.focus();});
  const current = PERMISSION_OPTIONS.find((o) => o.value === mode);
  const label = current ? t(current.labelKey) : mode;
  return (
    <div className="relative" onKeyDownCapture={event=>{if(shown&&event.key==="Escape"){event.preventDefault();event.stopPropagation();setOpen(false);trigger.current?.focus();}}}
      onBlur={event=>{if(event.relatedTarget&&!event.currentTarget.contains(event.relatedTarget as Node))setOpen(false);}}>
      {/* Borderless, and it names the CHOSEN mode (owner ask 2026-07-11, competitor composer
          comparison): "Ask for approval ⌄" not a generic "Mode ⌄" pill. aria-label stays
          "Mode" so the accessible name is stable across mode changes. */}
      <button ref={trigger}
        disabled={disabled}
        className="composer-setting-trigger inline-flex items-center gap-1 px-2 py-1 rounded-lg text-caption text-muted hover:text-ink hover:bg-paper max-w-[240px] min-w-0"
        onClick={event => {event.currentTarget.focus({preventScroll:true});setOpen((v) => !v);}}
        aria-haspopup="menu"
        aria-expanded={shown}
        aria-label={t("composer.mode")}
        title={
          t("composer.modeTitle", { mode: label }) +
          (unattended ? t("composer.modeInboxSuffix") : "")
        }
        data-testid="permission-menu"
      >
        {compact === "icon" ? (
          <Icon name="shield" size={14} className="shrink-0" />
        ) : (
          <span className="truncate">
            {prefixed ? t("composer.permissionLabel", { mode: label }) : label}
          </span>
        )}
        <Icon name="chevronDown" size={11} className="text-faint shrink-0" />
      </button>
      {shown && (
        <>
          <div className="fixed inset-0 z-30" onClick={() => setOpen(false)} />
          <div
            style={menuRoom}
            className="absolute z-40 bottom-full mb-1 left-0 w-[260px] rounded-xl border border-line bg-panel shadow-2xl p-1.5"
            role="menu"
            data-testid="mode-menu"
          >
            {PERMISSION_OPTIONS.map((o) => (
              <button
                key={o.value}
                disabled={disabled || pending}
                className="w-full flex flex-col items-start px-2.5 py-1.5 rounded-lg text-left hover:bg-paper"
                onClick={() => {
                  onModeChange(o.value);
                  setOpen(false);
                }}
              >
                <span
                  className={
                    "text-[13px] " + (o.value === mode ? "font-medium text-accent" : "text-ink")
                  }
                >
                  {t(o.labelKey)}
                  {o.value === mode && <span className="ml-1.5">✓</span>}
                </span>
                <span className="text-[11px] text-faint leading-snug">{t(o.descKey)}</span>
              </button>
            ))}
            {onUnattendedChange && (
              <>
                <div className="my-1 border-t border-line" />
                <div className="flex items-center gap-2 px-2.5 py-1.5">
                  <span className="flex-1 min-w-0">
                    <span className="block text-[13px] text-ink">{t("composer.sendApprovals")}</span>
                    <span className="block text-[11px] text-faint leading-snug">
                      {t("composer.sendApprovalsHelp")}
                    </span>
                  </span>
                  <Toggle
                    disabled={disabled}
                    checked={!!unattended}
                    onChange={onUnattendedChange}
                    title={t("composer.sendApprovals")}
                  />
                </div>
              </>
            )}
          </div>
        </>
      )}
    </div>
  );
}

// A row in the "+" attach menu.
function attachItem(icon: "image" | "file" | "fileCode" | "branch", label: string, onClick: () => void) {
  return (
    <button
      className="w-full flex items-center gap-2.5 px-3 py-1.5 text-[13px] text-left hover:bg-paper"
      onClick={onClick}
    >
      <Icon name={icon} size={15} className="shrink-0 text-muted" /> {label}
    </button>
  );
}

function AttachChip({ a, onRemove }: { a: Attachment; onRemove: () => void }) {
  const { t } = useTranslation();
  return (
    <div className={"attach-chip" + (a.kind === "image" ? " img" : "")}>
      {a.kind === "image" ? (
        <img src={a.data_url} alt={a.name} />
      ) : (
        <>
          <Icon name="file" size={13} />
          <span className="attach-name">{a.name}</span>
        </>
      )}
      <button className="attach-x min-h-6 min-w-6" onClick={onRemove} title={t("common.remove")} aria-label={t("composer.removeAttachment", { name: a.name })}>
        ✕
      </button>
    </div>
  );
}

const composerEscapeMenus: HTMLButtonElement[] = [];

/** WebKit mouse/AX clicks may leave focus on HTML or the draft, even with every item disabled.
 * Local handlers still own focused menu keys; this bubble fallback handles only the latest
 * visible Composer menu and yields to other dialogs, inert ancestors and consumed events. */
function useComposerMenuEscape(open:boolean,trigger:RefObject<HTMLButtonElement>,dismiss:()=>void){
  const dismissRef=useRef(dismiss);dismissRef.current=dismiss;
  useEffect(()=>{
    const anchor=trigger.current;if(!open||!anchor)return;
    composerEscapeMenus.push(anchor);
    const unavailable=(element:HTMLElement)=>{
      for(let node:HTMLElement|null=element;node;node=node.parentElement){
        if(node.hidden||node.inert||node.getAttribute("aria-hidden")==="true")return true;
        const style=getComputedStyle(node);if(style.display==="none"||style.visibility==="hidden")return true;
      }
      return false;
    };
    const key=(event:KeyboardEvent)=>{
      if(event.key!=="Escape"||event.defaultPrevented||event.isComposing||composerEscapeMenus[composerEscapeMenus.length-1]!==anchor||!anchor.isConnected||unavailable(anchor))return;
      const scope=anchor.closest(".composer-wrap, .assistant-session-settings");
      const target=event.target;
      if(target!==document&&target!==document.body&&target!==document.documentElement&&!(target instanceof Node&&scope?.contains(target)))return;
      // A modal owns even an unfocused body key; never pull focus out of its sheet.
      if([...document.querySelectorAll<HTMLElement>('[aria-modal="true"], dialog[open]')].some(dialog=>!unavailable(dialog)&&!dialog.contains(anchor)))return;
      event.preventDefault();event.stopPropagation();dismissRef.current();
    };
    document.addEventListener("keydown",key);
    return()=>{document.removeEventListener("keydown",key);const index=composerEscapeMenus.lastIndexOf(anchor);if(index>=0)composerEscapeMenus.splice(index,1);};
  },[open,trigger]);
}

/** Keep the existing upward menus within their visible conversation column. */
function useComposerMenuRoom(open:boolean,trigger:RefObject<HTMLButtonElement>,width:number,align:"left"|"right"="left"){
  const [room,setRoom]=useState<{maxHeight?:number;maxWidth?:number;transform?:string}>({});
  useLayoutEffect(()=>{
    if(!open)return;
    const measure=()=>{
      const anchor=trigger.current;if(!anchor)return;
      const column=anchor.closest(".main-chat")?.getBoundingClientRect(),box=anchor.getBoundingClientRect();
      const safeTop=Math.max(8,(column?.top||0)+48);
      const left=Math.max(8,(column?.left||0)+8),right=Math.min(window.innerWidth-8,(column?.right||window.innerWidth)-8);
      const maxWidth=Math.min(width,Math.max(44,right-left));
      const initialLeft=align==="right"?box.right-maxWidth:box.left;
      const visibleLeft=Math.max(left,Math.min(initialLeft,right-maxWidth));
      const next={maxHeight:Math.max(44,box.top-safeTop-6),maxWidth,transform:`translateX(${visibleLeft-initialLeft}px)`};
      setRoom(current=>current.maxHeight===next.maxHeight&&current.maxWidth===next.maxWidth&&current.transform===next.transform?current:next);
    };
    measure();window.addEventListener("resize",measure);window.addEventListener("scroll",measure,true);
    const column=trigger.current?.closest(".main-chat");
    const observer=typeof ResizeObserver==="undefined"?undefined:new ResizeObserver(measure);
    if(column)observer?.observe(column);
    return()=>{observer?.disconnect();window.removeEventListener("resize",measure);window.removeEventListener("scroll",measure,true);};
  },[open,trigger,width,align]);
  return {...room,overflowY:"auto" as const};
}
