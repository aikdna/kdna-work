import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { GoalsView } from "./GoalsView";
import i18n, { initI18n } from "../i18n";
import { setAssistantContext } from "../api";

initI18n(); // zh default so t() resolves real strings

// W10.2 task card. The empty state is part of the truth the card must tell:
// an empty store renders as empty — never masked by a stale cache. Two shapes
// are Owner-mandated: (1) zero goals + zero subagents; (2) goals but zero
// subagents.

function stubFetch(goals: any[], subagents: any[]) {
  const fn = vi.fn(async (url: string) => {
    const u = String(url);
    if (u.includes("/v1/kdna/goals")) {
      return { ok: true, json: async () => ({ ok: true, goals }) } as Response;
    }
    if (u.includes("/v1/kdna/subagents")) {
      return { ok: true, json: async () => ({ ok: true, subagents }) } as Response;
    }
    return { ok: true, json: async () => ({}) } as Response;
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}

// Action-surface stub: records the write calls (method + parsed body) so the
// tests can assert confirmed:true actually rode the request.
function stubFetchWithActions(goals: any[], subagents: any[]) {
  const calls: { url: string; method: string; body: any }[] = [];
  const fn = vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    const method = (init?.method || "GET").toUpperCase();
    if (method === "POST") {
      calls.push({ url: u, method, body: JSON.parse(String(init?.body || "{}")) });
      return { ok: true, json: async () => ({ ok: true }) } as Response;
    }
    if (u.includes("/v1/kdna/goals")) {
      return { ok: true, json: async () => ({ ok: true, goals }) } as Response;
    }
    if (u.includes("/v1/kdna/subagents")) {
      return { ok: true, json: async () => ({ ok: true, subagents }) } as Response;
    }
    return { ok: true, json: async () => ({}) } as Response;
  });
  vi.stubGlobal("fetch", fn);
  return { fn, calls };
}

afterEach(() => {
  cleanup();
  setAssistantContext("");
  vi.unstubAllGlobals();
});

describe("GoalsView session scope and refused actions", () => {
  it("carries the same session to list/detail/action and shows refusal", async () => {
    const calls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      const u = new URL(String(url)); calls.push(u.pathname + u.search);
      if (init?.method === "POST") return {ok:true, json:async()=>({ok:false,error:"paused write refused"})} as Response;
      return {ok:true,json:async()=>u.pathname.endsWith("/goal-active")
        ? {ok:true,goal:{...ACTIVE_GOAL, contract:{}, timeline:[]}}
        : {ok:true, goals:[ACTIVE_GOAL], subagents:[]}} as Response;
    }));
    render(<GoalsView sessionId="session-a" />);
    await waitFor(()=>expect(screen.getByText("暂停")).toBeTruthy());
    fireEvent.click(screen.getByText(ACTIVE_GOAL.title));
    await waitFor(()=>expect(calls.some(c=>c.includes("/goal-active?"))).toBe(true));
    fireEvent.click(screen.getByText("暂停"));
    await waitFor(()=>expect(screen.getByTestId("goals-action-error")).toBeTruthy());
    expect(calls.every(c=>c.endsWith("?session_id=session-a"))).toBe(true);
    expect(screen.getByText("暂停")).toBeTruthy();
  });

  it("a late former-session list cannot replace the new session's goals", async () => {
    let release!: (response: Response)=>void;
    vi.stubGlobal("fetch", vi.fn(async (url:string)=>{
      const u = new URL(String(url));
      if(u.pathname.endsWith("goals") && u.searchParams.get("session_id")==="old")
        return new Promise<Response>(r=>{release=r;});
      return {ok:true,json:async()=>({ok:true,goals:[GOAL2],subagents:[]})} as Response;
    }));
    const view=render(<GoalsView sessionId="old" />);
    await waitFor(()=>expect(release).toBeTruthy());
    view.rerender(<GoalsView sessionId="new" />);
    await waitFor(()=>expect(screen.getByText(GOAL2.title)).toBeTruthy());
    release({ok:true,json:async()=>({ok:true,goals:[GOAL]})} as Response);
    await new Promise(r=>setTimeout(r,0));
    expect(screen.queryByText(GOAL.title)).toBeNull();
  });

  it("an unavailable scope is an error, never a fake empty list", async () => {
    vi.stubGlobal("fetch",vi.fn(async()=>({ok:false,status:403,json:async()=>({ok:false,detail:"goal-private-session-unavailable"})} as Response)));
    render(<GoalsView sessionId="private" />);
    await waitFor(()=>expect(screen.getByTestId("goals-error-goals")).toBeTruthy());
    expect(screen.queryByTestId("goals-empty-all")).toBeNull();
  });
});

