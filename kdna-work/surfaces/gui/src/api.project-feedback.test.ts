import { afterEach, expect, it, vi } from "vitest";
import { importProjectFeedback, pickFolderViaServer } from "./api";
import { chooseFolder } from "./tauri";

afterEach(() => vi.unstubAllGlobals());

it("preserves HTTP-200 business rejection and only sends the selected bytes/root", async () => {
  const refusal = { ok: false, project_id: "pa", rejections: [{ code: "unsupported", detail: "object" }] };
  const fetch = vi.fn(async () => ({ ok: true, json: async () => refusal }) as Response);
  vi.stubGlobal("fetch", fetch);
  vi.stubGlobal("__COWORKER_HTTP__", "http://127.0.0.1:59726");
  const input = { work_root: "/project/deck", feedback_data_b64: "e30=" };
  expect(await importProjectFeedback("pa", input)).toEqual(refusal);
  expect(fetch.mock.calls[0]).toMatchObject(["http://127.0.0.1:59726/v1/projects/pa/feedback", { method: "POST", body: JSON.stringify(input) }]);
});

it("browser picker strict mode distinguishes cancellation from failures; default stays compatible", async () => {
  const fetch = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => ({ ok: false, canceled: true }) });
  vi.stubGlobal("fetch", fetch);
  expect(await pickFolderViaServer(true)).toBeNull();
  fetch.mockResolvedValue({ ok: true, status: 200, json: async () => ({ ok: false, error: "picker unavailable" }) });
  await expect(pickFolderViaServer(true)).rejects.toThrow("picker unavailable");
  expect(await pickFolderViaServer()).toBeNull();
});

it("desktop picker strict mode reports bridge failure and preserves native cancellation", async () => {
  const invoke = vi.fn().mockResolvedValue(null);
  vi.stubGlobal("__TAURI__", { core: { invoke } });
  expect(await chooseFolder(true)).toBeNull();
  invoke.mockRejectedValue(new Error("picker unavailable"));
  await expect(chooseFolder(true)).rejects.toThrow("picker unavailable");
  expect(await chooseFolder()).toBeNull();
  expect(invoke).toHaveBeenCalledWith("pick_folder", undefined);
});
