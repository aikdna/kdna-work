import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { initI18n } from "../i18n";
import { KdnaWorkspace } from "./KdnaWorkspace";

initI18n();

vi.mock("./Composer", () => ({
  Composer: ({ onSend }: { onSend: (text: string) => boolean }) => {
    const [text, setText] = useState("");
    return <>
      <textarea value={text} onChange={event => setText(event.target.value)} />
      <button type="button" onClick={() => onSend(text)}>提交</button>
    </>;
  },
}));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const MATERIAL = "周报先写结果，再补背景；事故未经核验时先写核验状态。每项行动注明责任人。";
const DIGEST = "sha256:5c447f9c47e4f7a30fc0ea34abe6dd43705ff36718124a17f521c8810c2e56d2";

async function submitMaterial() {
  render(<KdnaWorkspace active assetRequest={{ key: 1, view: "create" }} />);
  fireEvent.click(await screen.findByTestId("kdna-start-materials"));
  const input = within(screen.getByTestId("kdna-intent-composer"));
  fireEvent.change(input.getByRole("textbox"), { target: { value: MATERIAL } });
  fireEvent.click(input.getByRole("button", { name: "提交" }));
}

it("extracts actual pasted text from the material creation entry and keeps it if there is no model", async () => {
  const fetchMock = vi.fn().mockResolvedValue({
    ok: true, json: async () => ({ ok: false, error: "no_llm_configured" }),
  });
  vi.stubGlobal("fetch", fetchMock);
  await submitMaterial();
  await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining("/v1/kdna/create/extract"), expect.objectContaining({ method: "POST" })));
  expect((await screen.findByTestId("kdna-material-error")).textContent).toContain("原材料已保留");
  expect(screen.getByTestId("kdna-pasted-material").textContent).toContain(MATERIAL);
  expect(screen.queryByTestId("kdna-material-candidate-0")).toBeNull();
  expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith("/v1/library/author-create"))).toBe(false);
});

