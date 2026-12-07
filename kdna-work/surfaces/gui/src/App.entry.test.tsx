import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { conversationVoiceOwner } from "./dictationDraft";
import * as assistantHooks from "./useSuperAssistant";
import { App, readAbandonOutbox } from "./App";
import i18n, { initI18n } from "./i18n";
import { INBOX_CHANGED, PROJECTS_CHANGED, WALL_CHANGED, WALL_RECHECK, PERSONAS_CHANGED, ASSISTANT_CONTEXT_CHANGED, SESSIONS_CHANGED, type SessionHistory, type WallStatus } from "./api";

// Step 4 (D13): the @ 引用材料 / 调用工具 hints moved INTO the placeholder, so the first screen's
// placeholder is the surface's example task plus that suffix (the footer under the box is now
// exactly the two pickers). Composer composes it — this mirror keeps the entry tests honest.
const firstScreenPlaceholder = (taskKey: string) =>
  i18n.t(taskKey) +
  i18n.t("composer.placeholderHints", {
    mention: i18n.t("composer.hintMention"),
    slash: i18n.t("composer.hintSlash"),
  });

const readerTask = {
  asset: { path: "writing-from-notes.kdna", name: "Writing from notes" },
  options: {
    assetId: "asset:notice", assetVersion: "1.0.1", judgmentIds: ["judgment:notice"], focusTitle: "Cancellation notice",
    assetEntry: {
      asset_id: "asset:notice", version: "1.0.1", title: "Writing from notes", source: "local",
      summary: "", domain: "", language: "", keywords: [], state: "enabled",
    },
  },
};

// Keep App and Composer real; isolate startup orchestration from unrelated surfaces/native APIs.
const api = vi.hoisted(() => ({
  health: vi.fn(), settings: vi.fn(), inbox: vi.fn(), unattended: vi.fn(), wall: vi.fn(), wallRefresh: vi.fn(), sessions:vi.fn(), recents:vi.fn(), events:vi.fn(),
  verifiedWallCompletion: null as WallStatus | null, pausedBrandFinale: false,
  messages: vi.fn(), history: vi.fn(), memberConversation: vi.fn(), personas: vi.fn(), dictation: vi.fn(),
  send: vi.fn(), openWorkspace: vi.fn(), saveSurfaces: vi.fn(), saved: [] as any[], realTranscript: false, observeTranscript: false, realSidebar: false, assistantSession: false as boolean | string,
  realRail: false, realKdnaPanel: false, showReaderStart: false, realMarkdown:false, readArtifact:vi.fn(),
  preview:vi.fn(),stopPreview:vi.fn(),observePreview:false,previewFrames:[] as {sessionId:string;url?:string}[],
  /** 人机问答链（2026-09-27）：这一组要**真的**渲染那张待回应卡（"问→答"那一跳的卡本体）。 */
  realInboxCard: false, realInboxView: false,
  resolveInboxItem: vi.fn(), respondQuestion: vi.fn(),
  continueProject: vi.fn(),
  runProjectTask: vi.fn(),
  sockets: [] as { id: string; agent:string; workspace: string; callbacks: any; close: ReturnType<typeof vi.fn>;
                   interrupt: ReturnType<typeof vi.fn> }[],
}));
vi.mock("./api", async (original) => ({
  ...await original<any>(), getHealth: api.health, getSettings: api.settings,
  getInbox: api.inbox, getUnattended: api.unattended, wallStatus: api.wall, wallRefresh: api.wallRefresh,
  resolveInboxItem: api.resolveInboxItem,
  getSessions: api.sessions, getRecentWorkspaces: api.recents, getSessionHistory: api.history,
  readArtifact:api.readArtifact, openMemberConversation: api.memberConversation, getSessionMessages: api.messages, getArtifacts: async () => [], getPersonas: api.personas,
  openWorkspace: api.openWorkspace, setSurfaces: api.saveSurfaces, isAssistantSession: (id: string) => typeof api.assistantSession === "string" ? api.assistantSession === id : api.assistantSession,
  sessionSkills: async () => [], connectEvents: api.events,
  getAssistantProjectUpdates: async () => [],
  getSessionPreview:api.preview,stopSessionPreview:api.stopPreview,
  continueProject: api.continueProject,
  runProjectTask: api.runProjectTask,
  Session: class {
    close = vi.fn(); userMessage = api.send; interrupt = vi.fn(); respondQuestion = api.respondQuestion;
    constructor(public id: string, public workspace: string, public agent: string, public callbacks: any) { api.sockets.push(this); }
  },
}));
vi.mock("./tauri", async (original) => ({
  ...await original<any>(), isTauri: () => true, platformOS: () => "macos", getDictationStatus: api.dictation,
  // The native folder picker: the D11 cases drive the space picker through it.
  chooseFolder: async () => "/tmp/kdna-space",
}));
vi.mock("./components/BrandMark", async original => ({ ...await original<typeof import("./components/BrandMark")>(),
  BrandMark: ({ mode, onComplete }: any) => {
    useEffect(() => { if (mode === "finish" && !api.pausedBrandFinale) onComplete?.(); }, [mode]);
    return mode === "finish" && api.pausedBrandFinale ? <span data-testid="paused-boot-finale"/> : null;
  },
}));
vi.mock("./components/Sidebar", async (original) => {
  const actual = await original<typeof import("./components/Sidebar")>();
  return { ...actual, Sidebar: (props: React.ComponentProps<typeof actual.Sidebar>) => api.realSidebar
    ? <actual.Sidebar {...props} /> : <button onClick={() => props.onNewProject(props.agent)}>change folder</button> };
});
vi.mock("./components/FolderGate", () => ({ FolderGate: ({ onChoose, onCancel }: any) => <div role="dialog" aria-label="folder">
  <button onClick={() => onChoose("/test/workspace")}>choose folder</button>
  {onCancel && <button onClick={onCancel}>cancel folder</button>}
</div> }));
vi.mock("./components/Onboarding", () => ({ Onboarding: ({ onDone }: any) => <div role="dialog" aria-label="setup"><button onClick={() => onDone()}>skip setup</button></div> }));
vi.mock("./components/LoginWall", () => ({ LoginWall: ({ onEntered, onRescueEntered }: {onEntered: (status: WallStatus) => void; onRescueEntered?: () => void}) =>
  <div role="dialog" aria-label="login"><button onClick={async () => {
    const status = api.verifiedWallCompletion ?? await api.wall();
    onEntered(status);
  }}>finish login</button><button onClick={onRescueEntered}>enter local asset rescue</button></div>,
}));
vi.mock("./components/Transcript", async (original) => {
  const actual = await original<typeof import("./components/Transcript")>();
  return { ...actual, Transcript: (props: React.ComponentProps<typeof actual.Transcript>) =>
    api.realTranscript ? <actual.Transcript {...props} /> : <>
      {api.observeTranscript && <div data-testid="observed-transcript">{JSON.stringify(props.items)}</div>}
      {props.workProgress?.overview}
    </> };
});
vi.mock("./components/Markdown", async (original) => {
  const actual = await original<typeof import("./components/Markdown")>();
  // Only the renderer is stubbed; the module's `OPEN_ARTIFACT_EVENT` channel stays real because
  // the (real) right rail and the artifact rows speak through it.
  return { ...actual, Markdown: (props:any) => api.realMarkdown?<actual.Markdown {...props}/>:null };
});
vi.mock("./components/SearchModal", () => ({ SearchModal: () => null }));
// Step 10 (D20) took the mode control off the first screen and into the rail, so this stub has
// nothing of the intro to render any more: these entry tests only assert startup orchestration,
// and the rail's own switch is covered by Sidebar.test.tsx and the rail gates.
vi.mock("./components/SessionIntro", () => ({ SessionIntro: () => null }));
vi.mock("./components/CreateKdnaModal", () => ({ CreateKdnaModal: () => null }));
vi.mock("./components/ScheduledView", () => ({ ScheduledView: () => null }));
vi.mock("./components/RightRail", async (original) => {
  const actual = await original<typeof import("./components/RightRail")>();
  return { ...actual, RightRail: (props: React.ComponentProps<typeof actual.RightRail>) => {
    if(api.observePreview)api.previewFrames.push({sessionId:props.sessionId,url:props.localPreview?.url});
    return api.realRail ? <actual.RightRail {...props} /> : null;
  } };
});
vi.mock("./components/IntegrationsView", async original => ({
  ...await original<typeof import("./components/IntegrationsView")>(),
  IntegrationsView: () => <div data-testid="entry-page-connectors" />,
}));
vi.mock("./components/KdnaPanel", async (original) => {
  const actual = await original<typeof import("./components/KdnaPanel")>();
  return { ...actual, KdnaPanel: (props: React.ComponentProps<typeof actual.KdnaPanel>) => {
    if (api.showReaderStart && props.active && props.onStartTask) {
      return <button onClick={() => props.onStartTask?.(readerTask.asset, readerTask.options)}>Start reader task</button>;
    }
    return api.realKdnaPanel ? <actual.KdnaPanel {...props} /> : null;
  } };
});
vi.mock("./components/SettingsView", () => ({ SettingsView: ({ returnAction }: { returnAction?: { label: string; onReturn: () => void } }) => <div data-testid="entry-page-settings">{returnAction && <button onClick={returnAction.onReturn}>{returnAction.label}</button>}</div> }));
vi.mock("./components/PersonaView", () => ({ PersonaView: () => null }));
vi.mock("./components/AuditView", () => ({ AuditView: () => null }));
vi.mock("./components/InboxView", async original => {
  const actual = await original<typeof import("./components/InboxView")>();
  return { ...actual, InboxView: (props: React.ComponentProps<typeof actual.InboxView>) =>
    api.realInboxView ? <actual.InboxView {...props} /> : null };
});
vi.mock("./components/GoalsView", () => ({ GoalsView: () => <div data-testid="entry-page-goals" /> }));
vi.mock("./components/UpdateBanner", () => ({ UpdateBanner: () => null }));
vi.mock("./components/ApprovalCard", async original => {
  const actual = await original<typeof import("./components/ApprovalCard")>();
  return { ...actual, ApprovalCard: (props: React.ComponentProps<typeof actual.ApprovalCard>) =>
    api.realInboxView ? <actual.ApprovalCard {...props} /> : null };
});
vi.mock("./components/DirectoryRequestCard", () => ({ DirectoryRequestCard: () => null }));
vi.mock("./components/PlanCard", () => ({ PlanCard: () => null }));
vi.mock("./components/WorkspaceTrustPrompt", () => ({ WorkspaceTrustPrompt: () => null }));
vi.mock("./components/InboxItemCard", async (original) => {
  const actual = await original<typeof import("./components/InboxItemCard")>();
  return { ...actual, InboxItemCard: (props: React.ComponentProps<typeof actual.InboxItemCard>) =>
    api.realInboxCard ? <actual.InboxItemCard {...props} /> : null };
});

initI18n();
const health = { model: "test:model", default_workspace: null };
const settings = { models: ["test:model"], model_ready: true, onboarded: true };
const originalScrollTo = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "scrollTo");
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}
function lastItem<T>(items: readonly T[]): T | undefined {
  return items[items.length - 1];
}
beforeEach(async () => {
  vi.resetAllMocks(); localStorage.clear(); api.sockets = []; api.saved = []; api.realTranscript = false; api.observeTranscript = false; api.assistantSession = false; api.realSidebar = false; api.realRail = false; api.realKdnaPanel = false; api.realMarkdown=false;api.realInboxCard = false;
  api.realInboxView = false;
  api.showReaderStart = false;
  await i18n.changeLanguage("en");
  api.health.mockResolvedValue(health); api.settings.mockResolvedValue(settings);
  api.sessions.mockImplementation(async()=>api.saved); api.recents.mockResolvedValue([]); api.events.mockImplementation(()=>vi.fn());
  api.memberConversation.mockImplementation(async (p:string,m:string)=>{
    const response=await fetch(`http://test/v1/projects/${p}`);const detail=await response.json();
    const member=detail.members?.find((row:any)=>row.id===m);
    return {ok:true,project_id:p,member_id:m,session_id:member?.conversation_session_id||`${p}#${m}#conversation`,workspace:detail.project?.workspace||"",agent:"cowork",created:!member?.conversation_session_id};
  });
  api.readArtifact.mockImplementation(async (_sid:string,path:string)=>({ok:true,path,kind:"text",content:"file bytes"}));
  api.messages.mockResolvedValue([]); api.personas.mockResolvedValue([]); api.dictation.mockResolvedValue(null);
  api.saveSurfaces.mockResolvedValue({ ok: true, surfaces: { cowork: true, chat: false, code: true } });
  api.history.mockImplementation(() => new Promise<SessionHistory>(() => {}));
  api.observePreview=false;api.previewFrames=[];
  api.preview.mockResolvedValue({available:true,port:null,running:false,url:null});api.stopPreview.mockResolvedValue({ok:true});
  api.inbox.mockResolvedValue([]); api.unattended.mockResolvedValue(false);
  api.wall.mockResolvedValue({ enabled: true, signed_in: true });
  api.wallRefresh.mockResolvedValue({ ok: true });
  api.verifiedWallCompletion = null; api.pausedBrandFinale = false;
  vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new Error("test forbids network"))));
  Object.defineProperty(HTMLElement.prototype, "scrollTo", { configurable: true, value: vi.fn() });
  vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })));
});
afterEach(() => {
  // Uninstall fake timers while their own functions still carry the restore metadata.
  // Restoring an interval spy first makes the timer uninstall delete the real function.
  cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals();
  if (originalScrollTo) Object.defineProperty(HTMLElement.prototype, "scrollTo", originalScrollTo);
  else delete (HTMLElement.prototype as any).scrollTo;
});
async function enter() {
  render(<App />);
  // D1 (owner decision 2026-09-16): a Cowork first screen is not gated, so entry is now
  // "the session connects" — the folder dialog belongs to the project-scoped Code persona.
  // Reaching the socket is the post-boot landmark; the first screen must NOT ask for a folder.
  await waitFor(() => expect(api.sockets.length).toBeGreaterThan(0));
  expect(screen.queryByRole("dialog", { name: "folder" })).toBeNull();
  // Flush the mocked splash finale before the test starts driving the live view.
  await act(async () => {});
}
async function ready(mode = "interactive") {
  const socket = api.sockets[api.sockets.length - 1]!;
  await act(async () => socket.callbacks.onEvent({ type: "ready", data: { session_id: socket.id, mode, snapshot: {messages:[],running:false}, accepted_client_message_ids:[] } }));
}
async function announce(name: string) { await act(async () => { window.dispatchEvent(new Event(name)); }); }

describe("live session cost limits", () => {
  const limitRequests = () => vi.mocked(fetch).mock.calls
    .map(([url]) => new URL(String(url), "http://test").pathname)
    .filter(path => path.endsWith("/limits"));
  const limitsPath = (sid: string) => `/v1/sessions/${sid}/limits`;

  it("reads cost limits once after the backend opens the selected conversation", async () => {
    await enter();
    const socket = api.sockets[api.sockets.length - 1]!;
    expect(limitRequests()).toEqual([]);
    await act(async () => socket.callbacks.onEvent({ type: "ready", data: {
      session_id: socket.id, mode: "interactive",
    } }));
    expect(limitRequests()).toEqual([]);
    await ready();
    await ready();
    expect(limitRequests()).toEqual([limitsPath(socket.id)]);
  });

  it("waits for a matching live snapshot even if stale history returned successfully", async () => {
    const sid = "stale-history";
    api.saved = [{ session_id: sid, agent: "cowork", workspace: "/test/stale", updated_at: "2026-11-29" }];
    await enter();
    expect(api.messages).toHaveBeenCalledWith(sid);
    const socket = api.sockets[api.sockets.length - 1]!;
    expect(socket.id).toBe(sid);
    await act(async () => socket.callbacks.onEvent({ type: "ready", data: {
      session_id: "other-session", mode: "interactive", snapshot: { messages: [], running: false },
    } }));
    expect(limitRequests()).toEqual([]);
    await ready();
    expect(limitRequests()).toEqual([limitsPath(sid)]);
  });

  it("requires a fresh live snapshot after switching conversations", async () => {
    api.realSidebar = true;
    api.saved = [
      { session_id: "limit-source", title: "Limit source", workspace: "/test/source", agent: "cowork", updated_at: "2026-11-29", messages: 1 },
      { session_id: "limit-target", title: "Limit destination", workspace: "/test/target", agent: "cowork", updated_at: "2026-11-28", messages: 1 },
    ];
    await enter();
    await ready();
    fireEvent.click(await screen.findByText("Limit destination"));
    await waitFor(() => expect(api.sockets[api.sockets.length - 1]?.id).toBe("limit-target"));
    expect(api.messages).toHaveBeenCalledWith("limit-target");
    expect(limitRequests()).toEqual([limitsPath("limit-source")]);
    await ready();
    expect(limitRequests()).toEqual([limitsPath("limit-source"), limitsPath("limit-target")]);
  });

  it("ignores a delayed request from the prior account even when the session id is unchanged", async () => {
    const identity = { id: `sa-${"c".repeat(32)}`, name: "Test assistant", created_at: 1, updated_at: 1 };
    let context = "cost-account-a";
    vi.spyOn(assistantHooks, "useSuperAssistant").mockImplementation(() => ({
      snapshot: { ok: true, authenticated: true, context, identity },
      error: false, loading: false, pending: false, save: vi.fn(), retry: vi.fn(),
    }));
    const oldResponse = deferred<Response>();
    const response = (amount: number) => ({
      ok: true, status: 200, json: async () => ({ ok: true, max_cost_usd: amount }),
    }) as Response;
    let firstRequest = true;
    vi.mocked(fetch).mockImplementation(async (url) => {
      if (!String(url).endsWith("/limits")) throw new Error("test forbids network");
      if (!firstRequest) return response(2.5);
      firstRequest = false;
      return oldResponse.promise;
    });

    const view = render(<App />);
    await waitFor(() => expect(api.sockets.length).toBeGreaterThan(0));
    const first = api.sockets[api.sockets.length - 1]!;
    await ready();
    expect(limitRequests()).toEqual([limitsPath(first.id)]);
    context = "cost-account-b";
    view.rerender(<App />);
    await waitFor(() => expect(api.sockets[api.sockets.length - 1]).not.toBe(first));
    const current = api.sockets[api.sockets.length - 1]!;
    expect(current.id).toBe(first.id);
    expect(limitRequests()).toEqual([limitsPath(first.id)]);
    await act(async () => current.callbacks.onEvent({ type: "ready", data: {
      session_id: current.id, mode: "interactive",
      snapshot: { messages: [{ role: "assistant", content: "Current account result", usage: { input: 5, output: 2 } }], running: false },
    } }));
    expect(limitRequests()).toEqual([limitsPath(first.id), limitsPath(first.id)]);
    await act(async () => oldResponse.resolve(response(99)));
    const chip = await screen.findByTestId("usage-chip");
    await waitFor(() => expect(chip.getAttribute("data-turn-cost-limit")).toBe("2.5"));
  });
});

describe("conversation refresh after turn rewind", () => {
  it.each(["stay", "switch", "new-snapshot"] as const)("applies rewound history to its own conversation only (%s)", async navigation => {
    const a = "rewind-A";
    const b = "rewind-B";
    const firstRound = [{ role: "assistant", content: "Source A first round" }];
    const secondRound = [...firstRound, { role: "assistant", content: "Source A second round" }];
    const otherHistory = [{ role: "assistant", content: "Selected B history" }];
    const newSnapshot = [...firstRound, { role: "assistant", content: "Newer socket history" }];
    const rewindRead = deferred<typeof firstRound>();
    const rewindReadStarted = vi.fn();
    let rewound = false;

    api.realSidebar = true;
    api.realRail = true;
    api.observeTranscript = true;
    api.settings.mockResolvedValue({ ...settings, nav_layout: "flat" });
    api.saved = [
      { session_id: a, title: "Rewind source A", workspace: "/rewind/a", agent: "cowork", updated_at: "2026-11-30T08:00:00Z", messages: 2 },
      { session_id: b, title: "Rewind source B", workspace: "/rewind/b", agent: "cowork", updated_at: "2026-11-29T08:00:00Z", messages: 1 },
    ];
    localStorage.setItem("coworker:rail-open:v1", "1");
    localStorage.setItem(`openwork-rail-tabs:session:${a}`, JSON.stringify({ tabs: ["review"], active: "review" }));
    api.messages.mockImplementation(async id => {
      if (id === a && rewound) {
        rewindReadStarted();
        return rewindRead.promise;
      }
      return id === a ? secondRound : otherHistory;
    });
    vi.stubGlobal("fetch", vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(url), "http://test").pathname;
      if (path.endsWith("/changes")) {
        return Response.json({
          ok: true, scope: "last_turn", turn_checkpoint_id: "round-two", can_restore: true,
          can_restore_conversation: true, files: [{ rel_path: "report.md", change_kind: "modified" }],
        });
      }
      if (path === "/v1/recovery/turn-checkpoints/round-two/rewind") {
        expect(JSON.parse(String(init?.body)).restore_mode).toBe("files_and_conversation");
        rewound = true;
        return Response.json({ ok: true, restore_mode: "files_and_conversation", conversation_truncated: true });
      }
      if (init?.method && init.method !== "GET") throw new Error("unrelated mutation forbidden");
      return Response.json({ ok: true, projects: [], items: [], checkpoints: [] });
    }));

    await enter();
    const socket = api.sockets[api.sockets.length - 1]!;
    expect(socket.id).toBe(a);
    await act(async () => socket.callbacks.onEvent({ type: "ready", data: {
      session_id: a, mode: "interactive", snapshot: { messages: secondRound, running: false },
    } }));
    const transcript = () => screen.getByTestId("observed-transcript").textContent;
    expect(transcript()).toContain("Source A second round");
    fireEvent.click(await screen.findByTestId("turn-changes-restore-both"));
    fireEvent.click(screen.getByTestId("turn-changes-restore-confirm-btn"));
    await waitFor(() => expect(rewindReadStarted).toHaveBeenCalledTimes(1));

    if (navigation === "switch") {
      fireEvent.click(screen.getByText("Rewind source B"));
      await waitFor(() => expect(transcript()).toContain("Selected B history"));
    } else if (navigation === "new-snapshot") {
      await act(async () => socket.callbacks.onEvent({ type: "ready", data: {
        session_id: a, mode: "interactive", snapshot: { messages: newSnapshot, running: false },
      } }));
    }
    await act(async () => rewindRead.resolve(firstRound));

    const expected = { stay: "Source A first round", switch: "Selected B history", "new-snapshot": "Newer socket history" };
    expect(transcript()).toContain(expected[navigation]);
    expect(transcript()).not.toContain("Source A second round");
    if (navigation === "switch") expect(transcript()).not.toContain("Source A first round");
  });
});

it("starts a fresh task from a reader judgment when the prior conversation has already run", async () => {
  const original = "work-already-sent";
  const history = [{ role: "user", content: "Earlier request" }, { role: "assistant", content: "Earlier result" }];
  api.realSidebar = true;
  api.showReaderStart = true;
  api.saved = [{ session_id: original, title: "Earlier work", workspace: "/work/earlier", agent: "cowork",
    updated_at: "2026-11-29", messages: 2 }];
  api.messages.mockResolvedValue(history);
  await enter();
  const previous = api.sockets[api.sockets.length - 1]!;
  expect(previous.id).toBe(original);
  await act(async () => previous.callbacks.onEvent({ type: "ready", data: {
    session_id: original, mode: "interactive", work_judgment_available: true, snapshot: { messages: history, running: false },
  } }));
  fireEvent.click(screen.getByTestId("rail-mode-kdna"));
  fireEvent.click(await screen.findByRole("button", { name: "Start reader task" }));

  const task = api.sockets[api.sockets.length - 1]!;
  expect(task.id).not.toBe(original);
  await act(async () => task.callbacks.onEvent({ type: "ready", data: {
    session_id: task.id, workspace: "/work/new", mode: "interactive", work_judgment_available: true,
    snapshot: { messages: [], running: false }, accepted_client_message_ids: [],
  } }));
  const textbox = screen.getByRole("textbox");
  expect((textbox as HTMLTextAreaElement).value).toContain(readerTask.options.focusTitle);
  const summary = screen.getByTestId("work-judgment-read");
  expect(summary.textContent).toContain("Selected");
  expect(summary.textContent).toContain(readerTask.asset.name);
  expect(summary.textContent).toContain(readerTask.options.assetVersion);
  expect(summary.textContent).toContain(readerTask.options.focusTitle);
  expect(document.getElementById(summary.getAttribute("aria-describedby") ?? "")?.textContent)
    .toBe(readerTask.options.focusTitle);
  expect(screen.queryByTestId("task-judgment-read-scope")).toBeNull();
  expect(api.send).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  expect(api.send).toHaveBeenCalledOnce();
  expect(api.send.mock.calls[0][5]).toEqual({
    asset_id: readerTask.options.assetId, asset_version: readerTask.options.assetVersion,
    judgment_ids: readerTask.options.judgmentIds,
  });
});

it("keeps the exact Reader draft through Cancel and replaces it only after a confirmed change", async () => {
  api.realSidebar = true;
  api.showReaderStart = true;
  api.saved = [{ session_id: "reader-task-draft", title: "Unsent work", workspace: "/work/notice",
    agent: "cowork", updated_at: "2026-11-29", messages: 0 }];
  const current = readerTask.options.assetEntry;
  const other = { ...current, version: "1.0.2" };
  const original = { judgment_id: "judgment:notice", focus: "Cancellation notice" };
  const replacement = { judgment_id: "judgment:time", focus: "Last minute time change" };
  const catalogVersions: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, request?: RequestInit) => {
    const path = new URL(url).pathname;
    let body: object;
    if (path === "/v1/library/assets") body = { ok: true, assets: [other, current] };
    else if (path === "/v1/tasks") body = { ok: true, max_judgment_ids: 1 };
    else if (path === "/v1/library/native-read") {
      const { version, mode } = JSON.parse(String(request?.body));
      expect(mode).toBe("catalog");
      catalogVersions.push(version);
      body = { ok: true, catalog: [version === current.version ? original : replacement] };
    } else throw new Error("test forbids unrelated requests");
    return { ok: true, json: async () => body } as Response;
  }));
  await enter(); await ready();
  fireEvent.click(screen.getByTestId("rail-mode-kdna"));
  fireEvent.click(await screen.findByRole("button", { name: "Start reader task" }));
  const socket = api.sockets[api.sockets.length - 1]!;
  await act(async () => socket.callbacks.onEvent({ type: "ready", data: {
    session_id: socket.id, mode: "interactive", work_judgment_available: true,
    snapshot: { messages: [], running: false }, accepted_client_message_ids: [],
  } }));
  fireEvent.click(screen.getByTestId("work-judgment-panel-toggle"));
  const change = screen.getByTestId("work-judgment-choose");
  vi.spyOn(change, "getClientRects").mockReturnValue({ length: 1 } as DOMRectList);
  const summary = () => screen.getByTestId("work-judgment-read").textContent;
  const open = async () => {
    fireEvent.click(change);
    const outer = within(screen.getByRole("dialog", { name: "Select judgment assets" }));
    fireEvent.click(await outer.findByTestId(`work-multi-fine-${current.asset_id}@${current.version}`));
    const modal = within(screen.getByRole("dialog", { name: "Choose judgments" }));
    expect((await modal.findByTestId(`work-select-judgment-${original.judgment_id}`) as HTMLInputElement).checked).toBe(true);
    expect(modal.getByTestId(`work-select-asset-${current.asset_id}@${current.version}`).getAttribute("aria-pressed")).toBe("true");
    expect(modal.getByTestId(`work-select-asset-${other.asset_id}@${other.version}`).getAttribute("aria-pressed")).toBe("false");
    return modal;
  };
  const chooseReplacement = async (modal: ReturnType<typeof within>) => {
    fireEvent.click(modal.getByTestId(`work-select-asset-${other.asset_id}@${other.version}`));
    fireEvent.click(await modal.findByTestId(`work-select-judgment-${replacement.judgment_id}`));
  };

  const first = await open();
  fireEvent.click(first.getByTestId("work-judgment-confirm"));
  expect(summary()).toContain(original.focus);
  const second = await open();
  await chooseReplacement(second);
  expect(summary()).toContain(current.version);
  fireEvent.click(second.getByRole("button", { name: "Cancel" }));
  expect(summary()).toContain(original.focus);
  await waitFor(() => expect(document.activeElement).toBe(change));

  const third = await open();
  await chooseReplacement(third);
  fireEvent.click(third.getByTestId("work-judgment-confirm"));
  expect(summary()).toContain(other.version);
  expect(summary()).toContain(replacement.focus);
  expect(summary()).not.toContain(original.focus);
  expect(catalogVersions).toEqual(["1.0.1", "1.0.1", "1.0.2", "1.0.1", "1.0.2"]);
  expect(api.send).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  expect(api.send).toHaveBeenCalledOnce();
  expect(api.send.mock.calls[0][5]).toEqual({
    asset_id: other.asset_id, asset_version: other.version, judgment_ids: [replacement.judgment_id],
  });
});

describe("retained KDNA management entry", () => {
  it("opens the 3-layer Active Context rail and Judgment Asset Library cleanly without legacy activation writes, then resets at the account wall", async () => {
    api.realSidebar = true; api.realRail = true; api.realKdnaPanel = true;
    localStorage.setItem("coworker:rail-open:v1", "1");
    api.health.mockResolvedValue({ ...health, default_workspace: "/ws" });
    const writes = vi.fn();
    vi.stubGlobal("fetch", async (url: RequestInfo | URL) => {
      const path = new URL(String(url), "http://test").pathname;
      if (/\/v1\/kdna\/(?:sample\/install|inspect|validate|plan-load|load|activate|deactivate|activation\/state)$/.test(path)) writes(path);
      const data = path === "/v1/library/status" ? { ok: true, root: "/ws/.kdna", index_health: "ok", schema_version: 2, asset_count: 0, assets_dir: "/ws/.kdna/assets" }
        : path === "/v1/library/assets" || path === "/v1/library/personal/assets" ? { ok: true, assets: [] }
        : path === "/v1/super-assistant" ? { ok: true, authenticated: false, context: "local" }
        : path === "/v1/projects" ? { ok: true, projects: [], team: [], residents: [] } : { ok: true };
      return { ok: true, json: async () => data } as Response;
    });
    await enter(); await ready();
    fireEvent.click(screen.getByTestId("rail-add-view"));
    fireEvent.click(screen.getByTestId("rail-add-kdna"));
    const panel = await screen.findByTestId("active-context-panel");
    fireEvent.click(within(panel).getByTestId("rail-kdna-pick"));
    const library = await screen.findByTestId("kdna-real-library-section");
    expect(library.closest("[hidden]")).toBeNull();
    expect(writes).not.toHaveBeenCalled();

    api.wall.mockResolvedValue({ enabled: true, signed_in: false });
    await announce(WALL_CHANGED); await screen.findByRole("dialog", { name: "login" });
    api.wall.mockResolvedValue({ enabled: true, signed_in: true });
    const socketsBefore = api.sockets.length;
    fireEvent.click(screen.getByRole("button", { name: "finish login" }));
    await waitFor(() => expect(api.sockets.length).toBeGreaterThan(socketsBefore));
    await ready();
    fireEvent.click(screen.getByTestId("rail-mode-kdna"));
    const workspace = await screen.findByTestId("kdna-space");
    await waitFor(() => expect(workspace.closest("[hidden]")).toBeNull());
    expect(screen.queryByText("judgment.kdna")).toBeNull();
    expect(writes).not.toHaveBeenCalled();
  });
});

describe("historical project account entry",()=>{
  it.each([WALL_CHANGED,ASSISTANT_CONTEXT_CHANGED])("discards a pending historical detail at %s and does not reopen it in the next account",async event=>{
    api.realSidebar=true;
    let context="account-a";
    const pending=deferred<Response>(),detailReads=vi.fn();
    const row={id:"p111111111111",title:"Archived account A",goal:"Old requirement",status:"archived",scope:"project",workspace:"/archive",
      coordinator_agent_id:"",coordinator_may_add_members:false,created_at:1,updated_at:2,archived_at:3,
      members:[],archived_members:[],tasks:{},artifacts:0,needs_you:[]};
    const response=(value:unknown)=>({ok:true,json:async()=>value} as Response);
    vi.stubGlobal("fetch",async(url:RequestInfo|URL)=>{
      const path=new URL(String(url),"http://test").pathname;
      if(path===`/v1/projects/${row.id}`){detailReads(path);return pending.promise;}
      return response(path==="/v1/projects"?{ok:true,include_archived:true,team_key:"domain",projects:context==="account-a"?[row]:[],team:[],residents:[],needs_you_total:0}
        :path==="/v1/employees"?{ok:true,employees:[]}
        :path==="/v1/super-assistant"?{ok:true,authenticated:false,context}:{});
    });
    await enter();await ready();
    fireEvent.click(screen.getByTestId("nav-employees"));
    fireEvent.click(await screen.findByTestId("project-teams-summary"));
    fireEvent.click(screen.getByTestId("project-history-summary"));
    fireEvent.click(await screen.findByRole("button",{name:"Archived account A"}));
    await waitFor(()=>expect(detailReads).toHaveBeenCalledTimes(1));
    context="account-b";
    if(event===WALL_CHANGED)api.wall.mockResolvedValue({enabled:true,signed_in:false});
    await act(async()=>{window.dispatchEvent(new Event(event));window.dispatchEvent(new Event(PROJECTS_CHANGED));});
    if(event===WALL_CHANGED){
      await screen.findByRole("dialog",{name:"login"});
      api.wall.mockResolvedValue({enabled:true,signed_in:true});
      const before=api.sockets.length;fireEvent.click(screen.getByRole("button",{name:"finish login"}));
      await waitFor(()=>expect(api.sockets.length).toBeGreaterThan(before));await ready();
      fireEvent.click(screen.getByTestId("nav-employees"));
    }
    await screen.findByTestId("employee-roster");
    await act(async()=>pending.resolve(response({ok:true,assistant_managed:false,project:{...row,tasks:[],artifacts:[]},members:[],archived_members:[],tasks:{},artifacts:0,needs_you:[]})));
    expect(screen.queryByTestId("project-detail")).toBeNull();
    expect(detailReads).toHaveBeenCalledTimes(1);
    expect((screen.getByTestId("project-teams-disclosure") as HTMLDetailsElement).open).toBe(false);
    expect((screen.getByTestId("project-history-disclosure") as HTMLDetailsElement).open).toBe(false);
    expect(screen.queryByRole("button",{name:"Archived account A"})).toBeNull();
    expect(api.memberConversation).not.toHaveBeenCalled();expect(api.runProjectTask).not.toHaveBeenCalled();
  });
});

describe("live tool execution phase",()=>{
  const tools=()=>JSON.parse(screen.getByTestId("observed-transcript").textContent||"[]").filter((item:any)=>item.kind==="tool");
  it("keeps proposals pending until the exact tool_started event arrives",async()=>{
    api.observeTranscript=true;await enter();await ready();
    const socket=api.sockets[api.sockets.length-1]!;
    const event=async(type:string,data:any)=>act(async()=>socket.callbacks.onEvent({type,data}));
    await event("turn_start",{input:"Write two notes"});
    await event("tool_proposed",{tool_call_id:"write-a",name:"write_file",arguments:{path:"a.txt"}});
    await event("tool_proposed",{tool_call_id:"write-b",name:"write_file",arguments:{path:"b.txt"}});
    expect(tools().map((item:any)=>item.phase)).toEqual(["proposed","proposed"]);
    await event("tool_started",{tool_call_id:"write-a",name:"write_file"});
    expect(tools().map((item:any)=>item.phase)).toEqual(["started","proposed"]);
    await event("tool_finished",{tool_call_id:"write-a",name:"write_file",status:"ok",result_preview:"saved"});
    await event("tool_finished",{tool_call_id:"write-b",name:"write_file",status:"denied",reason:"declined"});
    expect(tools().map((item:any)=>item.status)).toEqual(["ok","denied"]);
    expect(tools().every((item:any)=>item.phase===undefined)).toBe(true);
  });
  it("keeps a recovered unanswered call unknown until its own real start",async()=>{
    api.observeTranscript=true;await enter();
    const socket=api.sockets[api.sockets.length-1]!;
    await act(async()=>socket.callbacks.onEvent({type:"ready",data:{session_id:socket.id,mode:"interactive",snapshot:{running:true,messages:[
      {role:"user",content:"Recover this task"},
      {role:"assistant",tool_calls:[{id:"recover-call",function:{name:"read_file",arguments:'{"path":"note.txt"}'}}]},
    ]}}}));
    expect(tools()[0]).toMatchObject({status:"unconfirmed"});
    expect(tools()[0].phase).toBeUndefined();
    await act(async()=>socket.callbacks.onEvent({type:"tool_started",data:{tool_call_id:"recover-call",name:"read_file"}}));
    expect(tools()[0]).toMatchObject({status:"…",phase:"started"});
  });
});

describe("ordinary Work reply files", () => {
  const path = "drafts/交接说明.md";
  const firstWrite = "a".repeat(32), firstReply = "b".repeat(32);
  const secondWrite = "c".repeat(32), secondReply = "d".repeat(32);

  function realFileSurface() {
    api.realTranscript = true;
    api.realMarkdown = true;
    api.realRail = true;
    api.readArtifact.mockImplementation(async (_sid, target, history, replyId) => ({
      ok: true, path: target, kind: "text", content: replyId ? `Checked ${replyId}` : "Current working file",
      ...(history && replyId ? {historical: true} : {}),
    }));
  }

  async function openArtifactChip(chip: HTMLElement, sid: string, replyId: string) {
    fireEvent.click(chip);
    await screen.findByText(`Checked ${replyId}`);
    expect(api.readArtifact).toHaveBeenLastCalledWith(sid, path, true, replyId);
  }

  it("opens live reply links and tool receipts at their own same-name version", async () => {
    realFileSurface();
    await enter();
    await ready();
    const socket = api.sockets[api.sockets.length - 1]!;
    const event = async (type: string, data: Record<string, unknown>) => act(async () => socket.callbacks.onEvent({type,data}));
    const turn = async (label: string, writeId: string, replyId: string) => {
      await event("turn_start", {input:`Write ${label}`});
      await event("tool_proposed", {tool_call_id:"reused",name:"write_file",arguments:{path}});
      await event("tool_started", {tool_call_id:"reused",name:"write_file"});
      await event("tool_finished", {tool_call_id:"reused",name:"write_file",status:"ok",artifact_reply_id:writeId});
      await event("assistant_message", {text:`[${label}](artifact:${path})`,artifact_reply_id:replyId});
      await event("turn_end", {status:"completed"});
      await event("turn_done", {});
    };
    await turn("First delivered file", firstWrite, firstReply);
    await turn("Second delivered file", secondWrite, secondReply);
    await openArtifactChip(screen.getByRole("button",{name:/First delivered file/}), socket.id, firstReply);
    await openArtifactChip(screen.getByRole("button",{name:/Second delivered file/}), socket.id, secondReply);
    for (const process of screen.getAllByTestId("completed-turn-process")) fireEvent.click(process.querySelector("summary")!);
    for (const step of screen.getAllByTestId("turn-process-step")) fireEvent.click(step.querySelector("summary")!);
    const steps = screen.getAllByTestId("turn-step");
    await openArtifactChip(within(steps[0]).getByTestId("artifact-chip"), socket.id, firstWrite);
    await openArtifactChip(within(steps[1]).getByTestId("artifact-chip"), socket.id, secondWrite);
    expect(api.readArtifact).not.toHaveBeenCalledWith(socket.id,path);
  });

  it("opens the unlinked second file beside a live command while preserving the linked reply", async () => {
    realFileSurface();
    await enter();
    await ready();
    const socket = lastItem(api.sockets)!;
    const other = "drafts/明细.csv";
    const event = async (type: string, data: Record<string, unknown>) => act(async () => socket.callbacks.onEvent({type, data}));
    await event("turn_start", {input: "Write two files"});
    await event("tool_proposed", {tool_call_id: "shell", name: "run_shell", arguments: {command: "python build.py"}});
    await event("tool_finished", {tool_call_id: "shell", name: "run_shell", status: "ok",
      artifact_reply_id: firstWrite, artifact_paths: [path, other]});
    await event("assistant_message", {text: `[Linked handoff](artifact:${path})`, artifact_reply_id: firstReply,
      artifact_linked_writes: [{ path, tool_path: path, tool_reply_id: firstWrite }]});
    await event("turn_end", {status: "completed"});
    await event("turn_done", {});

    const chips = screen.getAllByTestId("artifact-chip");
    expect(chips.map(chip => chip.getAttribute("title"))).toEqual([path, other]);
    await openArtifactChip(chips[0], socket.id, firstReply);
    fireEvent.click(chips[1]);
    await waitFor(() => expect(api.readArtifact).toHaveBeenLastCalledWith(socket.id, other, true, firstWrite));
    expect(document.querySelector<HTMLDetailsElement>("details.stepgroup")?.open).toBe(false);
  });

  it("restores reply and tool versions from cold history and reports a legacy link without a file request", async () => {
    realFileSurface();
    const sid = "recorded-ordinary-work";
    api.saved = [{session_id:sid,agent:"cowork",title:"Recorded work",workspace:"/work",updated_at:"2026-11-29T12:00:00Z"}];
    const messages = [
      {role:"user",content:"Write first"},
      {role:"assistant",tool_calls:[{id:"recorded-call",function:{name:"write_file",arguments:JSON.stringify({path})}}]},
      {role:"tool",tool_call_id:"recorded-call",content:"saved",_display:{tool_status:"ok"},artifact_reply_id:firstWrite},
      {role:"assistant",content:`[Recorded file](artifact:${path})`,artifact_reply_id:firstReply,
        artifact_linked_writes: [{ path, tool_path: path, tool_reply_id: firstWrite }]},
      {role:"user",content:"Old request"},
      {role:"assistant",content:`[Legacy file](artifact:${path})`},
    ];
    api.messages.mockResolvedValue(messages);
    await enter();
    await waitFor(() => expect(api.messages).toHaveBeenCalledWith(sid));
    const socket = api.sockets[api.sockets.length - 1]!;
    await act(async () => socket.callbacks.onEvent({type:"ready",data:{session_id:sid,mode:"interactive",
      snapshot:{messages,running:false},accepted_client_message_ids:[]}}));
    expect(screen.getAllByTestId("artifact-chip")).toHaveLength(2); // The linked write and the legacy reply only.
    await openArtifactChip(await screen.findByRole("button",{name:/Recorded file/}), sid, firstReply);
    fireEvent.click(screen.getByTestId("completed-turn-process").querySelector("summary")!);
    fireEvent.click(screen.getByTestId("turn-process-step").querySelector("summary")!);
    await openArtifactChip(within(screen.getByTestId("turn-step")).getByTestId("artifact-chip"), sid, firstWrite);
    api.readArtifact.mockClear();
    fireEvent.click(screen.getByRole("button",{name:/Legacy file/}));
    await screen.findByText("This reply's file version could not be verified. Open Files to see the current file.");
    expect(api.readArtifact).not.toHaveBeenCalled();
  });

  it("preserves project record links when a project attempt is restored through recents", async () => {
    realFileSurface();
    const sid="p123456abcdef#reviewer#task#attempt";
    const messages=[{role:"user",content:"Review the original"},
      {role:"assistant",content:`[Frozen project source](artifact:${path})`}];
    api.saved=[{session_id:sid,agent:"cowork",title:"Project review",workspace:"/work",updated_at:1}];
    api.messages.mockResolvedValue(messages);
    await enter();
    const socket=api.sockets[api.sockets.length-1]!;
    await act(async()=>socket.callbacks.onEvent({type:"ready",data:{session_id:sid,mode:"interactive",
      snapshot:{messages,running:false},accepted_client_message_ids:[]}}));
    fireEvent.click(await screen.findByRole("button",{name:/Frozen project source/}));
    await screen.findByText("Current working file");
    expect(api.readArtifact).toHaveBeenCalledWith(sid,path);
  });
});

describe("unfinished tool terminal boundaries",()=>{
  const tools=()=>JSON.parse(screen.getByTestId("observed-transcript").textContent||"[]").filter((item:any)=>item.kind==="tool");
  async function startCalls(){
    api.observeTranscript=true;await enter();await ready();
    const socket=api.sockets[api.sockets.length-1]!;
    const event=async(type:string,data:any={})=>act(async()=>socket.callbacks.onEvent({type,data}));
    await event("turn_start",{input:"Prepare notes"});
    for(const id of ["finished","started","proposed"])
      await event("tool_proposed",{tool_call_id:id,name:"read_file",arguments:{path:`${id}.txt`}});
    await event("tool_started",{tool_call_id:"finished",name:"read_file"});
    await event("tool_started",{tool_call_id:"started",name:"read_file"});
    await event("tool_finished",{tool_call_id:"finished",name:"read_file",status:"ok",result_preview:"read"});
    expect(tools().map((item:any)=>item.phase)).toEqual([undefined,"started","proposed"]);
    return {socket,event};
  }
  it.each([
    ["error",{error:"This turn could not finish"}],
    ["interrupted",{}],
    ["turn_end",{status:"completed"}],
    ["turn_end",{status:"max_iterations_exceeded"}],
    ["turn_done",{}],
  ])("stops claiming execution on %s without inventing missing tool results",async(type,data)=>{
    const {event}=await startCalls();await event(type as string,data);
    expect(tools().map((item:any)=>item.status)).toEqual(["ok","unconfirmed","unconfirmed"]);
    expect(tools().every((item:any)=>item.phase===undefined)).toBe(true);
    expect(tools()[0].preview).toBe("read");
  });
  it("drops live tool phases when the current connection closes",async()=>{
    const {socket}=await startCalls();
    // A policy close prevents a retry timer from obscuring this connection boundary.
    await act(async()=>socket.callbacks.onClose({code:1008}));
    expect(tools().map((item:any)=>item.status)).toEqual(["ok","unconfirmed","unconfirmed"]);
    expect(tools().every((item:any)=>item.phase===undefined)).toBe(true);
    expect(api.send).not.toHaveBeenCalled();
  });
});

describe("approval tool identity projection",()=>{
  it("retains each same-name prompt's exact tool id through the accepted decision",async()=>{
    api.observeTranscript=true;await enter();await ready();
    const socket=api.sockets[api.sockets.length-1]!;
    const event=async(type:string,data:any)=>act(async()=>socket.callbacks.onEvent({type,data}));
    await event("turn_start",{input:"Prepare two notes"});
    for(const call of ["first","second"]){
      await event("tool_proposed",{tool_call_id:call,name:"write_file",arguments:{path:`${call}.txt`}});
      await event("permission_required",{prompt_id:`prompt-${call}`,prompt_kind:"approval",session_id:socket.id,
        tool_call_id:call,name:"write_file",arguments:{path:`${call}.txt`},reason:"Approval required"});
      await event("prompt_response_accepted",{prompt_id:`prompt-${call}`,prompt_kind:"approval",session_id:socket.id,
        resolution:call==="first"?"once":"deny"});
    }
    const approvals=JSON.parse(screen.getByTestId("observed-transcript").textContent||"[]").filter((item:any)=>item.kind==="approval");
    expect(approvals).toMatchObject([
      {toolCallId:"first",prompt:{prompt_id:"prompt-first"},resolved:"once"},
      {toolCallId:"second",prompt:{prompt_id:"prompt-second"},resolved:"deny"},
    ]);
    // Display identity never submits or grants a tool call by itself.
    expect(api.resolveInboxItem).not.toHaveBeenCalled();
    expect(api.send).not.toHaveBeenCalled();
  });
});

describe("ordinary waiting line follows current tool facts",()=>{
  it("shows the confirmed plan when Gemini reuses a tool id from an earlier assistant batch", async () => {
    api.realTranscript = true;
    await enter(); await ready();
    const socket = api.sockets[api.sockets.length - 1]!;
    const event = (type: string, data: object = {}) => act(async () => socket.callbacks.onEvent({ type, data }));
    const overview = () => within(lastItem(screen.getAllByTestId("turn-anchor"))!.nextElementSibling as HTMLElement);
    await event("turn_start", { input: "Prepare a trip with public transport and meals" });
    await event("assistant_message", { text: "", tool_calls: ["current_time", "list_files"] });
    const list = { tool_call_id: "reused-gemini-slot", name: "list_files" };
    await event("tool_proposed", { ...list, arguments: { path: "." } });
    await event("tool_started", list);
    await event("tool_finished", { ...list, status: "ok", result_preview: "[]", display: { tool_status: "ok" } });
    await event("iteration_end", { iteration: 1 });

    await event("assistant_message", { text: "", tool_calls: ["search_tools", "todo_write"] });
    const writePlan = { ...list, name: "todo_write" };
    const firstStep = "1. Check upcoming changes — and verify the timetable, meal options, accessibility and connections.";
    const todos = [
      { content: firstStep, status: "pending" },
      { content: "Group nearby stops.", status: "pending" },
      { content: "Draft the itinerary.", status: "pending" },
      { content: "Save the itinerary.", status: "pending" },
    ];
    await event("tool_proposed", { ...writePlan, arguments: { todos } });
    await event("tool_started", writePlan);
    expect(overview().getByTestId("turn-progress-toggle").textContent).toContain(i18n.t("progress.plan", { done: 0, total: 4 }));
    await event("tool_finished", { ...list, status: "ok", result_preview: "[]" });
    expect(overview().queryByTestId("turn-progress-updates")).toBeNull();
    await event("tool_finished", { ...writePlan, status: "ok", display: { tool_status: "ok" },
      result_preview: JSON.stringify({ count: todos.length, todos }).slice(0, 297) + "..." });
    const update = overview().getByTestId("turn-progress-updates");
    expect(update.textContent).toContain("1. Check upcoming changes — and verify");
    expect(update.textContent).toMatch(/…$/);
    expect(update.textContent).not.toContain("Group nearby stops.");
    expect(overview().queryByTestId("turn-progress-plan")).toBeNull();

    await event("assistant_message", { text: "", tool_calls: ["web_fetch"] });
    await event("tool_proposed", { ...list, name: "web_fetch", arguments: { url: "https://example.test/" } });
    expect(overview().getByTestId("turn-progress-updates")).toBe(update);
    await event("turn_done");
    await event("turn_start", { input: "Check a different task with no plan" });
    expect(overview().queryByTestId("turn-progress-updates")).toBeNull();
    expect(overview().queryByTestId("turn-progress-toggle")).toBeNull();
    await event("ready", { session_id: socket.id, mode: "interactive", snapshot: { running: true, messages: [
      { role: "user", content: "Prepare a trip with public transport and meals" },
      { role: "assistant", tool_calls: [
        { id: writePlan.tool_call_id, function: { name: writePlan.name, arguments: JSON.stringify({ todos }) } },
      ] },
      { role: "tool", tool_call_id: writePlan.tool_call_id, content: JSON.stringify({ count: todos.length, todos }),
        _display: { tool_status: "ok" } },
      { role: "assistant", content: "The itinerary is ready." },
      { role: "user", content: "Check a different task with no plan" },
    ] } });
    expect(overview().queryByTestId("turn-progress-updates")).toBeNull();
    expect(overview().queryByTestId("turn-progress-toggle")).toBeNull();
  });

  it("keeps confirmed changes to the task with public narration and leaves routine activity in the process", async () => {
    api.realTranscript = true;
    api.realMarkdown = true;
    api.realInboxCard = true;
    await enter(); await ready();
    const socket = api.sockets[api.sockets.length - 1]!;
    const event = (type: string, data: object = {}) => act(async () => socket.callbacks.onEvent({ type, data }));
    const input = "Plan a Qingdao weekend";
    const composer = within(screen.getByTestId("composer-dock-full"));
    fireEvent.change(composer.getByRole("textbox"), { target: { value: input } });
    fireEvent.click(composer.getByRole("button", { name: "Send" }));
    await event("turn_start", { input, client_message_id: api.send.mock.calls[0][4] });
    const anchor = () => screen.getByTestId("turn-anchor").nextElementSibling as HTMLElement;
    const inConversation = () => within(anchor());
    const updates = () => within(inConversation().getByTestId("turn-progress-updates"))
      .getAllByRole("listitem").map(item => item.textContent);
    const hasUpdates = () => !!inConversation().queryByTestId("turn-progress-updates");
    const prompt = { prompt_id: "trip-preferences", prompt_kind: "question", session_id: socket.id };
    await event("question_requested", { ...prompt, questions: [
      { header: "Days", question: "How many days?", options: ["Three days"], allow_text: false },
      { header: "Party", question: "Who is going?", options: ["Two adults"], allow_text: false },
    ] });
    expect(inConversation().getByRole("status").textContent).toBe(i18n.t("assistantDesk.answerNeeded"));
    const dock = within(screen.getByTestId("conversation-response-dock"));
    fireEvent.click(dock.getByRole("button", { name: "Three days" }));
    fireEvent.click(dock.getByRole("button", { name: "Skip this question" }));
    const send = dock.getByRole("button", { name: "Send answers" });
    fireEvent.click(send);
    const resolution = JSON.stringify({ Days: "Three days" });
    expect(api.respondQuestion).toHaveBeenCalledExactlyOnceWith(resolution, prompt);
    expect(hasUpdates()).toBe(false);
    await event("prompt_response_accepted", { ...prompt, prompt_id: "different-request", resolution });
    expect(hasUpdates()).toBe(false);
    await event("input_rejected", { ...prompt, code: "prompt_response_rejected", message: "Please try again." });
    expect(hasUpdates()).toBe(false);
    fireEvent.click(dock.getByRole("button", { name: "Send answers" }));
    expect(api.respondQuestion).toHaveBeenCalledTimes(2);
    await event("prompt_response_accepted", { ...prompt, resolution });
    const received = i18n.t("transcript.progressAnswerReceived");
    expect(updates()).toEqual([received]);

    const draftPlan = { tool_call_id: "draft-plan", name: "todo_write" };
    await event("tool_proposed", { ...draftPlan, arguments: { todos: [{ content: "Draft plan never adopted", status: "in_progress" }] } });
    await event("tool_finished", { ...draftPlan, status: "error" });
    expect(updates()).toEqual([received]);
    const firstStep = "Check public transit between the stops";
    const plan = { tool_call_id: "trip-plan", name: "todo_write" };
    const todos = [{ content: firstStep, status: "in_progress" }, { content: "Draft the schedule", status: "pending" }];
    await event("tool_proposed", { ...plan, arguments: { todos } });
    await event("tool_started", plan);
    expect(updates()).toEqual([received]);
    expect(inConversation().queryByText(firstStep)).toBeNull();
    await event("tool_finished", { ...plan, status: "ok" });
    const planned = i18n.t("transcript.progressPlanStep", { step: firstStep });
    expect(updates()).toEqual([received, planned]);
    expect(inConversation().queryByTestId("turn-progress-plan")).toBeNull();

    const note = "The ferry runs less often on Sundays, so I’ll leave room for the return trip.";
    await event("assistant_message", { text: note, reasoning: "private-reasoning-sentinel", tool_calls: ["web_fetch"] });
    const fetch = { tool_call_id: "routine-read", name: "web_fetch" };
    await event("tool_proposed", { ...fetch, arguments: { url: "https://example.com/private-argument-sentinel" } });
    await event("tool_started", fetch);
    await event("tool_finished", { ...fetch, status: "ok" });
    const checkOff = { ...plan, tool_call_id: "trip-plan-status" };
    await event("tool_proposed", { ...checkOff, arguments: { todos: todos.map(item => ({ ...item, status: "done" })) } });
    await event("tool_finished", { ...checkOff, status: "ok" });
    expect(updates()).toEqual([received, planned, note]);
    expect(anchor().textContent).not.toMatch(/private-(argument|reasoning)-sentinel/);

    const newStep = "Put the ferry on Saturday";
    const revisedPlan = { ...plan, tool_call_id: "trip-plan-revision" };
    await event("tool_proposed", { ...revisedPlan, arguments: { todos: [...todos, { content: newStep, status: "pending" }] } });
    await event("tool_finished", { ...revisedPlan, status: "ok" });
    const revised = i18n.t("transcript.progressPlanStep", { step: newStep });
    expect(updates()).toEqual([received, note, revised]);
    const write = { tool_call_id: "trip-file", name: "write_file" };
    await event("tool_proposed", { ...write, arguments: { path: "trip.md" } });
    await event("tool_finished", { ...write, status: "ok", artifact_reply_id: "a".repeat(32), artifact_paths: ["trip.md"] });
    const saved = i18n.t("transcript.progressFileSaved");
    expect(updates()).toEqual([received, note, revised, saved]);
    expect(inConversation().queryByTestId("turn-step")).toBeNull();
    fireEvent.click(inConversation().getByTestId("turn-progress-toggle"));
    expect(inConversation().getByTestId("turn-progress-plan").textContent).toContain(newStep);
    for (const step of inConversation().getAllByTestId("turn-process-step")) fireEvent.click(step.querySelector("summary")!);
    expect(inConversation().getAllByTestId("turn-step").some(step =>
      step.textContent?.includes(i18n.t("toolPresentation.readWebPage")))).toBe(true);
    expect(anchor().textContent).not.toMatch(/private-(argument|reasoning)-sentinel/);

    const answer = "Here is the weekend itinerary. Saturday pairs the waterfront with the ferry while both are running frequently. Sunday stays near the old town and leaves time for lunch and a short walk before returning. The schedule allows a little extra time between stops.";
    await event("assistant_delta", { text: answer });
    expect(updates()).toEqual([received, note, revised, saved]);
    expect(inConversation().queryByTestId("turn-progress")).toBeNull();
    await event("assistant_message", { text: answer, tool_calls: [] });
    await event("turn_done");
    expect(screen.queryByTestId("turn-progress-updates")).toBeNull();
    expect(screen.getAllByTestId("assistant-answer")).toHaveLength(1);
    expect(screen.getAllByText(answer)).toHaveLength(1);
    expect(screen.getByTestId("completed-turn-process")).toHaveProperty("open", false);
  });

  it("anchors pending and live updates after the sent message until its reply streams",async()=>{
    api.realTranscript=true;api.realMarkdown=true;api.realInboxCard=true;
    await enter();await ready();
    const socket=api.sockets[api.sockets.length-1]!;
    const event=async(type:string,data:any={})=>act(async()=>socket.callbacks.onEvent({type,data}));
    const composer=within(screen.getByTestId("composer-dock-full"));
    const input="Prepare a checklist for tomorrow's meeting";
    fireEvent.change(composer.getByRole("textbox"),{target:{value:input}});
    fireEvent.click(composer.getByRole("button",{name:"Send"}));
    const overview=()=>screen.getByTestId("turn-anchor").nextElementSibling as HTMLElement;
    const status=()=>within(overview()).getByRole("status").textContent;
    expect(status()).toBe(i18n.t("tasks.sending"));
    await event("turn_start",{input,client_message_id:api.send.mock.calls[0][4]});
    expect(status()).toBe(i18n.t("transcript.waitingAgent"));
    const prompt={prompt_id:"one-format",prompt_kind:"question",session_id:socket.id};
    await event("question_requested",{...prompt,question:"Choose a file format",options:["Word"],allow_text:false});
    expect(status()).toBe(i18n.t("assistantDesk.answerNeeded"));
    expect(screen.getAllByTestId("composer-stop")).toHaveLength(1);
    fireEvent.click(within(screen.getByTestId("conversation-response-dock")).getByRole("button",{name:"Word"}));
    expect(api.respondQuestion).toHaveBeenCalledExactlyOnceWith("Word",prompt);
    await event("prompt_response_accepted",{...prompt,resolution:"Word"});
    const answer="The meeting checklist starts with a short review of prior decisions, named owners, explicit deadlines, and a final check that everyone leaves with the same next action and understands which unresolved issues need a separate follow-up later in the week after the working group has met.";
    await event("assistant_delta",{text:answer});
    expect(screen.queryByTestId("turn-progress")).toBeNull();
    expect(screen.getAllByText(answer)).toHaveLength(1);
    await event("assistant_message",{text:answer,tool_calls:[]});
    await event("turn_done");
    expect(screen.getAllByTestId("assistant-answer")).toHaveLength(1);
    expect(screen.getAllByText(answer)).toHaveLength(1);
    expect(screen.queryByTestId("composer-stop")).toBeNull();
  });

  it("replaces completed fetches and output reads with preparation until new work actually starts",async()=>{
    api.observeTranscript=true;await enter();await ready();
    const socket=api.sockets[api.sockets.length-1]!;
    const event=async(type:string,data:any={})=>act(async()=>socket.callbacks.onEvent({type,data}));
    const progress=()=>within(screen.getByTestId("turn-progress")).getByRole("status").textContent;
    await event("turn_start",{input:"Prepare a note"});
    expect(progress()).toBe(i18n.t("transcript.waitingAgent"));
    await event("tool_proposed",{tool_call_id:"page-a",name:"web_fetch",arguments:{url:"https://zh.wikipedia.org/wiki/Qingdao"}});
    const queuedLabel=progress();
    await event("tool_started",{tool_call_id:"page-a",name:"web_fetch"});
    expect(progress()).toBe(i18n.t("toolPresentation.readWebPage"));
    expect(progress()).not.toContain(i18n.t("toolPresentation.proposed"));
    await event("tool_proposed",{tool_call_id:"page-b",name:"read_file",arguments:{path:"Transit.md"}});
    await event("tool_started",{tool_call_id:"page-b",name:"read_file"});
    expect(progress()).toBe(i18n.t("toolPresentation.readFile"));
    await event("tool_finished",{tool_call_id:"page-b",name:"read_file",status:"ok"});
    expect(progress()).toBe(i18n.t("toolPresentation.readWebPage")); // The first read is still executing.
    await event("tool_finished",{tool_call_id:"page-a",name:"web_fetch",status:"ok"});
    expect(progress()).toBe(i18n.t("assistantDesk.preparingNext"));
    expect(queuedLabel).toContain(i18n.t("toolPresentation.proposed"));
    await event("tool_proposed",{tool_call_id:"spill",name:"read_tool_output",arguments:{locator:"work-output:synthetic"}});
    await event("tool_started",{tool_call_id:"spill",name:"read_tool_output"});
    await event("tool_finished",{tool_call_id:"spill",name:"read_tool_output",status:"ok"});
    expect(progress()).toBe(i18n.t("assistantDesk.preparingNext"));

    await event("assistant_message",{text:"The route is verified. I am putting the note together.",tool_calls:["write_file"]});
    expect(screen.getByTestId("turn-progress-updates").textContent).toContain("The route is verified. I am putting the note together.");
    await event("tool_proposed",{tool_call_id:"delivery",name:"write_file",arguments:{path:"trip.docx"}});
    await event("tool_started",{tool_call_id:"delivery",name:"write_file"});
    expect(progress()).toBe(i18n.t("toolPresentation.writeFile"));
    await event("compacting");
    expect(progress()).toBe(i18n.t("app.compacting"));
    await event("tool_finished",{tool_call_id:"delivery",name:"write_file",status:"error"});
    expect(progress()).toContain(i18n.t("toolPresentation.failed"));
    expect(progress()).toContain(i18n.t("toolPresentation.writeFile"));
  });
  it("does not let an earlier turn's unfinished tool hide the next turn's wait",async()=>{
    api.observeTranscript=true;await enter();await ready();
    const socket=api.sockets[api.sockets.length-1]!;
    const event=async(type:string,data:any={})=>act(async()=>socket.callbacks.onEvent({type,data}));
    await event("turn_start",{input:"Earlier request"});
    await event("tool_proposed",{tool_call_id:"earlier",name:"read_file",arguments:{path:"old.txt"}});
    await event("tool_started",{tool_call_id:"earlier",name:"read_file"});
    await event("turn_done");
    await event("turn_start",{input:"A new request"});
    expect(screen.getByText(i18n.t("transcript.waitingAgent"))).toBeTruthy();
  });
});

describe("assistant entry availability",()=>{
  const identity={id:"sa-"+"c".repeat(32),name:"Entry assistant",created_at:1,updated_at:1};
  const response=(data:unknown,ok=true)=>({ok,json:async()=>data}) as Response;
  it("shows an unauthenticated successful snapshot as unavailable without a retry loop or identity mutation",async()=>{
    api.realSidebar=true;api.wall.mockResolvedValue({enabled:false,signed_in:false});
    const requests:{path:string;method:string}[]=[];
    vi.stubGlobal("fetch",async(url:RequestInfo|URL,init?:RequestInit)=>{
      const path=new URL(String(url),"http://test").pathname;requests.push({path,method:init?.method||"GET"});
      if(path==="/v1/super-assistant")return response({ok:true,authenticated:false,identity:null});
      throw new Error("test forbids unrelated network");
    });
    await enter();await ready();fireEvent.click(await screen.findByTestId("nav-super-assistant"));
    const entry=await screen.findByTestId("assistant-entry-state");
    await waitFor(()=>expect(within(entry).getByRole("status").textContent).toBe("No account identity is currently available for the Super Assistant, so this entry is unavailable. You can still use ordinary tasks and project employees."));
    expect(within(entry).queryByRole("button",{name:"Retry"})).toBeNull();
    expect(screen.queryByRole("textbox",{name:"Assistant name"})).toBeNull();
    expect(requests.some(request=>request.path==="/v1/super-assistant/conversation"||request.method!=="GET")).toBe(false);
    expect(api.send).not.toHaveBeenCalled();
  });
  it("keeps the authenticated first-name form real, preserves a failed save draft, and opens only its confirmed conversation",async()=>{
    api.realSidebar=true;const names:unknown[]=[];const opens:unknown[]=[];
    vi.stubGlobal("fetch",async(url:RequestInfo|URL,init?:RequestInit)=>{
      const path=new URL(String(url),"http://test").pathname;
      if(path==="/v1/super-assistant"&&init?.method==="POST"){
        names.push(JSON.parse(String(init.body)));
        return names.length===1?response({ok:false},false):response({ok:true,identity});
      }
      if(path==="/v1/super-assistant")return response({ok:true,authenticated:true,context:"entry-account",identity:null});
      if(path==="/v1/super-assistant/conversation"){
        opens.push(JSON.parse(String(init?.body)));api.assistantSession=true;
        return response({ok:true,session_id:"assistant-entry-confirmed",workspace:"/entry/assistant"});
      }
      throw new Error("test forbids unrelated network");
    });
    render(<App/>);
    const name=await screen.findByRole("textbox",{name:"Assistant name"});
    expect(opens).toHaveLength(0);
    fireEvent.change(name,{target:{value:"Entry assistant"}});fireEvent.click(screen.getByRole("button",{name:"Confirm name"}));
    await screen.findByRole("alert");expect((name as HTMLInputElement).value).toBe("Entry assistant");expect(opens).toHaveLength(0);
    fireEvent.click(screen.getByRole("button",{name:"Confirm name"}));
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.id).toBe("assistant-entry-confirmed"));
    expect(names).toEqual([{name:"Entry assistant",context:"entry-account"},{name:"Entry assistant",context:"entry-account"}]);
    expect(opens).toEqual([{context:"entry-account"}]);expect(screen.queryByRole("textbox",{name:"Assistant name"})).toBeNull();
    expect(api.send).not.toHaveBeenCalled();
  });
  it("retries a genuine snapshot read failure with a loading state before opening the named conversation",async()=>{
    api.realSidebar=true;let reads=0;const retry=deferred<Response>();
    vi.stubGlobal("fetch",async(url:RequestInfo|URL)=>{
      const path=new URL(String(url),"http://test").pathname;
      if(path==="/v1/super-assistant"){
        if(++reads===1)throw new Error("synthetic snapshot unavailable");
        return retry.promise;
      }
      if(path==="/v1/super-assistant/conversation"){
        api.assistantSession=true;return response({ok:true,session_id:"assistant-entry-retried",workspace:"/entry/assistant"});
      }
      throw new Error("test forbids unrelated network");
    });
    await enter();await ready();fireEvent.click(await screen.findByTestId("nav-super-assistant"));
    const entry=await screen.findByTestId("assistant-entry-state");await within(entry).findByRole("alert");
    fireEvent.click(within(entry).getByRole("button",{name:"Retry"}));
    await waitFor(()=>expect(reads).toBe(2));
    expect(within(entry).getByRole("status").textContent).toBe("Loading…");expect(within(entry).queryByRole("button",{name:"Retry"})).toBeNull();
    await act(async()=>retry.resolve(response({ok:true,authenticated:true,context:"retry-account",identity})));
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.id).toBe("assistant-entry-retried"));
    expect(api.send).not.toHaveBeenCalled();
  });
});

describe("ordinary conversation opening ownership",()=>{
  type Socket=(typeof api.sockets)[number];
  const titles={B:"Weekly review B",C:"Activity preparation C",D:"Travel notes D"};
  const previous=[{role:"user",content:"B weekly review facts"},{role:"assistant",content:"B acknowledged the weekly review"}];
  const currentSocket=()=>api.sockets[api.sockets.length-1]!;
  const readingArea=()=>document.querySelector(".main-chat .main-scroll")! as HTMLElement;
  async function snapshot(socket:Socket,messages:any[]){
    await act(async()=>socket.callbacks.onEvent({type:"ready",data:{session_id:socket.id,mode:"interactive",
      snapshot:{messages,running:false},accepted_client_message_ids:[]}}));
  }
  async function setup(){
    const c=deferred<any[]>(),d=deferred<any[]>();
    const targetInbox=deferred<any[]>();
    api.realSidebar=true;api.realTranscript=true;api.realMarkdown=true;api.realInboxCard=true;
    api.saved=Object.entries(titles).map(([id,title],index)=>({session_id:`opening-${id}`,title,workspace:`/opening/${id}`,
      agent:"cowork",updated_at:`2026-10-0${3-index}T08:00:00Z`,messages:2}));
    api.messages.mockImplementation(id=>id==="opening-C"?c.promise:id==="opening-D"?d.promise:Promise.resolve(previous));
    api.inbox.mockImplementation(id=>id==="opening-C"||id==="opening-D"?targetInbox.promise:Promise.resolve(id==="opening-B"?[
      {id:"opening-B-approval",session_id:"opening-B",kind:"approval",title:"B pending review approval",body:"Only B may answer this request",
        state:"pending",resolution:null,inbox:"default",created_at:"",resolved_at:null,allow_text:false},
    ]:[]));
    await enter();await waitFor(()=>expect(currentSocket().id).toBe("opening-B"));
    await snapshot(currentSocket(),previous);
    expect(within(readingArea()).getByText("B acknowledged the weekly review")).toBeTruthy();
    expect(within(readingArea()).getByTestId("bubble-quote")).toBeTruthy();
    expect(within(readingArea()).getByTestId("bubble-remember")).toBeTruthy();
    expect(screen.getByTestId("session-action-history")).toBeTruthy();
    await screen.findByText("B pending review approval");
    return {c,d};
  }
  async function select(id:"C"|"D"){
    fireEvent.click(within(document.querySelector("nav.sidebar")! as HTMLElement).getByText(titles[id]));
    await waitFor(()=>expect(currentSocket().id).toBe(`opening-${id}`));
    expect(screen.getByRole("heading",{name:titles[id]})).toBeTruthy();
    return currentSocket();
  }
  function expectOpening(){
    const area=within(readingArea());
    expect(area.queryByText("B weekly review facts")).toBeNull();
    expect(area.queryByText("B acknowledged the weekly review")).toBeNull();
    for(const action of ["bubble-copy","bubble-quote","bubble-remember"])
      expect(area.queryAllByTestId(action)).toHaveLength(0);
    expect(screen.queryByTestId("session-action-history")).toBeNull();
    expect(screen.queryByText("B pending review approval")).toBeNull();
    expect(area.getByRole("status").textContent).toBe(i18n.t("common.loading"));
  }
  it("shows the target heading and an opening state without the old body or actions while HTTP is pending",async()=>{
    const {c}=await setup();await select("C");
    expectOpening();
    await act(async()=>c.resolve([{role:"user",content:"C preparation facts"},{role:"assistant",content:"C preparation reply"}]));
    const area=within(readingArea());
    expect(area.getByText("C preparation reply")).toBeTruthy();
    expect(area.queryByText("B acknowledged the weekly review")).toBeNull();
    expect(area.queryByText(i18n.t("common.loading"))).toBeNull();
    expect(area.getByTestId("bubble-quote")).toBeTruthy();
    expect(api.send).not.toHaveBeenCalled();
  });
  it("ends opening with the ordered ready snapshot and ignores the older HTTP response",async()=>{
    const {c}=await setup();const socket=await select("C");
    expectOpening();
    await snapshot(socket,[{role:"assistant",content:"C authoritative ready reply"}]);
    expect(within(readingArea()).getByText("C authoritative ready reply")).toBeTruthy();
    expect(within(readingArea()).queryByText(i18n.t("common.loading"))).toBeNull();
    await act(async()=>c.resolve([{role:"assistant",content:"C stale HTTP reply"}]));
    expect(within(readingArea()).getByText("C authoritative ready reply")).toBeTruthy();
    expect(within(readingArea()).queryByText("C stale HTTP reply")).toBeNull();
    expect(within(readingArea()).queryByText("B acknowledged the weekly review")).toBeNull();
  });
  it("keeps the later destination opening when the intermediate history and socket arrive late",async()=>{
    const {c,d}=await setup();const intermediate=await select("C");await select("D");
    expectOpening();
    await act(async()=>c.resolve([{role:"assistant",content:"C late HTTP reply"}]));
    await snapshot(intermediate,[{role:"assistant",content:"C late ready reply"}]);
    expect(screen.getByRole("heading",{name:titles.D})).toBeTruthy();
    expectOpening();
    expect(within(readingArea()).queryByText("C late HTTP reply")).toBeNull();
    expect(within(readingArea()).queryByText("C late ready reply")).toBeNull();
    await act(async()=>d.resolve([{role:"assistant",content:"D travel reply"}]));
    expect(within(readingArea()).getByText("D travel reply")).toBeTruthy();
    expect(within(readingArea()).queryByText(i18n.t("common.loading"))).toBeNull();
    expect(api.send).not.toHaveBeenCalled();
  });
  it("keeps a failed target distinct from an empty task and retries only that history without losing its draft",async()=>{
    const {c}=await setup();await select("C");
    fireEvent.change(screen.getByRole("textbox"),{target:{value:"C unsent correction"}});
    await act(async()=>c.reject(new Error("Synthetic history unavailable")));
    expect(screen.getByRole("heading",{name:titles.C})).toBeTruthy();
    expect(within(readingArea()).getByRole("alert").textContent?.trim()).toBeTruthy();
    expect(within(readingArea()).queryByText("B acknowledged the weekly review")).toBeNull();
    expect(screen.queryByText("B pending review approval")).toBeNull();
    const retry=deferred<any[]>();
    api.messages.mockImplementation(id=>id==="opening-C"?retry.promise:Promise.resolve(previous));
    fireEvent.click(within(readingArea()).getByRole("button",{name:i18n.t("common.retry")}));
    await waitFor(()=>expect(api.messages.mock.calls.filter(([id])=>id==="opening-C")).toHaveLength(2));
    expectOpening();
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("C unsent correction");
    await act(async()=>retry.resolve([{role:"assistant",content:"C recovered history"}]));
    expect(within(readingArea()).getByText("C recovered history")).toBeTruthy();
    expect(within(readingArea()).queryByRole("alert")).toBeNull();
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("C unsent correction");
    expect(api.send).not.toHaveBeenCalled();
  });
  it("keeps a new empty task usable when leaving an opening stored conversation",async()=>{
    const {c}=await setup();await select("C");
    fireEvent.click(screen.getByTestId("rail-new-task"));
    await waitFor(()=>expect(["opening-B","opening-C","opening-D"]).not.toContain(currentSocket().id));
    await ready();
    expect(within(readingArea()).queryByText(i18n.t("common.loading"))).toBeNull();
    expect(within(readingArea()).queryByText("B acknowledged the weekly review")).toBeNull();
    const input=screen.getByRole("textbox") as HTMLTextAreaElement;
    expect(input.placeholder).toBe(firstScreenPlaceholder("composer.placeholder"));
    fireEvent.change(input,{target:{value:"Keep this new task draft"}});
    await act(async()=>c.resolve([{role:"assistant",content:"C must stay in its own history"}]));
    expect(screen.queryByText("C must stay in its own history")).toBeNull();
    expect(input.value).toBe("Keep this new task draft");
    expect(api.send).not.toHaveBeenCalled();
  });
  it("does not revive a failed opening mark when persona recovery restores the same conversation",async()=>{
    const roster=(codeEnabled=true)=>[
      {id:"cowork",name:"Cowork",family:"knowledge",enabled:true,surfaced:true},
      {id:"code",name:"Code",family:"code",enabled:codeEnabled,surfaced:true},
    ];
    api.personas.mockResolvedValue(roster());
    const {c}=await setup();await select("C");
    fireEvent.change(screen.getByRole("textbox"),{target:{value:"C retained persona draft"}});
    await act(async()=>c.reject(new Error("Synthetic history unavailable")));
    expect(within(readingArea()).getByRole("alert")).toBeTruthy();
    const restored=deferred<any[]>();
    api.messages.mockImplementation(id=>id==="opening-C"?restored.promise:Promise.resolve(previous));
    fireEvent.click(screen.getByTestId("rail-new-task-personas"));
    fireEvent.click(screen.getByRole("button",{name:"Code"}));
    await waitFor(()=>expect(screen.getByTestId("app-root").dataset.agent).toBe("code"));
    // The registry's real correction path uses switchAgent to resume Cowork's remembered C.
    api.personas.mockResolvedValue(roster(false));await announce(PERSONAS_CHANGED);
    await waitFor(()=>expect(currentSocket().id).toBe("opening-C"));
    await waitFor(()=>expect(api.messages.mock.calls.filter(([id])=>id==="opening-C")).toHaveLength(2));
    await act(async()=>restored.resolve([{role:"assistant",content:"C restored after persona recovery"}]));
    expect(within(readingArea()).getByText("C restored after persona recovery")).toBeTruthy();
    expect(within(readingArea()).queryByRole("alert")).toBeNull();
    expect(within(readingArea()).queryByText(i18n.t("common.loading"))).toBeNull();
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("C retained persona draft");
    expect(api.send).not.toHaveBeenCalled();
  });
});

describe("shared viewer boundary commands",()=>{
  it("uses the live workspace minimum when Home arrives before the resize notification",async()=>{
    api.realRail=true;
    localStorage.setItem("coworker:rail-open:v1","1");
    let roomWidth=716;
    const bounds=HTMLElement.prototype.getBoundingClientRect;
    vi.spyOn(HTMLElement.prototype,"getBoundingClientRect").mockImplementation(function(this:HTMLElement){
      const rect=bounds.call(this);
      return this.classList.contains("main-workspace")?{...rect,width:roomWidth,right:rect.left+roomWidth} as DOMRect:rect;
    });
    await enter();await ready();
    const handle=await screen.findByTestId("rail-resize-handle");
    expect(handle.getAttribute("aria-valuemin")).toBe("280");
    // Layout has already shrunk from a 980px viewport to 900px with a 264px sidebar.
    // Deliver the user's key before either resize channel has refreshed React's bounds.
    roomWidth=636;
    fireEvent.keyDown(handle,{key:"Home"});
    fireEvent(window,new Event("resize"));
    await waitFor(()=>expect(handle.getAttribute("aria-valuemin")).toBe("254"));
    expect(handle.getAttribute("aria-valuenow")).toBe("254");
    expect((document.querySelector(".main") as HTMLElement).style.getPropertyValue("--rail-w")).toBe("254px");
    expect(localStorage.getItem("coworker:rail-width:v1")).toBe("254");
    expect(api.send).not.toHaveBeenCalled();
  });
});

describe("authoritative reconnect recovery",()=>{
  const draftSession = "cold-ordinary-draft";
  const draftAccount = { enabled: true, signed_in: true, user_id: "ordinary-owner", region: "overseas" };
  function savedOrdinaryDraftTask() {
    api.wall.mockResolvedValue(draftAccount);
    api.saved = [{ session_id: draftSession, title: "Saved ordinary task", workspace: "/synthetic/draft-workspace",
      agent: "cowork", updated_at: 1, messages: 2 }];
  }
  async function remountDraftTask() {
    cleanup(); api.sockets = [];
    await enter();
    expect(lastItem(api.sockets)?.id).toBe(draftSession);
  }
  function storedBrowserValues() {
    const values: (string | null)[] = [];
    for (let index = 0; index < localStorage.length; index++) {
      const key = localStorage.key(index);
      if (key !== null) values.push(localStorage.getItem(key));
    }
    return values.join("\n");
  }

  it("restores ordinary task text after a fresh App mount under the verified account", async () => {
    const draft = "Keep this ordinary draft across a cold start\nSecond line";
    savedOrdinaryDraftTask();
    await enter(); await ready();
    expect(lastItem(api.sockets)?.id).toBe(draftSession);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: draft } });
    const attachment = new File(["synthetic separate attachment bytes"], "temporary-draft-input.txt", { type: "text/plain" });
    fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files: [attachment] } });
    await screen.findByText(attachment.name);
    expect(storedBrowserValues()).not.toContain(attachment.name);
    expect(storedBrowserValues()).not.toContain("synthetic separate attachment bytes");

    await remountDraftTask(); await ready();
    expect(screen.getByRole("textbox")).toHaveProperty("value", draft);
    expect(screen.queryByText(attachment.name)).toBeNull();
    expect(api.send).not.toHaveBeenCalled();
  });

  it.each([true, false])("reconciles a cold draft delivery only from its authoritative receipt (%s)", async accepted => {
    const draft = "Text awaiting its original send receipt";
    savedOrdinaryDraftTask();
    await enter(); await ready();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: draft } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    const id = api.send.mock.calls[0][4];
    expect(typeof id).toBe("string");

    await remountDraftTask();
    expect(screen.queryByDisplayValue(draft)).toBeNull();
    await act(async () => lastItem(api.sockets)!.callbacks.onEvent({ type: "ready", data: {
      session_id: draftSession, mode: "interactive", accepted_client_message_ids: accepted ? [id] : [],
      snapshot: { messages: accepted ? [{ role: "user", content: draft, _client_message_id: id }] : [], running: false },
    } }));
    expect(screen.getByRole("textbox")).toHaveProperty("value", accepted ? "" : draft);
    expect(api.send).toHaveBeenCalledTimes(1);
  });

  it("keeps a cold pending draft hidden on a receipt-less ready and consumes only its late id", async () => {
    savedOrdinaryDraftTask();
    await enter(); await ready();
    const text = "Original text waiting for the missing receipt";
    fireEvent.change(screen.getByRole("textbox"), { target: { value: text } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    const id = api.send.mock.calls[0][4];
    await remountDraftTask();
    const socket = lastItem(api.sockets)!;
    await act(async () => socket.callbacks.onEvent({ type: "ready", data: {
      session_id: draftSession, mode: "interactive", snapshot: { messages: [], running: false },
    } }));
    expect(screen.getByRole("textbox")).toHaveProperty("value", "");
    expect(storedBrowserValues()).toContain(text);
    await act(async () => socket.callbacks.onEvent({ type: "user_message_accepted", data: {
      session_id: draftSession, client_message_id: "different-id",
    } }));
    expect(storedBrowserValues()).toContain(text);
    await act(async () => socket.callbacks.onEvent({ type: "user_message_accepted", data: {
      session_id: draftSession, client_message_id: id,
    } }));
    await remountDraftTask(); await ready();
    expect(screen.getByRole("textbox")).toHaveProperty("value", "");
    expect(storedBrowserValues()).not.toContain(text);
    expect(api.send).toHaveBeenCalledTimes(1);
  });

  it("keeps edits newer than the send receipt, and an explicit clear survives cold entry", async () => {
    savedOrdinaryDraftTask();
    await enter(); await ready();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "One sent draft" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    const id = api.send.mock.calls[0][4];
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Later unsent text" } });
    await act(async () => lastItem(api.sockets)!.callbacks.onEvent({ type: "user_message_accepted", data: {
      session_id: draftSession, client_message_id: id,
    } }));
    await remountDraftTask(); await ready();
    expect(screen.getByRole("textbox")).toHaveProperty("value", "Later unsent text");
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "" } });
    await remountDraftTask(); await ready();
    expect(screen.getByRole("textbox")).toHaveProperty("value", "");
    expect(api.send).toHaveBeenCalledTimes(1);
  });

  it("keeps the cold draft out of an unknown account state and restores it after verification", async () => {
    savedOrdinaryDraftTask();
    await enter(); await ready();
    const draft = "Private text remains behind the account check";
    fireEvent.change(screen.getByRole("textbox"), { target: { value: draft } });
    cleanup(); api.sockets = [];
    api.wall.mockResolvedValue(null);
    render(<App />);
    const unavailable = await screen.findByTestId("boot-error");
    expect(screen.queryByDisplayValue(draft)).toBeNull();
    expect(api.sockets).toHaveLength(0);
    api.wall.mockResolvedValue(draftAccount);
    fireEvent.click(within(unavailable).getByRole("button", { name: i18n.t("common.refresh") }));
    await waitFor(() => expect(lastItem(api.sockets)?.id).toBe(draftSession)); await ready();
    expect(screen.getByRole("textbox")).toHaveProperty("value", draft);
    expect(api.send).not.toHaveBeenCalled();
  });

  it("keeps a verified draft dormant through expiry and local asset rescue", async () => {
    vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    savedOrdinaryDraftTask();
    await enter(); await ready();
    const text = "Work text that lives through an asset-only visit";
    fireEvent.change(screen.getByRole("textbox"), { target: { value: text } });
    api.wall.mockResolvedValue({ ...draftAccount, signed_in: false, identity_state: "EXPIRED" });
    await announce("focus");
    const wall = await screen.findByRole("dialog", { name: "login" });
    fireEvent.click(within(wall).getByRole("button", { name: "enter local asset rescue" }));
    expect(screen.queryByTestId("app-root")).toBeNull();
    expect(screen.queryByDisplayValue(text)).toBeNull();
    expect(storedBrowserValues()).toContain(text);

    cleanup(); api.sockets = [];
    api.wall.mockResolvedValue({ enabled: true, signed_in: false, identity_state: "RESCUE", user_id: "" });
    render(<App />);
    const coldWall = await screen.findByRole("dialog", { name: "login" });
    expect(api.sockets).toHaveLength(0);
    expect(screen.queryByDisplayValue(text)).toBeNull();
    api.wall.mockResolvedValue(draftAccount);
    fireEvent.click(within(coldWall).getByRole("button", { name: "finish login" }));
    await waitFor(() => expect(lastItem(api.sockets)?.id).toBe(draftSession)); await ready();
    expect(screen.getByRole("textbox")).toHaveProperty("value", text);
    expect(api.send).not.toHaveBeenCalled();
  });

  it.each(["sign-out", "sign-out before wall read", "other region"])("does not revive the verified text after %s", async exit => {
    savedOrdinaryDraftTask();
    await enter(); await ready();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Former owner's draft" } });
    if (exit === "other region") {
      api.wall.mockResolvedValue({ ...draftAccount, region: "domestic" });
      await remountDraftTask(); await ready();
      expect(screen.getByRole("textbox")).toHaveProperty("value", "");
    } else {
      api.wall.mockResolvedValue(exit === "sign-out" ? { enabled: true, signed_in: false, identity_state: "UNVERIFIED" } : null);
      await act(async () => { window.dispatchEvent(new CustomEvent(WALL_CHANGED, { detail: { signedOut: true } })); });
      if (exit === "sign-out") await screen.findByRole("dialog", { name: "login" });
      else await screen.findByTestId("boot-error");
      expect(screen.queryByDisplayValue("Former owner's draft")).toBeNull();
    }
    api.wall.mockResolvedValue(draftAccount);
    await remountDraftTask(); await ready();
    expect(screen.getByRole("textbox")).toHaveProperty("value", "");
    expect(api.send).not.toHaveBeenCalled();
  });

  it("retains text when a generic wall change re-verifies the same subject", async () => {
    savedOrdinaryDraftTask();
    await enter(); await ready();
    const text = "Do not equate signing back in with an explicit sign-out";
    fireEvent.change(screen.getByRole("textbox"), { target: { value: text } });
    await announce(WALL_CHANGED);
    await remountDraftTask(); await ready();
    expect(screen.getByRole("textbox")).toHaveProperty("value", text);
  });

  it("keeps the text on a Work mode return, scoped to the original workspace on cold entry", async () => {
    savedOrdinaryDraftTask(); api.realSidebar = true;
    await enter(); await ready();
    const text = "Only the original work folder owns these words";
    fireEvent.change(screen.getByRole("textbox"), { target: { value: text } });
    fireEvent.click(screen.getByTestId("rail-mode-kdna"));
    expect(screen.getByTestId("rail-mode-kdna").getAttribute("aria-checked")).toBe("true");
    expect(screen.getByDisplayValue(text).closest(".main.mode-hidden")).toBeTruthy();
    fireEvent.click(screen.getByTestId("rail-mode-work"));
    expect(screen.getByTestId("rail-mode-work").getAttribute("aria-checked")).toBe("true");
    expect(screen.getByDisplayValue(text).closest(".main.mode-hidden")).toBeNull();
    const original = api.saved[0];
    api.saved = [{ ...original, workspace: "/synthetic/different-workspace" }];
    await remountDraftTask(); await ready();
    expect(screen.getByRole("textbox")).toHaveProperty("value", "");
    api.saved = [original];
    await remountDraftTask(); await ready();
    expect(screen.getByRole("textbox")).toHaveProperty("value", text);
  });

  it("does not append or clear a draft when the socket closes before send",async()=>{
    api.observeTranscript=true;await enter();await ready();api.send.mockImplementationOnce(()=>{throw Error('closing');});
    fireEvent.change(screen.getByRole('textbox'),{target:{value:'完整草稿'}});fireEvent.click(screen.getByRole('button',{name:'Send'}));
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('完整草稿');
    expect(screen.queryByTestId('observed-transcript')?.textContent||'').not.toContain('完整草稿');
  });
  it.each([true,false])("reconciles lost acknowledgement with persisted receipt=%s without resending",async(accepted)=>{
    api.observeTranscript=true;await enter();await ready();
    fireEvent.change(screen.getByRole('textbox'),{target:{value:'需要确认的消息'}});fireEvent.click(screen.getByRole('button',{name:'Send'}));
    const id=api.send.mock.calls[0][4];expect(typeof id).toBe('string');
    vi.useFakeTimers();await act(async()=>api.sockets[api.sockets.length-1]!.callbacks.onClose({code:1006}));
    await act(async()=>{await vi.advanceTimersByTimeAsync(1000);});const socket=api.sockets[api.sockets.length-1]!;
    await act(async()=>socket.callbacks.onEvent({type:'ready',data:{session_id:socket.id,mode:'interactive',accepted_client_message_ids:accepted?[id]:[],snapshot:{running:false,messages:accepted?[{role:'user',content:'需要确认的消息',_client_message_id:id}]:[]}}}));
    const rows=JSON.parse(screen.getByTestId('observed-transcript').textContent||'[]');expect(rows).toHaveLength(1);
    expect(rows[0].delivery).toBe(accepted?undefined:'unconfirmed');
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe(accepted?'':'需要确认的消息');
    expect(api.send).toHaveBeenCalledTimes(1);
  });
  it("a fresh viewer adopts a running snapshot instead of presenting a finished historical thread",async()=>{
    api.observeTranscript=true;await enter();const socket=api.sockets[api.sockets.length-1]!;
    await act(async()=>socket.callbacks.onEvent({type:"ready",data:{session_id:socket.id,mode:"interactive",snapshot:{running:true,messages:[{role:"user",content:"仍在执行的请求"},{role:"assistant",content:"后台已完成的进展"}]}}}));
    expect(screen.getByTestId("observed-transcript").textContent).toContain("后台已完成的进展");
    expect(screen.getByRole("button",{name:"Stop"})).toBeTruthy();expect(api.send).not.toHaveBeenCalled();
  });
  // J1 (930 line 05, real model journey 2026-09-30): the transcript said "尚未确认收到 · 草稿已保留"
  // and the input kept its text for a whole 14-minute turn. That pairing was a backend from before
  // the 2026-09-25 receipt contract (no `accepted_client_message_ids`, no `user_message_accepted`)
  // behind a GUI that requires it, so the receipt never came. A turn that starts with this
  // window's own echo IS the delivery proof a pre-receipt backend ever offered.
  it("clears the composer immediately and settles on a legacy backend's turn echo (no receipt contract)",async()=>{
    api.observeTranscript=true;await enter();
    const socket=api.sockets[api.sockets.length-1]!;
    await act(async()=>socket.callbacks.onEvent({type:"ready",data:{session_id:socket.id,mode:"interactive",snapshot:{messages:[],running:false}}}));
    fireEvent.change(screen.getByRole("textbox"),{target:{value:"整理这批报销材料"}});
    fireEvent.click(screen.getByRole("button",{name:"Send"}));
    const id=api.send.mock.calls[0][4];expect(typeof id).toBe("string");
    // Input clears immediately on send (backup held in memory for failure recovery only).
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("");
    await act(async()=>socket.callbacks.onEvent({type:"turn_start",data:{input:"整理这批报销材料"}}));
    const rows=JSON.parse(screen.getByTestId("observed-transcript").textContent||"[]");
    expect(rows.filter((row:any)=>row.kind==="user").map((row:any)=>row.delivery)).toEqual([undefined]);
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("");
    expect(screen.queryByTestId("message-send-error")).toBeNull();
  });
  it("avoids premature unconfirmed status during grace window and restores draft after >=8s timeout on legacy backend",async()=>{
    api.observeTranscript=true;await enter();
    const socket=api.sockets[api.sockets.length-1]!;
    await act(async()=>socket.callbacks.onEvent({type:"ready",data:{session_id:socket.id,mode:"interactive",snapshot:{messages:[],running:false}}}));
    vi.useFakeTimers();
    fireEvent.change(screen.getByRole("textbox"),{target:{value:"这批材料没有送到"}});
    fireEvent.click(screen.getByRole("button",{name:"Send"}));expect(api.send).toHaveBeenCalledTimes(1);
    await act(async()=>socket.callbacks.onEvent({type:"turn_start",data:{input:"另一个窗口发的另一件事"}}));
    const inFlightRows=JSON.parse(screen.getByTestId("observed-transcript").textContent||"[]");
    // During normal in-flight window (<8s), no premature "unconfirmed" warning and input is already cleared.
    expect(inFlightRows.find((row:any)=>row.text==="另一个窗口发的另一件事")?.delivery).toBeUndefined();
    expect(inFlightRows.find((row:any)=>row.text==="这批材料没有送到")?.delivery).toBe("sending");
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("");
    // After >=8s timeout without ack, mark unconfirmed and restore unsent draft to composer.
    await act(async()=>{await vi.advanceTimersByTimeAsync(8000);});
    const timedOutRows=JSON.parse(screen.getByTestId("observed-transcript").textContent||"[]");
    expect(timedOutRows.find((row:any)=>row.text==="这批材料没有送到")?.delivery).toBe("unconfirmed");
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("这批材料没有送到");
    expect(api.send).toHaveBeenCalledTimes(1);
  });
  it("stays quiet while awaiting durable receipt, restores on >=8s timeout, and clears on late acceptance",async()=>{
    api.observeTranscript=true;await enter();await ready();
    vi.useFakeTimers();
    fireEvent.change(screen.getByRole("textbox"),{target:{value:"按回执判定"}});
    fireEvent.click(screen.getByRole("button",{name:"Send"}));const id=api.send.mock.calls[0][4];
    await act(async()=>api.sockets[api.sockets.length-1]!.callbacks.onEvent({type:"turn_start",data:{input:"按回执判定"}}));
    const inFlight=JSON.parse(screen.getByTestId("observed-transcript").textContent||"[]");
    expect(inFlight.filter((row:any)=>row.kind==="user").map((row:any)=>row.delivery)).toEqual(["sending"]);
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("");
    // After 8s with no user_message_accepted, surfaces unconfirmed and restores draft.
    await act(async()=>{await vi.advanceTimersByTimeAsync(8000);});
    const timedOut=JSON.parse(screen.getByTestId("observed-transcript").textContent||"[]");
    expect(timedOut.filter((row:any)=>row.kind==="user").map((row:any)=>row.delivery)).toEqual(["unconfirmed"]);
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("按回执判定");
    await act(async()=>api.sockets[api.sockets.length-1]!.callbacks.onEvent({type:"user_message_accepted",data:{session_id:api.sockets[api.sockets.length-1]!.id,client_message_id:id}}));
    const settled=JSON.parse(screen.getByTestId("observed-transcript").textContent||"[]");
    expect(settled.filter((row:any)=>row.kind==="user").map((row:any)=>row.delivery)).toEqual([undefined]);
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("");
  });
  it("retains unsent draft and recovers running/history/mode from ready without resending actions",async()=>{
    api.observeTranscript=true;await enter();await ready();
    fireEvent.change(screen.getByRole("textbox"),{target:{value:"已发送需求"}});fireEvent.click(screen.getByRole("button",{name:"Send"}));
    expect(api.send).toHaveBeenCalledTimes(1);
    fireEvent.change(screen.getByRole("textbox"),{target:{value:"未发送草稿"}});
    vi.useFakeTimers();const previous=api.sockets[api.sockets.length-1]!;
    await act(async()=>previous.callbacks.onClose({code:1006}));
    await act(async()=>{await vi.advanceTimersByTimeAsync(1000);});
    const next=api.sockets[api.sockets.length-1]!;expect(next).not.toBe(previous);
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("未发送草稿");
    await act(async()=>next.callbacks.onEvent({type:"ready",data:{session_id:next.id,mode:"auto",snapshot:{running:true,messages:[{role:"user",content:"已发送需求"},{role:"assistant",content:"服务器断线期间的进展"}]}}}));
    expect(screen.getByTestId("observed-transcript").textContent).toContain("服务器断线期间的进展");
    expect(screen.getByRole("button",{name:"Stop"})).toBeTruthy();
    expect(screen.queryByTestId("permission-mode-status")).toBeNull();
    expect(api.send).toHaveBeenCalledTimes(1);
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("未发送草稿");
  });
  it("caps retries at three and keeps submission locked if a reconnect lacks its authoritative snapshot",async()=>{
    await enter();await ready();vi.useFakeTimers();
    const initial=api.sockets.length;
    for(const delay of [1000,3000,8000]){
      await act(async()=>api.sockets[api.sockets.length-1]!.callbacks.onClose({code:1006}));
      await act(async()=>{await vi.advanceTimersByTimeAsync(delay);});
    }
    expect(api.sockets).toHaveLength(initial+3);
    await act(async()=>api.sockets[api.sockets.length-1]!.callbacks.onClose({code:1006}));
    await act(async()=>{await vi.advanceTimersByTimeAsync(60000);});expect(api.sockets).toHaveLength(initial+3);
    const last=api.sockets[api.sockets.length-1]!;
    await act(async()=>last.callbacks.onEvent({type:"ready",data:{session_id:last.id,mode:"auto"}}));
    fireEvent.change(screen.getByRole("textbox"),{target:{value:"还不能发送"}});
    expect((screen.getByRole("button",{name:"Send"}) as HTMLButtonElement).disabled).toBe(true);
    expect(api.send).not.toHaveBeenCalled();
  });
});

describe("HTTP history yields to ordered live snapshots", () => {
  const transcript = () => screen.queryByTestId("observed-transcript")?.textContent || "";
  const latestMessages = [{role:"user",content:"Current requested work"},{role:"assistant",content:"Ordered snapshot progress"}];
  async function snapshot(socket: (typeof api.sockets)[number]) {
    await act(async () => socket.callbacks.onEvent({type:"ready",data:{
      session_id:socket.id,mode:"interactive",snapshot:{messages:latestMessages,running:true},accepted_client_message_ids:[],
    }}));
    await act(async () => socket.callbacks.onEvent({type:"assistant_message",data:{text:"Progress after the snapshot"}}));
    expect(transcript()).toContain("Ordered snapshot progress");
    expect(transcript()).toContain("Progress after the snapshot");
  }

  it.each(["success","failure"])("preserves ordinary live content when its earlier HTTP read ends in %s", async (outcome) => {
    api.realSidebar=true;api.observeTranscript=true;
    api.saved=[
      {session_id:"history-origin",title:"History origin",workspace:"/history/a",agent:"cowork",updated_at:"2026-09-29T08:00:00Z",messages:1},
      {session_id:"history-target",title:"History destination",workspace:"/history/b",agent:"cowork",updated_at:"2026-09-28T08:00:00Z",messages:1},
    ];
    const old=deferred<any[]>();
    api.messages.mockImplementation(id=>id==="history-target"?old.promise:Promise.resolve([]));
    await enter();await ready();
    fireEvent.click(await screen.findByText("History destination"));
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.id).toBe("history-target"));
    const socket=api.sockets[api.sockets.length-1]!;
    await snapshot(socket);
    // This is the real App HTTP callback, not a hydration-hook-only simulation.
    await act(async()=>{if(outcome==="success")old.resolve([{role:"assistant",content:"Obsolete HTTP reply"}]);else old.reject(new Error("obsolete read failed"));});
    expect(transcript()).toContain("Ordered snapshot progress");
    expect(transcript()).toContain("Progress after the snapshot");
    expect(transcript()).not.toContain("Obsolete HTTP reply");
    expect(screen.getByTestId("app-root").getAttribute("data-session")).toBe(socket.id);
    expect(screen.getByRole("button",{name:"Stop"})).toBeTruthy();
    expect(api.send).not.toHaveBeenCalled();
  });

  it("retires an in-flight history read when choosing a new workspace without loading another history", async () => {
    api.realSidebar=true;api.observeTranscript=true;
    api.saved=[
      {session_id:"folder-origin",title:"Folder origin",workspace:"/history/a",agent:"cowork",updated_at:"2026-09-29T08:00:00Z",messages:1},
      {session_id:"folder-pending",title:"Folder pending history",workspace:"/history/b",agent:"cowork",updated_at:"2026-09-28T08:00:00Z",messages:1},
    ];
    const old=deferred<any[]>();
    api.messages.mockImplementation(id=>id==="folder-pending"?old.promise:Promise.resolve([]));
    api.openWorkspace.mockResolvedValue({ok:true,path:"/tmp/kdna-space",git_branch:null});
    await enter();await ready();
    fireEvent.click(await screen.findByText("Folder pending history"));
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.id).toBe("folder-pending"));
    await waitFor(()=>expect(api.messages).toHaveBeenCalledWith("folder-pending"));
    // This entry creates a fresh SID without getSessionMessages or another history ticket.
    // It must invalidate the pending owner's ticket even before a new render/WS can help.
    fireEvent.click(screen.getByTestId("space-menu"));
    fireEvent.click(screen.getByTestId("space-choose-folder"));
    await waitFor(()=>expect(api.openWorkspace).toHaveBeenCalled());
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.id).not.toBe("folder-pending"));
    const fresh=api.sockets[api.sockets.length-1]!;
    expect(fresh.id).not.toBe("folder-origin");
    expect(api.messages.mock.calls.some(([id])=>id===fresh.id)).toBe(false);
    await act(async()=>fresh.callbacks.onEvent({type:"ready",data:{session_id:fresh.id,mode:"interactive",
      snapshot:{messages:[{role:"assistant",content:"New folder conversation"}],running:false}}}));
    expect(transcript()).toContain("New folder conversation");
    await act(async()=>old.resolve([{role:"assistant",content:"Old folder late history"}]));
    expect(transcript()).toContain("New folder conversation");
    expect(transcript()).not.toContain("Old folder late history");
    expect(screen.getByTestId("app-root").getAttribute("data-session")).toBe(fresh.id);
    expect(api.send).not.toHaveBeenCalled();
  });

  it("preserves the dedicated assistant's live snapshot over its delayed opening history", async () => {
    api.realSidebar=true;api.observeTranscript=true;
    const sid="assistant-history-target",old=deferred<any[]>();
    api.messages.mockImplementation(id=>id===sid?old.promise:Promise.resolve([]));
    vi.stubGlobal("fetch",async(url:RequestInfo|URL)=>{
      const path=new URL(String(url),"http://test").pathname;
      if(path==="/v1/super-assistant")return {ok:true,json:async()=>({ok:true,authenticated:true,context:"history-account",identity:{id:"sa-"+"a".repeat(32),name:"History assistant",created_at:1,updated_at:1}})} as Response;
      if(path==="/v1/super-assistant/conversation"){
        api.assistantSession=true;
        return {ok:true,json:async()=>({ok:true,session_id:sid,workspace:"/history/assistant"})} as Response;
      }
      throw new Error("test forbids unrelated network");
    });
    await enter();await ready();
    const entry=await screen.findByTestId("nav-super-assistant");
    await waitFor(()=>expect(entry.textContent).toContain("History assistant"));
    fireEvent.click(entry);
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.id).toBe(sid));
    const socket=api.sockets[api.sockets.length-1]!;
    await snapshot(socket);
    await act(async()=>old.resolve([{role:"assistant",content:"Obsolete assistant HTTP reply"}]));
    expect(transcript()).toContain("Ordered snapshot progress");
    expect(transcript()).toContain("Progress after the snapshot");
    expect(transcript()).not.toContain("Obsolete assistant HTTP reply");
    expect(screen.getByTestId("app-root").getAttribute("data-session")).toBe(sid);
    expect(api.send).not.toHaveBeenCalled();
  });
});

describe("session entry sequencing", () => {
  it.each(["context-before-sessions", "sessions-before-context"])("restores an ordinary reload after assistant context settles (%s)", async order => {
    api.realSidebar = true; api.observeTranscript = true;
    localStorage.setItem("kdnawork:last-conversation-kind", "ordinary");
    const sid = "ordinary-context-reload", body = "Ordinary saved work survives account context resolution";
    const saved = [{ session_id: sid, title: "Saved ordinary work", workspace: "", agent: "cowork", updated_at: "2026-10-08", messages: 1 }];
    const context = deferred<Response>(), sessions = deferred<any[]>(), history = deferred<any[]>();
    api.sessions.mockReturnValue(sessions.promise);
    api.messages.mockImplementation(id => id === sid ? history.promise : Promise.resolve([]));
    const identityReads = vi.fn(), conversationOpens = vi.fn();
    vi.stubGlobal("fetch", async (url: RequestInfo | URL) => {
      const path = new URL(String(url), "http://test").pathname;
      if (path === "/v1/super-assistant") { identityReads(); return context.promise; }
      if (path === "/v1/super-assistant/conversation") conversationOpens();
      throw new Error("test forbids unrelated network");
    });
    render(<App />);
    await waitFor(() => expect(identityReads).toHaveBeenCalledTimes(1));
    // Let the ordinary entry's settings continuation run before either controlled read.
    // These are real hook/API promises: no mocked pending flag or source-shape assertion.
    await act(async () => {});
    const resolveContext = () => context.resolve({ ok: true, json: async () => ({ ok: true, authenticated: true,
      context: "ordinary-reload-account", identity: { id: "sa-" + "e".repeat(32), name: "Reload assistant", created_at: 1, updated_at: 1 } }) } as Response);
    if (order === "context-before-sessions") {
      await act(async () => { resolveContext(); });
      await act(async () => { sessions.resolve(saved); });
    } else {
      await act(async () => { sessions.resolve(saved); });
      await act(async () => { resolveContext(); });
    }
    await act(async () => { history.resolve([{ role: "assistant", content: body }]); });
    await waitFor(() => expect(api.sockets[api.sockets.length - 1]?.id).toBe(sid));
    const socket = api.sockets[api.sockets.length - 1]!;
    // Match the browser fixture's ready event: HTTP remains the history source.
    await act(async () => socket.callbacks.onEvent({ type: "ready", data: { session_id: sid, mode: "interactive" } }));
    expect(screen.getByTestId("observed-transcript").textContent).toContain(body);
    expect(screen.getByTestId("app-root").getAttribute("data-session")).toBe(sid);
    expect(screen.getByTestId("nav-super-assistant").getAttribute("aria-current")).not.toBe("page");
    expect(conversationOpens).not.toHaveBeenCalled();
    expect(api.send).not.toHaveBeenCalled();
  });
  it("keeps the selected ordinary conversation when identity Retry finishes after entry initialization", async () => {
    api.realSidebar = true; api.observeTranscript = true;
    const latest = "retry-latest-B", selected = "retry-selected-C", reply = "C remains the selected ordinary work";
    api.saved = [
      { session_id: latest, title: "Latest ordinary B", workspace: "", agent: "cowork", updated_at: "2026-10-08", messages: 1 },
      { session_id: selected, title: "Selected ordinary C", workspace: "", agent: "cowork", updated_at: "2026-10-07", messages: 1 },
    ];
    api.messages.mockImplementation(async id => [{ role: "assistant", content: id === selected ? reply : "Latest B saved work" }]);
    const identity = { id: "sa-" + "f".repeat(32), name: "Retry assistant", created_at: 1, updated_at: 1 };
    const retried = deferred<Response>(); let reads = 0;
    vi.stubGlobal("fetch", async (url: RequestInfo | URL) => {
      const path = new URL(String(url), "http://test").pathname;
      if (path === "/v1/super-assistant") {
        if (++reads > 1) return retried.promise;
        return { ok: true, json: async () => ({ ok: true, authenticated: true, context: "ordinary-retry-context", identity }) } as Response;
      }
      throw new Error("test forbids unrelated network");
    });
    // Observe the real hook's explicit retry action without replacing its pending/error/epoch
    // behavior or navigating away from C to the dedicated assistant conversation.
    const useActualAssistant = assistantHooks.useSuperAssistant;
    let retryIdentity!: () => void;
    vi.spyOn(assistantHooks, "useSuperAssistant").mockImplementation(ready => {
      const assistant = useActualAssistant(ready); retryIdentity = assistant.retry; return assistant;
    });
    await enter(); await ready();
    fireEvent.click(await screen.findByText("Selected ordinary C"));
    await waitFor(() => expect(api.sockets[api.sockets.length - 1]?.id).toBe(selected));
    await waitFor(() => expect(screen.getByTestId("observed-transcript").textContent).toContain(reply));
    const current = api.sockets[api.sockets.length - 1]!;
    await act(async () => current.callbacks.onEvent({ type: "ready", data: { session_id: selected, mode: "interactive" } }));
    const socketsBeforeRetry = api.sockets.length;
    api.messages.mockClear();
    await act(async () => { retryIdentity(); });
    await waitFor(() => expect(reads).toBe(2));
    expect(screen.getByTestId("app-root").getAttribute("data-session")).toBe(selected);
    await act(async () => { retried.resolve({ ok: true, json: async () => ({ ok: true, authenticated: true,
      context: "ordinary-retried-context", identity }) } as Response); });
    await waitFor(() => expect(api.sockets.length).toBeGreaterThan(socketsBeforeRetry));
    const resumed = api.sockets[api.sockets.length - 1]!;
    expect(resumed.id).toBe(selected);
    await act(async () => resumed.callbacks.onEvent({ type: "ready", data: { session_id: selected, mode: "interactive",
      snapshot: { messages: [{ role: "assistant", content: reply }], running: false }, accepted_client_message_ids: [] } }));
    expect(screen.getByTestId("app-root").getAttribute("data-session")).toBe(selected);
    expect(screen.getByTestId("observed-transcript").textContent).toContain(reply);
    expect(api.messages).not.toHaveBeenCalledWith(latest);
    expect(screen.getByTestId("nav-super-assistant").getAttribute("aria-current")).not.toBe("page");
    expect(api.send).not.toHaveBeenCalled();
  });
  it("stops bounded health retries with an honest error and an explicit recovery action", async () => {
    vi.useFakeTimers(); api.health.mockRejectedValue(new TypeError("Load failed"));
    render(<App />);
    await act(async () => { await vi.advanceTimersByTimeAsync(21_000); });
    expect(api.health).toHaveBeenCalledTimes(41);
    expect(screen.getByTestId("boot-error").textContent).toContain("Could not reach the backend service.");
    expect(api.inbox).not.toHaveBeenCalled(); expect(api.sockets).toHaveLength(0);
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
    expect(api.health).toHaveBeenCalledTimes(41);
    api.health.mockResolvedValue(health); fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await act(async () => {}); vi.useRealTimers();
    // D1: the recovery lands on a usable first screen — no folder dialog in front of it.
    await waitFor(() => expect(api.sockets).toHaveLength(1));
    expect(screen.queryByRole("dialog", { name: "folder" })).toBeNull();
    expect(screen.queryByTestId("boot-error")).toBeNull();
    expect(api.health).toHaveBeenCalledTimes(42);
  });
  it("does not read pending state before health, or while the first session connects", async () => {
    const pending = deferred<typeof health>(); api.health.mockReturnValue(pending.promise);
    render(<App />); await act(async () => {});
    expect(api.inbox).not.toHaveBeenCalled(); expect(api.unattended).not.toHaveBeenCalled();
    await act(async () => pending.resolve(health));
    // D1: Cowork goes straight to its (orphan) first session instead of a folder dialog.
    expect(screen.queryByRole("dialog", { name: "folder" })).toBeNull();
    expect(screen.queryByTestId("permission-mode-status")).toBeNull();
    await waitFor(() => expect(api.sockets).toHaveLength(1));
    // The session is real now, so the pending-state reads follow (they used to be held back by
    // the folder dialog, which is exactly what D1 removed).
    await waitFor(() => expect(api.inbox).toHaveBeenCalled());
  });
  it("settles delayed first-run settings before exposing exactly one entry dialog", async () => {
    const pending = deferred<typeof settings>(); api.settings.mockReturnValue(pending.promise);
    render(<App />); await act(async () => {});
    expect(screen.queryByRole("dialog")).toBeNull();
    await act(async () => pending.resolve({ ...settings, onboarded: false }));
    // The reveal waits for the splash finale / first connect; give it room rather than the
    // 1s default now that no folder dialog pre-latches the UI as ready.
    await screen.findByRole("dialog", { name: "setup" }, { timeout: 3000 });
    expect(screen.getAllByRole("dialog")).toHaveLength(1);
    expect(api.inbox).not.toHaveBeenCalled();
    api.settings.mockResolvedValue({ ...settings, onboarded: true });
    fireEvent.click(screen.getByRole("button", { name: "skip setup" }));
    // Skipping setup must not stack a second entry dialog: the Cowork first screen is the app.
    await waitFor(() => expect(api.sockets).toHaveLength(1));
    expect(screen.queryByRole("dialog")).toBeNull();
  });
  it("waits for login status and login completion before any session reads", async () => {
    const pending = deferred<any>(); api.wall.mockReturnValue(pending.promise);
    render(<App />); await act(async () => {});
    expect(api.inbox).not.toHaveBeenCalled(); expect(screen.queryByRole("dialog")).toBeNull();
    await act(async () => pending.resolve({ enabled: true, signed_in: false }));
    await screen.findByRole("dialog", { name: "login" });
    expect(api.inbox).not.toHaveBeenCalled(); expect(api.unattended).not.toHaveBeenCalled();
    api.wall.mockResolvedValue({ enabled: true, signed_in: true });
    fireEvent.click(screen.getByRole("button", { name: "finish login" }));
    await waitFor(() => expect(api.sockets).toHaveLength(1));
    expect(screen.queryByRole("dialog", { name: "folder" })).toBeNull();
  });
  it("holds restored sessions until account status resolves and keeps scratch adoption on one socket", async () => {
    api.saved = [{ session_id: "restored", agent: "cowork", workspace: "/test/saved", updated_at: "2026-09-09" }];
    const pending = deferred<any>(); api.wall.mockReturnValue(pending.promise);
    render(<App />); await act(async () => {});
    expect(api.sockets).toHaveLength(0); expect(api.inbox).not.toHaveBeenCalled();
    await act(async () => pending.resolve({ enabled: true, signed_in: true }));
    await waitFor(() => expect(api.sockets).toHaveLength(1));
    const socket = api.sockets[0];
    await act(async () => socket.callbacks.onEvent({ type: "ready", data: {
      session_id: socket.id, mode: "interactive", workspace: "/test/server-scratch",
    } }));
    expect(api.sockets).toHaveLength(1); expect(socket.close).not.toHaveBeenCalled();
  });
  it("reads the base space itself as the DEFAULT space, not as its folder name (step 3)", async () => {
    // The server reports configured roots with a literal "~" ("~/.kdnawork") while a session's
    // workspace is absolute. A session whose space IS the product's own root used to print
    // ".kdnawork" — the default space announcing itself by its folder name.
    api.settings.mockResolvedValue({
      ...settings,
      base_space: "~/.kdnawork",
      scratch_base: "~/.kdnawork/sessions",
    });
    await enter();
    const socket = api.sockets[0];
    await act(async () => socket.callbacks.onEvent({ type: "ready", data: {
      session_id: socket.id, mode: "interactive", workspace: "/Users/example/.kdnawork",
    } }));
    await act(async () => {});
    expect(screen.getByTestId("space-menu").textContent).toContain("Default space");
    expect(screen.getByTestId("space-menu").textContent).not.toContain(".kdnawork");
  });
  // B2 (Owner R15, 2026-09-21): the first screen is the state the decision exists for. Before this,
  // an empty conversation drew NO band at all (D18), so all six facts were unreadable and there was
  // no visible control on the screen — "you have to click something before you can find out whether
  // anything needs you". This asserts the two halves of R15 on the real first screen.
  it("first screen keeps one overview door and omits superseded top-strip facts", async () => {
    await enter();
    await ready();
    await act(async () => {});
    // D18 kept: an empty conversation still prints no title (the hero says what the screen is for).
    expect(screen.queryByTestId("session-title")).toBeNull();
    // Owner 2026-09-24 moved these duplicate facts into the overview; the single door remains.
    expect(screen.getByTestId("session-head")).toBeTruthy();
    expect(screen.getByTestId("resident-head")).toBeTruthy();
    for (const id of ["pending", "background", "changes"]) {
      expect(screen.queryByTestId(`resident-fact-${id}`)).toBeNull();
    }
    expect(screen.getAllByTestId("hud-toggle")).toHaveLength(1);
    // Exercise Escape from its actual visible conversation trigger. A key dispatched
    // on window has no focused UI owner and does not model a user keypress.
    expect(screen.queryByTestId("hud-panel")).toBeNull();
    const trigger=screen.getByTestId("hud-toggle");
    fireEvent.click(trigger);
    const panel=screen.getByTestId("hud-panel");
    for(const node of [trigger,panel])vi.spyOn(node,"getClientRects").mockReturnValue([node.getBoundingClientRect()] as unknown as DOMRectList);
    trigger.focus();
    fireEvent.keyDown(trigger, { key: "Escape" });
    await waitFor(() => expect(screen.queryByTestId("hud-panel")).toBeNull());
    expect(document.activeElement).toBe(trigger);
  });
  it("a dead backend keeps the boot error's own words, never String(error)", async () => {
    // R3 语言一致（读于 378cb4d9）：`setBootError(String(error))` 会把 JS 的 `Error: ` 前缀
    // 一起印在启动失败屏上。这里让 health 一直失败、把 40 次 500ms 重试走完，断言屏上剩下的
    // 是**错误自己那句话**。
    vi.useFakeTimers();
    api.health.mockRejectedValue(new Error("sidecar did not answer"));
    render(<App />);
    await act(async () => { await vi.advanceTimersByTimeAsync(21_000); });
    const alert = screen.getByTestId("boot-error");
    expect(alert.textContent).toContain("sidecar did not answer");
    expect(alert.textContent).not.toContain("Error: ");
  });

  // ── **F-20 口径落到启动失败屏（2026-09-27 第 40 回合）** ────────────────────────────────────
  // 可见那一行是产品自己的话；失败**原话**进「原始」折叠（默认收起）。R3 那条**一个字没改**：
  // 它读 `alert.textContent`（含折叠里的文字）⇒ 上面那条照旧通过；这里补两条**新的**判据。
  it("F-20: the boot screen keeps the human line and folds the raw words away", async () => {
    vi.useFakeTimers();
    api.health.mockRejectedValue(new TypeError("Load failed"));
    render(<App />);
    await act(async () => { await vi.advanceTimersByTimeAsync(21_000); });
    const alert = screen.getByTestId("boot-error");
    // ① **默认收起**：读者第一眼只看得到人话（jsdom 里 `open` 就是 DOM 的真实属性）。
    const fold = screen.getByTestId("boot-error-raw") as HTMLDetailsElement;
    expect(fold.open).toBe(false);
    // 折叠标题＝**既有词条**（本文件跑在 en 下 ⇒ 逐字就是词条自己的值，不是新写的一句）。
    expect(fold.querySelector("summary")!.textContent).toBe(i18n.t("transcript.raw"));
    // ② **折叠之外不得出现机器词**：把折叠整段的文本从 alert 的可见文本里剔掉，剩下的必须是人话。
    const visible = (alert.textContent || "").replace(fold.textContent || "", "");
    expect(visible).toContain("Could not reach the backend service.");
    expect(visible).not.toContain("Load failed");
    expect(visible).not.toContain("Error: ");
    // ③ **R3 的两条**（原话在、`Error: ` 不在）在这个夹具上也成立——就写在同一条里当对照。
    expect(alert.textContent).toContain("Load failed");
    // ④ 恢复动作仍在（刷新＝重跑一次有界的健康重试）。
    expect(screen.getByRole("button", { name: "Refresh" })).toBeTruthy();
  });
  it("keeps real post-entry errors visible and refresh recoverable", async () => {
    await enter(); await ready(); api.inbox.mockRejectedValue(new Error("actual inbox outage"));
    const input=screen.getByRole("textbox") as HTMLTextAreaElement;
    fireEvent.change(input,{target:{value:"Keep typing this draft"}});input.focus();
    await announce(INBOX_CHANGED); await screen.findByText(/actual inbox outage/);
    // R3 语言一致（读于 378cb4d9）：失败面显示**错误自己的那句话**，不再带 `String(Error)`
    // 的 `Error: ` 前缀（那是把 JS 的打印形状摆给人看）。
    expect(screen.getByTestId("prompt-response-error").textContent).not.toContain("Error: ");
    expect(document.activeElement).toBe(input);
    expect(input.value).toBe("Keep typing this draft");
    api.inbox.mockResolvedValue([]); fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(screen.queryByTestId("prompt-response-error")).toBeNull());
  });
  it("ignores old inbox errors across setup, preserving the mounted draft and fail-closed mode", async () => {
    await enter(); await ready(); const box = screen.getByRole("textbox") as HTMLTextAreaElement;
    const oldSocket = api.sockets[0];
    fireEvent.change(box, { target: { value: "retained draft" } });
    const pending = deferred<any[]>(); api.inbox.mockReturnValue(pending.promise);
    await announce(INBOX_CHANGED); await announce("coworker:open-onboarding");
    await screen.findByRole("dialog", { name: "setup" });
    expect(screen.queryByTestId("permission-mode-status")).toBeNull();
    await act(async () => pending.reject(new Error("obsolete inbox failure")));
    expect(screen.queryByTestId("prompt-response-error")).toBeNull();
    api.inbox.mockResolvedValue([]); fireEvent.click(screen.getByRole("button", { name: "skip setup" }));
    const restoredBox = screen.getByRole("textbox") as HTMLTextAreaElement;
    expect(restoredBox.value).toBe("retained draft");
    expect((screen.getByRole("button", { name: "Send" }) as HTMLButtonElement).disabled).toBe(true);
    await act(async () => oldSocket.callbacks.onEvent({ type: "mode_changed", data: { session_id: oldSocket.id, mode: "auto" } }));
    expect((screen.getByRole("button", { name: "Send" }) as HTMLButtonElement).disabled).toBe(true);
    await ready("INVALID"); fireEvent.keyDown(restoredBox, { key: "Enter" }); expect(api.send).not.toHaveBeenCalled();
    await ready(); expect((screen.getByRole("button", { name: "Send" }) as HTMLButtonElement).disabled).toBe(false);
  });
  it("a refused permission-mode change keeps the product's words, never String(error)", async () => {
    // R3 语言一致（读于 378cb4d9）：`changeMode` 的 catch 过去是 `setModeError(String(error))`，
    // 于是 alert 里出现 JS 的打印前缀 `Error: 连接暂时中断…`（内容已是产品语言，前缀是机器的）。
    // 这里点一次真实的权限模式选择：本 harness 的假 Session 没有 `sessionId`，守卫会抛我们自己的
    // 产品句 —— 断言它**原样**上屏、不带 `Error: `。
    await enter(); await ready();
    fireEvent.click(screen.getByTestId("permission-menu"));
    const option = screen.getByTestId("mode-menu").querySelector("button:not([disabled])") as HTMLButtonElement;
    fireEvent.click(option);
    const status = await screen.findByTestId("permission-mode-status");
    expect(status.textContent).toContain(i18n.t("composer.modeDisconnected"));
    expect(status.textContent).not.toContain("Error: ");
  });
  it("invalidates pending requests when an account gate reopens", async () => {
    await enter(); await ready(); const old = deferred<any[]>(); api.inbox.mockReturnValue(old.promise);
    await announce(INBOX_CHANGED); api.wall.mockResolvedValue({ enabled: true, signed_in: false });
    await announce(WALL_CHANGED); await screen.findByRole("dialog", { name: "login" });
    await act(async () => old.reject(new Error("previous account request")));
    api.inbox.mockResolvedValue([]); fireEvent.click(screen.getByRole("button", { name: "finish login" }));
    await act(async () => {}); expect(screen.queryByTestId("prompt-response-error")).toBeNull();
  });
  it("offers connection retry when the signed-out screen loses its local status", async () => {
    api.wall.mockResolvedValue({ enabled: true, signed_in: false }); render(<App />);
    await screen.findByRole("dialog", { name: "login" }); api.wall.mockRejectedValue(new Error("account unavailable"));
    await announce(WALL_CHANGED);
    expect(await screen.findByTestId("boot-error")).toBeTruthy();
    expect(screen.queryByRole("dialog", { name: "login" })).toBeNull();
    expect(api.sockets).toHaveLength(0); expect(api.inbox).not.toHaveBeenCalled();
  });
  it("uses the verified wall result when the duplicate account status read would fail", async () => {
    api.wall.mockResolvedValue({ enabled: true, signed_in: false }); render(<App />);
    await screen.findByRole("dialog", { name: "login" });
    api.verifiedWallCompletion = {
      enabled: true, signed_in: true, identity_state:"VERIFIED_ONLINE", user_id:"test-user", email:"",
      offline:false, access_expires_at:0, access_expired:false,
    };
    api.wall.mockResolvedValue(null);
    const calls = api.wall.mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: "finish login" }));
    await waitFor(() => expect(api.settings).toHaveBeenCalled());
    expect(screen.queryByRole("dialog", { name: "login" })).toBeNull();
    expect(api.wall).toHaveBeenCalledTimes(calls);
    api.verifiedWallCompletion = null;
    api.wall.mockResolvedValue({ enabled: true, signed_in: false, identity_state:"EXPIRED" });
    await announce(WALL_CHANGED);
    expect(await screen.findByRole("dialog", { name: "login" })).toBeTruthy();
  });

  it("reveals a cold verified app even when the splash finale cannot deliver a paint callback", async () => {
    api.pausedBrandFinale = true;
    await enter(); await ready();
    expect(await screen.findByTestId("paused-boot-finale")).toBeTruthy();
    await waitFor(() => expect(screen.queryByTestId("paused-boot-finale")).toBeNull(), { timeout: 3_500 });
    expect(screen.queryByRole("dialog", { name: "login" })).toBeNull();
  });
  it("checks local account state on focus and delegates overlapping reconnect events once", async () => {
    vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    const account = { enabled: true, signed_in: true, user_id: "same-user", region: "overseas" };
    api.wall.mockResolvedValue(account);
    await enter(); await ready();
    const readsBeforeFocus = api.wall.mock.calls.length;
    await announce("focus");
    expect(api.wall.mock.calls.length).toBeGreaterThan(readsBeforeFocus);
    expect(api.wallRefresh).not.toHaveBeenCalled();

    const online = deferred<{ ok: boolean }>();
    api.wallRefresh.mockReturnValueOnce(online.promise);
    await act(async () => {
      window.dispatchEvent(new Event("online"));
      window.dispatchEvent(new Event("focus"));
      window.dispatchEvent(new Event("online"));
    });
    expect(api.wallRefresh).toHaveBeenCalledTimes(1);
    expect(api.wallRefresh).toHaveBeenCalledWith("reconnect");
    const readsDuringReconnect = api.wall.mock.calls.length;
    await act(async () => online.resolve({ ok: true }));
    expect(api.wall.mock.calls.length).toBeGreaterThan(readsDuringReconnect);
    expect(screen.queryByRole("dialog", { name: "login" })).toBeNull();
  });
  it("closes the old connection when a different account is seen in another window", async () => {
    vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    const account = { enabled: true, signed_in: true, user_id: "first-user", region: "overseas" };
    api.wall.mockResolvedValue(account);
    await enter(); await ready();
    const former = api.sockets[api.sockets.length - 1]!;
    api.wall.mockResolvedValue({ ...account, user_id: "second-user" });
    await announce("focus");
    await waitFor(() => expect(api.sockets[api.sockets.length - 1]?.id).not.toEqual(former.id));
    expect(former.close).toHaveBeenCalled();
    expect(api.wallRefresh).not.toHaveBeenCalled();
  });
  it("holds business reads and events behind the account wall, then loads settings before connecting", async () => {
    api.saved=[{session_id:"previous-session",agent:"cowork",workspace:"/previous",updated_at:1}];
    api.wall.mockResolvedValue({enabled:true,signed_in:false}); render(<App />);
    await screen.findByRole("dialog",{name:"login"});
    for(const request of [api.settings,api.sessions,api.recents,api.personas,api.preview,api.events,api.messages]) expect(request).not.toHaveBeenCalled();
    expect(api.sockets).toHaveLength(0);
    const settingsRead=deferred<any>(); api.settings.mockReturnValue(settingsRead.promise);
    api.wall.mockResolvedValue({enabled:true,signed_in:true});
    fireEvent.click(screen.getByRole("button",{name:"finish login"}));
    await waitFor(()=>expect(api.settings).toHaveBeenCalled());
    expect(api.sockets).toHaveLength(0);
    await act(async()=>settingsRead.resolve(settings));
    await waitFor(()=>expect(api.sockets.length).toBeGreaterThan(0));
    expect(api.sockets[0].id).toBe("previous-session");
    expect(api.events).toHaveBeenCalled();
  });
  it("closes business event and preview activity when the account wall returns", async () => {
    await enter(); await ready();
    const oldEvent=api.events.mock.calls[api.events.mock.calls.length-1][0];
    const stopEvents=api.events.mock.results[api.events.mock.results.length-1].value;
    api.wall.mockResolvedValue({enabled:true,signed_in:false});
    await announce(WALL_CHANGED); await screen.findByRole("dialog",{name:"login"});
    expect(stopEvents).toHaveBeenCalled();
    for(const request of [api.settings,api.sessions,api.recents,api.personas,api.preview,api.events]) request.mockClear();
    vi.useFakeTimers();
    await act(async()=>{
      oldEvent({type:"data_changed",data:{scope:"sessions"}});
      await vi.advanceTimersByTimeAsync(5_000);
    });
    for(const request of [api.settings,api.sessions,api.recents,api.personas,api.preview,api.events]) expect(request).not.toHaveBeenCalled();
  });
  it.each([null, {}, { enabled: true, signed_in: false, vault_unavailable: true }])("keeps unfinished startup behind connection retry (%j)", async status => {
    api.wall.mockResolvedValue(status); render(<App />);
    const failure = await screen.findByTestId("boot-error");
    expect(failure.textContent).toContain(i18n.t("panel.connectFailed"));
    expect(screen.queryByRole("dialog", { name: "login" })).toBeNull();
    expect(api.sockets).toHaveLength(0); expect(api.inbox).not.toHaveBeenCalled();
    expect(api.sessions).not.toHaveBeenCalled();
    api.wall.mockResolvedValue({ enabled: true, signed_in: true, region: "overseas", user_id: "first-user" });
    fireEvent.click(within(failure).getByRole("button", { name: i18n.t("common.refresh") }));
    await waitFor(() => expect(api.sockets.length).toBeGreaterThan(0));
  });

  it("suspends private reads, then restores the chosen conversation and draft for the same wall subject with a fresh context", async () => {
    vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    api.realSidebar = true;
    api.saved = [
      { session_id: "newer-saved", title: "Newer saved task", workspace: "", agent: "cowork", updated_at: "2026-12-01", messages: 1 },
      { session_id: "selected-private", title: "Selected private task", workspace: "", agent: "cowork", updated_at: "2026-11-30", messages: 1 },
    ];
    const identity = { id: "sa-" + "c".repeat(32), name: "Recovery assistant", created_at: 1, updated_at: 1 };
    const account = { enabled: true, signed_in: true, user_id: "stable-user", region: "overseas" };
    let context = "first-context";
    let authenticated = true;
    vi.stubGlobal("fetch", vi.fn(async (url: RequestInfo | URL) => {
      if (new URL(String(url), "http://test").pathname === "/v1/super-assistant") {
        return { ok: true, json: async () => authenticated ? { ok: true, authenticated, context, identity } :
          { ok: true, authenticated, identity: null } } as Response;
      }
      throw new Error("test forbids unrelated network");
    }));
    api.wall.mockResolvedValue(account);
    await enter(); await ready();
    fireEvent.click(await screen.findByText("Selected private task", { exact: true }));
    await waitFor(() => expect(lastItem(api.sockets)?.id).toBe("selected-private")); await ready();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Keep this unsent ordinary draft" } });
    const old = lastItem(api.sockets)!;
    const stopEvents = lastItem(api.events.mock.results)?.value;
    const oldMonitor = deferred<any>();
    api.wall.mockReturnValueOnce(oldMonitor.promise);
    await announce("focus");
    api.wall.mockResolvedValue(null);
    await announce("focus");
    const failure = await screen.findByTestId("boot-error");
    expect(screen.queryByTestId("app-root")).toBeNull();
    expect(screen.queryByRole("dialog", { name: "login" })).toBeNull();
    expect(old.close).toHaveBeenCalled();
    expect(stopEvents).toHaveBeenCalled();
    await act(async () => oldMonitor.resolve(account));
    expect(screen.getByTestId("boot-error")).toBe(failure);
    api.sessions.mockClear();
    api.messages.mockClear();
    await announce(INBOX_CHANGED);
    expect(api.sessions).not.toHaveBeenCalled();
    expect(api.messages).not.toHaveBeenCalled();
    authenticated = false;
    api.wall.mockResolvedValue(account);
    await act(async () => fireEvent.click(within(failure).getByRole("button", { name: i18n.t("common.refresh") })));
    const unconfirmed = await screen.findByTestId("boot-error");
    expect(screen.queryByTestId("app-root")).toBeNull();
    expect(lastItem(api.sockets)).toBe(old);
    expect(api.messages).not.toHaveBeenCalled();
    context = "fresh-context-for-the-same-user";
    authenticated = true;
    fireEvent.click(within(unconfirmed).getByRole("button", { name: i18n.t("common.refresh") }));
    await waitFor(() => expect(lastItem(api.sockets)).not.toBe(old));
    expect(lastItem(api.sockets)?.id).toBe("selected-private");
    await ready();
    expect(screen.getByRole("textbox")).toHaveProperty("value", "Keep this unsent ordinary draft");
    expect(api.send).not.toHaveBeenCalled();
  });

  it.each(["same account", "different account", "local asset rescue"])("allows verified expiry to reauthenticate through the wall (%s)", async action => {
    vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    const account = { enabled: true, signed_in: true, user_id: "expiring-user", region: "overseas", identity_state: "GRACE" };
    const identity = { id: "sa-" + "c".repeat(32), name: "Renewal assistant", created_at: 1, updated_at: 1 };
    let context = "expired-context";
    vi.stubGlobal("fetch", async (url: RequestInfo | URL) => {
      if (new URL(String(url), "http://test").pathname === "/v1/super-assistant") {
        return { ok: true, json: async () => ({ ok: true, authenticated: true, context, identity }) } as Response;
      }
      throw new Error("test forbids unrelated network");
    });
    api.wall.mockResolvedValue(account); await enter(); await ready();
    const former = lastItem(api.sockets)!;
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Draft from the expiring account" } });
    api.wall.mockResolvedValue({ ...account, signed_in: false, identity_state: "EXPIRED" });
    await announce("focus");
    const wall = await screen.findByRole("dialog", { name: "login" });
    expect(screen.queryByTestId("boot-error")).toBeNull();
    expect(screen.queryByTestId("app-root")).toBeNull();
    expect(former.close).toHaveBeenCalled();
    expect(screen.queryByDisplayValue("Draft from the expiring account")).toBeNull();
    if (action === "local asset rescue") {
      fireEvent.click(within(wall).getByRole("button", { name: "enter local asset rescue" }));
      expect(screen.getByRole("dialog", { name: "login" })).toBe(wall);
    }
    if (action === "same account") {
      api.verifiedWallCompletion = { ...account, user_id: "" } as WallStatus;
      await act(async () => fireEvent.click(within(wall).getByRole("button", { name: "finish login" })));
      expect(screen.getByRole("dialog", { name: "login" })).toBe(wall);
      expect(lastItem(api.sockets)).toBe(former);
    }
    context = "renewed-context";
    const verified = action === "different account" ? { ...account, region: "domestic" } : account;
    api.verifiedWallCompletion = verified as WallStatus;
    api.wall.mockResolvedValue(verified);
    fireEvent.click(within(wall).getByRole("button", { name: "finish login" }));
    await waitFor(() => expect(lastItem(api.sockets)).not.toBe(former)); await ready();
    if (action === "same account") {
      expect(lastItem(api.sockets)?.id).toBe(former.id);
      expect(screen.getByRole("textbox")).toHaveProperty("value", "Draft from the expiring account");
    } else {
      expect(screen.queryByDisplayValue("Draft from the expiring account")).toBeNull();
    }
    expect(api.send).not.toHaveBeenCalled();
  });

  it("reopens the account wall for verified rescue and discards the isolated draft", async () => {
    vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    const account = { enabled: true, signed_in: true, user_id: "rescue-owner", region: "overseas" };
    api.wall.mockResolvedValue(account); await enter(); await ready();
    const former = lastItem(api.sockets)!;
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Draft before rescue" } });
    api.wall.mockResolvedValue({ enabled: true, signed_in: false, identity_state: "RESCUE", user_id: "" });
    await announce("focus");
    const wall = await screen.findByRole("dialog", { name: "login" });
    expect(screen.queryByTestId("boot-error")).toBeNull();
    expect(screen.queryByTestId("app-root")).toBeNull();
    api.wall.mockResolvedValue(account);
    fireEvent.click(within(wall).getByRole("button", { name: "finish login" }));
    await waitFor(() => expect(lastItem(api.sockets)).not.toBe(former)); await ready();
    expect(screen.queryByDisplayValue("Draft before rescue")).toBeNull();
  });

  it("rechecks the selected protected assistant session under the renewed lease before reconnecting", async () => {
    api.realSidebar = true;
    const account = { enabled: true, signed_in: true, user_id: "assistant-owner", region: "overseas" };
    const identity = { id: "sa-" + "e".repeat(32), name: "Recovery assistant", created_at: 1, updated_at: 1 };
    const sid = "protected-recovery-session";
    let context = "lease-before-restart";
    vi.stubGlobal("fetch", async (url: RequestInfo | URL) => {
      const path = new URL(String(url), "http://test").pathname;
      if (path === "/v1/super-assistant") {
        return { ok: true, json: async () => ({ ok: true, authenticated: true, context, identity }) } as Response;
      }
      if (path === "/v1/super-assistant/conversation") {
        api.assistantSession = sid;
        return { ok: true, json: async () => ({ ok: true, session_id: sid, workspace: "" }) } as Response;
      }
      throw new Error("test forbids unrelated network");
    });
    api.wall.mockResolvedValue(account); await enter(); await ready();
    fireEvent.click(await screen.findByTestId("nav-super-assistant"));
    await waitFor(() => expect(lastItem(api.sockets)?.id).toBe(sid)); await ready();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Keep the assistant conversation draft" } });
    const old = lastItem(api.sockets)!;
    api.wall.mockResolvedValue(null); await announce(WALL_RECHECK);
    const failure = await screen.findByTestId("boot-error");
    api.assistantSession = false;
    const registry = deferred<typeof api.saved>();
    api.sessions.mockClear(); api.sessions.mockReturnValue(registry.promise);
    context = "lease-after-restart"; api.wall.mockResolvedValue(account);
    fireEvent.click(within(failure).getByRole("button", { name: i18n.t("common.refresh") }));
    await waitFor(() => expect(api.sessions).toHaveBeenCalled());
    expect(lastItem(api.sockets)).toBe(old);
    await act(async () => {
      api.assistantSession = sid;
      registry.resolve([{ session_id: sid, title: "Assistant recovery", workspace: "", agent: "cowork", updated_at: 1, messages: 1, assistant_id: identity.id }]);
    });
    await waitFor(() => expect(lastItem(api.sockets)).not.toBe(old));
    expect(lastItem(api.sockets)?.id).toBe(sid); await ready();
    expect(screen.getByRole("textbox")).toHaveProperty("value", "Keep the assistant conversation draft");
    expect(api.send).not.toHaveBeenCalled();
  });

  it("does not expose a retained draft when the interrupted account has really signed out", async () => {
    vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    const account = { enabled: true, signed_in: true, user_id: "signed-out-user", region: "overseas" };
    api.wall.mockResolvedValue(account); await enter(); await ready();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Prior signed-in draft" } });
    api.wall.mockResolvedValue(null); await announce("focus");
    const failure = await screen.findByTestId("boot-error");
    api.wall.mockResolvedValue({ enabled: true, signed_in: false, identity_state: "UNVERIFIED" });
    fireEvent.click(within(failure).getByRole("button", { name: i18n.t("common.refresh") }));
    await screen.findByRole("dialog", { name: "login" });
    expect(screen.queryByDisplayValue("Prior signed-in draft")).toBeNull();
  });

  it("clears preserved local draft storage when the recheck confirms a different region for the same id", async () => {
    vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    const account = { enabled: true, signed_in: true, user_id: "region-bound-id", region: "overseas" };
    api.wall.mockResolvedValue(account); await enter(); await ready();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Overseas draft" } });
    const former = lastItem(api.sockets)!;
    api.wall.mockResolvedValue(null); await announce("focus");
    const failure = await screen.findByTestId("boot-error");
    api.wall.mockResolvedValue({ ...account, region: "domestic" });
    fireEvent.click(within(failure).getByRole("button", { name: i18n.t("common.refresh") }));
    await waitFor(() => expect(lastItem(api.sockets)?.id).not.toBe(former.id)); await ready();
    expect(screen.queryByDisplayValue("Overseas draft")).toBeNull();
  });
});

describe("refreshed account gate cross-surface ownership", () => {
  function retainIdentityUntilAfterGate() {
    const identity = { id: "sa-" + "d".repeat(32), name: "Retained assistant", created_at: 1, updated_at: 1 };
    // Keep the old identity available through the gate commit, reproducing the window
    // before the identity hook's passive reset. The actual unread hook remains real.
    vi.spyOn(assistantHooks, "useSuperAssistant").mockReturnValue({
      snapshot: { ok: true, authenticated: true, context: "retained-account", identity },
      error: false, loading: false, pending: false, save: vi.fn(), retry: vi.fn(),
    });
    let refreshAccount: (() => Promise<void>) | undefined;
    const originalInterval = globalThis.setInterval;
    vi.spyOn(globalThis, "setInterval").mockImplementation(((handler: TimerHandler, timeout?: number, ...args: any[]) => {
      if (timeout === 60_000 && typeof handler === "function") refreshAccount = handler as () => Promise<void>;
      return originalInterval(handler, timeout, ...args);
    }) as typeof globalThis.setInterval);
    return {
      identity,
      async closeGate() {
        api.wall.mockResolvedValue({ enabled: true, signed_in: false });
        expect(refreshAccount).toBeDefined();
        await act(async () => { await refreshAccount!(); });
        expect(screen.getByRole("dialog", { name: "login" })).toBeTruthy();
      },
    };
  }

  it("stops reply-history proof and preserves unread receipts behind a refreshed gate and until session restoration finishes", async () => {
    const { identity, closeGate } = retainIdentityUntilAfterGate();
    api.realSidebar = true; api.observeTranscript = true;
    vi.spyOn(document, "hasFocus").mockReturnValue(true);
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(200);
    vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockReturnValue(200);
    const sid = "reply-gate-session", previous = `1:${"a".repeat(64)}`, revision = `2:${"b".repeat(64)}`;
    const key = `coworker:reply-reading:${encodeURIComponent(identity.id)}:session:${sid}`;
    localStorage.setItem(`coworker:reply-reading:${encodeURIComponent(identity.id)}:initialized`, "1");
    localStorage.setItem(key, previous);
    const messages = [{ role: "assistant", content: "Earlier reply" }, { role: "assistant", content: "Latest unread reply" }];
    const proof: SessionHistory = { messages, response_revision: revision, latest_response: { text: "Latest unread reply", ts: 1 } };
    const lateProof = deferred<SessionHistory>(); api.history.mockReturnValue(lateProof.promise);
    api.saved = [{ session_id: sid, title: "Unread saved task", workspace: "/synthetic/reply-gate", agent: "cowork", updated_at: 1, messages: 2, response_revision: revision }];
    api.messages.mockResolvedValue(messages);
    await enter();
    const socket = api.sockets[api.sockets.length - 1]!;
    await act(async () => socket.callbacks.onEvent({ type: "ready", data: { session_id: sid, mode: "interactive", snapshot: { messages, running: false }, accepted_client_message_ids: [] } }));
    await waitFor(() => expect(api.history).toHaveBeenCalledWith(sid));
    expect(screen.getByTestId(`session-activity-${sid}`).getAttribute("data-state")).toBe("unread");
    expect(localStorage.getItem(key)).toBe(previous);
    await closeGate();
    const requestsAtGate = api.history.mock.calls.length;
    await act(async () => { lateProof.resolve(proof); window.dispatchEvent(new Event("focus")); });
    expect(api.history).toHaveBeenCalledTimes(requestsAtGate);
    expect(localStorage.getItem(key)).toBe(previous);

    // Successful login alone does not mean the old transcript has been restored.
    const settingsRead = deferred<typeof settings>(); api.settings.mockReturnValue(settingsRead.promise);
    api.wall.mockResolvedValue({ enabled: true, signed_in: true });
    fireEvent.click(screen.getByRole("button", { name: "finish login" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "login" })).toBeNull());
    await act(async () => { window.dispatchEvent(new Event("focus")); });
    expect(api.history).toHaveBeenCalledTimes(requestsAtGate);
    expect(localStorage.getItem(key)).toBe(previous);
    api.history.mockResolvedValue(proof);
    await act(async () => { settingsRead.resolve(settings); });
    await waitFor(() => expect(localStorage.getItem(key)).toBe(revision));
    expect(api.history.mock.calls.length).toBeGreaterThan(requestsAtGate);
    expect(screen.queryByTestId(`session-activity-${sid}`)).toBeNull();
  });

  it.each(["sessions", "recents"])("discards a delayed %s persona-resume read when periodic account refresh closes the gate", async delayed => {
    const { closeGate } = retainIdentityUntilAfterGate();
    api.realSidebar = true; api.observeTranscript = true;
    const roster = (chatEnabled = true) => [
      { id: "cowork", name: "Cowork", family: "knowledge", enabled: true, surfaced: true },
      { id: "chat", name: "Chat", family: "chat", enabled: chatEnabled, surfaced: true },
    ];
    api.personas.mockResolvedValue(roster());
    api.saved = [{ session_id: "switch-source-chat", title: "Switch source Chat", workspace: "", agent: "chat", updated_at: 1, messages: 1, response_revision: null }];
    api.messages.mockResolvedValue([{ role: "assistant", content: "Keep the current Chat reply" }]);
    await enter(); await ready();
    expect(api.sockets[api.sockets.length - 1]?.agent).toBe("chat");
    api.saved = []; await announce(SESSIONS_CHANGED);
    await waitFor(() => expect(within(document.querySelector("nav.sidebar") as HTMLElement).queryByText("Switch source Chat")).toBeNull());
    const target = { session_id: "stale-cowork-target", workspace: "/stale/target", agent: "cowork", updated_at: "2026-10-08T01:00:00Z", response_revision: null };
    const sessionRead = deferred<any[]>(), recentRead = deferred<any[]>();
    api.sessions.mockClear(); api.recents.mockClear(); api.messages.mockClear();
    api.sessions.mockImplementation(() => delayed === "sessions" ? sessionRead.promise : Promise.resolve([target]));
    api.recents.mockImplementation(() => delayed === "recents" ? recentRead.promise : Promise.resolve([]));
    api.personas.mockResolvedValue(roster(false)); await announce(PERSONAS_CHANGED);
    await waitFor(() => expect(delayed === "sessions" ? api.sessions : api.recents).toHaveBeenCalled());
    await closeGate();
    const recentCallsAtGate = api.recents.mock.calls.length;
    await act(async () => { sessionRead.resolve([target]); recentRead.resolve([]); });
    expect(api.recents).toHaveBeenCalledTimes(recentCallsAtGate);
    expect(api.messages).not.toHaveBeenCalledWith(target.session_id);
    expect(screen.getByRole("dialog", { name: "login" })).toBeTruthy();
    expect(api.sockets[api.sockets.length - 1]?.agent).toBe("chat");
  });
});

describe("choosing a workspace for a new task", () => {
  it("can open an existing unlisted folder by path after canceling an unsent choice", async () => {
    const workspace = "/work/late-shift";
    api.openWorkspace.mockResolvedValue({ ok: true, path: workspace, git_branch: null });
    await enter(); await ready();

    function editPath() {
      fireEvent.click(screen.getByTestId("space-menu"));
      fireEvent.click(screen.getByTestId("space-enter-path"));
      return screen.getByTestId("space-folder-path");
    }
    fireEvent.change(editPath(), { target: { value: "/work/canceled" } });
    fireEvent.click(within(screen.getByTestId("space-popover")).getByRole("button", { name: "Cancel" }));
    expect(api.openWorkspace).not.toHaveBeenCalled();

    fireEvent.change(editPath(), { target: { value: workspace } });
    fireEvent.click(within(screen.getByTestId("space-popover")).getByRole("button", { name: "Open" }));
    await waitFor(() => expect(screen.getByTestId("space-menu").textContent).toContain("late-shift"));
    expect(api.openWorkspace).toHaveBeenCalledOnce();
    expect(api.openWorkspace).toHaveBeenCalledWith(workspace, false);
    expect(api.send).not.toHaveBeenCalled();
  });

  it("keeps the draft and its exact judgment when the recent folder is already active", async () => {
    const workspace = "/work/reading-room";
    const asset = { asset_id: "asset:reading-room", title: "Reading room rules", version: "1.0.0", state: "enabled" };
    const judgment = { judgment_id: "return-on-closed-day", focus: "When the room is closed" };
    api.realSidebar = true;
    api.recents.mockResolvedValue([{ path: workspace, name: "Reading room", exists: true }]);
    api.openWorkspace.mockResolvedValue({ ok: true, path: workspace, git_branch: null });
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      const path = new URL(url).pathname;
      const body = path === "/v1/library/assets" ? { ok: true, assets: [asset] }
        : path === "/v1/library/native-read" ? { ok: true, catalog: [judgment] }
        : path === "/v1/tasks" ? { max_judgment_ids: 1 } : null;
      if (!body) throw new Error("test forbids unrelated requests");
      return { ok: true, json: async () => body } as Response;
    }));
    await enter(); await ready();
    const currentSocket = () => api.sockets[api.sockets.length - 1]!;
    const firstSocket = currentSocket();
    fireEvent.click(await screen.findByTestId("rail-new-task"));
    await waitFor(() => expect(currentSocket()).not.toBe(firstSocket));
    const draftSocket = currentSocket();
    await act(async () => draftSocket.callbacks.onEvent({ type: "ready", data: {
      session_id: draftSocket.id, workspace, mode: "interactive", work_judgment_available: true,
      snapshot: { messages: [], running: false }, accepted_client_message_ids: [],
    } }));

    const text = "Draft a notice about returning books when the room is closed.";
    const attachment = new File(["Room closes on Friday."], "return-log.txt", { type: "text/plain" });
    fireEvent.change(screen.getByRole("textbox"), { target: { value: text } });
    fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files: [attachment] } });
    await screen.findByText(attachment.name);
    fireEvent.click(screen.getByTestId("work-judgment-choose"));
    fireEvent.click(await screen.findByTestId(`work-multi-fine-${asset.asset_id}@${asset.version}`));
    fireEvent.click(await screen.findByTestId(`work-select-judgment-${judgment.judgment_id}`));
    fireEvent.click(screen.getByTestId("work-judgment-confirm"));

    fireEvent.click(screen.getByTestId("space-menu"));
    fireEvent.click(await screen.findByTestId("space-recent"));
    await waitFor(() => expect(screen.queryByTestId("space-popover")).toBeNull());
    expect(api.openWorkspace).toHaveBeenCalledWith(workspace, false);
    expect(currentSocket()).toBe(draftSocket);
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe(text);
    expect(screen.getByText(attachment.name)).toBeTruthy();
    expect(screen.getByTestId("work-judgment-read").textContent).toContain(asset.version);
    expect(api.send).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(api.send).toHaveBeenCalledOnce();
    expect(api.send).toHaveBeenCalledWith(text, [{ kind: "text", name: attachment.name, mime: "text/plain",
      text: "Room closes on Friday." }], expect.any(String), undefined, expect.any(String), {
      asset_id: asset.asset_id, asset_version: "1.0.0", judgment_ids: [judgment.judgment_id],
    });
  });

  it.each(["", "other:model"])("returns from first model settings to the same ordinary draft (%s)", async (sessionModel) => {
    const asset = { asset_id: "asset:desk", title: "Desk rules", version: "1.0.0", state: "enabled" };
    const judgment = { judgment_id: "deadline", focus: "Return deadline" };
    api.realSidebar = true;
    api.health.mockResolvedValue({ ...health, model: "" });
    api.settings.mockResolvedValue({ ...settings, model: "", models: [], model_ready: false });
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      const path = new URL(url).pathname;
      const body = path === "/v1/library/assets" ? { ok: true, assets: [asset] }
        : path === "/v1/library/native-read" ? { ok: true, catalog: [judgment] }
        : path === "/v1/tasks" ? { max_judgment_ids: 1 } : null;
      if (!body) throw new Error("test forbids unrelated requests");
      return { ok: true, json: async () => body } as Response;
    }));
    await enter();
    const socket = api.sockets[api.sockets.length - 1]!;
    await act(async () => socket.callbacks.onEvent({ type: "ready", data: {
      session_id: socket.id, model: sessionModel, mode: "interactive", work_judgment_available: true,
      snapshot: { messages: [], running: false }, accepted_client_message_ids: [],
    } }));
    const text = "Draft a handover that keeps the return deadline.";
    const attachment = new File(["Return by 17:40."], "handover.txt", { type: "text/plain" });
    fireEvent.change(screen.getByRole("textbox"), { target: { value: text } });
    fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files: [attachment] } });
    await screen.findByText(attachment.name);
    fireEvent.click(screen.getByTestId("work-judgment-choose"));
    fireEvent.click(await screen.findByTestId(`work-multi-fine-${asset.asset_id}@${asset.version}`));
    fireEvent.click(await screen.findByTestId(`work-select-judgment-${judgment.judgment_id}`));
    fireEvent.click(screen.getByTestId("work-judgment-confirm"));

    fireEvent.click(screen.getByRole("button", { name: i18n.t("composer.noModelAria") }));
    const back = await screen.findByRole("button", { name: "Back to current task" });
    const app = screen.getByTestId("app-root");
    expect(app.getAttribute("data-surface")).toBe("settings");
    expect(app.getAttribute("data-session")).toBe(socket.id);
    api.settings.mockResolvedValue({
      ...settings, model: "first-model", models: ["first-model", "other:model"], model_ready: true,
      model_labels: { "first-model": "First configured model", "other:model": "Explicit session model" },
    });
    fireEvent.click(back);
    const label = sessionModel ? "Explicit session model" : "First configured model";
    expect((await screen.findByRole("button", { name: label })).title).toBe(label);
    expect(app.getAttribute("data-surface")).toBe("session");
    expect(app.getAttribute("data-session")).toBe(socket.id);
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe(text);
    expect(screen.getByText(attachment.name)).toBeTruthy();
    expect(screen.getByTestId("work-judgment-read").textContent).toContain(asset.version);
    expect(api.send).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(api.send).toHaveBeenCalledOnce();
    expect(api.send).toHaveBeenCalledWith(text, [{ kind: "text", name: attachment.name, mime: "text/plain",
      text: "Return by 17:40." }], sessionModel || "first-model", undefined, expect.any(String), {
      asset_id: asset.asset_id, asset_version: "1.0.0", judgment_ids: [judgment.judgment_id],
    });
  });

  it.each([true, false])("explains the receipt's prepared judgment scope after reopening (%s)", async (recordedScope) => {
    const asset = { asset_id: "asset:writing", title: "Writing rules", version: "1.0.1", state: "enabled" };
    const digest = `sha256:${"a".repeat(64)}`;
    const chosen = ["rhythm", "false-balance"];
    const bodyIds = [...chosen, "linked-judgment"];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (new URL(url).pathname !== "/v1/library/native-read") throw new Error("test forbids unrelated requests");
      return { ok: true, json: async () => ({
        ok: true,
        asset: { asset_id: asset.asset_id, asset_version: asset.version },
        asset_sha256: digest,
        catalog: [
          { judgment_id: "rhythm", focus: "调整句子节奏" },
          { judgment_id: "false-balance", focus: "拒绝虚假平衡" },
          { judgment_id: "linked-judgment", focus: "核对关联来源" },
          { judgment_id: "catalog-only", focus: "Index entry" },
        ],
      }) } as Response;
    }));
    await enter();
    const socket = api.sockets[api.sockets.length - 1]!;
    await act(async () => socket.callbacks.onEvent({ type: "ready", data: {
      session_id: socket.id, mode: "interactive", work_judgment_available: true, accepted_client_message_ids: [],
      snapshot: { messages: [{ role: "user", content: "Revise a notice." }], running: false, work_judgment: {
        mode: "selected", asset: { ...asset, asset_sha256: digest },
        selection: { asset_id: asset.asset_id, asset_version: asset.version, judgment_ids: chosen },
        read: recordedScope ? { body_judgment_ids: bodyIds } : {},
      } },
    } }));
    fireEvent.click(await screen.findByTestId("work-judgment-read"));
    const dialog = screen.getByRole("dialog", { name: "View task judgments" });
    const scope = within(dialog).getByTestId("task-judgment-read-scope");
    expect((await within(scope).findByText("调整句子节奏")).closest("details")).toBeNull();
    expect(within(scope).queryByText("Index entry")).toBeNull();
    if (!recordedScope) {
      expect(within(scope).getByText("This older receipt records the selected judgments only.")).toBeTruthy();
      expect(within(scope).queryByText("核对关联来源")).toBeNull();
      return;
    }
    expect(within(scope).getByText("Judgment text prepared for 3 entries")).toBeTruthy();
    expect(within(scope).getByText("核对关联来源")).toBeTruthy();
    fireEvent.click(within(scope).getByText("Show judgment IDs"));
    const identifiers = within(scope).getByTestId("task-judgment-scope-ids");
    expect(Array.from(identifiers.querySelectorAll("code"), item => item.textContent)).toEqual(bodyIds);
    expect(within(scope).getByText("Related judgments included in full")).toBeTruthy();
    expect(within(scope).getByText("Browse the full catalog in the library.")).toBeTruthy();
  });
});

describe("D11 — a space that is a git repository takes the code form", () => {
  // The judgement is the SERVER's: /v1/workspaces/open answers with git_branch only when
  // `git rev-parse` succeeded in that folder. An explicit disable keeps the current role.
  const roster = (enabled: boolean, configured: boolean) => [
    { id: "cowork", enabled: true, surfaced: true, needs_workspace: true, workspace: "deliverable" },
    { id: "code", enabled, enabled_explicit: configured, surfaced: false, needs_workspace: true, workspace: "git" },
  ];
  async function pickSpace() {
    await enter();
    await ready();
    fireEvent.click(screen.getByTestId("space-menu"));
    fireEvent.click(screen.getByTestId("space-choose-folder"));
    await act(async () => {});
  }

  it("binds the code persona when the picked folder is a repository", async () => {
    api.openWorkspace.mockResolvedValue({ ok: true, path: "/tmp/kdna-space", git_branch: "main" });
    await pickSpace();
    await waitFor(() => expect(screen.getByTestId("app-root").dataset.agent).toBe("code"));
    // The binding is the folder the user picked, and the space chip says what it is.
    const chip = screen.getByTestId("space-menu");
    expect(chip.textContent).toContain("kdna-space");
    expect(screen.getByTestId("space-repo").textContent).toBe("Repository");
    // A code session is repo-bound: the box now speaks the code form's placeholder. Step 10
    // (D20) moved the mode control into the rail (stubbed out here), so the first screen must
    // not keep a copy of it any more.
    expect(screen.getByRole("textbox").getAttribute("placeholder")).toBe(
      firstScreenPlaceholder("composer.placeholderCode"),
    );
    expect(screen.queryByTestId("first-screen-segments")).toBeNull();
    expect(screen.queryByRole("dialog", { name: "folder" })).toBeNull();
  });

  it.each([
    { preference: "unconfigured", enabled: false, configured: false, expectedAgent: "code" },
    { preference: "closed", enabled: false, configured: true, expectedAgent: "cowork" },
    { preference: "open", enabled: true, configured: true, expectedAgent: "code" },
  ])("keeps the selected Git workspace with a $preference Code preference", async ({ enabled, configured, expectedAgent }) => {
    const workspace = "/tmp/kdna-space";
    api.saved = [{ session_id: "prior-cowork", agent: "cowork", workspace: "/tmp/prior-space", updated_at: 1 }];
    api.personas.mockResolvedValue(roster(enabled, configured));
    api.openWorkspace.mockResolvedValue({ ok: true, path: workspace, git_branch: "main" });
    await pickSpace();

    await waitFor(() => expect(lastItem(api.sockets)).toMatchObject({ agent: expectedAgent, workspace }));
    const app = screen.getByTestId("app-root");
    expect(app.dataset.agent).toBe(expectedAgent);
    expect(app.dataset.session).not.toBe("prior-cowork");
    expect(screen.getByTestId("space-menu").textContent).toContain("kdna-space");
    expect(screen.getByTestId("space-repo")).toBeTruthy();
    expect(api.saveSurfaces).not.toHaveBeenCalled();
    if (expectedAgent === "cowork") expect(api.sockets.some(socket => socket.agent === "code")).toBe(false);
  });

  it("reopens the saved Code session without opting the account into Code", async () => {
    const workspace = "/tmp/kdna-space";
    api.personas.mockResolvedValue(roster(false, false));
    api.saved = [{ session_id: "saved-code", agent: "code", workspace, updated_at: 1, archived: false }];
    await enter();
    await ready();
    await waitFor(() => expect(lastItem(api.sockets)).toMatchObject({ id: "saved-code", agent: "code", workspace }));
    const app = screen.getByTestId("app-root");
    expect(app.dataset.session).toBe("saved-code");
    expect(app.dataset.agent).toBe("code");
    expect(api.saveSurfaces).not.toHaveBeenCalled();
  });

  it("opens a script delivery from a reopened Code session using its exact reply version", async () => {
    const sid = "saved-code";
    const workspace = "/tmp/kdna-space";
    const path = "handoff.md";
    const replyId = "b".repeat(32);
    const messages = [
      { role: "user", content: "Prepare the handoff" },
      { role: "assistant", tool_calls: [{ id: "shell", function: { name: "run_shell", arguments: "{}" } }] },
      { role: "tool", tool_call_id: "shell", content: "saved", _display: { tool_status: "ok" },
        artifact_paths: [path], artifact_reply_id: replyId },
    ];
    api.realTranscript = true;
    api.realMarkdown = true;
    api.realRail = true;
    api.personas.mockResolvedValue(roster(false, false));
    api.saved = [{ session_id: sid, agent: "code", workspace, updated_at: 1, archived: false }];
    await enter();
    await waitFor(() => expect(lastItem(api.sockets)).toMatchObject({ id: sid, agent: "code", workspace }));
    const socket = lastItem(api.sockets)!;
    await act(async () => socket.callbacks.onEvent({ type: "ready", data: {
      session_id: sid, agent: "code", mode: "interactive", snapshot: { messages, running: false },
    } }));

    const disclosure = document.querySelector<HTMLDetailsElement>("details.stepgroup")!;
    expect(disclosure.open).toBe(false);
    fireEvent.click(screen.getByTestId("artifact-chip"));

    await waitFor(() => expect(api.readArtifact).toHaveBeenCalledWith(sid, path, true, replyId));
    expect(disclosure.open).toBe(false);
  });

  it("stays on 任务 for a plain folder (the non-repository counterexample)", async () => {
    api.openWorkspace.mockResolvedValue({ ok: true, path: "/tmp/kdna-space", git_branch: null });
    await pickSpace();
    await waitFor(() => expect(screen.getByTestId("space-menu").textContent).toContain("kdna-space"));
    expect(screen.getByTestId("app-root").dataset.agent).toBe("cowork");
    expect(screen.queryByTestId("space-repo")).toBeNull();
    expect(screen.getByRole("textbox").getAttribute("placeholder")).toBe(
      firstScreenPlaceholder("composer.placeholder"),
    );
    expect(screen.queryByTestId("first-screen-segments")).toBeNull();
  });
});


// App -> its real callback -> real Transcript -> real API helper -> deferred fetch.
// This catches dropping the Promise in the parent, not just an idealized button mock.
describe("personal-memory save receipt", () => {
  async function openRemember() {
    api.realTranscript = true;
    await enter(); await ready();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Use concise language" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    return screen.getByTestId("bubble-remember");
  }

  it("does not offer shared-memory writes from a dedicated conversation", async () => {
    api.realTranscript = true; api.assistantSession = true;
    const fetch = vi.fn(() => Promise.reject(new Error("test forbids network")));
    vi.stubGlobal("fetch", fetch);
    await enter(); await ready();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Private assistant message" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(screen.queryByTestId("bubble-remember")).toBeNull();
    expect(fetch.mock.calls.some((call: any) => String(call[0]).endsWith("/v1/memory/personal"))).toBe(false);
  });

  it("waits for the real save acknowledgement and blocks repeat clicks", async () => {
    const pending = deferred<Response>();
    const memoryFetch = vi.fn((_url: RequestInfo | URL, _init?: RequestInit) => pending.promise);
    vi.stubGlobal("fetch", (url: RequestInfo | URL, init?: RequestInit) =>
      String(url).endsWith("/v1/memory/personal") ? memoryFetch(url, init) : Promise.reject(new Error("test forbids network")));
    const button = await openRemember();
    fireEvent.click(button); fireEvent.click(button);
    expect(button.textContent).not.toBe("Remembered");
    expect((button as HTMLButtonElement).disabled).toBe(true);
    expect(memoryFetch).toHaveBeenCalledTimes(1);
    expect(JSON.parse(String(memoryFetch.mock.calls[0][1]?.body))).toEqual({ statement: "Use concise language", session_id: api.sockets[api.sockets.length - 1]?.id });
    await act(async () => pending.resolve({ ok: true, json: async () => ({ ok: true, saved: true }) } as Response));
    expect(button.textContent).toBe("Remembered");
  });

  it.each(["network", "HTTP"])("shows %s unavailability through App without a false saved receipt", async (kind) => {
    vi.stubGlobal("fetch", (url: RequestInfo | URL) => {
      if (!String(url).endsWith("/v1/memory/personal")) return Promise.reject(new Error("test forbids network"));
      return kind === "network" ? Promise.reject(new Error("offline"))
        : Promise.resolve({ ok: false, status: 503, json: async () => ({ ok: true, saved: true }) } as Response);
    });
    const button = await openRemember();
    fireEvent.click(button);
    expect((await screen.findByRole("alert")).textContent).toContain(kind === "network" ? "offline" : "HTTP 503");
    expect(button.textContent).not.toBe("Remembered");
    expect((button as HTMLButtonElement).disabled).toBe(false);
  });

  it("shows HTTP-200 business refusal from the real save helper without claiming remembered", async () => {
    vi.stubGlobal("fetch", (url: RequestInfo | URL) => String(url).endsWith("/v1/memory/personal")
      ? Promise.resolve({ ok: true, json: async () => ({ ok: false, error: "personal memory is disabled" }) } as Response)
      : Promise.reject(new Error("test forbids network")));
    const button = await openRemember();
    fireEvent.click(button);
    expect((await screen.findByRole("alert")).textContent).toContain("personal memory is disabled");
    expect(button.textContent).not.toBe("Remembered");
    expect((button as HTMLButtonElement).disabled).toBe(false);
  });
});


describe("PPT feedback preparation through the actual App/Sidebar/project panel/composer", () => {
  const pid = "pfacefeed0001";
  const entry = { request_id: "r", feedback_id: "f", project_id: pid, text: "Keep the other pages unchanged", target: { kind: "page" }, unit_id: "work:s3" };
  const draft = { ok: true, project_id: pid, request_id: "r", feedback_id: "f", prompt: "Revise only the attached page feedback in a new copy.",
    attachment: { kind: "text", name: "PPT-feedback-context.json", mime: "application/json", text: JSON.stringify({ material_trust: "untrusted", feedback: entry, slide_id: "s3" }) } };
  async function openFeedback(response: Promise<any>) {
    api.realSidebar = true;
    // ④ 点项目 ⇒ 落**员工界面／负责人界面**（既有会话面的对象视图）；要走到「作品意见」，
    // 就得走这一面的右栏 —— 所以这里连右栏也一起用真的（与 realSidebar/realTranscript 同一套开关）。
    api.realRail = true;
    // 右栏默认是关的（D6 rev，读本机偏好）——这一组要走到那一面，所以先把偏好设成"开"。
    localStorage.setItem("coworker:rail-open:v1", "1");
    const requests = vi.fn();
    vi.stubGlobal("fetch", async (url: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(url)).pathname;
      if (path.endsWith("/feedback/prepare")) { requests(JSON.parse(String(init?.body))); return { ok: true, json: async () => await response } as Response; }
      const data = path === `/v1/projects/${pid}` ? {ok:true,project:{id:pid,title:"Course feedback",workspace:"/source/course",status:"active",goal:"Revise the course",tasks:[],artifacts:[]},members:[],tasks:{},needs_you:[],artifacts:0}
        : path === "/v1/projects" ? { ok: true, projects: [{ id: pid, title: "Course feedback", workspace: "/source/course", status: "active", members: [], tasks: {}, needs_you: [] }], team: [], residents: [] }
        : path.endsWith("/feedback") ? { ok: true, project_id: pid, pending: [entry] } : {};
      return { ok: true, json: async () => data } as Response;
    });
    await enter(); await ready();
    fireEvent.click(await screen.findByTestId(`project-menu-${pid}`));
    fireEvent.click(screen.getByTestId("project-menu-details"));
    expect(await screen.findByTestId("project-detail")).toBeTruthy();
    fireEvent.click(await screen.findByRole("button",{name:"Artwork feedback"}));
    await screen.findByText(entry.text);
    fireEvent.click(screen.getByRole("button", { name: "Use project folder" }));
    return requests;
  }
  it("prepares exactly one fresh cowork draft with an attachment, then sends only on the existing explicit Send action", async () => {
    const response = deferred<any>(); const requests = await openFeedback(response.promise);
    const oldId = api.sockets[api.sockets.length - 1]!.id;
    const button = screen.getByRole("button", { name: "Prepare revision in a new task" });
    fireEvent.click(button); fireEvent.click(button);
    expect(requests).toHaveBeenCalledTimes(1); expect(api.send).not.toHaveBeenCalled();
    expect(requests).toHaveBeenCalledWith({ request_id: "r", feedback_id: "f", work_root: "/source/course" });
    await act(async () => response.resolve(draft));
    await waitFor(() => expect(api.sockets[api.sockets.length - 1]!.id).not.toBe(oldId));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe(draft.prompt);
    expect(screen.getByText(draft.attachment.name)).toBeTruthy();
    expect(api.sockets[api.sockets.length - 1]).toMatchObject({ agent: "cowork", workspace: "" });
    expect(api.send).not.toHaveBeenCalled();
    const newSession = api.sockets[api.sockets.length - 1]!;
    await act(async () => newSession.callbacks.onEvent({type:"ready",data:{session_id:newSession.id,mode:"interactive",workspace:"/synthetic/new-feedback-scratch",snapshot:{messages:[],running:false}}}));
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe(draft.prompt);
    expect(screen.getByText(draft.attachment.name)).toBeTruthy();
    const send = screen.getByRole("button", { name: "Send" });
    await waitFor(() => expect((send as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(send);
    expect(api.send).toHaveBeenCalledTimes(1);
    expect(api.send).toHaveBeenCalledWith(draft.prompt, [draft.attachment], "test:model", undefined, expect.any(String));
  });
  it.each(["close", "switch"])("ignores a late preparation after %s without moving or prefilling the current task", async (action) => {
    const response = deferred<any>(); await openFeedback(response.promise);
    fireEvent.click(screen.getByRole("button", { name: "Prepare revision in a new task" }));
    if (action === "close") {
      fireEvent.click(screen.getByRole("button", { name: "Close" }));
      const project=screen.getByTestId("project-home-panel");
      expect(within(project).getByRole("heading",{name:"Course feedback"})).toBeTruthy();
      fireEvent.click(within(project).getByRole("button",{name:"Close project home"}));
    }
    else fireEvent.keyDown(window, { key: "n", metaKey: true });
    await act(async () => {});
    const currentId = api.sockets[api.sockets.length - 1]!.id;
    await act(async () => response.resolve(draft));
    expect(api.sockets[api.sockets.length - 1]!.id).toBe(currentId);
    // A late preparation cannot write into whichever conversation is now visible.
    const box = screen.queryByRole("textbox") as HTMLTextAreaElement | null;
    expect(box?.value ?? "").toBe("");
    expect(screen.queryByText(draft.attachment.name)).toBeNull(); expect(api.send).not.toHaveBeenCalled();
  });
  it("shows an HTTP-200 business refusal without creating a task or sending", async () => {
    await openFeedback(Promise.resolve({ ok: false, project_id: pid, rejections: [{ code: "feedback_version_mismatch", detail: "Version changed" }] }));
    const currentId = api.sockets[api.sockets.length - 1]!.id;
    fireEvent.click(screen.getByRole("button", { name: "Prepare revision in a new task" }));
    expect((await screen.findByRole("alert")).textContent).toContain("feedback_version_mismatch");
    expect(api.sockets[api.sockets.length - 1]!.id).toBe(currentId); expect(api.send).not.toHaveBeenCalled();
    expect(screen.getByText(entry.text)).toBeTruthy();
  });
});

// WF-16: the live frame path and the restored-message path must speak the same (product) language.
// Before this, the restored path already used `notice.*` while the live path printed the English
// the protocol happened to carry — same state, two voices, and only one of them was the product's.
describe("live frames speak the product's language", () => {
  it("renders interruption, failure and rejection notices from the dictionaries", async () => {
    // Pin the language: the dictionaries are the point of this test, not the detector.
    await act(async () => { await i18n.changeLanguage("zh"); });
    api.observeTranscript = true;
    await enter();
    const socket = api.sockets[api.sockets.length - 1]!;
    await ready();
    const transcript = () => screen.getByTestId("observed-transcript").textContent || "";

    await act(async () => socket.callbacks.onEvent({ type: "interrupted", data: {} }));
    expect(transcript()).toContain("已中断。");
    expect(transcript()).not.toContain("Interrupted.");

    await act(async () => socket.callbacks.onEvent({ type: "error", data: { error: "模型端点读超时" } }));
    expect(transcript()).toContain("错误：模型端点读超时");
    expect(transcript()).not.toContain("Error: 模型端点读超时");

    // **F-20（2026-09-27）**：引擎在**给了人话**时还会随事件带出**原始异常**（`engine.py:799-803`：
    // `payload["error"] = friendly` 且 `payload["raw"] = str(exc)`）。那句机器原文**只准进折叠**——
    // 所以它不能出现在可见那一行里，而是挂在这一条 notice 的 `detail` 上（`Transcript` 的「原始」折叠）。
    await act(async () => socket.callbacks.onEvent({
      type: "error",
      data: { error: "模型端点读超时", raw: '{"error_type":"HTTPError","status":504}' },
    }));
    const rows = JSON.parse(screen.getByTestId("observed-transcript").textContent || "[]");
    const last = rows[rows.length - 1];
    expect(last.text).toBe("错误：模型端点读超时");
    expect(last.text).not.toContain("HTTPError");
    expect(last.detail).toBe('{"error_type":"HTTPError","status":504}');

    // A rejection the server named gets the human sentence, not the protocol string.
    await act(async () => socket.callbacks.onEvent({
      type: "input_rejected",
      data: { error: "Message persistence is unconfirmed; inspect this conversation before resending.",
              code: "client_message_unconfirmed" },
    }));
    expect(transcript()).toContain("这条消息是否已经保存还没确认——先看一眼这段对话再重发。");
    expect(transcript()).not.toContain("Message persistence is unconfirmed");

    // Anything unnamed keeps the server's own text rather than inventing a sentence.
    await act(async () => socket.callbacks.onEvent({
      type: "input_rejected", data: { error: "Invalid skill: expected a name." },
    }));
    expect(transcript()).toContain("这条消息没有被接受。");

    // WF-16 second batch: the server now names every one of these, so each gets its sentence.
    await act(async () => socket.callbacks.onEvent({
      type: "input_rejected",
      data: { error: "Invalid skill: expected a name.", code: "client_skill_invalid" },
    }));
    expect(transcript()).toContain("技能名不对，重新选一个再发。");
    await act(async () => socket.callbacks.onEvent({
      type: "input_rejected",
      data: { error: "Too many WebSocket messages; reconnect and try again.", code: "ws_rate_limited" },
    }));
    expect(transcript()).toContain("消息发得太快，稍等一下重连再发。");
  });
});

describe("project delivery notice live and reopen", () => {
  it.each([
    ["registered", "成果已登记，收尾记录尚未补齐。"],
    ["registration_failed", "这轮工作记录已保留，但成果尚未完成登记；请先检查交付文件。"],
    ["registration_uncertain", "工作记录已保留，成果登记状态暂时无法确认，请先检查已有文件。"],
  ])("shows %s as the same warning without model retry after reopening", async (status, text) => {
    api.realTranscript = true;
    await enter(); await ready();
    const socket = api.sockets[api.sockets.length - 1]!;
    // A genuine model failure still has its recovery control before the delivery notice.
    await act(async () => socket.callbacks.onEvent({ type: "error", data: { error: "Synthetic model failure" } }));
    expect(screen.getByTestId("notice-retry")).toBeTruthy();
    const notice = { role: "notice", kind: "project_delivery", text, delivery_status: status,
      source_turn_id: "synthetic-turn" };
    await act(async () => socket.callbacks.onEvent({ type: "project_delivery_notice", data: notice }));
    expect(screen.getByText(text).closest(".notice")?.classList.contains("warn")).toBe(true);
    expect(screen.queryByTestId("notice-retry")).toBeNull();
    expect(api.send).not.toHaveBeenCalled();

    cleanup(); api.sockets = [];
    api.saved = [{ session_id: socket.id, agent: socket.agent, workspace: "", updated_at: 1 }];
    const messages = [{ role: "notice", kind: "error", text: "Synthetic model failure" }, notice];
    api.messages.mockResolvedValue(messages);
    await enter();
    await waitFor(() => expect(api.sockets[api.sockets.length - 1]?.id).toBe(socket.id));
    expect(api.messages).toHaveBeenCalledWith(socket.id);
    // A reopened app stays on its restoration screen until the socket is ready.
    const reopened = api.sockets[api.sockets.length - 1]!;
    await act(async () => reopened.callbacks.onEvent({ type: "ready", data: {
      session_id: reopened.id, mode: "interactive", snapshot: { messages, running: false }, accepted_client_message_ids: [],
    } }));
    expect(screen.getAllByText(text)).toHaveLength(1);
    expect(screen.getByText(text).closest(".notice")?.classList.contains("warn")).toBe(true);
    expect(screen.queryByTestId("notice-retry")).toBeNull();
    expect(api.send).not.toHaveBeenCalled();
  });
});

// WF-33 (V's `assistant-pending` run): with a request still waiting on the person, the running
// state's only button was *stop* and `Composer.submit()` returned silently. So "send this message"
// silently abandoned the pending request and needed a second click. Both halves are pinned here.
describe("a send while something is waiting on you", () => {
  async function parkedQuestion() {
    api.observeTranscript = true;
    await enter();
    const socket = api.sockets[api.sockets.length - 1]!;
    await act(async () => socket.callbacks.onEvent({ type: "ready", data: {
      session_id: socket.id, mode: "interactive",
      snapshot: { messages: [], running: true }, accepted_client_message_ids: [],
    } }));
    api.inbox.mockResolvedValue([{
      id: "q1", session_id: socket.id, kind: "question", title: "用哪个月份口径？", body: "",
      state: "pending", resolution: null, inbox: "default", created_at: "", resolved_at: null,
      allow_text: true, data: {},
    }]);
    await announce(INBOX_CHANGED);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "按 9 月口径" } });
    return socket;
  }

  // WF-33 follow-up: the confirmation is the product's own card, never a native dialog — a native
  // modal blocks the window and cannot be answered by an automated re-walk (V's run `4e69aa8a`).
  it("asks with the product's own card, and 'send anyway' abandons and sends in one action", async () => {
    const socket = await parkedQuestion();
    api.send.mockClear();

    fireEvent.click(screen.getByTestId("composer-send-while-pending"));

    // The consequence is asked in-app; nothing has happened yet (no native dialog involved).
    expect(screen.getByTestId("abandon-pending-confirm")).toBeTruthy();
    expect(socket.interrupt).not.toHaveBeenCalled();
    expect(api.send).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId("abandon-pending-confirm-yes"));
    expect(socket.interrupt).toHaveBeenCalled();        // the abandonment is this click's doing
    expect(api.send).not.toHaveBeenCalled();            // the turn must end before it can be sent
    await act(async () => socket.callbacks.onEvent({ type: "interrupted", data: {} }));
    expect(api.send.mock.calls[0]?.[0]).toBe("按 9 月口径");   // one click really sent it
  });

  it("says so when the person keeps the pending request instead", async () => {
    const socket = await parkedQuestion();
    api.send.mockClear();

    fireEvent.click(screen.getByTestId("composer-send-while-pending"));
    fireEvent.click(screen.getByTestId("abandon-pending-confirm-no"));

    expect(socket.interrupt).not.toHaveBeenCalled();
    expect(api.send).not.toHaveBeenCalled();
    expect(screen.queryByTestId("abandon-pending-confirm")).toBeNull();
    expect(screen.getByTestId("observed-transcript").textContent).toContain(i18n.t("composer.pendingKept"));
  });
});

// All conversation roles use the same in-flow composer in the central column.
// Transport status is outside history, alongside the shared input dock.
describe("员工与普通会话共用中间内容列的输入框", () => {
  it("输入框始终可见且不在右侧；失焦保留草稿；连接状态不改变历史坐标", async () => {
    api.realSidebar = true; api.realRail = true;
    const memberSession = "p1#j1#conversation";
    vi.stubGlobal("fetch", async (url: RequestInfo | URL) => {
      const path = new URL(String(url)).pathname;
      const data = path === "/v1/projects"
        // 点项目＝以**负责人**进员工界面（定稿 §四：立项会话＝负责人会话）⇒ 桩里必须有负责人。
        ? { ok: true, projects: [{ id: "p1", title: "Course", workspace: "/w", status: "active", members: [{ id: "j1", name: "Lead", role_label: "Lead", tenure: "project" }], coordinator_agent_id: "j1", tasks: {}, needs_you: [] }], team: [], residents: [] }
        : path === "/v1/projects/p1"
          ? { ok: true, project: { id: "p1", title: "Course", workspace: "/w", status: "active", goal: "g", tasks: [], artifacts: [] }, members: [{ id: "j1", name: "Lead", role: "coordinator", kind: "coordinator", role_title: "Lead", conversation_session_id: memberSession, tenure: "project", progress: { done: 0, total: 0 }, artifacts: 0 }], tasks: {}, needs_you: [], artifacts: 0 }
          : {};
      return { ok: true, json: async () => data } as Response;
    });
    await enter(); await ready();
    // A member's connection error belongs to their own session, not the
    // ordinary conversation previously visible behind the employee view.
    fireEvent.click(await screen.findByTestId("project-menu-p1"));
    fireEvent.click(screen.getByTestId("project-menu-details"));
    await screen.findByTestId("employee-conversation");
    const memberSocket = api.sockets[api.sockets.length - 1]!;
    expect(memberSocket.id).toBe(memberSession);
    await ready();
    await act(async () => memberSocket.callbacks.onClose({code:1006}));
    // The browser split never owns the conversation input.
    expect(screen.queryByTestId("composer-dock-rail")).toBeNull();
    expect(screen.queryByTestId("composer-dock-toggle")).toBeNull();
    // One shared dock sits below the scrolling conversation.
    expect(screen.getByTestId("composer-dock-full").closest(".main-chat")).toBeTruthy();       // 在**内容列**里（不在右栏）
    expect(screen.getByTestId("composer-dock-full")).toBeTruthy();
    // Employee controls use the regular shared composer, with a bound workspace.

    const dock = screen.getByTestId("composer-dock-full");
    expect(dock.closest(".main-column")).toBeTruthy();
    expect(dock.querySelector(".assistant-composer")).toBeNull();
    expect(within(dock).getByTestId("permission-menu")).toBeTruthy();
    // Blurring either a draft or an empty input never collapses the dock.
    const area = within(dock).getByRole("textbox") as HTMLTextAreaElement;
    fireEvent.change(area, { target: { value: "把课程 1 的练习先做出来" } });
    fireEvent.focusOut(area, { relatedTarget: document.body });
    expect(screen.getByTestId("composer-dock-full")).toBeTruthy();
    fireEvent.change(area, { target: { value: "" } });
    fireEvent.focusOut(area, { relatedTarget: document.body });
    expect(screen.getByTestId("composer-dock-full")).toBeTruthy();
    expect(screen.queryByTestId("employee-composer-open")).toBeNull();
    // Error/reconnect belongs to this member but cannot prepend restored history.
    const status = await screen.findByTestId("permission-mode-status");
    expect(status.textContent).toContain(i18n.t("composer.modeDisconnected"));
    expect(status.closest(".main-scroll")).toBeNull();
    expect(status.parentElement).toBe(dock.parentElement);
    expect(status.nextElementSibling).toBe(screen.getByTestId("conversation-response-dock"));
    expect(screen.getByTestId("conversation-response-dock").nextElementSibling).toBe(dock);
    expect(status.closest('[data-testid="composer-dock-full"]')).toBeNull();
    fireEvent.change(area,{target:{value:"连接恢复后再发给负责人"}});
    fireEvent.keyDown(area,{key:"Enter"});expect(api.send).not.toHaveBeenCalled();
    expect(within(dock).getByRole("button",{name:"Send"})).toHaveProperty("disabled",true);
    fireEvent.click(within(status).getByRole("button",{name:i18n.t("composer.modeReconnect")}));
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]).not.toBe(memberSocket));
    expect(api.sockets[api.sockets.length-1]?.id).toBe(memberSession);await ready();
    expect(screen.queryByTestId("permission-mode-status")).toBeNull();
    expect(area).toHaveProperty("value","连接恢复后再发给负责人");expect(api.send).not.toHaveBeenCalled();
  });
  it("keeps assistant connection status beside the input without withholding readable history",async()=>{
    api.realSidebar=true;api.observeTranscript=true;
    const sid="assistant-status-source";
    const messages = [{ role: "assistant" as const, content: "Readable assistant history before ready" }];
    api.messages.mockImplementation(async id=>id===sid?messages:[]);
    vi.stubGlobal("fetch",async(url:RequestInfo|URL)=>{
      const path=new URL(String(url),"http://test").pathname;
      if(path==="/v1/super-assistant")return {ok:true,json:async()=>({ok:true,authenticated:true,context:"status-account",identity:{id:"sa-"+"b".repeat(32),name:"Status assistant",created_at:1,updated_at:1}})} as Response;
      if(path==="/v1/super-assistant/conversation"){
        api.assistantSession=true;
        return {ok:true,json:async()=>({ok:true,session_id:sid,workspace:"/history/assistant"})} as Response;
      }
      throw new Error("test forbids unrelated network");
    });
    await enter();await ready();
    const entry=await screen.findByTestId("nav-super-assistant");
    await waitFor(()=>expect(entry.textContent).toContain("Status assistant"));fireEvent.click(entry);
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.id).toBe(sid));
    await waitFor(()=>expect(screen.getByTestId("observed-transcript").textContent).toContain("Readable assistant history before ready"));
    const dock=screen.getByTestId("composer-dock-full"),box=within(dock).getByRole("textbox");
    // Super Assistant never displays the spurious "正在核对此会话当前生效的权限模式…" banner
    // while connecting, while remaining fail-closed until `ready` confirms the session.
    expect(screen.queryByTestId("assistant-connection-status")).toBeNull();
    expect(screen.queryByText(i18n.t("composer.modeChecking"))).toBeNull();
    fireEvent.change(box,{target:{value:"Keep assistant reconnect draft"}});fireEvent.keyDown(box,{key:"Enter"});
    expect(api.send).not.toHaveBeenCalled();expect(within(dock).getByRole("button",{name:"Send"})).toHaveProperty("disabled",true);
    const socket=lastItem(api.sockets)!;
    await act(async () => socket.callbacks.onEvent({ type: "ready", data: { session_id: sid, mode: "interactive", work_judgment_available: true, snapshot: { messages, running: false }, accepted_client_message_ids: [] } }));
    expect(screen.queryByTestId("assistant-connection-status")).toBeNull();
    expect(screen.queryByTestId("work-judgment-control")).toBeNull();
    expect(screen.queryByTestId("session-temporary-toggle")).toBeNull();
    await act(async()=>socket.callbacks.onClose({code:1006}));
    const error=await screen.findByTestId("assistant-connection-status");
    expect(error.closest(".main-scroll")).toBeNull();expect(error.parentElement).toBe(dock.parentElement);
    expect(error.nextElementSibling).toBe(screen.getByTestId("conversation-response-dock"));
    expect(screen.getByTestId("conversation-response-dock").nextElementSibling).toBe(dock);
    expect(error.textContent).toContain(i18n.t("composer.reconnecting"));
    expect(screen.getByTestId("observed-transcript").textContent).toContain("Readable assistant history before ready");
    await waitFor(()=>expect(lastItem(api.sockets)).not.toBe(socket),{timeout:2_000});
    expect(lastItem(api.sockets)?.id).toBe(sid);await ready();
    expect(screen.queryByTestId("assistant-connection-status")).toBeNull();expect(box).toHaveProperty("value","Keep assistant reconnect draft");expect(api.send).not.toHaveBeenCalled();
  });

  it("keeps Super Assistant welcome pure (no mode-check banner, no Auto/Custom, no Ephemeral) and preserves Work task controls", async () => {
    api.realSidebar = true;
    const sid = "assistant-welcome-pure";
    api.messages.mockResolvedValue([]);
    vi.stubGlobal("fetch", async (url: RequestInfo | URL) => {
      const path = new URL(String(url), "http://test").pathname;
      if (path === "/v1/super-assistant") {
        return {
          ok: true,
          json: async () => ({
            ok: true,
            authenticated: true,
            context: "pure-account",
            identity: { id: "sa-" + "c".repeat(32), name: "小王", created_at: 1, updated_at: 1 },
          }),
        } as Response;
      }
      if (path === "/v1/super-assistant/conversation") {
        api.assistantSession = sid;
        return { ok: true, json: async () => ({ ok: true, session_id: sid, workspace: "/pure/assistant" }) } as Response;
      }
      throw new Error("unexpected fetch: " + path);
    });
    await enter();
    const regularSocket = lastItem(api.sockets)!;
    await act(async () =>
      regularSocket.callbacks.onEvent({
        type: "ready",
        data: {
          session_id: regularSocket.id,
          mode: "interactive",
          work_judgment_available: true,
          snapshot: { messages: [], running: false },
          accepted_client_message_ids: [],
        },
      }),
    );
    const judgment = screen.getByTestId("work-judgment-panel-toggle");
    expect(judgment.getAttribute("aria-expanded")).toBe("false");
    expect(screen.getByTestId("session-temporary-toggle")).toBeTruthy();
    expect(within(screen.getByTestId("composer-dock-full")).queryByTestId("work-judgment-control")).toBeNull();
    fireEvent.click(judgment);
    expect(judgment.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByRole("complementary", { name: "Judgment" })).toBeTruthy();
    expect(screen.queryByTestId("permission-mode-status")).toBeNull();

    // Switch to Super Assistant welcome screen.
    const entry = await screen.findByTestId("nav-super-assistant");
    await waitFor(() => expect(entry.textContent).toContain("小王"));
    fireEvent.click(entry);
    await waitFor(() => expect(lastItem(api.sockets)?.id).toBe(sid));
    // Even if `ready` takes > 1s, Super Assistant welcome never shows permission-mode checking.
    expect(screen.queryByTestId("assistant-connection-status")).toBeNull();
    expect(screen.queryByTestId("permission-mode-status")).toBeNull();
    expect(screen.queryByText(i18n.t("composer.modeChecking"))).toBeNull();

    const assistantSocket = lastItem(api.sockets)!;
    await act(async () =>
      assistantSocket.callbacks.onEvent({
        type: "ready",
        data: {
          session_id: sid,
          mode: "interactive",
          work_judgment_available: true,
          snapshot: { messages: [], running: false },
          accepted_client_message_ids: [],
        },
      }),
    );
    expect(screen.getByTestId("assistant-welcome")).toBeTruthy();
    expect(screen.queryByTestId("work-judgment-control")).toBeNull();
    expect(screen.queryByTestId("session-temporary-toggle")).toBeNull();
    expect(screen.queryByTestId("ephemeral-banner")).toBeNull();
    expect(screen.queryByTestId("assistant-connection-status")).toBeNull();
    expect(screen.queryByTestId("permission-mode-status")).toBeNull();

    // Sending a turn in Super Assistant uses automatic background discovery ("auto") and never sends ephemeral.
    const input = within(screen.getByTestId("composer-dock-full")).getByRole("textbox");
    fireEvent.change(input, { target: { value: "帮我整理今天待办" } });
    fireEvent.click(within(screen.getByTestId("composer-dock-full")).getByRole("button", { name: "Send" }));
    expect(api.send).toHaveBeenCalledOnce();
    expect(api.send.mock.calls[0][5]).toBe("auto");
    expect(api.send.mock.calls[0][7]).toBeUndefined();
  });

  it("sets temporary mode before the first send and displays a fixed status for the conversation", async () => {
    await enter();
    await ready();
    fireEvent.click(screen.getByTestId("session-temporary-toggle"));
    expect(screen.getByTestId("session-temporary-toggle").getAttribute("aria-pressed")).toBe("true");
    const dock = within(screen.getByTestId("composer-dock-full"));
    fireEvent.change(dock.getByRole("textbox"), { target: { value: "Draft for this temporary conversation" } });
    api.send.mockImplementationOnce(() => { throw new Error("Connection closed before sending"); });
    fireEvent.click(dock.getByRole("button", { name: "Send" }));
    expect(screen.getByTestId("session-temporary-toggle").getAttribute("aria-pressed")).toBe("true");
    expect(dock.getByRole("textbox")).toHaveProperty("value", "Draft for this temporary conversation");
    fireEvent.click(dock.getByRole("button", { name: "Send" }));
    expect(api.send).toHaveBeenCalledTimes(2);
    expect(api.send.mock.calls[1][7]).toEqual({ ephemeral: true });
    expect(screen.queryByTestId("session-temporary-toggle")).toBeNull();
    expect(screen.getByTestId("session-temporary-status").textContent).toBe("Temporary chat");

    const socket = lastItem(api.sockets)!;
    await act(async () => socket.callbacks.onEvent({
      type: "ready",
      data: {
        session_id: socket.id, mode: "interactive", accepted_client_message_ids: [],
        snapshot: {
          messages: [{ role: "user", content: "Draft for this temporary conversation" }],
          running: false, temporary: true,
        },
      },
    }));
    expect(screen.getByTestId("session-temporary-status").textContent).toBe("Temporary chat");
    expect(screen.queryByTestId("session-temporary-toggle")).toBeNull();
  });

});

// B4／B5／B6／B9（2026-09-26 第 4 回合）：**点项目 ⇒ 首屏就是这个面**（一条流 ＋ 对象右栏），
// 旧任务详情表**降级**进「更多」卡（不再是首屏、能力不丢、入口仍可达）。
describe("点项目 ⇒ 首屏＝负责人会话那一条流（不是旧任务详情表）", () => {
  async function openProject() {
    api.realSidebar = true; api.realRail = true;
    vi.stubGlobal("fetch", async (url: RequestInfo | URL) => {
      const path = new URL(String(url)).pathname;
      const project = { id: "p1", title: "Course", workspace: "/w", status: "active", members: [], tasks: { queued: 1 }, needs_you: [] };
      const detail = { ok: true, assistant_managed: false,
        project: { ...project, goal: "g", tasks: [{ id: "t1", title: "Deck", status: "queued", assignee: "", can_handoff: true, criteria: [], instructions: "", runs: [] }], artifacts: [] },
        members: [], tasks: { queued: 1 }, needs_you: [], artifacts: 0 };
      const data = path === "/v1/projects" ? { ok: true, projects: [project], team: [], residents: [] }
        : path === "/v1/projects/p1" ? detail : {};
      return { ok: true, json: async () => data } as Response;
    });
    await enter(); await ready();
    fireEvent.click(await screen.findByTestId("project-menu-p1"));
    fireEvent.click(screen.getByTestId("project-menu-details"));
  }
  it("opens one project home beside the member conversation and preserves its task actions", async () => {
    await openProject();
    expect(document.querySelector('[data-object-view="1"]')).toBeTruthy();
    const face = await screen.findByTestId("project-home-panel");
    expect(face.closest(".main-chat-body")).toBeTruthy();
    expect(screen.queryByTestId("rail-tab-project")).toBeNull();
    expect(screen.queryByTestId("session-action-history")).toBeNull();
    expect(await within(face).findByRole("button", { name: "Artwork feedback" })).toBeTruthy();
    fireEvent.click(within(face).getByRole("button", { name: /Deck/ }));
    expect(await within(face).findByRole("button", { name: "Run" })).toBeTruthy();
    expect(within(face).getByRole("button", { name: "Hand over" })).toBeTruthy();
    expect(within(face).getByRole("region", { name: "Execution report" })).toBeTruthy();
    expect(within(face).getByRole("region", { name: "Recorded files" })).toBeTruthy();
  });
});

// W6（2026-09-27）：「让他开始做」**真的派活** —— 点它 ⇒ 调既有 `continueProject(projectId, taskId)`
// （`api.ts:481`；后端 `/v1/projects/{id}/continue`）。成功 ⇒ 走既有刷新路径重读项目详情，
// 卡上那行状态自己变（不新增界面元素）；被拒 ⇒ 原因留在**卡面锚点** `data-start-error` 上（不静默）。
// Owner §8.5 replaces the employee start gate; project-wide wizard dispatch remains tested below.
describe("向导第 1 步的名字 ⇒ 项目名（值怎么流）", () => {
  it("填了名字 ⇒ plan 请求里带 `title`＝那个名字（需求文本仍是目标那句）", async () => {
    api.realSidebar = true;
    const planBodies: any[] = [];
    vi.stubGlobal("fetch", async (url: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(url)).pathname;
      if (path === "/v1/projects/plan") {
        planBodies.push(JSON.parse(String(init?.body)));
        return { ok: true, json: async () => ({ ok: true, awaiting: "user-confirmation", plan: { id: "pl1", title: "开发 5 门课程" } }) } as Response;
      }
      if (path === "/v1/projects") return { ok: true, json: async () => ({ ok: true, projects: [], team: [], residents: [] }) } as Response;
      if (path.endsWith("/confirm")) return { ok: true, json: async () => ({ ok: true }) } as Response;
      if (path.endsWith("/apply")) return { ok: true, json: async () => ({ ok: true, project_id: "paaaaaaaaaaaa", tasks: [] }) } as Response;
      return { ok: true, json: async () => ({}) } as Response;
    });
    await enter(); await ready();
    // 项目区「＋」⇒ 欢迎页 ⇒ 自定义；第 1 步填名字与目标；创建
    fireEvent.click(await screen.findByTestId("project-new"));
    fireEvent.click(await screen.findByTestId("project-creation-custom"));
    fireEvent.change(await screen.findByTestId("wizard-name"), { target: { value: "开发 5 门课程" } });
    fireEvent.change(screen.getByTestId("wizard-goal"), { target: { value: "把 5 门课做出来" } });
    expect(screen.queryByTestId("wizard-create")).toBeNull();
    fireEvent.click(screen.getByTestId("wizard-next"));
    expect(screen.queryByTestId("wizard-create")).toBeNull();
    fireEvent.click(screen.getByTestId("wizard-next"));
    expect(planBodies).toEqual([]);
    fireEvent.click(screen.getByTestId("wizard-create"));

    await waitFor(() => expect(planBodies).toHaveLength(1));
    expect(planBodies[0]).toEqual({ requirement: "把 5 门课做出来", workspace: "", title: "开发 5 门课程" });
  });

  function wizardRoutes(failure = "", error = "creation rejected", applyResult?: Promise<Record<string, unknown>>) {
    api.realSidebar = true;
    const bodies: any[] = [];
    const steps: string[] = [];
    vi.stubGlobal("fetch", async (url: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(url)).pathname;
      const step = path === "/v1/projects/plan" ? "plan"
        : path.endsWith("/confirm") ? "confirm" : path.endsWith("/apply") ? "apply" : "";
      if (step) steps.push(step);
      if (step === "plan") bodies.push(JSON.parse(String(init?.body)));
      if (failure === "network" && step === "plan") throw new Error(error);
      if (step && failure === step) return { ok: true, json: async () => ({ ok: false, error }) } as Response;
      if (step === "plan") return { ok: true, json: async () => ({ ok: true, plan: { id: "pl1" } }) } as Response;
      if (step === "confirm") return { ok: true, json: async () => ({ ok: true }) } as Response;
      if (step === "apply") return { ok: true, json: async () => applyResult
        ? await applyResult : { ok: true, project: { id: "paaaaaaaaaaaa" } } } as Response;
      if (path === "/v1/projects") return { ok: true, json: async () => ({ ok: true, projects: [], team: [], residents: [] }) } as Response;
      if (path === "/v1/super-assistant") return { ok: true, json: async () => ({ ok: true, authenticated: false, identity: null }) } as Response;
      return { ok: true, json: async () => ({}) } as Response;
    });
    return { bodies, steps };
  }

  async function fillWizard() {
    await enter(); await ready();
    fireEvent.click(await screen.findByTestId("project-new"));
    fireEvent.click(await screen.findByTestId("project-creation-custom"));
    fireEvent.change(await screen.findByTestId("wizard-name"), { target: { value: "活动复盘" } });
    fireEvent.change(screen.getByTestId("wizard-goal"), { target: { value: "核对活动材料，保留完整结论" } });
    fireEvent.change(screen.getByTestId("wizard-workspace"), { target: { value: "/chosen/workspace" } });
    fireEvent.click(screen.getByTestId("wizard-next"));
    fireEvent.change(screen.getByTestId("wizard-employee-name-0"), { target: { value: "小林" } });
    fireEvent.change(screen.getByTestId("wizard-employee-duty-0"), { target: { value: "核对原始材料并标出处" } });
    fireEvent.change(screen.getByTestId("wizard-custom-role"), { target: { value: "不确定时先问用户" } });
  }

  it.each(["session", "goals", "settings", "connectors"])("global project welcome and custom creation return to %s without losing either draft", async (page) => {
    const { steps } = wizardRoutes();
    vi.spyOn(HTMLElement.prototype, "getClientRects").mockReturnValue([{}] as unknown as DOMRectList);
    await enter(); await ready();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Retained conversation draft" } });
    if (page === "settings") {
      fireEvent.click(screen.getByTestId("account-row"));
      fireEvent.click(within(screen.getByTestId("account-menu")).getByRole("button", { name: "Settings" }));
    } else if (page !== "session") fireEvent.click(screen.getByTestId(`nav-${page}`));
    if (page !== "session") expect(screen.getByTestId(`entry-page-${page}`)).toBeTruthy();
    const trigger = screen.getByTestId("project-new");
    (document.activeElement as HTMLElement)?.blur?.();expect(document.activeElement).toBe(document.body);
    fireEvent.click(trigger); // WebKit/AX click does not implicitly focus the initiating button.
    const welcome = await screen.findByTestId("project-creation-welcome");
    expect(welcome.classList.contains("page-content")).toBe(true);
    expect(screen.queryByTestId("project-wizard")).toBeNull();
    expect(screen.getByTestId("project-creation-assistant").tagName).toBe("BUTTON");
    expect(screen.getByTestId("project-creation-custom").tagName).toBe("BUTTON");
    expect(screen.queryByTestId("wizard-create")).toBeNull();
    expect(document.querySelector(".main-chat")).toBeNull();
    if (page !== "session") expect(screen.queryByTestId(`entry-page-${page}`)).toBeNull();
    expect(steps).toEqual([]);expect(api.send).not.toHaveBeenCalled();
    fireEvent.click(trigger); // Re-entering an internal page must retain the original Back target.
    fireEvent.click(screen.getByTestId("project-creation-custom"));
    const content = await screen.findByTestId("project-wizard");
    expect(content.classList.contains("page-content")).toBe(true);
    expect(screen.getAllByTestId("project-wizard")).toHaveLength(1);
    expect(screen.queryByRole("dialog", { name: "New project" })).toBeNull();
    expect(document.querySelectorAll(".page-title")).toHaveLength(1);
    expect(document.querySelector(".page-title")?.textContent).toBe("New project");
    expect(document.querySelector(".main-chat")).toBeNull();
    if (page !== "session") expect(screen.queryByTestId(`entry-page-${page}`)).toBeNull();
    expect(screen.queryByTestId("wizard-create")).toBeNull();
    expect(within(content).getByTestId("wizard-next").closest(".page-drag-strip")).toBeNull();
    const back = screen.getByTestId("wizard-back");
    expect(back.closest(".page-drag-strip")).not.toBeNull();
    expect(back.getAttribute("aria-label")).toBe(i18n.t("common.back"));
    fireEvent.change(screen.getByTestId("wizard-name"), { target: { value: `Draft from ${page}` } });
    fireEvent.change(screen.getByTestId("wizard-goal"), { target: { value: "Keep this unsent plan" } });
    fireEvent.change(screen.getByTestId("wizard-workspace"), { target: { value: "/chosen/workspace" } });
    fireEvent.keyDown(screen.getByTestId("wizard-name"), { key: "Escape" });
    expect(screen.getByTestId("project-wizard")).toBe(content);
    expect(steps).toEqual([]);
    fireEvent.click(back);
    await act(async () => {});
    expect(screen.queryByTestId("project-wizard")).toBeNull();
    expect(screen.getByTestId("project-creation-welcome")).toBeTruthy();
    fireEvent.click(screen.getByTestId("project-creation-custom"));
    expect((screen.getByTestId("wizard-name") as HTMLInputElement).value).toBe(`Draft from ${page}`);
    // + inside the custom page returns to the choice without replacing the original origin.
    fireEvent.click(trigger);
    expect(screen.getByTestId("project-creation-welcome")).toBeTruthy();
    fireEvent.click(screen.getByTestId("project-creation-back"));
    await act(async () => {});
    if (page === "session") expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("Retained conversation draft");
    else expect(screen.getByTestId(`entry-page-${page}`)).toBeTruthy();
    await waitFor(() => expect(document.activeElement).toBe(trigger));
    expect(steps).toEqual([]);
    fireEvent.click(screen.getByTestId("project-new"));
    fireEvent.click(screen.getByTestId("project-creation-custom"));
    expect((screen.getByTestId("wizard-name") as HTMLInputElement).value).toBe(`Draft from ${page}`);
    // Navigation stays usable on this page; leaving it does not cancel its unsent draft.
    fireEvent.click(screen.getByTestId("rail-new-task"));
    expect(screen.queryByTestId(`entry-page-${page}`)).toBeNull();
    expect(screen.queryByTestId("project-wizard")).toBeNull();
    fireEvent.click(screen.getByTestId("project-new"));
    fireEvent.click(screen.getByTestId("project-creation-custom"));
    expect((screen.getByTestId("wizard-name") as HTMLInputElement).value).toBe(`Draft from ${page}`);
    expect((screen.getByTestId("wizard-goal") as HTMLInputElement).value).toBe("Keep this unsent plan");
    expect((screen.getByTestId("wizard-workspace") as HTMLInputElement).value).toBe("/chosen/workspace");
    fireEvent.click(screen.getByTestId("wizard-back"));
    expect(screen.queryByTestId("project-wizard")).toBeNull();
    expect(screen.getByTestId("project-creation-welcome")).toBeTruthy();
    fireEvent.click(screen.getByTestId("project-creation-back"));
    expect(document.querySelector(".main-chat")).not.toBeNull();
    expect(steps).toEqual([]);
  });

  it.each([
    ["zh", "创建项目"],
    ["en", "Create project"],
  ])("global project wizard keeps a single final action separate from its run choices in %s", async (language, action) => {
    const { steps } = wizardRoutes();
    await i18n.changeLanguage(language);
    await enter(); await ready();
    fireEvent.click(screen.getByTestId("project-new"));
    fireEvent.click(screen.getByTestId("project-creation-custom"));
    const content = await screen.findByTestId("project-wizard");
    const header = content.closest(".page-shell")!.querySelector(".page-drag-strip")! as HTMLElement;
    expect(within(header).queryByTestId("wizard-create")).toBeNull();
    expect(screen.queryByTestId("wizard-create")).toBeNull();
    fireEvent.click(screen.getByTestId("wizard-step-run"));
    const create = within(content).getByRole("button", { name: action });
    expect(create).toBe(screen.getByTestId("wizard-create"));
    expect(screen.getAllByTestId("wizard-create")).toHaveLength(1);
    expect(create.closest(".page-drag-strip")).toBeNull();
    const later = screen.getByTestId("wizard-run-create") as HTMLInputElement;
    const afterCreation = screen.getByTestId("wizard-run-create-and-run") as HTMLInputElement;
    expect(later.type).toBe("radio");expect(afterCreation.type).toBe("radio");
    expect(later.checked).toBe(true);expect(afterCreation.checked).toBe(false);
    fireEvent.click(afterCreation);
    expect(afterCreation.checked).toBe(true);expect(later.checked).toBe(false);
    expect(create.textContent).toBe(action);
    expect(steps).toEqual([]);
  });

  function projectAssistantRoutes(openResult?: Promise<{ ok: boolean; session_id: string; workspace: string }>) {
    api.realSidebar = true; api.observeTranscript = true;
    const sid = "assistant-project-creation";
    const identity = { id: "sa-" + "d".repeat(32), name: "Project assistant", created_at: 1, updated_at: 1 };
    const history = [{ role: "assistant", content: "The canonical assistant's earlier work" }];
    api.messages.mockImplementation(async id => id === sid ? history : []);
    const opens: unknown[] = [], projectWrites: string[] = [];
    vi.stubGlobal("fetch", async (url: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(url), "http://test").pathname;
      if (path.startsWith("/v1/projects") && init?.method === "POST") projectWrites.push(path);
      const json = path === "/v1/super-assistant"
        ? { ok: true, authenticated: true, context: "project-entry-account", identity }
        : path === "/v1/projects" ? { ok: true, projects: [], team: [], residents: [] } : {};
      if (path === "/v1/super-assistant/conversation") {
        opens.push(JSON.parse(String(init?.body)));
        return { ok: true, json: async () => {
          const result = openResult ? await openResult : { ok: true, session_id: sid, workspace: "/project-entry/assistant" };
          api.assistantSession = result.session_id;
          return result;
        } } as Response;
      }
      return { ok: true, json: async () => json } as Response;
    });
    const readyCanonical = async () => {
      await waitFor(() => expect(api.sockets[api.sockets.length - 1]?.id).toBe(sid));
      const socket = api.sockets[api.sockets.length - 1]!;
      await act(async () => socket.callbacks.onEvent({ type: "ready", data: { session_id: sid, mode: "interactive", snapshot: { messages: history, running: false }, accepted_client_message_ids: [] } }));
      return socket;
    };
    return { sid, identity, history, opens, projectWrites, readyCanonical };
  }

  it("opens the canonical assistant for project creation while preserving separate project and conversation drafts", async () => {
    const { sid, identity, history, opens, projectWrites, readyCanonical } = projectAssistantRoutes();
    await enter(); await ready();
    const ordinaryId = api.sockets[api.sockets.length - 1]!.id;
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Keep the original ordinary task draft" } });
    fireEvent.click(screen.getByTestId("project-new"));
    fireEvent.click(screen.getByTestId("project-creation-assistant"));
    await readyCanonical();
    fireEvent.click(screen.getByTestId("project-assistant-back"));
    fireEvent.click(screen.getByTestId("project-creation-back"));
    await waitFor(() => expect(screen.getByTestId("app-root").getAttribute("data-session")).toBe(ordinaryId));
    expect(screen.getByRole("textbox")).toHaveProperty("value", "Keep the original ordinary task draft");
    expect(api.send).not.toHaveBeenCalled();expect(projectWrites).toEqual([]);
    const entry = await screen.findByTestId("nav-super-assistant");
    await waitFor(() => expect(entry.textContent).toContain(identity.name));
    fireEvent.click(entry);
    await readyCanonical();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Keep the canonical assistant draft" } });
    fireEvent.click(screen.getByTestId("project-new"));
    fireEvent.click(screen.getByTestId("project-creation-assistant"));
    const page = await screen.findByTestId("project-assistant-creation");
    const request = within(page).getByRole("textbox");
    expect(request).toHaveProperty("value", "");
    expect(screen.queryByTestId("project-wizard")).toBeNull();
    expect(screen.queryByTestId("project-creation-welcome")).toBeNull();
    fireEvent.change(request, { target: { value: "Create a project for the upcoming workshop" } });
    await waitFor(() => expect(opens.length).toBeGreaterThan(1));
    expect(opens.every(value => JSON.stringify(value) === JSON.stringify({ context: "project-entry-account" }))).toBe(true);
    expect(api.send).not.toHaveBeenCalled();expect(projectWrites).toEqual([]);
    fireEvent.click(screen.getByTestId("project-assistant-back"));
    expect(screen.getByTestId("project-creation-welcome")).toBeTruthy();
    fireEvent.click(screen.getByTestId("project-creation-back"));
    expect(screen.getByRole("textbox")).toHaveProperty("value", "Keep the canonical assistant draft");
    fireEvent.click(screen.getByTestId("project-new"));
    fireEvent.click(screen.getByTestId("project-creation-assistant"));
    expect(within(screen.getByTestId("project-assistant-creation")).getByRole("textbox")).toHaveProperty("value", "Create a project for the upcoming workshop");
    expect(api.send).not.toHaveBeenCalled();expect(projectWrites).toEqual([]);
    const submit = within(screen.getByTestId("project-assistant-creation")).getByRole("button", { name: "Send" });
    await waitFor(() => expect(submit).toHaveProperty("disabled", false));
    fireEvent.click(submit);
    expect(api.send).toHaveBeenCalledTimes(1);
    expect(api.send).toHaveBeenCalledWith(i18n.t("projects.creationAssistantRequest", { request: "Create a project for the upcoming workshop" }), [], "test:model", undefined, expect.any(String));
    expect(screen.getByTestId("project-assistant-creation")).toBeTruthy();
    const socket = api.sockets[api.sockets.length - 1]!;
    expect(socket.id).toBe(sid);
    await act(async () => socket.callbacks.onEvent({ type: "user_message_accepted", data: { session_id: sid, client_message_id: "another-request" } }));
    expect(within(screen.getByTestId("project-assistant-creation")).getByRole("textbox")).toHaveProperty("value", "Create a project for the upcoming workshop");
    await act(async () => socket.callbacks.onEvent({ type: "user_message_accepted", data: { session_id: sid, client_message_id: api.send.mock.calls[0][4] } }));
    expect(screen.queryByTestId("project-assistant-creation")).toBeNull();
    expect(screen.getByRole("textbox")).toHaveProperty("value", "Keep the canonical assistant draft");
    expect(screen.getByTestId("observed-transcript").textContent).toContain(history[0].content);
    fireEvent.click(screen.getByTestId("project-new"));
    fireEvent.click(screen.getByTestId("project-creation-assistant"));
    expect(within(screen.getByTestId("project-assistant-creation")).getByRole("textbox")).toHaveProperty("value", "");
    expect(api.send).toHaveBeenCalledTimes(1);expect(projectWrites).toEqual([]);
  });

  it.each(["goals", "reopened unchanged", "reopened edited"])("a late project-request ACK does not replace %s and settles only its original draft", async destination => {
    const { sid, projectWrites, readyCanonical } = projectAssistantRoutes();
    await enter(); await ready();
    fireEvent.click(screen.getByTestId("project-new"));
    fireEvent.click(screen.getByTestId("project-creation-assistant"));
    const socket = await readyCanonical();
    let page = screen.getByTestId("project-assistant-creation");
    fireEvent.change(within(page).getByRole("textbox"), { target: { value: "The submitted project request" } });
    await waitFor(() => expect(within(page).getByRole("button", { name: "Send" })).toHaveProperty("disabled", false));
    fireEvent.click(within(page).getByRole("button", { name: "Send" }));
    expect(api.send).toHaveBeenCalledTimes(1);
    const submittedId = api.send.mock.calls[0][4];
    if (destination === "goals") fireEvent.click(screen.getByTestId("nav-goals"));
    else {
      fireEvent.click(screen.getByTestId("project-assistant-back"));
      fireEvent.click(screen.getByTestId("project-creation-assistant"));
      page = screen.getByTestId("project-assistant-creation");
      expect(within(page).getByRole("textbox")).toHaveProperty("value", "The submitted project request");
      if (destination === "reopened edited") fireEvent.change(within(page).getByRole("textbox"), { target: { value: "A newer unsent project request" } });
    }
    await act(async () => socket.callbacks.onEvent({ type: "user_message_accepted", data: { session_id: sid, client_message_id: submittedId } }));
    if (destination === "goals") {
      expect(screen.getByTestId("entry-page-goals")).toBeTruthy();
      expect(screen.queryByTestId("project-assistant-creation")).toBeNull();
    } else {
      expect(within(screen.getByTestId("project-assistant-creation")).getByRole("textbox")).toHaveProperty("value", destination === "reopened unchanged" ? "" : "A newer unsent project request");
    }
    expect(api.send).toHaveBeenCalledTimes(1);expect(projectWrites).toEqual([]);
  });

  it("ignores a delayed canonical open after leaving project creation", async () => {
    const opened = deferred<{ ok: boolean; session_id: string; workspace: string }>();
    const { sid, opens, projectWrites } = projectAssistantRoutes(opened.promise);
    await enter(); await ready();
    const ordinary = api.sockets[api.sockets.length - 1]!;
    fireEvent.click(screen.getByTestId("project-new"));
    fireEvent.click(screen.getByTestId("project-creation-assistant"));
    fireEvent.change(within(screen.getByTestId("project-assistant-creation")).getByRole("textbox"), { target: { value: "Keep the waiting project draft" } });
    await waitFor(() => expect(opens).toHaveLength(1));
    fireEvent.click(screen.getByTestId("nav-goals"));
    await act(async () => opened.resolve({ ok: true, session_id: sid, workspace: "/project-entry/assistant" }));
    expect(screen.getByTestId("entry-page-goals")).toBeTruthy();
    expect(api.sockets[api.sockets.length - 1]).toBe(ordinary);
    expect(api.messages.mock.calls.some(([id]) => id === sid)).toBe(false);
    expect(api.send).not.toHaveBeenCalled();expect(projectWrites).toEqual([]);
  });

  it("reconnects the canonical socket when project creation cannot confirm its permission mode", async () => {
    const { sid, history, opens, projectWrites, readyCanonical } = projectAssistantRoutes();
    await enter(); await ready();
    fireEvent.click(screen.getByTestId("project-new"));
    fireEvent.click(screen.getByTestId("project-creation-assistant"));
    await waitFor(() => expect(api.sockets[api.sockets.length - 1]?.id).toBe(sid));
    const previous = api.sockets[api.sockets.length - 1]!;
    await act(async () => previous.callbacks.onEvent({ type: "ready", data: { session_id: sid, snapshot: { messages: history, running: false }, accepted_client_message_ids: [] } }));
    const page = screen.getByTestId("project-assistant-creation");
    const input = within(page).getByRole("textbox");
    fireEvent.change(input, { target: { value: "Keep the request through permission recovery" } });
    expect(await within(page).findByText(i18n.t("composer.modeUnavailable"))).toBeTruthy();
    expect(within(page).getByRole("button", { name: "Send" })).toHaveProperty("disabled", true);
    expect(opens).toHaveLength(1);
    fireEvent.click(within(page).getByRole("button", { name: i18n.t("common.retry") }));
    await waitFor(() => expect(api.sockets[api.sockets.length - 1]).not.toBe(previous));
    expect(previous.close).toHaveBeenCalled();
    expect(api.sockets[api.sockets.length - 1]?.id).toBe(sid);
    expect(opens).toHaveLength(1); // Retrying the mode reconnects; rereading history alone is insufficient.
    await readyCanonical();
    await waitFor(() => expect(within(page).getByRole("button", { name: "Send" })).toHaveProperty("disabled", false));
    expect(input).toHaveProperty("value", "Keep the request through permission recovery");
    expect(api.send).not.toHaveBeenCalled();expect(projectWrites).toEqual([]);
  });

  it("keeps an unsigned project request editable without sending through the ordinary session", async () => {
    const { steps } = wizardRoutes();
    await enter(); await ready();
    const ordinary = api.sockets[api.sockets.length - 1]!;
    fireEvent.click(screen.getByTestId("project-new"));
    fireEvent.click(screen.getByTestId("project-creation-assistant"));
    const page = await screen.findByTestId("project-assistant-creation");
    const input = within(page).getByRole("textbox");
    expect(input.getAttribute("placeholder")).toBe(i18n.t("projects.creationAssistantPlaceholder"));
    fireEvent.change(input, { target: { value: "Keep this project request until I sign in" } });
    expect(within(page).getByRole("button", { name: "Send" })).toHaveProperty("disabled", true);
    fireEvent.keyDown(input, { key: "Enter" });
    expect(api.send).not.toHaveBeenCalled();expect(steps).toEqual([]);
    expect(api.sockets[api.sockets.length - 1]).toBe(ordinary);
    fireEvent.click(screen.getByTestId("project-assistant-back"));
    fireEvent.click(screen.getByTestId("project-creation-assistant"));
    expect(within(screen.getByTestId("project-assistant-creation")).getByRole("textbox")).toHaveProperty("value", "Keep this project request until I sign in");
  });

  function projectAccountRoutes(initial: "a" | "b" | null) {
    api.realSidebar = true;
    const account = { current: initial, readFailed: false };
    const opens: string[] = [], projectWrites: string[] = [];
    vi.stubGlobal("fetch", async (url: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(url), "http://test").pathname;
      if (path.startsWith("/v1/projects") && init?.method === "POST") projectWrites.push(path);
      if (path === "/v1/super-assistant") {
        if (account.readFailed) throw new Error("assistant identity read failed");
        const current = account.current;
        return { ok: true, json: async () => current
          ? { ok: true, authenticated: true, context: `project-account-${current}`, identity: { id: "sa-" + current.repeat(32), name: `Assistant ${current}`, created_at: 1, updated_at: 1 } }
          : { ok: true, authenticated: false, identity: null } } as Response;
      }
      if (path === "/v1/super-assistant/conversation") {
        const context = JSON.parse(String(init?.body)).context as string;
        opens.push(context); api.assistantSession = `${context}-conversation`;
        return { ok: true, json: async () => ({ ok: true, session_id: `${context}-conversation`, workspace: `/synthetic/${context}` }) } as Response;
      }
      return { ok: true, json: async () => path === "/v1/projects" ? { ok: true, projects: [], team: [], residents: [] } : {} } as Response;
    });
    return { account, opens, projectWrites };
  }

  it("keeps an assistant identity read failure distinct from confirmed sign-out on the project request page", async () => {
    const { account, opens, projectWrites } = projectAccountRoutes(null);
    account.readFailed = true;
    await enter(); await ready();
    fireEvent.click(screen.getByTestId("project-new"));
    fireEvent.click(screen.getByTestId("project-creation-assistant"));
    const page = await screen.findByTestId("project-assistant-creation");
    expect((await within(page).findByRole("alert")).textContent).toContain(i18n.t("superAssistant.openError"));
    expect(within(page).queryByRole("button", { name: i18n.t("wall.signIn") })).toBeNull();
    expect(screen.queryByRole("dialog", { name: "login" })).toBeNull();
    expect(within(page).getByRole("button", { name: "Send" })).toHaveProperty("disabled", true);
    const request = "Keep this project request while account status is unknown";
    fireEvent.change(within(page).getByRole("textbox"), { target: { value: request } });
    account.readFailed = false;
    fireEvent.click(within(page).getByRole("button", { name: i18n.t("common.retry") }));
    expect(await within(page).findByRole("button", { name: i18n.t("wall.signIn") })).toBeTruthy();
    expect(within(page).queryByRole("alert")).toBeNull();
    expect(within(page).getByRole("textbox")).toHaveProperty("value", request);
    expect(within(page).getByRole("button", { name: "Send" })).toHaveProperty("disabled", true);
    expect(screen.queryByRole("dialog", { name: "login" })).toBeNull();
    expect(api.send).not.toHaveBeenCalled();expect(opens).toEqual([]);expect(projectWrites).toEqual([]);
  });

  it("carries an anonymous project request through its explicit sign-in entry without sending it", async () => {
    const { account, opens, projectWrites } = projectAccountRoutes(null);
    api.wall.mockResolvedValue({ enabled: false, signed_in: false });
    await enter(); await ready();
    fireEvent.click(screen.getByTestId("project-new"));
    fireEvent.click(screen.getByTestId("project-creation-assistant"));
    const request = "Keep this anonymous workshop project request";
    let page = await screen.findByTestId("project-assistant-creation");
    fireEvent.change(within(page).getByRole("textbox"), { target: { value: request } });
    // Unavailable services and unreadable credentials must retain the editable page and Back.
    for (const unavailable of ["disabled", "vault", "transport"]) {
      if(unavailable==="transport")api.wall.mockRejectedValue(new Error("account read failed"));
      else api.wall.mockResolvedValue({enabled:unavailable!=="disabled",signed_in:false,vault_unavailable:unavailable==="vault"});
      fireEvent.click(within(page).getByRole("button", { name: i18n.t("wall.signIn") }));
      await within(page).findByText(i18n.t("account.serviceUnavailable"));
      await waitFor(()=>expect(within(page).getByRole("button",{name:i18n.t("wall.signIn")})).toHaveProperty("disabled",false));
      expect(screen.queryByRole("dialog", { name: "login" })).toBeNull();
      expect(within(page).getByRole("textbox")).toHaveProperty("value", request);
      expect(screen.getByTestId("project-assistant-back")).toBeTruthy();
    }
    api.wall.mockResolvedValue({ enabled: true, signed_in: false });
    fireEvent.click(within(page).getByRole("button", { name: i18n.t("wall.signIn") }));
    await screen.findByRole("dialog", { name: "login" });
    expect(api.send).not.toHaveBeenCalled();expect(opens).toEqual([]);
    account.current = "a";
    api.wall.mockResolvedValue({ enabled: true, signed_in: true });
    fireEvent.click(screen.getByRole("button", { name: "finish login" }));
    await waitFor(() => expect(api.sockets[api.sockets.length - 1]?.id).toBe("project-account-a-conversation"));
    await ready();
    page = await screen.findByTestId("project-assistant-creation");
    expect(within(page).getByRole("textbox")).toHaveProperty("value", request);
    expect(opens).toEqual(["project-account-a"]);
    expect(api.send).not.toHaveBeenCalled();expect(projectWrites).toEqual([]);
    fireEvent.click(screen.getByTestId("project-assistant-back"));
    fireEvent.click(screen.getByTestId("project-creation-assistant"));
    expect(within(screen.getByTestId("project-assistant-creation")).getByRole("textbox")).toHaveProperty("value", request);
    expect(api.send).not.toHaveBeenCalled();
  });

  it("does not hand an authenticated account's project draft to the next signed-in account", async () => {
    const { account, opens, projectWrites } = projectAccountRoutes("a");
    await enter(); await ready();
    fireEvent.click(screen.getByTestId("project-new"));
    fireEvent.click(screen.getByTestId("project-creation-assistant"));
    await waitFor(() => expect(api.sockets[api.sockets.length - 1]?.id).toBe("project-account-a-conversation"));
    await ready();
    fireEvent.change(within(screen.getByTestId("project-assistant-creation")).getByRole("textbox"), { target: { value: "Account A's private project draft" } });
    account.current = null;
    api.wall.mockResolvedValue({ enabled: true, signed_in: false });
    await announce(WALL_CHANGED);
    await screen.findByRole("dialog", { name: "login" });
    account.current = "b";
    api.wall.mockResolvedValue({ enabled: true, signed_in: true });
    fireEvent.click(screen.getByRole("button", { name: "finish login" }));
    await waitFor(() => expect(api.sockets[api.sockets.length - 1]?.id).toBe("project-account-b-conversation"));
    await ready();
    fireEvent.click(screen.getByTestId("project-new"));
    fireEvent.click(screen.getByTestId("project-creation-assistant"));
    expect(within(await screen.findByTestId("project-assistant-creation")).getByRole("textbox")).toHaveProperty("value", "");
    expect(opens).toContain("project-account-a");expect(opens).toContain("project-account-b");
    expect(api.send).not.toHaveBeenCalled();expect(projectWrites).toEqual([]);
  });

  it.each(["goals", "welcome", "assistant", "reopened creation"])("a late creation success does not replace %s or reset a reopened draft", async (destination) => {
    const applied = deferred<Record<string, unknown>>();
    const { steps } = wizardRoutes("", "", applied.promise);
    await fillWizard();
    fireEvent.click(screen.getByTestId("wizard-next"));
    fireEvent.click(screen.getByTestId("wizard-create"));
    await waitFor(() => expect(steps).toEqual(["plan", "confirm", "apply"]));
    // Applying an authorized project may finish after navigation. Its reply owns
    // the submitted page generation, not a later page or a reopened draft.
    if (destination === "goals" || destination === "reopened creation") {
      fireEvent.click(screen.getByTestId("nav-goals"));
      expect(screen.getByTestId("entry-page-goals")).toBeTruthy();
    } else {
      fireEvent.click(screen.getByTestId("wizard-back"));
      expect(screen.getByTestId("project-creation-welcome")).toBeTruthy();
      if (destination === "assistant") fireEvent.click(screen.getByTestId("project-creation-assistant"));
    }
    expect(screen.queryByTestId("project-wizard")).toBeNull();
    if (destination === "reopened creation") {
      fireEvent.click(screen.getByTestId("project-new"));
      fireEvent.click(screen.getByTestId("project-creation-custom"));
      fireEvent.click(screen.getByTestId("wizard-step-project"));
      const name = screen.getByTestId("wizard-name") as HTMLInputElement;
      expect(name.matches(":disabled")).toBe(true);
      expect(name.value).toBe("活动复盘");
    }
    await act(async () => applied.resolve({ ok: true, project: { id: "paaaaaaaaaaaa" } }));
    if (destination === "goals") {
      expect(screen.getByTestId("entry-page-goals")).toBeTruthy();
      expect(screen.queryByTestId("project-wizard")).toBeNull();
    } else if (destination === "welcome" || destination === "assistant") {
      expect(screen.getByTestId(destination === "welcome" ? "project-creation-welcome" : "project-assistant-creation")).toBeTruthy();
      expect(screen.queryByTestId("project-wizard")).toBeNull();
    } else {
      expect(document.querySelector(".page-title")?.textContent).toBe("New project");
      const name = screen.getByTestId("wizard-name") as HTMLInputElement;
      expect(name.matches(":disabled")).toBe(false);
      expect(name.value).toBe("活动复盘");
      expect((screen.getByTestId("wizard-goal") as HTMLTextAreaElement).value).toBe("核对活动材料，保留完整结论");
      fireEvent.change(name, { target: { value: "A newer unsent project" } });
      fireEvent.change(screen.getByTestId("wizard-goal"), { target: { value: "Keep the later editing intent" } });
      expect((screen.getByTestId("wizard-name") as HTMLInputElement).value).toBe("A newer unsent project");
      expect((screen.getByTestId("wizard-goal") as HTMLTextAreaElement).value).toBe("Keep the later editing intent");
    }
    expect(steps).toEqual(["plan", "confirm", "apply"]);
    expect(api.runProjectTask).not.toHaveBeenCalled();
    expect(api.continueProject).not.toHaveBeenCalled();
  });

  it("工作目录、逐人姓名职责和共有约束都进入同一份计划，空员工行忽略", async () => {
    const { bodies, steps } = wizardRoutes();
    await fillWizard();
    fireEvent.click(screen.getByTestId("wizard-add-employee"));
    fireEvent.change(screen.getByTestId("wizard-employee-name-1"), { target: { value: "小周" } });
    fireEvent.change(screen.getByTestId("wizard-employee-duty-1"), { target: { value: "编写完整说明" } });
    fireEvent.click(screen.getByTestId("wizard-add-employee"));
    fireEvent.click(screen.getByTestId("wizard-next"));
    fireEvent.click(screen.getByTestId("wizard-create"));
    await waitFor(() => expect(steps).toEqual(["plan", "confirm", "apply"]));
    expect(bodies).toEqual([{
      requirement: "核对活动材料，保留完整结论", workspace: "/chosen/workspace", title: "活动复盘",
      employees: [
        { name: "小林", tenure: "project", duty: "核对原始材料并标出处" },
        { name: "小周", tenure: "project", duty: "编写完整说明" },
      ],
      custom_role: "不确定时先问用户",
    }]);
    await waitFor(() => expect(screen.queryByTestId("project-wizard")).toBeNull());
    expect(api.runProjectTask).not.toHaveBeenCalled();
    expect(api.continueProject).not.toHaveBeenCalled();
  });

  it.each(["plan", "confirm", "apply", "network"])("%s 失败后保留所有字段并允许重试", async (failure) => {
    const { steps } = wizardRoutes(failure);
    await fillWizard();
    fireEvent.click(screen.getByTestId("wizard-next"));
    fireEvent.click(screen.getByTestId("wizard-create"));
    expect((await screen.findByTestId("wizard-error")).textContent).toContain("creation rejected");
    fireEvent.click(screen.getByTestId("wizard-previous"));
    expect((screen.getByTestId("wizard-employee-name-0") as HTMLInputElement).value).toBe("小林");
    expect((screen.getByTestId("wizard-employee-duty-0") as HTMLInputElement).value).toBe("核对原始材料并标出处");
    expect((screen.getByTestId("wizard-custom-role") as HTMLInputElement).value).toBe("不确定时先问用户");
    fireEvent.click(screen.getByTestId("wizard-previous"));
    expect((screen.getByTestId("wizard-name") as HTMLInputElement).value).toBe("活动复盘");
    expect((screen.getByTestId("wizard-goal") as HTMLInputElement).value).toBe("核对活动材料，保留完整结论");
    expect((screen.getByTestId("wizard-workspace") as HTMLInputElement).value).toBe("/chosen/workspace");
    fireEvent.click(screen.getByTestId("wizard-next"));
    fireEvent.click(screen.getByTestId("wizard-next"));
    expect((screen.getByTestId("wizard-create") as HTMLButtonElement).disabled).toBe(false);
    const attempt = failure === "apply" ? ["plan", "confirm", "apply"] : failure === "confirm" ? ["plan", "confirm"] : ["plan"];
    expect(steps).toEqual(attempt);
    fireEvent.click(screen.getByTestId("wizard-create"));
    await waitFor(() => expect(steps).toEqual([...attempt, ...attempt]));
  });

  it("项目员工类型是静态说明，姓名职责保留且不会在配置时创建", async () => {
    const { bodies, steps } = wizardRoutes("plan");
    await fillWizard();
    const tenure = screen.getByTestId("wizard-employee-tenure-0");
    expect(tenure.tagName).not.toBe("SELECT");
    expect(tenure.textContent).toContain(i18n.t("projects.tenureProject"));
    expect(tenure.querySelector("select, input")).toBeNull();
    expect((screen.getByTestId("wizard-employee-name-0") as HTMLInputElement).value).toBe("小林");
    expect((screen.getByTestId("wizard-employee-duty-0") as HTMLInputElement).value).toBe("核对原始材料并标出处");
    expect(bodies).toEqual([]);
    expect(steps).toEqual([]);
  });});

// **W2（2026-09-27）点员工 ⇒ 进他自己的会话**：`/v1/projects/{id}` 的成员行带一个**只读指针**
// `session_id`（他最近一次真跑起来的尝试的会话）。点他 ⇒ 切到那条会话；**没有指针 ⇒ 不切**（界面中性，不许谎称）。
// Owner §8.5 replaces the employee start gate; project-wide wizard dispatch remains tested below.
describe("人机问答链：员工面上，这件活在等人回答 ⇒ 问题在屏上、就地能答", () => {
  const ATTEMPT = "p1#a2#conversation";   // 那次尝试的会话（项目员工会话 id 的形状）
  const ITEM = {
    id: "parked-1", session_id: ATTEMPT, kind: "approval", title: "写入核对后的说明？",
    body: "仅写入本项目的说明文件。", state: "pending", resolution: null, inbox: "default",
    created_at: "", resolved_at: null, session_navigation: "project", allow_text: false,
    assistant_project: { project_id: "p1", task_id: "t1", project_title: "Course",
                         task_title: "Deck", member_name: "Designer", source_session: "owner" },
  };
  /** 点左栏那个人 ⇒ 落到他那一面，会话也切到他那条尝试（W2 的只读指针）；随后把那条会话"接上"。 */
  async function openEmployeeWithParked() {
    api.realInboxCard = true; api.realSidebar = true; api.realRail = true;
    const members = [
      { id: "a1", name: "Lead", role: "coordinator", role_title: "Owner", conversation_session_id: "" },
      { id: "a2", name: "Designer", role: "designer", role_title: "Design", conversation_session_id: ATTEMPT },
    ];
    vi.stubGlobal("fetch", async (url: RequestInfo | URL) => {
      const path = new URL(String(url)).pathname;
      if (path === "/v1/projects") return { ok: true, json: async () => ({ ok: true, projects: [{ id: "p1", title: "Course",
        workspace: "/w", status: "active", members, tasks: { queued: 0 }, needs_you: [], coordinator_agent_id: "a1" }], team: [], residents: [] }) } as Response;
      if (path === "/v1/projects/p1") return { ok: true, json: async () => ({ ok: true, assistant_managed: false,
        project: { id: "p1", title: "Course", workspace: "/w", status: "active", goal: "g", artifacts: [],
          tasks: [{ id: "t1", title: "Deck", status: "running", assignee: "a2", criteria: [], instructions: "", runs: [] }] },
        members, tasks: { running: 1 }, needs_you: [], artifacts: 0 }) } as Response;
      return { ok: true, json: async () => ({}) } as Response;
    });
    // 那件活的待答项**挂在它自己那条会话上**（`/v1/inbox?session_id=<尝试会话>`），别的会话看不到它。
    api.inbox.mockImplementation(async (sessionId: string) => (sessionId === ATTEMPT ? [ITEM] : []));
    await enter(); await ready();
    fireEvent.click(await screen.findByTestId("project-employee-line"));
    await screen.findByTestId("employee-surface");
    await waitFor(() => expect(api.sockets[api.sockets.length - 1]!.id).toBe(ATTEMPT));
    const socket = api.sockets[api.sockets.length - 1]!;
    await act(async () => socket.callbacks.onEvent({ type: "ready",
      data: { session_id: ATTEMPT, mode: "interactive", snapshot: { messages: [], running: true }, accepted_client_message_ids: [] } }));
  }

  it("问题卡在内容区；答一次走原 resolveInboxItem", async () => {
    await openEmployeeWithParked();
    const title = await screen.findByText("写入核对后的说明？");
    // The pending response remains beside the employee input while history scrolls independently.
    expect(title.closest(".main-scroll")).toBeNull();
    expect(title.closest('[data-testid="conversation-response-dock"]')).toBeTruthy();
    expect(screen.getByTestId("composer-dock-full")).toBeTruthy();   // shared input remains available
    fireEvent.click(screen.getByRole("button", { name: "Approve" }));
    // ③ 答完那件活继续：这一跳交给**既有**的收件箱作答（服务端 `resolve_inbox` 就地恢复那次尝试）。
    await waitFor(() => expect(api.resolveInboxItem).toHaveBeenCalledWith("parked-1", "allow"));
  });

  it("作答被拒 ⇒ 原因照实留在既有错误位（不静默）", async () => {
    api.resolveInboxItem.mockRejectedValue(new Error("此事项当前无法回答，请返回原任务查看实际状态。"));
    await openEmployeeWithParked();
    fireEvent.click(await screen.findByRole("button", { name: "Approve" }));
    await waitFor(() => expect(screen.getByTestId("prompt-response-error").textContent)
      .toContain("此事项当前无法回答"));
  });

  it("opens the planned task's judgment picker from the global Inbox after a reload", async () => {
    api.realInboxView = true;
    api.realInboxCard = true;
    api.realSidebar = true;
    api.realRail = true;
    const projectId = "p123456789abc";
    const members = [
      { id: "j-lead", name: "Lead", role: "coordinator", kind: "coordinator" },
      { id: "j-writer", name: "Writer", role: "editor", kind: "specialist" },
    ];
    const project = { id: projectId, title: "Course", workspace: "/w", status: "active", goal: "g", artifacts: [],
      tasks: [{ id: "t1", title: "Deck", status: "queued", assignee: "j-writer", criteria: [], instructions: "", runs: [] }] };
    vi.stubGlobal("fetch", async (url: RequestInfo | URL) => {
      const path = new URL(String(url)).pathname;
      const body = path === `/v1/projects/${projectId}` ? { ok: true, assistant_managed: false, project, members, tasks: { queued: 1 }, needs_you: [] }
        : path === "/v1/library/assets" ? { ok: true, assets: [] }
        : {};
      return { ok: true, json: async () => body } as Response;
    });
    api.inbox.mockImplementation(async (sessionId?: string) => sessionId ? [] : [{
      ...ITEM, session_id: `${projectId}#j-lead#conversation`, assistant_project: undefined,
      data: {
        tool: "start_planned_project_task", reason: "project_planned_task_judgment_selection_required",
        arguments: { task_id: "t1", expected_assignee: "j-writer", expected_attempt: "" },
        planned_judgment: { title: "Activity handbook", version_mode: "exact", version: "1.9.0" },
      },
    }]);
    api.resolveInboxItem.mockResolvedValue({ ok: true });

    await enter(); await ready();
    fireEvent.click(await screen.findByTestId("rail-top-notify"));
    fireEvent.click(await screen.findByTestId("notify-menu-inbox"));
    fireEvent.click(await screen.findByRole("button", { name: "Open task and choose judgments" }));
    expect(api.resolveInboxItem).toHaveBeenCalledWith("parked-1", "deny");
    const picker = within(await screen.findByTestId("project-task-judgment-panel"));
    expect(await picker.findByText(/Version 1\.9\.0 of “Activity handbook” is missing/)).toBeTruthy();
    expect(api.runProjectTask).not.toHaveBeenCalled();
  });
});

// **多员工接力（2026-09-27 第 16 回合）**：一件活跑完（那件离开 `queued`）之后，项目按**既有分配**
// （`project.tasks` 里各件自带的 `assignee`）把下一件还没开工的活接着派出去。原来**不会**：全仓没有
// "自动推进下一件"的机制，只有两条**人工**路（旧详情页「执行」＝`/tasks/{id}/run`；`/continue`）。
// 最小做法＝**不引入新编排器**：同一颗「让他开始做」把既有的那条链一件一件接着跑。
// Owner §8.5 replaces the employee start gate; project-wide wizard dispatch remains tested below.
describe("项目级开工（Q2＝甲）：并运行 ⇒ 全队开工 ＋ 依赖等待 ＋ 自动开工", () => {
  /** 第 3 步选「创建并运行」⇒ plan→confirm→apply ⇒ 建完立刻按分工开工。 */
  /** 走三步向导并选「创建并运行」。`completes(taskId)`＝被派出去的那件**有没有跑完**
   *  （`reported`＝终结态；不跑完 ⇒ 被它挡着的下一件仍是"等待中"）。
   *  **必须在点「创建」之前**装好——"并运行"的第一次派活在 `apply` 返回的**同一个回合**里就发生。 */
  /** `shape`：`"one-chain"`＝三件**同一个岗位**（一条链，后一件等前一件）；
   *  `"multi-chain"`＝三件**三个岗位**（三条链，互不依赖 ⇒ "全队开工"时**一起**开工）。 */
  async function wizardCreateAndRun(completes: (taskId?: string) => boolean = () => true,
                                    shape: "one-chain" | "multi-chain" = "one-chain",
                                    fallback?: "empty" | "bound") {
    api.realSidebar = true;
    const runBodies: Record<string, unknown>[] = [];
    if (fallback) {
      const actual = await vi.importActual<typeof import("./api")>("./api");
      api.runProjectTask.mockImplementation(actual.runProjectTask);
    }
    const dispatched = new Set<string>();      // 派出去过（＝**已经动起来**：running）
    const finished = new Set<string>();        // 跑完（＝`reported`，终结态）
    api.continueProject.mockImplementation(async (_projectId: string, taskId?: string) => {
      if (fallback) return { ok: false, reason: "assistant_project_not_queued" };
      dispatched.add(String(taskId));
      if (completes(taskId)) finished.add(String(taskId));
      return { ok: true };
    });
    vi.stubGlobal("fetch", async (url: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(url)).pathname;
      if (path === "/v1/projects/pw1/tasks/t1/run") {
        runBodies.push(JSON.parse(String(init?.body)));
        dispatched.add("t1"); finished.add("t1");
        return { ok: true, json: async () => ({ ok: true, run_once: true, status: "running" }) } as Response;
      }
      if (path === "/v1/projects/plan") return { ok: true, json: async () => ({ ok: true, awaiting: "user-confirmation",
        plan: { id: "pl1", title: "课程开发", requirement: "做一门课" } }) } as Response;
      if (path.endsWith("/confirm")) return { ok: true, json: async () => ({ ok: true }) } as Response;
      if (path.endsWith("/apply")) return { ok: true, json: async () => ({ ok: true, project_id: "pw1", tasks: [] }) } as Response;
      if (path === "/v1/projects") return { ok: true, json: async () => ({ ok: true, projects: [], team: [], residents: [] }) } as Response;
      if (path === "/v1/projects/pw1") {
        const row = (id: string, title: string, assignee: string, role: string) => ({
          id, title, assignee, role_id: role, criteria: [], instructions: "",
          // **派出去过**＝`running`（已开动）；**跑完**＝`reported`（终结态）；两者都会挡住**同一条链**后面那件。
          status: finished.has(id) ? "reported" : dispatched.has(id) ? "running" : "queued",
          runs: dispatched.has(id) ? [{ session_id: `s-${id}` }] : [],
        });
        let tasks = shape === "one-chain"
          // 三件同一个岗位 ⇒ 一条链：t2 等 t1、t3 等 t2（"有顺序依赖的活"）。
          ? [row("t1", "体系设计", "a2", "design"), row("t2", "讲稿撰写", "a2", "design"), row("t3", "PPT", "a3", "design")]
          // 三个岗位 ⇒ 三条链：谁也不用等谁（今天的生成器就是"一个阶段一件活、各阶段岗位不同"）。
          : [row("t1", "体系设计", "a2", "design"), row("t2", "讲稿撰写", "a3", "script"), row("t3", "PPT", "a4", "ppt")];
        if (fallback) {
          const sourceAttempt = "pw1#a1#t-source#attempt";
          const source = {...row("t-source", "已完成原稿", "a1", "source"), project_id: "pw1", status: "reported",
            runs: [{session_id: sourceAttempt}]};
          const current = {...row("t1", "体系设计", "a2", "design"), project_id: "pw1", followup: fallback === "empty" ? {} : {
            kind: "review", request_id: "request-one", source_task_id: "t-source", source_attempt: sourceAttempt,
            source_author: "a1", source_report_sha256: "a".repeat(64),
            source_manifest: [{artifact_id: "a-source", path: ".project-artifacts/原稿.md", bytes: 12, sha256: "b".repeat(64)}],
            source_sha256: "c".repeat(64), supplemental_manifest: [], supplemental_sha256: "d".repeat(64), request_sha256: "e".repeat(64),
          }};
          tasks = [source, current];
        }
        return { ok: true, json: async () => ({ ok: true, assistant_managed: false,
          project: { id: "pw1", title: "课程开发", workspace: "/w", status: "active", goal: "做一门课", artifacts: [],
            tasks },
          members: [{ id: "a1", name: "总指挥", role: "coordinator", kind: "coordinator" },
                    { id: "a2", name: "课程设计师", role: "designer", kind: "specialist" },
                    { id: "a3", name: "讲稿撰写", role: "script", kind: "specialist" },
                    { id: "a4", name: "PPT 制作", role: "ppt", kind: "specialist" }],
          tasks: { queued: 3 }, needs_you: [], artifacts: 0 }) } as Response;
      }
      return { ok: true, json: async () => ({}) } as Response;
    });
    await enter(); await ready();
    fireEvent.click(await screen.findByTestId("project-new"));
    fireEvent.click(await screen.findByTestId("project-creation-custom"));
    fireEvent.change(await screen.findByTestId("wizard-name"), { target: { value: "课程开发" } });
    fireEvent.change(await screen.findByTestId("wizard-goal"), { target: { value: "做一门课" } });
    // Empty employee rows remain optional; step navigation does not dispatch any work.
    fireEvent.click(screen.getByTestId("wizard-next"));
    fireEvent.click(screen.getByTestId("wizard-next"));
    fireEvent.click(screen.getByTestId("wizard-run-create-and-run"));
    fireEvent.click(screen.getByTestId("wizard-create"));
    return { runBodies };
  }

  it.each(["bound", "empty"] as const)("ordinary App run fallback uses the full task relationship (%s)", async relationship => {
    const {runBodies} = await wizardCreateAndRun(() => true, "one-chain", relationship);
    await waitFor(() => expect(runBodies).toHaveLength(1));
    expect(api.continueProject).toHaveBeenCalledWith("pw1", "t1");
    expect(runBodies[0]).toEqual(relationship === "bound" ? {} : {workspace: "/w", chain: true});
    if (relationship === "bound") {
      expect(runBodies[0]).not.toHaveProperty("workspace");
      expect(runBodies[0]).not.toHaveProperty("chain");
    }
  });

  it("① 并运行 ⇒ 能开工的那件派出去；被依赖挡着的**保持未开工**且**在屏上标注「等待〈前件〉完成」**", async () => {
    // t1 起了、但**没跑完**（fixture 里 t1 仍是 queued）⇒ 链停在这里：这既是"不硬派"的证据，
    // 也是这条的**负向对照**——把"等待中"的活当成"已开工"验收，下面的断言必红。
    await wizardCreateAndRun(() => false);      // 派出去的那件**没跑完** ⇒ 链停在第一件
    await waitFor(() => expect(api.continueProject).toHaveBeenCalledWith("pw1", "t1"));
    // **只有第一件**被派（t2／t3 被顺序挡着 ⇒ 一件都不许硬派）。
    expect(api.continueProject.mock.calls.map((call) => call[1])).toEqual(["t1"]);
    const waiting = (task: string) => i18n.t("employeeView.waitingOn", { task });
    await screen.findByTestId("employee-surface");
    fireEvent.click(screen.getByTestId("hud-toggle"));
    const home=await screen.findByTestId("project-home-panel");
    fireEvent.click(await within(home).findByRole("button",{name:i18n.t("projectHome.team")}));
    fireEvent.click(within(home).getByRole("button",{name:"课程设计师"}));
    await waitFor(()=>expect(screen.getByTestId("employee-surface").getAttribute("data-activity")).toBe("waiting"));
    fireEvent.click(screen.getByTestId("hud-toggle"));
    const project=await screen.findByTestId("project-home-panel");
    fireEvent.click(await within(project).findByRole("button",{name:i18n.t("projectHome.panel_plan")}));
    const row=within(project).getByRole("button",{name:/^讲稿撰写/});
    expect(row.textContent).toContain(waiting("体系设计"));
    expect(row.textContent).not.toContain(i18n.t("projectNav.running"));
    expect(screen.queryByTestId("employee-work-record-t2")).toBeNull();
    expect(api.continueProject.mock.calls).toHaveLength(1);   // 只派了第一件
  });

  it("② 前件完成 ⇒ 被等待的活**自动开工**（一次动作把整条链走到头，不需要人再点）", async () => {
    await wizardCreateAndRun();                  // 派出去的这件**跑完**（reported）⇒ 链自己往下走
    await waitFor(() => expect(api.continueProject).toHaveBeenCalledWith("pw1", "t3"));
    // 三件按立项草稿的顺序（三个 stage）一件接着一件开工 —— 全在**这一次点击**里。
    expect(api.continueProject.mock.calls.map((call) => call[1])).toEqual(["t1", "t2", "t3"]);
  });

  it("③ 负向：把「等待中」的活当「已开工」验收 ⇒ 必红", async () => {
    // 只跑完第一件 ⇒ 第二件能开工、第三件仍被挡着。
    await wizardCreateAndRun((taskId) => String(taskId) === "t1");   // 只跑完第一件
    const calls = () => api.continueProject.mock.calls.map((call) => call[1]);
    await waitFor(() => expect(calls()).toContain("t2"));
    await waitFor(() => expect(api.continueProject).toHaveBeenCalledWith("pw1", "t2"));
    // t1 跑完 ⇒ t2 能开工（被派了）；t3 仍被 t2 挡着 ⇒ **没派**。
    expect(calls()).toEqual(["t1", "t2"]);
    // 而"把等待中当已开工"读法（＝只要不在 queued 就算开工）会把 t3 也算进去 ⇒ 与上面这条不符 ⇒ 红。
    expect(calls()).not.toContain("t3");
  });

  // **A1（指挥第 20 回合裁：断言不改，换夹具）**：夹具换成**多链**（三个岗位＝三条互不依赖的链）⇒
  // 「并运行 ⇒ **一次派 ≥2 件**」必须绿。今天的生成器正是一个阶段一件活、各阶段岗位不同 ⇒ 就是这种形状。
  it("④ A1：多链夹具 ⇒ 并运行**一次派 ≥2 件**（不同岗位之间没有依赖，全队一起开工）", async () => {
    await wizardCreateAndRun(() => false, "multi-chain");     // 派出去的三件都还没跑完
    const calls = () => api.continueProject.mock.calls.map((call) => call[1]);
    await waitFor(() => expect(calls()).toContain("t3"));
    // 三条链互不依赖 ⇒ **一次动作**里三件都离开了未开工（≥2 这条判据绿）。
    expect(calls().length).toBeGreaterThanOrEqual(2);
    expect(new Set(calls())).toEqual(new Set(["t1", "t2", "t3"]));
    // 而**同一条链**里的第二件仍等在后面（这条夹具里没有同链的第二件，另见①的 one-chain 夹具）。
  });
});

// **第 20 回合（2026-09-27）· V run87 的 C 那条**：项目已经在跑了，成员面却还是身份卡、面板那行还写「待开始」
// ——V 的待核假设＝**客户端手里的 `detail` 是建项那一刻取的、之后没刷新**。这里是它的可复现读数：
// 服务端那份真相变了（`live = true`）＋后端广播 `data_changed{scope:"projects"}` ⇒ **这一屏必须重读**。
describe("第 20 回合：项目一侧有写入 ⇒ 这一屏的载荷跟着重读（不再拿建项那一刻的快照当现状）", () => {
  it("广播 `PROJECTS_CHANGED` ⇒ 身份卡让位给他的流、面板那行不再是「待开始」", async () => {
    api.realSidebar = true; api.realRail = true;
    let live = false;                       // 服务端那一刻的真相：这活开动了没有
    vi.stubGlobal("fetch", async (url: RequestInfo | URL) => {
      const path = new URL(String(url)).pathname;
      const members = [{ id: "a1", name: "Lead", role: "coordinator", kind: "coordinator" },
                       { id: "a2", name: "Writer", role: "writer", kind: "specialist", role_id: "script" }];
      if (path === "/v1/projects") return { ok: true, json: async () => ({ ok: true, projects: [{ id: "p1", title: "Course",
        workspace: "/w", status: "active", members, tasks: { queued: 1 }, needs_you: [], coordinator_agent_id: "a1" }], team: [], residents: [] }) } as Response;
      if (path === "/v1/projects/p1") return { ok: true, json: async () => ({ ok: true, assistant_managed: false,
        project: { id: "p1", title: "Course", workspace: "/w", status: "active", goal: "g", artifacts: [],
          tasks: [{ id: "t1", title: "讲稿撰写", role_id: "script", assignee: "a2", criteria: [], instructions: "",
                    status: live ? "running" : "queued", runs: live ? [{ session_id: "s1" }] : [] }] },
        members, tasks: { queued: 1 }, needs_you: [], artifacts: 0 }) } as Response;
      return { ok: true, json: async () => ({}) } as Response;
    });
    await enter(); await ready();
    fireEvent.click(await screen.findByTestId("project-employee-line"));   // 点他 ⇒ 他那一面
    await screen.findByTestId("employee-surface");
    expect(screen.getByRole("textbox")).toBeTruthy();
    fireEvent.click(screen.getByTestId("hud-toggle"));
    const project=await screen.findByTestId("project-home-panel");
    fireEvent.click(await within(project).findByRole("button",{name:i18n.t("projectHome.panel_plan")}));
    const task=within(project).getByRole("button",{name:/讲稿撰写/});
    expect(task.textContent).toContain(i18n.t("projectNav.queued"));
    live=true;
    await announce(PROJECTS_CHANGED);
    await waitFor(()=>expect(screen.getByTestId("employee-surface").getAttribute("data-activity")).toBe("running"));
    await waitFor(()=>expect(task.textContent).toContain(i18n.t("projectNav.running")));
    expect(task.textContent).not.toContain(i18n.t("projectNav.queued"));
  });
});

// **P0 回归修复（2026-09-27 第 21 回合）**：`d5b5aa8b` 为把员工面板放进内容区，给 `.main-chat-body`
// 加了 `display: flex` ⇒ 它下面**每个直接子节点**都成了**同一行里的 flex item**——记录流、跳到底部那颗、
// 计划行（`TurnProgress`，样式按"整列宽"写：`.turn-progress { max-width: 48rem; margin: 0 auto }`）、
// `abandonPending` 通知、员工面板 ⇒ 计划行被压成**一根竖条**、记录流被挤窄（**普通会话面同样中招**）。
// 修法＝把 [记录流 ＋ 跳到底部 ＋ 计划行 ＋ 通知] **包回一列**（`.main-column`），**面板作这一列的兄弟**。
// 这一组的判据全部是 **DOM 结构**（不拿像素截图当单测）。
describe("P0：内容列回到一列（计划行随列宽，不再自成竖条）", () => {
  /** 让计划行出现：先有一条记录（否则 `idle` ⇒ 计划行不渲染），再来一条 `todo_write`。 */
  async function readyWithPlan() {
    api.observeTranscript = true;
    await enter(); await ready();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "做第一章" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    const socket = api.sockets[api.sockets.length - 1]!;
    await act(async () => {
      socket.callbacks.onEvent({ type: "turn_start", data: { input: "做第一章" } });
      socket.callbacks.onEvent({ type: "tool_proposed", data: {
        tool_call_id: "c1", name: "todo_write", arguments: { todos: [{ content: "写第一章", status: "in_progress" }] },
      } });
    });
    return socket;
  }

  it("计划行与记录流**同一列**：它是 `.main-column` 的后代，**不是** `.main-chat-body` 的直接子节点", async () => {
    await readyWithPlan();
    const column = document.querySelector(".main-column");
    expect(column).toBeTruthy();
    const plan = await screen.findByTestId("turn-progress");
    expect(column!.contains(plan)).toBe(true);                                  // 与记录流同一列
    expect(plan.parentElement!.classList.contains("main-chat-body")).toBe(false); // 不再是那一行里的一个 flex item
    expect(column!.querySelector(".main-scroll")).toBeTruthy();                  // 记录流也在这同一列里
    // 计划行**按整列宽**写（那条 CSS 是它的宽度来源）：它仍是 `.turn-progress`，没被改过样式口径。
    expect(plan.classList.contains("turn-progress")).toBe(true);
  });

  it("普通会话零差异：`.main-chat-body` 只有一个布局子节点（这一列），面板那一格不存在", async () => {
    await readyWithPlan();
    const body = document.querySelector(".main-chat-body")!;
    expect(body.querySelectorAll(":scope > :not([hidden])").length).toBe(1);
    expect(body.firstElementChild!.classList.contains("main-column")).toBe(true);
    expect(document.querySelector(".main-chat-body > .employee-panel")).toBeNull();
    expect(document.querySelector(".main-chat-body > .employee-panel-open")).toBeNull();
  });

  it("负向①：计划行**没被删**——同一份 todo 仍读得到那一行（不靠「藏起来」让布局不报错）", async () => {
    await readyWithPlan();
    expect(screen.getByTestId("turn-progress")).toBeTruthy();
    fireEvent.click(screen.getByTestId("turn-progress-toggle"));                 // 展开
    const plan = await screen.findByTestId("turn-progress-plan");
    expect(plan.textContent).toContain("写第一章");                              // 那一行还在、内容没丢
  });

  it("负向②：`abandonPending` 那块通知仍在**内容列**里（没被挤成右侧一列、也没消失）", async () => {
    await enter(); await ready();
    const socket = api.sockets[api.sockets.length - 1]!;
    await act(async () => socket.callbacks.onEvent({ type: "ready", data: {
      session_id: socket.id, mode: "interactive", snapshot: { messages: [], running: true }, accepted_client_message_ids: [] } }));
    api.inbox.mockResolvedValue([{
      id: "q1", session_id: socket.id, kind: "question", title: "用哪个月份口径？", body: "",
      state: "pending", resolution: null, inbox: "default", created_at: "", resolved_at: null,
      allow_text: true, data: {},
    }]);
    await announce(INBOX_CHANGED);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "按 9 月口径" } });
    fireEvent.click(screen.getByTestId("composer-send-while-pending"));
    const notice = await screen.findByTestId("abandon-pending-confirm");
    const column = document.querySelector(".main-column")!;
    expect(column.contains(notice)).toBe(true);                                 // 在内容列里
    expect(notice.parentElement!.classList.contains("main-chat-body")).toBe(false);
    expect(notice.closest(".employee-panel")).toBeNull();
  });
});

// Employee execution progress belongs to its work stream, and only during a running turn.
describe("progress stays in the active employee or ordinary conversation stream", () => {
  async function openEmployeeWithTodo(running: boolean) {
    api.realSidebar = true; api.realRail = true;
    const memberSession = "p1#a2#conversation";
    vi.stubGlobal("fetch", async (url: RequestInfo | URL) => {
      const path = new URL(String(url)).pathname;
      const members = [{ id: "a1", name: "Lead", role: "coordinator", kind: "coordinator" },
                       { id: "a2", name: "Writer", role: "writer", kind: "specialist", role_title: "撰写", conversation_session_id: memberSession }];
      if (path === "/v1/projects") return { ok: true, json: async () => ({ ok: true, projects: [{ id: "p1", title: "Course",
        workspace: "/w", status: "active", members, tasks: { queued: 1 }, needs_you: [], coordinator_agent_id: "a1" }], team: [], residents: [] }) } as Response;
      if (path === "/v1/projects/p1") return { ok: true, json: async () => ({ ok: true, assistant_managed: false,
        project: { id: "p1", title: "Course", workspace: "/w", status: "active", goal: "g", artifacts: [],
          tasks: [{ id: "t1", title: "讲稿", status: running ? "running" : "reported", assignee: "a2", role_id: "script",
                    criteria: [], instructions: "", runs: [{ session_id: memberSession }] }] },
        members, tasks: {}, needs_you: [], artifacts: 0 }) } as Response;
      return { ok: true, json: async () => ({}) } as Response;
    });
    await enter(); await ready();
    fireEvent.click(await screen.findByTestId("project-employee-line"));   // 点他 ⇒ 员工面
    await screen.findByTestId("employee-surface");
    await screen.findByTestId("employee-conversation");
    const socket = api.sockets[api.sockets.length - 1]!;
    expect(socket.id).toBe(memberSession);
    await act(async () => socket.callbacks.onEvent({ type: "ready", data: {
      session_id: socket.id, mode: "interactive", snapshot: { messages: [], running }, accepted_client_message_ids: [] } }));
    // 一份**还留着**的 todo（上一轮跑完没清）——这正是 Owner 截屏里那条"计划 0/5"的来源。
    await act(async () => socket.callbacks.onEvent({ type: "tool_proposed", data: {
      call_id: "c1", name: "todo_write", arguments: { todos: [
        { content: "写第一章", status: "done" }, { content: "写第二章", status: "pending" }] } } }));
    return socket;
  }

  it("**负向**：员工面**没有在跑的一轮** ⇒ 屏上**不得**出现 `.turn-progress`（不留空行、不占位）", async () => {
    await openEmployeeWithTodo(false);
    expect(document.querySelector(".turn-progress")).toBeNull();
    // 而那份 todo 本身**没丢**（只是这一面不再把"上一轮的计划"挂在底部）。
    expect(document.body.textContent).not.toContain("计划 1/2");
  });

  it("员工面**有在跑的一轮** ⇒ 贴在**他那条流的顶部**（在 `.main-scroll` 里），不是内容区底部", async () => {
    await openEmployeeWithTodo(true);
    const line = await screen.findByTestId("turn-progress");
    expect(line.closest(".main-scroll")).toBeTruthy();                       // 贴流顶部
    expect(line.closest(".main-chat-body")).toBeTruthy();
    expect(line.parentElement!.classList.contains("main-chat-body")).toBe(false); // 不是那一行里的兄弟（＝不悬底）
    expect(screen.getByTestId("turn-progress-toggle").textContent)
      .toContain(i18n.t("progress.plan", { done: 1, total: 2 }));
    expect(screen.getByTestId("turn-progress-toggle").textContent).not.toContain("✓");  // F-05：没做完不带勾
  });

  it("anchors restored ordinary progress immediately after the latest user message", async () => {
    api.realTranscript = true; api.realMarkdown = true;
    await enter(); await ready();
    const socket = api.sockets[api.sockets.length - 1]!;
    await act(async () => socket.callbacks.onEvent({ type: "ready", data: {
      session_id: socket.id, mode: "interactive", snapshot: { messages: [
        { role: "user", content: "之前的一题" }, { role: "assistant", content: "之前的回答" },
        { role: "user", content: "做第一章" },
      ], running: true },
      accepted_client_message_ids: [] } }));
    await act(async () => socket.callbacks.onEvent({ type: "tool_proposed", data: {
      call_id: "c1", name: "todo_write", arguments: { todos: [{ content: "写第一章", status: "pending" }] } } }));
    const line = await screen.findByTestId("turn-progress");
    const [previous, current] = screen.getAllByTestId("turn-anchor");
    expect(previous.nextElementSibling?.textContent).toContain("之前的回答");
    expect(current.nextElementSibling?.contains(line)).toBe(true);
    expect(line.closest(".main-scroll")).toBeTruthy();
    expect(screen.getAllByTestId("turn-progress")).toHaveLength(1);
  });
});

// F-02: navigation identifies the person; the content column owns one heading.
// The 2026-09-27 measurement of three names is historical, not an expected defect.
describe("F-02：员工内容区只有一个人员标题", () => {
  it("keeps the navigation label and one content heading even without a member session", async () => {
    api.realSidebar = true; api.realRail = true;
    const NAME = "讲稿撰写";
    vi.stubGlobal("fetch", async (url: RequestInfo | URL) => {
      const path = new URL(String(url)).pathname;
      const members = [{ id: "a1", name: "总指挥", role: "coordinator", kind: "coordinator" },
                       { id: "a2", name: NAME, role: "script", kind: "specialist", role_title: "课程讲稿" }];
      if (path === "/v1/projects") return { ok: true, json: async () => ({ ok: true, projects: [{ id: "p1", title: "课程开发",
        workspace: "/w", status: "active", members, tasks: {}, needs_you: [], coordinator_agent_id: "a1" }], team: [], residents: [] }) } as Response;
      if (path === "/v1/projects/p1") return { ok: true, json: async () => ({ ok: true, assistant_managed: false,
        project: { id: "p1", title: "课程开发", workspace: "/w", status: "active", goal: "g", artifacts: [],
          tasks: [{ id: "t1", title: "讲稿", status: "running", assignee: "a2", role_id: "script", criteria: [], instructions: "", runs: [{ session_id: "s1" }] }] },
        members, tasks: {}, needs_you: [], artifacts: 0 }) } as Response;
      return { ok: true, json: async () => ({}) } as Response;
    });
    await enter(); await ready();
    fireEvent.click(await screen.findByTestId("project-employee-line"));
    await screen.findByTestId("employee-surface");
    expect(screen.queryAllByText(NAME)).toHaveLength(2);
    expect(screen.getByTestId("session-title").textContent).toBe(NAME);
    expect(within(document.querySelector(".main-chat") as HTMLElement).getAllByText(NAME)).toHaveLength(1);
    expect(screen.getByTestId("employee-surface").querySelector("h1")).toBeNull();
  });
});

// **F-10 ①（Owner 口径 #3，2026-09-27）**：**内容区那一行＝本轮**（最新那份计划）；**「计划」面＝历史**
// （见 `RightRail.tabs.test.tsx` 的同一判据）。这里把"内容区只显示本轮"钉住——它与历史那一面**不是同一件事**。
describe("F-10 ①：内容区那一行＝本轮（更早的计划不在它上面）", () => {
  it("两份 `todo_write` ⇒ 内容区只显示**最新**那份；更早那份独有的待办不在这里", async () => {
    api.observeTranscript = true;
    await enter(); await ready();
    const socket = api.sockets[api.sockets.length - 1]!;
    await act(async () => socket.callbacks.onEvent({ type: "ready", data: {
      session_id: socket.id, mode: "interactive",
      snapshot: { messages: [{ role: "user", content: "做课程" }], running: true }, accepted_client_message_ids: [] } }));
    await act(async () => socket.callbacks.onEvent({ type: "tool_proposed", data: {
      call_id: "c1", name: "todo_write", arguments: { todos: [
        { content: "起草大纲", status: "done" }, { content: "写第一章", status: "pending" }] } } }));
    await act(async () => socket.callbacks.onEvent({ type: "tool_proposed", data: {
      call_id: "c2", name: "todo_write", arguments: { todos: [
        { content: "写第一章", status: "done" }, { content: "写第二章", status: "in_progress" }] } } }));
    const line = await screen.findByTestId("turn-progress-toggle");
    expect(line.textContent).toContain(i18n.t("progress.plan", { done: 1, total: 2 }));
    expect(line.textContent).not.toContain("起草大纲");        // **更早那份不在内容区**（它是「计划」那一面的历史）
  });
});

// Owner screenshots, 2026-09-29: a switched socket was previously tested as if
// it proved a visible employee conversation. Assert the actual rendered source.
describe("employee conversation ownership and visible work", () => {
  const A = "p-ui#a2#conversation";
  const B = "p-ui#a3#conversation";
  async function setupEmployee(aSession = A, bSession = B, writable = true) {
    api.realSidebar = true; api.realRail = true; api.observeTranscript = true; api.realInboxCard = true;
    const members = [
      { id: "a1", name: "Lead", role: "coordinator", kind: "coordinator", role_title: "Project lead", conversation_session_id: "" },
      { id: "a2", name: "Editor A", role: "editor", role_title: "Editor", conversation_session_id: aSession, conversation_writable:writable, status:writable?"active":"paused" },
      { id: "a3", name: "Editor B", role: "reviewer", role_title: "Reviewer", conversation_session_id: bSession },
    ];
    const tasks = [
      { id: "t1", title: "Meeting brief", status: aSession ? "running" : "queued", assignee: "a2", criteria: [], instructions: "Read the materials", runs: aSession ? [{session_id:aSession}] : [] },
      { id: "t2", title: "Check the brief", status: bSession ? "running" : "queued", assignee: "a3", criteria: [], instructions: "Check facts", runs: bSession ? [{session_id:bSession}] : [] },
    ];
    const project = {id:"p-ui", title:"Meeting preparation",workspace:"/synthetic/work",status:"active",coordinator_agent_id:"a1",members,tasks:{running:2},needs_you:[]};
    vi.stubGlobal("fetch", async (url: RequestInfo | URL) => {
      const path = new URL(String(url)).pathname;
      const json = path === "/v1/projects" ? {ok:true,projects:[project],team:[],residents:[]}
        : path === "/v1/projects/p-ui" ? {ok:true,assistant_managed:false,project:{...project,goal:"Prepare",tasks,artifacts:[]},members,tasks:{running:2},needs_you:[],artifacts:0}
        : {};
      return {ok:true,json:async()=>json} as Response;
    });
    await enter(); await ready();
    await screen.findAllByTestId("project-employee-line");
    return {members,project};
  }
  async function selectEmployee(id: string) {
    const rows = await screen.findAllByTestId("project-employee-line");
    fireEvent.click(rows.find(row => row.getAttribute("data-member-id") === id)!);
    await waitFor(() => expect(screen.getByTestId("employee-surface").getAttribute("data-member-id")).toBe(id));
  }
  const transcript = () => screen.queryByTestId("observed-transcript")?.textContent || "";

  it("restores only the selected employee text after a fresh App mount under the verified account", async () => {
    const draft = "Keep this for editor A after quitting";
    api.wall.mockResolvedValue({ enabled: true, signed_in: true, user_id: "employee-cold-owner", region: "domestic" });
    await setupEmployee(); await selectEmployee("a2");
    await waitFor(() => expect(lastItem(api.sockets)?.id).toBe(A)); await ready();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: draft } });

    cleanup(); api.sockets = [];
    await setupEmployee(); await selectEmployee("a3");
    await waitFor(() => expect(lastItem(api.sockets)?.id).toBe(B)); await ready();
    expect(screen.getByRole("textbox")).toHaveProperty("value", "");
    await selectEmployee("a2");
    await waitFor(() => expect(lastItem(api.sockets)?.id).toBe(A)); await ready();
    expect(screen.getByRole("textbox")).toHaveProperty("value", draft);
    expect(api.send).not.toHaveBeenCalled();
  });

  it.each(["socket 1008", "rejected lease"])("reopens the same employee and draft after %s and a verified same-subject recovery", async cause => {
    const account = { enabled: true, signed_in: true, user_id: "employee-owner", region: "overseas" };
    api.wall.mockResolvedValue(account);
    let context = "employee-context-before-restart";
    const identity = { id: "sa-" + "a".repeat(32), name: "Employee recovery assistant", created_at: 1, updated_at: 1 };
    vi.spyOn(assistantHooks, "useSuperAssistant").mockImplementation(ready => ({
      snapshot: ready ? { ok: true, authenticated: true, context, identity } : null,
      pending: false, loading: false, error: false, save: vi.fn(), retry: vi.fn(),
    }));
    await setupEmployee(); await selectEmployee("a2");
    await waitFor(() => expect(lastItem(api.sockets)?.id).toBe(A)); await ready();
    const previous = lastItem(api.sockets)!;
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Keep this employee draft" } });
    api.wall.mockRejectedValue(new Error("sidecar disconnected"));
    if (cause === "socket 1008") {
      await act(async () => previous.callbacks.onClose({ code: 1008 }));
    } else {
      await announce(WALL_RECHECK);
    }
    const failure = await screen.findByTestId("boot-error");
    expect(previous.close).toHaveBeenCalled();
    expect(screen.queryByTestId("employee-surface")).toBeNull();
    expect(screen.queryByDisplayValue("Keep this employee draft")).toBeNull();
    expect(screen.queryByRole("dialog", { name: "login" })).toBeNull();
    context = "employee-context-after-restart";
    api.wall.mockResolvedValue(account);
    fireEvent.click(within(failure).getByRole("button", { name: i18n.t("common.refresh") }));
    const employee = await screen.findByTestId("employee-surface");
    expect(employee.getAttribute("data-member-id")).toBe("a2");
    await waitFor(() => expect(lastItem(api.sockets)).not.toBe(previous));
    expect(lastItem(api.sockets)?.id).toBe(A); await ready();
    expect(screen.getByRole("textbox")).toHaveProperty("value", "Keep this employee draft");
    expect(api.send).not.toHaveBeenCalled();
  });

  it("turn duration ownership survives ordinary → employee → ordinary navigation", async () => {
    const ordinaryId = "timing-ordinary";
    const ordinaryText = "Ordinary task measured answer";
    const employeeText = "Employee task measured answer";
    const storedEmployee = [{ role: "assistant", content: "Employee's existing answer" }];
    const ordinaryHistory = [{ role: "user", content: "Ordinary request" },
      { role: "assistant", content: ordinaryText }];
    let now = 1_000_000;
    vi.spyOn(Date, "now").mockImplementation(() => now);
    api.realTranscript = true; api.realMarkdown = true;
    api.saved = [{ session_id: ordinaryId, title: "Timing ordinary task", workspace: "/timing/ordinary",
      agent: "cowork", updated_at: "2026-10-03T08:00:00Z", messages: 1 }];
    api.messages.mockImplementation(async id => id === A ? storedEmployee : id === ordinaryId ? ordinaryHistory : []);
    await setupEmployee();
    const ordinary = api.sockets[api.sockets.length - 1]!;
    expect(ordinary.id).toBe(ordinaryId);
    await act(async () => ordinary.callbacks.onEvent({ type: "turn_start", data: { input: "Ordinary request" } }));
    now += 95_000;
    await act(async () => ordinary.callbacks.onEvent({ type: "assistant_message", data: { text: ordinaryText } }));
    await act(async () => ordinary.callbacks.onEvent({ type: "turn_done", data: {} }));
    expect(screen.getByTestId("message-completed").textContent).toBe(i18n.t("progress.elapsed", { time: "1m35s" }));

    await selectEmployee("a2");
    await waitFor(() => expect(api.sockets[api.sockets.length - 1]?.id).toBe(A));
    const employee = api.sockets[api.sockets.length - 1]!;
    await act(async () => employee.callbacks.onEvent({ type: "ready", data: { session_id: A,
      mode: "interactive", snapshot: { messages: storedEmployee, running: false }, accepted_client_message_ids: [] } }));
    expect(within(screen.getByTestId("employee-conversation")).getByText("Employee's existing answer")).toBeTruthy();
    expect(screen.queryByText(ordinaryText)).toBeNull();
    expect(screen.queryByTestId("message-completed")).toBeNull();

    await act(async () => employee.callbacks.onEvent({ type: "turn_start", data: { input: "Employee request" } }));
    now += 2_000;
    await act(async () => employee.callbacks.onEvent({ type: "assistant_message", data: { text: employeeText } }));
    await act(async () => employee.callbacks.onEvent({ type: "turn_done", data: {} }));
    expect(within(screen.getByTestId("employee-conversation")).getByTestId("message-completed").textContent)
      .toBe(i18n.t("progress.elapsed", { time: "2s" }));
    fireEvent.click(within(document.querySelector("nav.sidebar")! as HTMLElement).getByText("Timing ordinary task"));
    await waitFor(() => expect(api.sockets[api.sockets.length - 1]?.id).toBe(ordinaryId));
    const restored = api.sockets[api.sockets.length - 1]!;
    await act(async () => restored.callbacks.onEvent({ type: "ready", data: { session_id: ordinaryId,
      mode: "interactive", snapshot: { messages: ordinaryHistory, running: false }, accepted_client_message_ids: [] } }));
    expect(screen.getByText(ordinaryText)).toBeTruthy();
    expect(screen.queryByText(employeeText)).toBeNull();
    expect(screen.queryByTestId("message-completed")).toBeNull();
  });

  it("does not let A's delayed Inbox-routing response hide B's live approval", async () => {
    await setupEmployee();
    const originalFetch = globalThis.fetch;
    const delayedWrite = deferred<Response>();
    const routingWrite = vi.fn();
    vi.stubGlobal("fetch", (url: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(url), "http://test").pathname;
      if (path.endsWith("/unattended") && init?.method === "POST") {
        routingWrite(decodeURIComponent(path.split("/")[3]), JSON.parse(String(init.body)));
        return delayedWrite.promise;
      }
      return originalFetch(url, init);
    });

    await selectEmployee("a2");
    await waitFor(() => expect(api.sockets[api.sockets.length - 1]?.id).toBe(A));
    await ready();
    fireEvent.click(screen.getByTestId("permission-menu"));
    fireEvent.click(within(screen.getByTestId("mode-menu")).getByRole("switch"));
    expect(routingWrite).toHaveBeenCalledTimes(1);
    expect(routingWrite).toHaveBeenCalledWith(A, { unattended: true });

    // B has loaded its own routing setting before A's POST is allowed to finish.
    // Both the control and the next live event must continue to describe B.
    await selectEmployee("a3");
    await waitFor(() => expect(api.sockets[api.sockets.length - 1]?.id).toBe(B));
    await ready();
    await waitFor(() => expect(api.unattended).toHaveBeenCalledWith(B));
    const socketB = api.sockets[api.sockets.length - 1]!;
    fireEvent.click(screen.getByTestId("permission-menu"));
    expect(within(screen.getByTestId("mode-menu")).getByRole("switch").getAttribute("aria-checked")).toBe("false");
    await act(async () => delayedWrite.resolve({
      ok: true, json: async () => ({ ok: true, unattended: true }),
    } as Response));
    expect(within(screen.getByTestId("mode-menu")).getByRole("switch").getAttribute("aria-checked")).toBe("false");
    expect(screen.getByTestId("app-root").getAttribute("data-session")).toBe(B);

    await act(async () => socketB.callbacks.onEvent({ type: "permission_required", data: {
      prompt_id: "b-live-approval", prompt_kind: "approval", session_id: B,
      name: "write_file", arguments: { path: "b-notes.md", content: "B's own work" },
      reason: "B must still see this approval", category: "write",
    } }));
    await waitFor(() => expect(transcript()).toContain("b-live-approval"));
    expect(transcript()).toContain("B must still see this approval");
    expect(routingWrite).toHaveBeenCalledTimes(1);
    expect(api.send).not.toHaveBeenCalled();
  });

  it.each(["employee", "coordinator"])("offers promotion for ordinary chat but never for a project %s conversation", async kind => {
    await setupEmployee();
    fireEvent.click(screen.getByRole("button", { name: i18n.t("composer.attach") }));
    expect(screen.getByText(i18n.t("projects.promoteEntry"))).toBeTruthy();
    fireEvent.click(screen.getByTestId("composer-attach-backdrop"));
    if (kind === "employee") await selectEmployee("a2");
    else {
      fireEvent.click(screen.getByTestId("project-owner-line"));
      await waitFor(() => expect(screen.getByTestId("employee-surface").getAttribute("data-member-id")).toBe("a1"));
    }
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "保留本人的草稿" } });
    fireEvent.click(screen.getByRole("button", { name: i18n.t("composer.attach") }));
    expect(screen.queryByText(i18n.t("projects.promoteEntry"))).toBeNull();
    expect(screen.getByText(i18n.t("composer.attachImage"))).toBeTruthy();
    expect(screen.getByRole("textbox")).toHaveProperty("value", "保留本人的草稿");
    expect(screen.queryByTestId("promote-dialog")).toBeNull();
  });

  it("keeps project B and its draft when project A's delayed member mutation succeeds",async()=>{
    await setupEmployee();const originalFetch=globalThis.fetch;
    const write=deferred<Response>(),mutation=vi.fn(),readsA=vi.fn(),readsB=vi.fn();
    const otherMembers=[{id:"b1",name:"Other lead",role:"coordinator",kind:"coordinator",status:"active",conversation_writable:true,conversation_session_id:"p-other#b1#conversation"}];
    const other={id:"p-other",title:"Other project",workspace:"/other",status:"active",coordinator_agent_id:"b1",members:otherMembers,tasks:{},needs_you:[]};
    vi.stubGlobal("fetch",async(url:RequestInfo|URL,init?:RequestInit)=>{
      const path=new URL(String(url),"http://test").pathname;
      if(path==="/v1/projects/p-ui/members"&&init?.method==="POST"){
        mutation(JSON.parse(String(init.body)));return write.promise;
      }
      if(path==="/v1/projects/p-other"){
        readsB();return {ok:true,json:async()=>({ok:true,assistant_managed:false,project:{...other,goal:"B remains current",tasks:[],artifacts:[]},members:otherMembers,tasks:{},needs_you:[],artifacts:0})} as Response;
      }
      const response=await originalFetch(url,init);
      if(path==="/v1/projects"){
        const data=await response.json();return {ok:true,json:async()=>({...data,projects:[...data.projects,other]})} as Response;
      }
      if(path==="/v1/projects/p-ui"){
        readsA();const data=await response.json();return {ok:true,json:async()=>({...data,project:{...data.project,roles:[{id:"editor",title:"Editor"}]}})} as Response;
      }
      return response;
    });
    await announce(PROJECTS_CHANGED);
    fireEvent.click(screen.getAllByTestId("project-owner-line").find(row=>!row.textContent?.includes("Other lead"))!);
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.id).toBe("p-ui#a1#conversation"));await ready();
    fireEvent.click(screen.getByTestId("hud-toggle"));
    const panel=await screen.findByTestId("project-home-panel");
    fireEvent.click(await within(panel).findByRole("button",{name:i18n.t("projectHome.settings")}));
    fireEvent.click(within(panel).getByText(i18n.t("projectHome.overviewControls")));
    fireEvent.click(within(panel).getByTestId("member-add-open"));
    fireEvent.change(screen.getByTestId("member-add-name"),{target:{value:"A new editor"}});
    fireEvent.change(screen.getByTestId("member-add-role"),{target:{value:"editor"}});
    fireEvent.click(screen.getByTestId("member-add-submit"));
    expect(mutation).toHaveBeenCalledWith({name:"A new editor",role_id:"editor"});
    expect(screen.getByTestId("member-add-submit")).toHaveProperty("disabled",true);

    fireEvent.click(screen.getAllByTestId("project-owner-line").find(row=>row.textContent?.includes("Other lead"))!);
    await waitFor(()=>expect(screen.getByTestId("employee-surface").getAttribute("data-member-id")).toBe("b1"));
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.id).toBe("p-other#b1#conversation"));await ready();
    expect(readsB).toHaveBeenCalled();
    fireEvent.change(screen.getByRole("textbox"),{target:{value:"B's own unsent draft"}});
    const before=readsA.mock.calls.length;
    await act(async()=>write.resolve({ok:true,json:async()=>({ok:true,agent:{id:"a4",name:"A new editor"}})} as Response));
    // A's obsolete callback must not issue a new owner-less refresh and replace B's only detail.
    expect(readsA).toHaveBeenCalledTimes(before);
    expect(screen.getByTestId("employee-surface").getAttribute("data-member-id")).toBe("b1");
    expect(screen.getByTestId("session-title").textContent).toBe("Other lead");
    expect(screen.getByTestId("app-root").getAttribute("data-session")).toBe("p-other#b1#conversation");
    expect(screen.getByRole("textbox")).toHaveProperty("value","B's own unsent draft");
    expect(api.send).not.toHaveBeenCalled();
  });

  it("closes a different project’s panel when the member changes and restores its reading position on return",async()=>{
    await setupEmployee();const originalFetch=globalThis.fetch;
    const otherMembers=[{id:"b1",name:"Other lead",role:"coordinator",kind:"coordinator",conversation_session_id:"p-other#b1#conversation"}];
    const other={id:"p-other",title:"Other project",workspace:"/other",status:"active",coordinator_agent_id:"b1",members:otherMembers,tasks:{},needs_you:[]};
    vi.stubGlobal("fetch",async(url:RequestInfo|URL)=>{
      const path=new URL(String(url)).pathname;
      if(path==="/v1/projects/p-other")return {ok:true,json:async()=>({ok:true,project:{...other,goal:"Other goal",tasks:[],artifacts:[]},members:otherMembers,tasks:{},needs_you:[],artifacts:0})} as Response;
      const response=await originalFetch(url);if(path!=="/v1/projects")return response;
      const data=await response.json();return {ok:true,json:async()=>({...data,projects:[...data.projects,other]})} as Response;
    });
    await announce(PROJECTS_CHANGED);
    fireEvent.click(screen.getAllByTestId("project-owner-line").find(row=>row.textContent?.includes("Lead"))!);
    await screen.findByTestId("hud-toggle");await ready();
    fireEvent.change(screen.getByRole("textbox"),{target:{value:"A 项目草稿"}});
    fireEvent.click(screen.getByTestId("hud-toggle"));
    await screen.findByRole("heading",{name:"Meeting preparation"});
    fireEvent.click(screen.getByRole("button",{name:"Team"}));
    fireEvent.click(screen.getAllByTestId("project-owner-line").find(row=>row.textContent?.includes("Other lead"))!);
    await waitFor(()=>expect(screen.getByTestId("session-title").textContent).toBe("Other lead"));
    expect(screen.queryByTestId("project-home-panel")).toBeNull();
    expect(screen.queryByTestId("rail-tab-project")).toBeNull();
    expect(screen.getByRole("textbox")).toHaveProperty("value","");
    fireEvent.click(screen.getAllByTestId("project-owner-line").find(row=>!row.textContent?.includes("Other lead"))!);
    await waitFor(()=>expect(screen.getByTestId("session-title").textContent).toBe("Lead"));
    fireEvent.click(screen.getByTestId("hud-toggle"));
    expect(await screen.findByTestId("project-home-team")).toBeTruthy();
  });

  it("shows the employee's restored work and keeps the composer in that record column", async () => {
    api.messages.mockImplementation(async id => id === A ? [{role:"assistant",content:"A's actual completed reply"}] : []);
    await setupEmployee(); await selectEmployee("a2");
    await waitFor(() => expect(transcript()).toContain("A's actual completed reply"));

    expect(screen.getByTestId("composer-dock-full").closest(".main-column")).toBeTruthy();
    fireEvent.click(screen.getByTestId("hud-toggle"));
    expect((await screen.findByTestId("project-home-panel")).contains(screen.getByTestId("composer-dock-full"))).toBe(false);
  });

  it("keeps an ordered ready snapshot when the earlier HTTP history finishes later", async () => {
    const old = deferred<any[]>();
    api.messages.mockImplementation(id => id === A ? old.promise : Promise.resolve([]));
    await setupEmployee(); await selectEmployee("a2");
    await waitFor(() => expect(api.sockets[api.sockets.length - 1]?.id).toBe(A));
    const socket = api.sockets[api.sockets.length - 1]!;
    await act(async () => socket.callbacks.onEvent({type:"ready",data:{session_id:A,mode:"interactive",snapshot:{messages:[{role:"assistant",content:"New ordered work"}],running:true}}}));
    expect(transcript()).toContain("New ordered work");
    await act(async () => old.resolve([{role:"assistant",content:"Stale HTTP work"}]));
    expect(transcript()).toContain("New ordered work");
    expect(transcript()).not.toContain("Stale HTTP work");
  });

  it("hides A's content and approval while B loads, then shows only B", async () => {
    const b = deferred<any[]>();
    api.messages.mockImplementation(id => id === B ? b.promise : Promise.resolve(id === A ? [{role:"assistant",content:"Only A"}] : []));
    api.inbox.mockImplementation(async id => id === A ? [{id:"a-only",session_id:A,kind:"approval",title:"Only A approval",body:"",state:"pending",inbox:"default",created_at:"",resolved_at:null,resolution:null}] : []);
    await setupEmployee(); await selectEmployee("a2");
    await waitFor(() => expect(transcript()).toContain("Only A"));
    await ready();
    await screen.findByText("Only A approval");
    await selectEmployee("a3");
    expect(transcript()).not.toContain("Only A");
    expect(screen.queryByText("Only A approval")).toBeNull();
    expect(screen.queryByTestId("employee-conversation")).toBeNull();
    await act(async () => b.resolve([{role:"assistant",content:"Only B"}]));
    await waitFor(() => expect(transcript()).toContain("Only B"));
    expect(transcript()).not.toContain("Only A");
  });

  it("keeps an empty project honest and cannot send to the previous ordinary socket",async()=>{
    const model=await setupEmployee();
    const ordinary=api.sockets[api.sockets.length-1]!;
    model.members.splice(0);await announce(PROJECTS_CHANGED);
    fireEvent.click(screen.getByTestId("project-menu-p-ui"));
    fireEvent.click(screen.getByTestId("project-menu-details"));
    await screen.findByTestId("employee-member-unavailable");
    const box=screen.getByRole("textbox");
    expect(box.getAttribute("placeholder")).toBe("This project has no members yet.");
    expect(api.memberConversation).not.toHaveBeenCalled();
    expect(screen.queryByTestId("employee-conversation")).toBeNull();
    fireEvent.change(box,{target:{value:"No recipient draft"}});fireEvent.keyDown(box,{key:"Enter"});
    fireEvent.click(screen.getByRole("button",{name:"Send"}));
    expect(api.send).not.toHaveBeenCalled();expect(screen.getByRole("button",{name:"Send"})).toHaveProperty("disabled",true);
    expect(box).toHaveProperty("value","No recipient draft");expect(ordinary.close).toHaveBeenCalled();
  });

  it("revokes a ready employee binding when that same member disappears, while retaining their draft",async()=>{
    const model=await setupEmployee();await selectEmployee("a2");
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.id).toBe(A));await ready();
    const socket=api.sockets[api.sockets.length-1]!;
    expect(socket.id).toBe(A);expect(screen.getByRole("button",{name:"Send"})).toHaveProperty("disabled",false);
    fireEvent.change(screen.getByRole("textbox"),{target:{value:"Keep A object draft"}});
    const members=[...model.members];model.members.splice(0);await announce(PROJECTS_CHANGED);
    await screen.findByTestId("employee-member-unavailable");
    // Exercise both actions before presentation assertions: a label-only fix cannot pass.
    fireEvent.keyDown(screen.getByRole("textbox"),{key:"Enter"});fireEvent.click(screen.getByRole("button",{name:"Send"}));
    expect(api.send).not.toHaveBeenCalled();expect(socket.close).toHaveBeenCalled();
    expect(screen.getByRole("button",{name:"Send"})).toHaveProperty("disabled",true);
    expect(screen.getByRole("textbox")).toHaveProperty("value","Keep A object draft");
    expect(screen.getByRole("textbox").getAttribute("placeholder")).toBe("This project has no members yet.");
    expect(screen.queryByTestId("employee-conversation")).toBeNull();
    await act(async()=>socket.callbacks.onEvent({type:"ready",data:{session_id:A,mode:"interactive",snapshot:{messages:[],running:false}}}));
    fireEvent.keyDown(screen.getByRole("textbox"),{key:"Enter"});expect(api.send).not.toHaveBeenCalled();
    model.members.push(...members);await announce(PROJECTS_CHANGED);
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]).not.toBe(socket));await ready();
    expect(api.sockets[api.sockets.length-1]?.id).toBe(A);
    expect(screen.getByRole("textbox")).toHaveProperty("value","Keep A object draft");
    expect(screen.getByRole("button",{name:"Send"})).toHaveProperty("disabled",false);
  });

  it("keeps first-contact drafts visible while initialization is pending and never sends to the old socket", async () => {
    const init=deferred<any>();api.memberConversation.mockImplementation(()=>init.promise);
    await setupEmployee("", ""); await selectEmployee("a2");
    const box=screen.getByRole("textbox");fireEvent.change(box,{target:{value:"First message"}});
    expect(screen.queryByTestId("employee-surface-start")).toBeNull();
    fireEvent.keyDown(box,{key:"Enter"});expect(api.send).not.toHaveBeenCalled();
    expect(box).toHaveProperty("value","First message");
    await act(async()=>init.resolve({ok:true,session_id:A,project_id:"p-ui",member_id:"a2",workspace:"/synthetic/work",agent:"cowork",created:true}));
    await waitFor(()=>expect(api.sockets[api.sockets.length - 1]?.id).toBe(A));await ready();
    expect(screen.getByRole("textbox")).toHaveProperty("value","First message");
    fireEvent.click(screen.getByRole("button",{name:"Send"}));expect(api.send).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("textbox")).toHaveProperty("value","");
    const socket=api.sockets[api.sockets.length - 1]!;await act(async()=>socket.callbacks.onEvent({type:"user_message_accepted",data:{session_id:A,client_message_id:api.send.mock.calls[0][4]}}));
    expect(screen.getByRole("textbox")).toHaveProperty("value","");
  });

  it("the lead without an execution conversation never inherits the worker's stream or composer", async () => {
    api.messages.mockImplementation(async id => id === A ? [{role:"assistant",content:"Private worker stream"}] : []);
    await setupEmployee(); await selectEmployee("a2");
    await waitFor(() => expect(transcript()).toContain("Private worker stream"));
    fireEvent.click(screen.getByTestId("project-owner-line"));
    await waitFor(() => expect(screen.getByTestId("employee-surface").getAttribute("data-member-id")).toBe("a1"));
    expect(transcript()).not.toContain("Private worker stream");

    expect(screen.getByRole("textbox")).toHaveProperty("value", "");
    expect(api.send).not.toHaveBeenCalled();
  });

  it("consumes A's quote once, preserves later edits and never overwrites B's existing draft", async () => {
    const messages = [{role:"assistant",content:"A's quotable finding"}];
    api.messages.mockImplementation(async id => id === A ? messages : []);
    await setupEmployee();
    api.realTranscript = true;
    await selectEmployee("a3"); await ready();

    fireEvent.change(within(screen.getByTestId("composer-dock-full")).getByRole("textbox"), {target:{value:"B's existing draft"}});
    await selectEmployee("a2");
    await waitFor(() => expect(api.sockets[api.sockets.length - 1]?.id).toBe(A));
    const socket = api.sockets[api.sockets.length - 1]!;
    await act(async () => socket.callbacks.onEvent({type:"ready",data:{session_id:A,mode:"interactive",snapshot:{messages,running:false}}}));
    fireEvent.click(await screen.findByTestId("bubble-quote"));
    const aBox = await within(screen.getByTestId("composer-dock-full")).findByRole("textbox");
    await waitFor(() => expect(aBox).toHaveProperty("value", "> A's quotable finding\n\n"));
    fireEvent.change(aBox, {target:{value:"A's edited quote draft"}});
    await selectEmployee("a3"); await ready();
    // Merely navigating back must not replay an old payload or reopen the dock.
    expect(screen.getByTestId("composer-dock-full")).toBeTruthy();

    expect(within(screen.getByTestId("composer-dock-full")).getByRole("textbox")).toHaveProperty("value", "B's existing draft");
    await selectEmployee("a2"); await ready();

    expect(within(screen.getByTestId("composer-dock-full")).getByRole("textbox")).toHaveProperty("value", "A's edited quote draft");
    expect(api.send).not.toHaveBeenCalled();
  });

  it("does not restore a cleared quote when the same employee dock is closed and reopened", async () => {
    const messages = [{role:"assistant",content:"A's quotable finding"}];
    api.messages.mockImplementation(async id => id === A ? messages : []);
    await setupEmployee(); api.realTranscript = true; await selectEmployee("a2");
    await waitFor(() => expect(api.sockets[api.sockets.length - 1]?.id).toBe(A));
    const socket = api.sockets[api.sockets.length - 1]!;
    await act(async () => socket.callbacks.onEvent({type:"ready",data:{session_id:A,mode:"interactive",snapshot:{messages,running:false}}}));
    fireEvent.click(await screen.findByTestId("bubble-quote"));
    const box = within(screen.getByTestId("composer-dock-full")).getByRole("textbox");
    await waitFor(() => expect(box).toHaveProperty("value", "> A's quotable finding\n\n"));
    fireEvent.change(box, {target:{value:"My later edit"}});
    fireEvent.change(box, {target:{value:""}});
    fireEvent.blur(box, {relatedTarget:screen.getByTestId("project-owner-line")});
    expect(screen.getByTestId("composer-dock-full")).toBeTruthy();

    expect(within(screen.getByTestId("composer-dock-full")).getByRole("textbox")).toHaveProperty("value", "");
    // A new explicit quote is a new request even after the previous one was consumed.
    fireEvent.click(screen.getByTestId("bubble-quote"));
    await waitFor(() => expect(within(screen.getByTestId("composer-dock-full")).getByRole("textbox")).toHaveProperty("value", "> A's quotable finding\n\n"));
    expect(api.send).not.toHaveBeenCalled();
  });

  async function stagePendingEmployeeMessage(bSession = B) {
    const old = deferred<any[]>();
    api.messages.mockImplementation(id => id === A ? old.promise : Promise.resolve([]));
    await setupEmployee(A, bSession); await selectEmployee("a2");
    await waitFor(() => expect(api.sockets[api.sockets.length - 1]?.id).toBe(A));
    const socket = api.sockets[api.sockets.length - 1]!;
    api.inbox.mockImplementation(async id => id === A ? [{id:"a-question",session_id:A,kind:"question",title:"A needs a decision",body:"",state:"pending",resolution:null,inbox:"default",created_at:"",resolved_at:null,allow_text:true,data:{}}] : []);
    await act(async () => socket.callbacks.onEvent({type:"ready",data:{session_id:A,mode:"interactive",snapshot:{messages:[],running:true}}}));

    fireEvent.change(within(screen.getByTestId("composer-dock-full")).getByRole("textbox"), {target:{value:"A's revised instruction"}});
    fireEvent.click(screen.getByTestId("composer-send-while-pending"));
    return socket;
  }

  it("sends a confirmed revision after loading completed, despite the socket's initial loading closure", async () => {
    const socket = await stagePendingEmployeeMessage();
    fireEvent.click(screen.getByTestId("abandon-pending-confirm-yes"));
    expect(socket.interrupt).toHaveBeenCalledOnce();
    await act(async () => socket.callbacks.onEvent({type:"interrupted",data:{}}));
    expect(api.send.mock.calls[0]?.[0]).toBe("A's revised instruction");
    expect(readAbandonOutbox()?.sessionId).toBe(A);
    const messageId = api.send.mock.calls[0]?.[4];
    await act(async () => socket.callbacks.onEvent({type:"user_message_accepted",data:{session_id:A,client_message_id:messageId}}));
    expect(readAbandonOutbox()).toBeNull();
  });

  it("never rebinds A's pending send confirmation to B after switching employees", async () => {
    const aSocket = await stagePendingEmployeeMessage();
    expect(screen.getByTestId("abandon-pending-confirm")).toBeTruthy();
    await selectEmployee("a3"); await ready();
    expect(screen.queryByTestId("abandon-pending-confirm")).toBeNull();
    expect(aSocket.interrupt).not.toHaveBeenCalled();
    expect(api.sockets[api.sockets.length - 1]!.interrupt).not.toHaveBeenCalled();
    expect(api.send).not.toHaveBeenCalled();
  });

  it("retains A's interrupted-send draft across a member with no conversation, restoring only on return to A", async () => {
    const socket = await stagePendingEmployeeMessage("");
    fireEvent.click(screen.getByTestId("abandon-pending-confirm-yes"));
    await selectEmployee("a3");
    await act(async () => socket.callbacks.onEvent({type:"interrupted",data:{}}));
    expect(api.send).not.toHaveBeenCalled();
    expect(readAbandonOutbox()?.sessionId).toBe(A);

    expect(screen.getByRole("textbox")).toHaveProperty("value", "");
    expect(screen.queryByText("A's revised instruction")).toBeNull();
    await selectEmployee("a2");
    await act(async () => socket.callbacks.onEvent({type:"ready",data:{session_id:A,mode:"interactive",snapshot:{messages:[],running:false}}}));
    await waitFor(() => expect(within(screen.getByTestId("composer-dock-full")).getByRole("textbox")).toHaveProperty("value", "A's revised instruction"));
    expect(api.send).not.toHaveBeenCalled();
  });

  it("also protects ready snapshots when entering a member already open as an ordinary session", async () => {
    api.saved = [{session_id:A,agent:"cowork",workspace:"/synthetic/work",updated_at:"2026-09-29"}];
    const old = deferred<any[]>();
    let reads = 0;
    api.messages.mockImplementation(id => id === A && ++reads > 1 ? old.promise : Promise.resolve([]));
    await setupEmployee();
    const previousSocket = api.sockets[api.sockets.length - 1]!;
    const socketsBefore = api.sockets.length;
    await selectEmployee("a2");
    await waitFor(()=>expect(api.sockets.length).toBeGreaterThan(socketsBefore));
    expect(previousSocket.close).toHaveBeenCalled();
    const socket=api.sockets[api.sockets.length-1]!;
    await act(async () => socket.callbacks.onEvent({type:"ready",data:{session_id:A,mode:"interactive",snapshot:{messages:[{role:"assistant",content:"Current same-session work"}],running:true}}}));
    await act(async () => old.resolve([{role:"assistant",content:"Old same-session HTTP"}]));
    expect(transcript()).toContain("Current same-session work");
    expect(transcript()).not.toContain("Old same-session HTTP");
  });

  it("does not apply A's accepted identical message to B's existing draft during the selection render",async()=>{
    await setupEmployee();await selectEmployee("a3");await ready();
    fireEvent.change(screen.getByRole("textbox"),{target:{value:"继续"}});
    await selectEmployee("a2");await ready();fireEvent.change(screen.getByRole("textbox"),{target:{value:"继续"}});
    fireEvent.click(screen.getByRole("button",{name:"Send"}));const socket=api.sockets[api.sockets.length-1]!;
    await act(async()=>socket.callbacks.onEvent({type:"user_message_accepted",data:{session_id:A,client_message_id:api.send.mock.calls[0][4]}}));
    expect(screen.getByRole("textbox")).toHaveProperty("value","");
    await selectEmployee("a3");
    expect(screen.getByRole("textbox")).toHaveProperty("value","继续");
  });

  it("does not replay A's old ACK against a new identical A draft after leaving and returning",async()=>{
    await setupEmployee();
    const previousSocket=api.sockets[api.sockets.length-1]!;
    await selectEmployee("a2");
    await waitFor(()=>{
      expect(api.sockets[api.sockets.length-1]).not.toBe(previousSocket);
      expect(api.sockets[api.sockets.length-1]?.id).toBe(A);
    });
    const socket=api.sockets[api.sockets.length-1]!;
    await act(async()=>socket.callbacks.onEvent({type:"ready",data:{session_id:A,mode:"interactive",snapshot:{messages:[],running:false},accepted_client_message_ids:[]}}));
    fireEvent.change(screen.getByRole("textbox"),{target:{value:"继续"}});
    const send=screen.getByRole("button",{name:"Send"}) as HTMLButtonElement;
    await waitFor(()=>expect(send.disabled).toBe(false));
    fireEvent.click(send);
    expect(api.send).toHaveBeenCalledTimes(1);
    await act(async()=>socket.callbacks.onEvent({type:"user_message_accepted",data:{session_id:A,client_message_id:api.send.mock.calls[0][4]}}));
    fireEvent.change(screen.getByRole("textbox"),{target:{value:"继续"}});
    await selectEmployee("a3");await ready();await selectEmployee("a2");
    expect(screen.getByRole("textbox")).toHaveProperty("value","继续");
  });

  it("opens a paused member's historical file with its exact readable source and no socket",async()=>{
    api.realTranscript=true;api.realMarkdown=true;api.realRail=true;
    api.messages.mockImplementation(async sid=>sid===A?[{role:"assistant",content:"[历史文件](artifact:report.md)"}]:[]);
    await setupEmployee(A,B,false);const before=api.sockets.length;await selectEmployee("a2");
    const history=await screen.findByTestId("employee-conversation");
    fireEvent.click(within(history).getByTestId("artifact-chip"));
    await waitFor(()=>expect(api.readArtifact).toHaveBeenCalledWith(A,"report.md"));
    expect(api.sockets.length).toBe(before);expect(api.memberConversation).not.toHaveBeenCalled();
  });

  it("reads a paused member's bound history without initialization or an execution socket",async()=>{
    api.messages.mockImplementation(async sid=>sid===A?[{role:"assistant",content:"Paused A history"}]:[]);
    await setupEmployee(A,B,false);const before=api.sockets.length;await selectEmployee("a2");
    await waitFor(()=>expect(transcript()).toContain("Paused A history"));
    expect(api.memberConversation).not.toHaveBeenCalled();expect(api.sockets.length).toBe(before);
    const box=screen.getByRole("textbox");fireEvent.change(box,{target:{value:"Pause draft"}});fireEvent.keyDown(box,{key:"Enter"});
    expect(api.send).not.toHaveBeenCalled();expect(box).toHaveProperty("value","Pause draft");
    expect(screen.getByText(i18n.t("employeeView.conversationReadOnly"))).toBeTruthy();
  });
  it("closes a writable member socket when that same member is paused without losing their draft",async()=>{
    const model=await setupEmployee();await selectEmployee("a2");await ready();
    const socket=api.sockets[api.sockets.length-1]!;fireEvent.change(screen.getByRole("textbox"),{target:{value:"Keep A draft"}});
    model.members[1].conversation_writable=false;model.members[1].status="paused";await announce(PROJECTS_CHANGED);
    await screen.findByText(i18n.t("employeeView.conversationReadOnly"));expect(socket.close).toHaveBeenCalled();
    expect(screen.getByRole("textbox")).toHaveProperty("value","Keep A draft");fireEvent.keyDown(screen.getByRole("textbox"),{key:"Enter"});expect(api.send).not.toHaveBeenCalled();
  });

  it("reports a failed history read and retries that same employee", async () => {
    let failed = true;
    api.messages.mockImplementation(async id => {if(id === A && failed) throw Error("history unavailable");return id === A ? [{role:"assistant",content:"Recovered A"}] : [];});
    await setupEmployee(); await selectEmployee("a2");
    await screen.findByText(i18n.t("employeeView.loadFailed"));
    failed = false;
    fireEvent.click(screen.getByRole("button",{name:i18n.t("common.retry")}));
    await waitFor(() => expect(transcript()).toContain("Recovered A"));
    expect(api.messages.mock.calls[api.messages.mock.calls.length - 1]?.[0]).toBe(A);
  });
});


describe("persona registry entry truth", () => {
  const roster = (enabled = true) => [
    {id:"cowork",name:"Cowork",family:"knowledge",enabled:true,surfaced:true},
    {id:"chat",name:"Chat",family:"chat",enabled,surfaced:true},
  ];
  it("keeps enabled Chat selected when legacy show_chat is false", async () => {
    api.realSidebar = true;
    api.personas.mockResolvedValue(roster());
    api.settings.mockResolvedValue({...settings,surfaces:{cowork:true,chat:false,code:false}});
    await enter(); await ready();
    fireEvent.click(await screen.findByTestId("rail-new-task-personas"));
    fireEvent.click(screen.getByRole("button",{name:"Chat"}));
    await waitFor(()=>expect(document.querySelector('[data-agent="chat"]')).not.toBeNull());
    await act(async()=>{});
    expect(api.sockets[api.sockets.length-1]?.agent).toBe("chat");
    expect(screen.queryByRole("dialog",{name:"folder"})).toBeNull();
  });
  it("registry disable refresh corrects Chat without waiting for legacy preferences",async()=>{
    api.realSidebar=true;api.personas.mockResolvedValue(roster());await enter();await ready();
    fireEvent.click(await screen.findByTestId("rail-new-task-personas"));fireEvent.click(screen.getByRole("button",{name:"Chat"}));
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.agent).toBe("chat"));
    api.personas.mockResolvedValue(roster(false));await announce(PERSONAS_CHANGED);
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.agent).toBe("cowork"));
  });
  it("a stale registry response cannot undo a newer disable",async()=>{
    api.realSidebar=true;api.personas.mockResolvedValue(roster());await enter();await ready();
    fireEvent.click(await screen.findByTestId("rail-new-task-personas"));fireEvent.click(screen.getByRole("button",{name:"Chat"}));
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.agent).toBe("chat"));
    const old=deferred<any[]>();api.personas.mockReturnValueOnce(old.promise).mockResolvedValue(roster(false));
    await announce(PERSONAS_CHANGED);await announce(PERSONAS_CHANGED);
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.agent).toBe("cowork"));
    await act(async()=>old.resolve(roster()));expect(api.sockets[api.sockets.length-1]?.agent).toBe("cowork");
  });

  it.each([false,true])("restores Chat from the registry; failed registry uses legacy visibility (failed=%s)",async(failed)=>{
    api.saved=[{session_id:"restored-chat",title:"Saved Chat",workspace:"",agent:"chat",updated_at:"2026-09-29T08:00:00Z",messages:1}];
    if(failed)api.personas.mockRejectedValue(new Error("registry unavailable"));else api.personas.mockResolvedValue(roster());
    await enter();await act(async()=>{});
    await waitFor(()=>expect(api.messages).toHaveBeenCalledWith("restored-chat"));
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.agent).toBe(failed?"cowork":"chat"));
  });

});


describe("native voice origin navigation",()=>{
  it("returns from B to A's draft across workspaces without adopting B's text",async()=>{
    api.realSidebar=true;
    api.saved=[
      {session_id:"voice-A",title:"Voice origin A",workspace:"/voice/a",agent:"cowork",updated_at:"2026-09-29T08:00:00Z",messages:1},
      {session_id:"voice-B",title:"Voice destination B",workspace:"/voice/b",agent:"cowork",updated_at:"2026-09-28T08:00:00Z",messages:1},
    ];
    api.dictation.mockResolvedValue({recording:true,owner:conversationVoiceOwner("","voice-A"),phase:"recording",supported:true,model_verified:true,test_passed:true});
    await enter();await ready();
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.id).toBe("voice-A"));
    fireEvent.change(screen.getByRole("textbox"),{target:{value:"A original draft"}});
    fireEvent.click(await screen.findByText("Voice destination B"));
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.id).toBe("voice-B"));
    fireEvent.change(screen.getByRole("textbox"),{target:{value:"B stays separate"}});
    fireEvent.click(await screen.findByRole("button",{name:"Return to voice input"}));
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.id).toBe("voice-A"));
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("A original draft");
    expect(api.send).not.toHaveBeenCalled();
  });
});


describe("ordinary draft navigation across workspaces",()=>{
  it("restores each conversation's unsent draft when returning across folders",async()=>{
    api.realSidebar=true;
    api.saved=[
      {session_id:"draft-A",title:"Draft origin A",workspace:"/draft/a",agent:"cowork",updated_at:"2026-09-29T08:00:00Z",messages:1},
      {session_id:"draft-B",title:"Draft destination B",workspace:"/draft/b",agent:"cowork",updated_at:"2026-09-28T08:00:00Z",messages:1},
    ];
    await enter();await ready();
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.id).toBe("draft-A"));
    fireEvent.change(screen.getByRole("textbox"),{target:{value:"A unsent work"}});
    fireEvent.click(await screen.findByText("Draft destination B"));
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.id).toBe("draft-B"));
    expect(screen.getByRole("textbox")).toHaveProperty("value", "");
    fireEvent.change(screen.getByRole("textbox"),{target:{value:"B separate work"}});
    fireEvent.click(await screen.findByText("Draft origin A"));
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.id).toBe("draft-A"));
    expect(screen.getByRole("textbox")).toHaveProperty("value", "A unsent work");
    fireEvent.click(await screen.findByText("Draft destination B"));
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.id).toBe("draft-B"));
    expect(screen.getByRole("textbox")).toHaveProperty("value", "B separate work");
    expect(api.send).not.toHaveBeenCalled();
  });
});


describe("turn duration ownership", () => {
  type Socket = (typeof api.sockets)[number];
  let now = 1_000_000;
  const history = new Map<string, any[]>();
  const currentSocket = () => api.sockets[api.sockets.length - 1]!;
  const completed = (time: string) => i18n.t("progress.elapsed", { time });
  const answer = (text: string) => screen.getAllByTestId("assistant-answer")
    .find(node => node.textContent?.includes(text))!;
  const turn = (text: string) => within(answer(text).closest<HTMLElement>('[data-testid="completed-turn"]')!);
  async function event(socket: Socket, type: string, data: any = {}) {
    await act(async () => socket.callbacks.onEvent({ type, data }));
  }
  async function snapshot(socket: Socket, messages = history.get(socket.id) || [], running = false) {
    await event(socket, "ready", { session_id: socket.id, mode: "interactive",
      snapshot: { messages, running }, accepted_client_message_ids: [] });
  }
  async function setup() {
    now = 1_000_000; history.clear();
    vi.spyOn(Date, "now").mockImplementation(() => now);
    api.realSidebar = true; api.realTranscript = true; api.realMarkdown = true;
    api.saved = [
      { session_id: "timing-A", title: "Timing origin A", workspace: "/timing/a", agent: "cowork", updated_at: "2026-10-03T08:00:00Z", messages: 1 },
      { session_id: "timing-B", title: "Timing destination B", workspace: "/timing/b", agent: "cowork", updated_at: "2026-10-02T08:00:00Z", messages: 1 },
    ];
    api.messages.mockImplementation(async id => history.get(id) || []);
    await enter();
    await waitFor(() => expect(currentSocket().id).toBe("timing-A"));
    await snapshot(currentSocket());
  }
  async function select(id: "timing-A" | "timing-B") {
    const sidebar = document.querySelector("nav.sidebar")! as HTMLElement;
    fireEvent.click(within(sidebar).getByText(id === "timing-A" ? "Timing origin A" : "Timing destination B"));
    await waitFor(() => expect(currentSocket().id).toBe(id));
    await snapshot(currentSocket());
    return currentSocket();
  }
  async function finish(socket: Socket, text: string, ms: number) {
    const input = `Request: ${text}`;
    await event(socket, "turn_start", { input });
    now += ms;
    await event(socket, "assistant_message", { text });
    await event(socket, "turn_done");
    history.set(socket.id, [...(history.get(socket.id) || []),
      { role: "user", content: input }, { role: "assistant", content: text, ts: now / 1000 }]);
    expect(answer(text)).toBeTruthy();
  }

  it("keeps A's answer from wearing B's two-second duration after A → B → A", async () => {
    await setup();
    await finish(currentSocket(), "A completed activity brief", 95_000);
    expect(turn("A completed activity brief").getByTestId("message-completed").textContent).toBe(completed("1m35s"));
    await finish(await select("timing-B"), "B completed folder naming", 2_000);
    expect(turn("B completed folder naming").getByTestId("message-completed").textContent).toBe(completed("2s"));
    await select("timing-A");
    const restored = answer("A completed activity brief");
    expect(restored).toBeTruthy();
    // Restored history has no persisted timing proof, so it must not show a duration.
    expect(turn("A completed activity brief").queryByTestId("message-completed")).toBeNull();
    expect(restored.textContent).not.toContain(completed("2s"));
    expect(screen.queryByText("B completed folder naming")).toBeNull();
  });

  it("clears a completed duration when another turn starts in the same session", async () => {
    await setup(); const socket = currentSocket();
    await finish(socket, "First completed answer", 95_000);
    expect(screen.getByTestId("message-completed").textContent).toBe(completed("1m35s"));
    await event(socket, "turn_start", { input: "A second request" });
    expect(screen.queryByTestId("message-completed")).toBeNull();
    now += 2_000;
    await event(socket, "assistant_message", { text: "Second answer before turn closes" });
    expect(answer("Second answer before turn closes")).toBeTruthy();
    expect(screen.queryByTestId("message-completed")).toBeNull();
    await event(socket, "turn_done");
    expect(turn("Second answer before turn closes").getByTestId("message-completed").textContent).toBe(completed("2s"));
  });

  it("keeps measured time when turn end adds read evidence to the same answer", async () => {
    await setup(); const socket = currentSocket();
    await event(socket, "turn_start", { input: "Use the signed source" });
    now += 7_000;
    await event(socket, "assistant_message", { text: "The answer uses a recorded source" });
    await event(socket, "turn_end", { status: "completed", read_trace: {
      mode: "custom", assets: [{ asset_id: "asset:test", asset_version: "1.0.0", read_judgment_ids: ["j1"] }],
    }});
    await event(socket, "turn_done");
    expect(turn("The answer uses a recorded source").getByTestId("message-completed").textContent).toBe(completed("7s"));
  });

  it("does not finish B with A's running timer when B's start was never observed", async () => {
    await setup(); const a = currentSocket();
    await event(a, "turn_start", { input: "A continues in the background" });
    now += 95_000;
    const b = await select("timing-B");
    await snapshot(b, [{ role: "user", content: "B began in another window" }], true);
    now += 2_000;
    await event(b, "assistant_message", { text: "B returned from its own background work" });
    await event(b, "turn_done");
    expect(answer("B returned from its own background work")).toBeTruthy();
    expect(screen.queryByTestId("message-completed")).toBeNull();
    // A closed connection cannot update the currently selected transcript or timing either.
    await event(a, "assistant_message", { text: "Late A reply" });
    await event(a, "turn_done");
    expect(screen.queryByText("Late A reply")).toBeNull();
    expect(screen.queryByTestId("message-completed")).toBeNull();
  });

  it("invalidates the old completed measurement when ready restores a different answer", async () => {
    await setup(); const socket = currentSocket();
    await finish(socket, "Locally measured old answer", 95_000);
    expect(screen.getByTestId("message-completed").textContent).toBe(completed("1m35s"));
    await snapshot(socket, [{ role: "user", content: "Request while this view was away" },
      { role: "assistant", content: "Authoritative newer history answer", ts: 999_999 }]);
    expect(answer("Authoritative newer history answer")).toBeTruthy();
    expect(screen.queryByText("Locally measured old answer")).toBeNull();
    expect(screen.queryByTestId("message-completed")).toBeNull();
  });

  it("does not reuse an interrupted connection's start after reconnecting to the same session", async () => {
    await setup(); const previous = currentSocket();
    await event(previous, "turn_start", { input: "Request before disconnection" });
    now += 95_000;
    vi.useFakeTimers();
    await act(async () => previous.callbacks.onClose({ code: 1006 }));
    await act(async () => { await vi.advanceTimersByTimeAsync(1_000); });
    const recovered = currentSocket();
    expect(recovered).not.toBe(previous); expect(recovered.id).toBe(previous.id);
    await snapshot(recovered, [{ role: "user", content: "A later run is now active" }], true);
    now += 2_000;
    await event(recovered, "assistant_message", { text: "Recovered answer without an observed start" });
    await event(recovered, "turn_done");
    expect(answer("Recovered answer without an observed start")).toBeTruthy();
    expect(screen.queryByTestId("message-completed")).toBeNull();
  });

  it("does not carry a previous account's measurement through the login gate", async () => {
    await setup(); const previous = currentSocket();
    await finish(previous, "Previous account measured answer", 95_000);
    expect(screen.getByTestId("message-completed").textContent).toBe(completed("1m35s"));
    api.wall.mockResolvedValue({ enabled: true, signed_in: false });
    await announce(WALL_CHANGED);
    await screen.findByRole("dialog", { name: "login" });
    api.wall.mockResolvedValue({ enabled: true, signed_in: true });
    fireEvent.click(screen.getByRole("button", { name: "finish login" }));
    // Signing in lands on the assistant surface. Enter an ordinary task through
    // its real navigation before asserting the shared transcript's timing.
    fireEvent.click(await screen.findByTestId("rail-new-task"));
    await waitFor(() => {
      expect(screen.getByTestId("app-root").getAttribute("data-surface")).toBe("session");
      expect(currentSocket()).not.toBe(previous);
      expect(currentSocket().id).toBe(screen.getByTestId("app-root").getAttribute("data-session"));
    });
    await snapshot(currentSocket(), [{ role: "assistant", content: "New account's restored answer" }]);
    await screen.findByText("New account's restored answer");
    expect(answer("New account's restored answer")).toBeTruthy();
    expect(screen.queryByText("Previous account measured answer")).toBeNull();
    expect(screen.queryByTestId("message-completed")).toBeNull();
  });
});

describe("local preview owner and request ordering",()=>{
  const stopped={available:true,port:null,running:false,url:null};
  const running=(url="http://127.0.0.1:43101/")=>({available:true,port:43101,running:true,url});
  async function setup(){
    api.realSidebar=true;api.realRail=true;api.observePreview=true;
    api.saved=[
      {session_id:"preview-A",title:"Preview origin A",workspace:"/preview/a",agent:"cowork",updated_at:"2026-09-29T08:00:00Z",messages:1},
      {session_id:"preview-B",title:"Preview destination B",workspace:"/preview/b",agent:"cowork",updated_at:"2026-09-28T08:00:00Z",messages:1},
    ];
    api.preview.mockImplementation(async(sid:string)=>sid==="preview-A"?running():stopped);
    const intervals=vi.spyOn(window,"setInterval");
    await enter();await ready();
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.id).toBe("preview-A"));
    await screen.findByTestId("session-preview-frame");
    const poll=async()=>{const callback=intervals.mock.calls.filter(([,delay])=>delay===4000).slice(-1)[0]?.[0];
      expect(typeof callback).toBe("function");await act(async()=>{(callback as ()=>void)();});};
    return {poll};
  }
  it("never passes A's URL into B, including the first render before effect cleanup or a late A read",async()=>{
    const {poll}=await setup();const oldA=deferred<any>(),nextB=deferred<any>();
    api.preview.mockImplementation((sid:string)=>sid==="preview-A"?oldA.promise:nextB.promise);
    await poll();api.previewFrames=[];
    fireEvent.click(screen.getByText("Preview destination B"));
    await waitFor(()=>expect(api.sockets[api.sockets.length-1]?.id).toBe("preview-B"));
    expect(api.previewFrames.some(frame=>frame.sessionId==="preview-B")).toBe(true);
    expect(api.previewFrames.filter(frame=>frame.sessionId==="preview-B").every(frame=>frame.url===undefined)).toBe(true);
    await act(async()=>oldA.resolve(running("http://127.0.0.1:43101/late-A")));
    expect(api.previewFrames.filter(frame=>frame.sessionId==="preview-B").every(frame=>frame.url===undefined)).toBe(true);
    await act(async()=>nextB.resolve(running("http://127.0.0.1:43102/")));
    expect((await screen.findByTestId("session-preview-frame")).getAttribute("src")).toBe("http://127.0.0.1:43102/");
  });
  it("does not let an older running response overwrite a newer stopped observation",async()=>{
    const {poll}=await setup();const older=deferred<any>(),newer=deferred<any>();
    api.preview.mockReturnValueOnce(older.promise).mockReturnValueOnce(newer.promise);
    await poll();await poll();await act(async()=>newer.resolve(stopped));
    expect(screen.queryByTestId("session-action-preview")).toBeNull();
    await act(async()=>older.resolve(running()));
    expect(screen.queryByTestId("session-action-preview")).toBeNull();expect(screen.queryByTestId("session-preview-frame")).toBeNull();
  });
  it("stops the original owner, invalidates outstanding reads, and preserves the user's closed-tab preference",async()=>{
    const {poll}=await setup();const read=deferred<any>(),stop=deferred<any>();
    api.preview.mockReturnValueOnce(read.promise);api.stopPreview.mockReturnValueOnce(stop.promise);
    await poll();const calls=api.preview.mock.calls.length;
    fireEvent.click(screen.getByTestId("session-preview-stop"));expect(api.stopPreview).toHaveBeenCalledWith("preview-A");
    await poll();expect(api.preview.mock.calls.length).toBe(calls);
    await act(async()=>stop.resolve({ok:true}));expect(screen.queryByTestId("session-preview-frame")).toBeNull();
    await act(async()=>read.resolve(running()));expect(screen.queryByTestId("session-action-preview")).toBeNull();
    api.preview.mockResolvedValue(running());await poll();
    expect(screen.getByTestId("session-action-preview")).toBeTruthy();expect(screen.queryByTestId("session-preview-frame")).toBeNull();
    fireEvent.click(screen.getByTestId("session-action-preview"));expect(await screen.findByTestId("session-preview-frame")).toBeTruthy();
  });
  it("a stop receipt from A cannot clear B's newer preview",async()=>{
    await setup();const stop=deferred<any>();api.stopPreview.mockReturnValueOnce(stop.promise);
    fireEvent.click(screen.getByTestId("session-preview-stop"));
    api.preview.mockImplementation(async(sid:string)=>sid==="preview-B"?running("http://127.0.0.1:43102/"):stopped);
    fireEvent.click(screen.getByText("Preview destination B"));
    await waitFor(()=>expect(screen.getByTestId("session-preview-frame").getAttribute("src")).toBe("http://127.0.0.1:43102/"));
    await act(async()=>stop.resolve({ok:true}));
    expect(screen.getByTestId("session-preview-frame").getAttribute("src")).toBe("http://127.0.0.1:43102/");
    expect(api.stopPreview).toHaveBeenCalledTimes(1);expect(api.stopPreview).toHaveBeenCalledWith("preview-A");
  });
});


// Actual App -> shared Sidebar menu -> real deleteSession -> synthetic fetch response.
// These controls do not set sessionOperationError or replace the production callback.
describe("sidebar session deletion outcomes", () => {
  const retained = "该会话仍被任务补充要求引用，请归档以隐藏并保留来源。";
  const response = (body: unknown, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body }) as Response;
  async function setup(remove: (id: string) => Promise<Response>) {
    api.realSidebar = true; api.observeTranscript = true;
    api.settings.mockResolvedValue({ ...settings, nav_layout: "flat" });
    api.saved = [
      { session_id: "delete-A", title: "Deletion source A", workspace: "/delete/a", agent: "cowork", updated_at: "2026-09-29T08:00:00Z", messages: 1 },
      { session_id: "delete-B", title: "Deletion source B", workspace: "/delete/b", agent: "cowork", updated_at: "2026-09-28T08:00:00Z", messages: 1 },
    ];
    api.messages.mockImplementation(async id => [{ role: "assistant", content: `${id} preserved history` }]);
    const calls: { path: string; method: string; body?: unknown }[] = [];
    vi.stubGlobal("fetch", async (url: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(url), "http://test").pathname;
      const method = init?.method || "GET";
      calls.push({ path, method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      if (method === "DELETE" && path.startsWith("/v1/sessions/")) return remove(decodeURIComponent(path.split("/").pop()!));
      if (method === "PATCH" && path.startsWith("/v1/sessions/")) {
        const id = decodeURIComponent(path.split("/").pop()!);
        api.saved = api.saved.map(row => row.session_id === id ? { ...row, ...JSON.parse(String(init?.body)) } : row);
        return response({ ok: true });
      }
      if (method !== "GET") throw new Error("unrelated mutation forbidden");
      return response({ ok: true, projects: [], automations: [], items: [], personas: [] });
    });
    await enter();
    await waitFor(() => expect(api.sockets[api.sockets.length - 1]?.id).toBe("delete-A"));
    const socket = api.sockets[api.sockets.length - 1]!;
    await act(async () => socket.callbacks.onEvent({ type: "ready", data: {
      session_id: socket.id, mode: "interactive", snapshot: { messages: [{ role: "assistant", content: "delete-A preserved history" }], running: false }, accepted_client_message_ids: [],
    } }));
    await waitFor(() => expect(screen.getByTestId("app-root").getAttribute("data-session")).toBe("delete-A"));
    await screen.findByText("Deletion source B");
    return calls;
  }
  function openMenu(title: string) {
    const trigger = screen.getAllByText(title).map(node => node.closest(".group")?.querySelector('[data-testid="row-menu"]')).find(Boolean);
    expect(trigger).toBeTruthy(); fireEvent.click(trigger!);
  }
  function requestDelete(title: string) {
    openMenu(title); fireEvent.click(screen.getByTestId("row-menu-delete"));
    fireEvent.click(screen.getByTestId("row-menu-delete"));
  }

  it("shows a retained-source refusal after the menu closes and keeps Archive usable", async () => {
    const calls = await setup(async () => response({ ok: false, code: "task_supplement_source_retained", error: retained }, 409));
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Original unsent work" } });
    requestDelete("Deletion source A");
    const alert = await screen.findByTestId("session-operation-error");
    expect(alert.getAttribute("role")).toBe("alert"); expect(alert.textContent).toContain(retained);
    expect(alert.textContent).toContain("Deletion source A");
    expect(screen.queryByTestId("row-menu-delete")).toBeNull();
    expect(screen.getByTestId("app-root").getAttribute("data-session")).toBe("delete-A");
    expect(screen.getByRole("textbox")).toHaveProperty("value", "Original unsent work");
    expect(screen.getByTestId("observed-transcript").textContent).toContain("delete-A preserved history");
    expect(screen.queryByTestId("prompt-response-error")).toBeNull();
    openMenu("Deletion source A"); fireEvent.click(screen.getByTestId("row-menu-archive"));
    await waitFor(() => expect(calls.some(call => call.method === "PATCH" && call.path.endsWith("delete-A") && JSON.stringify(call.body) === '{"archived":true}')).toBe(true));
    await waitFor(() => expect(screen.getByTestId("app-root").getAttribute("data-session")).not.toBe("delete-A"));
    expect(calls.filter(call => call.method === "DELETE")).toHaveLength(1);
    expect(api.saved.find(row => row.session_id === "delete-A")?.archived).toBe(true);
    expect(api.send).not.toHaveBeenCalled();
  });

  it("shows refusal for a different sidebar target without moving the open conversation", async () => {
    await setup(async () => response({ ok: false, error: retained }, 409));
    requestDelete("Deletion source B");
    const alert = await screen.findByTestId("session-operation-error");
    expect(alert.textContent).toContain("Deletion source B"); expect(alert.textContent).toContain(retained);
    expect(screen.getByTestId("app-root").getAttribute("data-session")).toBe("delete-A");
    expect(api.saved).toHaveLength(2); expect(api.send).not.toHaveBeenCalled();
  });

  it("successful deletion still refreshes the list and leaves the deleted active conversation", async () => {
    await setup(async id => { api.saved = api.saved.filter(row => row.session_id !== id); return response({ ok: true }); });
    requestDelete("Deletion source A");
    await waitFor(() => expect(screen.getByTestId("app-root").getAttribute("data-session")).not.toBe("delete-A"));
    await waitFor(() => expect(screen.queryByText("Deletion source A")).toBeNull());
    expect(screen.queryByTestId("session-operation-error")).toBeNull(); expect(api.saved.map(row => row.session_id)).toEqual(["delete-B"]);
    expect(api.send).not.toHaveBeenCalled();
  });

  it.each(["success", "failure"])("a late %s for A preserves the newly selected B history and draft", async outcome => {
    const old = deferred<Response>();
    await setup(() => old.promise); requestDelete("Deletion source A");
    fireEvent.click(screen.getByText("Deletion source B"));
    await waitFor(() => expect(screen.getByTestId("app-root").getAttribute("data-session")).toBe("delete-B"));
    await ready();
    await act(async () => api.sockets[api.sockets.length - 1]!.callbacks.onEvent({ type: "assistant_message", data: { text: "B new progress survives" } }));
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "B independent draft" } });
    await act(async () => { if (outcome === "success") api.saved = api.saved.filter(row => row.session_id !== "delete-A"); old.resolve(response(outcome === "success" ? { ok: true } : { ok: false, error: "Obsolete refusal A" }, outcome === "success" ? 200 : 409)); });
    expect(screen.getByTestId("app-root").getAttribute("data-session")).toBe("delete-B");
    expect(screen.getByRole("textbox")).toHaveProperty("value", "B independent draft");
    expect(screen.getByTestId("observed-transcript").textContent).toContain("B new progress survives");
    expect(screen.queryByTestId("session-operation-error")).toBeNull(); expect(api.send).not.toHaveBeenCalled();
  });

  it("a late older failure cannot replace the newest deletion refusal", async () => {
    const old = deferred<Response>();
    await setup(id => id === "delete-A" ? old.promise : Promise.resolve(response({ ok: false, error: "Current refusal B" }, 409)));
    requestDelete("Deletion source A"); requestDelete("Deletion source B");
    await waitFor(() => expect(screen.getByTestId("session-operation-error").textContent).toContain("Current refusal B"));
    await act(async () => old.resolve(response({ ok: false, error: "Obsolete refusal A" }, 409)));
    const alert = screen.getByTestId("session-operation-error");
    expect(alert.textContent).toContain("Current refusal B"); expect(alert.textContent).not.toContain("Obsolete refusal A");
    expect(alert.textContent).toContain("Deletion source B"); expect(api.saved).toHaveLength(2);
  });

  it("a confirmed deletion of active A still completes after starting another row's deletion", async () => {
    const old = deferred<Response>();
    await setup(id => id === "delete-A" ? old.promise : Promise.resolve(response({ ok: false, error: "Current refusal B" }, 409)));
    requestDelete("Deletion source A"); requestDelete("Deletion source B");
    await waitFor(() => expect(screen.getByTestId("session-operation-error").textContent).toContain("Current refusal B"));
    await act(async () => { api.saved = api.saved.filter(row => row.session_id !== "delete-A"); old.resolve(response({ ok: true })); });
    await waitFor(() => expect(screen.getByTestId("app-root").getAttribute("data-session")).not.toBe("delete-A"));
    expect(api.saved.map(row => row.session_id)).toEqual(["delete-B"]); expect(api.send).not.toHaveBeenCalled();
  });

  it("temporarily reveals a late deletion refusal after collapsing without changing the saved preference", async () => {
    const old = deferred<Response>(); await setup(() => old.promise);
    requestDelete("Deletion source A");
    fireEvent.click(screen.getByRole("button", { name: i18n.t("shell.collapseSidebarAria") }));
    const root = screen.getByTestId("app-root");
    expect(root.classList.contains("nav-collapsed")).toBe(true); expect(root.classList.contains("nav-peek")).toBe(false);
    expect(localStorage.getItem("coworker:nav-collapsed:v1")).toBe("1");
    await act(async () => old.resolve(response({ ok: false, error: retained }, 409)));
    const alert = await screen.findByTestId("session-operation-error");
    expect(alert.textContent).toContain(retained); expect(document.activeElement).toBe(alert);
    expect(root.classList.contains("nav-collapsed")).toBe(true); expect(root.classList.contains("nav-peek")).toBe(true);
    fireEvent.mouseLeave(alert.closest("nav")!);
    expect(root.classList.contains("nav-peek")).toBe(true);
    fireEvent.click(within(alert).getByRole("button", { name: i18n.t("common.dismiss") }));
    await waitFor(() => expect(screen.queryByTestId("session-operation-error")).toBeNull());
    expect(root.classList.contains("nav-collapsed")).toBe(true); expect(root.classList.contains("nav-peek")).toBe(false);
    expect(localStorage.getItem("coworker:nav-collapsed:v1")).toBe("1");
    expect(root.getAttribute("data-session")).toBe("delete-A"); expect(api.send).not.toHaveBeenCalled();
  });

  it("reveals a refused hover-peek deletion after the pointer leaves and hides again on dismissal", async () => {
    const old = deferred<Response>(); await setup(() => old.promise);
    fireEvent.click(screen.getByRole("button", { name: i18n.t("shell.collapseSidebarAria") }));
    const root = screen.getByTestId("app-root");
    const zone = root.querySelector(".nav-hover-zone")!; expect(zone).toBeTruthy();
    fireEvent.mouseEnter(zone); expect(root.classList.contains("nav-peek")).toBe(true);
    requestDelete("Deletion source A");
    fireEvent.mouseLeave(root.querySelector("nav.sidebar")!);
    expect(root.classList.contains("nav-peek")).toBe(false);
    await act(async () => old.resolve(response({ ok: false, error: retained }, 409)));
    const alert = await screen.findByTestId("session-operation-error");
    expect(root.classList.contains("nav-collapsed")).toBe(true); expect(root.classList.contains("nav-peek")).toBe(true);
    expect(document.activeElement).toBe(alert); expect(alert.textContent).toContain(retained);
    fireEvent.mouseLeave(alert.closest("nav")!); expect(root.classList.contains("nav-peek")).toBe(true);
    fireEvent.click(within(alert).getByRole("button", { name: i18n.t("common.dismiss") }));
    await waitFor(() => expect(screen.queryByTestId("session-operation-error")).toBeNull());
    expect(root.classList.contains("nav-collapsed")).toBe(true); expect(root.classList.contains("nav-peek")).toBe(false);
    expect(localStorage.getItem("coworker:nav-collapsed:v1")).toBe("1"); expect(api.send).not.toHaveBeenCalled();
  });

  it("only reveals the retained-source error in Work and preserves it across the real KDNA mode switch", async () => {
    const calls = await setup(async () => response({ ok: false, error: retained }, 409));
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Same-session unsent work" } });
    requestDelete("Deletion source A");
    const alert = await screen.findByTestId("session-operation-error");
    expect(alert.textContent).toContain(retained);
    fireEvent.click(screen.getByRole("button", { name: i18n.t("shell.collapseSidebarAria") }));
    const root = screen.getByTestId("app-root");
    fireEvent.mouseLeave(alert.closest("nav")!);
    expect(root.classList.contains("nav-collapsed")).toBe(true); expect(root.classList.contains("nav-peek")).toBe(true);
    fireEvent.click(screen.getByTestId("rail-mode-kdna"));
    await waitFor(() => expect(root.getAttribute("data-surface")).toBe("kdna"));
    expect(root.getAttribute("data-session")).toBe("delete-A");
    expect(screen.queryByTestId("session-operation-error")).toBeNull();
    expect(root.classList.contains("nav-collapsed")).toBe(true); expect(root.classList.contains("nav-peek")).toBe(false);
    expect(localStorage.getItem("coworker:nav-collapsed:v1")).toBe("1");
    fireEvent.mouseEnter(root.querySelector(".nav-hover-zone")!);
    expect(root.classList.contains("nav-peek")).toBe(true);
    fireEvent.click(screen.getByTestId("rail-mode-work"));
    fireEvent.mouseLeave(root.querySelector("nav.sidebar")!);
    await waitFor(() => expect(root.getAttribute("data-surface")).toBe("session"));
    const returned = await screen.findByTestId("session-operation-error");
    expect(returned.textContent).toContain(retained); expect(returned.textContent).toContain("Deletion source A");
    expect(root.getAttribute("data-session")).toBe("delete-A");
    expect(screen.getByRole("textbox")).toHaveProperty("value", "Same-session unsent work");
    expect(root.classList.contains("nav-collapsed")).toBe(true); expect(root.classList.contains("nav-peek")).toBe(true);
    fireEvent.click(within(returned).getByRole("button", { name: i18n.t("common.dismiss") }));
    await waitFor(() => expect(screen.queryByTestId("session-operation-error")).toBeNull());
    expect(root.classList.contains("nav-collapsed")).toBe(true); expect(root.classList.contains("nav-peek")).toBe(false);
    expect(localStorage.getItem("coworker:nav-collapsed:v1")).toBe("1");
    expect(calls.filter(call => call.method === "DELETE")).toHaveLength(1); expect(api.send).not.toHaveBeenCalled();
  });

  it.each([WALL_CHANGED, ASSISTANT_CONTEXT_CHANGED])("discards an old deletion result after account event %s", async event => {
    const old = deferred<Response>(); await setup(() => old.promise);
    requestDelete("Deletion source A"); await announce(event);
    const current = screen.getByTestId("app-root").getAttribute("data-session");
    await act(async () => old.resolve(response({ ok: true })));
    expect(screen.getByTestId("app-root").getAttribute("data-session")).toBe(current);
    expect(screen.queryByTestId("session-operation-error")).toBeNull(); expect(api.send).not.toHaveBeenCalled();
  });
});

describe("Phase 2 regressions: hard stop recovery, wallGate shortcuts, and en settings copy", () => {
  const stubControlFetch = (
    onStop?: (sessionId: string) => Promise<Response>,
  ) => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
        const path = new URL(String(url), "http://test").pathname;
        const stopMatch = path.match(/^\/v1\/sessions\/([^/]+)\/stop$/);
        if (stopMatch && init?.method === "POST" && onStop) {
          return onStop(decodeURIComponent(stopMatch[1]!));
        }
        if (path === "/v1/super-assistant") {
          return { ok: true, status: 200, json: async () => ({ ok: true, authenticated: false, context: "local" }) } as Response;
        }
        if (path === "/v1/projects") {
          return { ok: true, status: 200, json: async () => ({ ok: true, projects: [], team: [], residents: [] }) } as Response;
        }
        if (path.endsWith("/checkpoints")) {
          return { ok: true, status: 200, json: async () => ({ checkpoints: [] }) } as Response;
        }
        return { ok: true, status: 200, json: async () => ({}) } as Response;
      }),
    );
  };

  async function readyRunning(running: boolean) {
    const socket = api.sockets[api.sockets.length - 1]!;
    await act(async () =>
      socket.callbacks.onEvent({
        type: "ready",
        data: {
          session_id: socket.id,
          mode: "interactive",
          snapshot: { messages: [], running },
          accepted_client_message_ids: [],
        },
      }),
    );
    return socket;
  }

  it("keeps the current task shortcut when KDNA hides the single conversation stop", async () => {
    api.realSidebar = true;
    const onStop = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ ok: true }) }) as Response);
    stubControlFetch(onStop);
    await enter(); await ready();
    const socket = await readyRunning(true);
    await act(async () => socket.callbacks.onEvent({ type: "turn_start", data: { input: "Plan Qingdao" } }));
    expect(screen.getByTestId("composer-stop")).toBeTruthy();
    expect(screen.getAllByTestId("turn-progress")).toHaveLength(1);
    expect(screen.queryByTestId("turn-progress-stop")).toBeNull();
    expect(screen.queryByTestId("global-kill-btn")).toBeNull();
    fireEvent.click(screen.getByTestId("rail-mode-kdna"));
    expect(screen.getByTestId("composer-stop").closest(".main.mode-hidden")).toBeTruthy();
    expect(screen.queryByTestId("global-kill-strip")).toBeNull();
    fireEvent.keyDown(window, {key: ".", metaKey: true});
    await waitFor(() => expect(onStop).toHaveBeenCalledExactlyOnceWith(socket.id));
  });

  it("keeps parallel task status and stopping with the right conversation after switching and starting a new task", async () => {
    api.realSidebar = true;
    api.realTranscript = true;
    api.realMarkdown = true;
    api.saved = [
      { session_id: "parallel-a", title: "Background report", workspace: "/ws", agent: "cowork",
        updated_at: "2026-11-30T10:02:00Z", liveness: "working" },
      { session_id: "parallel-b", title: "Independent brief", workspace: "/ws", agent: "cowork",
        updated_at: "2026-11-30T10:01:00Z", liveness: "idle" },
    ];
    const onStop = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ ok: true }) }) as Response);
    stubControlFetch(onStop);
    await enter();
    const a = await readyRunning(true);
    expect(a.id).toBe("parallel-a");
    await act(async () => a.callbacks.onEvent({ type: "turn_start", data: { input: "Collect report findings" } }));
    expect(screen.getAllByTestId("composer-stop")).toHaveLength(1);

    fireEvent.click(screen.getByText("Independent brief"));
    await waitFor(() => expect(lastItem(api.sockets)?.id).toBe("parallel-b"));
    const b = await readyRunning(false);
    expect(screen.queryByTestId("global-kill-strip")).toBeNull();
    expect(screen.queryByTestId("composer-stop")).toBeNull();
    expect(screen.getByTestId("session-activity-parallel-a").getAttribute("data-state")).toBe("running");
    fireEvent.keyDown(window, { key: ".", metaKey: true });
    expect(onStop).not.toHaveBeenCalled();
    expect(a.interrupt).not.toHaveBeenCalled();

    const composer = within(screen.getByTestId("composer-dock-full"));
    fireEvent.change(composer.getByRole("textbox"), { target: { value: "Draft a separate brief" } });
    fireEvent.click(composer.getByRole("button", { name: "Send" }));
    await act(async () => b.callbacks.onEvent({ type: "turn_start", data: {
      input: "Draft a separate brief", client_message_id: api.send.mock.calls[0][4],
    } }));
    api.saved = api.saved.map(row => row.session_id === b.id ? { ...row, liveness: "working" } : row);
    await announce(SESSIONS_CHANGED);
    expect(screen.getAllByTestId("composer-stop")).toHaveLength(1);
    expect(screen.queryByTestId("global-kill-strip")).toBeNull();

    fireEvent.click(screen.getByTestId("rail-new-task"));
    await waitFor(() => expect(lastItem(api.sockets)?.id).not.toBe(b.id));
    await readyRunning(false);
    expect(screen.queryByTestId("global-kill-strip")).toBeNull();
    expect(screen.queryByTestId("composer-stop")).toBeNull();
    expect(screen.getByTestId("session-activity-parallel-a").getAttribute("data-state")).toBe("running");
    expect(screen.getByTestId("session-activity-parallel-b").getAttribute("data-state")).toBe("running");

    fireEvent.click(screen.getByText("Background report"));
    await waitFor(() => expect(lastItem(api.sockets)?.id).toBe(a.id));
    const returned = lastItem(api.sockets)!;
    await act(async () => returned.callbacks.onEvent({ type: "ready", data: {
      session_id: returned.id, mode: "interactive", accepted_client_message_ids: [],
      snapshot: { running: true, messages: [
        { role: "user", content: "Collect report findings" },
        { role: "assistant", content: "I found two relevant notes while preparing the report.", tool_calls: [
          { id: "report-check", function: { name: "read_file", arguments: '{"path":"notes.md"}' } },
        ] },
        { role: "tool", tool_call_id: "report-check", content: "checked", _display: { tool_status: "ok" } },
      ] },
    } }));
    expect(screen.getByTestId("turn-progress-updates").textContent).toContain("I found two relevant notes");
    expect(screen.queryByTestId("global-kill-strip")).toBeNull();
    expect(screen.getAllByTestId("composer-stop")).toHaveLength(1);
    fireEvent.click(screen.getByTestId("composer-stop"));
    await waitFor(() => expect(onStop).toHaveBeenCalledExactlyOnceWith(a.id));
    expect(returned.interrupt).toHaveBeenCalledOnce();
    expect(b.interrupt).not.toHaveBeenCalled();
  });

  it("sends a reviewed Work question once and waits for its exact server acknowledgement", async () => {
    api.realInboxCard = true;
    stubControlFetch();
    await enter(); await ready();
    const socket = await readyRunning(true);
    const identity = { prompt_id: "question-trip", prompt_kind: "question", session_id: socket.id };
    await act(async () => {
      socket.callbacks.onEvent({ type: "turn_start", data: { input: "Plan Qingdao" } });
      socket.callbacks.onEvent({ type: "question_requested", data: { ...identity, question: "How many days?", questions: [
        { header: "Days", question: "How many days?", options: ["Three days", "Four days"], allow_text: false },
        { header: "Party", question: "Who is going?", options: ["Two adults"], allow_text: false },
      ] } });
    });
    const response = within(screen.getByTestId("conversation-response-dock"));
    fireEvent.click(response.getByRole("button", { name: "Three days" }));
    fireEvent.click(response.getByRole("button", { name: "Skip this question" }));
    expect(api.respondQuestion).not.toHaveBeenCalled();
    const send = response.getByRole("button", { name: "Send answers" });
    fireEvent.click(send);
    fireEvent.click(send);
    const resolution = JSON.stringify({ Days: "Three days" });
    expect(api.respondQuestion).toHaveBeenCalledExactlyOnceWith(resolution, identity);
    expect(send).toHaveProperty("disabled", true);
    await act(async () => socket.callbacks.onEvent({ type: "prompt_response_accepted", data: { ...identity, resolution } }));
    expect(response.queryByRole("button", { name: "Send answers" })).toBeNull();
  });

  it("keeps a four-step question's multi-select on the same live request through a rerender", async () => {
    api.realInboxCard = true;
    stubControlFetch();
    await enter(); await ready();
    const socket = await readyRunning(true);
    const identity = { prompt_id: "question-shanghai-stable", prompt_kind: "question", session_id: socket.id };
    const event = (type: string, data: object) => act(async () => socket.callbacks.onEvent({ type, data }));
    const question = () => ({ ...identity, question: "When?", questions: [
      { header: "Dates", question: "When?", options: ["Weekday"], allow_text: false },
      { header: "Group", question: "With whom?", options: ["Two adults"], allow_text: false },
      { header: "Pace", question: "How fast?", options: ["Slow"], allow_text: false },
      { header: "Interests", question: "What do you want to do?", multi: true, allow_text: true, options: [
        { label: "French Concession Citywalk and coffee", description: "Walk beneath the plane trees." },
        { label: "Shanghainese food", description: "Reserve time for local restaurants." },
      ] },
    ] });
    await event("turn_start", { input: "Plan a Shanghai trip" });
    await event("question_requested", question());
    const dock = within(screen.getByTestId("conversation-response-dock"));
    for (const label of ["Weekday", "Two adults", "Slow"]) fireEvent.click(dock.getByRole("button", { name: label }));
    const first = dock.getByRole("button", { name: /Citywalk and coffee/ });
    const second = dock.getByRole("button", { name: /Shanghainese food/ });
    const review = dock.getByRole("button", { name: "Review answers" });
    expect(first.getAttribute("aria-pressed")).toBe("false");
    expect(review).toHaveProperty("disabled", true);
    fireEvent.click(first);
    await event("question_requested", question());
    expect(dock.getByRole("button", { name: /Citywalk and coffee/ })).toBe(first);
    expect(first.getAttribute("aria-pressed")).toBe("true");
    expect(review).toHaveProperty("disabled", false);
    fireEvent.click(second);
    await event("assistant_delta", { text: "waiting" });
    expect(second.getAttribute("aria-pressed")).toBe("true");
    expect(review).toHaveProperty("disabled", false);

    const input = dock.getByRole("textbox", { name: "What do you want to do?" });
    fireEvent.change(input, { target: { value: "Include bookshops" } });
    await event("question_requested", question());
    expect(input).toHaveProperty("value", "Include bookshops");
    fireEvent.click(first);
    fireEvent.click(second);
    expect(review).toHaveProperty("disabled", false); // Text alone can continue.
    fireEvent.click(first);
    fireEvent.click(second);
    fireEvent.click(review);
    expect(dock.getByText("French Concession Citywalk and coffee, Shanghainese food, Include bookshops")).toBeTruthy();
    expect(api.respondQuestion).not.toHaveBeenCalled();
    const send = dock.getByRole("button", { name: "Send answers" });
    fireEvent.click(send);
    fireEvent.click(send);
    const resolution = JSON.stringify({ Dates: "Weekday", Group: "Two adults", Pace: "Slow",
      Interests: "French Concession Citywalk and coffee, Shanghainese food, Include bookshops" });
    expect(api.respondQuestion).toHaveBeenCalledExactlyOnceWith(resolution, identity);
    await event("prompt_response_accepted", { ...identity, resolution });
    expect(dock.queryByRole("button", { name: "Send answers" })).toBeNull();
  });

  it("resolves an ordinary Auto Match from an empty trace and updates it after a real read", async () => {
    stubControlFetch();
    await enter(); await ready();
    const socket = lastItem(api.sockets)!;
    await act(async () => {
      socket.callbacks.onEvent({ type: "ready", data: { session_id: socket.id, mode: "interactive",
        snapshot: { messages: [], running: false }, work_judgment_available: true } });
      socket.callbacks.onEvent({ type: "turn_start", data: { input: "Plan Qingdao", read_trace: { mode: "auto", assets: [] } } });
    });
    fireEvent.click(screen.getByTestId("work-judgment-panel-toggle"));
    expect(screen.getByTestId("work-judgment-auto-outcome").textContent).toBe(i18n.t("workJudgment.autoReceiptEmpty"));
    expect(screen.queryByText(i18n.t("workJudgment.panelLoading"))).toBeNull();
    await act(async () => socket.callbacks.onEvent({ type: "tool_finished", data: {
      tool_call_id: "read", name: "read_kdna", status: "ok", read_trace: { mode: "auto", assets: [
        { asset_id: "asset:trip", asset_version: "1.0.0", title: "Trip judgments", read_judgment_ids: ["trip:route"] },
      ] },
    } }));
    expect(screen.getByTestId("work-judgment-auto-outcome").textContent).toBe(i18n.t("workJudgment.autoReceiptOne", { title: "Trip judgments" }));
  });

  it("P1-5: restores stop button and shows stopError on HTTP 500 while targetingCurrent && connected", async () => {
    const onStop = vi
      .fn<(sid: string) => Promise<Response>>()
      .mockResolvedValueOnce({
        ok: false,
        status: 500,
        json: async () => ({ ok: false, error: "Internal stop error (500)" }),
      } as Response)
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({ ok: true }),
      } as Response);
    stubControlFetch(onStop);

    await enter();
    const socket = await readyRunning(true);
    const stopBtn = await screen.findByTestId("composer-stop");
    expect(stopBtn.getAttribute("aria-busy")).toBeNull();

    fireEvent.click(stopBtn);

    const alert = await screen.findByTestId("conversation-stop-status");
    expect(alert.getAttribute("role")).toBe("alert");
    expect(alert.closest(".main-column")).toBeTruthy();
    expect(screen.queryByTestId("global-kill-strip")).toBeNull();
    expect(alert.textContent).toContain("Internal stop error (500)");
    expect(onStop).toHaveBeenCalledTimes(1);
    expect(onStop).toHaveBeenCalledWith(socket.id);

    // Must not stay stuck in "Stopping…" / aria-busy after failure.
    expect(stopBtn.getAttribute("aria-busy")).toBeNull();
    expect(stopBtn.getAttribute("aria-label")).toBe(i18n.t("composer.stop"));

    // Immediate retry within 1.5s works because stoppingSessionId was cleared.
    fireEvent.click(stopBtn);
    await waitFor(() => expect(onStop).toHaveBeenCalledTimes(2));
  });

  it("P1-5: does not swallow network exceptions while targetingCurrent && connected and unlocks stop button", async () => {
    const onStop = vi
      .fn<(sid: string) => Promise<Response>>()
      .mockRejectedValueOnce(new TypeError("Failed to fetch"))
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({ ok: true }),
      } as Response);
    stubControlFetch(onStop);

    await enter();
    await readyRunning(true);
    const stopBtn = await screen.findByTestId("composer-stop");

    fireEvent.click(stopBtn);

    const alert = await screen.findByTestId("conversation-stop-status");
    expect(alert.getAttribute("role")).toBe("alert");
    expect(alert.textContent).toContain(i18n.t("composer.stopFailed"));

    expect(stopBtn.getAttribute("aria-busy")).toBeNull();
    expect(stopBtn.getAttribute("aria-label")).toBe(i18n.t("composer.stop"));

    fireEvent.click(stopBtn);
    await waitFor(() => expect(onStop).toHaveBeenCalledTimes(2));
  });

  it("P1-5: clears stale stoppingSessionId and stopError when switching active sessions", async () => {
    api.realSidebar = true;
    api.saved = [
      { session_id: "stop-sess-a", title: "Stop Session A", workspace: "/ws", agent: "cowork", updated_at: "2026-11-30T10:02:00Z" },
      { session_id: "stop-sess-b", title: "Stop Session B", workspace: "/ws", agent: "cowork", updated_at: "2026-11-30T10:01:00Z" },
    ];
    const onStop = vi
      .fn<(sid: string) => Promise<Response>>()
      .mockResolvedValueOnce({
        ok: false,
        status: 500,
        json: async () => ({ ok: false, error: "Stop 500" }),
      } as Response)
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({ ok: true }),
      } as Response);
    stubControlFetch(onStop);

    await enter();
    await readyRunning(true);

    // Trigger stop error on stop-sess-a.
    fireEvent.click(await screen.findByTestId("composer-stop"));
    await screen.findByTestId("conversation-stop-status");

    // Switch to stop-sess-b -> stopError clears immediately.
    fireEvent.click(await screen.findByText("Stop Session B"));
    await waitFor(() => {
      expect(screen.getByTestId("app-root").getAttribute("data-session")).toBe("stop-sess-b");
    });
    expect(screen.queryByTestId("conversation-stop-status")).toBeNull();

    // Start an accepted stop on stop-sess-b (sets stoppingSessionId = "stop-sess-b").
    await readyRunning(true);
    const stopBtnB = await screen.findByTestId("composer-stop");
    fireEvent.click(stopBtnB);
    await waitFor(() => expect(stopBtnB.getAttribute("aria-busy")).toBe("true"));

    // Switch back to stop-sess-a -> stale stoppingSessionId clears immediately.
    fireEvent.click(await screen.findByText("Stop Session A"));
    await waitFor(() => {
      expect(screen.getByTestId("app-root").getAttribute("data-session")).toBe("stop-sess-a");
    });
    await readyRunning(true);
    expect((await screen.findByTestId("composer-stop")).getAttribute("aria-busy")).toBeNull();
  });

  it("does not show the old task's delayed stop failure in the newly selected conversation", async () => {
    api.realSidebar = true;
    api.saved = [
      { session_id: "delayed-stop-a", title: "Earlier task", workspace: "/ws", agent: "cowork", updated_at: "2026-11-30T10:02:00Z" },
      { session_id: "delayed-stop-b", title: "Selected task", workspace: "/ws", agent: "cowork", updated_at: "2026-11-30T10:01:00Z" },
    ];
    const response = deferred<Response>();
    const onStop = vi.fn(() => response.promise);
    stubControlFetch(onStop);
    await enter();
    const a = await readyRunning(true);
    expect(a.id).toBe("delayed-stop-a");
    fireEvent.click(screen.getByTestId("composer-stop"));
    await waitFor(() => expect(onStop).toHaveBeenCalledExactlyOnceWith(a.id));
    fireEvent.click(screen.getByText("Selected task"));
    await waitFor(() => expect(lastItem(api.sockets)?.id).toBe("delayed-stop-b"));
    await readyRunning(true);

    await act(async () => response.resolve({
      ok: false, status: 500, json: async () => ({ ok: false, error: "The earlier stop failed" }),
    } as Response));
    expect(screen.queryByText("The earlier stop failed")).toBeNull();
    expect(screen.queryByTestId("conversation-stop-status")).toBeNull();
    expect(screen.getByTestId("composer-stop").getAttribute("aria-busy")).toBeNull();
  });

  it("P2-5: does not call preventDefault() on palette or quick-capture shortcuts while wallGate is active", async () => {
    api.wall.mockResolvedValue({ enabled: true, signed_in: false });
    render(<App />);
    await screen.findByRole("dialog", { name: "login" });

    const cmdK = new KeyboardEvent("keydown", { key: "k", metaKey: true, cancelable: true });
    window.dispatchEvent(cmdK);
    expect(cmdK.defaultPrevented).toBe(false);

    const ctrlK = new KeyboardEvent("keydown", { key: "k", ctrlKey: true, cancelable: true });
    window.dispatchEvent(ctrlK);
    expect(ctrlK.defaultPrevented).toBe(false);

    const cmdShiftSpace = new KeyboardEvent("keydown", {
      code: "Space",
      key: " ",
      metaKey: true,
      shiftKey: true,
      cancelable: true,
    });
    window.dispatchEvent(cmdShiftSpace);
    expect(cmdShiftSpace.defaultPrevented).toBe(false);

    const ctrlShiftSpace = new KeyboardEvent("keydown", {
      code: "Space",
      key: " ",
      ctrlKey: true,
      shiftKey: true,
      cancelable: true,
    });
    window.dispatchEvent(ctrlShiftSpace);
    expect(ctrlShiftSpace.defaultPrevented).toBe(false);

    expect(screen.queryByTestId("command-palette")).toBeNull();
    expect(screen.queryByTestId("quick-capture-modal")).toBeNull();
  });

  it("P2-5: resets paletteOpen and quickCaptureOpen when signing out or entering wallGate", async () => {
    stubControlFetch();
    await enter();
    await ready();

    // 1. Open CommandPalette while signed in -> preventDefault fires and palette opens.
    const cmdK = new KeyboardEvent("keydown", { key: "k", metaKey: true, cancelable: true });
    await act(async () => {
      window.dispatchEvent(cmdK);
    });
    expect(cmdK.defaultPrevented).toBe(true);
    expect(await screen.findByTestId("command-palette")).toBeTruthy();

    // 2. Sign out via WALL_CHANGED -> returns to LoginWall and clears paletteOpen.
    api.wall.mockResolvedValue({ enabled: true, signed_in: false });
    await announce(WALL_CHANGED);
    await screen.findByRole("dialog", { name: "login" });

    const gatedCmdK = new KeyboardEvent("keydown", { key: "k", metaKey: true, cancelable: true });
    window.dispatchEvent(gatedCmdK);
    expect(gatedCmdK.defaultPrevented).toBe(false);

    // 3. Re-enter app -> CommandPalette stays closed.
    api.wall.mockResolvedValue({ enabled: true, signed_in: true });
    fireEvent.click(screen.getByRole("button", { name: "finish login" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "login" })).toBeNull());
    await ready();
    await screen.findByTestId("app-root");
    expect(screen.queryByTestId("command-palette")).toBeNull();

    // 4. Open QuickCaptureModal, then enter wallGate on focus check -> resets quickCaptureOpen.
    const quickShortcut = new KeyboardEvent("keydown", {
      code: "Space",
      key: " ",
      metaKey: true,
      shiftKey: true,
      cancelable: true,
    });
    await act(async () => {
      window.dispatchEvent(quickShortcut);
    });
    expect(quickShortcut.defaultPrevented).toBe(true);
    expect(await screen.findByTestId("quick-capture-modal")).toBeTruthy();

    api.wall.mockResolvedValue({ enabled: true, signed_in: false });
    await act(async () => {
      window.dispatchEvent(new Event("focus"));
    });
    await screen.findByRole("dialog", { name: "login" });

    api.wall.mockResolvedValue({ enabled: true, signed_in: true });
    fireEvent.click(screen.getByRole("button", { name: "finish login" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "login" })).toBeNull());
    await screen.findByTestId("app-root");
    expect(screen.queryByTestId("quick-capture-modal")).toBeNull();
  });

  it("P2-8: English settingsAdvancedHelp uses 'background organization' instead of 'background reflection'", () => {
    const text = i18n.t("shell.settingsAdvancedHelp", { lng: "en" });
    expect(text).toContain("background organization");
    expect(text).not.toContain("background reflection");
  });

  it("collapsed sidebar topbar hides phone button in OSS default and keeps viewport-clamped notification bell menu", async () => {
    api.realSidebar = true;
    await enter();
    await ready();

    // Collapse the sidebar via ⌘B
    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "b", metaKey: true, cancelable: true }));
    });
    const cluster = await screen.findByTestId("topbar-cluster");
    // OSS default (companion_edge.show_sidebar_entry === false): zero phone icon in collapsed header.
    expect(within(cluster).queryByTestId("topbar-phone")).toBeNull();
    // Notification bell stays reachable and opens viewport-clamped menu (left >= 10px).
    const bell = within(cluster).getByTestId("topbar-notify");
    fireEvent.click(bell);
    const menu = await screen.findByTestId("notify-menu");
    expect(parseInt(menu.style.left, 10)).toBeGreaterThanOrEqual(10);
    expect(within(menu).getByTestId("notify-menu-inbox")).toBeTruthy();
    expect(within(menu).getByTestId("notify-menu-updates")).toBeTruthy();
  });
});
