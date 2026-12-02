// R4 first slice (2026-09-25): the empty roster offers the one write control that V's
// `employee-project` runs said was missing (`create-via-ui`: 「员工由命令行创建（界面这一版只读）」).
// RED before the change: no `employee-create` form existed, so nothing could be created from the page.
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import i18next from "i18next";
import { EmployeeRosterView } from "./EmployeeRosterView";
import { initI18n } from "../i18n";

initI18n();

function stubFetch(post: any) {
  const fn = vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    if (init?.method === "POST" && u.includes("/v1/employees")) {
      return { ok: post.ok ?? true, status: post.status ?? 200, json: async () => post.json } as Response;
    }
    if (u.includes("/v1/employees")) {
      return { ok: true, status: 200, json: async () => ({ ok: true, count: 0, employees: [] }) } as Response;
    }
    return { ok: true, status: 200, json: async () => ({}) } as Response;
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("employee roster create control", () => {
  it("creates an employee from the empty state through POST /v1/employees", async () => {
    const fn = stubFetch({ json: { ok: true, employee: { id: "ops-desk", name: "Ops Desk" } } });
    render(<EmployeeRosterView onOpenInbox={vi.fn()} />);

    await screen.findByTestId("employee-roster-empty");
    fireEvent.click(screen.getByTestId("employee-create-open"));
    fireEvent.change(screen.getByTestId("employee-create-name"), { target: { value: "Ops Desk" } });
    fireEvent.click(screen.getByTestId("employee-create-submit"));

    await waitFor(() => {
      const post = fn.mock.calls.find(([, init]: any[]) => (init as RequestInit)?.method === "POST");
      expect(post).toBeTruthy();
      expect(String((post as any)[0])).toContain("/v1/employees");
      expect(JSON.parse(String((post as any)[1].body))).toEqual({ name: "Ops Desk", persona: "cowork" });
    });
  });

  it("shows the server's refusal sentence instead of a blank click", async () => {
    stubFetch({ ok: false, status: 400, json: { ok: false, error: "employee 'ops-desk' already exists" } });
    render(<EmployeeRosterView onOpenInbox={vi.fn()} />);

    await screen.findByTestId("employee-roster-empty");
    fireEvent.click(screen.getByTestId("employee-create-open"));
    fireEvent.change(screen.getByTestId("employee-create-name"), { target: { value: "Ops Desk" } });
    fireEvent.click(screen.getByTestId("employee-create-submit"));

    expect((await screen.findByTestId("employee-create-note")).textContent).toContain("already exists");
  });

  it("keeps a refused draft when its form is closed and reopened", async () => {
    const fn = stubFetch({ ok: false, status: 400, json: { ok: false, error: "Name already exists" } });
    render(<EmployeeRosterView onOpenInbox={vi.fn()} />);
    await screen.findByTestId("employee-roster-empty");
    const form = screen.getByTestId("employee-create");
    expect(form.hidden).toBe(true);
    fireEvent.click(screen.getByTestId("employee-create-open"));
    const name = screen.getByTestId("employee-create-name") as HTMLInputElement;
    expect(document.activeElement).toBe(name);
    fireEvent.change(name, { target: { value: "Ops Desk" } });
    fireEvent.change(screen.getByTestId("employee-create-persona"), { target: { value: "ops" } });
    fireEvent.click(screen.getByTestId("employee-create-submit"));
    await screen.findByTestId("employee-create-note");
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    expect(form.hidden).toBe(true);
    expect(document.activeElement).toBe(screen.getByTestId("employee-create-open"));
    fireEvent.click(screen.getByTestId("employee-create-open"));
    expect(form.hidden).toBe(false);
    expect(name.value).toBe("Ops Desk");
    expect((screen.getByTestId("employee-create-persona") as HTMLSelectElement).value).toBe("ops");
    expect(screen.getByTestId("employee-create-note").textContent).toContain("already exists");
    expect(fn.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
  });

  it("unlocks a rejected network request, preserves its draft and allows an explicit retry", async () => {
    const fn = stubFetch({ json: { ok: true, employee: { id: "ops-desk", name: "Ops Desk" } } });
    const respond = fn.getMockImplementation()!;
    let rejectCreate!: (reason: Error) => void;
    let postCount = 0;
    fn.mockImplementation((url: string, init?: RequestInit) => {
      if (init?.method === "POST" && String(url).includes("/v1/employees") && ++postCount === 1) {
        return new Promise<Response>((_resolve, reject) => { rejectCreate = reject; });
      }
      return respond(url, init);
    });
    render(<EmployeeRosterView onOpenInbox={vi.fn()} />);
    await screen.findByTestId("employee-roster-empty");
    fireEvent.click(screen.getByTestId("employee-create-open"));
    const name = screen.getByTestId("employee-create-name") as HTMLInputElement;
    const persona = screen.getByTestId("employee-create-persona") as HTMLSelectElement;
    const submit = screen.getByTestId("employee-create-submit") as HTMLButtonElement;
    const cancel = screen.getByRole("button", { name: i18next.t("common.cancel") }) as HTMLButtonElement;
    fireEvent.change(name, { target: { value: "Ops Desk" } });
    fireEvent.change(persona, { target: { value: "ops" } });
    fireEvent.click(submit);
    expect(submit.disabled).toBe(true);
    expect(cancel.disabled).toBe(true);
    await act(async () => { rejectCreate(new Error("Network connection interrupted")); });
    expect(screen.getByTestId("employee-create-note").textContent).toBe(i18next.t("roster.createFailed"));
    expect(name.value).toBe("Ops Desk");
    expect(persona.value).toBe("ops");
    expect(submit.disabled).toBe(false);
    expect(cancel.disabled).toBe(false);
    expect(postCount).toBe(1);
    fireEvent.click(cancel);
    fireEvent.click(screen.getByTestId("employee-create-open"));
    expect(name.value).toBe("Ops Desk");
    expect(persona.value).toBe("ops");
    fireEvent.click(submit);
    await waitFor(() => expect(name.value).toBe(""));
    expect(postCount).toBe(2);
    expect(screen.queryByTestId("employee-create-note")).toBeNull();
    const posts = fn.mock.calls.filter(([, init]) => init?.method === "POST");
    expect(posts.map(([, init]) => JSON.parse(String(init?.body)))).toEqual([
      { name: "Ops Desk", persona: "ops" },
      { name: "Ops Desk", persona: "ops" },
    ]);
  });
});