const GOAL = {
  goal_id: "goal-1",
  title: "为计算器添加 add",
  state: "DONE",
  iteration: 1,
  paused: false,
  updated_at: "2026-08-05T00:00:00Z",
};

const SUB = {
  subagent_id: "sub-1",
  kind: "task",
  goal_id: "goal-1",
  state: "COMPLETED",
  verdict: "ACCEPTED",
  model: "gpt-5.6-sol",
  tool_calls: 2,
  budget: { max_rounds: 10, max_tool_calls: 50 },
  updated_at: "2026-08-05T00:00:00Z",
};

const GOAL2 = {
  goal_id: "goal-2",
  title: "第二个目标",
  state: "PLAN",
  iteration: 0,
  paused: false,
  updated_at: "2026-08-05T00:00:00Z",
};

describe("GoalsView empty states (Owner-mandated)", () => {
  it("renders the all-empty state for zero goals + zero subagents", async () => {
    stubFetch([], []);
    render(<GoalsView />);
    await waitFor(() => {
      expect(screen.getByTestId("goals-empty-all")).toBeTruthy();
    });
    // the list sections are NOT rendered over the empty state
    expect(screen.queryByTestId("goals-empty-goals")).toBeNull();
    expect(screen.queryByTestId("goals-empty-subagents")).toBeNull();
  });

  it("renders goals + an honest empty-subagents section when there are goals but no subagents", async () => {
    stubFetch([GOAL], []);
    render(<GoalsView />);
    await waitFor(() => {
      expect(screen.getByText("为计算器添加 add")).toBeTruthy();
    });
    expect(screen.getByTestId("goals-empty-subagents")).toBeTruthy();
    expect(screen.queryByTestId("goals-empty-all")).toBeNull();
  });

  it("renders an honest empty-goals section when there are subagents but no goals", async () => {
    stubFetch([], [SUB]);
    render(<GoalsView />);
    await waitFor(() => {
      expect(screen.getByText("sub-1")).toBeTruthy();
    });
    expect(screen.getByTestId("goals-empty-goals")).toBeTruthy();
    expect(screen.queryByTestId("goals-empty-all")).toBeNull();
  });
});

describe("GoalsView task cards show the real store state", () => {
  it("renders goal state/iteration and subagent verdict + budget burn", async () => {
    stubFetch([GOAL], [SUB]);
    render(<GoalsView />);
    await waitFor(() => {
      expect(screen.getByText("为计算器添加 add")).toBeTruthy();
    });
    // goal row: state badge + iteration
    expect(within(screen.getByRole("button", {name:/为计算器添加 add/})).getByText(i18n.t("goals.state.DONE"))).toBeTruthy();
    // subagent row: id, verdict badge, model, goal back-link
    expect(screen.getByText("sub-1")).toBeTruthy();
    expect(screen.getByText(`${i18n.t("goals.verdict")}: ${i18n.t("goals.state.ACCEPTED")}`)).toBeTruthy();
    // budget burn bar: 2/50 tool calls
    await waitFor(() => {
      expect(screen.getByText("2/50")).toBeTruthy();
    });
  });
});

// --------------------------------------------------------------------------- //
// W10.3 action surface: pause/resume/cancel, all carrying confirmed:true;
// cancel double-confirms (UI popup) because it is an irreversible terminal
// write — Owner 硬要求.
// --------------------------------------------------------------------------- //

const ACTIVE_GOAL = { ...GOAL, goal_id: "goal-active", state: "PLAN", paused: false };
const RUNNING_SUB = { ...SUB, subagent_id: "sub-run", state: "RUNNING", verdict: null };

