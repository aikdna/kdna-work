// UI 状态契约 — the consistency suite (阶段 15 修复单 C).
//
// The contract file is a DERIVED ARTIFACT: `scripts/gui_states_contract.mjs` enumerates every
// surface / persona / card / state from the code, and this suite re-derives it and compares. A
// state that exists on screen but not in the contract (阶段 13's D36 「继续」 P0) turns this red.
//
// It also pins the parts that must not be quietly weakened: the header, the "every state names the
// code fact it came from" rule, and the uncovered list — the uncovered count is a RESULT, not a
// budget, so nothing here may make it shrink for looks.
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { CONTRACT, GATES, REPO, runContract } from "./contract.utils";

interface ContractState {
  id: string;
  category: string;
  label: string;
  present: boolean;
  derived_from: { file: string; symbol: string; handle: string }[];
  handles: string[][];
  covered_by: Record<string, string[]>;
  uncovered: boolean;
  absent_because?: string;
  render_path?: string;
}

interface Contract {
  _generated: Record<string, string>;
  generated_from: { sources: { file: string; exists: boolean }[] };
  states: ContractState[];
  summary: {
    enumerated: number;
    present: number;
    absent: number;
    covered: number;
    uncovered: number;
    uncovered_ids: string[];
    absent_ids: string[];
    gates: Record<string, { files: number; states: number }>;
  };
}

const contract: Contract = JSON.parse(readFileSync(CONTRACT, "utf8"));

