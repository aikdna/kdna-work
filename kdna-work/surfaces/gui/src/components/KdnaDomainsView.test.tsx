import { useState } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { initI18n } from "../i18n";
import { KdnaDomainsView } from "./KdnaDomainsView";
import { PageShell } from "./PageShell";
import type { KdnaDomain } from "./KdnaNavigationModel";
import type { StudioDocument } from "./KdnaStudioTypes";

vi.mock("../tauri", async importOriginal => ({ ...await importOriginal<typeof import("../tauri")>(), startWindowDrag: vi.fn() }));

const work = (overrides: Partial<StudioDocument> = {}): StudioDocument => ({
  id: "work-a", title: "清楚地说明问题", summary: "保留必要的条件", domain: "写作", relation: "mine",
  stage: "saved", version: "0.2", updated: "2026-10-04", author: "作者甲", source: "我的笔记", issues: [], changes: [], ...overrides,
});
const domain = (overrides: Partial<KdnaDomain> = {}): KdnaDomain => ({
  id: "domain-writing", name: "写作", focus: "让读者理解", sources: [], documentIds: [], ...overrides,
});
const newWork = work({ id: "work-new", title: "新的开头判断", stage: "draft", version: "0.1" });

function Harness({ active = true, initialDomains = [], documents = [], onChange = () => {}, onBack = () => {}, onCreate = () => {}, onOpenDocument = () => {}, onOpenInsights = () => {}, appendOnCreate = false }: {
  active?: boolean; initialDomains?: KdnaDomain[]; documents?: StudioDocument[];
  onChange?: (domains: KdnaDomain[]) => void; onBack?: () => void; onCreate?: (domain: KdnaDomain) => void;
  onOpenDocument?: (document: StudioDocument) => void; onOpenInsights?: (id: string) => void; appendOnCreate?: boolean;
}) {
  const [domains, setDomains] = useState(initialDomains);
  return <PageShell><KdnaDomainsView active={active} domains={domains} documents={documents}
    onChange={next => { onChange(next); setDomains(next); }} onBack={onBack}
    onCreate={selected => { onCreate(selected); if (appendOnCreate) setDomains(current => current.map(item => item.id === selected.id ? { ...item, documentIds: [...item.documentIds, newWork.id] } : item)); }}
    onOpenDocument={onOpenDocument} onOpenInsights={onOpenInsights}/></PageShell>;
}