it("keeps the source through an ordinary revision, a first replacement and an explicit amendment", async () => {
  const title = "本次粘贴的材料";
  const requests: { route: string; body: Record<string, unknown> }[] = [];
  const respond = (json: unknown) => ({ ok: true, json: async () => json });
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith("/v1/kdna/create/extract")) {
      requests.push({ route: "extract", body: JSON.parse(String(init?.body)) });
      return respond({ ok:true, source_digest:DIGEST, candidates:[
        { kind:"axiom", statement:"周报先写结果，再补背景。", applies_when:"写每周进展", not_when:"尚未核验的事故", source_refs:[title] },
        { kind:"axiom", statement:"每项行动注明责任人。", source_refs:[title] },
        { kind:"axiom", statement:"材料没有说过的判断。", source_refs:[] },
      ] });
    }
    if (url.endsWith("/v1/library/author-create") || url.endsWith("/v1/library/author-revise")) {
      const body = JSON.parse(String(init?.body));
      const revision = url.endsWith("author-revise");
      requests.push({ route: revision ? "revise" : "save", body });
      const version = revision ? body.draft.version : "1.0.0";
      const sha = "b".repeat(64);
      const entry = { asset_id:body.asset_id, version, title:body.draft.title, file:`work-${version}.kdna`, asset_sha256:`sha256:${sha}` };
      return respond({ ok:true, version, asset_id:body.asset_id, base_version:body.base_version, entry, created:{ sha256:sha } });
    }
    return respond({ ok:true, assets:[] });
  }));

  await submitMaterial();
  const first = within(await screen.findByTestId("kdna-material-candidate-0"));
  expect(requests).toEqual([{ route:"extract", body:expect.objectContaining({ materials:[{ source:"paste", title, content:MATERIAL }] }) }]);
  expect(within(screen.getByTestId("kdna-material-candidate-2")).queryByRole("button", { name:"编辑并采用" })).toBeNull();
  const second = within(screen.getByTestId("kdna-material-candidate-1"));
  fireEvent.click(second.getByRole("button", { name:"拒绝" }));
  expect(second.getByText("已拒绝")).toBeTruthy();
  fireEvent.click(first.getByRole("button", { name:"编辑并采用" }));
  let editor = within(screen.getByTestId("kdna-issue-editor"));
  fireEvent.change(editor.getByRole("textbox", { name:"你怎么看，或倾向怎么做" }), { target:{value:"先写已确认的结果，再补一句背景。"} });
  fireEvent.click(editor.getByRole("button", { name:"采用这条判断" }));
  expect(first.getByText("已采用")).toBeTruthy();

  fireEvent.click(screen.getByTestId("kdna-save-open"));
  const panel = within(screen.getByTestId("kdna-save-panel"));
  fireEvent.change(panel.getByLabelText("作品名称"), { target:{value:"周报写作判断"} });
  fireEvent.click(panel.getByTestId("kdna-save-confirm"));
  expect((await panel.findByTestId("kdna-real-save-version")).textContent).toBe("1.0.0");
  expect(requests[1].body.draft).toMatchObject({
    title:"周报写作判断", summary:"", material_source:{title, content:MATERIAL}, issues:[{
      id:"material-judgment-1", form:"rule", judgment:"先写已确认的结果，再补一句背景。",
      conditions:"写每周进展\n不适用于尚未核验的事故", material_source_digest:DIGEST,
    }],
  });

  fireEvent.click(panel.getByRole("button", {name:"关闭"}));
  fireEvent.click(screen.getByTestId("kdna-edit-issue"));
  editor = within(screen.getByTestId("kdna-issue-editor"));
  fireEvent.change(editor.getByRole("textbox", { name:"你怎么看，或倾向怎么做" }), { target:{value:"先写已确认的结果，再说明原因。"} });
  fireEvent.click(editor.getByRole("button", { name:"保留修改" }));
  fireEvent.click(screen.getByTestId("kdna-save-open"));
  fireEvent.click(panel.getByTestId("kdna-revise-open"));
  expect(panel.getByTestId("kdna-revise-base-version").textContent).toContain("1.0.0");
  fireEvent.click(panel.getByText("添加替代限制"));
  fireEvent.change(panel.getByLabelText("何时触发例外"), { target: { value: "周五停业" } });
  fireEvent.change(panel.getByLabelText("通常限制"), { target: { value: "周五17:00前提交" } });
  fireEvent.change(panel.getByLabelText("例外时采用的限制"), { target: { value: "下一工作日17:00前提交" } });
  fireEvent.click(panel.getByTestId("kdna-revise-confirm"));
  expect((await panel.findByTestId("kdna-real-save-version")).textContent).toBe("1.0.1");
  expect(requests[2].body).toMatchObject({
    base_version:"1.0.0", asset_id:requests[1].body.asset_id, draft:{issues:[{
      id:"material-judgment-1", judgment:"先写已确认的结果，再说明原因。", material_source_digest:DIGEST,
      replacement_limit: { trigger: "周五停业", limit: "周五17:00前提交", replacement: "下一工作日17:00前提交" },
    }]},
  });
  expect(requests[2].body.draft).not.toHaveProperty("material_source");
  expect(requests[2].body.draft).not.toHaveProperty("replacement_limit_edits");

  fireEvent.click(panel.getByTestId("kdna-revise-open"));
  fireEvent.change(panel.getByLabelText("作品名称"), { target: { value: "项目周报规则" } });
  fireEvent.click(panel.getByTestId("kdna-revise-confirm"));
  expect((await panel.findByTestId("kdna-real-save-version")).textContent).toBe("1.0.2");
  expect(requests[3].body).toMatchObject({base_version:"1.0.1", draft:{title:"项目周报规则", issues:[{
    id:"material-judgment-1", judgment:"先写已确认的结果，再说明原因。", material_source_digest:DIGEST,
  }]}});
  expect((requests[3].body.draft as { issues: unknown[] }).issues[0]).not.toHaveProperty("replacement_limit");

  fireEvent.click(panel.getByTestId("kdna-revise-open"));
  fireEvent.click(panel.getByText("修改已保存的替代限制"));
  expect((panel.getByLabelText("例外时采用的限制") as HTMLTextAreaElement).value).toBe("下一工作日17:00前提交");
  fireEvent.change(panel.getByLabelText("例外时采用的限制"), { target: { value: "下一工作日16:00前提交" } });
  fireEvent.click(panel.getByTestId("kdna-revise-confirm"));
  expect((await panel.findByTestId("kdna-real-save-version")).textContent).toBe("1.0.3");
  expect(requests[4].body).toMatchObject({base_version:"1.0.2", draft:{
    title:"项目周报规则", replacement_limit_edits:["material-judgment-1"],
    issues:[{id:"material-judgment-1", material_source_digest:DIGEST, replacement_limit:{replacement:"下一工作日16:00前提交"}}],
  }});

  fireEvent.click(panel.getByTestId("kdna-revise-open"));
  fireEvent.change(panel.getByLabelText("作品名称"), { target: { value: "项目周报提交规则" } });
  fireEvent.click(panel.getByTestId("kdna-revise-confirm"));
  expect((await panel.findByTestId("kdna-real-save-version")).textContent).toBe("1.0.4");
  expect(requests[5].body.draft).not.toHaveProperty("replacement_limit_edits");
  expect((requests[5].body.draft as { issues: unknown[] }).issues[0]).not.toHaveProperty("replacement_limit");
  expect(requests.map(request => request.route)).toEqual(["extract", "save", "revise", "revise", "revise", "revise"]);
});

it("removes kdna-studio-preview header noise and hydrates persisted domains in KdnaWorkspace", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (String(url).endsWith("/v1/kdna/domains")) {
        return {
          ok: true,
          json: async () => ({
            ok: true,
            domains: [
              {
                id: "domain-persisted-ws",
                name: "写作规范",
                focus: "让结论先于背景出现",
                sources: [],
                documentIds: [],
              },
            ],
          }),
        };
      }
      return { ok: true, json: async () => ({ ok: true, assets: [] }) };
    }),
  );

  const { container, rerender } = render(<KdnaWorkspace active assetRequest={{ key: 2, view: "manage" }} />);
  await waitFor(() => expect(container.querySelector(".kdna-studio-preview")).toBeNull());
  expect(screen.queryByText("界面预览")).toBeNull();

  rerender(<KdnaWorkspace active assetRequest={{ key: 3, view: "domains" }} />);
  expect(await screen.findByText("写作规范")).toBeTruthy();
  expect(screen.getByText("让结论先于背景出现")).toBeTruthy();
});
