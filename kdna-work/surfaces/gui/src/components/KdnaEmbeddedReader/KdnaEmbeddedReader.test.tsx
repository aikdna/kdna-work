import { aeskw, gcm } from "@noble/ciphers/aes";
import { scryptAsync } from "@noble/hashes/scrypt.js";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { initI18n } from "../../i18n";
import {
  assetView,
  judgmentView,
  wholeView,
  type AssetView,
  type JudgmentView,
  type ReadEnvelope,
  type ReaderSource,
  type WholeView,
} from "../../kdna-reader-core";
import { KdnaReaderHost } from "./KdnaReaderHost";
import { KdnaReaderTabs } from "./KdnaReaderTabs";
import { KdnaReaderWorkBar } from "./KdnaReaderWorkBar";
import { KdnaUnlockModal } from "./KdnaUnlockModal";
import { ReaderViewStyleSettings } from "./ReaderViewStyleSettings";
import { listBundledSamples, selectBundledSample } from "./bundledSamples";
import {
  readRecentShelf,
  recordRecentShelf,
  sanitizeReaderFileName,
  sanitizeReaderTitle,
  type ReaderTabItem,
} from "./kdnaReaderTypes";
import { isKdnaFileName, listenPendingOpenKdna } from "../../openFile";

vi.mock("../../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api")>();
  return {
    ...actual,
    libraryProtectedImport: vi.fn(),
  };
});

vi.mock("../../api/kdnaFeedback", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/kdnaFeedback")>();
  return {
    ...actual,
    listTasksUsingAsset: vi.fn(),
  };
});

vi.mock("../../tauri", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../tauri")>();
  return {
    ...actual,
    pickAssetFile: vi.fn(),
    releaseKdnaSelection: vi.fn().mockResolvedValue(true),
  };
});

import * as api from "../../api";
import * as feedbackApi from "../../api/kdnaFeedback";
import * as tauri from "../../tauri";

initI18n();

const encoder = new TextEncoder();

function encodeCborHead(major: number, length: number): Uint8Array {
  if (length < 24) return Uint8Array.of((major << 5) | length);
  if (length < 256) return Uint8Array.of((major << 5) | 24, length);
  if (length < 65536) {
    return Uint8Array.of((major << 5) | 25, (length >> 8) & 0xff, length & 0xff);
  }
  return Uint8Array.of(
    (major << 5) | 26,
    (length >>> 24) & 0xff,
    (length >>> 16) & 0xff,
    (length >>> 8) & 0xff,
    length & 0xff,
  );
}

function concatBytes(parts: Uint8Array[]): Uint8Array {
  const total = parts.reduce((sum, part) => sum + part.length, 0);
  const out = new Uint8Array(total);
  let offset = 0;
  for (const part of parts) {
    out.set(part, offset);
    offset += part.length;
  }
  return out;
}

function compareBytes(a: Uint8Array, b: Uint8Array): number {
  if (a.length !== b.length) return a.length - b.length;
  for (let i = 0; i < a.length; i += 1) {
    if (a[i] !== b[i]) return a[i] - b[i];
  }
  return 0;
}

function encodeCanonicalCbor(value: unknown): Uint8Array {
  if (typeof value === "number" && Number.isInteger(value) && value >= 0) {
    return encodeCborHead(0, value);
  }
  if (typeof value === "string") {
    const utf8 = encoder.encode(value);
    return concatBytes([encodeCborHead(3, utf8.length), utf8]);
  }
  if (Array.isArray(value)) {
    return concatBytes([encodeCborHead(4, value.length), ...value.map(encodeCanonicalCbor)]);
  }
  if (value && typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>)
      .map(([k, v]) => ({
        keyBytes: encodeCanonicalCbor(k),
        valBytes: encodeCanonicalCbor(v),
      }))
      .sort((a, b) => compareBytes(a.keyBytes, b.keyBytes));
    return concatBytes([
      encodeCborHead(5, entries.length),
      ...entries.flatMap((entry) => [entry.keyBytes, entry.valBytes]),
    ]);
  }
  throw new Error(`Unsupported CBOR fixture value: ${String(value)}`);
}

function buildStoredZip(members: Array<{ name: string; bytes: Uint8Array }>): Uint8Array {
  const locals: Uint8Array[] = [];
  const centrals: Uint8Array[] = [];
  let offset = 0;
  for (const member of members) {
    const nameBytes = encoder.encode(member.name);
    const data = member.bytes;
    const local = new Uint8Array(30 + nameBytes.length + data.length);
    const lv = new DataView(local.buffer);
    lv.setUint32(0, 0x04034b50, true);
    lv.setUint16(4, 20, true);
    lv.setUint32(18, data.length, true);
    lv.setUint32(22, data.length, true);
    lv.setUint16(26, nameBytes.length, true);
    local.set(nameBytes, 30);
    local.set(data, 30 + nameBytes.length);
    locals.push(local);

    const central = new Uint8Array(46 + nameBytes.length);
    const cv = new DataView(central.buffer);
    cv.setUint32(0, 0x02014b50, true);
    cv.setUint16(4, 20, true);
    cv.setUint16(6, 20, true);
    cv.setUint32(20, data.length, true);
    cv.setUint32(24, data.length, true);
    cv.setUint16(28, nameBytes.length, true);
    cv.setUint32(42, offset, true);
    central.set(nameBytes, 46);
    centrals.push(central);
    offset += local.length;
  }
  const centralDir = concatBytes(centrals);
  const eocd = new Uint8Array(22);
  const ev = new DataView(eocd.buffer);
  ev.setUint32(0, 0x06054b50, true);
  ev.setUint16(8, members.length, true);
  ev.setUint16(10, members.length, true);
  ev.setUint32(12, centralDir.length, true);
  ev.setUint32(16, offset, true);
  return concatBytes([...locals, centralDir, eocd]);
}