beforeEach(async () => { await initI18n().changeLanguage("zh"); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it("does not steal focus from a chosen field in a later animation frame", () => {
  const frames = new Map<number, FrameRequestCallback>();
  let frameId = 0;
  vi.spyOn(globalThis, "requestAnimationFrame").mockImplementation(callback => { frames.set(++frameId, callback); return frameId; });
  vi.spyOn(globalThis, "cancelAnimationFrame").mockImplementation(id => { frames.delete(id); });
  const flush = () => act(() => { const queued = [...frames.values()]; frames.clear(); queued.forEach(callback => callback(0)); });
  render(<Harness />);
  fireEvent.click(screen.getByRole("button", { name: "新建领域" }));
  const purpose = screen.getByLabelText(/你想弄清或改善什么/);
  purpose.focus();
  flush();
  expect(document.activeElement).toBe(purpose);
  fireEvent.click(screen.getByRole("button", { name: /补充资料和已有 KDNA/ }));
  fireEvent.click(screen.getByRole("button", { name: "添加资料位置" }));
  const location = screen.getByLabelText("位置");
  location.focus();
  flush();
  expect(document.activeElement).toBe(location);
});

it("starts with a blank domain; saving creates it without creating a work or reading a location", () => {
  const changed = vi.fn(); const create = vi.fn(); const original = work(); const before = JSON.stringify(original);
  render(<Harness documents={[original]} onChange={changed} onCreate={create}/>);
  fireEvent.click(screen.getByRole("button", { name: "新建领域" }));
  expect(changed).not.toHaveBeenCalled(); expect(create).not.toHaveBeenCalled();
  expect(screen.getByLabelText("领域名称")).toHaveProperty("value", "");
  expect(screen.getByLabelText(/你想弄清或改善什么/)).toHaveProperty("value", "");
  fireEvent.change(screen.getByLabelText("领域名称"), { target: { value: "写作" } });
  fireEvent.change(screen.getByLabelText(/你想弄清或改善什么/), { target: { value: "写文章时，怎样让读者在开头就明白重点？" } });
  expect(screen.queryByRole("button", { name: "添加资料位置" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /补充资料和已有 KDNA/ }));
  fireEvent.click(screen.getByRole("button", { name: "添加资料位置" }));
  fireEvent.change(screen.getByLabelText("资料名称"), { target: { value: "个人笔记" } });
  fireEvent.change(screen.getByLabelText("位置"), { target: { value: "/synthetic/vault" } });
  fireEvent.click(screen.getByRole("checkbox", { name: /清楚地说明问题/ }));
  fireEvent.click(screen.getByRole("button", { name: "保存领域" }));
  expect(changed).toHaveBeenCalledTimes(1);
  expect(changed.mock.calls[0][0][0]).toMatchObject({ name: "写作", documentIds: [original.id], sources: [{ name: "个人笔记", location: "/synthetic/vault", kind: "folder" }] });
  expect(changed.mock.calls[0][0][0]).not.toHaveProperty("baseDocumentIds");
  expect(screen.getByRole("heading", { name: "写作", level: 1 })).toBeTruthy();
  expect(screen.getByText("仅登记位置，未读取内容")).toBeTruthy();
  expect(JSON.stringify(original)).toBe(before); expect(create).not.toHaveBeenCalled();
});

it("validates blank and normalized duplicate names, then keeps the draft when the parent rejects saving", async () => {
  const changed = vi.fn(() => { throw new Error("synthetic save rejection"); });
  render(<Harness initialDomains={[domain({ name: "Writing" })]} onChange={changed}/>);
  expect(screen.queryByRole("heading", { name: "围绕你想做好的事，积累自己的判断" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "新建领域" }));
  fireEvent.click(screen.getByRole("button", { name: "保存领域" }));
  expect(screen.getByRole("alert").textContent).toContain("请为这个领域起一个名字");
  await waitFor(() => expect(document.activeElement).toBe(screen.getByLabelText("领域名称")));
  fireEvent.change(screen.getByLabelText("领域名称"), { target: { value: " ＷＲＩＴＩＮＧ " } });
  fireEvent.click(screen.getByRole("button", { name: "保存领域" }));
  expect(screen.getByRole("alert").textContent).toContain("已有同名领域"); expect(changed).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("领域名称"), { target: { value: "另一领域" } });
  fireEvent.click(screen.getByRole("button", { name: "保存领域" }));
  expect(screen.getByRole("alert").textContent).toContain("未能保存领域");
  expect(screen.getByLabelText("领域名称")).toHaveProperty("value", "另一领域");
});

it("preserves unsaved edits through internal returns and inactive mode while removing every chrome portal", async () => {
  const initial = domain(); const changed = vi.fn();
  const { container, rerender } = render(<Harness initialDomains={[initial]} onChange={changed}/>);
  fireEvent.click(screen.getByRole("button", { name: /写作.*让读者理解/ }));
  fireEvent.click(screen.getByRole("button", { name: "编辑领域" }));
  fireEvent.change(screen.getByLabelText("领域名称"), { target: { value: "写作与教学" } });
  fireEvent.click(screen.getByRole("button", { name: "返回领域详情" }));
  fireEvent.click(screen.getByRole("button", { name: "返回领域管理" }));
  rerender(<Harness active={false} initialDomains={[initial]} onChange={changed}/>);
  expect(container.querySelector(".page-title-slot")).toHaveProperty("textContent", "");
  expect(container.querySelector(".page-back-slot button")).toBeNull();
  expect(container.querySelector(".page-actions button")).toBeNull();
  rerender(<Harness initialDomains={[initial]} onChange={changed}/>);
  fireEvent.click(screen.getByRole("button", { name: /写作.*未保存/ }));
  fireEvent.click(screen.getByRole("button", { name: "继续编辑" }));
  expect(screen.getByLabelText("领域名称")).toHaveProperty("value", "写作与教学");
  await act(async () => { await initI18n().changeLanguage("en"); });
  expect(screen.getByLabelText("Domain name")).toHaveProperty("value", "写作与教学");
  expect(changed).not.toHaveBeenCalled();
});

it("opens the newest numeric version even when an older saved version comes before the current draft", () => {
  const old = work({ version: "0.2" }); const newest = work({ version: "0.10", title: "最新的表达判断", stage: "draft" });
  const opened = vi.fn();
  render(<Harness initialDomains={[domain({ documentIds: [old.id] })]} documents={[old, newest]} onOpenDocument={opened}/>);
  fireEvent.click(screen.getByRole("button", { name: /写作.*让读者理解/ }));
  fireEvent.click(screen.getByRole("button", { name: "打开《最新的表达判断》" }));
  expect(opened).toHaveBeenCalledWith(newest);
  expect(screen.queryByRole("button", { name: "打开《清楚地说明问题》" })).toBeNull();
});

it("merges a new parent association into a retained edit without restoring a deliberately removed old one", () => {
  const old = work(); const changed = vi.fn();
  render(<Harness initialDomains={[domain({ documentIds: [old.id] })]} documents={[old, newWork]} onChange={changed} appendOnCreate/>);
  fireEvent.click(screen.getByRole("button", { name: /写作.*让读者理解/ }));
  fireEvent.click(screen.getByRole("button", { name: "编辑领域" }));
  fireEvent.click(screen.getByRole("checkbox", { name: /清楚地说明问题/ }));
  fireEvent.change(screen.getByLabelText(/你想弄清或改善什么/), { target: { value: "保留这次编辑" } });
  fireEvent.click(screen.getByRole("button", { name: "返回领域详情" }));
  fireEvent.click(screen.getByRole("button", { name: "从这个问题创建 KDNA" }));
  fireEvent.click(screen.getByRole("button", { name: "继续编辑" }));
  expect(screen.getByRole("checkbox", { name: /新的开头判断/ })).toHaveProperty("checked", true);
  expect(screen.getByRole("checkbox", { name: /清楚地说明问题/ })).toHaveProperty("checked", false);
  fireEvent.click(screen.getByRole("button", { name: "保存领域" }));
  expect(changed.mock.calls[0][0][0]).toMatchObject({ focus: "保留这次编辑", documentIds: [newWork.id] });
});

it("lets a resumed editor explicitly remove the newly added association too", () => {
  const old = work(); const changed = vi.fn();
  render(<Harness initialDomains={[domain({ documentIds: [old.id] })]} documents={[old, newWork]} onChange={changed} appendOnCreate/>);
  fireEvent.click(screen.getByRole("button", { name: /写作.*让读者理解/ }));
  fireEvent.click(screen.getByRole("button", { name: "编辑领域" }));
  fireEvent.click(screen.getByRole("button", { name: "返回领域详情" }));
  fireEvent.click(screen.getByRole("button", { name: "从这个问题创建 KDNA" }));
  fireEvent.click(screen.getByRole("button", { name: "继续编辑" }));
  fireEvent.click(screen.getByRole("checkbox", { name: /新的开头判断/ }));
  fireEvent.click(screen.getByRole("button", { name: "保存领域" }));
  expect(changed.mock.calls[0][0][0].documentIds).toEqual([old.id]);
});

it("opens optional fields from a detail action and reveals a source error after the section is collapsed", async () => {
  const changed = vi.fn();
  render(<Harness initialDomains={[domain()]} onChange={changed}/>);
  fireEvent.click(screen.getByRole("button", { name: /写作.*让读者理解/ }));
  fireEvent.click(screen.getByRole("button", { name: "添加资料位置" }));
  const toggle = screen.getByRole("button", { name: /补充资料和已有 KDNA/ });
  expect(toggle.getAttribute("aria-expanded")).toBe("true");
  await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("button", { name: "添加资料位置" })));
  fireEvent.click(screen.getByRole("button", { name: "添加资料位置" }));
  fireEvent.change(screen.getByLabelText("资料名称"), { target: { value: "保留的笔记" } });
  fireEvent.click(toggle);
  expect(screen.queryByRole("textbox", { name: "位置" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "保存领域" }));
  expect(changed).not.toHaveBeenCalled();
  expect(screen.getByRole("alert").textContent).toContain("请填写资料的位置");
  expect(toggle.getAttribute("aria-expanded")).toBe("true");
  await waitFor(() => expect(document.activeElement).toBe(screen.getByLabelText("位置")));
  expect(screen.getByLabelText("资料名称")).toHaveProperty("value", "保留的笔记");
  fireEvent.change(screen.getByLabelText("位置"), { target: { value: "/synthetic/notes" } });
  fireEvent.click(screen.getByRole("button", { name: "保存领域" }));
  expect(changed.mock.calls[0][0][0].sources).toMatchObject([{ name: "保留的笔记", location: "/synthetic/notes" }]);
});

