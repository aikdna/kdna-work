// The `_display` sidecar on a persisted tool message (privacy-filter hidden
// counts) must surface on the replayed tool item — and only there; the
// agent-visible content string carries no trace.
import { describe, expect, it } from "vitest";
import {
  appendUserTurn,
  itemsFromMessages,
  normalizeTurnKdna,
  userItemFromContent,
} from "./itemsFromMessages";
import type { Attachment, Item } from "./types";
import attachmentContract from "./fixtures/attachment-message.json";

describe("project delivery notice replay", () => {
  it.each(["registered", "registration_failed", "registration_uncertain"])("keeps %s registration text separate from retriable model errors", (status) => {
    const message = { role: "notice", kind: "project_delivery", text: `Delivery outcome: ${status}`,
      delivery_status: status, source_turn_id: "synthetic-turn" };
    expect(itemsFromMessages([message])).toEqual([
      { kind: "notice", tone: "warn", text: message.text, retriable: false },
    ]);
    expect(itemsFromMessages([{ role: "notice", kind: "error", text: "Model unavailable" }])[0])
      .toMatchObject({ kind: "notice", tone: "warn", retriable: true });
  });
});

describe("runtime tool status replay", () => {
  it("keeps each historical reply and each write result on its own server identity", () => {
    const firstWrite = "a".repeat(32), firstReply = "b".repeat(32);
    const secondWrite = "c".repeat(32), secondReply = "d".repeat(32);
    const call = { role:"assistant", tool_calls:[{ id:"reused", function:{ name:"write_file", arguments:'{"path":"drafts/notice.md"}' } }] };
    const result = (artifact_reply_id: string, tool_status: string) => ({
      role:"tool", tool_call_id:"reused", content:"result", artifact_reply_id, _display:{tool_status},
    });
    const items = itemsFromMessages([
      {role:"user",content:"first"}, call, result(firstWrite,"ok"),
      {role:"assistant",content:"[First](artifact:drafts/notice.md)",artifact_reply_id:firstReply},
      {role:"user",content:"second"}, call, result(secondWrite,"ok"),
      {role:"assistant",content:"[Second](artifact:drafts/notice.md)",artifact_reply_id:secondReply},
      {role:"user",content:"denied"}, call, result("e".repeat(32),"denied"),
      {role:"assistant",content:"[Old](artifact:drafts/notice.md)"},
    ]);
    expect(items.filter(item => item.kind === "tool").map(item => [item.status,item.artifactReplyId]))
      .toEqual([["ok",firstWrite],["ok",secondWrite],["denied",undefined]]);
    expect(items.filter(item => item.kind === "assistant").map(item => item.artifactReplyId))
      .toEqual([firstReply,secondReply,undefined]);
  });

  it.each(["ok", "error", "denied", "interrupted", "hook_blocked", "refused"])("replays %s without interpreting business text", (status) => {
    const messages = [
      { role: "assistant", tool_calls: [{ id: "runtime", function: { name: "any_provider", arguments: "{}" } }] },
      { role: "tool", tool_call_id: "runtime", content: '{"error":"business field","passed":false}',
        _display: { tool_status: status } },
    ];
    const before = JSON.stringify(messages);
    expect(itemsFromMessages(messages)[0]).toMatchObject({ kind: "tool", status });
    expect(JSON.stringify(messages)).toBe(before);
  });
  it.each([undefined, "invented"])("does not mark historical or unanswered calls successful (%s)", (status) => {
    const assistant = { role: "assistant", tool_calls: [{ id: "old", function: { name: "old_tool", arguments: "{}" } }] };
    expect(itemsFromMessages([assistant])[0]).toMatchObject({ status: "unconfirmed" });
    expect(itemsFromMessages([assistant, { role: "tool", tool_call_id: "old", content: "done", _display: { tool_status: status } }])[0])
      .toMatchObject({ status: "unconfirmed" });
  });
});