async function buildProtectedSingleSlotKdna(password: string): Promise<Uint8Array> {
  const assetUid = "01955555-7777-7000-8000-000000000001";
  const assetId = "asset:test:protected-external";
  const assetVersion = "1.0.0";
  const salt = new Uint8Array(16).fill(0x2a);
  const iv = new Uint8Array(12).fill(0x1b);
  const cek = new Uint8Array(32).fill(0x3c);
  const plaintext = encoder.encode("kdna-protected-plaintext-entry");
  const kek = await scryptAsync(encoder.encode(password), salt, {
    N: 32768,
    r: 8,
    p: 1,
    dkLen: 32,
    maxmem: 128 * 1024 * 1024,
  });
  const wrappedKey = aeskw(kek).encrypt(cek);
  const aadText = [
    "kdna.envelope.aead",
    "0.1.0",
    assetUid,
    assetId,
    assetVersion,
    "payload.kdnab",
    "licensed",
    "password",
  ].join("\n");
  const sealed = gcm(cek, iv, encoder.encode(aadText)).encrypt(plaintext);
  const ciphertext = sealed.subarray(0, sealed.length - 16);
  const tag = sealed.subarray(sealed.length - 16);
  const b64 = (arr: Uint8Array) => Buffer.from(arr).toString("base64");

  const envelope = {
    profile: "kdna.envelope.aead",
    profile_version: "0.1.0",
    alg: "AES-256-GCM",
    key_wrapping: "AES-256-KW",
    kdf_profile: "scrypt-sha256",
    key_slots: [
      {
        slot: "password",
        kdf_profile: "scrypt-sha256",
        kdf_params: { N: 32768, r: 8, p: 1, salt: b64(salt) },
        wrap: "AES-256-KW",
        wrapped_key: b64(wrappedKey),
      },
    ],
    iv: b64(iv),
    tag: b64(tag),
    ciphertext: b64(ciphertext),
  };

  const manifest = {
    asset_uid: assetUid,
    asset_id: assetId,
    version: assetVersion,
    access: "licensed",
    payload: { encrypted: true },
    encryption: {
      profile: "kdna.envelope.aead",
      profile_version: "0.1.0",
      encrypted_entries: ["payload.kdnab"],
    },
    entitlement: { profile: "password" },
  };

  return buildStoredZip([
    { name: "kdna.json", bytes: encoder.encode(JSON.stringify(manifest)) },
    { name: "payload.kdnab", bytes: encodeCanonicalCbor(envelope) },
  ]);
}