describe("UI state contract — generated from code, re-derived by the gate", () => {
  it("is byte-identical to what the code generates", () => {
    const { status, out } = runContract(["--check"]);
    expect(out).toContain("OK — the file on disk is exactly what the code generates.");
    expect(status).toBe(0);
  });

  it("says out loud that it is generated, and how to regenerate it", () => {
    expect(contract._generated.warning).toMatch(/GENERATED/);
    expect(contract._generated.warning).toContain("不要手工编辑");
    expect(contract._generated.update).toContain("npm run contract:update");
    expect(contract._generated.check).toContain("npm run contract:check");
    expect(contract._generated.gate_entry).toContain("make lint-gui");
  });

  it("gives every state the code fact it was derived from, in a file that exists", () => {
    for (const s of contract.states) {
      expect(s.derived_from.length, `${s.id} has no derived_from`).toBeGreaterThan(0);
      for (const d of s.derived_from) {
        expect(d.file, `${s.id} names no file`).toBeTruthy();
        expect(d.handle, `${s.id} names no handle`).toBeTruthy();
        expect(existsSync(join(REPO, d.file)), `${s.id} names ${d.file}, which is not there`).toBe(
          true,
        );
      }
      if (!s.present) expect(s.absent_because, `${s.id} is absent without saying why`).toBeTruthy();
    }
  });

  it("counts what it found, and lists every state no gate covers", () => {
    const s = contract.summary;
    expect(s.enumerated).toBe(contract.states.length);
    expect(s.present + s.absent).toBe(s.enumerated);
    expect(s.covered + s.uncovered).toBe(s.present);
    const uncoveredNow = contract.states.filter((x) => x.present && x.uncovered).map((x) => x.id);
    const coveredNow = contract.states.filter((x) => x.present && !x.uncovered).map((x) => x.id);
    expect(s.uncovered_ids).toEqual([...uncoveredNow].sort());
    expect(s.uncovered_ids.length).toBe(s.uncovered);
    expect(coveredNow.length).toBe(s.covered);
    // The uncovered list is a result: dropping a state from it would change the ids, and the ids
    // are pinned by the generator — this case fails if a state is quietly re-classified.
    for (const id of s.uncovered_ids) {
      expect(contract.states.find((x) => x.id === id)?.covered_by).toEqual({});
    }
    for (const gate of Object.keys(s.gates)) expect(GATES).toContain(gate);
  });

  it("never certifies itself: no coverage evidence comes from the contract's own files", () => {
    for (const st of contract.states) {
      for (const evidence of Object.values(st.covered_by).flat()) {
        expect(evidence).not.toContain("ui-states");
        expect(evidence).not.toContain("gui_states_contract");
      }
    }
  });

  it("records coverage as a census in the gate file, never as a file:line coordinate", () => {
    // 阶段 A 收口 补 (2026-09-21). This file is GENERATED, so evidence that pins a coordinate goes
    // red on any refactor that only moves lines: CI run 35584783085 did exactly that
    // (`task.state.failed`, `scripts/gui_visual_check.cjs:640` → `:71`). The evidence is therefore
    // a census of the gate file — `<file> ×N (handle: …)` — and the hole that opens (a copy of the
    // same handle elsewhere no longer moves a coordinate) is closed by N itself, which DOES move.
    // Both directions are exercised against real files in contract.negative.test.ts (e)/(e2)/(e3).
    let seen = 0;
    for (const st of contract.states) {
      for (const evidence of Object.values(st.covered_by).flat()) {
        seen += 1;
        expect(evidence, `${st.id}: the evidence still carries a line coordinate`).not.toMatch(
          /:\d+ /,
        );
        expect(evidence, `${st.id}: the evidence carries no census: ${evidence}`).toMatch(
          / ×\d+ \(handle: /,
        );
      }
    }
    expect(seen, "no coverage evidence at all — the census check proved nothing").toBeGreaterThan(
      0,
    );
  });

  it("carries the D36 task-session exemption and preserves the ordinary hidden-persona fallback", () => {
    const d36 = contract.states.find((x) => x.id === "session.dispatched-task.factory-default-thread");
    expect(d36, "the D36 state is not enumerated").toBeTruthy();
    expect(d36!.present).toBe(true);
    expect(d36!.uncovered).toBe(false);
    // The state is pinned to the code that makes it true — including the exemption itself.
    const handles = d36!.derived_from.map((d) => d.handle);
    expect(handles).toContain('if (disabled && !taskThread && agent !== "cowork") {\n      switchAgent("cowork");\n    }');
    expect(handles).toContain("const taskThread = taskThreadRef.current === sessionId;");
    expect(handles).toContain('const disabled = registered ? !registered.enabled\n      : (agent === "chat" && !surfaces.chat) || (agent === "code" && !surfaces.code);');
    expect(handles).toContain("taskThreadRef.current = task.session_id");
    expect(handles).toContain('task.session_agent || "code"');
    expect(d36!.handles).toContainEqual(["data-session", "__task__"]);
    expect(d36!.handles).toContainEqual(["data-agent", '"code"']);
    // …and a gate that watches the thread over time, not one that looks once.
    expect(Object.keys(d36!.covered_by)).toContain("e2e");
    expect(Object.keys(d36!.covered_by)).toContain("journey");
  });

  it("derives the persistent project-create surface from its live open binding and closed guard", () => {
    const wizard = contract.states.find((s) => s.id === "surface.project-create");
    expect(wizard?.present).toBe(true);
    expect(wizard?.render_path).toBe("kdna-work/surfaces/gui/src/App.tsx → kdna-work/surfaces/gui/src/projectWizard.tsx");
    expect(wizard?.derived_from).toContainEqual({
      file: "kdna-work/surfaces/gui/src/App.tsx",
      symbol: 'open={surface === "project-create"} → <ProjectWizard>',
      handle: 'open={surface === "project-create"}',
    });
    expect(wizard?.derived_from).toContainEqual({
      file: "kdna-work/surfaces/gui/src/projectWizard.tsx",
      symbol: "closed open prop does not render the surface",
      handle: "if (!open) return null;",
    });
    expect(wizard?.handles).toContainEqual(["wizard-name"]);
  });

  it("enumerates the vocabulary the task asked for, by name", () => {
    const ids = new Set(contract.states.map((s) => s.id));
    for (const surface of [
      "session",
      "scheduled",
      "integrations",
      "audit",
      "inbox",
      "updates",
      "persona",
      "settings",
      "kdna",
      "goals",
      "employees",
      "tasks",
      "project-create",
    ]) {
      expect(ids.has(`surface.${surface}`), `surface ${surface} is missing`).toBe(true);
    }
    for (const persona of ["cowork", "chat", "code"]) {
      expect(ids.has(`persona.${persona}`), `persona ${persona} is missing`).toBe(true);
    }
    expect(ids.has("surface.factory-default")).toBe(true);
    for (const state of ["queued", "running", "answered", "failed", "taken_over", "cancelled"]) {
      expect(ids.has(`task.state.${state}`), `task state ${state} is missing`).toBe(true);
    }
    for (const action of ["open", "takeover", "cancel"]) {
      expect(ids.has(`task.action.${action}`), `task action ${action} is missing`).toBe(true);
    }
    for (const kind of ["approval", "question", "directory", "plan"]) {
      expect(ids.has(`prompt.kind.${kind}`), `prompt kind ${kind} is missing`).toBe(true);
      for (const form of ["full_card", "compact_row", "parked_inbox"]) {
        expect(ids.has(`prompt.${kind}.${form}`), `${kind}/${form} is missing`).toBe(true);
      }
    }
    for (const id of [
      "review.verdict.allow",
      "review.verdict.ask",
      "review.verdict.deny",
      "review.hesitation",
      "review.no-objection",
      "review.not-independent",
      "review.not-reached",
      "review.breaker.paused",
    ]) {
      expect(ids.has(id), `${id} is missing`).toBe(true);
    }
    for (const id of [
      "provenance.origin.agent",
      "provenance.origin.unknown",
      "provenance.unknown.file-absent",
      "provenance.unknown.no-record",
    ]) {
      expect(ids.has(id), `${id} is missing`).toBe(true);
    }
  });
});
