// UI 状态契约 — the negative controls (阶段 15 修复单 C).
//
// A gate that cannot be made red is not a gate. These cases break the CODE (or hand-edit the
// artifact) inside a throwaway copy of the tree and assert that `contract:check` really fails and
// really names what changed:
//
//   a. a state that exists in the JSON but nowhere in the code  → red, names that state;
//   b. a `data-*` attribute renamed in the code                 → red, names the breakage;
//   c. each D36 session/identity/persona guard independently removed or widened → red by name.
//
// The coverage EVIDENCE half got its own controls in 阶段 A 收口 补 (2026-09-21), because the
// evidence stopped being a `file:line` coordinate and became a census (`<file> ×N (handle: …)`):
//
//   e. every line in a gate file moves (the CI instance, run 35584783085)  → GREEN, byte for byte;
//   e2. the SAME handle is copied into a second place in that file         → red, the census moves
//      (this is the hole the coordinate used to cover by accident — e2 is what closes it);
//   e3. the same handle appears in a DIFFERENT gate file                   → red, the new gate named.
//
// Nothing here touches the real checkout: every write goes into a temp tree that is deleted when
// the suite ends, and the real repo is only ever read.
import { cpSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterAll, describe, expect, it } from "vitest";
import { CONTRACT_REL, REPO, runContract } from "./contract.utils";

const CONTRACT_FILE = join(REPO, CONTRACT_REL);
const APP_REL = "kdna-work/surfaces/gui/src/App.tsx";

//: The parts of the tree the generator reads, plus the gate sources its coverage search scans.
//: Copying only these keeps the negative controls fast and keeps them honest about what they use.
const COPY_PATHS = [
  "kdna-work/surfaces/gui/src",
  "kdna-work/surfaces/gui/e2e",
  "kdna-work/coworker",
  "scripts",
];

const trees: string[] = [];

function throwawayTree(): string {
  const dest = mkdtempSync(join(tmpdir(), "kdna-ui-states-negctl."));
  for (const rel of COPY_PATHS) {
    cpSync(join(REPO, rel), join(dest, rel), { recursive: true });
  }
  trees.push(dest);
  return dest;
}

afterAll(() => {
  for (const t of trees) rmSync(t, { recursive: true, force: true });
});

function checkInTree(dest: string): { status: number; out: string } {
  // The generator resolves its paths relative to --root, so the temp tree is a whole checkout as
  // far as the check is concerned; it also runs through the real CLI entry point.
  return runContract(["--check", "--root", dest]);
}