function buildSectionedFixture(): {
  asset: AssetView;
  whole: WholeView;
  judgments: Map<string, JudgmentView>;
} {
  const assetId = "asset:embedded:reading-room";
  const baseEnvelope: ReadEnvelope = {
    status: "ready",
    mode: "whole_asset",
    tuple: {
      container: "0.6.0",
      payload_profile: "kdna.payload.judgment",
      payload_version: "0.5.1",
      read: "kdna.read/0.7.0-candidate",
    },
    asset: { asset_id: assetId, asset_version: "1.2.0", judgment_version: "0.5.1" },
    digests: {
      A: { observed: "sha256:" + "a".repeat(64) },
      C: { observed: "sha256:" + "c".repeat(64) },
      E: { observed: "sha256:" + "e".repeat(64) },
    },
    states: { basic_readability: "readable", interpretation: "valid", disclosure: "full" },
    content: {
      catalog: [
        { judgment_id: "j:loan-days", focus: "常规读者一次可以借几本书？" },
        { judgment_id: "j:rare-books", focus: "善本孤本如何申请调阅？" },
        { judgment_id: "j:overdue-waive", focus: "闭馆期间到期如何处理？" },
      ],
      declarations: [
        {
          id: "node:asset",
          role: "asset_declaration",
          target: { kind: "asset", id: assetId },
          owner: { kind: "asset", id: assetId },
          value: {
            asset_id: assetId,
            version: "1.2.0",
            judgment_version: "0.5.1",
            title: "阅览室借阅与调阅规范",
            summary: "覆盖常规借阅、善本调阅与特殊闭馆豁免的完整判断集。",
            languages: ["zh-CN"],
            scope: { statement: "适用于本馆全部阅览室与外借柜台。" },
            declarations: {
              highest_question: { state: "provided", value: "如何在开放流通与藏品保护之间取得平衡？" },
              boundaries: { state: "none" },
            },
            extensions: [
              {
                id: "extension:reading-sections",
                definition: "kdna.reading-sections/1",
                critical: false,
                value: {
                  kind: "record",
                  fields: [
                    {
                      name: "sections",
                      value: {
                        kind: "list",
                        items: [
                          {
                            kind: "record",
                            fields: [
                              { name: "title", value: { kind: "text", value: "常规借阅" } },
                              { name: "start_judgment_ref", value: { kind: "text", value: "j:loan-days" } },
                            ],
                          },
                          {
                            kind: "record",
                            fields: [
                              { name: "title", value: { kind: "text", value: "特藏与闭馆豁免" } },
                              { name: "start_judgment_ref", value: { kind: "text", value: "j:rare-books" } },
                            ],
                          },
                        ],
                      },
                    },
                  ],
                },
              },
            ],
          },
        },
      ],
      closure: [
        {
          id: "node:j:loan-days",
          role: "judgment",
          target: { kind: "judgment", id: "j:loan-days" },
          owner: { kind: "asset", id: assetId },
          value: {
            id: "j:loan-days",
            focus: "常规读者一次可以借几本书？",
            form: "conclusion",
            answer_kind: "guidance",
            core_expression: {
              kind: "authored",
              statement: "常规读者一次最多可借阅 5 册图书，借期 14 天。",
            },
            method: { method: "criteria_comparison", components: [], bindings: [] },
            result: { kind: "text", value: "单次限借 5 册，借期 14 天。" },
            boundaries: {
              state: "provided",
              value: [
                {
                  id: "bnd:loan-cap",
                  effect: "limit",
                  statement: "普通读者同时在借图书不得超过 5 册。",
                  applies_to: { kind: "judgments", judgment_refs: ["j:loan-days"] },
                  exception_refs: ["exc:exam-week"],
                },
              ],
            },
            exceptions: {
              state: "provided",
              value: [
                {
                  id: "exc:exam-week",
                  statement: "考试周备考期间放宽在借册数上限。",
                  boundary_ref: "bnd:loan-cap",
                  applies_to: { kind: "judgments", judgment_refs: ["j:loan-days"] },
                  when: { kind: "condition", id: "cond:exam-week" },
                  effect: {
                    kind: "replace_limit",
                    replacement: {
                      id: "bnd:exam-cap",
                      effect: "limit",
                      statement: "在借上限临时提升至 8 册。",
                      applies_to: { kind: "judgments", judgment_refs: ["j:loan-days"] },
                    },
                  },
                },
                {
                  id: "exc:orphan-unlinked",
                  statement: "未关联条件的遗留例外声明。",
                  boundary_ref: "bnd:loan-cap",
                  applies_to: { kind: "judgments", judgment_refs: ["j:loan-days"] },
                  when: { kind: "condition", id: "cond:missing-node" },
                  effect: { kind: "waive" },
                },
              ],
            },
            misuse: { state: "none" },
          },
        },
        {
          id: "node:cond:exam-week",
          role: "condition",
          target: { kind: "condition", id: "cond:exam-week" },
          owner: { kind: "asset", id: assetId },
          value: {
            id: "cond:exam-week",
            owner_ref: { kind: "exception", id: "exc:exam-week" },
            expression: {
              kind: "interpreted",
              statement: "当校历处于期末考试周且读者无逾期欠费时",
            },
          },
        },
        {
          id: "node:j:rare-books",
          role: "judgment",
          target: { kind: "judgment", id: "j:rare-books" },
          owner: { kind: "asset", id: assetId },
          value: {
            id: "j:rare-books",
            focus: "善本孤本如何申请调阅？",
            form: "rule",
            answer_kind: "guidance",
            core_expression: {
              kind: "authored",
              statement: "善本仅限特藏室原址阅览，不得外借。",
            },
            method: { method: "observation", components: [], bindings: [] },
            result: { kind: "text", value: "预约特藏室席位并登记身份后原地阅览。" },
            boundaries: { state: "none" },
            exceptions: { state: "none" },
            misuse: { state: "none" },
          },
        },
        {
          id: "node:j:overdue-waive",
          role: "judgment",
          target: { kind: "judgment", id: "j:overdue-waive" },
          owner: { kind: "asset", id: assetId },
          value: {
            id: "j:overdue-waive",
            focus: "闭馆期间到期如何处理？",
            form: "conclusion",
            answer_kind: "determination",
            core_expression: {
              kind: "authored",
              statement: "闭馆期间到期的图书顺延至开馆后第三个工作日。",
            },
            method: { method: "criteria_comparison", components: [], bindings: [] },
            result: { kind: "text", value: "自动顺延至开馆后第 3 个工作日，免收逾期费。" },
            boundaries: { state: "none" },
            exceptions: { state: "none" },
            misuse: { state: "none" },
          },
        },
      ],
    },
  };

  const fileMeta = {
    name: "reading-room.kdna",
    bytes: 4096,
    sha256: "a".repeat(64),
  };
  const asset = assetView(baseEnvelope, {
    file: fileMeta,
    permission: { state: "active", expiresAt: "2026-12-01T00:00:00Z" },
  }) as unknown as AssetView;
  const whole = wholeView(baseEnvelope) as unknown as WholeView;

  const judgments = new Map<string, JudgmentView>();
  for (const row of asset.catalog) {
    const selEnvelope: ReadEnvelope = {
      ...baseEnvelope,
      mode: "exact_selection",
      content: {
        ...baseEnvelope.content,
        selected: {
          asset_id: asset.id,
          asset_version: asset.version,
          judgment_ids: [row.id],
          judgment_id: row.id,
        },
      },
    };
    const projected = judgmentView(selEnvelope, asset) as unknown as JudgmentView;
    judgments.set(row.id, projected);
  }
  return { asset, whole, judgments };
}

function createFakeSource(fixture: ReturnType<typeof buildSectionedFixture>, opts?: { protectedFlag?: boolean }): ReaderSource<unknown> {
  const asset: AssetView = opts?.protectedFlag
    ? { ...fixture.asset, protected: true, protectionSource: "browser-worker" }
    : fixture.asset;
  return {
    kind: "fake-test-source",
    policy: { budgetBytes: 1_000_000 },
    async open() {
      return { status: "available", data: { sessionId: "sess-1", asset } };
    },
    async catalog() {
      return {
        status: "available",
        data: asset.catalog.map((row) => ({ id: row.id, question: row.question })),
      };
    },
    async select(_sessionId, judgmentId) {
      const found = fixture.judgments.get(judgmentId);
      if (!found) return { status: "failed", error: { code: "NOT_FOUND" } };
      return { status: "available", data: found };
    },
    async readAsset() {
      return { status: "available", data: fixture.whole };
    },
    async readSpecimenProfiles() {
      return { status: "available", data: [] };
    },
    async expand() {
      return { status: "failed", error: { code: "NO_EXPANSION" } };
    },
    async exportOriginal() {
      return {
        status: "available",
        data: {
          name: "reading-room.kdna",
          bytes: encoder.encode("PK\x03\x04fake-kdna-bytes"),
          sha256: "a".repeat(64),
        },
      };
    },
    async close() {
      return { status: "available", data: null };
    },
    async dispose() {},
  };
}

