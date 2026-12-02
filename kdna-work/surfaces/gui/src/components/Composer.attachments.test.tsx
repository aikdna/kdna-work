import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Composer } from "./Composer";
import i18n, { initI18n } from "../i18n";
import * as attachmentReader from "../attach";
import * as api from "../api";
import { StrictMode } from "react";

initI18n();
const props = (extra: Partial<Omit<Parameters<typeof Composer>[0], "onSend">> = {}) => ({
  mode: "interactive", model: "gpt-5.6-sol", running: false, connected: true,
  sessionId: "s1", resetKey: "s1", onSend: vi.fn(), onInterrupt: vi.fn(),
  onModeChange: vi.fn(), onModelChange: vi.fn(), ...extra,
});
const choose = (files: File[]) => fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files } });
const file = (name: string, text = name) => new File([text], name, { type: "text/plain" });
const send = () => screen.getByRole("button", { name: "Send" }) as HTMLButtonElement;
const chips = () => document.querySelectorAll(".attach-chip");
const enter = () => fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" });
const deferred = <T,>() => {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
};
beforeEach(async () => {
  await i18n.changeLanguage("en");
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => ({}) })));
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers(); });

describe("Composer attachment intake", () => {
  it("offers plain-text attachments through Other files and sends the selected text", async () => {
    const p = props();
    render(<Composer {...p} />);
    const input = document.querySelector<HTMLInputElement>('input[type="file"]')!;
    let offered: string[] = [];
    const openPicker = vi.spyOn(input, "click").mockImplementation(() => {
      offered = input.accept.split(",");
    });
    fireEvent.click(screen.getByRole("button", { name: i18n.t("composer.attach") }));
    fireEvent.click(screen.getByRole("button", { name: i18n.t("composer.attachOther") }));
    expect(openPicker).toHaveBeenCalledOnce();
    expect(offered).toEqual(expect.arrayContaining(["text/*", "text/plain", ".txt", ".md", ".csv"]));

    const note = "Doors open at 17:40.";
    choose([new File([note], "venue.txt")]);
    expect(await screen.findByText("venue.txt")).toBeTruthy();
    fireEvent.click(send());
    expect(p.onSend).toHaveBeenCalledWith(
      "",
      [expect.objectContaining({ kind: "text", name: "venue.txt", text: note })],
      undefined,
    );
  });

  it("keeps individual local failures, while unrelated valid files remain sendable", async () => {
    const p = props();
    render(<Composer {...p} />);
    choose([new File(["x"], "one.zip"), new File(["x"], "two.exe"), file("ok.txt")]);
    await waitFor(() => expect(chips()).toHaveLength(1));
    expect(screen.getByText(/one.zip — Unsupported/)).toBeTruthy();
    expect(screen.getByText(/two.exe — Unsupported/)).toBeTruthy();
    expect(screen.getByTestId("attach-notice").getAttribute("aria-live")).toBe("polite");
    vi.useFakeTimers();
    act(() => vi.advanceTimersByTime(9000));
    expect(screen.getByText(/one.zip — Unsupported/)).toBeTruthy();
    vi.useRealTimers();
    fireEvent.click(send());
    expect(p.onSend.mock.calls[0][1]).toHaveLength(1);
  });

  it("blocks both click and Enter while reading", async () => {
    const pending = deferred<attachmentReader.AttachmentReadResult>();
    vi.spyOn(attachmentReader, "readFileResult").mockReturnValue(pending.promise);
    const p = props(); render(<Composer {...p} />);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "draft" } });
    choose([file("slow.txt")]);
    expect(send().disabled).toBe(true);
    enter(); fireEvent.click(send());
    expect(p.onSend).not.toHaveBeenCalled();
    await act(async () => pending.resolve({ ok: true, attachment: { kind: "text", name: "slow.txt", text: "ok" } }));
    expect(send().disabled).toBe(false);
    enter(); expect(p.onSend.mock.calls[0][1]).toHaveLength(1);
  });

  it.each(["resetKey", "sessionId"] as const)("ignores late reads across %s and a new-draft submission", async (key) => {
    const pending = deferred<attachmentReader.AttachmentReadResult>();
    vi.spyOn(attachmentReader, "readFileResult").mockReturnValue(pending.promise);
    const p = props(); const view = render(<Composer {...p} />);
    choose([file("old.txt")]);
    view.rerender(<Composer {...p} {...{ [key]: "s2" }} />);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "new task" } });
    enter(); expect(p.onSend).toHaveBeenCalledWith("new task", [], undefined);
    await act(async () => pending.resolve({ ok: true, attachment: { kind: "text", name: "old.txt", text: "old" } }));
    expect(chips()).toHaveLength(0);
    expect(send().disabled).toBe(false);
  });

  it("does not commit a read after unmount", async () => {
    const pending = deferred<attachmentReader.AttachmentReadResult>();
    vi.spyOn(attachmentReader, "readFileResult").mockReturnValue(pending.promise);
    const old = render(<Composer {...props()} />); choose([file("old.txt")]); old.unmount();
    render(<Composer {...props()} />);
    await act(async () => pending.resolve({ ok: true, attachment: { kind: "text", name: "old.txt", text: "old" } }));
    expect(chips()).toHaveLength(0);
  });

  it("merges concurrent selections atomically and lists every over-limit file for retry", async () => {
    render(<Composer {...props()} />);
    choose(Array.from({ length: 5 }, (_, i) => file(`a${i}.txt`)));
    choose(Array.from({ length: 5 }, (_, i) => file(`b${i}.txt`)));
    await waitFor(() => expect(chips()).toHaveLength(8));
    await waitFor(() => expect(screen.getAllByText(/— Only 8 attachments/)).toHaveLength(2));
    const retry = screen.getAllByRole("button", { name: /^Retry / })[0];
    const name = retry.getAttribute("aria-label")!.slice(6);
    fireEvent.click(screen.getAllByRole("button", { name: /^Remove attachment / })[0]);
    fireEvent.click(retry);
    await waitFor(() => expect(chips()).toHaveLength(8));
    expect(Array.from(chips()).some((chip) => chip.textContent?.includes(name))).toBe(true);
  });

  it("deduplicates identical content within/across batches, not same-name same-size different content", async () => {
    const p = props(); render(<Composer {...p} />);
    choose([file("same.txt", "one"), file("same.txt", "one"), file("same.txt", "two")]);
    await waitFor(() => expect(chips()).toHaveLength(2));
    choose([file("same.txt", "one")]);
    await waitFor(() => expect(send().disabled).toBe(false));
    enter(); expect(p.onSend.mock.calls[0][1].map((a: { text: string }) => a.text)).toEqual(["one", "two"]);
  });

  it("reports overflow from prefills, without silently slicing", async () => {
    render(<Composer {...props({ prefill: { text: "", nonce: 1, attachments: Array.from({ length: 10 }, (_, i) => ({ kind: "text", name: `p${i}.txt`, text: String(i) })) } })} />);
    expect(chips()).toHaveLength(8);
    expect(screen.getAllByText(/— Only 8 attachments/)).toHaveLength(2);
  });

  it("distinguishes a rejected PDF from an unavailable PDF check", async () => {
    vi.spyOn(api, "getSettings").mockResolvedValue({ pdf_max_pages: 20, pdf_max_mb: 10 } as Awaited<ReturnType<typeof api.getSettings>>);
    vi.spyOn(api, "inspectPdf").mockResolvedValueOnce({ ok: false, error: "bad PDF" }).mockRejectedValueOnce(new Error("offline"));
    render(<Composer {...props()} />);
    choose([new File(["bad"], "bad.pdf", { type: "application/pdf" }), new File(["unknown"], "unknown.pdf", { type: "application/pdf" })]);
    await waitFor(() => expect(chips()).toHaveLength(1));
    expect(screen.getByText(/bad.pdf — PDF check failed/)).toBeTruthy();
    expect(screen.getByText(/unknown.pdf — PDF check unavailable/)).toBeTruthy();
  });

  it("localizes persistent feedback and accessible actions in Chinese", async () => {
    await i18n.changeLanguage("zh"); render(<Composer {...props()} />);
    choose([new File(["x"], "file.zip")]);
    expect(await screen.findByText(/file.zip — 不支持/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "关闭 file.zip 的检查结果" }));
    expect(screen.queryByTestId("attach-notice")).toBeNull();
  });

  it("retains a prefill across StrictMode effect replay", () => {
    render(<StrictMode><Composer {...props({ prefill: { text: "task", nonce: 1, attachments: [{ kind: "text", name: "a.txt", text: "a" }] } })} /></StrictMode>);
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("task");
    expect(chips()).toHaveLength(1);
  });

  it("a failed retry removes the previously unchecked PDF", async () => {
    vi.spyOn(api, "inspectPdf").mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce({ ok: false, error: "invalid" });
    render(<Composer {...props()} />);
    choose([new File(["pdf"], "retry.pdf", { type: "application/pdf" })]);
    await waitFor(() => expect(chips()).toHaveLength(1));
    fireEvent.click(screen.getByRole("button", { name: "Retry retry.pdf" }));
    expect(await screen.findByText(/retry.pdf — PDF check failed/)).toBeTruthy();
    expect(chips()).toHaveLength(0);
  });

  it("preserves PDF size and page thresholds, and distinguishes text-size feedback", async () => {
    vi.spyOn(api, "getSettings").mockResolvedValue({ pdf_max_pages: 2, pdf_max_mb: 1 } as Awaited<ReturnType<typeof api.getSettings>>);
    vi.spyOn(api, "inspectPdf").mockResolvedValue({ ok: true, pages: 3 });
    const bigPdf = new File(["pdf"], "big.pdf", { type: "application/pdf" });
    Object.defineProperty(bigPdf, "size", { value: 2 * 1024 * 1024 });
    const bigText = file("big.txt");
    Object.defineProperty(bigText, "size", { value: 11 * 1024 * 1024 });
    render(<Composer {...props()} />);
    choose([bigPdf, new File(["pdf"], "pages.pdf", { type: "application/pdf" }), bigText, file("long.txt", "x".repeat(200001))]);
    expect(await screen.findByText(/long.txt — Text exceeds/)).toBeTruthy();
    expect(screen.getByText(/big.pdf — PDF exceeds your 1 MB/)).toBeTruthy();
    expect(screen.getByText(/pages.pdf — PDF has 3 pages, over your 2-page/)).toBeTruthy();
    expect(screen.getByText(/big.txt — File exceeds the 10 MB/)).toBeTruthy();
    expect(chips()).toHaveLength(0);
  });

  it("ignores PDF inspection completion from the previous session", async () => {
    const pending = deferred<Awaited<ReturnType<typeof api.inspectPdf>>>();
    const inspect = vi.spyOn(api, "inspectPdf").mockReturnValue(pending.promise);
    const p = props(); const view = render(<Composer {...p} />);
    choose([new File(["pdf"], "old.pdf", { type: "application/pdf" })]);
    await waitFor(() => expect(inspect).toHaveBeenCalled());
    view.rerender(<Composer {...p} sessionId="new" />);
    await act(async () => pending.resolve({ ok: false, error: "old error" }));
    expect(chips()).toHaveLength(0);
    expect(screen.queryByTestId("attach-notice")).toBeNull();
    expect(send().disabled).toBe(false);
  });

  it("does not read overflow payloads at capacity, and reads only the explicitly retried file", async () => {
    const reader = vi.spyOn(attachmentReader, "readFileResult");
    render(<Composer {...props()} />);
    choose(Array.from({ length: 30 }, (_, i) => file(`large${i}.txt`)));
    await waitFor(() => expect(screen.getAllByText(/— Only 8 attachments/)).toHaveLength(22));
    expect(reader).toHaveBeenCalledTimes(8);
    choose([file("full.txt")]);
    expect(reader).toHaveBeenCalledTimes(8);
    fireEvent.click(screen.getAllByRole("button", { name: /^Remove attachment / })[0]);
    fireEvent.click(screen.getByRole("button", { name: "Retry large8.txt" }));
    await waitFor(() => expect(chips()).toHaveLength(8));
    expect(reader).toHaveBeenCalledTimes(9);
    expect(reader.mock.calls[8][0].name).toBe("large8.txt");
  });
});
