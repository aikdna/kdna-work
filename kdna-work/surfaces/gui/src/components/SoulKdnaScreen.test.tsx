import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import i18n, { initI18n } from "../i18n";
import { SoulKdnaScreen } from "./SoulKdnaScreen";
import type { SoulStatus } from "../api/soulMemoryNotes";

initI18n();

const BASE_SOUL_STATUS: SoulStatus = {
  ok: true,
  initialized: true,
  asset_id: "aikdna-soul-9f2a1c04",
  version: "1.0.2",
  topic_count: 1,
  judgment_count: 1,
  pending_candidate_count: 2,
  auto_extract: true,
  encrypted: true,
  key_fingerprint: "fp:a1b2c3d4e5f6",
  has_soul_file: true,
  topics: [
    {
      id: "topic-1",
      question: "面对不确定方案时如何做取舍？",
      created_at: "2026-12-01T08:00:00Z",
      updated_at: "2026-12-02T09:00:00Z",
      judgments: [
        {
          id: "judg-1",
          statement: "优先选可逆、能快速用真实反馈证伪的小步方案。",
          applies_when: "多条路径信息不完备时",
          boundary: "涉及不可逆安全或合规红线除外",
          rationale: "减少沉默成本，保持迭代弹性",
          source_quote: "能先小步验证的就别一次性押注",
          confirmed_at: "2026-12-02T09:00:00Z",
        },
      ],
    },
  ],
  candidates: [
    {
      id: "cand-1",
      target_topic_id: null,
      proposed_question: "评审他人交付物时先看什么？",
      proposed_statement: "先核对结论是否可复现，再讨论措辞风格。",
      proposed_applies_when: "审阅技术方案或调研报告时",
      proposed_boundary: "纯品牌文案初稿除外",
      source_quote: "先别纠结用词，数据口径得先站得住",
      source_label: "来自对话 · 周会复盘",
      created_at: "2026-12-03T01:00:00Z",
    },
    {
      id: "cand-2",
      target_topic_id: "topic-1",
      proposed_question: "面对不确定方案时如何做取舍？",
      proposed_statement: "若两方案成本接近，选能复用既有基础设施的那个。",
      source_label: "来自碎片记录",
      created_at: "2026-12-03T01:10:00Z",
    },
  ],
  export_receipts: [
    {
      id: "exp-001",
      exported_at: "2026-12-02T10:00:00Z",
      filename: "soul-fork-1.0.1.kdna",
      sha256: "sha256:1111222233334444",
      verified: true,
      version: "1.0.1",
      asset_id: "aikdna-soul-9f2a1c04",
    },
  ],
};

function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: new Headers({ "content-type": "application/json" }),
    text: async () => JSON.stringify(body),
    json: async () => body,
  } as Response;
}

beforeEach(async () => {
  await i18n.changeLanguage("zh");
  delete (globalThis as Record<string, unknown>).__TAURI__;
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  delete (globalThis as Record<string, unknown>).__TAURI__;
});

