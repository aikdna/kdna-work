import { Buffer } from "node:buffer";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as XLSX from "xlsx";
import { RightRail } from "./RightRail";
import i18n, { initI18n } from "../i18n";
import * as api from "../api";
import { OPEN_ARTIFACT_EVENT } from "./Markdown";

vi.mock("./SpaceSection", () => ({ SpaceSection: () => null }));
vi.mock("./KdnaRailSection", () => ({ KdnaRailSection: () => null }));
vi.mock("./AccessSection", () => ({ AccessSection: () => null }));
vi.mock("./PdfPreview", () => ({ PdfPreview: () => <div>PDF pages</div> }));
vi.mock("../api", async () => ({
  ...await vi.importActual<Record<string, unknown>>("../api"),
  getArtifacts: vi.fn(), readArtifact: vi.fn(), revealArtifact: vi.fn(),
  prepareArtifactDownload: vi.fn(),
}));
initI18n();
// The judgment fact belongs to the app now (D6 rev): the rail is handed the loaded record.
const p = {
  active: true,
  sessionId: "A",
  refreshKey: 0,
  toolNames: [],
  todo: [],
  running: false,
  kdnaLoad: { state: "ready" as const, record: null },
};
const info = (name: string, kind = "text"): api.ArtifactInfo => ({ name, path: name, kind, size: 12, modified_at: 0 });
const deferred = <T,>() => { let resolve!: (value: T) => void; const promise = new Promise<T>((done) => { resolve = done; }); return { promise, resolve }; };
beforeEach(async () => {
  localStorage.clear();
  await i18n.changeLanguage("en");
  vi.mocked(api.getArtifacts).mockResolvedValue([info("report.txt")]);
  vi.mocked(api.readArtifact).mockResolvedValue({ ok: true, path: "report.txt", kind: "text", content: "report body" });
  vi.mocked(api.revealArtifact).mockResolvedValue({ ok: true });
});
afterEach(() => { cleanup(); vi.clearAllMocks(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });
const open = async (name = "report.txt") => { await screen.findByText(name); fireEvent.click(document.querySelector<HTMLButtonElement>(`[data-artifact-path="${name}"]`)!); };

describe("task-scoped file workbench", () => {
  it("keeps same-path reply versions separate from each other and from the working file", async () => {
    const path = "drafts/补货清单.csv";
    const filename = "补货清单.csv";
    const firstId = "a".repeat(32);
    const secondId = "b".repeat(32);
    const first = { ok:true, path, kind:"text", content:"First reply bytes", historical:true };
    const second = { ok:true, path, kind:"text", content:"Second reply bytes", historical:true };
    const pendingFirst = deferred<api.ArtifactContent>();
    const clickReply = (replyId: string | null, target = path) => act(() => window.dispatchEvent(
      new CustomEvent(OPEN_ARTIFACT_EVENT, { detail: { path: target, sessionId: p.sessionId, replyId } }),
    ));
    vi.mocked(api.getArtifacts).mockResolvedValue([{ ...info(filename), path: `elsewhere/${filename}` }]);
    vi.mocked(api.readArtifact).mockImplementation(async (_sid, target, history, replyId) => {
      if (history) return replyId === firstId ? first : second;
      if (target === "") return {ok:true,path:target,kind:"folder",entries:[{name:"drafts",dir:true,size:0}]};
      if (target === "drafts") return {ok:true,path:target,kind:"folder",entries:[{name:filename,dir:false,size:13}]};
      return {ok:true,path:target,kind:"text",content:"Manually edited workspace bytes"};
    });
    vi.mocked(api.readArtifact).mockReturnValueOnce(pendingFirst.promise);
    render(<RightRail {...p} workspace="/session/work" />);
    await screen.findByText(filename);
    clickReply(firstId);
    await waitFor(() => expect(api.readArtifact).toHaveBeenLastCalledWith(p.sessionId, path, true, firstId));
    clickReply(secondId);
    await screen.findByText("Second reply bytes");
    await act(async () => pendingFirst.resolve(first));
    expect(screen.queryByText("First reply bytes")).toBeNull();
    expect(api.readArtifact).toHaveBeenLastCalledWith(p.sessionId, path, true, secondId);
    clickReply(firstId);
    await screen.findByText("First reply bytes");

    fireEvent.click(screen.getByTestId("preview-file-actions"));
    expect(screen.queryByRole("menuitem", {name:"Open original"})).toBeNull();
    fireEvent.click(screen.getByRole("menuitem", {name:"Show current file in Files"}));
    await waitFor(() => expect(document.querySelector(`[data-tree-path="${path}"]`)).not.toBeNull());
    fireEvent.click(document.querySelector(`[data-tree-path="${path}"]`)!);
    await screen.findByText("Manually edited workspace bytes");
    expect(api.readArtifact).toHaveBeenLastCalledWith(p.sessionId, path);
    expect(api.readArtifact).not.toHaveBeenCalledWith(p.sessionId, `elsewhere/${filename}`);
  });

  it("shows a legacy reply as unverified without looking up current bytes", async () => {
    const path = "drafts/notice.md";
    render(<RightRail {...p} />);
    act(() => window.dispatchEvent(new CustomEvent(OPEN_ARTIFACT_EVENT, {detail:{path,sessionId:p.sessionId,replyId:null}})));
    await screen.findByText("This reply's file version could not be verified. Open Files to see the current file.");
    expect(api.readArtifact).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("preview-file-actions"));
    expect(screen.getByRole("menuitem", {name:"Show current file in Files"})).toBeTruthy();
    expect(screen.queryByRole("menuitem", {name:/Download/})).toBeNull();
  });

  it("uses the same reply id and exact name for preview, media, and both download requests", async () => {
    const real = await vi.importActual<typeof import("../api")>("../api");
    const replyId = "9".repeat(32);
    const path = "folder/说明 %20.csv";
    const workingFile = {ok:true,path,kind:"csv",content:"current bytes"};
    const verified = {...workingFile, content:"historical bytes", historical:true};
    const fetch = vi.fn()
      .mockResolvedValueOnce({ok:true,json:async()=>workingFile})
      .mockResolvedValueOnce({ok:true,json:async()=>verified})
      .mockResolvedValueOnce({ok:true,headers:new Headers()})
      .mockResolvedValueOnce({ok:true,headers:new Headers({"X-Kdna-Work-Artifact-History":"verified"})});
    vi.stubGlobal("fetch",fetch);
    expect(await real.readArtifact(p.sessionId,path,true,replyId)).toMatchObject({ok:false,code:"task_artifact_version_unknown"});
    expect(await real.readArtifact(p.sessionId,path,true,replyId)).toEqual(verified);
    await expect(real.prepareArtifactDownload(p.sessionId,path,true,replyId)).rejects.toThrow(/reply's file version/);
    const download = await real.prepareArtifactDownload(p.sessionId,path,true,replyId);
    for (const url of [...fetch.mock.calls.map(([request]) => request), download, real.artifactStreamUrl(p.sessionId,path,true,replyId)]) {
      const q = new URL(url).searchParams;
      expect([q.get("path"),q.get("history"),q.get("reply_id")]).toEqual([path,"true",replyId]);
    }
    expect(fetch.mock.calls[3][1].method).toBe("HEAD");
    expect(new URL(download).searchParams.get("download")).toBe("true");
  });

  it("opens an old dispatched task transcript and row as verified history while Files opens the working copy", async () => {
    const sessionId = "__task__t111111111111";
    const recorded = {...info("notice.md", "markdown"), abs_path: "/shared/notice.md",
      size: 326, history_status: "recorded" as const};
    vi.mocked(api.getArtifacts).mockResolvedValue([recorded]);
    vi.mocked(api.readArtifact).mockImplementation(async (_sid, path, history) => path === ""
      ? {ok:true,path,kind:"folder",entries:[{name:"notice.md",dir:false,size:233}]}
      : history ? {ok:true,path,kind:"markdown",content:"The original task notice",historical:true}
      : {ok:true,path,kind:"markdown",content:"The manually edited workspace file"});
    render(<RightRail {...p} sessionId={sessionId}/>);

    await screen.findByText("notice.md");
    expect(api.getArtifacts).toHaveBeenCalledWith(sessionId, true);
    act(() => window.dispatchEvent(new CustomEvent(OPEN_ARTIFACT_EVENT, {detail:{path:recorded.abs_path,sessionId}})));
    await screen.findByText("The original task notice");
    expect(api.readArtifact).toHaveBeenLastCalledWith(sessionId, "notice.md", true);
    fireEvent.click(screen.getByTestId("preview-file-actions"));
    expect(screen.queryByRole("menuitem", {name:"Open original"})).toBeNull();
    fireEvent.click(screen.getByRole("button", {name:/Back to/}));
    fireEvent.click(screen.getByTestId("artifact-menu-notice.md"));
    fireEvent.click(screen.getByTestId("artifact-open-notice.md"));
    await screen.findByText("The original task notice");
    expect(api.revealArtifact).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId("preview-file-actions"));
    fireEvent.click(screen.getByRole("menuitem", {name:"Show current file in Files"}));
    fireEvent.click(await screen.findByTestId("tree-row"));
    await screen.findByText("The manually edited workspace file");
    expect(api.readArtifact).toHaveBeenLastCalledWith(sessionId, "notice.md");
  });

  it("keeps an unverifiable historical link out of current file reads and actions", async () => {
    const sessionId = "__task__t222222222222";
    vi.mocked(api.getArtifacts).mockResolvedValue([]);
    vi.mocked(api.readArtifact).mockResolvedValue({
      ok:false,path:"notice.md",kind:"markdown",code:"task_artifact_version_unknown",
    });
    render(<RightRail {...p} sessionId={sessionId}/>);
    act(() => window.dispatchEvent(new CustomEvent(OPEN_ARTIFACT_EVENT, {detail:{path:"notice.md",sessionId}})));
    await screen.findByText("This task's file version could not be verified. Open Files to see the current file.");
    expect(vi.mocked(api.readArtifact).mock.calls).toEqual([[sessionId,"notice.md",true]]);
    fireEvent.click(screen.getByTestId("preview-file-actions"));
    expect(screen.queryByRole("menuitem", {name:"Open original"})).toBeNull();
    expect(screen.queryByRole("menuitem", {name:"Download task version"})).toBeNull();
  });

  it("requires explicit version evidence from the sidecar for history preview and download", async () => {
    const real = await vi.importActual<typeof import("../api")>("../api");
    const sid = "__task__t333333333333";
    const liveResponse = {ok:true,path:"notice.md",kind:"markdown",content:"mutable bytes"};
    const fetch = vi.fn()
      .mockResolvedValueOnce({ok:true,json:async()=>liveResponse})
      .mockResolvedValueOnce({ok:true,headers:new Headers()})
      .mockResolvedValueOnce({ok:true,headers:new Headers({"X-Kdna-Work-Artifact-History":"verified"})});
    vi.stubGlobal("fetch",fetch);
    const preview = await real.readArtifact(sid,"notice.md",true);
    expect(preview).toEqual({ok:false,path:"notice.md",kind:"",code:"task_artifact_version_unknown"});
    await expect(real.prepareArtifactDownload(sid,"notice.md",true)).rejects.toThrow(/could not be verified/);
    const download = await real.prepareArtifactDownload(sid,"notice.md",true);
    expect(new URL(download).searchParams.get("history")).toBe("true");
    expect(fetch.mock.calls[1][1].method).toBe("HEAD");
  });

  it("previews spreadsheet formats, uncached formulas, and blanks within the sheet range", async () => {
    await i18n.changeLanguage("zh");
    const workbook = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(workbook, {
      "!ref": "C4:F510",
      C4: { t: "s", v: "Pending" },
      D4: { t: "s", v: "Percent" },
      E4: { t: "s", v: "Blank" },
      F4: { t: "s", v: "Zero" },
      C5: { t: "n", f: "1+1" },
      D5: { t: "n", v: 0.98, z: "0.0%" },
      F5: { t: "n", v: 0, f: "1-1" },
      D6: { t: "n", v: 1.01, z: "0.0%" },
      C504: { t: "s", v: "Last shown" },
      C505: { t: "s", v: "First hidden" },
      C510: { t: "s", v: "Final" },
    }, "Model");
    const archive = XLSX.CFB.read(XLSX.write(workbook, { bookType: "xlsx", type: "base64" }), { type: "base64" });
    const sheet = XLSX.CFB.find(archive, "/xl/worksheets/sheet1.xml");
    // Match a formula written without a cache or a cell type by Excel-compatible writers.
    sheet.content = Buffer.from(Buffer.from(sheet.content).toString("utf8").replace('r="C5" t="e"', 'r="C5"'));
    sheet.size = sheet.content.length;
    const base64 = XLSX.CFB.write(archive, { fileType: "zip", type: "base64" });
    expect(XLSX.read(base64, { type: "base64", sheetStubs: true }).Sheets.Model.C5).toMatchObject({ t: "z", v: 0, f: "1+1" });
    const path = "report.xlsx";
    vi.mocked(api.getArtifacts).mockResolvedValue([info(path, "sheet")]);
    vi.mocked(api.readArtifact).mockResolvedValue({
      ok: true, path, kind: "sheet",
      data_url: `data:application/vnd.openxmlformats-officedocument.spreadsheetml.sheet;base64,${base64}`,
    });

    render(<RightRail {...p} />);
    await open(path);
    const table = await screen.findByRole<HTMLTableElement>("table");
    expect(Array.from(table.rows[0].cells, (cell) => cell.textContent)).toEqual(["Pending", "Percent", "Blank", "Zero"]);
    expect(Array.from(table.rows[1].cells, (cell) => cell.textContent)).toEqual(["公式待重算", "98.0%", "", "0"]);
    expect(table.rows[2].cells[1].textContent).toBe("101.0%");
    expect(table.rows).toHaveLength(501);
    expect(screen.getByText("Last shown")).toBeTruthy();
    expect(screen.queryByText("First hidden")).toBeNull();
    expect(screen.getByText("显示前 500 行，共 506 行。")).toBeTruthy();

    await act(async () => { await i18n.changeLanguage("en"); });
    expect(screen.getByText("Formula pending recalculation")).toBeTruthy();
  });

  it("reloads a transcript link to the already open file", async () => {
    render(<RightRail {...p} />); await open(); await screen.findByText("report body");
    vi.mocked(api.readArtifact).mockResolvedValueOnce({ ok: true, path: "report.txt", kind: "text", content: "updated body" });
    act(() => window.dispatchEvent(new CustomEvent(OPEN_ARTIFACT_EVENT, { detail: { path: "report.txt", sessionId: "A" } })));
    await screen.findByText("updated body");
  });
  it("keeps a late transcript lookup from overriding a newer explicit choice", async () => {
    const late = deferred<api.ArtifactInfo[]>();
    render(<RightRail {...p} />); await screen.findByText("report.txt");
    vi.mocked(api.getArtifacts).mockReturnValueOnce(late.promise);
    act(() => window.dispatchEvent(new CustomEvent(OPEN_ARTIFACT_EVENT, { detail: { path: "late.txt" } })));
    await open(); await screen.findByText("report body");
    await act(async () => late.resolve([info("late.txt")]));
    expect(api.readArtifact).toHaveBeenCalledTimes(1);
    expect(screen.getByText("report body")).toBeTruthy();
  });
  it("keeps the newest concurrent refresh and exposes list retry", async () => {
    const late = deferred<api.ArtifactInfo[]>();
    vi.mocked(api.getArtifacts).mockRejectedValueOnce(new Error("list offline"));
    const view = render(<RightRail {...p} />);
    await screen.findByText(/list offline/);
    vi.mocked(api.getArtifacts).mockReturnValueOnce(late.promise).mockResolvedValueOnce([info("fresh.txt")]);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    view.rerender(<RightRail {...p} refreshKey={1} />);
    await screen.findByText("fresh.txt");
    await act(async () => late.resolve([info("stale.txt")]));
    expect(screen.queryByText("stale.txt")).toBeNull();
  });
  it("hands off the original after preflight without claiming it was saved", async () => {
    vi.mocked(api.prepareArtifactDownload).mockResolvedValue("http://localhost/original?download=true");
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    render(<RightRail {...p} />); await open(); await screen.findByText("report body");
    fireEvent.click(screen.getByTestId("preview-file-actions"));
    fireEvent.click(screen.getByRole("menuitem", { name: "Download original" }));
    await waitFor(() => expect(click).toHaveBeenCalledOnce());
    expect(api.prepareArtifactDownload).toHaveBeenCalledWith("A", "report.txt");
    expect(screen.getByText("Download handed to the browser. Check its downloads for progress.")).toBeTruthy();
  });
  it("preflights downloads using HEAD header authentication and rejects HTTP errors", async () => {
    const real = await vi.importActual<typeof import("../api")>("../api");
    vi.stubGlobal("__COWORKER_API_TOKEN__", "test-token");
    const fetch = vi.fn().mockResolvedValue({ ok: true, status: 200 });
    vi.stubGlobal("fetch", fetch);
    const url = await real.prepareArtifactDownload("A", "report.txt");
    const [request, init] = fetch.mock.calls[0];
    expect(request).not.toContain("token=");
    expect(init.method).toBe("HEAD");
    expect(new Headers(init.headers).get("X-Kdna-Work-Token")).toBe("test-token");
    expect(new URL(url).searchParams.get("token")).toBe("test-token");
    expect(new URL(url).searchParams.get("download")).toBe("true");
    fetch.mockResolvedValueOnce({ ok: false, status: 403 });
    await expect(real.prepareArtifactDownload("A", "report.txt")).rejects.toThrow("403");
  });
  it("keeps a late list from the old session out of the new session", async () => {
    const late = deferred<api.ArtifactInfo[]>();
    vi.mocked(api.getArtifacts).mockReturnValueOnce(late.promise).mockResolvedValueOnce([info("new.txt")]);
    const view = render(<RightRail {...p} />);
    view.rerender(<RightRail {...p} sessionId="B" />);
    await screen.findByText("new.txt");
    await act(async () => late.resolve([info("old.txt")]));
    expect(screen.queryByText("old.txt")).toBeNull();
    expect(screen.getByText("new.txt")).toBeTruthy();
  });
  it("isolates out-of-order file reads and session changes", async () => {
    const late = deferred<api.ArtifactContent>();
    vi.mocked(api.getArtifacts).mockResolvedValue([info("report.txt"), info("other.txt")]);
    vi.mocked(api.readArtifact).mockReturnValueOnce(late.promise).mockResolvedValue({ ok: true, path: "other.txt", kind: "text", content: "NEW" });
    const view = render(<RightRail {...p} />); await open();
    fireEvent.click(screen.getByRole("button", { name: /Back to/ })); await open("other.txt");
    await screen.findByText("NEW");
    await act(async () => late.resolve({ ok: true, path: "report.txt", kind: "text", content: "OLD" }));
    expect(screen.queryByText("OLD")).toBeNull();
    view.rerender(<RightRail {...p} sessionId="B" />);
    expect(screen.queryByText("NEW")).toBeNull();
  });
  it("shows a read error with retry and reports truncated text", async () => {
    vi.mocked(api.readArtifact).mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce({ ok: true, path: "report.txt", kind: "text", content: "partial", truncated: true });
    render(<RightRail {...p} />); await open();
    await screen.findByText(/offline/);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByText("partial");
    expect(screen.getByText(/Preview is truncated/)).toBeTruthy();
  });
  it("makes every task file reachable without the old workspace disclaimer", async () => {
    vi.mocked(api.getArtifacts).mockResolvedValue(Array.from({ length: 20 }, (_, i) => info(`file-${i}.txt`)));
    render(<RightRail {...p} />); await screen.findByText("file-0.txt");
    expect(screen.queryByText(/Files from this conversation/)).toBeNull();
    expect(screen.queryByText("This task")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Next files" }));
    expect(screen.getByText("file-19.txt")).toBeTruthy();
  });
  it("refreshes text and reports native-open failure without claiming completion", async () => {
    vi.mocked(api.revealArtifact).mockResolvedValueOnce({ ok: false, error: "open denied" });
    render(<RightRail {...p} />); await open(); await screen.findByText("report body");
    fireEvent.click(screen.getByTestId("preview-file-actions"));
    fireEvent.click(screen.getByRole("menuitem", { name: "Refresh preview" }));
    await waitFor(() => expect(api.readArtifact).toHaveBeenCalledTimes(2));
    fireEvent.click(screen.getByTestId("preview-file-actions"));
    fireEvent.click(screen.getByRole("menuitem", { name: "Open original" }));
    await screen.findByText(/open denied/);
  });
  it.each(["video", "audio"])("streams %s without embedding a binary in JSON", async (kind) => {
    vi.mocked(api.readArtifact).mockResolvedValue({ ok: true, path: "report.txt", kind });
    render(<RightRail {...p} />); await open();
    await waitFor(() => expect(document.querySelector(kind)?.getAttribute("src")).toContain("/sessions/A/artifacts/stream?"));
  });
  it("keeps the HTML preview isolated and confirms only an explicit open of the original", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
    vi.mocked(api.readArtifact).mockResolvedValue({ ok: true, path: "report.txt", kind: "html", content: '<meta http-equiv="refresh" content="0;url=https://bad.test"><script>parent.fetch("/secret")</script><iframe src="https://bad.test"></iframe><h1>hello</h1>' });
    render(<RightRail {...p} />); await open();
    const frame = await screen.findByTitle("File preview");
    expect(frame.getAttribute("sandbox")).toBe("");
    expect(frame.getAttribute("referrerpolicy")).toBe("no-referrer");
    const html = frame.getAttribute("srcdoc")!;
    expect(html).toContain("<h1>hello</h1>");
    expect(html).toContain("connect-src 'none'");
    expect(html).not.toContain("parent.fetch");
    expect(html).not.toContain("https://bad.test");
    expect(frame.parentElement?.firstElementChild).toBe(frame);
    expect(confirm).not.toHaveBeenCalled();
    expect(api.revealArtifact).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId("preview-file-actions"));
    fireEvent.click(screen.getByRole("menuitem", { name: "Open original" }));
    expect(confirm).toHaveBeenCalledWith(expect.stringMatching(/scripts.*external resources/));
    expect(api.revealArtifact).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId("preview-file-actions"));
    fireEvent.click(screen.getByRole("menuitem", { name: "Open original" }));
    expect(confirm).toHaveBeenCalledTimes(2);
    expect(api.revealArtifact).toHaveBeenCalledWith(p.sessionId, "report.txt", "open");
    await screen.findByText("Open requested. Check the application.");
  });
  it("opens a reply HTML straight into its checked preview with file actions in the tab bar", async () => {
    const path = "drafts/itinerary.html";
    const replyId = "7".repeat(32);
    vi.mocked(api.readArtifact).mockResolvedValue({
      ok: true, path, kind: "html", content: "<h1>Delivered itinerary</h1>", historical: true,
    });
    vi.mocked(api.prepareArtifactDownload).mockResolvedValueOnce("blob:checked-itinerary");
    const download = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    render(<RightRail {...p} />);
    act(() => window.dispatchEvent(new CustomEvent(OPEN_ARTIFACT_EVENT, { detail: {
      path, sessionId: p.sessionId, replyId,
    } })));

    const frame = await screen.findByTitle("File preview");
    expect(api.readArtifact).toHaveBeenLastCalledWith(p.sessionId, path, true, replyId);
    expect(frame.getAttribute("sandbox")).toBe("");
    expect(frame.getAttribute("srcdoc")).toContain("<h1>Delivered itinerary</h1>");
    expect(frame.closest(".artifact-viewer")?.querySelector(".artifact-toolbar")).toBeNull();
    expect(screen.queryByText("Reply version · read-only")).toBeNull();
    expect(screen.queryByText(/Safe static preview/)).toBeNull();
    expect(screen.getByTestId("rail-tab-file").textContent).toContain("itinerary.html");

    const actions = screen.getByTestId("preview-file-actions");
    expect(actions.closest("nav")).toBe(screen.getByTestId("rail-tabbar"));
    fireEvent.click(actions);
    expect(screen.getByText(path)).toBeTruthy();
    expect(screen.queryByRole("menuitem", { name: "Open original" })).toBeNull();
    fireEvent.click(screen.getByRole("menuitem", { name: "Download reply version" }));
    await waitFor(() => expect(download).toHaveBeenCalledOnce());
    expect(api.prepareArtifactDownload).toHaveBeenCalledWith(p.sessionId, path, true, replyId);
    fireEvent.click(screen.getByRole("button", { name: "Close itinerary.html" }));
    expect(screen.queryByTitle("File preview")).toBeNull();
  });
  it("honestly falls back for Office and keeps original operations", async () => {
    vi.mocked(api.readArtifact).mockResolvedValue({ ok: true, path: "report.txt", kind: "office" });
    render(<RightRail {...p} />); await open();
    await screen.findByText(/Local Office conversion is unavailable/);
    expect(screen.queryByRole("button", { name: "Generate local preview" })).toBeNull();
    fireEvent.click(screen.getByTestId("preview-file-actions"));
    fireEvent.click(screen.getByRole("menuitem", { name: "Open original" }));
    expect(api.revealArtifact).toHaveBeenCalledWith("A", "report.txt", "open");
  });
  it("does not launch a download when its old-session preflight resolves late", async () => {
    const late = deferred<string>();
    vi.mocked(api.prepareArtifactDownload).mockReturnValue(late.promise);
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const view = render(<RightRail {...p} />); await open(); await screen.findByText("report body");
    fireEvent.click(screen.getByTestId("preview-file-actions"));
    fireEvent.click(screen.getByRole("menuitem", { name: "Download original" }));
    view.rerender(<RightRail {...p} sessionId="B" />);
    await act(async () => late.resolve("http://localhost/file"));
    expect(click).not.toHaveBeenCalled();
  });
});


