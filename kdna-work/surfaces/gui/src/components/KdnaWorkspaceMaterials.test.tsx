import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { initI18n } from "../i18n";
import { KdnaWorkspace } from "./KdnaWorkspace";

beforeEach(async () => {
  await initI18n().changeLanguage("zh");
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const LONG_MATERIAL =
  "周报先写结果，再补背景；事故未经核验时先写核验状态。每项行动注明责任人。".repeat(160);

describe("KdnaWorkspace materials & pillars integration", () => {
  it("ingests long (>4,000 char) materials with explicit works/research ownership into a persistent studio session", async () => {
    const calls: { url: string; method: string; body?: Record<string, unknown> }[] = [];
    const baseSession = {
      draft_id: "draft-mat-1",
      starting_path: "materials",
      epistemic_mode: "works",
      title: "周报写作判断",
      summary: "",
      domain: "团队协作",
      keywords: [],
      worldview: [],
      value_order: [],
      materials: [],
      sources: [],
      research_authorized: false,
      research_plan: null,
      source_asset: null,
      messages: [],
      pending_question_card: null,
      judgments: [],
      published_asset: null,
      updated_at: "2026-12-03T02:00:00Z",
    };

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const method = (init?.method || "GET").toUpperCase();
        const body =
          typeof init?.body === "string" ? (JSON.parse(init.body) as Record<string, unknown>) : undefined;
        calls.push({ url: String(url), method, body });
        if (String(url).endsWith("/v1/kdna/studio/sessions") && method === "GET") {
          return { ok: true, json: async () => ({ ok: true, sessions: [] }) };
        }
        if (String(url).endsWith("/v1/kdna/studio/sessions") && method === "POST") {
          return { ok: true, json: async () => ({ ok: true, session: baseSession }) };
        }
        if (String(url).endsWith("/v1/kdna/studio/sessions/draft-mat-1/materials")) {
          return {
            ok: true,
            json: async () => ({
              ok: true,
              session: {
                ...baseSession,
                materials: [
                  {
                    material_id: "mat-1",
                    title: "粘贴材料",
                    origin: "paste",
                    ownership: "works",
                    sha256: "sha256:abcd1234",
                    char_count: LONG_MATERIAL.length,
                    chunk_count: 3,
                  },
                ],
              },
            }),
          };
        }
        return { ok: true, json: async () => ({ ok: true, assets: [] }) };
      }),
    );

    render(<KdnaWorkspace active assetRequest={{ key: 1, view: "create" }} />);
    fireEvent.change(await screen.findByTestId("kdna-step1-title"), { target: { value: "周报写作判断" } });
    fireEvent.click(screen.getByTestId("kdna-step1-next"));
    fireEvent.click(screen.getByTestId("kdna-channel-materials"));
    fireEvent.click(screen.getByTestId("kdna-channel-interview"));
    expect(screen.getByTestId("kdna-entry-ownership-works")).toBeTruthy();
    expect(screen.getByTestId("kdna-entry-ownership-research")).toBeTruthy();

    fireEvent.change(screen.getByTestId("kdna-entry-material-extra"), {
      target: { value: LONG_MATERIAL },
    });
    fireEvent.click(screen.getByTestId("kdna-create-submit"));

    await screen.findByTestId("kdna-studio");
    const matCall = calls.find((c) => c.url.endsWith("/materials"));
    expect(matCall?.body).toMatchObject({
      origin: "paste",
      ownership: "works",
      text: LONG_MATERIAL,
    });
  });

  it("removes kdna-studio-preview header noise and renders clean Judgment Asset Library and Notes pillars", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({ ok: true, json: async () => ({ ok: true, assets: [], sessions: [] }) })),
    );

    const { container, rerender } = render(
      <KdnaWorkspace active assetRequest={{ key: 2, view: "manage" }} />,
    );
    await waitFor(() => expect(container.querySelector(".kdna-studio-preview")).toBeNull());
    expect(screen.queryByText("界面预览")).toBeNull();
    expect(await screen.findByTestId("kdna-real-library-section")).toBeTruthy();

    rerender(<KdnaWorkspace active assetRequest={{ key: 3, view: "notes" }} />);
    expect(await screen.findByTestId("kdna-notes-view")).toBeTruthy();
  });

  it("renders decluttered Creation Studio landing with crisp headline, zero subtitle/badge pills, and no redundant bottom 判断库 link", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({ ok: true, json: async () => ({ ok: true, assets: [], sessions: [] }) })),
    );

    const { container } = render(<KdnaWorkspace active assetRequest={{ key: 4, view: "create" }} />);
    await screen.findByTestId("kdna-create-step1");

    expect(container.querySelector(".kdna-page-intro-title")?.textContent).toBe(
      "把你的思考、判断与经验，创作成可复用、可修订的判断文件",
    );
    expect(container.querySelector(".kdna-page-intro-description")).toBeNull();
    expect(container.querySelectorAll(".kdna-start-card-badge")).toHaveLength(0);
    expect(screen.queryByTestId("kdna-browse")).toBeNull();
  });
});
