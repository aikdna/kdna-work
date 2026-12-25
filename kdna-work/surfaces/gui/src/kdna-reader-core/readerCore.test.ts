import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { inflateRawSync } from "node:zlib";
import { aeskw, gcm } from "@noble/ciphers/aes";
import { scryptAsync } from "@noble/hashes/scrypt.js";
import { describe, expect, it } from "vitest";
import { PUBLIC_READ_POLICY, createPublicReadHost, createPublicReadSource } from "./read-source.mjs";
import { createProtectedReadHost } from "./protected-read-host.mjs";
import { isNonTypableDeviceSlot, selectDefaultUnlockSlotIndex } from "./protection.mjs";
import { formatCreatorLabel, judgmentBrakeRibbonView } from "./reading-language.js";
import { questionNavigation } from "./state-model.mjs";
import { MAX_KDNA_DROP_BYTES } from "../openFile";
import {
  VIEW_STYLE_CATALOG,
  VIEW_STYLE_PROFILES,
  VIEW_STYLE_STORAGE_KEY,
  WORK_KEYCHAIN_MAX_BUDGET,
  BrowserWorkerReadSource,
  WorkKeychainSidecarReadSource,
  applyViewStyleToDocument,
  assetView,
  bindJudgmentDrawers,
  buildSpecimenModel,
  buildTopologyScene,
  bytesToBase64,
  createReadSession,
  expansionView,
  extractSpecimenProfile,
  getLanguage,
  getViewStylePrefs,
  inspectExternalKdnaUnlock,
  issueDepth,
  judgmentContextView,
  judgmentView,
  listSectionRanges,
  onLanguageChange,
  onViewStyleChange,
  projectProblemNavigation,
  renderJudgmentOverview,
  renderPage,
  renderSpecimenPage,
  resolveSectionHeaders,
  resolveViewStyle,
  setLanguage,
  setViewStylePrefs,
  t,
  toggleAllJudgmentDrawers,
  unlockExternalKdnaBytes,
  wholeView,
} from "./index";
import type {
  AssetView,
  ExpansionHandle,
  ReadEnvelope,
  ReadEnvelopeNode,
  ReaderSource,
} from "./types";

const encoder = new TextEncoder();

// ---------------------------------------------------------------------------
// Helpers: canonical CBOR + stored ZIP builder for pure-JS RFC-0018 fixtures
// ---------------------------------------------------------------------------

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
  throw new Error(`Unsupported CBOR value in test fixture: ${String(value)}`);
}

const CRC32_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let i = 0; i < 256; i += 1) {
    let c = i;
    for (let bit = 0; bit < 8; bit += 1) {
      c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1);
    }
    table[i] = c >>> 0;
  }
  return table;
})();

function zipCrc32(bytes: Uint8Array): number {
  let crc = 0xffffffff;
  for (let i = 0; i < bytes.length; i += 1) {
    crc = CRC32_TABLE[(crc ^ bytes[i]) & 0xff] ^ (crc >>> 8);
  }
  return (crc ^ 0xffffffff) >>> 0;
}