it("opens the first transcript intent after the hidden rail becomes visible, without a second click", async () => {
  vi.mocked(api.getArtifacts).mockResolvedValue([info('office-output/会议纪要.docx','office')]);
  vi.mocked(api.readArtifact).mockResolvedValue({ok:true,path:'office-output/会议纪要.docx',kind:'office'});
  const view=render(<RightRail {...p} active={false} />);
  act(()=>window.dispatchEvent(new CustomEvent(OPEN_ARTIFACT_EVENT,{detail:{path:'office-output/会议纪要.docx',sessionId:'A'}})));
  expect(api.readArtifact).not.toHaveBeenCalled();
  view.rerender(<RightRail {...p} active />);
  await waitFor(()=>expect(api.readArtifact).toHaveBeenCalledWith('A','office-output/会议纪要.docx'));
  expect(api.readArtifact).toHaveBeenCalledTimes(1);
  await screen.findByText(/Local Office conversion is unavailable/);
});

it("does not carry a queued transcript intent into another conversation", async () => {
  const view=render(<RightRail {...p} active={false} />);
  act(()=>window.dispatchEvent(new CustomEvent(OPEN_ARTIFACT_EVENT,{detail:{path:'private.txt',sessionId:'A'}})));
  view.rerender(<RightRail {...p} active sessionId='B' />);
  await screen.findByText('report.txt');
  expect(api.readArtifact).not.toHaveBeenCalled();
});