describe("GoalsView W10.3 action surface", () => {
  it("shows pause+cancel on an active goal, sends confirmed:true", async () => {
    const { calls } = stubFetchWithActions([ACTIVE_GOAL], []);
    render(<GoalsView />);
    await waitFor(() => expect(screen.getByText("暂停")).toBeTruthy());
    expect(screen.getByText("取消")).toBeTruthy();

    fireEvent.click(screen.getByText("暂停"));
    await waitFor(() => {
      const pause = calls.find((c) => c.url.includes("/pause"));
      expect(pause).toBeTruthy();
      expect(pause!.body.confirmed).toBe(true);
    });
  });

  it("shows resume instead of pause when the goal is paused", async () => {
    stubFetchWithActions([{ ...ACTIVE_GOAL, paused: true }], []);
    render(<GoalsView />);
    await waitFor(() => expect(screen.getByText("恢复")).toBeTruthy());
    expect(screen.queryByText("暂停")).toBeNull();
  });

  it("hides actions on a terminal goal", async () => {
    stubFetchWithActions([GOAL], []); // GOAL is DONE
    render(<GoalsView />);
    await waitFor(() => expect(screen.getByText("为计算器添加 add")).toBeTruthy());
    expect(screen.queryByText("暂停")).toBeNull();
    expect(screen.queryByText("取消")).toBeNull();
  });

  it("goal cancel requires inline double confirmation (declined → no request)", async () => {
    const { calls } = stubFetchWithActions([ACTIVE_GOAL], []);
    render(<GoalsView />);
    await waitFor(() => expect(screen.getByText("取消")).toBeTruthy());

    fireEvent.click(screen.getByText("取消"));
    expect(screen.getByTestId("goal-cancel-confirm-goal-active")).toBeTruthy();
    fireEvent.click(screen.getByTestId("goal-cancel-confirm-no-goal-active"));
    expect(screen.queryByTestId("goal-cancel-confirm-goal-active")).toBeNull();
    // declined → NO cancel request was sent
    expect(calls.find((c) => c.url.includes("/cancel"))).toBeUndefined();
  });

  it("goal cancel inline double-confirm accepted → POST /cancel with confirmed:true", async () => {
    const { calls } = stubFetchWithActions([ACTIVE_GOAL], []);
    render(<GoalsView />);
    await waitFor(() => expect(screen.getByText("取消")).toBeTruthy());

    fireEvent.click(screen.getByText("取消"));
    fireEvent.click(screen.getByTestId("goal-cancel-confirm-yes-goal-active"));
    await waitFor(() => {
      const cancel = calls.find((c) => c.url.includes("/goals/") && c.url.includes("/cancel"));
      expect(cancel).toBeTruthy();
      expect(cancel!.body.confirmed).toBe(true);
    });
  });

  it("running subagent shows cancel; inline double-confirm gates the request", async () => {
    const { calls } = stubFetchWithActions([], [RUNNING_SUB]);
    render(<GoalsView />);
    await waitFor(() => expect(screen.getByText("sub-run")).toBeTruthy());

    fireEvent.click(screen.getByText("取消"));
    expect(screen.getByTestId("subagent-cancel-confirm-sub-run")).toBeTruthy();
    fireEvent.click(screen.getByTestId("subagent-cancel-confirm-yes-sub-run"));
    await waitFor(() => {
      const cancel = calls.find((c) => c.url.includes("/subagents/") && c.url.includes("/cancel"));
      expect(cancel).toBeTruthy();
      expect(cancel!.body.confirmed).toBe(true);
    });
  });

  it("terminal subagent shows no cancel button", async () => {
    stubFetchWithActions([], [SUB]); // SUB is COMPLETED
    render(<GoalsView />);
    await waitFor(() => expect(screen.getByText("sub-1")).toBeTruthy());
    expect(screen.queryByText("取消")).toBeNull();
  });
});

// --------------------------------------------------------------------------- //
// W10.4 strategic discipline telemetry: waste_suspect lamp + parking_lot
// (shelved-but-visible work with dwell time — Owner 硬要求 2 的可视化)
// --------------------------------------------------------------------------- //

const WASTE_GOAL = {
  ...GOAL,
  goal_id: "goal-waste",
  state: "PLAN",
  waste_suspect: true,
  parked_count: 2,
};