it("requires an explicit removal and leaves works, source files and other domains outside the mutation", async () => {
  const original = work(); const source = { id: "source-a", name: "笔记", location: "/synthetic/vault", kind: "folder" as const };
  const writing = domain({ documentIds: [original.id], sources: [source] }); const other = domain({ id: "domain-other", name: "管理" });
  const snapshot = JSON.stringify([original, source, writing, other]); const changed = vi.fn(); const insight = vi.fn();
  render(<Harness initialDomains={[writing, other]} documents={[original]} onChange={changed} onOpenInsights={insight}/>);
  fireEvent.click(screen.getByRole("button", { name: /写作.*让读者理解/ }));
  fireEvent.click(screen.getByRole("button", { name: "查看相关洞察" })); expect(insight).toHaveBeenCalledWith(writing.id);
  const trigger = screen.getByRole("button", { name: "移除领域" }); trigger.focus(); fireEvent.click(trigger);
  await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("button", { name: "保留领域" })));
  expect(changed).not.toHaveBeenCalled();
  fireEvent.keyDown(screen.getByRole("button", { name: "保留领域" }), { key: "Escape" });
  await waitFor(() => expect(document.activeElement).toBe(trigger));
  fireEvent.click(trigger);
  const removalButtons = screen.getAllByRole("button", { name: "移除领域" });
  fireEvent.click(removalButtons[removalButtons.length - 1]);
  expect(changed).toHaveBeenCalledWith([other]);
  expect(JSON.stringify([original, source, writing, other])).toBe(snapshot);
});