it("labels Word and PowerPoint file details by their actual type", async () => {
  vi.mocked(api.getArtifacts).mockResolvedValue([info('notes.docx','office'),info('slides.pptx','office')]);
  render(<RightRail {...p} />);
  fireEvent.click(await screen.findByTestId('artifact-menu-notes.docx'));
  const word = screen.getByTestId('artifact-ppt-notes.docx');
  expect(word.textContent).toContain('Word'); expect(word.textContent).not.toContain('PPT');
  fireEvent.keyDown(screen.getByTestId('artifact-menu-panel-notes.docx'), {key:'Escape'});
  fireEvent.click(screen.getByTestId('artifact-menu-slides.pptx'));
  expect(screen.getByTestId('artifact-ppt-slides.pptx').textContent).toContain('PowerPoint');
});

it("WF-27: hands the file to the system when this conversation does not host the rail", async () => {
  // Live WF-08 journey: in an assistant conversation the rail is inactive, yet the transcript chip
  // still dispatches the open event. The old code returned early on `!active`, so 打开 › produced
  // nothing at all — no viewer, no system app, no request.
  vi.mocked(api.getArtifacts).mockResolvedValue([]);
  render(<RightRail {...p} active={false} hostsArtifacts={false} sessionId="A" />);
  act(() => {
    window.dispatchEvent(new CustomEvent(OPEN_ARTIFACT_EVENT, { detail: { path: "待办清单.txt", sessionId: "A" } }));
  });
  await waitFor(() => expect(api.revealArtifact).toHaveBeenCalledWith("A", "待办清单.txt", "open"));
});