describe("GoalsView W10.4 strategic-discipline telemetry", () => {
  it("shows the waste_suspect lamp and parking-lot count on the goal row", async () => {
    stubFetch([WASTE_GOAL], []);
    render(<GoalsView />);
    await waitFor(() => expect(screen.getByText("为计算器添加 add")).toBeTruthy());
    expect(screen.getByText("疑似浪费")).toBeTruthy(); // waste_suspect badge
    expect(screen.getByText("搁置清单: 2")).toBeTruthy(); // parked_count
  });

  it("shows parking-lot entries with dwell time and exit status in the detail", async () => {
    const full = {
      ...WASTE_GOAL,
      contract: { desired_end_state: "done", verification_evidence: "check" },
      budget: { max_rounds: 6, max_tool_calls: 200 },
      usage: { rounds: 1, tool_calls: 3, tokens: { input: 100, output: 40, cache_read: 0, cache_write: 0 } },
      flags: { waste_suspect: true },
      blocked_improvement_attempts: 2,
      timeline: [],
      parking_lot: [
        {
          item_id: "park-1",
          item: "重构 add 更优雅",
          source: "review",
          reason: "验收已满足，不执行",
          parked_at: new Date(Date.now() - 60 * 60000).toISOString(),
          status: "parked",
          destination: null,
          archived_at: null,
        },
        {
          item_id: "park-2",
          item: "补注释",
          source: "review",
          reason: "不服务验收",
          parked_at: new Date(Date.now() - 720 * 60000).toISOString(),
          status: "consumed",
          destination: "goal-add-refactor",
          archived_at: null,
        },
      ],
    };
    const { fn } = stubFetchWithActions([WASTE_GOAL], []);
    // goalGet returns the full record
    fn.mockImplementation(async (url: string) => {
      const u = String(url);
      if (u.includes("/v1/kdna/goals/goal-waste")) {
        return { ok: true, json: async () => ({ ok: true, goal: full }) } as Response;
      }
      if (u.includes("/v1/kdna/goals")) {
        return { ok: true, json: async () => ({ ok: true, goals: [WASTE_GOAL] }) } as Response;
      }
      if (u.includes("/v1/kdna/subagents")) {
        return { ok: true, json: async () => ({ ok: true, subagents: [] }) } as Response;
      }
      return { ok: true, json: async () => ({}) } as Response;
    });
    render(<GoalsView />);
    await waitFor(() => expect(screen.getByText("为计算器添加 add")).toBeTruthy());
    fireEvent.click(screen.getByText("为计算器添加 add"));

    await waitFor(() => expect(screen.getByText("重构 add 更优雅")).toBeTruthy());
    expect(screen.getByText("已搁置")).toBeTruthy(); // status badge
    expect(screen.getByText("已采用")).toBeTruthy(); // exit-1 status badge
    expect(screen.getByText(/1h/)).toBeTruthy(); // dwell time for park-1
    expect(screen.getByText(/→ goal-add-refactor/)).toBeTruthy(); // destination recorded
    // cost + blocked attempts telemetry (tokens 100+40 = 140)
    expect(screen.getByText(/tokens 140/)).toBeTruthy();
    expect(screen.getByText(/被拦下的改进: 2/)).toBeTruthy();
  });
});

// --------------------------------------------------------------------------- //
// W10.5 flywheel: recommendation adoption rate display
// --------------------------------------------------------------------------- //

describe("GoalsView W10.5 adoption-rate telemetry", () => {
  it("shows the aggregate adoption rate and per-goal counts", async () => {
    const ADOPTED = { ...GOAL, goal_id: "goal-adopt", state: "DONE", recommended_count: 4, adopted_count: 3 };
    const PARTIAL = { ...GOAL, goal_id: "goal-part", state: "DONE", recommended_count: 2, adopted_count: 1 };
    stubFetch([ADOPTED, PARTIAL], []);
    render(<GoalsView />);
    await waitFor(() => expect(screen.getByText("推荐采纳率: 4/6 (67%)")).toBeTruthy());
    // per-goal counts (4/4 → 3 adopted, 2/2 → 1 adopted)
    expect(screen.getByText("推荐采纳: 3/4")).toBeTruthy();
    expect(screen.getByText("推荐采纳: 1/2")).toBeTruthy();
  });

  it("hides the adoption line when nothing was recommended", async () => {
    const NO_REC = { ...GOAL, goal_id: "goal-norec", state: "DRAFT", recommended_count: 0, adopted_count: 0 };
    stubFetch([NO_REC], []);
    render(<GoalsView />);
    await waitFor(() => expect(screen.getByText("为计算器添加 add")).toBeTruthy());
    expect(screen.queryByText(/推荐采纳率/)).toBeNull();
  });
});