describe("UI state contract — negative controls (red, then green again)", () => {
  it("accepts a guarded project route but refuses its removal", () => {
    expect(checkInTree(REPO).status).toBe(0);
    const dest = throwawayTree();
    const file = join(dest, APP_REL), before = readFileSync(file, "utf8");
    const after = before.replace('surface === "project" && projectSelection ? (', 'surface === "project-missing" && projectSelection ? (');
    expect(after).not.toBe(before);
    writeFileSync(file, after);
    const result = checkInTree(dest);
    expect(result.status).toBe(1);
    expect(result.out).toContain('"project" is in the surface union but has no render path');
  }, 120_000);

  it.each([
    { name: "a false open prop", replacement: "open={false}" },
    { name: "an open prop bound to an unknown surface", replacement: 'open={surface === "project-missing"}' },
    { name: "the binding copied only into a comment", replacement: 'open={false}', suffix: '\n/* <ProjectWizard open={surface === "project-create"} /> */\n' },
    { name: "the binding copied only into another prop's string", replacement: 'open={false} data-negative-control={\'open={surface === "project-create"}\'}' },
  ])("refuses a persistent project-create route with $name", ({ replacement, suffix = "" }) => {
    const dest = throwawayTree();
    const file = join(dest, APP_REL), before = readFileSync(file, "utf8");
    const binding = 'open={surface === "project-create"}';
    expect(before).toContain(binding);
    const after = before.replace(binding, replacement) + suffix;
    expect(after).not.toBe(before);
    writeFileSync(file, after);
    const result = checkInTree(dest);
    expect(result.status).toBe(1);
    expect(result.out).toContain('"project-create" is in the surface union but has no render path');
  }, 120_000);

  it("refuses the persistent project-create route after its component mount is removed", () => {
    const dest = throwawayTree();
    const file = join(dest, APP_REL), before = readFileSync(file, "utf8");
    const after = before.replace(/<ProjectWizard\b[\s\S]*?\/>/, "{/* negative control: removed wizard mount */}");
    expect(after).not.toBe(before);
    expect(after).not.toContain('open={surface === "project-create"}');
    writeFileSync(file, after);
    const result = checkInTree(dest);
    expect(result.status).toBe(1);
    expect(result.out).toContain('"project-create" is in the surface union but has no render path');
  }, 120_000);

  it("refuses a persistent project-create component that ignores its closed open prop", () => {
    const dest = throwawayTree();
    const file = join(dest, "kdna-work/surfaces/gui/src/projectWizard.tsx"), before = readFileSync(file, "utf8");
    const guard = "if (!open) return null;";
    expect(before).toContain(guard);
    writeFileSync(file, before.replace(guard, `/* negative control: ${guard} */`));
    const result = checkInTree(dest);
    expect(result.status).toBe(1);
    expect(result.out).toContain('"project-create" renders persistent <ProjectWizard> but its component has no closed open guard');
  }, 120_000);

  it("(a) a state that exists only in the JSON is named and refused", () => {
    const dest = throwawayTree();
    const contract = JSON.parse(readFileSync(join(dest, CONTRACT_REL), "utf8"));
    contract.states.push({
      id: "state.fabricated.by-hand",
      category: "surface",
      label: "手工加进来的状态（代码里没有）",
      present: true,
      derived_from: [{ file: APP_REL, symbol: "made up", handle: "nothing produces this" }],
      handles: [["data-made-up"]],
      covered_by: {},
      uncovered: true,
    });
    contract.states.sort((a: { id: string }, b: { id: string }) => (a.id < b.id ? -1 : 1));
    writeFileSync(join(dest, CONTRACT_REL), JSON.stringify(contract, null, 2) + "\n");

    const { status, out } = checkInTree(dest);
    expect(status).toBe(1);
    expect(out).toContain("MISMATCH");
    expect(out).toContain("state in the file but NOT in code: state.fabricated.by-hand");
    // …and the un-modified tree still passes, so the red is caused by the edit.
    expect(checkInTree(REPO).status).toBe(0);
  }, 120_000);

  it("(b) renaming a value the contract enumerates turns it red and names the drift", () => {
    const dest = throwawayTree();
    const typesRel = "kdna-work/surfaces/gui/src/types.ts";
    const types = readFileSync(join(dest, typesRel), "utf8");
    const before = types;
    const after = types.replace('export type PromptKind = "approval" | "question" | "directory" | "plan";', 'export type PromptKind = "approval" | "question" | "folder" | "plan";');
    expect(after, "the rename did not match — the negative control must target real code").not.toBe(before);
    writeFileSync(join(dest, typesRel), after);

    const { status, out } = checkInTree(dest);
    expect(status).toBe(1);
    expect(out).toContain("state in the file but NOT in code: prompt.kind.directory");
    expect(out).toContain("state in code but NOT in the file: prompt.kind.folder");
    expect(out).toContain('PROBLEM [prompt] the kind "folder" is in PromptKind but no websocket event maps to it');
    // Regenerating in that tree follows the code: the state's NAME changes with it.
    runContract(["--write", "--root", dest]);
    const ids = JSON.parse(readFileSync(join(dest, CONTRACT_REL), "utf8")).states.map(
      (s: { id: string }) => s.id,
    );
    expect(ids).toContain("prompt.kind.folder");
    expect(ids).not.toContain("prompt.kind.directory");
  }, 120_000);

  it("(b2) renaming a data-* attribute the states are read from turns it red by name", () => {
    const dest = throwawayTree();
    const viewRel = "kdna-work/surfaces/gui/src/components/TasksView.tsx";
    const view = readFileSync(join(dest, viewRel), "utf8");
    const after = view.replace("data-task-state={task.state}", "data-dispatch-state={task.state}");
    expect(after).not.toBe(view);
    writeFileSync(join(dest, viewRel), after);

    const { status, out } = checkInTree(dest);
    expect(status).toBe(1);
    expect(out).toContain("PROBLEM [tasks] TasksView.tsx no longer publishes data-task-state={task.state}");
  }, 120_000);

  it.each([
    {
      name: "removing the task exemption from the actual fallback branch",
      before: 'if (disabled && !taskThread && agent !== "cowork") {',
      after: 'if (disabled && agent !== "cowork") {',
      handle: 'if (disabled && !taskThread && agent !== "cowork") {\n      switchAgent("cowork");\n    }',
    },
    {
      name: "removing the explicit task-session marker",
      before: "taskThreadRef.current = task.session_id;",
      after: "/* negative control: omitted task marker */",
      handle: "taskThreadRef.current = task.session_id",
    },
    {
      name: "letting a previous task exempt an unrelated current session",
      before: "const taskThread = taskThreadRef.current === sessionId;",
      after: "const taskThread = !!taskThreadRef.current;",
      handle: "const taskThread = taskThreadRef.current === sessionId;",
    },
    {
      name: "opening a task with the wrong default persona",
      before: 'task.session_agent || "code"',
      after: 'task.session_agent || "cowork"',
      handle: 'task.session_agent || "code"',
    },
    {
      name: "allowing ordinary personas that the registry disabled",
      before: 'const disabled = registered ? !registered.enabled',
      after: 'const disabled = registered ? false',
      handle: 'const disabled = registered ? !registered.enabled\n      : (agent === "chat" && !surfaces.chat) || (agent === "code" && !surfaces.code);',
    },
  ])("(c) $name makes the D36 state absent, by name", ({before, after: replacement, handle}) => {
    const dest = throwawayTree();
    const app = readFileSync(join(dest, APP_REL), "utf8");
    expect(app).toContain(handle);
    const after = app.replace(before, replacement);
    expect(after).not.toContain(handle);
    expect(after, "the negative control must actually have changed the file").not.toBe(app);
    writeFileSync(join(dest, APP_REL), after);

    const { status, out } = checkInTree(dest);
    expect(status).toBe(1);
    expect(out).toContain(
      `PROBE FAILED session.dispatched-task.factory-default-thread: ${APP_REL} no longer contains ${JSON.stringify(handle)}`,
    );
    expect(out).toContain(
      "state drifted (same id, different code facts): session.dispatched-task.factory-default-thread",
    );
    // The real checkout's file still says `present: true` — the red comes from the CODE, not from a
    // stale artifact — and regenerating in the broken tree records the loss instead of hiding it.
    const original = JSON.parse(readFileSync(CONTRACT_FILE, "utf8")).states.find(
      (s: { id: string }) => s.id === "session.dispatched-task.factory-default-thread",
    );
    expect(original.present).toBe(true);
    runContract(["--write", "--root", dest]);
    const d36 = JSON.parse(readFileSync(join(dest, CONTRACT_REL), "utf8")).states.find(
      (s: { id: string }) => s.id === "session.dispatched-task.factory-default-thread",
    );
    expect(d36.present).toBe(false);
    expect(d36.covered_by).toEqual({});
    expect(d36.absent_because).toContain(`no ${JSON.stringify(handle)}`);
  }, 120_000);

  it("(d) the check runs the generator, not a memorised list", () => {
    // Rename the artifact's own warning: a hand-run of the generator overwrites it, a comparison
    // against a stale/hand-written file cannot. This is the "recomputed, not transcribed" proof.
    const dest = throwawayTree();
    const text = readFileSync(join(dest, CONTRACT_REL), "utf8");
    writeFileSync(join(dest, CONTRACT_REL), text.replace("GENERATED", "GENERATED-BY-HAND"));
    const { status, out } = checkInTree(dest);
    expect(status).toBe(1);
    expect(out).toContain('"warning": "GENERATED-BY-HAND');
    // Regenerating in that same tree makes it green again, byte for byte.
    const write = runContract(["--write", "--root", dest]);
    expect(write.out).toContain("wrote kdna-work/surfaces/gui/src/ui-states/states.contract.json");
    expect(checkInTree(dest).status).toBe(0);
    expect(readFileSync(join(dest, CONTRACT_REL), "utf8")).toBe(readFileSync(CONTRACT_FILE, "utf8"));
  }, 120_000);

  // ── the coverage evidence is a census, not a coordinate (阶段 A 收口 补, 2026-09-21) ──────────
  //
  // CI run 35584783085 (head d935ac2, job gui) turned this check red with
  // `state drifted (same id, different code facts): task.state.failed` because the visual gate's
  // first mention of `task-state-` + `Failed` had moved from `scripts/gui_visual_check.cjs:640` to
  // `:71`. Nothing about the state, its handlers, its wiring or which gate exercises it had
  // changed — the previous unit had rewired twelve `goto`/`reload` calls. (e) replays exactly that
  // shape and pins the new answer: GREEN. (e2)/(e3) pin the half a bare census would otherwise
  // lose, so the repair cannot be read as "the evidence no longer notices anything".

  it("(e) moving every line in a gate file keeps the check green, byte for byte", () => {
    const dest = throwawayTree();
    const gateRel = "scripts/gui_visual_check.cjs";
    const gate = readFileSync(join(dest, gateRel), "utf8");
    // 250 lines of refactor padding above every existing occurrence: with the old `file:line`
    // evidence this alone was a red (the coordinate of `task-state-` + `Failed` moved).
    const padding = Array.from(
      { length: 250 },
      () => "// refactor padding (negative control e: lines move, nothing else does)",
    ).join("\n");
    const after = `${padding}\n${gate}`;
    expect(after, "the negative control must actually have changed the file").not.toBe(gate);
    writeFileSync(join(dest, gateRel), after);

    const { status, out } = checkInTree(dest);
    expect(out, "the padded tree must not report drift").not.toContain("MISMATCH");
    expect(status, out.slice(-800)).toBe(0);
    // …and the artifact is not merely tolerated, it is INVARIANT under the move: regenerating in
    // that tree reproduces the committed bytes exactly.
    runContract(["--write", "--root", dest]);
    expect(readFileSync(join(dest, CONTRACT_REL), "utf8")).toBe(readFileSync(CONTRACT_FILE, "utf8"));
  }, 120_000);

  it("(e2) copying the SAME handle a second time in that file is named, via the census", () => {
    const dest = throwawayTree();
    const gateRel = "scripts/gui_visual_check.cjs";
    const gate = readFileSync(join(dest, gateRel), "utf8");
    const after = `${gate}\n// negative control e2: a second copy of the token pair task-state- + "failed"\n`;
    expect(after).not.toBe(gate);
    writeFileSync(join(dest, gateRel), after);

    const { status, out } = checkInTree(dest);
    expect(status).toBe(1);
    expect(out).toContain("state drifted (same id, different code facts): task.state.failed");
    // The evidence moves because a MEASURED number moved — one more occurrence of the
    // discriminating literal in that file — not because a line number shifted.
    expect(out).toMatch(/-\s+"scripts\/gui_visual_check\.cjs ×2 \(handle: task-state- \+ \\"failed\\"\)"/);
    expect(out).toMatch(/\+\s+"scripts\/gui_visual_check\.cjs ×3 \(handle: task-state- \+ \\"failed\\"\)"/);
    // The un-modified tree still passes, so the red is caused by the copy.
    expect(checkInTree(REPO).status).toBe(0);
  }, 120_000);

  it("(e3) the same handle appearing in ANOTHER gate file is named as a new gate", () => {
    const dest = throwawayTree();
    const axeRel = "scripts/gui_axe_audit.cjs";
    const axe = readFileSync(join(dest, axeRel), "utf8");
    // `state: "failed"` is one of the handle sets the contract derives for task.state.failed. It
    // currently appears in no axe file, so the audit contributes no evidence for that state — this
    // write is the state being "moved somewhere else" and must not pass silently.
    const after = `${axe}\n// negative control e3: this gate now names the state: "failed"\n`;
    expect(after).not.toBe(axe);
    writeFileSync(join(dest, axeRel), after);

    const { status, out } = checkInTree(dest);
    expect(status).toBe(1);
    expect(out).toContain("state drifted (same id, different code facts): task.state.failed");
    expect(out).toMatch(/\+\s+"scripts\/gui_axe_audit\.cjs ×1 \(handle: state: \\"failed\\"\)"/);
  }, 120_000);
});
