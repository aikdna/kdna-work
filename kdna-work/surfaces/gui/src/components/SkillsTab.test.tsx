import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { SkillsTab } from "./SkillsTab";
import i18n, { initI18n } from "../i18n";

initI18n();

// SKILLS-SPEC §5/§6 GUI — Settings ▸ Skills: list + badges + rich-skill file counts, form
// validation, the doors (write form / upload-with-preview / doorway-to-conversation).

type Call = { url: string; method: string; body: any };

function stubFetch(routes: { match: string; method?: string; json: any }[]) {
  const calls: Call[] = [];
  const fn = vi.fn(async (url: string, init?: RequestInit) => {
    const method = (init?.method || "GET").toUpperCase();
    calls.push({ url, method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    for (const r of routes) {
      if (url.includes(r.match) && (!r.method || r.method === method)) {
        return { ok: true, json: async () => r.json } as Response;
      }
    }
    return { ok: true, json: async () => ({}) } as Response;
  });
  vi.stubGlobal("fetch", fn);
  return calls;
}

const ROW = {
  name: "weekly-report",
  description: "Monday status report",
  instructions: "1. Collect updates\n2. Write it up",
  scope: "global",
  source: "local",
  enabled: true,
  path: "/skills/weekly-report",
};

const UPLOADED_ROW = {
  ...ROW,
  name: "greet",
  description: "says hello",
  source: "uploaded",
  enabled: false,
};

const LIST = { skills: [ROW, UPLOADED_ROW] };

beforeEach(async () => { await i18n.changeLanguage("zh"); });

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

// The single add-action: open the "Add skill" menu, pick a door (SKILLS-SPEC §5).
const openWriteForm = async () => {
  fireEvent.click(await screen.findByRole("button", { name: /添加技能/ }));
  fireEvent.click(screen.getByText("自己写"));
};

describe("SkillsTab", () => {
  it("Escape immediately after opening add choices closes them and preserves the unfinished skill", async () => {
    const calls = stubFetch([{ match: "/v1/skills", method: "GET", json: { skills: [] } }]);
    render(<SkillsTab/>); await openWriteForm();
    const name = screen.getByLabelText("名称") as HTMLInputElement;
    fireEvent.change(name, { target: { value: "unfinished-skill" } });
    const trigger = screen.getByRole("button", { name: /添加技能/ }); trigger.focus(); fireEvent.click(trigger);
    expect(trigger.getAttribute("aria-expanded")).toBe("true");
    fireEvent.keyDown(trigger, { key: "Escape" });
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    expect(document.activeElement).toBe(trigger);
    expect(name.value).toBe("unfinished-skill");
    expect(calls.some(c => c.method !== "GET")).toBe(false);
  });

  it("uses ordinary keyboard buttons and returns focus on Escape from an add choice", async () => {
    stubFetch([{ match: "/v1/skills", method: "GET", json: { skills: [] } }]);
    render(<SkillsTab/>);
    const trigger = await screen.findByRole("button", { name: /添加技能/ }); trigger.focus(); fireEvent.click(trigger);
    const choice = screen.getByRole("button", { name: /自己写/ }); choice.focus();
    fireEvent.keyDown(choice, { key: "Escape" });
    expect(screen.queryByText("自己写")).toBeNull();
    expect(document.activeElement).toBe(trigger);
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it("closes add choices when keyboard focus leaves without stealing the new focus", async () => {
    stubFetch([{ match: "/v1/skills", method: "GET", json: { skills: [] } }]);
    render(<><SkillsTab/><button>Next section</button></>);
    const trigger = await screen.findByRole("button", { name: /添加技能/ }); trigger.focus(); fireEvent.click(trigger);
    const choice = screen.getByText("自己写").closest("button")!; choice.focus();
    const next = screen.getByText("Next section"); next.focus();
    await waitFor(() => expect(trigger.getAttribute("aria-expanded")).toBe("false"));
    expect(document.activeElement).toBe(next);
  });

  it("renders rows with provenance badges and dims disabled skills", async () => {
    stubFetch([{ match: "/v1/skills", method: "GET", json: LIST }]);
    render(<SkillsTab />);
    expect(await screen.findByText("weekly-report")).toBeTruthy();
    expect(screen.getByText("Monday status report")).toBeTruthy();
    expect(screen.queryByText("global")).toBeNull(); // no scope badges — global-only (§4.7)
    expect(screen.getByText("已导入")).toBeTruthy(); // provenance badge stays
    const toggles = screen.getAllByRole("switch");
    expect((toggles[0] as HTMLInputElement).checked).toBe(true);
    expect((toggles[1] as HTMLInputElement).checked).toBe(false);
  });

  it("blocks Save until name and instructions are filled", async () => {
    stubFetch([{ match: "/v1/skills", method: "GET", json: { skills: [] } }]);
    render(<SkillsTab />);
    await openWriteForm();
    const save = screen.getByText("保存技能") as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("名称"), { target: { value: "greet" } });
    expect(save.disabled).toBe(true); // instructions still empty
    fireEvent.change(screen.getByLabelText("步骤说明"), {
      target: { value: "Say hello." },
    });
    expect(save.disabled).toBe(false);
  });

  // G4 ①: the curator's live lifecycle on the row. These are the guards that make the rendering
  // load-bearing: delete the badge or the facts line and they go red (they assert visible text,
  // not markup). One assertion per consequence — "drifting" and "about to be moved".
  it("shows a drifting skill with the curator's own numbers", async () => {
    stubFetch([
      {
        match: "/v1/skills",
        method: "GET",
        json: {
          skills: [
            {
              ...ROW,
              lifecycle: {
                status: "stale",
                use_count: 3,
                age_days: 42,
                stale_after_days: 30,
                archive_after_days: 90,
              },
            },
          ],
        },
      },
    ]);
    render(<SkillsTab />);
    expect(await screen.findByText("久未使用")).toBeTruthy();
    expect(screen.getByText(/用过 3 次/)).toBeTruthy();
    expect(screen.getByText(/42 天没动过/)).toBeTruthy();
    expect(screen.queryByText("已到归档窗口")).toBeNull(); // inside the archive window still
  });

  it("warns when the archive window has been reached", async () => {
    stubFetch([
      {
        match: "/v1/skills",
        method: "GET",
        json: {
          skills: [
            {
              ...ROW,
              lifecycle: {
                status: "stale",
                archive_due: true,
                use_count: 0,
                age_days: 100,
                stale_after_days: 30,
                archive_after_days: 90,
              },
            },
          ],
        },
      },
    ]);
    render(<SkillsTab />);
    expect(await screen.findByText("已到归档窗口")).toBeTruthy();
    expect(screen.getByText(/还没用过/)).toBeTruthy();
  });

  it("an active skill still says so, with the numbers behind it", async () => {
    stubFetch([
      {
        match: "/v1/skills",
        method: "GET",
        json: {
          skills: [
            {
              ...ROW,
              lifecycle: { status: "active", use_count: 1, age_days: 0.5, stale_after_days: 30, archive_after_days: 90 },
            },
          ],
        },
      },
    ]);
    render(<SkillsTab />);
    expect(await screen.findByText("活跃")).toBeTruthy();
    expect(screen.getByText(/用过 1 次/)).toBeTruthy();
  });

  it("a row without lifecycle shows no lifecycle copy at all", async () => {
    // An older server, or a curation state that could not be read: the row must look exactly as
    // it did before, not invent a state.
    stubFetch([{ match: "/v1/skills", method: "GET", json: LIST }]);
    render(<SkillsTab />);
    await screen.findByText("weekly-report");
    for (const label of ["活跃", "久未使用", "已固定", "已归档", "已到归档窗口"]) {
      expect(screen.queryByText(label)).toBeNull();
    }
  });

  it("creates a skill (global, no scope field) and refreshes the list", async () => {
    const calls = stubFetch([
      { match: "/v1/skills", method: "GET", json: { skills: [] } },
      { match: "/v1/skills", method: "POST", json: { ok: true } },
    ]);
    render(<SkillsTab />);
    await openWriteForm();
    fireEvent.change(screen.getByLabelText("名称"), { target: { value: "greet" } });
    fireEvent.change(screen.getByLabelText("步骤说明"), {
      target: { value: "Say hello." },
    });
    fireEvent.click(screen.getByText("保存技能"));
    await waitFor(() => {
      const post = calls.find((c) => c.method === "POST" && c.url.endsWith("/v1/skills"));
      expect(post?.body).toMatchObject({ name: "greet", instructions: "Say hello." });
      expect(post?.body.workspace).toBeUndefined(); // global-only: no scope/workspace sent
    });
    // list re-fetched after save
    expect(calls.filter((c) => c.method === "GET" && c.url.includes("/v1/skills")).length).toBeGreaterThan(1);
  });

  it("edit prefills the form (name locked, body loaded) and PATCHes on save", async () => {
    const calls = stubFetch([
      { match: "/v1/skills", method: "GET", json: LIST },
      { match: "/v1/skills/weekly-report", method: "PATCH", json: { ok: true } },
    ]);
    render(<SkillsTab />);
    await screen.findByText("weekly-report");
    fireEvent.click(screen.getAllByTitle("编辑")[0]);
    const name = screen.getByLabelText("名称") as HTMLInputElement;
    expect(name.value).toBe("weekly-report");
    expect(name.disabled).toBe(true);
    const body = screen.getByLabelText("步骤说明") as HTMLTextAreaElement;
    expect(body.value).toContain("Collect updates");
    fireEvent.change(body, { target: { value: "New steps" } });
    fireEvent.click(screen.getByText("保存技能"));
    await waitFor(() => {
      const patch = calls.find((c) => c.method === "PATCH");
      expect(patch?.url).toContain("/v1/skills/weekly-report");
      expect(patch?.body.instructions).toBe("New steps");
    });
  });

  it("delete is two-step: arm, then DELETE on confirm", async () => {
    const calls = stubFetch([
      { match: "/v1/skills", method: "GET", json: LIST },
      { match: "/v1/skills/weekly-report", method: "DELETE", json: { ok: true } },
    ]);
    render(<SkillsTab />);
    await screen.findByText("weekly-report");
    // arm via the trash button (renders "确认删除" once armed)
    fireEvent.click(screen.getByLabelText("删除 weekly-report"));
    expect(calls.some((c) => c.method === "DELETE")).toBe(false);
    const confirm = await screen.findByText("确认删除");
    fireEvent.click(confirm);
    await waitFor(() => {
      expect(calls.some((c) => c.method === "DELETE" && c.url.includes("weekly-report"))).toBe(true);
    });
  });

  it("the enabled switch PATCHes {enabled} and teaches the off rule + physics footnote", async () => {
    const calls = stubFetch([
      { match: "/v1/skills", method: "GET", json: LIST },
      { match: "/v1/skills/weekly-report", method: "PATCH", json: { ok: true } },
    ]);
    render(<SkillsTab />);
    await screen.findByText("weekly-report");
    fireEvent.click(screen.getByLabelText("启用 weekly-report"));
    await waitFor(() => {
      const patch = calls.find((c) => c.method === "PATCH");
      expect(patch?.body).toMatchObject({ enabled: false });
    });
    const status = await screen.findByRole("status");
    expect(status.textContent).toContain("weekly-report"); // name-first — WHICH skill
    expect(status.textContent).toContain("已在所有对话中停用");
    expect(status.textContent).toContain("请新建对话以清除此前的影响"); // the guaranteed remedy, in place
  });

  it("upload shows the parsed preview and installs nothing until confirmed", async () => {
    const calls = stubFetch([
      { match: "/v1/skills/upload/confirm", method: "POST", json: { ok: true } },
      {
        match: "/v1/skills/upload",
        method: "POST",
        json: {
          ok: true,
          token: "t1",
          name: "greet",
          description: "says hello",
          instructions: "Say hello warmly.",
          files: ["notes.txt"],
        },
      },
      { match: "/v1/skills", method: "GET", json: { skills: [] } },
    ]);
    render(<SkillsTab />);
    const input = (await screen.findByLabelText("上传技能包")) as HTMLInputElement;
    const file = new File([new Uint8Array([80, 75, 3, 4])], "greet.zip", { type: "application/zip" });
    fireEvent.change(input, { target: { files: [file] } });
    await screen.findByText("安装前审阅");
    expect(screen.getByText("Say hello warmly.")).toBeTruthy();
    expect(screen.getByText(/notes\.txt/)).toBeTruthy();
    expect(calls.some((c) => c.url.includes("/upload/confirm"))).toBe(false); // preview ≠ install
    fireEvent.click(screen.getByText("安装技能"));
    await waitFor(() => {
      const confirm = calls.find((c) => c.url.includes("/upload/confirm"));
      expect(confirm?.body).toMatchObject({ token: "t1" });
    });
  });

  it("Add skill menu: three doors; Create with kdna work hands off to a conversation", async () => {
    const calls = stubFetch([{ match: "/v1/skills", method: "GET", json: { skills: [] } }]);
    const onCreateSkill = vi.fn();
    render(<SkillsTab onCreateSkill={onCreateSkill} />);
    fireEvent.click(await screen.findByRole("button", { name: /添加技能/ }));
    // The three doors (§5), each with its teaching subtitle.
    expect(screen.getByText("自己写")).toBeTruthy();
    expect(screen.getByText("导入文件")).toBeTruthy();
    expect(screen.getByText(/安装前你先审阅/)).toBeTruthy();
    expect(screen.getByText(/经你确认后加入你的技能/)).toBeTruthy();
    fireEvent.click(screen.getByText("用 kdna work 创建"));
    // Straight to the conversation — the composer is where you describe it (§5.2).
    expect(onCreateSkill).toHaveBeenCalledWith("");
    // Settings never drafts: no POST of any kind happened.
    expect(calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("offers no scope UI at all — skills are global (§4.7)", async () => {
    stubFetch([{ match: "/v1/skills", method: "GET", json: { skills: [] } }]);
    render(<SkillsTab />);
    await openWriteForm();
    expect(screen.queryByText("Available in")).toBeNull();
    expect(screen.queryByLabelText("Everywhere")).toBeNull();
    expect(screen.queryByLabelText("Only one project")).toBeNull();
    expect(screen.queryByText(/Move to/)).toBeNull();
  });

  it("shows the new-session confirmation line after creating a skill", async () => {
    stubFetch([
      { match: "/v1/skills", method: "GET", json: { skills: [] } },
      { match: "/v1/skills", method: "POST", json: { ok: true } },
    ]);
    render(<SkillsTab />);
    await openWriteForm();
    fireEvent.change(screen.getByLabelText("名称"), { target: { value: "greet" } });
    fireEvent.change(screen.getByLabelText("步骤说明"), { target: { value: "x" } });
    fireEvent.click(screen.getByText("保存技能"));
    const status = await screen.findByRole("status");
    expect(status.textContent).toContain("greet"); // name-first — WHICH skill
    expect(status.textContent).toContain("已可在所有对话中使用");
  });

  it("the list is the page: no standing add-surfaces, no drafting remnants", async () => {
    stubFetch([{ match: "/v1/skills", method: "GET", json: { skills: [] } }]);
    render(<SkillsTab onCreateSkill={vi.fn()} />);
    await screen.findByRole("button", { name: /添加技能/ });
    // No permanently-open description box or draft-era UI (§5.2/§9) — adding is menu-only.
    expect(screen.queryByLabelText("Describe the skill")).toBeNull();
    expect(screen.queryByText("Start a conversation")).toBeNull();
    expect(screen.queryByText("Ask kdna work to revise")).toBeNull();
    expect(screen.queryByText(/Not a chat/)).toBeNull();
    // The menu closes after picking a door.
    await openWriteForm();
    expect(screen.queryByText("自己写")).toBeNull();
    expect(screen.getByText("保存技能")).toBeTruthy();
  });

  it("surfaces server-side validation errors", async () => {
    stubFetch([
      { match: "/v1/skills", method: "GET", json: { skills: [] } },
      { match: "/v1/skills", method: "POST", json: { ok: false, error: "A skill named 'x' already exists in that scope." } },
    ]);
    render(<SkillsTab />);
    await openWriteForm();
    fireEvent.change(screen.getByLabelText("名称"), { target: { value: "x" } });
    fireEvent.change(screen.getByLabelText("步骤说明"), { target: { value: "y" } });
    fireEvent.click(screen.getByText("保存技能"));
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByText(/already exists/)).toBeTruthy();
  });
});

describe("SkillsTab — rich-skill disclosure (§6)", () => {
  it("shows a file count only when a skill bundles resources", async () => {
    stubFetch([
      {
        match: "/v1/skills",
        method: "GET",
        json: {
          skills: [
            { name: "plain", description: "d", instructions: "i", scope: "global", source: "local", enabled: true, path: "/p", files: 0 },
            { name: "rich", description: "d", instructions: "i", scope: "global", source: "uploaded", enabled: true, path: "/r", files: 3 },
          ],
        },
      },
    ]);
    render(<SkillsTab />);
    const note = await screen.findByTitle("在文件夹中显示");
    expect(note.textContent).toContain("3 个文件");
    // The one-file skill carries no count at all — only rich skills are marked.
    expect(screen.getAllByTitle("在文件夹中显示")).toHaveLength(1);
  });
  // R3: the write form's three field labels and its example placeholder were hardcoded English while
  // the sibling placeholders and the dialog title already rode i18n — a mixed-language dialog in a
  // zh-first product. (The ratchet's JSX-text rule matches phrases of >=2 words only, so single-word
  // labels like "Name" were never caught.)
  it("R3: the write form's labels speak the product's Chinese", async () => {
    stubFetch([{ match: "/v1/skills", json: LIST }]);
    render(<SkillsTab />);
    await openWriteForm();
    expect(screen.getByLabelText("名称")).toBeTruthy();
    expect(screen.getByLabelText("说明")).toBeTruthy();
    expect((screen.getByLabelText("步骤说明") as HTMLTextAreaElement).placeholder).toContain("汇总上周的更新");
    expect(screen.queryByText("Description")).toBeNull();
    expect(screen.queryByText("Instructions")).toBeNull();
  });

});

describe("SkillsTab — visible language and truthful reads", () => {
  it("shows the localized empty prompt only after a successful empty read", async () => {
    stubFetch([{ match: "/v1/skills", json: { skills: [] } }]);
    render(<SkillsTab />);
    await screen.findByText(/还没有技能/);
    expect(screen.queryByTestId("skills-loading")).toBeNull();
    expect(screen.queryByTestId("skills-read-error")).toBeNull();
    expect(document.body.textContent).not.toContain("prepare my Monday status report");
  });

  it("localizes known source/count/state without changing names, contents or unknown sources", async () => {
    const name = "untranslated-very-long-skill-name-from-the-author";
    stubFetch([{ match: "/v1/skills", json: { skills: [
      { ...ROW, name, source: "uploaded", files: 2 },
      { ...UPLOADED_ROW, source: "vendor-original-source" },
    ] } }]);
    render(<SkillsTab />);
    await screen.findByText(name);
    expect(screen.getByText("Monday status report")).toBeTruthy();
    expect(screen.getByText("vendor-original-source")).toBeTruthy();
    expect(screen.getByText("已导入")).toBeTruthy();
    expect(screen.getByText("2 个文件")).toBeTruthy();
    expect(screen.getByText("已启用")).toBeTruthy();
    expect(screen.getByText("已停用")).toBeTruthy();
    expect(screen.queryByText("On")).toBeNull();
    expect(screen.queryByText("uploaded")).toBeNull();
    fireEvent.click(screen.getByLabelText(`删除 ${name}`));
    expect(screen.getByRole("button", { name: `确认删除 ${name}` })).toBeTruthy();
  });

  it("uses the selected English locale including singular and plural file counts", async () => {
    await act(async () => { await i18n.changeLanguage("en"); });
    stubFetch([{ match: "/v1/skills", json: { skills: [
      { ...ROW, source: "uploaded", files: 1 },
      { ...UPLOADED_ROW, files: 3 },
    ] } }]);
    render(<SkillsTab />);
    await screen.findByText("1 file");
    expect(screen.getByText("3 files")).toBeTruthy();
    expect(screen.getByText("Enabled")).toBeTruthy();
    expect(screen.getByText("Disabled")).toBeTruthy();
    expect(screen.getAllByText("Imported")).toHaveLength(2);
  });

  it.each([null, {}, { skills: null }, { ok: false, skills: [] }])(
    "does not turn an invalid catalog response into a successful empty list: %j",
    async (body) => {
      stubFetch([{ match: "/v1/skills", json: body }]);
      render(<SkillsTab />);
      await screen.findByTestId("skills-read-error");
      expect(screen.queryByText(/还没有技能/)).toBeNull();
      expect(screen.getByRole("button", { name: "重试" })).toBeTruthy();
    },
  );

  it("shows loading before the initial read and retries HTTP failure without a fake empty state", async () => {
    let resolve!: (response: Response) => void;
    const fetcher = vi.fn()
      .mockImplementationOnce(() => new Promise<Response>(r => { resolve = r; }))
      .mockResolvedValue({ ok: true, json: async () => LIST } as Response);
    vi.stubGlobal("fetch", fetcher);
    render(<SkillsTab />);
    expect(screen.getByTestId("skills-loading")).toBeTruthy();
    expect(screen.queryByText(/还没有技能/)).toBeNull();
    await act(async () => {
      resolve({ ok: false, json: async () => ({ skills: [] }) } as Response);
    });
    await screen.findByTestId("skills-read-error");
    expect(screen.queryByText(/还没有技能/)).toBeNull();
    fireEvent.click(screen.getByTestId("skills-read-error-retry"));
    await screen.findByText("weekly-report");
    expect(screen.queryByTestId("skills-read-error")).toBeNull();
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it("keeps the last rows and unsaved editor draft when a refresh fails, then retries in place", async () => {
    let reads = 0;
    vi.stubGlobal("fetch", vi.fn(async (_url: string, init?: RequestInit) => {
      if (init?.method === "PATCH") return { ok: true, json: async () => ({ ok: true }) } as Response;
      reads++;
      if (reads === 2) throw new Error("offline");
      return { ok: true, json: async () => LIST } as Response;
    }));
    render(<SkillsTab />);
    await screen.findByText("weekly-report");
    fireEvent.click(screen.getAllByTitle("编辑")[0]);
    fireEvent.change(screen.getByLabelText("步骤说明"), { target: { value: "Keep my unsaved instructions" } });
    // A separate row's switch triggers the existing post-action refresh.
    fireEvent.click(screen.getByLabelText("启用 greet"));
    await screen.findByText("技能列表刷新失败，下面保留的是上次读取的结果。");
    expect(screen.getByText("Monday status report")).toBeTruthy();
    expect((screen.getByLabelText("步骤说明") as HTMLTextAreaElement).value).toBe("Keep my unsaved instructions");
    expect(screen.queryByText(/还没有技能/)).toBeNull();
    fireEvent.click(screen.getByTestId("skills-read-error-retry"));
    await waitFor(() => expect(screen.queryByTestId("skills-read-error")).toBeNull());
    expect(reads).toBe(3);
    expect((screen.getByLabelText("步骤说明") as HTMLTextAreaElement).value).toBe("Keep my unsaved instructions");
  });

  it("retains an unsaved skill and shows failure if the save request rejects", async () => {
    vi.stubGlobal("fetch", vi.fn(async (_url: string, init?: RequestInit) => {
      if (init?.method === "POST") throw new Error("offline");
      return { ok: true, json: async () => ({ skills: [] }) } as Response;
    }));
    render(<SkillsTab />);
    await openWriteForm();
    fireEvent.change(screen.getByLabelText("名称"), { target: { value: "draft-skill" } });
    fireEvent.change(screen.getByLabelText("步骤说明"), { target: { value: "Keep these instructions" } });
    fireEvent.click(screen.getByText("保存技能"));
    await screen.findByRole("alert");
    expect(screen.queryByRole("status")).toBeNull();
    expect((screen.getByLabelText("名称") as HTMLInputElement).value).toBe("draft-skill");
    expect((screen.getByLabelText("步骤说明") as HTMLTextAreaElement).value).toBe("Keep these instructions");
    expect(screen.getByRole("button", { name: "取消" })).toBeTruthy();
  });
});