// --------------------------------------------------------------------------- //
// AsyncState migration: honest three-piece states. A failed fetch renders an
// error with retry — NEVER a fake empty; the first fetch shows loading.
// --------------------------------------------------------------------------- //

describe("GoalsView honest async states (AsyncState migration)", () => {
  it("shows loading notes before the first fetch settles — never a premature empty", () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {}))); // never settles
    render(<GoalsView />);
    expect(screen.getByTestId("goals-loading-goals")).toBeTruthy();
    expect(screen.getByTestId("goals-loading-subagents")).toBeTruthy();
    expect(screen.queryByTestId("goals-empty-all")).toBeNull();
    expect(screen.queryByTestId("goals-empty-goals")).toBeNull();
  });

  it("a failed initial fetch renders error notes with retry, never a fake empty", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new Error("backend down");
      }),
    );
    render(<GoalsView />);
    await waitFor(() => {
      expect(screen.getByTestId("goals-error-goals")).toBeTruthy();
      expect(screen.getByTestId("goals-error-subagents")).toBeTruthy();
    });
    expect(screen.queryByTestId("goals-empty-all")).toBeNull();
    expect(screen.queryByTestId("goals-empty-goals")).toBeNull();
    expect(screen.queryByTestId("goals-empty-subagents")).toBeNull();
  });

  it("retry re-runs the same loader and lands on real data", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new Error("backend down");
      }),
    );
    render(<GoalsView />);
    await waitFor(() => expect(screen.getByTestId("goals-error-goals")).toBeTruthy());

    stubFetch([GOAL], []); // the backend recovers
    fireEvent.click(screen.getByTestId("goals-error-goals-retry"));
    await waitFor(() => {
      expect(screen.getByText("为计算器添加 add")).toBeTruthy();
    });
    expect(screen.queryByTestId("goals-error-goals")).toBeNull();
  });
});

describe("GoalsView WS-incremental refresh (perf §9.8)", () => {
  it("refetches the list when GOALS_CHANGED fires instead of polling", async () => {
    // The stub records every GET so the test can assert the refetch happened on
    // the broadcast — and that no interval-driven poll is running underneath.
    const fn = stubFetch([GOAL], [SUB]);
    render(<GoalsView />);
    await waitFor(() => expect(screen.getByText("为计算器添加 add")).toBeTruthy());
    const afterMount = fn.mock.calls.filter((c) => String(c[0]).includes("/v1/kdna/goals")).length;

    // The backend wrote (advance/pause/…) and broadcast → the app re-dispatches
    // the local event; the view refetches exactly then.
    window.dispatchEvent(new CustomEvent("coworker:goals-changed"));
    await waitFor(() => {
      const calls = fn.mock.calls.filter((c) => String(c[0]).includes("/v1/kdna/goals"));
      expect(calls.length).toBeGreaterThan(afterMount);
    });

    // The list reflects a new goal that only appeared after the broadcast.
    stubFetch([GOAL2, GOAL], [SUB]);
    window.dispatchEvent(new CustomEvent("coworker:goals-changed"));
    await waitFor(() => expect(screen.getByText("第二个目标")).toBeTruthy());
  });
});


it("shows readable phases while keeping budget exhaustion distinct from completion and preserving unknown states", async () => {
  stubFetch([
    {...GOAL2, goal_id:"planning", state:"PLAN"},
    {...GOAL2, goal_id:"budget", title:"预算目标", state:"EXHAUSTED"},
    {...GOAL2, goal_id:"unknown", title:"新状态目标", state:"FUTURE_PHASE"},
  ], [{...SUB, state:"SPAWNED"}]);
  render(<GoalsView/>);
  expect(await screen.findByText("规划中")).toBeTruthy();
  expect(screen.getByText("预算已用尽")).toBeTruthy();
  expect(screen.getByText("已安排")).toBeTruthy();
  expect(screen.getByText("FUTURE_PHASE")).toBeTruthy();
  expect(screen.queryByText("PLAN")).toBeNull();
  expect(screen.queryByText("EXHAUSTED")).toBeNull();
  expect(screen.queryByText("已完成")).toBeNull();
});
