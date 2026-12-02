import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import * as api from "./api";
import { useSuperAssistant } from "./useSuperAssistant";

vi.mock("./api", async () => ({ ...await vi.importActual("./api"), getSuperAssistant: vi.fn(), nameSuperAssistant: vi.fn() }));
afterEach(() => { cleanup(); vi.clearAllMocks(); });
const identity = { id: "sa-" + "a".repeat(32), name: "小知", created_at: 1, updated_at: 1 };
const snapshot = { ok: true as const, authenticated: true, identity, context: "account-a-context" };

it("clears the old identity immediately on account change and ignores a stale response", async () => {
  let late!: (value: api.SuperAssistantSnapshot) => void;
  vi.mocked(api.getSuperAssistant).mockResolvedValueOnce(snapshot).mockImplementationOnce(() => new Promise((resolve) => { late = resolve; }))
    .mockResolvedValueOnce({ ok: true, authenticated: true, identity: null, context: "account-b-context" });
  const { result } = renderHook(() => useSuperAssistant(true));
  await waitFor(() => expect(result.current.snapshot?.identity?.name).toBe("小知"));
  act(() => result.current.retry());
  await waitFor(() => expect(late).toBeDefined());
  act(() => window.dispatchEvent(new Event(api.WALL_CHANGED)));
  expect(result.current.snapshot).toBeNull();
  await waitFor(() => expect(result.current.snapshot?.context).toBe("account-b-context"));
  await act(async () => late(snapshot));
  expect(result.current.snapshot?.identity).toBeNull();
});

it("cannot apply a name response after logout", async () => {
  let finish!: (value: api.SuperAssistantIdentity) => void;
  vi.mocked(api.getSuperAssistant).mockResolvedValue(snapshot);
  vi.mocked(api.nameSuperAssistant).mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  const { result } = renderHook(() => useSuperAssistant(true));
  await waitFor(() => expect(result.current.snapshot).toEqual(snapshot));
  let saving!: Promise<unknown>;
  act(() => { saving = result.current.save("新名字", identity.id).catch((error) => error.message); });
  vi.mocked(api.getSuperAssistant).mockResolvedValue({ ok: true, authenticated: false, identity: null });
  act(() => window.dispatchEvent(new Event(api.WALL_CHANGED)));
  await act(async () => finish({ ...identity, name: "新名字" }));
  expect(await saving).toBe("account_changed");
  await waitFor(() => expect(result.current.snapshot?.authenticated).toBe(false));
  expect(result.current.snapshot?.identity).toBeNull();
});

it("does not fetch or offer naming authority before account access settles", () => {
  const { result } = renderHook(() => useSuperAssistant(false));
  expect(api.getSuperAssistant).not.toHaveBeenCalled();
  expect(result.current.snapshot).toBeNull();
});
