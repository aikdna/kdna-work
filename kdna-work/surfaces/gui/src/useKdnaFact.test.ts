// The active-judgment fact is fetched ONCE for the app (D6 rev, 2026-09-16): the session-header
// chip, the panel's 判断 view and the first-session guide read the same copy, and the chip must
// stay right while the panel is closed. Contract under test: a definitive answer, an honest
// error that KEEPS the last known record, and a reload that re-reads.
import { afterEach, describe, expect, it, vi } from "vitest";
import { renderHook, waitFor, act } from "@testing-library/react";
import { useKdnaFact } from "./useKdnaFact";
import * as api from "./api";

vi.mock("./api", async () => ({
  ...(await vi.importActual<Record<string, unknown>>("./api")),
  getKdnaActivation: vi.fn(),
}));

const RECORD = {
  path: "/ws/x.kdna",
  name: "代码评审私规",
  asset_id: "kdna:pack:code-review",
  version: "0.2.0",
  digest: null,
  profile: "default",
  state: "active" as const,
  activated_at: "2026-08-07",
  plan_summary: {},
  capsule_summary: {},
};

afterEach(() => vi.clearAllMocks());

describe("useKdnaFact", () => {
  it("does not read behind an account gate and discards a late response when the gate returns", async () => {
    let settle!: (value:any)=>void;
    vi.mocked(api.getKdnaActivation).mockImplementationOnce(()=>new Promise(resolve=>{settle=resolve;}));
    const { result, rerender } = renderHook(({enabled})=>useKdnaFact("S",0,enabled),{initialProps:{enabled:false}});
    expect(api.getKdnaActivation).not.toHaveBeenCalled();
    rerender({enabled:true});
    await waitFor(()=>expect(api.getKdnaActivation).toHaveBeenCalledTimes(1));
    rerender({enabled:false});
    await act(async()=>settle({active_record:RECORD,assets:[]}));
    expect(result.current.fact.record).toBeNull();
  });
  it("reports the active asset the ledger names", async () => {
    vi.mocked(api.getKdnaActivation).mockResolvedValue({ active_record: RECORD, assets: [] } as never);
    const { result } = renderHook(() => useKdnaFact("S", 0));
    expect(result.current.fact.state).toBe("loading");
    await waitFor(() => expect(result.current.fact.state).toBe("ready"));
    expect(result.current.fact.record?.name).toBe("代码评审私规");
  });

  it("treats a disabled or absent record as no active judgment (never as an error)", async () => {
    vi.mocked(api.getKdnaActivation).mockResolvedValue({
      active_record: { ...RECORD, state: "disabled" },
      assets: [],
    } as never);
    const { result } = renderHook(() => useKdnaFact("S", 0));
    await waitFor(() => expect(result.current.fact.state).toBe("ready"));
    expect(result.current.fact.record).toBeNull();
  });

  it("reports a failure honestly and keeps the last known record", async () => {
    vi.mocked(api.getKdnaActivation).mockResolvedValue({ active_record: RECORD, assets: [] } as never);
    const { result } = renderHook(() => useKdnaFact("S", 0));
    await waitFor(() => expect(result.current.fact.record).not.toBeNull());
    vi.mocked(api.getKdnaActivation).mockRejectedValue(new Error("ledger offline"));
    act(() => result.current.reload());
    await waitFor(() => expect(result.current.fact.state).toBe("error"));
    // The chip keeps stating the last fact instead of blanking out.
    expect(result.current.fact.record?.name).toBe("代码评审私规");
  });

  it("re-reads when the refresh tag changes", async () => {
    vi.mocked(api.getKdnaActivation).mockResolvedValue({ active_record: null, assets: [] } as never);
    const { rerender } = renderHook(({ tag }) => useKdnaFact("S", tag), {
      initialProps: { tag: 0 },
    });
    await waitFor(() => expect(api.getKdnaActivation).toHaveBeenCalledTimes(1));
    rerender({ tag: 1 });
    await waitFor(() => expect(api.getKdnaActivation).toHaveBeenCalledTimes(2));
  });
});