describe("KdnaEmbeddedReader", () => {
  beforeEach(() => {
    cleanup();
    vi.clearAllMocks();
    vi.mocked(tauri.releaseKdnaSelection).mockResolvedValue(true);
    localStorage.clear();
    const gradientStub = { addColorStop: vi.fn() };
    const ctx2dStub = {
      setTransform: vi.fn(),
      clearRect: vi.fn(),
      fillRect: vi.fn(),
      strokeRect: vi.fn(),
      beginPath: vi.fn(),
      closePath: vi.fn(),
      moveTo: vi.fn(),
      lineTo: vi.fn(),
      quadraticCurveTo: vi.fn(),
      bezierCurveTo: vi.fn(),
      arc: vi.fn(),
      ellipse: vi.fn(),
      fill: vi.fn(),
      stroke: vi.fn(),
      save: vi.fn(),
      restore: vi.fn(),
      translate: vi.fn(),
      rotate: vi.fn(),
      scale: vi.fn(),
      setLineDash: vi.fn(),
      fillText: vi.fn(),
      strokeText: vi.fn(),
      measureText: vi.fn(() => ({ width: 24 })),
      createLinearGradient: vi.fn(() => gradientStub),
      createRadialGradient: vi.fn(() => gradientStub),
      fillStyle: "",
      strokeStyle: "",
      lineWidth: 1,
      lineCap: "round",
      lineJoin: "round",
      globalAlpha: 1,
      font: "",
      textAlign: "left",
      textBaseline: "alphabetic",
    };
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(
      () => ctx2dStub as unknown as CanvasRenderingContext2D,
    );
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it.each(["browser", "desktop"] as const)("fetches public Reader bytes through the configured %s sidecar", async host => {
    const browser = "http://127.0.0.1:18861";
    const desktop = "http://127.0.0.1:30351";
    if (host === "browser") {
      vi.spyOn(api, "getSidecarReadConnection").mockReturnValue({ httpBase: browser, authToken: () => "test-browser-token" });
    } else {
      vi.stubGlobal("__COWORKER_HTTP__", desktop);
      vi.stubGlobal("__COWORKER_API_TOKEN__", "test-desktop-token");
    }
    const fetch = vi.fn<typeof globalThis.fetch>().mockImplementation(async input =>
      String(input).endsWith("/raw-bytes") ? new Response(null, { status: 404 }) : Response.json({ ok: false }),
    );
    vi.stubGlobal("fetch", fetch);
    render(<KdnaReaderHost tabId="configured-sidecar" active descriptor={{
      kind: "library-public",
      entry: { asset_id: "asset:notice", version: "1.0.1", title: "Notice", summary: "", domain: "", language: "en",
        keywords: [], state: "enabled", source: "file" },
    }} />);

    const base = host === "desktop" ? desktop : browser;
    await waitFor(() => expect(fetch).toHaveBeenCalledWith(
      `${base}/v1/library/assets/asset%3Anotice/1.0.1/raw-bytes`,
      expect.objectContaining({
        method: "GET", headers: { "X-Kdna-Work-Token": host === "desktop" ? "test-desktop-token" : "test-browser-token" },
      }),
    ));
  });

  it("renders 3D specimen view, switches dual entries, shows reading sections, keyboard nav, exception.when + unlinked audit, atomic export, and Work 4 actions", async () => {
    const fixture = buildSectionedFixture();
    const source = createFakeSource(fixture);
    const onStartTaskWithJudgment = vi.fn();
    const onReviseAsset = vi.fn();
    const onSavePublicToVault = vi.fn();
    const onRerunTask = vi.fn();
    const onSaveOriginalOverride = vi.fn().mockResolvedValue({
      saved: true,
      cancelled: false,
      fileName: "reading-room.kdna",
    });

    const attrTask = {
      task_id: "task-42",
      text: "检查新学期阅览室借阅指引",
      state: "completed",
      source: "gui",
      asset_id: fixture.asset.id,
      asset_version: fixture.asset.version,
      asset_title: fixture.asset.title,
      asset_sha256: "sha256:" + "a".repeat(64),
      judgment_ids: ["j:loan-days"],
      body_judgment_ids: ["j:loan-days"],
      attribution_kind: "exact_read_effective" as const,
      effective: true,
      attempt_count: 1,
      effective_attempt_count: 1,
      created_at: "2026-11-29T08:00:00Z",
      started_at: "2026-11-29T08:00:05Z",
      finished_at: "2026-11-29T08:05:00Z",
      last_used_at: "2026-11-29T08:05:00Z",
      snapshot_id: "snap-42",
      receipt_id: "rcpt-42",
      content_sha256: "sha256:" + "c".repeat(64),
      prepared_block_sha256: "sha256:" + "b".repeat(64),
      block_format: "kdna-read-block",
      block_bytes: 512,
      result_preview: "完成校验",
      rerun_payload: {
        text: "检查新学期阅览室借阅指引",
        baseline_task_id: "task-42",
        baseline_version: fixture.asset.version,
        selection: {
          asset_id: fixture.asset.id,
          asset_version: fixture.asset.version,
          judgment_ids: ["j:loan-days"],
        },
      },
    };
    vi.mocked(feedbackApi.listTasksUsingAsset).mockResolvedValue({
      ok: true,
      asset_id: fixture.asset.id,
      asset_version: fixture.asset.version,
      summary: {
        total_tasks: 1,
        effective_count: 1,
        authorized_only_count: 0,
        versions: [fixture.asset.version],
      },
      effective_tasks: [attrTask],
      authorized_only_tasks: [],
      tasks: [attrTask],
    });

    render(
      <div className="kdna-reader-surface">
        <KdnaReaderHost
          tabId="tab-1"
          active
          descriptor={{
            kind: "selection",
            selectionId: "kdna-sel-001",
            fileName: "reading-room.kdna",
          }}
          readSourceOverride={source}
          onSaveOriginalOverride={onSaveOriginalOverride}
          onStartTaskWithJudgment={onStartTaskWithJudgment}
          onReviseAsset={onReviseAsset}
          onSavePublicToVault={onSavePublicToVault}
          onRerunTask={onRerunTask}
        />
      </div>,
    );

    // 1. Default Asset -> Specimen v0.3.7 WebGL Atlas mounts cleanly (no redundant focus bar, pure-CSS fullscreen icon)
    const specimenStage = await screen.findByTestId("kdna-reader-specimen-stage");
    expect(specimenStage.querySelector("[data-specimen-stage]")).toBeTruthy();
    expect(specimenStage.querySelector("#specimenHelixCanvas")).toBeTruthy();
    expect(screen.queryByTestId("kdna-specimen-focus-bar")).toBeNull();
    expect(specimenStage.querySelector(".specimen-fs-icon.is-expand")).toBeTruthy();
    expect(specimenStage.querySelector("svg")).toBeNull();
    // Asset intro is visible ONLY on View subpage
    expect(screen.getByTestId("kdna-reader-asset-intro")).toBeTruthy();

    // Compact inline View Style quick-switcher updates data-view-style live
    fireEvent.click(screen.getByTestId("kdna-reader-view-style-trigger"));
    expect(await screen.findByTestId("kdna-reader-view-style-popover")).toBeTruthy();
    fireEvent.click(screen.getByTestId("reader-view-style-warm-paper"));
    expect(document.documentElement.dataset.viewStyle).toBe("warm-paper");

    // Clicking "Start task" from the compact Work bar triggers judgment-scoped task handoff
    fireEvent.click(screen.getByTestId("kdna-reader-action-start-task"));
    expect(onStartTaskWithJudgment).toHaveBeenCalledWith(
      { path: "asset:embedded:reading-room", name: "阅览室借阅与调阅规范" },
      expect.objectContaining({
        judgmentIds: ["j:loan-days"],
        focusTitle: "常规读者一次可以借几本书？",
        assetId: "asset:embedded:reading-room",
        assetVersion: "1.2.0",
      }),
    );

    // 2. Switch to Asset -> File dossier: intro collapses cleanly and atomic export original works
    fireEvent.click(screen.getByTestId("kdna-reader-subpage-file"));
    expect(screen.queryByTestId("kdna-reader-asset-intro")).toBeNull();
    const filePage = await screen.findByTestId("kdna-reader-asset-page-file");
    const exportBtn = filePage.querySelector<HTMLButtonElement>("[data-save-original]");
    expect(exportBtn).toBeTruthy();
    fireEvent.click(exportBtn!);
    await waitFor(() =>
      expect(onSaveOriginalOverride).toHaveBeenCalledWith(
        expect.objectContaining({
          selectionIdOrBytesB64: "kdna-sel-001",
          suggestedFilename: "reading-room.kdna",
        }),
      ),
    );
    expect(await screen.findByTestId("kdna-reader-export-status")).toBeTruthy();

    // 3. Switch to Judgment entry: verify kdna.reading-sections/1 headers + exception.when + unlinked audit
    fireEvent.click(screen.getByTestId("kdna-reader-entry-judgment"));
    const sectionHeaders = await screen.findAllByTestId("kdna-reader-section-header");
    expect(sectionHeaders.length).toBe(2);
    expect(sectionHeaders[0].textContent).toContain("常规借阅");
    expect(sectionHeaders[1].textContent).toContain("特藏与闭馆豁免");

    const judgmentStage = screen.getByTestId("kdna-reader-judgment-stage");
    // v0.3.7 Folio header + expand/collapse all drawers toolbar
    expect(judgmentStage.querySelector(".judgment-folio-header")).toBeTruthy();
    const toggleAllBtn = judgmentStage.querySelector<HTMLButtonElement>("[data-toggle-all-drawers]");
    expect(toggleAllBtn).toBeTruthy();
    fireEvent.click(toggleAllBtn!);
    expect(toggleAllBtn!.getAttribute("aria-expanded")).toBe("true");
    // Judgment-level exception.when effective condition is rendered in full!
    expect(judgmentStage.textContent).toContain("当校历处于期末考试周且读者无逾期欠费时");
    expect(judgmentStage.textContent).toContain("在借上限临时提升至 8 册");
    // Unlinked exception is explicitly audited with data-exception-unlinked="true"
    expect(judgmentStage.querySelector('[data-exception-unlinked="true"]')).toBeTruthy();
    expect(screen.getByTestId("kdna-reader-exception-unlinked-banner")).toBeTruthy();

    // 4. Keyboard navigation ArrowDown / End / Home + search filter
    const rail = screen.getByTestId("kdna-reader-problem-rail");
    fireEvent.keyDown(rail, { key: "ArrowDown" });
    await waitFor(() =>
      expect(screen.getByTestId("kdna-reader-judgment-stage").textContent).toContain(
        "善本仅限特藏室原址阅览",
      ),
    );
    fireEvent.keyDown(rail, { key: "End" });
    await waitFor(() =>
      expect(screen.getByTestId("kdna-reader-judgment-stage").textContent).toContain(
        "闭馆期间到期的图书顺延",
      ),
    );
    fireEvent.keyDown(rail, { key: "Home" });
    await waitFor(() =>
      expect(screen.getByTestId("kdna-reader-judgment-stage").textContent).toContain(
        "常规读者一次最多可借阅 5 册图书",
      ),
    );

    const searchInput = screen.getByTestId("kdna-reader-search-input");
    fireEvent.change(searchInput, { target: { value: "善本" } });
    expect(screen.getAllByTestId("kdna-real-catalog-row")).toHaveLength(1);
    fireEvent.click(screen.getByTestId("kdna-reader-search-clear"));
    expect(screen.getAllByTestId("kdna-real-catalog-row")).toHaveLength(3);

    // 5. Work's 4 superset actions
    fireEvent.click(screen.getByTestId("kdna-reader-action-start-task"));
    expect(onStartTaskWithJudgment).toHaveBeenCalledTimes(2);
    fireEvent.click(screen.getByTestId("kdna-reader-action-revise"));
    expect(onReviseAsset).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByTestId("kdna-reader-action-add-vault"));
    expect(onSavePublicToVault).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId("kdna-reader-action-asset-tasks"));
    const taskRow = await screen.findByTestId("kdna-reader-task-row");
    expect(taskRow.getAttribute("data-cited-current")).toBe("true");
    fireEvent.click(screen.getByTestId("kdna-reader-task-rerun"));
    expect(onRerunTask).toHaveBeenCalledWith(
      expect.objectContaining({
        text: "检查新学期阅览室借阅指引",
      }),
    );
  });

  it("supports external password-protected vault rewrap via Work bar without retaining password", async () => {
    const fixture = buildSectionedFixture();
    const source = createFakeSource(fixture, { protectedFlag: true });
    vi.mocked(tauri.pickAssetFile).mockResolvedValue("/Users/mock/external-secret.kdna");
    vi.mocked(api.libraryProtectedImport).mockResolvedValue({
      ok: true,
      asset_id: "asset:embedded:reading-room",
      version: "1.2.0",
      recovery_code: "REWRAPPED-ONCE-CODE-9999",
      entry: {
        asset_id: "asset:embedded:reading-room",
        version: "1.2.0",
        title: "个人加密资产",
        summary: "",
        domain: "",
        state: "enabled",
        added_at: "",
        file: "assets/rewrapped.kdna",
        protected: true,
      },
    } as api.ProtectedCreateResult);
    const onImportedToVault = vi.fn();

    render(
      <div className="kdna-reader-surface">
        <KdnaReaderHost
          tabId="tab-ext-prot"
          active
          descriptor={{
            kind: "bytes",
            fileName: "external-secret.kdna",
            bytes: encoder.encode("placeholder"),
          }}
          readSourceOverride={source}
          onImportedToVault={onImportedToVault}
        />
      </div>,
    );

    await screen.findByTestId("kdna-reader-protected-badge");
    fireEvent.click(screen.getByTestId("kdna-reader-action-add-vault"));
    await screen.findByTestId("kdna-reader-vault-drawer");

    fireEvent.click(screen.getByTestId("kdna-reader-vault-pick"));
    await waitFor(() => expect(tauri.pickAssetFile).toHaveBeenCalledTimes(1));

    const pwdInput = screen.getByTestId("kdna-reader-vault-password") as HTMLInputElement;
    fireEvent.change(pwdInput, { target: { value: "ext-pass-123" } });
    fireEvent.change(screen.getByTestId("kdna-reader-vault-label"), { target: { value: "外部密库" } });
    fireEvent.click(screen.getByTestId("kdna-reader-vault-submit"));

    await waitFor(() =>
      expect(api.libraryProtectedImport).toHaveBeenCalledWith({
        path: "/Users/mock/external-secret.kdna",
        password: "ext-pass-123",
        label: "外部密库",
        rewrap_to_vault: true,
      }),
    );

    expect(await screen.findByTestId("kdna-reader-vault-recovery")).toBeTruthy();
    expect(document.body.textContent).not.toContain("ext-pass-123");
    expect(onImportedToVault).toHaveBeenCalledTimes(1);
  });

  it("unlocks real RFC-0018 AEAD password-protected .kdna in memory and clears password immediately", async () => {
    const protectedBytes = await buildProtectedSingleSlotKdna("correct-horse-battery");
    const onUnlocked = vi.fn();
    const onCancel = vi.fn();
    const setItemSpy = vi.spyOn(Storage.prototype, "setItem");

    render(
      <div className="kdna-reader-surface">
        <KdnaUnlockModal
          open
          fileName="secret-policy.kdna"
          bytes={protectedBytes}
          onUnlocked={onUnlocked}
          onCancel={onCancel}
        />
      </div>,
    );

    const input = screen.getByTestId("kdna-reader-unlock-input") as HTMLInputElement;
    fireEvent.change(input, { target: { value: "wrong-password" } });
    fireEvent.click(screen.getByTestId("kdna-reader-unlock-submit"));
    expect(await screen.findByTestId("kdna-reader-unlock-error")).toBeTruthy();
    expect(onUnlocked).not.toHaveBeenCalled();
    // Password state MUST be wiped even on failed unlock attempts.
    expect(input.value).toBe("");

    fireEvent.change(input, { target: { value: "correct-horse-battery" } });
    fireEvent.click(screen.getByTestId("kdna-reader-unlock-submit"));

    await waitFor(() => expect(onUnlocked).toHaveBeenCalledTimes(1));
    expect(input.value).toBe("");
    expect(setItemSpy).not.toHaveBeenCalled();
  });

  it("clears rewrap password on drawer collapse, failed response, and thrown error", async () => {
    const fx = buildSectionedFixture();
    const protectedAsset: AssetView = { ...fx.asset, protected: true };
    vi.mocked(tauri.pickAssetFile).mockResolvedValue("/Users/mock/external-secret.kdna");
    vi.mocked(api.libraryProtectedImport)
      .mockResolvedValueOnce({
        ok: false,
        code: "KDNA_PROTECTION_CREDENTIAL_INVALID",
      } as Awaited<ReturnType<typeof api.libraryProtectedImport>>)
      .mockRejectedValueOnce(new Error("network-down"));

    render(
      <div className="kdna-reader-surface">
        <KdnaReaderWorkBar
          asset={protectedAsset}
          whole={fx.whole}
          currentJudgment={null}
          descriptor={{ kind: "bytes", fileName: "external-secret.kdna", bytes: new Uint8Array([1, 2, 3]) }}
        />
      </div>,
    );

    // 1. Collapsing the vault drawer via the toolbar button must wipe any typed password.
    fireEvent.click(screen.getByTestId("kdna-reader-action-add-vault"));
    let pwdInput = (await screen.findByTestId("kdna-reader-vault-password")) as HTMLInputElement;
    fireEvent.change(pwdInput, { target: { value: "typed-before-close" } });
    expect(pwdInput.value).toBe("typed-before-close");
    fireEvent.click(screen.getByTestId("kdna-reader-action-add-vault"));
    expect(screen.queryByTestId("kdna-reader-vault-drawer")).toBeNull();
    fireEvent.click(screen.getByTestId("kdna-reader-action-add-vault"));
    pwdInput = (await screen.findByTestId("kdna-reader-vault-password")) as HTMLInputElement;
    expect(pwdInput.value).toBe("");

    // Pick file once for submit tests.
    fireEvent.click(screen.getByTestId("kdna-reader-vault-pick"));
    await waitFor(() => expect(tauri.pickAssetFile).toHaveBeenCalledTimes(1));

    // 2. Backend refusal (`ok: false`) must clear the password input immediately.
    fireEvent.change(pwdInput, { target: { value: "wrong-rewrap-pass" } });
    fireEvent.click(screen.getByTestId("kdna-reader-vault-submit"));
    expect(await screen.findByTestId("kdna-reader-vault-error")).toBeTruthy();
    expect(pwdInput.value).toBe("");

    // 3. Thrown exception (`catch`) must also clear the password input immediately.
    fireEvent.change(pwdInput, { target: { value: "throw-rewrap-pass" } });
    fireEvent.click(screen.getByTestId("kdna-reader-vault-submit"));
    await waitFor(() => expect(api.libraryProtectedImport).toHaveBeenCalledTimes(2));
    expect(pwdInput.value).toBe("");
  });

  it("manages multi-tab switching, lease release on close, and path-free recent shelf", () => {
    const onSelectTab = vi.fn();
    const onCloseTab = vi.fn();
    const onUpdateTab = vi.fn();
    const onOpenExternalFiles = vi.fn();

    const tabs: ReaderTabItem[] = [
      {
        tabId: "t1",
        tabKey: "sel:kdna-sel-a",
        title: "文档甲",
        fileName: "doc-a.kdna",
        version: "1.0.0",
        descriptor: { kind: "selection", selectionId: "kdna-sel-a", fileName: "doc-a.kdna" },
        activeEntry: "asset",
        activePage: "view",
        activeJudgmentId: null,
        scrollY: 0,
        issueQuery: "",
        unlocked: true,
        openedAt: 1,
      },
      {
        tabId: "t2",
        tabKey: "sel:kdna-sel-b",
        title: "文档乙",
        fileName: "doc-b.kdna",
        version: "2.0.0",
        descriptor: { kind: "selection", selectionId: "kdna-sel-b", fileName: "doc-b.kdna" },
        activeEntry: "judgment",
        activePage: "overview",
        activeJudgmentId: null,
        scrollY: 0,
        issueQuery: "",
        unlocked: true,
        openedAt: 2,
      },
    ];

    render(
      <KdnaReaderTabs
        tabs={tabs}
        activeTabId="t1"
        recentShelf={[]}
        onSelectTab={onSelectTab}
        onCloseTab={onCloseTab}
        onUpdateTab={onUpdateTab}
        onOpenExternalFiles={onOpenExternalFiles}
      />,
    );

    const tabButtons = screen.getAllByTestId("kdna-reader-tab-select");
    expect(tabButtons).toHaveLength(2);
    fireEvent.click(tabButtons[1]);
    expect(onSelectTab).toHaveBeenCalledWith("t2");

    const closeButtons = screen.getAllByTestId("kdna-reader-tab-close");
    fireEvent.click(closeButtons[0]);
    expect(tauri.releaseKdnaSelection).toHaveBeenCalledWith("kdna-sel-a");
    expect(onCloseTab).toHaveBeenCalledWith("t1");

    // Recent shelf strips all absolute host paths strictly from both fileName and title.
    recordRecentShelf({
      key: "local-test",
      kind: "local",
      title: "/Users/alice/secret/team-rules",
      fileName: "/Users/alice/secret/team-rules.kdna",
    });
    const shelf = readRecentShelf();
    expect(shelf[0].fileName).toBe("team-rules.kdna");
    expect(shelf[0].title).toBe("team-rules");
    const rawShelf = localStorage.getItem("kdnawork:embedded-reader-shelf") || "";
    expect(rawShelf).not.toContain("/Users/alice/");
    expect(rawShelf).not.toContain("alice");
    expect(rawShelf).not.toContain("secret");
    expect(sanitizeReaderTitle("C:\\Users\\bob\\private\\guide", "guide.kdna")).toBe("guide");
    expect(sanitizeReaderFileName("C:\\Users\\bob\\private\\guide.kdna")).toBe("guide.kdna");
    expect(isKdnaFileName("whitepaper.kdna")).toBe(true);
    expect(isKdnaFileName("notes.txt")).toBe(false);
    const stop = listenPendingOpenKdna(() => {});
    expect(typeof stop).toBe("function");
    stop();
  });

  it("renders ReaderViewStyleSettings 2x2 Light + 2x2 Dark swatch cards and persists selection", () => {
    document.documentElement.dataset.theme = "light";
    render(<ReaderViewStyleSettings />);

    expect(screen.getByTestId("kdna-reader-view-style-settings")).toBeTruthy();
    expect(screen.getByTestId("reader-view-style-silk-glass")).toBeTruthy();
    expect(screen.getByTestId("reader-view-style-optical-crystal")).toBeTruthy();
    expect(screen.getByTestId("reader-view-style-silk-ink")).toBeTruthy();
    expect(screen.getByTestId("reader-view-style-warm-paper")).toBeTruthy();
    expect(screen.getByTestId("reader-view-style-cyan-amber")).toBeTruthy();
    expect(screen.getByTestId("reader-view-style-violet-rose")).toBeTruthy();
    expect(screen.getByTestId("reader-view-style-spectral-fiber")).toBeTruthy();
    expect(screen.getByTestId("reader-view-style-aurora-laser")).toBeTruthy();

    fireEvent.click(screen.getByTestId("reader-view-style-silk-ink"));
    expect(document.documentElement.dataset.viewStyle).toBe("silk-ink");
    const saved = JSON.parse(localStorage.getItem("kdnawork:reader-view-style") || "{}");
    expect(saved.lightViewStyle).toBe("silk-ink");
  });

  it("lists and selects bundled bilingual Whitepaper samples via Tauri IPC and HTTP fallback", async () => {
    const zhBytes = new Uint8Array([0x50, 0x4b, 0x03, 0x04, 1, 2, 3]);
    const fetchMock = vi.fn(async (url: string) => {
      if (url.endsWith("/v1/library/encyclopedia")) {
        return new Response(
          JSON.stringify({
            samples: [
              {
                slug: "kdna-whitepaper",
                title: "KDNA 白皮书",
                version: "1.0.2",
                language: "zh-CN",
                fileName: "kdna-whitepaper-1.0.2.zh-CN.kdna",
                sha256: "sha256:e344944a53f8d4bb2ca40a8d42bcd3c104e3067bfa92dce99e327cbc5aed40aa",
              },
            ],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(zhBytes, { status: 200 });
    });

    delete (globalThis as unknown as { __TAURI__?: unknown }).__TAURI__;
    const listed = await listBundledSamples({
      fetchImpl: fetchMock as unknown as typeof fetch,
      httpBase: "http://127.0.0.1:8765",
    });
    expect(listed).toHaveLength(1);
    expect(listed[0].slug).toBe("kdna-whitepaper");

    const selected = await selectBundledSample("kdna-whitepaper", {
      fetchImpl: fetchMock as unknown as typeof fetch,
      httpBase: "http://127.0.0.1:8765",
    });
    expect(selected).not.toBeNull();
    expect(selected?.openInput.kind).toBe("bytes");
    expect(selected?.sizeBytes).toBe(zhBytes.byteLength);

    // Tauri desktop IPC path returns opaque selectionId without raw paths
    const invokeMock = vi.fn(async (cmd: string) => {
      if (cmd === "list_bundled_samples") {
        return [
          {
            slug: "kdna-whitepaper-en",
            title: "KDNA Whitepaper",
            version: "1.0.2",
            language: "en",
            fileName: "kdna-whitepaper-1.0.2.en.kdna",
            sizeBytes: 2843386,
            sha256: "sha256:6da515820eed210508d72a4ddbf68f7052cb180afe592c64e85e9a3fbb60c49e",
          },
        ];
      }
      if (cmd === "select_bundled_sample") {
        return {
          selectionId: "kdna-sel-wp-en",
          fileName: "kdna-whitepaper-1.0.2.en.kdna",
          sizeBytes: 2843386,
          sha256: "sha256:6da515820eed210508d72a4ddbf68f7052cb180afe592c64e85e9a3fbb60c49e",
        };
      }
      return null;
    });
    (globalThis as unknown as { __TAURI__?: unknown }).__TAURI__ = { core: { invoke: invokeMock } };
    try {
      const ipcList = await listBundledSamples();
      expect(ipcList).toHaveLength(1);
      expect(ipcList[0].slug).toBe("kdna-whitepaper-en");
      const ipcSel = await selectBundledSample("kdna-whitepaper-en");
      expect(ipcSel?.selectionId).toBe("kdna-sel-wp-en");
      expect(ipcSel?.openInput.kind).toBe("selection");
    } finally {
      delete (globalThis as unknown as { __TAURI__?: unknown }).__TAURI__;
    }
  });
});