// 窗 35 (2026-09-26): the hand-off above is invisible inside Work — the OS app it launches may
// open behind the window — and this route answers 200 with `{ok:false}` on failure, so the old
// fire-and-forget made a failed open look exactly like a successful one: the after-click
// screenshot was byte-identical to the before-click one. Both outcomes are now reported.
it("窗35: reports a hand-off that succeeded, with the path to copy", async () => {
  vi.mocked(api.getArtifacts).mockResolvedValue([]);
  const seen: Array<{ tone: string; text: string; path: string }> = [];
  render(<RightRail {...p} active={false} hostsArtifacts={false} sessionId="A" onArtifactOutcome={(o) => seen.push(o)} />);
  act(() => {
    window.dispatchEvent(new CustomEvent(OPEN_ARTIFACT_EVENT, { detail: { path: "便签A.txt", sessionId: "A" } }));
  });
  await waitFor(() => expect(seen).toHaveLength(1));
  expect(seen[0].tone).toBe("info");
  expect(seen[0].path).toBe("便签A.txt");
  expect(seen[0].text).toContain("便签A.txt");
});

it("窗35: reports a hand-off that FAILED instead of swallowing the 200-with-ok:false answer", async () => {
  vi.mocked(api.getArtifacts).mockResolvedValue([]);
  vi.mocked(api.revealArtifact).mockResolvedValueOnce({ ok: false, error: "path escapes workspace" });
  const seen: Array<{ tone: string; text: string; path: string }> = [];
  render(<RightRail {...p} active={false} hostsArtifacts={false} sessionId="A" onArtifactOutcome={(o) => seen.push(o)} />);
  act(() => {
    window.dispatchEvent(new CustomEvent(OPEN_ARTIFACT_EVENT, { detail: { path: "便签A.txt", sessionId: "A" } }));
  });
  await waitFor(() => expect(seen).toHaveLength(1));
  expect(seen[0].tone).toBe("warn");
  expect(seen[0].text).toContain("path escapes workspace");
  expect(seen[0].path).toBe("便签A.txt");
});

