import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { initI18n } from "../i18n";
import { ProjectFeedbackPanel } from "./ProjectFeedbackPanel";
import { getProjectFeedback, importProjectFeedback, prepareProjectFeedback, type PreparedProjectFeedback, type ProjectFeedbackResult } from "../api";
import type { RailProject } from "../projectView";
import { chooseFolder } from "../tauri";

vi.mock("../api", () => ({ getProjectFeedback: vi.fn(), importProjectFeedback: vi.fn(), prepareProjectFeedback: vi.fn() }));
vi.mock("../tauri", () => ({ chooseFolder: vi.fn() }));
initI18n();
const project = { id: "pa", title: "课程甲", workspace: "/course", archived: false } as RailProject;
const entry = { request_id: "r", feedback_id: "f", project_id: "pa", text: "修改标题", target: { kind: "region" }, unit_id: "work:s1" };
const bytes = Buffer.from(JSON.stringify({ schema: "work.feedback/1", items: [entry] }), "utf8");
const file = () => {
  const selected = new File([bytes], "feedback.json", { type: "application/json" });
  Object.defineProperty(selected, "arrayBuffer", { value: async () => Uint8Array.from(bytes).buffer });
  return selected;
};
const deferred = <T,>() => {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => { resolve = r; });
  return { promise, resolve };
};
const select = () => {
  fireEvent.click(screen.getByRole("button", { name: "使用项目目录" }));
  fireEvent.change(screen.getByLabelText("意见文件"), { target: { files: [file()] } });
};
beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(getProjectFeedback).mockImplementation(async (id) => ({ ok: true, project_id: id, pending: [] }));
});
afterEach(cleanup);

it("labels an accepted image as a whole artboard without implying editable layers", async () => {
  vi.mocked(getProjectFeedback).mockResolvedValue({ ok: true, project_id: "pa", pending: [{ ...entry, target: { kind: "artboard" } }] } as ProjectFeedbackResult);
  render(<ProjectFeedbackPanel project={project} onClose={() => {}} />);
  await screen.findByText("整张画板 · work:s1");
  expect(screen.getByRole("dialog", { name: "作品意见 · 课程甲" })).toBeTruthy();
  expect(screen.queryByLabelText("预览清单路径")).toBeNull();
});

it("shows pending, duplicate and HTTP-200 business refusal without claiming execution", async () => {
  render(<ProjectFeedbackPanel project={project} onClose={() => {}} />);
  await screen.findByText("这个项目还没有待处理意见。");
  select();
  vi.mocked(importProjectFeedback).mockResolvedValue({ ok: true, project_id: "pa", status: "accepted" });
  vi.mocked(getProjectFeedback).mockResolvedValue({ ok: true, project_id: "pa", pending: [entry] } as ProjectFeedbackResult);
  fireEvent.click(screen.getByRole("button", { name: "导入" }));
  await screen.findByText("已导入，待处理。");
  await screen.findByText("修改标题");
  expect(vi.mocked(importProjectFeedback).mock.calls[0][1].feedback_data_b64).toBe(bytes.toString("base64"));
  vi.mocked(importProjectFeedback).mockResolvedValue({ ok: true, project_id: "pa", status: "accepted:idempotent" });
  fireEvent.click(screen.getByRole("button", { name: "导入" }));
  await screen.findByText("这些意见已导入，没有重复添加。");
  vi.mocked(importProjectFeedback).mockResolvedValue({ ok: false, project_id: "pa", rejections: [{ code: "page_digest_mismatch", detail: "文件字节已变" }] });
  fireEvent.click(screen.getByRole("button", { name: "导入" }));
  expect((await screen.findByRole("alert")).textContent).toContain("page_digest_mismatch");
  expect(screen.getByText("修改标题")).toBeTruthy();
});