describe("SoulKdnaScreen Cognitive Mirror", () => {
  it("renders read-only Cognitive Mirror with zero manual creation inputs, 1-tap confirm/ignore, and confirmation-gated revoke", async () => {
    let currentStatus = structuredClone(BASE_SOUL_STATUS);
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      const method = (init?.method || "GET").toUpperCase();
      if (url.endsWith("/v1/soul/status") && method === "GET") {
        return jsonResponse(currentStatus);
      }
      if (url.includes("/v1/soul/candidates/cand-1/confirm") && method === "POST") {
        currentStatus = {
          ...currentStatus,
          version: "1.0.3",
          topic_count: 2,
          judgment_count: 2,
          pending_candidate_count: 1,
          candidates: currentStatus.candidates.filter((c) => c.id !== "cand-1"),
          topics: [
            ...currentStatus.topics,
            {
              id: "topic-2",
              question: "评审他人交付物时先看什么？",
              created_at: "2026-12-03T02:00:00Z",
              updated_at: "2026-12-03T02:00:00Z",
              judgments: [
                {
                  id: "judg-2",
                  statement: "先核对结论是否可复现，再讨论措辞风格。",
                  applies_when: "审阅技术方案或调研报告时",
                  boundary: "纯品牌文案初稿除外",
                  rationale: null,
                  source_quote: "先别纠结用词，数据口径得先站得住",
                  confirmed_at: "2026-12-03T02:00:00Z",
                },
              ],
            },
          ],
        };
        return jsonResponse({ ok: true, status: currentStatus });
      }
      if (url.includes("/v1/soul/candidates/cand-2/ignore") && method === "POST") {
        currentStatus = {
          ...currentStatus,
          pending_candidate_count: 0,
          candidates: [],
        };
        return jsonResponse({ ok: true, ignored_id: "cand-2", status: currentStatus });
      }
      if (url.includes("/v1/soul/judgments/judg-1") && method === "DELETE") {
        currentStatus = {
          ...currentStatus,
          judgment_count: 1,
          topics: currentStatus.topics.map((t) =>
            t.id === "topic-1" ? { ...t, judgments: [] } : t,
          ),
        };
        return jsonResponse({ ok: true, status: currentStatus });
      }
      if (url.includes("/v1/soul/topics/topic-1") && method === "DELETE") {
        currentStatus = {
          ...currentStatus,
          topic_count: 1,
          topics: currentStatus.topics.filter((t) => t.id !== "topic-1"),
        };
        return jsonResponse({ ok: true, status: currentStatus });
      }
      if (url.endsWith("/v1/soul/raw-read") && method === "GET") {
        return jsonResponse({
          ok: true,
          bytes_b64: btoa("KDNA_SOUL_BYTES"),
          filename: "soul.kdna",
          sha256: "sha256:abcdef",
        });
      }
      return jsonResponse({ ok: true });
    });
    vi.stubGlobal("fetch", fetchMock);

    const onOpenInReader = vi.fn();
    const onBack = vi.fn();
    const onOpenLocalKdna = vi.fn();
    render(
      <SoulKdnaScreen
        active
        onBack={onBack}
        onOpenInReader={onOpenInReader}
        onOpenLocalKdna={onOpenLocalKdna}
      />,
    );

    // Unified 48px topbar & Hero render version badge, encrypted badge, and ZERO Book #1 jargon
    expect(await screen.findByTestId("soul-version-badge")).toBeTruthy();
    expect(screen.getByTestId("soul-version-badge").textContent).toBe("v1.0.2");
    expect(screen.getByTestId("soul-encrypted-badge").textContent).toContain("已加密");
    expect(screen.getByTestId("soul-topbar")).toBeTruthy();
    expect(screen.getByTestId("soul-topbar-title").textContent).toContain("灵魂 KDNA");
    expect(screen.getByTestId("soul-topbar-version").textContent).toBe("v1.0.2");
    expect(screen.getByTestId("soul-topbar-badge").textContent).toContain("已加密");
    fireEvent.click(screen.getByTestId("soul-open-local-kdna"));
    expect(onOpenLocalKdna).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByTestId("soul-back-btn"));
    expect(onBack).toHaveBeenCalledTimes(1);

    // STRICT COGNITIVE MIRROR INVARIANT: ZERO manual creation forms/inputs/textareas AND ZERO Book #1 jargon!
    const root = screen.getByTestId("soul-kdna-screen");
    expect(root.querySelectorAll("input, textarea, form").length).toBe(0);
    expect(root.textContent).not.toContain("Book #1");

    // 1-tap Confirm candidate (no editing popup)
    const confirmBtns = screen.getAllByTestId("soul-candidate-confirm");
    expect(confirmBtns).toHaveLength(2);
    fireEvent.click(confirmBtns[0]);
    await waitFor(() => expect(screen.getByTestId("soul-version-badge").textContent).toBe("v1.0.3"));
    expect(screen.getAllByTestId("soul-topic-room")).toHaveLength(2);

    // 1-tap Ignore remaining candidate
    fireEvent.click(screen.getByTestId("soul-candidate-ignore"));
    await screen.findByTestId("soul-candidates-empty");

    // Confirmation-gated Revoke judgment
    fireEvent.click(screen.getAllByTestId("soul-judgment-delete-trigger")[0]);
    expect(screen.getByTestId("soul-confirm-dialog")).toBeTruthy();
    expect(fetchMock.mock.calls.some(([u, init]) => String(u).includes("/judgments/judg-1") && init?.method === "DELETE")).toBe(false);
    fireEvent.click(screen.getByTestId("soul-confirm-delete-btn"));
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([u, init]) => String(u).includes("/judgments/judg-1") && init?.method === "DELETE")).toBe(true),
    );

    // Confirmation-gated Remove topic
    fireEvent.click(screen.getAllByTestId("soul-topic-delete-trigger")[0]);
    expect(screen.getByTestId("soul-confirm-dialog")).toBeTruthy();
    fireEvent.click(screen.getByTestId("soul-confirm-delete-btn"));
    await waitFor(() => expect(screen.getAllByTestId("soul-topic-room")).toHaveLength(1));

    // Open live soul.kdna in Embedded Reader
    fireEvent.click(screen.getByTestId("soul-open-reader-btn"));
    await waitFor(() => expect(onOpenInReader).toHaveBeenCalledTimes(1));
    const opened = onOpenInReader.mock.calls[0][0];
    expect(opened.kind).toBe("bytes");
    expect(opened.fileName).toBe("soul.kdna");
    expect(opened.bytes.byteLength).toBeGreaterThan(0);
  });

  it("enforces strict 3-step Biometric Authenticated Fork Export and handles OS auth + local passphrase fallback", async () => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      const method = (init?.method || "GET").toUpperCase();
      if (url.endsWith("/v1/soul/status")) return jsonResponse(BASE_SOUL_STATUS);
      if (url.endsWith("/v1/soul/settings") && method === "PATCH") {
        return jsonResponse({
          ok: true,
          auto_extract: false,
          status: { ...BASE_SOUL_STATUS, auto_extract: false },
        });
      }
      if (url.endsWith("/v1/soul/fork-export") && method === "POST") {
        const body = JSON.parse(String(init?.body || "{}"));
        return jsonResponse({
          ok: true,
          bytes_b64: btoa("FORK_CONTAINER_060"),
          filename: "soul-fork-1.0.2.kdna",
          sha256: "sha256:deadbeef",
          verified: true,
          readback_verified: true,
          receipt: {
            id: body.os_auth_receipt ? "exp-bio-1" : "exp-fallback-1",
            exported_at: "2026-12-03T03:00:00Z",
            filename: "soul-fork-1.0.2.kdna",
            sha256: "sha256:deadbeef",
            verified: true,
            version: "1.0.2",
          },
        });
      }
      return jsonResponse({ ok: true });
    });
    vi.stubGlobal("fetch", fetchMock);
    const createObjectUrl = vi.fn(() => "blob:mock-fork");
    const revokeObjectUrl = vi.fn();
    vi.stubGlobal("URL", { ...URL, createObjectURL: createObjectUrl, revokeObjectURL: revokeObjectUrl });

    // Mock Tauri OS biometric auth succeeding
    (globalThis as Record<string, unknown>).__TAURI__ = {
      core: {
        invoke: vi.fn(async (cmd: string) => {
          if (cmd === "authenticate_os_user") {
            return {
              authenticated: true,
              receipt: "os-auth-receipt-xyz",
              method: "biometric",
              fallback_required: false,
            };
          }
          if (cmd === "save_kdna_original") {
            return { saved: true, cancelled: false, writtenBytes: 18, fileName: "soul-fork-1.0.2.kdna", handoff: "dialog" };
          }
          return null;
        }),
      },
    };

    render(<SoulKdnaScreen active />);
    await screen.findByTestId("soul-hero-card");

    // Overflow menu -> toggle auto-extract & inspect tech info
    fireEvent.click(screen.getByTestId("soul-overflow-btn"));
    fireEvent.click(screen.getByTestId("soul-toggle-auto-extract"));
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([u, init]) => String(u).endsWith("/v1/soul/settings") && init?.method === "PATCH")).toBe(true),
    );

    fireEvent.click(screen.getByTestId("soul-overflow-btn"));
    fireEvent.click(screen.getByTestId("soul-menu-tech-info"));
    expect(screen.getByTestId("soul-key-fingerprint").textContent).toBe("fp:a1b2c3d4e5f6");
    expect(screen.getAllByTestId("soul-export-receipt-row")).toHaveLength(1);
    fireEvent.click(screen.getByText("关闭"));

    // Overflow menu -> Fork Export 3-step flow
    fireEvent.click(screen.getByTestId("soul-overflow-btn"));
    fireEvent.click(screen.getByTestId("soul-menu-fork-export"));
    expect(screen.getByTestId("soul-fork-step-1")).toBeTruthy();

    // Step 1 gates on risk ack + >=8 char matching passphrase
    const step1Next = screen.getByTestId("soul-fork-step1-next") as HTMLButtonElement;
    expect(step1Next.disabled).toBe(true);
    fireEvent.click(screen.getByTestId("soul-fork-risk-checkbox"));
    fireEvent.change(screen.getByTestId("soul-fork-passphrase"), { target: { value: "short" } });
    fireEvent.change(screen.getByTestId("soul-fork-passphrase-confirm"), { target: { value: "short" } });
    expect(step1Next.disabled).toBe(true);

    fireEvent.change(screen.getByTestId("soul-fork-passphrase"), { target: { value: "strong-fork-pass-123" } });
    fireEvent.change(screen.getByTestId("soul-fork-passphrase-confirm"), { target: { value: "strong-fork-pass-123" } });
    expect(step1Next.disabled).toBe(false);
    fireEvent.click(step1Next);

    // Step 2 shows explicit "本机私钥绝不导出" guarantee
    expect(screen.getByTestId("soul-fork-step-2")).toBeTruthy();
    expect(screen.getByTestId("soul-fork-private-key-notice").textContent).toContain("本机私钥绝不导出");
    fireEvent.click(screen.getByTestId("soul-fork-step2-next"));

    // Step 3 calls OS biometric auth -> fork-export -> shows verified receipt
    expect(screen.getByTestId("soul-fork-step-3")).toBeTruthy();
    fireEvent.click(screen.getByTestId("soul-fork-auth-btn"));
    await screen.findByTestId("soul-fork-verified-badge");
    expect(screen.getByTestId("soul-fork-receipt").textContent).toContain("sha256:deadbeef");
    expect(screen.getByTestId("soul-fork-receipt").textContent).toContain("exp-bio-1");
    fireEvent.click(screen.getByTestId("soul-fork-done-btn"));

    // Now test browser/headless fallback (no __TAURI__ -> local passphrase fallback)
    delete (globalThis as Record<string, unknown>).__TAURI__;
    fireEvent.click(screen.getByTestId("soul-overflow-btn"));
    fireEvent.click(screen.getByTestId("soul-menu-fork-export"));
    fireEvent.click(screen.getByTestId("soul-fork-risk-checkbox"));
    fireEvent.change(screen.getByTestId("soul-fork-passphrase"), { target: { value: "another-pass-999" } });
    fireEvent.change(screen.getByTestId("soul-fork-passphrase-confirm"), { target: { value: "another-pass-999" } });
    fireEvent.click(screen.getByTestId("soul-fork-step1-next"));
    fireEvent.click(screen.getByTestId("soul-fork-step2-next"));
    fireEvent.click(screen.getByTestId("soul-fork-auth-btn"));

    const fallbackInput = await screen.findByTestId("soul-fork-local-passphrase");
    fireEvent.change(fallbackInput, { target: { value: "my-local-unlock" } });
    fireEvent.click(screen.getByTestId("soul-fork-fallback-submit"));
    await screen.findByTestId("soul-fork-verified-badge");
    expect(screen.getByTestId("soul-fork-receipt").textContent).toContain("exp-fallback-1");
  });

  it("supports bootstrapping uninitialized Soul KDNA cleanly", async () => {
    let initialized = false;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url.endsWith("/v1/soul/bootstrap") && init?.method === "POST") {
          initialized = true;
          return jsonResponse({ ok: true, bootstrapped: true, status: { ...BASE_SOUL_STATUS, topics: [], candidates: [], topic_count: 0, judgment_count: 0, pending_candidate_count: 0 } });
        }
        return jsonResponse({
          ...BASE_SOUL_STATUS,
          initialized,
          topics: [],
          candidates: [],
          topic_count: 0,
          judgment_count: 0,
          pending_candidate_count: 0,
        });
      }),
    );

    render(<SoulKdnaScreen active />);
    const bootBtn = await screen.findByTestId("soul-bootstrap-btn");
    fireEvent.click(bootBtn);
    await screen.findByTestId("soul-version-badge");
  });
});