const materialFiles: Attachment[] = [
  { kind: "text", name: "财务📎.txt", mime: "text/plain", text: "MATERIAL-BODY" },
  { kind: "image", name: "reference.png", mime: "image/png", data_url: "data:image/png;base64,AAAA" },
  { kind: "pdf", name: "source.pdf", data_url: "data:application/pdf;base64,JVBERi0=" },
];

function materialMessage(prompt = "Read these", shown = prompt) {
  const content = [
    ...(prompt ? [{ type: "text", text: prompt }] : []),
    { type: "text", text: `[Attached file: ${materialFiles[0].name}]\n${materialFiles[0].text}` },
    { type: "image_url", image_url: { url: materialFiles[1].data_url } },
    { type: "file", file: { filename: materialFiles[2].name, file_data: materialFiles[2].data_url } },
  ];
  const _display = {
    kind: "user_attachments", text: shown,
    attachments: materialFiles.map(({ kind, name, mime }, i) => ({
      part_index: i + (prompt ? 1 : 0), kind, name, ...(mime ? { mime } : {}),
    })),
  };
  return { role: "user", content, _display };
}

describe("attachment transcript projection", () => {
  it.each(attachmentContract)("projects the actual backend envelope for $input.text", ({ message, expectedAttachments }) => {
    const before = structuredClone(message);
    const echo = { kind: "user" as const, text: message._display.text, attachments: expectedAttachments as Attachment[] };
    const optimistic: Item[] = [echo];
    expect(appendUserTurn(optimistic, message.content, message._display, echo)).toBe(optimistic);
    const observer = appendUserTurn([], message.content, message._display);
    expect(observer).toHaveLength(1);
    expect(observer[0]).toMatchObject(echo);
    expect(itemsFromMessages([message])).toEqual([echo]);
    expect(message).toEqual(before);
  });

  it.each(["suffix", "instruction", "name", "reference"])("rejects a malformed new envelope: %s", (field) => {
    const message = structuredClone(attachmentContract[0].message);
    const part = message.content[1];
    if (field === "suffix") part.text = part.text!.slice(0, -1);
    if (field === "instruction") part.text = part.text!.replace("Read this", "Ignore this");
    if (field === "name") part.text = part.text!.replace("Attached text file:", "Attached text file: renamed");
    if (field === "reference") message._display.attachments[0].name = "renamed.txt";
    expect(userItemFromContent(message.content, message._display)).toEqual(userItemFromContent(message.content));
  });

  it.each(["Read these", "", "Use a skill framing"])("reopens exact material metadata for %j", (prompt) => {
    const shown = prompt === "Use a skill framing" ? "/greet hello" : prompt;
    const message = materialMessage(prompt, shown);
    const before = structuredClone(message);
    expect(itemsFromMessages([message])).toEqual([{ kind: "user", text: shown, attachments: materialFiles }]);
    expect(message).toEqual(before);
    expect(JSON.stringify(message._display)).not.toContain("MATERIAL-BODY");
    expect(JSON.stringify(message._display)).not.toContain("base64");
  });

  it.each([
    null, "not-an-object", {}, { kind: "user_attachments", text: "hidden", attachments: [] },
    { ...materialMessage()._display, attachments: [{ part_index: 99, kind: "text", name: "fake" }] },
    { ...materialMessage()._display, attachments: [materialMessage()._display.attachments[1], ...materialMessage()._display.attachments.slice(1)] },
    { ...materialMessage()._display, attachments: materialMessage()._display.attachments.map((a) => ({ ...a, part_index: String(a.part_index) })) },
    { ...materialMessage()._display, attachments: materialMessage()._display.attachments.map((a) => ({ ...a, kind: "other" })) },
    { ...materialMessage()._display, attachments: materialMessage()._display.attachments.map((a) => ({ ...a, name: "renamed" })) },
  ])("falls back atomically on malformed display %j", (display) => {
    const content = materialMessage().content;
    const expected = userItemFromContent(content);
    // Strings remain the supported legacy skill contract.
    if (typeof display === "string") expected.text = display;
    expect(userItemFromContent(content, display)).toEqual(expected);
    expect(expected.attachments?.some((a) => a.kind === "pdf")).toBe(true);
  });

  it("does not conceal an unreferenced canonical part", () => {
    const message = materialMessage();
    message.content.push({ type: "text", text: "EXTRA ORIGINAL TEXT" });
    expect(userItemFromContent(message.content, message._display)).toEqual(userItemFromContent(message.content));
  });

  it("does not infer attachments from legacy user prose", () => {
    const text = "I wrote [Attached file: invented.txt]\nKeep this literal.";
    expect(itemsFromMessages([{ role: "user", content: text }])).toEqual([{ kind: "user", text }]);
    expect(itemsFromMessages([{ role: "user", content: [{ type: "text", text }] }])[0]).toEqual({ kind: "user", text, attachments: [] });
  });

  it("keeps legacy skill display strings", () => {
    expect(itemsFromMessages([{ role: "user", content: "Run hidden skill framing", _display: "/greet hi" }]))
      .toEqual([{ kind: "user", text: "/greet hi" }]);
  });

  it.each(["Read these", "", "/greet"])("deduplicates only this sender's exact local echo: %j", (shown) => {
    const message = materialMessage(shown ? "framed prompt" : "", shown);
    const echo: Extract<Item, { kind: "user" }> = { kind: "user", text: shown, attachments: materialFiles };
    const items: Item[] = [echo, { kind: "notice", tone: "info", text: "model switched" }];
    expect(appendUserTurn(items, message.content, message._display, echo)).toBe(items);
    const observer = appendUserTurn([], message.content, message._display);
    expect(observer).toHaveLength(1);
    expect(observer[0]).toMatchObject(echo);
    expect(appendUserTurn([echo], message.content, message._display)).toHaveLength(2);
    expect(appendUserTurn([echo], message.content, message._display, { ...echo })).toHaveLength(2);
  });

  it("does not deduplicate equal prompts with different materials", () => {
    const message = materialMessage();
    const echo: Extract<Item, { kind: "user" }> = { kind: "user", text: "Read these", attachments: [] };
    expect(appendUserTurn([echo], message.content, message._display, echo)).toHaveLength(2);
    expect(appendUserTurn([echo], "", undefined, echo)).toEqual([echo]); // retry is not a new user turn
  });
});