it("persists domains through /v1/kdna/domains and restores them across remounts", async () => {
  const backingStore: KdnaDomain[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      if (url.endsWith("/v1/kdna/domains") && method === "GET") {
        return { ok: true, json: async () => ({ ok: true, domains: [...backingStore] }) };
      }
      if (url.endsWith("/v1/kdna/domains") && method === "POST") {
        const body = JSON.parse(String(init?.body)) as KdnaDomain;
        const created: KdnaDomain = { ...body, id: body.id || "domain-persisted-1" };
        backingStore.push(created);
        return { ok: true, json: async () => ({ ok: true, domain: created, domains: [...backingStore] }) };
      }
      if (url.includes("/v1/kdna/domains/") && method === "DELETE") {
        const id = decodeURIComponent(url.split("/v1/kdna/domains/")[1]);
        const idx = backingStore.findIndex((item) => item.id === id);
        if (idx >= 0) backingStore.splice(idx, 1);
        return { ok: true, json: async () => ({ ok: true, deleted_id: id, domains: [...backingStore] }) };
      }
      return { ok: true, json: async () => ({ ok: true }) };
    }),
  );

  function PersistedHarness() {
    const [domains, setDomains] = useState<KdnaDomain[]>([]);
    return (
      <PageShell>
        <KdnaDomainsView
          active
          persisted
          domains={domains}
          documents={[]}
          onChange={setDomains}
          onBack={() => {}}
          onCreate={() => {}}
          onOpenDocument={() => {}}
          onOpenInsights={() => {}}
        />
      </PageShell>
    );
  }

  const firstMount = render(<PersistedHarness />);
  expect(screen.getByTestId("kdna-domains-persistence-note").textContent).toContain("持久化保存至本机");
  fireEvent.click(screen.getByRole("button", { name: "新建领域" }));
  fireEvent.change(screen.getByLabelText("领域名称"), { target: { value: "工程决策" } });
  fireEvent.change(screen.getByLabelText(/你想弄清或改善什么/), { target: { value: "上线前如何做回滚预案？" } });
  fireEvent.click(screen.getByRole("button", { name: "保存领域" }));

  await waitFor(() => expect(screen.getByRole("heading", { name: "工程决策", level: 1 })).toBeTruthy());
  expect(backingStore).toHaveLength(1);

  // Cold remount: fresh empty state hydrates from persisted store
  firstMount.unmount();
  render(<PersistedHarness />);
  expect(await screen.findByText("工程决策")).toBeTruthy();
  expect(screen.getByText("上线前如何做回滚预案？")).toBeTruthy();
  vi.unstubAllGlobals();
});