it("only offers paired manifests after incomplete discovery and prevents repeated submissions", async () => {
  render(<ProjectFeedbackPanel project={project} onClose={() => {}} />);
  await screen.findByText("这个项目还没有待处理意见。");
  expect(screen.queryByLabelText("预览清单路径")).toBeNull();
  select();
  const delayed = deferred<ProjectFeedbackResult>();
  vi.mocked(importProjectFeedback).mockReturnValue(delayed.promise);
  fireEvent.click(screen.getByRole("button", { name: "导入" }));
  fireEvent.click(screen.getByRole("button", { name: "导入" }));
  await waitFor(() => expect(importProjectFeedback).toHaveBeenCalledTimes(1));
  await act(async () => delayed.resolve({ ok: false, project_id: "pa", rejections: [{ code: "manifest_discovery_incomplete", detail: "选择清单" }] }));
  fireEvent.change(screen.getByLabelText("预览清单路径"), { target: { value: "preview/preview.manifest.json" } });
  expect((screen.getByRole("button", { name: "导入" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.change(screen.getByLabelText("渲染清单路径"), { target: { value: "deck.manifest.json" } });
  vi.mocked(importProjectFeedback).mockResolvedValue({ ok: true, project_id: "pa", status: "accepted" });
  fireEvent.click(screen.getByRole("button", { name: "导入" }));
  await waitFor(() => expect(importProjectFeedback).toHaveBeenCalledTimes(2));
  expect(vi.mocked(importProjectFeedback).mock.calls[1][1]).toMatchObject({ preview_manifest: "preview/preview.manifest.json", render_manifest: "deck.manifest.json" });
});

it("late reads and import results cannot appear in a different project", async () => {
  const read = deferred<ProjectFeedbackResult>();
  vi.mocked(getProjectFeedback).mockReturnValueOnce(read.promise);
  const view = render(<ProjectFeedbackPanel key="pa" project={project} onClose={() => {}} />);
  select();
  const write = deferred<ProjectFeedbackResult>();
  vi.mocked(importProjectFeedback).mockReturnValue(write.promise);
  fireEvent.click(screen.getByRole("button", { name: "导入" }));
  await waitFor(() => expect(importProjectFeedback).toHaveBeenCalledTimes(1));
  view.rerender(<ProjectFeedbackPanel key="pb" project={{ ...project, id: "pb", title: "课程乙" }} onClose={() => {}} />);
  await act(async () => {
    read.resolve({ ok: true, project_id: "pa", pending: [entry] } as ProjectFeedbackResult);
    write.resolve({ ok: true, project_id: "pa", status: "accepted" });
  });
  await screen.findByText("作品意见 · 课程乙");
  expect(screen.queryByText("修改标题")).toBeNull();
  expect(screen.queryByText("已导入，待处理。")).toBeNull();
});

it("closing during file read sends no import afterwards", async () => {
  const read = deferred<ArrayBuffer>();
  const selected = new File([bytes], "feedback.json");
  Object.defineProperty(selected, "arrayBuffer", { value: () => read.promise });
  const view = render(<ProjectFeedbackPanel project={project} onClose={() => view.unmount()} />);
  await screen.findByText("这个项目还没有待处理意见。");
  fireEvent.click(screen.getByRole("button", { name: "使用项目目录" }));
  fireEvent.change(screen.getByLabelText("意见文件"), { target: { files: [selected] } });
  fireEvent.click(screen.getByRole("button", { name: "导入" }));
  fireEvent.click(screen.getByRole("button", { name: "关闭" }));
  await act(async () => read.resolve(Uint8Array.from(bytes).buffer));
  expect(importProjectFeedback).not.toHaveBeenCalled();
});

it("reports a failed folder picker but leaves cancellation quiet", async () => {
  render(<ProjectFeedbackPanel project={project} onClose={() => {}} />);
  await screen.findByText("这个项目还没有待处理意见。");
  vi.mocked(chooseFolder).mockResolvedValueOnce(null);
  fireEvent.click(screen.getByRole("button", { name: "选择作品文件夹" }));
  await waitFor(() => expect((screen.getByRole("button", { name: "选择作品文件夹" }) as HTMLButtonElement).disabled).toBe(false));
  expect(screen.queryByRole("alert")).toBeNull();
  vi.mocked(chooseFolder).mockRejectedValueOnce(new Error("picker unavailable"));
  fireEvent.click(screen.getByRole("button", { name: "选择作品文件夹" }));
  expect((await screen.findByRole("alert")).textContent).toContain("picker unavailable");
  expect(chooseFolder).toHaveBeenCalledWith(true);
});


it("keeps keyboard focus in the dialog and closes on Escape", async () => {
  const onClose = vi.fn();
  render(<ProjectFeedbackPanel project={project} onClose={onClose} />);
  await screen.findByText("这个项目还没有待处理意见。");
  const dialog = screen.getByRole("dialog", { name: "作品意见 · 课程甲" });
  expect(dialog.getAttribute("aria-modal")).toBe("true");
  const close = screen.getByRole("button", { name: "关闭" });
  const refresh = screen.getByRole("button", { name: "刷新" });
  expect(document.activeElement).toBe(close);
  fireEvent.keyDown(window, { key: "Tab", shiftKey: true });
  expect(document.activeElement).toBe(refresh);
  fireEvent.keyDown(window, { key: "Tab" });
  expect(document.activeElement).toBe(close);
  fireEvent.keyDown(window, { key: "Escape" });
  expect(onClose).toHaveBeenCalledTimes(1);
});


it("requires a selected root and offers explicit manifests after an incomplete preparation", async () => {
  vi.mocked(getProjectFeedback).mockResolvedValue({ ok: true, project_id: "pa", pending: [entry] } as ProjectFeedbackResult);
  const compose = vi.fn(() => true);
  render(<ProjectFeedbackPanel project={project} onClose={() => {}} onCompose={compose} />);
  const button = await screen.findByRole("button", { name: "在新任务中准备修改" });
  fireEvent.click(button);
  expect((await screen.findByRole("alert")).textContent).toContain("请先选择");
  expect(prepareProjectFeedback).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "使用项目目录" }));
  vi.mocked(prepareProjectFeedback).mockResolvedValue({ ok: false, project_id: "pa", rejections: [{ code: "manifest_discovery_incomplete", detail: "选择清单" }] } as PreparedProjectFeedback);
  fireEvent.click(button);
  fireEvent.change(await screen.findByLabelText("预览清单路径"), { target: { value: "preview/preview.manifest.json" } });
  fireEvent.change(screen.getByLabelText("渲染清单路径"), { target: { value: "render.manifest.json" } });
  fireEvent.click(button);
  await waitFor(() => expect(prepareProjectFeedback).toHaveBeenCalledTimes(2));
  expect(vi.mocked(prepareProjectFeedback).mock.calls[1][1]).toMatchObject({ request_id: "r", feedback_id: "f", work_root: "/course", preview_manifest: "preview/preview.manifest.json", render_manifest: "render.manifest.json" });
  expect(compose).not.toHaveBeenCalled();
});

it("does not compose a late response after switching the project", async () => {
  vi.mocked(getProjectFeedback).mockResolvedValue({ ok: true, project_id: "pa", pending: [entry] } as ProjectFeedbackResult);
  const pending = deferred<PreparedProjectFeedback>();
  vi.mocked(prepareProjectFeedback).mockReturnValue(pending.promise);
  const compose = vi.fn(() => true);
  const view = render(<ProjectFeedbackPanel key="pa" project={project} onClose={() => {}} onCompose={compose} />);
  fireEvent.click(await screen.findByRole("button", { name: "使用项目目录" }));
  fireEvent.click(await screen.findByRole("button", { name: "在新任务中准备修改" }));
  vi.mocked(getProjectFeedback).mockResolvedValue({ ok: true, project_id: "pb", pending: [] });
  view.rerender(<ProjectFeedbackPanel key="pb" project={{ ...project, id: "pb" }} onClose={() => {}} onCompose={compose} />);
  await act(async () => pending.resolve({ ok: true, project_id: "pa", request_id: "r", feedback_id: "f", prompt: "draft", attachment: { kind: "text", name: "context.json", text: "untrusted" } }));
  expect(compose).not.toHaveBeenCalled();
});