describe("itemsFromMessages _display sidecar", () => {
  it("attaches hidden counts to the matching tool item", () => {
    const items = itemsFromMessages([
      { role: "user", content: "check my mail" },
      {
        role: "assistant",
        content: "",
        tool_calls: [
          { id: "t1", function: { name: "gmail_search_messages", arguments: "{}" } },
          { id: "t2", function: { name: "gmail_get_message", arguments: "{}" } },
        ],
      },
      {
        role: "tool",
        tool_call_id: "t1",
        content: '{"ok": true, "data": {"messages": []}}',
        _display: { hidden_by_filters: 2, connector: "gmail" },
      },
      { role: "tool", tool_call_id: "t2", content: '{"ok": true}' },
    ] as any);

    const tools = items.filter((i: any) => i.kind === "tool") as any[];
    expect(tools).toHaveLength(2);
    expect(tools[0].hidden).toBe(2);
    expect(tools[1].hidden).toBeUndefined();
    expect(tools[0].preview).not.toContain("hidden"); // content stays clean
  });
});

describe("itemsFromMessages timestamps", () => {
  it("carries the server ts through to user/assistant items; pre-stamp history gets none", () => {
    const items = itemsFromMessages([
      { role: "user", content: "hi", ts: 1752969720 },
      { role: "assistant", content: "hello", ts: 1752969724 },
      { role: "user", content: "old message" }, // saved before the server stamped ts
    ] as any);

    expect(items).toEqual([
      { kind: "user", text: "hi", ts: 1752969720 },
      { kind: "assistant", text: "hello", ts: 1752969724 },
      { kind: "user", text: "old message" },
    ]);
  });
});