function buildStoredZip(members: Array<{ name: string; bytes: Uint8Array }>): Uint8Array {
  const locals: Uint8Array[] = [];
  const centrals: Uint8Array[] = [];
  let offset = 0;

  for (const member of members) {
    const nameBytes = encoder.encode(member.name);
    const data = member.bytes;
    const crc = zipCrc32(data);
    const local = new Uint8Array(30 + nameBytes.length + data.length);
    const lv = new DataView(local.buffer);
    lv.setUint32(0, 0x04034b50, true);
    lv.setUint16(4, 20, true);
    lv.setUint16(6, 0, true);
    lv.setUint16(8, 0, true);
    lv.setUint32(14, crc, true);
    lv.setUint32(18, data.length, true);
    lv.setUint32(22, data.length, true);
    lv.setUint16(26, nameBytes.length, true);
    lv.setUint16(28, 0, true);
    local.set(nameBytes, 30);
    local.set(data, 30 + nameBytes.length);
    locals.push(local);

    const central = new Uint8Array(46 + nameBytes.length);
    const cv = new DataView(central.buffer);
    cv.setUint32(0, 0x02014b50, true);
    cv.setUint16(4, 20, true);
    cv.setUint16(6, 20, true);
    cv.setUint16(8, 0, true);
    cv.setUint16(10, 0, true);
    cv.setUint32(16, crc, true);
    cv.setUint32(20, data.length, true);
    cv.setUint32(24, data.length, true);
    cv.setUint16(28, nameBytes.length, true);
    cv.setUint16(30, 0, true);
    cv.setUint16(32, 0, true);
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

async function buildProtectedSingleSlotContainer({
  password,
  plaintext,
  tamperTag = false,
}: {
  password: string;
  plaintext: Uint8Array;
  tamperTag?: boolean;
}): Promise<Uint8Array> {
  const assetUid = "01955555-7777-7000-8000-000000000001";
  const assetId = "asset:test:library-loan-policy";
  const assetVersion = "1.0.0";
  const salt = new Uint8Array(16).fill(0x2a);
  const iv = new Uint8Array(12).fill(0x1b);
  const cek = new Uint8Array(32).fill(0x3c);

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
  const tag = Uint8Array.from(sealed.subarray(sealed.length - 16));
  if (tamperTag) tag[0] ^= 0xff;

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
        kdf_params: { N: 32768, r: 8, p: 1, salt: bytesToBase64(salt) },
        wrap: "AES-256-KW",
        wrapped_key: bytesToBase64(wrappedKey),
      },
    ],
    iv: bytesToBase64(iv),
    tag: bytesToBase64(tag),
    ciphertext: bytesToBase64(ciphertext),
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

// ---------------------------------------------------------------------------
// Helpers: realistic KDNA 0.6.0 read envelopes for projection & dual-source tests
// ---------------------------------------------------------------------------

const TEST_TUPLE = {
  container: "0.6.0",
  payload_profile: "kdna.payload.judgment",
  payload_version: "0.5.1",
  core: "kdna.core/0.8.2",
  ir: "kdna.canonical-ir/0.6.1",
  runtime: "kdna.runtime-capsule/0.3.1",
  plan: "kdna.consumption-plan/0.3.1",
  host: "kdna.agent-host/0.3.1",
  trace: "kdna.judgment-trace/0.3.1",
  read: "kdna.read/0.7.0-candidate",
};

function makeLibraryLoanEnvelopes({
  conditionOwnerKind = "exception",
  conditionOwnerId = "exception:closed-day",
  includeConditionNode = true,
  effectKind = "replace_limit",
  includeReplacementStatement = true,
}: {
  conditionOwnerKind?: "exception" | "judgment" | "asset";
  conditionOwnerId?: string;
  includeConditionNode?: boolean;
  effectKind?: "replace_limit" | "waive";
  includeReplacementStatement?: boolean;
} = {}) {
  const assetId = "asset:work:library-circulation";
  const assetVersion = "1.2.0";
  const judgmentId = "judgment:due-date-return";
  const secondJudgmentId = "judgment:overdue-fee";
  const appliesScope = { kind: "judgments", judgment_refs: [judgmentId] };

  const boundaryVal = {
    id: "boundary:due-date",
    effect: "limit",
    statement: "借阅图书须在到期日 18:00 前归还至主馆。",
    declared_by: "actor:librarian",
    applies_to: appliesScope,
    exception_refs: ["exception:closed-day"],
  };

  const replacementBoundary = includeReplacementStatement
    ? {
        id: "boundary:next-open-day",
        effect: "limit",
        statement: "顺延至下一个开馆日 18:00 前归还，不计逾期。",
        declared_by: "actor:librarian",
        applies_to: appliesScope,
        exception_refs: [],
      }
    : {
        id: "boundary:next-open-day-missing",
        effect: "limit",
        statement: "",
        declared_by: "actor:librarian",
        applies_to: appliesScope,
        exception_refs: [],
      };

  const exceptionVal = {
    id: "exception:closed-day",
    boundary_ref: "boundary:due-date",
    statement: "顺延至下一个开馆日归还。",
    applies_to: appliesScope,
    when: { kind: "condition", id: "cond:closed-day" },
    effect:
      effectKind === "waive"
        ? { kind: "waive" }
        : { kind: "replace_limit", replacement: replacementBoundary },
  };

  const conditionVal = {
    id: "cond:closed-day",
    owner_ref: { kind: conditionOwnerKind, id: conditionOwnerId },
    expression: { kind: "interpreted", statement: "到期日阅览室闭馆" },
  };

  const assetDeclarationNode = {
    id: "node:asset",
    role: "asset_declaration",
    target: { kind: "asset", id: assetId },
    owner: { kind: "asset", id: assetId },
    value: {
      asset_id: assetId,
      asset_uid: "01955555-7777-7000-8000-000000000002",
      version: assetVersion,
      judgment_version: "1.0.0",
      title: "图书借阅与归还判断集",
      summary: "面向读者的图书归还时限、顺延例外与逾期判定规则。",
      languages: ["zh-CN"],
      scope: { statement: "主馆普通纸质藏书借阅流程" },
      declarations: {
        highest_question: { state: "provided", value: "如何准确判定图书归还时限与例外顺延？" },
        boundaries: { state: "none" },
      },
      attributions: {
        state: "provided",
        value: [{ role: "creator", actor_ids: ["actor:librarian"], statement: "图书管理处编写" }],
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
                        { name: "title", value: { kind: "text", value: "归还与顺延" } },
                        { name: "start_judgment_ref", value: { kind: "text", value: judgmentId } },
                      ],
                    },
                    {
                      kind: "record",
                      fields: [
                        { name: "title", value: { kind: "text", value: "逾期处置" } },
                        { name: "start_judgment_ref", value: { kind: "text", value: secondJudgmentId } },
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
  };

  const actorNode = {
    id: "node:actor:librarian",
    role: "actor",
    target: { kind: "actor", id: "actor:librarian" },
    owner: { kind: "asset", id: assetId },
    value: { id: "actor:librarian", kind: "organization", name: "主馆流通部" },
  };

  const judgmentVal = {
    id: judgmentId,
    focus: "图书到期日如何按时归还？",
    parent_ref: null,
    form: "conclusion",
    answer_kind: "guidance",
    core_expression: {
      kind: "authored",
      statement: "普通借阅图书须在到期日闭馆前完成归还，遇法定闭馆日按具名例外顺延。",
    },
    method: {
      method: "criteria_comparison",
      components: [
        {
          id: "comp:due-rule",
          role: "judgment_criterion",
          method: "criteria_comparison",
          statement: "以借阅系统记录的到期日 18:00 为常规截止点。",
        },
      ],
      bindings: [],
    },
    boundaries: { state: "provided", value: [boundaryVal] },
    exceptions: { state: "provided", value: [exceptionVal] },
    misuse: { state: "none" },
    reason_refs: ["reason:1"],
    material_refs: [],
  };

  const judgmentNode = {
    id: `node:${judgmentId}`,
    role: "judgment",
    target: { kind: "judgment", id: judgmentId },
    owner: { kind: "asset", id: assetId },
    value: judgmentVal,
  };

  const reasonNode = {
    id: "node:reason:1",
    role: "reason",
    target: { kind: "reason", id: "reason:1" },
    owner: { kind: "judgment", id: judgmentId },
    value: {
      id: "reason:1",
      judgment_ref: judgmentId,
      role: "support",
      statement: "避免读者因场馆闭馆被动承担违约责任。",
    },
  };

  const judgmentHandle: ExpansionHandle = {
    handle_id: "handle:judgment:due-date-return",
    target: { kind: "judgment", id: judgmentId },
    anchor: { kind: "asset" },
  };

  const materialHandle: ExpansionHandle = {
    handle_id: "handle:material:glossary",
    target: { kind: "material", id: "material:glossary" },
    anchor: { kind: "asset" },
  };

  const catalog = [
    { judgment_id: judgmentId, focus: "图书到期日如何按时归还？", parent_ref: null },
    { judgment_id: secondJudgmentId, focus: "逾期后如何计费与申诉？", parent_ref: null },
  ];

  const commonHeader = {
    status: "ready",
    contract: "kdna.read/0.7.0-candidate",
    tuple: TEST_TUPLE,
    snapshot_id: "snap:library-001",
    asset: {
      asset_id: assetId,
      asset_version: assetVersion,
      judgment_version: "1.0.0",
    },
    digests: {
      A: { observed: "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" },
      C: { observed: "sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc" },
      E: { observed: "sha256:eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee" },
    },
    states: {
      core: "valid",
      interpretation: "complete",
      confirmation: "claimed_unverified",
      read_permission: "allowed",
      action_authorization: "not_evaluated",
    },
    receipt: { receipt_id: "receipt:library-001" },
    budget: { limit_bytes: 1_000_000, used_bytes: 2048 },
    diagnostics: [],
    omissions: [],
  };

  const wholeEnvelope: ReadEnvelope = {
    ...commonHeader,
    mode: "whole_asset",
    content: {
      catalog,
      declarations: [assetDeclarationNode, actorNode],
      closure: [],
      expansion_handles: [judgmentHandle, materialHandle],
      asset_index: [
        {
          target: { kind: "material", id: "material:glossary" },
          owner: { kind: "asset", id: assetId },
          display_name: "开馆日定义",
          body_delivery: "deferred",
          handle_id: materialHandle.handle_id,
        },
      ],
      relationships: [
        {
          id: "rel:due-to-overdue",
          kind: "qualify",
          statement: "闭馆顺延例外优先于逾期计费判定。",
          participants: [
            { judgment_ref: judgmentId, role: "qualifier" },
            { judgment_ref: secondJudgmentId, role: "qualified" },
          ],
        },
      ],
      missing: [],
    },
  };

  const catalogEnvelope: ReadEnvelope = {
    ...commonHeader,
    mode: "catalog",
    content: {
      catalog,
      declarations: [assetDeclarationNode],
      closure: [],
      expansion_handles: [],
      missing: [],
    },
  };

  const selectionClosure: ReadEnvelopeNode[] = [
    judgmentNode,
    reasonNode,
    {
      id: "node:boundary:due-date",
      role: "boundary",
      activation: { kind: "always" },
      owner: { kind: "judgment", id: judgmentId },
      owner_judgment_id: judgmentId,
      target: { kind: "boundary", id: "boundary:due-date" },
      value: boundaryVal,
    },
  ];
  if (includeReplacementStatement && effectKind === "replace_limit") {
    selectionClosure.push({
      id: "node:boundary:next-open-day",
      role: "boundary",
      activation: { kind: "exception", exception_ref: { kind: "exception", id: "exception:closed-day" } },
      owner: { kind: "judgment", id: judgmentId },
      owner_judgment_id: judgmentId,
      target: { kind: "boundary", id: "boundary:next-open-day" },
      value: replacementBoundary,
    });
  }
  if (includeConditionNode) {
    selectionClosure.push({
      id: "node:cond:closed-day",
      role: "condition",
      owner: { kind: "asset", id: assetId },
      target: { kind: "condition", id: "cond:closed-day" },
      value: conditionVal,
    });
  }

  const selectionEnvelope: ReadEnvelope = {
    ...commonHeader,
    mode: "exact_selection",
    content: {
      catalog,
      selected: {
        asset_id: assetId,
        asset_version: assetVersion,
        judgment_ids: [judgmentId],
      },
      declarations: [assetDeclarationNode, actorNode],
      closure: selectionClosure,
      expansion_handles: [materialHandle],
      relationships: wholeEnvelope.content?.relationships,
      missing: [],
    },
  };

  const expandJudgmentEnvelope: ReadEnvelope = {
    ...commonHeader,
    mode: "expand",
    content: {
      catalog,
      declarations: [assetDeclarationNode, actorNode],
      closure: selectionClosure,
      expansion_handles: [],
      missing: [],
    },
  };

  const expandMaterialEnvelope: ReadEnvelope = {
    ...commonHeader,
    mode: "expand",
    content: {
      catalog,
      declarations: [assetDeclarationNode],
      closure: [
        {
          id: "node:material:glossary",
          role: "material",
          owner: { kind: "asset", id: assetId },
          target: { kind: "material", id: "material:glossary" },
          value: {
            id: "material:glossary",
            kind: "definition",
            term: "开馆日",
            statement: "主馆正常对外提供图书流通服务的工作日或周末。",
            applies_to: { kind: "asset" },
            source_refs: [],
          },
        },
      ],
      expansion_handles: [],
      missing: [],
    },
  };

  return {
    assetId,
    assetVersion,
    judgmentId,
    secondJudgmentId,
    judgmentHandle,
    materialHandle,
    wholeEnvelope,
    catalogEnvelope,
    selectionEnvelope,
    expandJudgmentEnvelope,
    expandMaterialEnvelope,
  };
}

// ---------------------------------------------------------------------------
// 1. Judgment-level exception.when bug fix
// ---------------------------------------------------------------------------

describe("judgment-level exception.when binding and rendering", () => {
  it("resolves exception-owned condition, target boundary, and replacement limit cleanly in zh and en", () => {
    const fx = makeLibraryLoanEnvelopes();
    const asset = assetView(fx.wholeEnvelope, { name: "library.kdna" }, 1_800_000_000_000);
    const j = judgmentView(fx.selectionEnvelope, asset);

    expect(j.exceptions.state).toBe("provided");
    expect(j.exceptions.unlinked).toBe(false);
    expect(j.exceptions.unlinkedItems).toEqual([]);
    expect(j.exceptions.items).toHaveLength(1);

    const ex = j.exceptions.items[0];
    expect(ex.unlinked).toBe(false);
    expect(ex.unlinkedReasons).toEqual([]);
    expect(ex.condition?.id).toBe("cond:closed-day");
    expect(ex.condition?.statement).toBe("到期日阅览室闭馆");
    expect(ex.targetBoundary?.statement).toBe("借阅图书须在到期日 18:00 前归还至主馆。");
    expect(ex.replacement?.statement).toBe("顺延至下一个开馆日 18:00 前归还，不计逾期。");
    // Must not falsely pollute main judgment qualification conditions.
    expect(j.formation).toBeNull();

    const prevLang = getLanguage();
    try {
      setLanguage("zh");
      const zhHtml = judgmentContextView(j, asset);
      expect(zhHtml).toContain("到期日阅览室闭馆");
      expect(zhHtml).toContain("顺延至下一个开馆日 18:00 前归还，不计逾期。");
      expect(zhHtml).toContain("借阅图书须在到期日 18:00 前归还至主馆。");
      expect(zhHtml).not.toContain("本次读取未提供该例外的生效条件");
      expect(zhHtml).not.toContain("data-exception-unlinked");

      setLanguage("en");
      const enHtml = judgmentContextView(j, asset);
      expect(enHtml).toContain("到期日阅览室闭馆");
      expect(enHtml).toContain("顺延至下一个开馆日 18:00 前归还，不计逾期。");
      expect(enHtml).not.toContain("data-exception-unlinked");
    } finally {
      setLanguage(prevLang);
    }
  });

  it("supports same-judgment condition ownership and waive effect", () => {
    const fx = makeLibraryLoanEnvelopes({
      conditionOwnerKind: "judgment",
      conditionOwnerId: "judgment:due-date-return",
      effectKind: "waive",
    });
    const asset = assetView(fx.wholeEnvelope, {}, 1_800_000_000_000);
    const j = judgmentView(fx.selectionEnvelope, asset);

    expect(j.exceptions.unlinked).toBe(false);
    expect(j.exceptions.items[0].condition?.statement).toBe("到期日阅览室闭馆");
    expect(j.exceptions.items[0].replacement).toBeNull();
  });

  it("marks exception explicitly unlinked when condition node is missing from closure", () => {
    const fx = makeLibraryLoanEnvelopes({ includeConditionNode: false });
    const asset = assetView(fx.wholeEnvelope, {}, 1_800_000_000_000);
    const j = judgmentView(fx.selectionEnvelope, asset);

    expect(j.exceptions.unlinked).toBe(true);
    expect(j.exceptions.unlinkedItems).toEqual(["exception:closed-day"]);
    expect(j.exceptions.items[0].condition).toBeNull();
    expect(j.exceptions.items[0].unlinked).toBe(true);
    expect(j.exceptions.items[0].unlinkedReasons).toContain("condition");

    const prevLang = getLanguage();
    try {
      setLanguage("zh");
      const html = judgmentContextView(j, asset);
      expect(html).toContain('data-exception-unlinked="true"');
      expect(html).toContain("本次读取未提供该例外的生效条件");
    } finally {
      setLanguage(prevLang);
    }
  });

  it("fails closed and marks unlinked when condition owner_ref belongs to a different exception", () => {
    const fx = makeLibraryLoanEnvelopes({
      conditionOwnerKind: "exception",
      conditionOwnerId: "exception:other-unrelated",
    });
    const asset = assetView(fx.wholeEnvelope, {}, 1_800_000_000_000);
    const j = judgmentView(fx.selectionEnvelope, asset);

    expect(j.exceptions.unlinked).toBe(true);
    expect(j.exceptions.items[0].condition).toBeNull();
    expect(j.exceptions.items[0].unlinked).toBe(true);
    expect(j.exceptions.items[0].unlinkedReasons).toEqual(["condition"]);
  });

  it("never falls back to j.formation.conditions on foreign-asset id collision or cross-exception condition", () => {
    // Case 1: External asset reference `when.asset` colliding with a local `cond:shared` in j.formation.conditions.
    const fxForeign = makeLibraryLoanEnvelopes();
    const foreignClosure = fxForeign.selectionEnvelope.content!.closure!;
    const foreignJudgmentNode = foreignClosure.find((n) => n.role === "judgment")!;
    const foreignJudgmentVal = foreignJudgmentNode.value as Record<string, unknown>;
    foreignJudgmentVal.core_expression = {
      kind: "authored",
      statement: "到期日为闭馆日时，归还截止时间顺延。",
      qualification_refs: [{ kind: "condition", id: "cond:shared" }],
    };
    const foreignExItem = ((foreignJudgmentVal.exceptions as { value: Array<Record<string, unknown>> }).value)[0];
    foreignExItem.when = {
      kind: "condition",
      id: "cond:shared",
      asset: {
        asset_id: "asset:FOREIGN",
        asset_version: "9.9.9",
        judgment_version: "0.5.1",
      },
    };
    foreignClosure.push({
      id: "node:cond:shared",
      role: "condition",
      owner: { kind: "judgment", id: fxForeign.judgmentId },
      owner_judgment_id: fxForeign.judgmentId,
      target: { kind: "condition", id: "cond:shared" },
      value: {
        id: "cond:shared",
        owner_ref: { kind: "judgment", id: fxForeign.judgmentId },
        expression: { kind: "interpreted", statement: "LOCAL_CONDITION_TEXT_MUST_NOT_LEAK" },
      },
    });
    const foreignAsset = assetView(fxForeign.wholeEnvelope, {}, 1_800_000_000_000);
    const foreignJ = judgmentView(fxForeign.selectionEnvelope, foreignAsset);
    expect(foreignJ.formation?.conditions.some((c) => c.id === "cond:shared")).toBe(true);
    expect(foreignJ.exceptions.items[0].condition).toBeNull();
    expect(foreignJ.exceptions.items[0].unlinked).toBe(true);

    // Case 2: Cross-exception condition `cond:ex2` (owner_ref = exception:ex2) also present in
    // j.formation.conditions via qualification_refs must NOT render under exception:closed-day.
    const fxCross = makeLibraryLoanEnvelopes({
      conditionOwnerKind: "exception",
      conditionOwnerId: "exception:ex2",
    });
    const crossClosure = fxCross.selectionEnvelope.content!.closure!;
    const crossJudgmentNode = crossClosure.find((n) => n.role === "judgment")!;
    const crossJudgmentVal = crossJudgmentNode.value as Record<string, unknown>;
    crossJudgmentVal.core_expression = {
      kind: "authored",
      statement: "到期日为闭馆日时，归还截止时间顺延。",
      qualification_refs: [{ kind: "condition", id: "cond:ex2" }],
    };
    const crossExItem = ((crossJudgmentVal.exceptions as { value: Array<Record<string, unknown>> }).value)[0];
    crossExItem.when = { kind: "condition", id: "cond:ex2" };
    const crossCondNode = crossClosure.find((n) => n.role === "condition")!;
    crossCondNode.target = { kind: "condition", id: "cond:ex2" };
    (crossCondNode.value as Record<string, unknown>).id = "cond:ex2";
    (crossCondNode.value as Record<string, unknown>).expression = {
      kind: "interpreted",
      statement: "EX2_PRIVATE_CONDITION_MUST_NOT_LEAK",
    };

    const crossAsset = assetView(fxCross.wholeEnvelope, {}, 1_800_000_000_000);
    const crossJ = judgmentView(fxCross.selectionEnvelope, crossAsset);
    expect(crossJ.formation?.conditions.some((c) => c.id === "cond:ex2")).toBe(true);
    expect(crossJ.exceptions.items[0].condition).toBeNull();
    expect(crossJ.exceptions.items[0].unlinked).toBe(true);

    const prevLang = getLanguage();
    try {
      setLanguage("zh");
      const foreignHtml = judgmentContextView(foreignJ, foreignAsset);
      const foreignExMatch = foreignHtml.match(/<article class="judgment-exception"[\s\S]*?<\/article>/);
      expect(foreignExMatch?.[0]).toContain('data-exception-unlinked="true"');
      expect(foreignExMatch?.[0]).toContain("本次读取未提供该例外的生效条件");
      expect(foreignExMatch?.[0]).not.toContain("LOCAL_CONDITION_TEXT_MUST_NOT_LEAK");

      const crossHtml = judgmentContextView(crossJ, crossAsset);
      const crossExMatch = crossHtml.match(/<article class="judgment-exception"[\s\S]*?<\/article>/);
      expect(crossExMatch?.[0]).toContain('data-exception-unlinked="true"');
      expect(crossExMatch?.[0]).toContain("本次读取未提供该例外的生效条件");
      expect(crossExMatch?.[0]).not.toContain("EX2_PRIVATE_CONDITION_MUST_NOT_LEAK");
    } finally {
      setLanguage(prevLang);
    }
  });

  it("marks unlinked when replace_limit lacks a usable replacement statement", () => {
    const fx = makeLibraryLoanEnvelopes({ includeReplacementStatement: false });
    const asset = assetView(fx.wholeEnvelope, {}, 1_800_000_000_000);
    const j = judgmentView(fx.selectionEnvelope, asset);

    expect(j.exceptions.unlinked).toBe(true);
    expect(j.exceptions.items[0].condition?.statement).toBe("到期日阅览室闭馆");
    expect(j.exceptions.items[0].replacement).toBeNull();
    expect(j.exceptions.items[0].unlinkedReasons).toEqual(["replacement"]);
  });
});

// ---------------------------------------------------------------------------
// 2. kdna.reading-sections/1 section-headers parsing
// ---------------------------------------------------------------------------

describe("kdna.reading-sections/1 section header resolution", () => {
  it("parses SemanticValue kdna.reading-sections/1 extension into headers and index ranges", () => {
    const fx = makeLibraryLoanEnvelopes();
    const asset = assetView(fx.wholeEnvelope, {}, 1_800_000_000_000);
    const map = resolveSectionHeaders(asset);
    expect(map).not.toBeNull();
    expect(map!.get(0)).toEqual({ num: 1, title: "归还与顺延", range: "" });
    expect(map!.get(1)).toEqual({ num: 2, title: "逾期处置", range: "" });

    const ranges = listSectionRanges(asset);
    expect(ranges).toEqual([
      {
        num: 1,
        title: "归还与顺延",
        range: "01",
        startIndex: 0,
        endIndex: 0,
        judgmentIds: [fx.judgmentId],
      },
      {
        num: 2,
        title: "逾期处置",
        range: "02",
        startIndex: 1,
        endIndex: 1,
        judgmentIds: [fx.secondJudgmentId],
      },
    ]);
  });

  it("preserves explicit custom range labels and computes multi-item ranges", () => {
    const mockAsset = {
      catalog: [
        { id: "j:1", question: "Q1" },
        { id: "j:2", question: "Q2" },
        { id: "j:3", question: "Q3" },
        { id: "j:4", question: "Q4" },
      ],
      extensions: [
        {
          id: "extension:reading-sections",
          definition: "kdna.reading-sections/1",
          value: {
            sections: [
              { title: "第一章 原则", startJudgmentId: "j:1", range: "01-02" },
              { title: "第二章 实务", startJudgmentId: "j:3" },
            ],
          },
        },
      ],
    };
    const ranges = listSectionRanges(mockAsset);
    expect(ranges).toEqual([
      {
        num: 1,
        title: "第一章 原则",
        range: "01-02",
        startIndex: 0,
        endIndex: 1,
        judgmentIds: ["j:1", "j:2"],
      },
      {
        num: 2,
        title: "第二章 实务",
        range: "03-04",
        startIndex: 2,
        endIndex: 3,
        judgmentIds: ["j:3", "j:4"],
      },
    ]);
  });

  it("computes issueDepth safely with parentRef hierarchy and cycle guard", () => {
    const catalog = [
      { id: "j:root", question: "Root", parentRef: null },
      { id: "j:child", question: "Child", parentRef: "j:root" },
      { id: "j:grandchild", question: "Grandchild", parentRef: "j:child" },
      { id: "j:cycA", question: "Cycle A", parentRef: "j:cycB" },
      { id: "j:cycB", question: "Cycle B", parentRef: "j:cycA" },
    ];
    expect(issueDepth(catalog[0], catalog)).toBe(0);
    expect(issueDepth(catalog[1], catalog)).toBe(1);
    expect(issueDepth(catalog[2], catalog)).toBe(2);
    expect(issueDepth(catalog[3], catalog)).toBe(1);
  });
});

// ---------------------------------------------------------------------------
// 3. Pure-JS RFC-0018 single-slot password unlock & refusal
// ---------------------------------------------------------------------------

describe("pure-JS RFC-0018 AEAD password unlock and refusal", () => {
  it("inspects single-slot password container, unlocks with right password, and rejects wrong password/tampered tag", async () => {
    const secretPayload = encoder.encode('{"payload":"library-protected-plaintext"}');
    const containerBytes = await buildProtectedSingleSlotContainer({
      password: "correct-horse-battery-staple",
      plaintext: secretPayload,
    });

    const expectedSaltHash = crypto
      .createHash("sha256")
      .update(new Uint8Array(16).fill(0x2a))
      .digest("hex")
      .slice(0, 16);
    const inspection = inspectExternalKdnaUnlock(containerBytes);
    expect(inspection).not.toBeNull();
    expect(inspection!.slots).toEqual([
      {
        slotIndex: 0,
        slot: "password",
        kdf_profile: "scrypt-sha256",
        saltHash: expectedSaltHash,
      },
    ]);
    expect(inspection!.context?.asset_id).toBe("asset:test:library-loan-policy");

    // BrowserWorkerReadSource + ReadSession detects encrypted container as locked (not generic failure)
    const browserSource = new BrowserWorkerReadSource({ useWorker: false });
    const session = createReadSession(browserSource);
    const openAttempt = await session.open(
      { kind: "bytes", name: "secret.kdna", bytes: containerBytes },
      { permission: "explicit-file-selection" },
    );
    expect(openAttempt.status).toBe("locked");
    if (openAttempt.status === "locked") {
      expect(openAttempt.error.code).toBe("reader.asset-protected");
      expect(openAttempt.bytes).toBeInstanceOf(Uint8Array);
      expect(openAttempt.bytes?.length).toBe(containerBytes.length);
    }

    // Correct password unlocks exact plaintext and produces consumer observation
    const ok = await unlockExternalKdnaBytes({
      bytes: containerBytes,
      password: "correct-horse-battery-staple",
      slotIndex: 0,
    });
    expect(ok.status).toBe("available");
    if (ok.status === "available") {
      expect(new TextDecoder().decode(ok.material.plaintextEntryBytes)).toBe(
        '{"payload":"library-protected-plaintext"}',
      );
      expect(ok.material.observation.kind).toBe("consumer_unlock_observation");
      expect(ok.material.observation.proof).toBe("observation_not_authority");
      expect(ok.material.observation.selection).toEqual({
        slotIndex: 0,
        slot: "password",
        kdf_profile: "scrypt-sha256",
      });
    }

    // Wrong password fails closed with KDNA_KW_INTEGRITY
    const wrong = await unlockExternalKdnaBytes({
      bytes: containerBytes,
      password: "wrong-passphrase",
      slotIndex: 0,
    });
    expect(wrong.status).toBe("failed");
    if (wrong.status === "failed") {
      expect(wrong.code).toBe("KDNA_KW_INTEGRITY");
    }

    // Tampered GCM tag fails closed with KDNA_GCM_AUTH_FAILED
    const tamperedBytes = await buildProtectedSingleSlotContainer({
      password: "correct-horse-battery-staple",
      plaintext: secretPayload,
      tamperTag: true,
    });
    const tampered = await unlockExternalKdnaBytes({
      bytes: tamperedBytes,
      password: "correct-horse-battery-staple",
      slotIndex: 0,
    });
    expect(tampered.status).toBe("failed");
    if (tampered.status === "failed") {
      expect(tampered.code).toBe("KDNA_GCM_AUTH_FAILED");
    }

    await session.close();
    await browserSource.dispose();
  });

  it("fails closed when library-public raw-bytes returns 403 protected_asset_raw_bytes_forbidden", async () => {
    const observedHeaders: Record<string, string>[] = [];
    const observedUrls: string[] = [];
    const fetchMock = async (input: RequestInfo | URL, init?: RequestInit) => {
      observedUrls.push(String(input));
      observedHeaders.push(Object.fromEntries(new Headers(init?.headers).entries()));
      return new Response(
        JSON.stringify({
          ok: false,
          code: "protected_asset_raw_bytes_forbidden",
          error: "protected assets must use /v1/library/protected-read",
        }),
        { status: 403, headers: { "Content-Type": "application/json" } },
      );
    };

    const source = new BrowserWorkerReadSource({
      httpBase: "http://127.0.0.1:9999",
      authToken: "sidecar-test-token",
      fetchImpl: fetchMock,
      useWorker: false,
    });
    const result = await source.open({
      kind: "library-public",
      assetId: "asset:work:1234",
      version: "1.0.0",
    });

    expect(observedUrls[0]).toBe(
      "http://127.0.0.1:9999/v1/library/assets/asset%3Awork%3A1234/1.0.0/raw-bytes",
    );
    expect(observedHeaders[0]["x-kdna-work-token"]).toBe("sidecar-test-token");
    expect(result.status).toBe("denied");
    if (result.status === "denied") {
      expect(result.error?.code).toBe("protected_asset_raw_bytes_forbidden");
    }
    await source.dispose();
  });
});

// ---------------------------------------------------------------------------
// 4. Dual ReadSource isomorphism: BrowserWorkerReadSource vs WorkKeychainSidecarReadSource
// ---------------------------------------------------------------------------

describe("dual ReadSource isomorphism (BrowserWorkerReadSource vs WorkKeychainSidecarReadSource)", () => {
  it("produces 100% isomorphic AssetView, JudgmentView, WholeView, ExpansionView, SpecimenProfile, and HTML", async () => {
    const fx = makeLibraryLoanEnvelopes();
    const fixedNow = () => 1_750_000_000_000;
    const fixedExpiresAt = fixedNow() + 24 * 60 * 60 * 1000;

    // 4a. Envelope-backed inner source simulating Worker projection over exact read_envelopes
    const makeEnvelopeInnerSource = (): ReaderSource<{ name: string; bytes: Uint8Array }> => {
      let currentAsset: AssetView | null = null;
      const handles = new Map<string, ExpansionHandle>([
        [fx.judgmentHandle.handle_id, fx.judgmentHandle],
        [fx.materialHandle.handle_id, fx.materialHandle],
      ]);
      return {
        kind: "public-read",
        policy: { fileBytes: 16 * 1024 * 1024, readBudgetBytes: 4 * 1024 * 1024 },
        async open(file) {
          currentAsset = assetView(
            fx.wholeEnvelope,
            { name: file.name, sha256: fx.wholeEnvelope.digests?.A?.observed },
            fixedExpiresAt,
          );
          return { status: "available", data: { sessionId: "worker-s1", asset: currentAsset } };
        },
        async catalog() {
          return {
            status: "available",
            data: (fx.catalogEnvelope.content?.catalog || []).map((row) => ({
              id: row.judgment_id,
              question: row.focus,
            })),
          };
        },
        async select() {
          return { status: "available", data: judgmentView(fx.selectionEnvelope, currentAsset!) };
        },
        async readAsset() {
          return { status: "available", data: wholeView(fx.wholeEnvelope) };
        },
        async expand(_sessionId, expansionId) {
          const handle = handles.get(expansionId);
          if (!handle) {
            return { status: "unavailable", error: { code: "reader.expansion-handle-unavailable" } };
          }
          const env =
            expansionId === fx.judgmentHandle.handle_id
              ? fx.expandJudgmentEnvelope
              : fx.expandMaterialEnvelope;
          return {
            status: "available",
            data: {
              body: expansionView(env, currentAsset!, handle.target),
              expansionContext: {
                handleId: handle.handle_id,
                anchor: handle.anchor,
                target: handle.target,
                snapshotId: env.snapshot_id,
              },
            },
          };
        },
        async exportOriginal() {
          return { status: "available", data: { name: "library.kdna", bytes: new Uint8Array([1]) } };
        },
        async close() {
          return { status: "available", data: null };
        },
        async dispose() {},
      };
    };

    // 4b. Sidecar mock serving the EXACT same read_envelopes via POST /v1/library/protected-read
    const sidecarCalls: Array<{
      url: string;
      token: string | null;
      body: Record<string, unknown>;
    }> = [];
    const sidecarFetch = async (input: RequestInfo | URL, init?: RequestInit) => {
      const headers = new Headers(init?.headers);
      const body = JSON.parse(String(init?.body || "{}")) as Record<string, unknown>;
      sidecarCalls.push({
        url: String(input),
        token: headers.get("x-kdna-work-token"),
        body,
      });

      let envelope: ReadEnvelope = fx.wholeEnvelope;
      if (body.mode === "catalog") envelope = fx.catalogEnvelope;
      else if (body.mode === "exact_selection") envelope = fx.selectionEnvelope;
      else if (body.mode === "expand") {
        const handle = body.handle as ExpansionHandle | undefined;
        envelope =
          handle?.handle_id === fx.judgmentHandle.handle_id
            ? fx.expandJudgmentEnvelope
            : fx.expandMaterialEnvelope;
      }

      return new Response(
        JSON.stringify({
          ok: true,
          protected: true,
          status: envelope.status,
          envelope,
          entry: {
            asset_id: fx.assetId,
            version: fx.assetVersion,
            file: "library.kdna",
            protected: true,
          },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    };

    const workerSource = new BrowserWorkerReadSource({
      innerSource: makeEnvelopeInnerSource(),
    });
    const sidecarSource = new WorkKeychainSidecarReadSource({
      httpBase: "http://127.0.0.1:8765",
      authToken: "work-local-token",
      fetchImpl: sidecarFetch,
      budgetBytes: 4_000_000, // intentionally above cap to verify clamping to 1_000_000
      now: fixedNow,
    });

    const workerSession = createReadSession(workerSource);
    const sidecarSession = createReadSession(sidecarSource);

    const wOpen = await workerSession.open(
      { kind: "bytes", name: "library.kdna", bytes: new Uint8Array([0x50, 0x4b, 0x03, 0x04]) },
      { permission: "explicit-file-selection" },
    );
    const sOpen = await sidecarSession.open({
      kind: "library-protected",
      assetId: fx.assetId,
      version: fx.assetVersion,
      name: "library.kdna",
    });

    expect(wOpen.status).toBe("available");
    expect(sOpen.status).toBe("available");
    if (wOpen.status !== "available" || sOpen.status !== "available") return;

    // Strip transport-specific protection markers and compare semantic projection 1:1
    const {
      protected: _wp,
      protectionProfile: _wpp,
      protectionSource: _wps,
      ...workerAssetCore
    } = wOpen.data.asset;
    const {
      protected: _sp,
      protectionProfile: _spp,
      protectionSource: _sps,
      ...sidecarAssetCore
    } = sOpen.data.asset;
    expect(sidecarAssetCore).toEqual(workerAssetCore);
    expect(sOpen.data.asset.protected).toBe(true);
    expect(sOpen.data.asset.protectionSource).toBe("work-keychain-sidecar");

    // Catalog, Whole, Exact Selection (with exception.when), Expand, Specimen Profiles
    const [wCat, sCat] = await Promise.all([workerSession.catalog(), sidecarSession.catalog()]);
    expect(sCat).toEqual(wCat);

    const [wWhole, sWhole] = await Promise.all([
      workerSession.readAsset(),
      sidecarSession.readAsset(),
    ]);
    expect(sWhole).toEqual(wWhole);

    const [wSel, sSel] = await Promise.all([
      workerSession.select(fx.judgmentId),
      sidecarSession.select(fx.judgmentId),
    ]);
    expect(sSel).toEqual(wSel);
    expect(sSel.status === "available" && sSel.data.exceptions.items[0].condition?.statement).toBe(
      "到期日阅览室闭馆",
    );

    const [wExp, sExp] = await Promise.all([
      workerSession.expand(fx.materialHandle.handle_id),
      sidecarSession.expand(fx.materialHandle.handle_id),
    ]);
    expect(sExp).toEqual(wExp);

    const [wProfiles, sProfiles] = await Promise.all([
      workerSession.readSpecimenProfiles([fx.judgmentId]),
      sidecarSession.readSpecimenProfiles([fx.judgmentId]),
    ]);
    expect(sProfiles).toEqual(wProfiles);
    expect(sProfiles.status === "available" && sProfiles.data).toHaveLength(1);
    if (sProfiles.status === "available") {
      expect(sProfiles.data[0].specimenCounts).toEqual({
        boundaries: 1,
        misuses: 0,
        reasons: 1,
      });
    }

    // Rendered HTML and 3D specimen topology match identically across both sources
    if (
      wSel.status === "available" &&
      sSel.status === "available" &&
      wWhole.status === "available" &&
      sWhole.status === "available"
    ) {
      setLanguage("zh");
      expect(judgmentContextView(sSel.data, sOpen.data.asset)).toBe(
        judgmentContextView(wSel.data, wOpen.data.asset),
      );
      expect(renderPage("kernel", sOpen.data.asset, sWhole.data)).toBe(
        renderPage("kernel", wOpen.data.asset, wWhole.data),
      );
      const wModel = buildSpecimenModel(wOpen.data.asset, null, wWhole.data, workerSession.cachedJudgments());
      const sModel = buildSpecimenModel(sOpen.data.asset, null, sWhole.data, sidecarSession.cachedJudgments());
      expect(sModel.archetype).toBe(wModel.archetype);
      expect(sModel.n).toBe(wModel.n);
      const scene = buildTopologyScene(sModel);
      expect(scene).toBeTruthy();
    }

    // Verify Sidecar security invariants:
    // - every call carries X-Kdna-Work-Token
    // - budget strictly clamped to WORK_KEYCHAIN_MAX_BUDGET (1_000_000)
    // - zero Keychain secret/password sent in device-key mode
    // - mode:"expand" passes exact handle and omits selection
    expect(sidecarCalls.length).toBeGreaterThanOrEqual(5);
    for (const call of sidecarCalls) {
      expect(call.url).toBe("http://127.0.0.1:8765/v1/library/protected-read");
      expect(call.token).toBe("work-local-token");
      expect(call.body.budget).toBe(WORK_KEYCHAIN_MAX_BUDGET);
      expect(call.body.password).toBeUndefined();
      expect(call.body.recovery_code).toBeUndefined();
    }
    const expandCall = sidecarCalls.find((c) => c.body.mode === "expand");
    expect(expandCall).toBeDefined();
    expect(expandCall!.body.handle).toEqual(fx.materialHandle);
    expect(expandCall!.body.selection).toBeUndefined();

    // Untrusted handle fails closed without making an extra network call
    const beforeUntrusted = sidecarCalls.length;
    const badExpand = await sidecarSession.expand("handle:forged:not-issued");
    expect(badExpand.status).toBe("unavailable");
    expect(sidecarCalls.length).toBe(beforeUntrusted);

    // Sidecar vault refuses raw webview exportOriginal
    const deniedExport = await sidecarSession.exportOriginal();
    expect(deniedExport.status).toBe("denied");
    if (deniedExport.status === "denied") {
      expect(deniedExport.error?.code).toBe("work.keychain-export-via-vault-only");
    }

    await workerSession.close();
    await sidecarSession.close();
    await workerSource.dispose();
    await sidecarSource.dispose();
  });
});

// ---------------------------------------------------------------------------
// 5. Language bridge & problem navigation
// ---------------------------------------------------------------------------

describe("reader language bridge and problem navigation", () => {
  it("switches zh/en cleanly via setLanguage and notifies listeners without storage coupling", () => {
    const seen: string[] = [];
    const unsubscribe = onLanguageChange((lang) => seen.push(lang));
    const prev = getLanguage();
    try {
      setLanguage("zh");
      expect(t("关联议题")).toBe("关联议题");
      setLanguage("en-US");
      expect(getLanguage()).toBe("en");
      expect(t("关联议题")).toBe("Related judgments");
      expect(seen).toContain("en");
    } finally {
      unsubscribe();
      setLanguage(prev);
    }
  });

  it("filters problem catalogs accurately once SEARCH_MIN_COUNT threshold is met", () => {
    const issues = Array.from({ length: 12 }, (_, idx) => ({
      id: `j:${idx + 1}`,
      question: idx === 4 ? "图书到期日闭馆如何顺延？" : `普通议题 ${idx + 1}`,
    }));
    const unfiltered = projectProblemNavigation(issues, 0, "");
    expect(unfiltered.searchable).toBe(true);
    expect(unfiltered.filtering).toBe(false);
    expect(unfiltered.matches).toHaveLength(12);
    expect(unfiltered.progress).toBe("01 / 12");

    const filtered = projectProblemNavigation(issues, 0, "闭馆");
    expect(filtered.filtering).toBe(true);
    expect(filtered.matches).toHaveLength(1);
    expect(filtered.matches[0].issue.id).toBe("j:5");
    expect(filtered.progress).toBe("1 个匹配");
  });
});

// ---------------------------------------------------------------------------
// 6. KDNA Reader v0.3.7 parity: 8 Atlas view styles, pure-CSS fullscreen icon,
//    specimen statement extraction, and Judgment overview modular drawers
// ---------------------------------------------------------------------------

describe("KDNA Reader v0.3.7 core modules", () => {
  it("exposes all 8 Atlas view-style profiles (L1-L4 Light, D1-D4 Dark) and persists prefs cleanly", () => {
    expect(VIEW_STYLE_CATALOG).toHaveLength(8);
    for (const option of VIEW_STYLE_CATALOG) {
      expect(Object.prototype.hasOwnProperty.call(VIEW_STYLE_PROFILES, option.id)).toBe(true);
    }
    expect(VIEW_STYLE_STORAGE_KEY).not.toMatch(/\bV[0-9]+\b|-v[0-9]+\b/);

    const events: string[] = [];
    const unsub = onViewStyleChange((evt) => events.push(evt.activeStyle));
    try {
      setViewStylePrefs({ lightViewStyle: "warm-paper", darkViewStyle: "spectral-fiber" }, { theme: "light" });
      expect(getViewStylePrefs()).toEqual({
        lightViewStyle: "warm-paper",
        darkViewStyle: "spectral-fiber",
      });
      expect(resolveViewStyle("light")).toBe("warm-paper");
      expect(resolveViewStyle("dark")).toBe("spectral-fiber");
      expect(applyViewStyleToDocument("dark")).toBe("spectral-fiber");
      expect(document.documentElement.dataset.viewStyle).toBe("spectral-fiber");
      expect(events).toContain("warm-paper");
    } finally {
      unsub();
      setViewStylePrefs({ lightViewStyle: "silk-glass", darkViewStyle: "cyan-amber" }, { theme: "light" });
    }
  });

  it("extracts statement inside extractSpecimenProfile for focus-card lead excerpts", () => {
    const profile = extractSpecimenProfile("j:1", {
      kind: "public-current-expansion",
      target: { kind: "judgment", id: "j:1" },
      content: { kind: "text", text: "" },
      assetEntry: {
        data: {
          id: "j:1",
          core_expression: { statement: "常规读者一次最多可借阅 5 册图书。" },
          form: { term: "direct" },
          answer_kind: { term: "conclusion" },
          method: { method: "threshold_check", components: [{ id: "c1" }] },
          boundaries: { state: "provided", value: [{ id: "b1", statement: "仅限常规借阅" }] },
          misuse: { state: "absent" },
          exceptions: { state: "absent" },
        },
      },
      data: {
        tuple: { container: "0.6.0", payload_version: "0.5.1" },
        nodes: [{ role: "reason", value: { id: "r1", judgment_ref: "j:1" } }],
      },
    });
    expect(profile).not.toBeNull();
    expect(profile?.statement).toBe("常规读者一次最多可借阅 5 册图书。");
    expect(profile?.specimenCounts).toEqual({ boundaries: 1, misuses: 0, reasons: 1 });
  });

  it("renders v0.3.7 specimen fullscreen button with pure CSS icon (zero inline <svg>)", () => {
    const mockAsset = {
      id: "asset:test",
      title: "Test Asset",
      version: "1.0.0",
      catalog: [{ id: "j:1", question: "Q1?" }],
      relations: [],
      file: { sha256: "e344944a53f8d4bb2ca40a8d42bcd3c104e3067bfa92dce99e327cbc5aed40aa" },
    } as unknown as AssetView;
    const html = renderSpecimenPage(mockAsset, null);
    expect(html).toContain("data-specimen-fullscreen");
    expect(html).toContain("specimen-fs-icon is-expand");
    expect(html.toLowerCase()).not.toContain("<svg");
  });

  it("renders v0.3.7 judgment folio header and synchronizes expand/collapse all drawers", () => {
    setLanguage("zh");
    const mockAsset = {
      id: "asset:test",
      title: "Test Asset",
      version: "1.0.0",
      catalog: [
        { id: "j:1", question: "Q1?", section: "一 · 定位与起源" },
        { id: "j:2", question: "Q2?", section: "一 · 定位与起源" },
      ],
      data: { asset: { asset_id: "asset:test", asset_version: "1.0.0", judgment_version: "1.0.0" }, nodes: [] },
    } as unknown as AssetView;
    const mockJudgment = {
      id: "j:1",
      currentRead: true,
      question: "Q1?",
      statement: "核心判断陈述。",
      statementSource: "core_expression",
      form: { term: "direct", label: "直接判断" },
      answer: { term: "conclusion", label: "结论" },
      method: { term: "threshold_check", label: "阈值校验", state: "provided", declarationPresence: null, componentCount: 0, bindingCount: 0 },
      components: [],
      bindings: [],
      conditions: [],
      formation: null,
      result: null,
      resultContract: { kind: "text", text: "" },
      nature: { state: "absent", label: "未声明" },
      additional: [],
      subject: { declaration: { state: "absent", label: "未声明" }, actors: [], overridden: false },
      scope: { refinement: { state: "absent", label: "未声明" }, refinementIsAssetScope: true },
      boundaries: { state: "provided", label: "已声明", items: [{ id: "b1", statement: "仅限适用范围" }] },
      exceptions: { state: "absent", label: "未声明" },
      misuse: { state: "absent", label: "未声明" },
      reasons: [],
      materials: [],
      sources: [],
      sourceUses: [],
      relations: [],
      states: {},
      omissions: [],
      coordinates: {},
    } as unknown as import("./types").JudgmentView;

    const html = renderJudgmentOverview(mockAsset, mockJudgment);
    expect(html).toContain("judgment-folio-header");
    expect(html).toContain("01");
    expect(html).toContain("/ 02");
    expect(html).toContain("一 · 定位与起源");
    expect(html).toContain("data-toggle-all-drawers");

    const host = document.createElement("div");
    host.innerHTML = html;
    const unbind = bindJudgmentDrawers(host);
    try {
      const btn = host.querySelector<HTMLButtonElement>("[data-toggle-all-drawers]");
      // KDNA Reader 0.4.0 opens mechanism and boundary drawers by default.
      expect(btn?.getAttribute("aria-expanded")).toBe("true");
      expect(btn?.textContent).toBe("全部收起");

      const closed = toggleAllJudgmentDrawers(host);
      expect(closed).toBe(false);
      expect(btn?.getAttribute("aria-expanded")).toBe("false");
      expect(btn?.textContent).toBe("全部展开");

      const opened = toggleAllJudgmentDrawers(host);
      expect(opened).toBe(true);
      expect(btn?.getAttribute("aria-expanded")).toBe("true");
      expect(btn?.textContent).toBe("全部收起");
    } finally {
      unbind();
    }
  });

  it("verifies KDNA Reader 0.4.0 state-model > 1 search, protection slot routing, and reading-language helpers", () => {
    const twoIssues = [
      { id: "j:1", question: "First issue?" },
      { id: "j:2", question: "Second issue?" },
    ];
    const nav = questionNavigation(twoIssues, "j:1", "alpha", {
      brakesOnly: true,
      brakeIds: new Set(["j:2"]),
      searchableTextById: new Map([["j:2", "alpha brake text"]]),
    });
    expect(nav.searchable).toBe(true);
    expect(nav.brakesOnly).toBe(true);
    expect(nav.filtering).toBe(true);
    expect(nav.rows.map((row) => row.issue.id)).toEqual(["j:2"]);

    const slots = [
      { slot: "phone:x25519v2:abc", kdf_profile: "x25519-hkdf" },
      { slot: "recovery", kdf_profile: "scrypt-sha256" },
    ];
    expect(isNonTypableDeviceSlot(slots[0])).toBe(true);
    expect(isNonTypableDeviceSlot(slots[1])).toBe(false);
    expect(selectDefaultUnlockSlotIndex(slots)).toBe(1);

    const formattedEn = formatCreatorLabel(
      {
        creator: { state: "provided", label: "Alice、Bob", actorIds: ["a:1", "a:2"] },
        actors: [
          { id: "a:1", name: "Alice" },
          { id: "a:2", name: "Bob" },
        ],
      } as unknown as AssetView,
      { language: "en" },
    );
    expect(formattedEn).toBe("Alice, Bob");

    const fx = makeLibraryLoanEnvelopes();
    const asset = assetView(fx.wholeEnvelope, {}, 1_800_000_000_000);
    const j = judgmentView(fx.selectionEnvelope, asset);
    const ribbon = judgmentBrakeRibbonView(j, asset);
    expect(ribbon).toContain("data-safety-brake-ribbon");
    expect(ribbon).toContain("is-qualify");
  });
});

// ---------------------------------------------------------------------------
// Real Container 0.6.0 STORED vs RFC-0024 Tier-1 compressed end-to-end parity
// ---------------------------------------------------------------------------

function inspectZipEntries(archive: Uint8Array): Map<string, { method: number; data: Uint8Array }> {
  const view = new DataView(archive.buffer, archive.byteOffset, archive.byteLength);
  let eocdOffset = -1;
  for (let i = archive.length - 22; i >= Math.max(0, archive.length - 65557); i -= 1) {
    if (view.getUint32(i, true) === 0x06054b50) {
      eocdOffset = i;
      break;
    }
  }
  if (eocdOffset < 0) throw new Error("ZIP EOCD not found");
  const entryCount = view.getUint16(eocdOffset + 10, true);
  let cursor = view.getUint32(eocdOffset + 16, true);
  const decoder = new TextDecoder();
  const entries = new Map<string, { method: number; data: Uint8Array }>();

  for (let i = 0; i < entryCount; i += 1) {
    if (view.getUint32(cursor, true) !== 0x02014b50) {
      throw new Error(`Invalid central directory header at ${cursor}`);
    }
    const method = view.getUint16(cursor + 10, true);
    const compSize = view.getUint32(cursor + 20, true);
    const nameLen = view.getUint16(cursor + 28, true);
    const extraLen = view.getUint16(cursor + 30, true);
    const commentLen = view.getUint16(cursor + 32, true);
    const localOffset = view.getUint32(cursor + 42, true);
    const name = decoder.decode(archive.subarray(cursor + 46, cursor + 46 + nameLen));

    const localNameLen = view.getUint16(localOffset + 26, true);
    const localExtraLen = view.getUint16(localOffset + 28, true);
    const dataStart = localOffset + 30 + localNameLen + localExtraLen;
    const rawSlice = archive.subarray(dataStart, dataStart + compSize);
    const data =
      method === 0
        ? new Uint8Array(rawSlice)
        : method === 8
          ? new Uint8Array(inflateRawSync(rawSlice))
          : (() => {
              throw new Error(`Unexpected ZIP compression method ${method} for ${name}`);
            })();
    entries.set(name, { method, data });
    cursor += 46 + nameLen + extraLen + commentLen;
  }
  return entries;
}

describe("Container 0.6.0 STORED and RFC-0024 Tier-1 compressed reader parity", () => {
  const here = path.dirname(fileURLToPath(import.meta.url));
  const samplesDir = path.resolve(here, "../../../../tests/fixtures/native-060-samples");
  const storedBytes = new Uint8Array(fs.readFileSync(path.join(samplesDir, "reading-room.kdna")));
  const tier1Bytes = new Uint8Array(fs.readFileSync(path.join(samplesDir, "reading-room-tier1.kdna")));

  async function readFullSemantics(
    makeSource: () => ReturnType<typeof createPublicReadSource>,
    name: string,
    bytes: Uint8Array,
  ) {
    const source = makeSource();
    try {
      const opened = await source.open({ name, bytes }, { permission: "explicit-file-selection" });
      expect(opened.status, JSON.stringify(opened)).toBe("available");
      if (opened.status !== "available") throw new Error("open failed");
      const { sessionId, asset } = opened.data;

      const catalog = await source.catalog(sessionId);
      expect(catalog.status, JSON.stringify(catalog)).toBe("available");
      if (catalog.status !== "available") throw new Error("catalog failed");

      const whole = await source.readAsset(sessionId);
      expect(whole.status, JSON.stringify(whole)).toBe("available");
      if (whole.status !== "available") throw new Error("readAsset failed");

      const due = await source.select(sessionId, "judgment:due");
      expect(due.status, JSON.stringify(due)).toBe("available");
      if (due.status !== "available") throw new Error("select judgment:due failed");

      const renew = await source.select(sessionId, "judgment:renew");
      expect(renew.status, JSON.stringify(renew)).toBe("available");
      if (renew.status !== "available") throw new Error("select judgment:renew failed");

      await source.close(sessionId);
      const assetBoundaries = (asset as unknown as { boundaries?: { items?: Array<{ statement?: string }> } })
        .boundaries;
      return {
        assetId: asset.id,
        version: asset.version,
        title: asset.title,
        summary: asset.summary,
        highestQuestion: asset.highestQuestion,
        catalog: catalog.data,
        assetBoundaryStatements: (assetBoundaries?.items || []).map((b) => b.statement ?? ""),
        wholePublicRead: whole.data.publicRead,
        judgments: {
          due: {
            question: due.data.question,
            statement: due.data.statement,
            boundaries: due.data.boundaries.items.map((b) => b.statement ?? ""),
          },
          renew: {
            question: renew.data.question,
            statement: renew.data.statement,
            boundaries: renew.data.boundaries.items.map((b) => b.statement ?? ""),
          },
        },
      };
    } finally {
      await source.dispose();
    }
  }

  it("verifies distinct on-disk wire encodings for STORED vs RFC-0024 Tier-1 fixtures", () => {
    const storedZip = inspectZipEntries(storedBytes);
    const tier1Zip = inspectZipEntries(tier1Bytes);
    const decoder = new TextDecoder();

    const storedManifest = JSON.parse(decoder.decode(storedZip.get("kdna.json")!.data));
    const tier1Manifest = JSON.parse(decoder.decode(tier1Zip.get("kdna.json")!.data));

    expect(storedManifest.format_version).toBe("0.6.0");
    expect(storedManifest.payload.encoding).toBe("strict-cbor-frames");
    expect(storedZip.get("mimetype")?.method).toBe(0);
    expect(storedZip.get("kdna.json")?.method).toBe(0);

    expect(tier1Manifest.format_version).toBe("0.6.0");
    expect(tier1Manifest.payload.encoding).toBe("strict-cbor-frames-compressed/1");
    expect(tier1Zip.get("mimetype")?.method).toBe(0);
    expect(tier1Zip.get("kdna.json")?.method).toBe(8);
    expect(
      tier1Manifest.payload.tables.some((row: { compression?: string }) => row.compression === "deflate-raw"),
    ).toBe(true);
    expect(tier1Bytes.length).toBeLessThan(storedBytes.length);
  });

  it("reads both STORED and RFC-0024 Tier-1 assets losslessly via kdna-reader-core SDK", async () => {
    const storedSemantics = await readFullSemantics(() => createPublicReadSource(), "reading-room.kdna", storedBytes);
    const tier1Semantics = await readFullSemantics(
      () => createPublicReadSource(),
      "reading-room-tier1.kdna",
      tier1Bytes,
    );

    expect(tier1Semantics).toEqual(storedSemantics);
    expect(tier1Semantics.assetId).toBe("asset:reading-room-fixture");
    expect(tier1Semantics.version).toBe("1.0.0");
    expect(tier1Semantics.title).toBe("Reading room rules");
    expect(tier1Semantics.catalog.map((c: { id: string }) => c.id)).toEqual(["judgment:due", "judgment:renew"]);
    expect(tier1Semantics.judgments.due.statement).toBe(
      "A loan due on a closed day may be returned on the next open day.",
    );
    expect(tier1Semantics.judgments.renew.statement).toBe(
      "Renew a loan once if nobody else has reserved the same item.",
    );
  });

  it("reads both STORED and RFC-0024 Tier-1 assets losslessly via vendored production browser bundle", async () => {
    const bundleUrl = pathToFileURL(path.resolve(here, "../../vendor/kdna-reader-browser/public-read.mjs")).href;
    const bundle = (await import(/* @vite-ignore */ bundleUrl)) as {
      createPublicReadSource: typeof createPublicReadSource;
    };

    const storedSemantics = await readFullSemantics(
      () => bundle.createPublicReadSource(),
      "reading-room.kdna",
      storedBytes,
    );
    const tier1Semantics = await readFullSemantics(
      () => bundle.createPublicReadSource(),
      "reading-room-tier1.kdna",
      tier1Bytes,
    );

    expect(tier1Semantics).toEqual(storedSemantics);
    expect(tier1Semantics.assetId).toBe("asset:reading-room-fixture");
    expect(tier1Semantics.judgments.due.statement).toBe(
      "A loan due on a closed day may be returned on the next open day.",
    );
  });
});

describe("16 MiB unified embedded reader file-size ceiling", () => {
  const SIXTEEN_MIB = 16 * 1024 * 1024;

  it("aligns PUBLIC_READ_POLICY, public/protected read hosts, and openFile cap on 16 MiB", () => {
    expect(MAX_KDNA_DROP_BYTES).toBe(SIXTEEN_MIB);
    expect(PUBLIC_READ_POLICY.fileBytes).toBe(SIXTEEN_MIB);
    expect(createPublicReadHost().policy.fileBytes).toBe(SIXTEEN_MIB);
    expect(createProtectedReadHost({ sdk: null }).policy.fileBytes).toBe(SIXTEEN_MIB);
    expect(createPublicReadSource().policy.fileBytes).toBe(SIXTEEN_MIB);
  });

  it("passes > 8 MiB files through BrowserWorkerReadSource pre-check and rejects > 16 MiB fail-closed", async () => {
    let innerCalledBytes = 0;
    const stubInner: ReaderSource<{ name: string; bytes: Uint8Array }> = {
      kind: "public-read",
      policy: { fileBytes: SIXTEEN_MIB, readBudgetBytes: 4 * 1024 * 1024 },
      async open(file) {
        innerCalledBytes = file.bytes.length;
        return { status: "failed", error: { code: "stub-reached" } };
      },
      async catalog() {
        return { status: "failed", error: { code: "stub" } };
      },
      async select() {
        return { status: "failed", error: { code: "stub" } };
      },
      async readAsset() {
        return { status: "failed", error: { code: "stub" } };
      },
      async expand() {
        return { status: "failed", error: { code: "stub" } };
      },
      async exportOriginal() {
        return { status: "failed", error: { code: "stub" } };
      },
      async close() {
        return { status: "available", data: null };
      },
      async dispose() {},
    };

    const source = new BrowserWorkerReadSource({
      policy: { fileBytes: MAX_KDNA_DROP_BYTES },
      innerSource: stubInner,
    });
    expect(source.policy.fileBytes).toBe(SIXTEEN_MIB);

    const nineMiB = new Uint8Array(9 * 1024 * 1024);
    const overEight = await source.open({ kind: "bytes", name: "large.kdna", bytes: nineMiB });
    expect(overEight.status).toBe("failed");
    if (overEight.status === "failed") {
      expect(overEight.error?.code).toBe("stub-reached");
    }
    expect(innerCalledBytes).toBe(9 * 1024 * 1024);

    const overSixteen = await source.open({
      kind: "bytes",
      name: "too-large.kdna",
      bytes: new Uint8Array(SIXTEEN_MIB + 1),
    });
    expect(overSixteen.status).toBe("failed");
    if (overSixteen.status === "failed") {
      expect(overSixteen.error?.code).toBe("reader.file-size-or-type");
    }
  });

  it("aligns public-read-worker policy binding and i18n limit strings on 16 MiB", () => {
    const coreDir = path.dirname(fileURLToPath(import.meta.url));
    const workerSource = fs.readFileSync(path.resolve(coreDir, "public-read-worker.mjs"), "utf8");
    expect(workerSource).toContain("PUBLIC_READ_POLICY");
    expect(workerSource).toContain("fileBytes:PUBLIC_READ_POLICY.fileBytes");

    const hostSource = fs.readFileSync(
      path.resolve(coreDir, "../components/KdnaEmbeddedReader/KdnaReaderHost.tsx"),
      "utf8",
    );
    expect(hostSource).toContain("policy: { fileBytes: MAX_KDNA_DROP_BYTES }");

    const prevLang = getLanguage();
    try {
      setLanguage("en");
      expect(t("文件超过 16 MiB 读取限制。")).toBe("The file exceeds the 16 MiB reading limit.");
      expect(
        t("未取得可读取的文件内容：文件可能为空或超过本阅读器的大小限制。请选择大小符合限制的非空 .kdna 文件。"),
      ).toContain("16 MiB max");
    } finally {
      setLanguage(prevLang);
    }
  });
});
