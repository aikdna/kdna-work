import { afterEach, describe, expect, it, vi } from "vitest";
import { libraryAuthorCreate, libraryAuthorRevise } from "../api";
import type { StudioDocument } from "./KdnaStudioTypes";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const draft: StudioDocument = {
  id: "draft-1",
  title: "判断",
  summary: "",
  domain: "",
  relation: "mine",
  stage: "draft",
  version: "0.1",
  updated: "",
  author: "",
  source: "",
  issues: [{ id: "opening", question: "问题", judgment: "判断", why: "", conditions: "", source: "" }],
  changes: [],
  assetId: "asset:work:test-1",
};

describe("libraryAuthorCreate", () => {
  it("posts only to the real author-create route", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ ok: true, asset_id: "asset:work:test-1", version: "1.0.0" }),
    });
    vi.stubGlobal("fetch", fetchMock);

    await libraryAuthorCreate({
      draft,
      language: "zh",
      asset_id: "asset:work:test-1",
      choice: "conclusion",
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toContain("/v1/library/author-create");
    expect(String(url)).not.toContain("/v1/kdna/create");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body)).toMatchObject({
      language: "zh",
      asset_id: "asset:work:test-1",
      choice: "conclusion",
      draft: { id: "draft-1", assetId: "asset:work:test-1" },
    });
  });

  it("posts revision drafts only to the author-revise route", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ ok: true, asset_id: "asset:work:test-1", version: "1.0.1" }),
    });
    vi.stubGlobal("fetch", fetchMock);

    await libraryAuthorRevise({
      draft,
      asset_id: "asset:work:test-1",
      base_version: "1.0.0",
      language: "zh",
      note: "补充跨团队约束",
    });

    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toContain("/v1/library/author-revise");
    expect(String(url)).not.toContain("/v1/kdna/create");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body)).toMatchObject({
      asset_id: "asset:work:test-1",
      base_version: "1.0.0",
      language: "zh",
      note: "补充跨团队约束",
      draft: { id: "draft-1" },
    });
  });
});