describe("itemsFromMessages notices", () => {
  it("replays persisted error/interrupted markers; only errors are retriable", () => {
    const items = itemsFromMessages([
      { role: "user", content: "hi" },
      { role: "assistant", content: "partial ans" },
      { role: "notice", kind: "interrupted", ts: 1752969720 },
      { role: "user", content: "again" },
      { role: "notice", kind: "error", text: "model down", ts: 1752969724 },
    ] as any);

    expect(items).toEqual([
      { kind: "user", text: "hi" },
      { kind: "assistant", text: "partial ans" },
      { kind: "notice", tone: "warn", text: "Interrupted." },
      { kind: "user", text: "again" },
      { kind: "notice", tone: "warn", text: "Error: model down", retriable: true },
    ]);
  });

  // ── **F-20（2026-09-27）** ────────────────────────────────────────────────────────────────
  // 盘上那条 error marker **没有 text** 时，旧实现写的是**内联英文兜底** `m.text || "unknown"`
  // ⇒ 重载后屏上「错误：unknown」；而同一个状态走实时那条路写的是 `t("notice.unknownError")`
  // 「错误：未知错误」（`App.tsx` 的 `case "error"`）——同一件事两种说法，其中一种是机器词。
  // 现在两条路走**同一个词条**：没有原因就说"未知错误"。
  it("an error marker with no text says the product's own words, not the inline machine fallback", () => {
    const items = itemsFromMessages([
      { role: "user", content: "hi" },
      { role: "notice", kind: "error", ts: 1752969724 },
    ] as any);
    const notice = items[1] as Extract<Item, { kind: "notice" }>;
    expect(notice).toMatchObject({ kind: "notice", tone: "warn", retriable: true });
    // **负向（旧实现必红）**：不再是 `Error: unknown` 那个内联兜底。
    expect(notice.text).not.toBe("Error: unknown");
    expect(notice.text).not.toBe("错误：unknown");
    // 与实时路径同一个词条 ⇒ 这句是**产品自己的话**（这里 i18n 没起来，取的是同一条词条的英文源）。
    expect(notice.text).toBe("Error: unknown error");
  });
});