it("窗35: reports a hand-off the transport refused (thrown error) too", async () => {
  vi.mocked(api.getArtifacts).mockResolvedValue([]);
  vi.mocked(api.revealArtifact).mockRejectedValueOnce(new Error("fetch failed"));
  const seen: Array<{ tone: string; text: string; path: string }> = [];
  render(<RightRail {...p} active={false} hostsArtifacts={false} sessionId="A" onArtifactOutcome={(o) => seen.push(o)} />);
  act(() => {
    window.dispatchEvent(new CustomEvent(OPEN_ARTIFACT_EVENT, { detail: { path: "便签A.txt", sessionId: "A" } }));
  });
  await waitFor(() => expect(seen).toHaveLength(1));
  expect(seen[0].tone).toBe("warn");
  expect(seen[0].text).toContain("fetch failed");
});


describe("visible employee ownership of the shared file surface", () => {
  it("invalidates A's cached viewer and late reads when B has no session", async () => {
    const late = deferred<api.ArtifactContent>();
    vi.mocked(api.readArtifact).mockReturnValue(late.promise);
    const view = render(<RightRail {...p} contextKey="member-A" />);
    await open();
    view.rerender(<RightRail {...p} contextKey="member-B" sessionAvailable={false} projectFace={<div>B project</div>} />);
    await act(async () => late.resolve({ok:true,path:"report.txt",kind:"text",content:"A private work"}));
    expect(screen.queryByText("A private work")).toBeNull();
    expect(screen.queryByTestId("artifact-row")).toBeNull();
    const calls = vi.mocked(api.readArtifact).mock.calls.length;
    act(() => window.dispatchEvent(new CustomEvent(OPEN_ARTIFACT_EVENT, {detail:{path:"report.txt",sessionId:"A"}})));
    expect(api.readArtifact).toHaveBeenCalledTimes(calls);
    expect(api.revealArtifact).not.toHaveBeenCalled();
    expect(api.getArtifacts).toHaveBeenCalledTimes(1);
  });
  it("opens registered employee reports for a lead without using the old global session", async () => {
    const record = {...info("report.md", "markdown"), registered:true, report:true, sourceSessionId:"P#editor#task#attempt", provenance:"Task · Editor"};
    render(<RightRail {...p} contextKey="lead" sessionAvailable={false} projectArtifacts={[record]} />);
    await open("report.md");
    await waitFor(() => expect(api.readArtifact).toHaveBeenCalledWith(record.sourceSessionId, record.path));
    expect(screen.getByRole("button", {name:i18n.t("rail.backToRegisteredFiles")})).toBeTruthy();
    expect(document.querySelector(".artifact-location")?.textContent).toContain(i18n.t("rail.executionReport"));
    expect(document.querySelector(".artifact-location")?.textContent).not.toContain(i18n.t("rail.workspaceFiles"));
    expect(api.getArtifacts).not.toHaveBeenCalled();
  });
  it("keeps unknown-source records visible without preview or system-open fallback", async () => {
    render(<RightRail {...p} projectArtifacts={[{...info("orphan.md"),registered:true}]} />);
    const row = await screen.findByTestId("artifact-row");
    expect((row as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(row);
    fireEvent.click(screen.getByTestId("artifact-menu-orphan.md"));
    expect((screen.getByTestId("artifact-open-orphan.md") as HTMLButtonElement).disabled).toBe(true);
    expect(api.readArtifact).not.toHaveBeenCalled(); expect(api.revealArtifact).not.toHaveBeenCalled();
  });
  it("presents a single preview action and keeps all native actions discoverable in the row menu", async () => {
    render(<RightRail {...p} onPrefill={vi.fn()} />);
    await screen.findByTestId("artifact-row");
    expect(screen.queryByTestId("artifact-open-report.txt")).toBeNull();
    fireEvent.click(screen.getByTestId("artifact-menu-report.txt"));
    expect(screen.getByTestId("artifact-open-report.txt")).toBeTruthy();
    expect(screen.getByTestId("artifact-reveal-report.txt")).toBeTruthy();
    expect(screen.getByTestId("artifact-continue-report.txt")).toBeTruthy();
    expect(screen.getByTestId("artifact-in-files-report.txt")).toBeTruthy();
  });
});