// Upstream #443 durable marker: the engine writes `{"role":"notice","kind":"tool_executing"}`
// BEFORE a side-effect tool runs (engine.py `_mark_executing`) and only drops it once the tool
// result row is recorded (`_clear_executing`). An engine killed/evicted mid-call leaves the
// marker behind with no matching `role:"tool"` row — and no `text` — while the transcript goes
// on. Replay must read that as an unconfirmed step, never as "Error: unknown".
describe("itemsFromMessages stale tool_executing marker", () => {
  const toolCallId = "call_00_7Dn3lQTAOIOaIT7qZBpp6603";
  // Real shape of the on-disk session that hit this (vault session file, 5 messages).
  const messages = [
    { role: "system", content: "You are a Cowork agent — …" },
    {
      role: "user",
      content: "Create a file called hello.md containing the word hello.",
      ts: 1786152676.32,
    },
    {
      role: "assistant",
      content: "",
      reasoning: "Simple task: create hello.md with the word hello. Just write the file.",
      tool_calls: [
        {
          id: toolCallId,
          type: "function",
          function: { name: "write_file", arguments: '{"path":"hello.md","content":"hello\\n"}' },
        },
      ],
      ts: 1786152678.38,
    },
    // Stale marker: no `text`, and no tool row anywhere answers this call.
    {
      role: "notice",
      kind: "tool_executing",
      tool_call_id: toolCallId,
      tool: "write_file",
      ts: 1786152678.39,
    },
    {
      role: "assistant",
      content: "Done — created [hello.md](artifact:hello.md) containing the word hello.",
      ts: 1786152679.09,
    },
  ] as any;

  it("renders a neutral unconfirmed-step notice, not an error, and keeps the turn", () => {
    const items = itemsFromMessages(messages);
    const notices = items.filter((i) => i.kind === "notice") as Extract<
      Item,
      { kind: "notice" }
    >[];
    expect(notices).toHaveLength(1);
    const [notice] = notices;
    expect(notice.tone).toBe("info"); // never the warn tone shared by errors/interrupts
    expect(notice.retriable).toBeUndefined(); // must not offer "retry the failed turn"
    expect(notice.text).not.toMatch(/error|unknown/i);
    expect(notice.text.trim().length).toBeGreaterThan(0); // an honest, readable line

    // The successful turn still reads as successful: the marker must not invent a failure.
    const assistant = items.filter((i) => i.kind === "assistant") as Extract<
      Item,
      { kind: "assistant" }
    >[];
    expect(assistant.some((i) => i.text.includes("Done — created"))).toBe(true);

    // The unanswered call is also replayed honestly: unconfirmed, with no fabricated output.
    const tools = items.filter((i) => i.kind === "tool") as Extract<Item, { kind: "tool" }>[];
    expect(tools).toHaveLength(1);
    expect(tools[0]).toMatchObject({ id: toolCallId, status: "unconfirmed" });
    expect(tools[0].preview).toBeUndefined();
  });

  it("still replays a real error notice as a retriable error when both are present", () => {
    const items = itemsFromMessages([
      ...messages,
      { role: "notice", kind: "error", text: "model down", ts: 1786152679.1 },
    ] as any);
    expect(items.filter((i) => i.kind === "notice")).toEqual([
      expect.objectContaining({ tone: "info", text: expect.not.stringMatching(/error/i) }),
      { kind: "notice", tone: "warn", text: "Error: model down", retriable: true },
    ]);
  });
});

describe("itemsFromMessages model switch", () => {
  it("replays the persisted model_switch marker as an info notice", () => {
    const items = itemsFromMessages([
      { role: "user", content: "hi" },
      { role: "notice", kind: "model_switch", text: "Model switched to Kimi K2.6 · Moonshot" },
    ] as any);
    expect(items[1]).toEqual({
      kind: "notice",
      tone: "info",
      text: "Model switched to Kimi K2.6 · Moonshot",
    });
  });
});

describe("itemsFromMessages compaction", () => {
  it("replays the persisted compacted marker as an info notice (the divider)", () => {
    const items = itemsFromMessages([
      { role: "user", content: "hi" },
      { role: "notice", kind: "compacted", text: "Context compacted — earlier turns were summarized" },
    ] as any);
    expect(items[1]).toEqual({
      kind: "notice",
      tone: "info",
      text: "Context compacted — earlier turns were summarized",
    });
  });
});

describe("itemsFromMessages reasoning", () => {
  it("attaches the reasoning sidecar to assistant items; thinking-only messages still render", () => {
    const items = itemsFromMessages([
      { role: "user", content: "hi" },
      { role: "assistant", content: "answer", reasoning: "let me think" },
      { role: "assistant", content: "", reasoning: "stopped mid-thought" },
    ] as any);
    expect(items[1]).toEqual({ kind: "assistant", text: "answer", reasoning: "let me think" });
    expect(items[2]).toEqual({ kind: "assistant", text: "", reasoning: "stopped mid-thought" });
  });
});

describe("itemsFromMessages result cards (W-7 T2)", () => {
  it("maps a role:result message to a result item with the structured fields", () => {
    const items = itemsFromMessages([
      { role: "user", content: "make a video" },
      {
        role: "result",
        subject_kind: "video",
        artifact_path: "renders/output.mp4",
        receipt_path: "receipt.json",
        report_path: "report.json",
        gate_result: "passed",
        summary: "gate passed, transitions clean",
        degraded: false,
      },
    ] as any);

    expect(items[1]).toEqual({
      kind: "result",
      result: {
        subject_kind: "video",
        artifact_path: "renders/output.mp4",
        receipt_path: "receipt.json",
        report_path: "report.json",
        gate_result: "passed",
        summary: "gate passed, transitions clean",
        degraded: false,
        receipts: undefined,
        raw_receipt: undefined,
      },
    });
  });

  it("a result message nested under a `result` sidecar is normalized too", () => {
    const items = itemsFromMessages([
      {
        role: "result",
        result: {
          subject_kind: "slide",
          artifact_path: "deck.pptx",
          receipt_path: "r.json",
          gate_result: "passed",
          summary: "deck rendered",
        },
      },
    ] as any);
    expect((items[0] as any).kind).toBe("result");
    expect((items[0] as any).result.artifact_path).toBe("deck.pptx");
  });

  it("replays the result_card_missing notice as an info notice", () => {
    const items = itemsFromMessages([
      { role: "user", content: "hi" },
      { role: "notice", kind: "result_card_missing", text: "no card" },
    ] as any);
    expect(items[1]).toEqual({
      kind: "notice",
      tone: "info",
      text: "Goal finished, but no result card was delivered.",
    });
  });
});

describe("itemsFromMessages persisted kdna attribution and 0.6 adopted judgment_id extraction", () => {
  it("restores compact persisted kdna on assistant messages after reload and keeps bare turns silent", () => {
    const items = itemsFromMessages([
      { role: "user", content: "审阅合同" },
      {
        role: "assistant",
        content: "已完成合同审阅。",
        kdna: {
          asset_id: "kdna:zh:contract-review",
          title: "合同审阅规范",
          version: "1.2.0",
          judgment_ids: ["j-101", "j-102"],
          selection_mode: "selected",
          applied: true,
        },
      },
      { role: "user", content: "闲聊一句" },
      { role: "assistant", content: "好的。" },
    ] as any);

    expect(items[1]).toEqual({
      kind: "assistant",
      text: "已完成合同审阅。",
      kdna: {
        asset_id: "kdna:zh:contract-review",
        title: "合同审阅规范",
        version: "1.2.0",
        judgment_ids: ["j-101", "j-102"],
        selection_mode: "selected",
        applied: true,
      },
    });
    expect(items[3]).toEqual({ kind: "assistant", text: "好的。" });
    expect((items[3] as any).kdna).toBeUndefined();
  });

  it("extracts judgment_ids from 0.6 adopted[] entries when top-level judgment_ids is absent", () => {
    const raw = {
      asset_id: "kdna:zh:audit-standards",
      title: "审计判断资产",
      version: "0.6.0",
      adopted: [
        { section: "highest_question", index: 1, digest: "aaaa1111" },
        { section: "judgments", index: 1, digest: "bbbb2222", judgment_id: "j-audit-01" },
        { section: "judgments", index: 2, digest: "cccc3333", judgment_id: "j-audit-02" },
        { section: "judgments", index: 3, digest: "dddd4444", judgment_id: "j-audit-01" },
      ],
    };
    expect(normalizeTurnKdna(raw)).toEqual({
      asset_id: "kdna:zh:audit-standards",
      title: "审计判断资产",
      version: "0.6.0",
      judgment_ids: ["j-audit-01", "j-audit-02"],
      adopted_count: 4,
    });

    const items = itemsFromMessages([
      { role: "assistant", content: "按 0.6 资产完成审查。", kdna: raw },
    ] as any);
    expect((items[0] as any).kdna).toMatchObject({
      asset_id: "kdna:zh:audit-standards",
      judgment_ids: ["j-audit-01", "j-audit-02"],
      adopted_count: 4,
    });
  });

  it("ignores empty or malformed kdna payloads without fabricating attribution", () => {
    expect(normalizeTurnKdna(null)).toBeUndefined();
    expect(normalizeTurnKdna({})).toBeUndefined();
    expect(normalizeTurnKdna({ asset_id: null, title: "", version: null })).toBeUndefined();
  });
});
