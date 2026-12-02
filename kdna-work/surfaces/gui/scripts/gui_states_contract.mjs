#!/usr/bin/env node
// UI 状态契约 — GENERATOR（阶段 15 修复单 C，2026-09-20）.
//
// What this is. Every surface, persona, card and state the GUI can be in is enumerated **from the
// code** — constants, unions, `data-*` attributes, `data-testid`s and i18n keys — into one
// machine-readable file:
//
//     kdna-work/surfaces/gui/src/ui-states/states.contract.json
//
// The file is a DERIVED ARTIFACT, not a hand-written list:
//
//     npm run contract:update     # re-derive and write the file (prints what changed)
//     npm run contract:check      # re-derive, compare byte-for-byte, exit 1 on any drift
//
// `contract:check` runs inside `make lint-gui` and in CI's `gui` job, so "a state nobody
// enumerated" is a red gate instead of a silent hole. That hole is not hypothetical: 阶段 13's
// D36 P0 was exactly a state — 点「继续」后停在 `__task__<id>` 线程、agent == code，出厂默认下
// 代码面关闭 — that no gate could see. It is entry
// `session.dispatched-task.factory-default-thread` below, and its code facts are re-probed on
// every run.
//
// Why generated. A hand-written list is a second source of truth: it drifts silently and it can
// never be wrong in the direction that matters ("the screen has a state the list forgot"). Here
// every entry carries the code fact it was derived from, the derivation is re-run by the gate, and
// the coverage half is *measured* (which gate source mentions the state's handles) rather than
// asserted — including the states no gate touches, which are listed and counted out loud.
//
// Why the coverage evidence carries no line number (阶段 A 收口 补, 2026-09-21). The evidence used
// to be `file:line`, and that made a GENERATED artifact depend on a coordinate: run 35584783085
// (head d935ac2) went red with `state drifted … task.state.failed` because the visual gate's first
// mention of `task-state-` + `Failed` moved from `scripts/gui_visual_check.cjs:640` to `:71` — the
// previous unit had rewired twelve `goto`/`reload` calls and nothing about the state or its
// coverage had changed. A census (`<file> ×N (handle: …)`) says the same measurable thing — which
// gate file exercises the state, through which handle set, and how many times — and stays green
// when lines move. The duplication half that a coordinate used to catch by accident is caught on
// purpose now: unlike a line number, the census moves when the SAME handle is copied a second time
// anywhere in the file. Both directions are pinned in `contract.negative.test.ts` (e2/e3).
//
// Usage:
//   node scripts/gui_states_contract.mjs --write             (npm run contract:update)
//   node scripts/gui_states_contract.mjs --check             (npm run contract:check)
//   node scripts/gui_states_contract.mjs --check --root DIR  (re-derive against another tree —
//                                                             used by the negative controls)

import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url)); // .../kdna-work/surfaces/gui/scripts

export const GUI_DIR = "kdna-work/surfaces/gui";
export const CONTRACT_REL = `${GUI_DIR}/src/ui-states/states.contract.json`;
export const GENERATOR_REL = `${GUI_DIR}/scripts/gui_states_contract.mjs`;

//: The contract's own directory. Excluded from the coverage search: the consistency test and the
//: negative controls name every state on purpose, so counting them would let the contract certify
//: itself and report a fictional 100% coverage.
export const CONTRACT_DIR_REL = `${GUI_DIR}/src/ui-states`;

// -- the files the contract is derived from ------------------------------------

const APP = `${GUI_DIR}/src/App.tsx`;
const API = `${GUI_DIR}/src/api.ts`;
const TYPES = `${GUI_DIR}/src/types.ts`;
const APPROVAL_CARD = `${GUI_DIR}/src/components/ApprovalCard.tsx`;
const INBOX_CARD = `${GUI_DIR}/src/components/InboxItemCard.tsx`;
const DIRREQ_CARD = `${GUI_DIR}/src/components/DirectoryRequestCard.tsx`;
const PLAN_CARD = `${GUI_DIR}/src/components/PlanCard.tsx`;
const TASKS_VIEW = `${GUI_DIR}/src/components/TasksView.tsx`;
const EN = `${GUI_DIR}/src/locales/en.ts`;
const ZH = `${GUI_DIR}/src/locales/zh.ts`;
const PY_TASKS = "kdna-work/coworker/tasks.py";
const PY_REVIEW = "kdna-work/coworker/review.py";
const PY_PROVENANCE = "kdna-work/coworker/provenance.py";
const PY_ENGINE = "kdna-work/coworker/engine.py";
const PY_MANAGER = "kdna-work/coworker/server/manager.py";

//: Every file this generator reads. Exported so tests and the negative controls can build a
//: throwaway tree with exactly these inputs, and so the list itself is auditable.
export const SOURCE_FILES = [
  APP,
  API,
  TYPES,
  APPROVAL_CARD,
  INBOX_CARD,
  DIRREQ_CARD,
  PLAN_CARD,
  TASKS_VIEW,
  EN,
  ZH,
  PY_TASKS,
  PY_REVIEW,
  PY_PROVENANCE,
  PY_ENGINE,
  PY_MANAGER,
];

//: The five UI gates a state can be covered by. The vocabulary is deliberately small:
//: vitest / e2e / 视觉(visual) / 旅程(journey) / axe — and an empty `covered_by` means "none",
//: which is what `summary.uncovered_ids` lists and counts.
export const GATE_FILES = [
  { name: "vitest", dir: `${GUI_DIR}/src`, include: /\.test\.tsx?$/, excludeDir: CONTRACT_DIR_REL },
  { name: "e2e", dir: `${GUI_DIR}/e2e`, include: /\.spec\.ts$/ },
  { name: "visual", files: ["scripts/gui_visual_check.cjs"] },
  { name: "journey", files: ["scripts/gui_journey_check.cjs"] },
  { name: "axe", files: ["scripts/gui_axe_audit.cjs"] },
];

export function defaultRepoRoot() {
  return path.resolve(HERE, "..", "..", "..", "..");
}

// -- small helpers -------------------------------------------------------------

function uniq(xs) {
  return [...new Set(xs)];
}

function stripLineComments(text) {
  return text
    .split("\n")
    .map((l) => l.replace(/\/\/.*$/, ""))
    .join("\n");
}

// Only live JSX opening tags may bind a persistent surface. Skip comments/strings, then
// balance attribute expressions so a callback's `>` or another prop's string cannot invent a
// route. This deliberately recognizes only the direct `open={surface === "name"}` form.
const opaqueSourceToken = /\/\*[\s\S]*?\*\/|\/\/[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`/;

function persistentSurfaceBindings(text) {
  const tags = new RegExp(`${opaqueSourceToken.source}|<([A-Z]\\w*)(?=[\\s/>])`, "g");
  const opaque = new RegExp(opaqueSourceToken.source, "y");
  const bindings = [];
  let tag;
  while ((tag = tags.exec(text))) {
    if (!tag[1]) continue;
    let depth = 0;
    const pending = [];
    for (let i = tags.lastIndex; i < text.length; i += 1) {
      opaque.lastIndex = i;
      if (opaque.exec(text)) { i = opaque.lastIndex - 1; continue; }
      if (text[i] === "{") depth += 1;
      else if (text[i] === "}") depth -= 1;
      else if (text[i] === ">" && depth === 0) {
        bindings.push(...pending);
        tags.lastIndex = i + 1;
        break;
      } else if (depth === 0 && /\s/.test(text[i - 1] || "")) {
        const open = text.slice(i).match(/^open\s*=\s*\{\s*surface\s*===\s*"([a-z-]+)"\s*\}/);
        if (open) {
          pending.push({ value: open[1], component: tag[1], handle: open[0] });
          i += open[0].length - 1;
        }
      }
    }
  }
  return bindings;
}

function closedOpenGuard(text) {
  const tokens = new RegExp(`${opaqueSourceToken.source}|(if\\s*\\(\\s*!open\\s*\\)\\s*return\\s+null\\s*;)`, "g");
  let token;
  while ((token = tokens.exec(text))) if (token[1]) return token[1];
  return null;
}

function walk(dir, out = []) {
  if (!fs.existsSync(dir)) return out;
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, entry.name);
    if (entry.isDirectory()) walk(p, out);
    else out.push(p);
  }
  return out;
}

function gateFileList(root, spec) {
  if (spec.files) return spec.files.slice();
  const base = path.join(root, spec.dir);
  return walk(base)
    .map((p) => path.relative(root, p).split(path.sep).join("/"))
    .filter((rel) => spec.include.test(rel))
    .filter((rel) => !(spec.excludeDir && rel.startsWith(spec.excludeDir)))
    .sort();
}

//: The handle forms a component publishes: a literal `data-testid="x"` becomes `"x"` (the way a
//: gate writes it), and a template `` data-testid={`prefix-${…}`} `` becomes the static prefix.
//: Tailwind utility classes are not state markers: `text-warn` says nothing about which card is
//: on screen, so a token starting with one of these prefixes is never a handle.
const UTILITY_CLASS_PREFIXES = new Set([
  "text", "bg", "border", "flex", "space", "mt", "mb", "ml", "mr", "mx", "my", "px", "py", "pt",
  "pb", "pl", "pr", "gap", "grid", "rounded", "shadow", "hover", "focus", "w", "h", "max", "min",
  "inline", "block", "overflow", "cursor", "opacity", "font", "leading", "tracking", "top",
  "bottom", "left", "right", "absolute", "relative", "sticky", "fixed", "hidden", "truncate",
  "uppercase", "transition", "duration", "ease", "animate", "select", "pointer", "whitespace",
  "break", "list", "divide", "ring", "outline", "backdrop", "icon", "btn", "icon-only", "z",
]);

function componentHandles(text) {
  const out = [];
  for (const m of text.matchAll(/data-testid="([^"]+)"/g)) out.push(m[1]);
  for (const m of text.matchAll(/data-testid=\{`([^`]+)`\}/g)) {
    const prefix = m[1].split("${")[0];
    if (prefix) out.push(prefix);
  }
  return uniq(out);
}

//: The slice of source that renders ONE state, and the literal markers that slice publishes: its
//: `data-testid`s, the components it mounts, and its hyphenated class names. Handles are BARE
//: (unquoted) tokens so they match both `data-testid="x"` in the product and `getByTestId("x")` /
//: `".x"` in a gate.
function sliceFrom(text, from, to) {
  const i = text.indexOf(from);
  if (i < 0) return null;
  const j = to ? text.indexOf(to, i + from.length) : -1;
  return text.slice(i, j < 0 ? text.length : j);
}

function markupHandles(slice, { tags = true, dropRoot = false } = {}) {
  const out = [];
  for (const m of slice.matchAll(/data-testid="([^"]+)"/g)) out.push(m[1]);
  for (const m of slice.matchAll(/data-testid=\{`([^`]+)`\}/g)) {
    const prefix = m[1].split("${")[0];
    if (prefix) out.push(prefix);
  }
  if (tags) {
    // A JSX tag (never a TS generic like `Record<string, …>`), and long enough not to collide with
    // ordinary words (`Icon`, `Buttons` were both noise).
    const found = [...slice.matchAll(/<([A-Z][A-Za-z0-9_]*)(?=[\s/>])/g)]
      .map((m) => m[1])
      .filter((t) => t.length >= 8);
    // The form's own root component (`<ApprovalCard` in App.tsx, `<InboxItemCard` in the composer)
    // does not tell one form from another, so it is never a handle.
    out.push(...(dropRoot ? found.slice(1) : found));
  }
  // CSS class tokens, taken from `className=` only (a quoted "react-i18next" is not a class).
  for (const m of slice.matchAll(/className=(?:"([^"]*)"|\{([^}]*)\})/g)) {
    for (const t of (m[1] ?? m[2] ?? "").matchAll(/[a-z][a-z0-9]*(?:-[a-z0-9]+)+/g)) {
      if (!UTILITY_CLASS_PREFIXES.has(t[0].split("-")[0])) out.push(t[0]);
    }
  }
  return uniq(out).filter((h) => h.length >= 5);
}

function escapeRegExp(s) {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

//: Membership test for one handle. Identifier-like handles (a testid, a class, a component name)
//: must appear as a WHOLE token — `clusterButtons` must not satisfy the handle `Buttons`.
function containsHandle(text, handle) {
  // A handle that ends (or starts) with `-` is a template prefix (`task-open-`), i.e. a prefix by
  // construction — it can only be matched as a substring.
  if (/^[A-Za-z][A-Za-z0-9_-]*$/.test(handle) && !handle.endsWith("-") && !handle.startsWith("-")) {
    return new RegExp(`(?<![A-Za-z0-9_-])${escapeRegExp(handle)}(?![A-Za-z0-9_-])`).test(text);
  }
  return text.includes(handle);
}

//: How many times a handle occurs in one text, under EXACTLY the membership rule above. This is
//: the coverage census: it replaces the `file:line` coordinate the evidence used to carry, so a
//: refactor that only moves lines cannot turn the gate red, while copying a handle into a second
//: place still changes a measured number (阶段 A 收口 补, 2026-09-21 — see the header).
function countHandle(text, handle) {
  if (/^[A-Za-z][A-Za-z0-9_-]*$/.test(handle) && !handle.endsWith("-") && !handle.startsWith("-")) {
    const re = new RegExp(`(?<![A-Za-z0-9_-])${escapeRegExp(handle)}(?![A-Za-z0-9_-])`, "g");
    return (text.match(re) || []).length;
  }
  let count = 0;
  for (let i = text.indexOf(handle); i >= 0; i = text.indexOf(handle, i + handle.length)) count += 1;
  return count;
}

//: Two sibling cards (directory request / plan) share markup; a shared token does not tell the
//: two states apart, so it is not a handle for either of them.
function pruneShared(handles, other) {
  const drop = new Set(other);
  return handles.filter((h) => !drop.has(h));
}

//: The visible label of an i18n key, read out of the locale file. Some states are only observable
//: through the sentence the user reads ("此文件还不存在…"), so the sentence itself is a handle —
//: derived from the locale, not typed into this generator.
function localeValue(text, key) {
  const m = text.match(new RegExp(`\\b${key}:\\s*\\n?\\s*"((?:[^"\\\\]|\\\\.)*)"`));
  return m ? m[1].replace(/\\"/g, '"') : "";
}

//: Same, but scoped to one top-level locale block — `running:` / `failed:` exist in several.
function localeValueInBlock(text, from, key) {
  const i = text.indexOf(from);
  return localeValue(i >= 0 ? text.slice(i) : text, key);
}

//: Placeholder text is the one piece of card wording that identifies the card it belongs to (a
//: gate that fills an input is unambiguously driving THAT input). Two conditions keep it precise:
//:   1. only `placeholder=` attributes count — button labels like "Recommended" are shared chrome;
//:   2. the i18n key must be used by exactly ONE component, so a placeholder shared with another
//:      screen (`access.folderPathPlaceholder` is used by the Space section's AddFolderForm too)
//:      is never evidence about this card.
function placeholderHandles(slice, localeTexts, keyUseCount, minLength = 8) {
  if (!slice) return [];
  const keys = uniq(
    [...slice.matchAll(/placeholder=\{[^}]*?\b(?:t|tr)\(\s*"([A-Za-z0-9_.]+)"/g)].map((m) => m[1]),
  );
  const out = [];
  for (const key of keys) {
    if (keyUseCount(key) !== 1) continue;
    const leaf = key.split(".").pop();
    for (const locale of localeTexts) {
      const value = localeValue(locale, leaf);
      if (value.length >= minLength) out.push(value);
    }
  }
  return uniq(out);
}

// -- the contract --------------------------------------------------------------

export function buildContract(root = defaultRepoRoot()) {
  const problems = [];
  const cache = new Map();
  const read = (rel) => {
    if (!cache.has(rel)) {
      const p = path.join(root, rel);
      cache.set(
        rel,
        fs.existsSync(p) && fs.statSync(p).isFile() ? fs.readFileSync(p, "utf8") : null,
      );
    }
    return cache.get(rel) ?? null;
  };
  const mustRead = (rel, why) => {
    const t = read(rel);
    if (t === null) problems.push(`cannot read ${rel} — ${why}`);
    return t ?? "";
  };

  const states = [];
  const add = (state) => states.push(state);

  //: A probe is one code fact: "this literal must be in this file". No entry exists without one,
  //: and the probes are re-run by every check. A probe whose literal is gone takes its state with
  //: it and is reported BY NAME — the contract shrinks loudly, never silently.
  const probe = (id, file, literal, symbol) => {
    const text = read(file) ?? "";
    const ok = text.includes(literal);
    if (!ok) {
      problems.push(
        `PROBE FAILED ${id}: ${file} no longer contains ${JSON.stringify(literal)} (${symbol})`,
      );
    }
    return { ok, file, literal, symbol };
  };
  const asSource = (p) => ({ file: p.file, symbol: p.symbol, handle: p.literal });

  const header = {
    warning: "GENERATED — 不要手工编辑 / do not edit by hand",
    generator: GENERATOR_REL,
    update: `cd ${GUI_DIR} && npm run contract:update`,
    check: `cd ${GUI_DIR} && npm run contract:check`,
    gate_entry:
      "make lint-gui (CI: .github/workflows/ci.yml → jobs.gui → step “UI state contract”)",
    derived:
      "every entry is enumerated from code (constants / unions / data-* attributes / data-testids / i18n keys); `derived_from` names the code fact and `handles` are the literals the coverage search looks for",
    coverage_rule:
      "a state counts as covered by a gate iff one of its handle sets appears verbatim in that gate's source (every literal of one set must appear; the first three matching FILES per gate are recorded, each with a census — `<file> ×N (handle: …)`, N being how many times the most specific literal of that set occurs in the file). The evidence carries no line number on purpose: this file is GENERATED, and a coordinate in it goes red on any refactor that only moves lines (CI run 35584783085, `task.state.failed`: `:640` → `:71`). A census is the replacement criterion for the hole that opens — a handle copied into a second place changes N and still turns the check red. The contract's own directory and this generator are excluded from the search — they name every state on purpose and would otherwise certify the contract with itself. States no gate touches are listed in summary.uncovered_ids and counted; they are never removed to make the numbers look better.",
    coverage_exclusions: [CONTRACT_DIR_REL, GENERATOR_REL],
    gates: GATE_FILES.map((g) => g.name).concat(["none"]),
  };

  // ---------------------------------------------------------------- 1. surfaces
  const appText = mustRead(APP, "data-surface values, the persona state and the D36 exemption");
  {
    // Two narrowings, both inside this one block (contract semantics untouched):
    //  1. the capture stops at the first `>(` — **this state's own type**, whatever the
    //     initialiser is. The old pattern demanded the literal initialiser `"session"`; once
    //     App.tsx initialised this state with a call (`>(conversationEntry)`, App.tsx:182/422)
    //     the lazy capture ran on for ~54 lines into other states (App.tsx:402-456) and read
    //     their literals (`"create"`/`"manage"` from `kdnaAssetRequest.view`, `"conversation"`
    //     from `assistantLanding.tab`) as surface names.
    //  2. only **union members** (`| "x"`) count — not every lowercase literal in the type. A
    //     nested object member such as `view?: "create" | "manage"` must never read as a surface
    //     again, and an unreadable shape stays loud instead of enumerating nothing in silence.
    // 面归一化（2026-09-26，定稿 §十三／规格 §1.15）：App.tsx 的 state 现名 `rawSurface`
    // （下游 `surface` 是「employee ⇒ session」的派生量）⇒ 联合成员的读取点跟着改名。
    // **仍是唯一一处**：只有这个 `setSurface` 解构声明本状态。
    const union = appText.match(/const \[(?:raw)?[Ss]urface, setSurface\] = useState<([\s\S]*?)>\(/);
    if (!union) {
      problems.push("[surface] App.tsx: the `surface` state union could not be read");
    } else {
      const typeText = stripLineComments(union[1]);
      const members = [...typeText.matchAll(/\|\s*"([a-z-]+)"/g)].map((m) => m[1]);
      const head = typeText.match(/^\s*"([a-z-]+)"/m);
      const values = uniq([...(head ? [head[1]] : []), ...members]);
      if (!values.length) {
        problems.push(
          "[surface] App.tsx: the `surface` state union lists no members (named type?) — the enumeration source must be readable",
        );
      }
      const branches = new Map();
      const persistent = new Map();
      const componentImports = new Map();
      for (const m of appText.matchAll(/import\s*\{([^}]+)\}\s*from\s*"(\.\/[^"]+)"/g)) {
        for (const member of m[1].split(",")) {
          const name = member.trim().split(/\s+as\s+/).at(-1);
          if (name && /^[A-Z]\w*$/.test(name)) componentImports.set(name, path.posix.join(path.posix.dirname(APP), `${m[2]}.tsx`));
        }
      }
      // A detail route may require a selected object in addition to its surface.
      // Recognize simple identifier guards; do not invent a fallback for a missing route.
      for (const m of appText.matchAll(/surface === "([a-z-]+)"(?:\s*&&\s*[A-Za-z_$][\w$]*)*\s*\?\s*\(\s*<([A-Za-z0-9_]+)/g)) {
        branches.set(m[1], m[2]);
      }
      for (const binding of persistentSurfaceBindings(appText)) {
        if (branches.has(binding.value)) continue;
        branches.set(binding.value, binding.component);
        persistent.set(binding.value, binding);
      }
      // The conversation column and the KDNA workbench share App.tsx's fallback branch.
      const fallback = new Map([
        ["session", null],
        // 员工界面／负责人界面（定稿 §十三／规格 §1.15）＝**既有会话面的布局调整**：它与会话面
        // 共用**同一条渲染分支**（App.tsx 把 `"employee"` 归一成 `"session"`，见 `rawSurface`）。
        ["employee", null],
        ["kdna", "KdnaPanel"],
      ]);
      for (const value of values) {
        const component = branches.get(value) ?? fallback.get(value) ?? null;
        if (component === null && !fallback.has(value)) {
          problems.push(
            `[surface] "${value}" is in the surface union but has no render path in App.tsx`,
          );
        }
        const derived = [
          { file: APP, symbol: "surface state union (useState<…>)", handle: `"${value}"` },
          { file: APP, symbol: "app root data-surface={surface}", handle: "data-surface={surface}" },
        ];
        const handles = [["data-surface", `"${value}"`]];
        let renderPath = `${APP} → conversation column (the fallback branch)`;
        if (component) {
          const imported = componentImports.get(component);
          const rel = imported && fs.existsSync(path.join(root, imported)) ? imported
            : fs.existsSync(path.join(root, `${GUI_DIR}/src/components/${component}.tsx`))
            ? `${GUI_DIR}/src/components/${component}.tsx`
            : fs.existsSync(path.join(root, `${GUI_DIR}/src/${component}.tsx`))
              ? `${GUI_DIR}/src/${component}.tsx`
              : null;
          if (!rel) {
            problems.push(
              `[surface] "${value}" renders <${component}> but that component file was not found`,
            );
          } else {
            const componentText = mustRead(rel, `the "${value}" surface component`);
            const binding = persistent.get(value);
            renderPath = `${APP} → ${rel}`;
            derived.push({
              file: APP,
              symbol: `${binding ? binding.handle : `surface === "${value}"`} → <${component}>`,
              handle: binding ? binding.handle : `"${value}"`,
            });
            if (binding) {
              const guard = closedOpenGuard(componentText);
              if (!guard) problems.push(`[surface] "${value}" renders persistent <${component}> but its component has no closed open guard (if (!open) return null;)`);
              else derived.push({ file: rel, symbol: "closed open prop does not render the surface", handle: guard });
            }
            handles.push([`<${component}`], [component]);
            for (const tid of componentHandles(componentText)) {
              handles.push([tid]);
            }
          }
        }
        add({
          id: `surface.${value}`,
          category: "surface",
          label: `面：${value}（data-surface="${value}"）`,
          present: true,
          derived_from: derived,
          render_path: renderPath,
          handles,
        });
      }
    }
  }

  // ---------------------------------------------------------------- 2. personas
  {
    const apiText = mustRead(API, "SurfaceVisibility — the persona/surface vocabulary");
    const vision = apiText.match(/export interface SurfaceVisibility \{([\s\S]*?)\}/);
    mustRead(PY_MANAGER, "the factory default: Chat/Code are opt-in and OFF");
    const personas = vision
      ? uniq([...vision[1].matchAll(/^\s*([a-z]+):\s*boolean/gm)].map((m) => m[1]))
      : [];
    if (!personas.length)
      problems.push("[persona] api.ts: the SurfaceVisibility keys could not be read");
    for (const name of personas) {
      const alwaysOn = name === "cowork";
      const defaultLiteral = alwaysOn
        ? `"${name}": True`
        : `"${name}": bool(self._prefs.get("show_${name}", False))`;
      const p = probe(`persona.${name}`, PY_MANAGER, defaultLiteral, "manager._surfaces()");
      add({
        id: `persona.${name}`,
        category: "persona",
        label: alwaysOn
          ? `人格：${name}（data-agent="${name}"；恒开）`
          : `人格：${name}（data-agent="${name}"；出厂默认关闭 — opt-in）`,
        present: true,
        derived_from: [
          { file: API, symbol: "SurfaceVisibility", handle: `${name}: boolean` },
          asSource(p),
          { file: APP, symbol: "app root data-agent={agent}", handle: "data-agent={agent}" },
        ],
        factory_default: alwaysOn ? "on" : "off",
        handles: [["data-agent", `"${name}"`]],
      });
    }
    const p = probe(
      "surface.factory-default",
      APP,
      "useState<SurfaceVisibility>({ cowork: true, chat: false, code: false })",
      "App.tsx surfaces default",
    );
    add({
      id: "surface.factory-default",
      category: "persona",
      label: "出厂默认形态：surfaces = { cowork: true, chat: false, code: false }",
      present: p.ok,
      derived_from: [
        asSource(p),
        { file: PY_MANAGER, symbol: "manager._surfaces()", handle: '"cowork": True' },
      ],
      handles: [["cowork: true, chat: false, code: false"], ["surfaces", "code: false"]],
    });
  }

  // ---------------------------------------------------------------- 3. dispatched tasks
  {
    const apiText = mustRead(API, "TaskState — the GUI's dispatched-task vocabulary");
    const taskStateUnion = apiText.match(/export type TaskState =([\s\S]*?);/);
    const guiStates = taskStateUnion
      ? uniq([...taskStateUnion[1].matchAll(/"([a-z_]+)"/g)].map((m) => m[1]))
      : [];
    if (!guiStates.length) problems.push("[tasks] api.ts: the TaskState union could not be read");

    const pyText = mustRead(PY_TASKS, "the backend's task-state constants");
    const pyStates = uniq([...pyText.matchAll(/^STATE_[A-Z_]+ = "([a-z_]+)"/gm)].map((m) => m[1]));
    if (!pyStates.length)
      problems.push("[tasks] coworker/tasks.py: the STATE_* constants could not be read");
    const onlyGui = guiStates.filter((s) => !pyStates.includes(s));
    const onlyPy = pyStates.filter((s) => !guiStates.includes(s));
    if (onlyGui.length || onlyPy.length) {
      problems.push(
        `[tasks] the GUI and backend state vocabularies disagree — only in api.ts: [${onlyGui}], only in tasks.py: [${onlyPy}]`,
      );
    }
    const labelKeys = (text) => {
      const from = text.indexOf("\n  tasks: {");
      const block = from >= 0 ? text.slice(from) : text;
      const state = block.match(/state:\s*\{([^{}]*)\}/);
      return state ? [...state[1].matchAll(/^\s*([a-z_]+):/gm)].map((m) => m[1]) : [];
    };
    const enKeys = labelKeys(mustRead(EN, "the task state labels"));
    const zhKeys = labelKeys(mustRead(ZH, "the task state labels"));
    const enText = read(EN) ?? "";
    const zhText = read(ZH) ?? "";
    if (!enKeys.length || !zhKeys.length) {
      problems.push("[tasks] the `tasks.state.*` label blocks could not be read from the locales");
    }
    const taskViewText = mustRead(TASKS_VIEW, "the task row: data-task-state + the three actions");
    if (!taskViewText.includes("data-task-state={task.state}")) {
      problems.push("[tasks] TasksView.tsx no longer publishes data-task-state={task.state}");
    }
    for (const value of guiStates) {
      const derived = [
        { file: API, symbol: "TaskState union", handle: `"${value}"` },
        { file: PY_TASKS, symbol: `STATE_${value.toUpperCase()}`, handle: `"${value}"` },
      ];
      for (const [file, keys] of [
        [EN, enKeys],
        [ZH, zhKeys],
      ]) {
        if (!keys.includes(value)) {
          problems.push(
            `[tasks] the state "${value}" has no \`tasks.state.${value}\` label in ${file}`,
          );
        } else {
          derived.push({ file, symbol: `tasks.state.${value}`, handle: `${value}:` });
        }
      }
      add({
        id: `task.state.${value}`,
        category: "task_state",
        label: `派活任务状态：${value}（tasks.state.${value}）`,
        present: true,
        derived_from: derived,
        terminal: ["answered", "failed", "taken_over", "cancelled"].includes(value),
        handles: [
          ["data-task-state", `"${value}"`],
          ["task-state-", `"${value}"`],
          [`state: "${value}"`],
          [`tasks.state.${value}`],
          //: A gate can also pin a state by the wording of its own chip; the wording comes from
          //: the locale file, so it is derived rather than typed here.
          ["task-state-", localeValueInBlock(enText, "\n  tasks: {", value)].filter(Boolean),
          ["task-state-", localeValueInBlock(zhText, "\n  tasks: {", value)].filter(Boolean),
        ],
      });
    }

    for (const [id, literal, label, handles, wiring] of [
      [
        "open",
        "data-testid={`task-open-${task.task_id}`}",
        "动作：继续（打开任务自己的线程；终态仍可用）",
        [["task-open-"], ["tasks.open"]],
        [APP, "the surface hands the task to the app, which opens its own thread", "onOpenSession={openTaskSession}"],
      ],
      [
        "takeover",
        "data-testid={`task-takeover-${task.task_id}`}",
        "动作：接管（停掉无人值守的运行，人接手）",
        [["task-takeover-"], ["tasks.takeover"]],
        [API, "the request the row makes", "export async function takeoverTask("],
      ],
      [
        "cancel",
        "data-testid={`task-cancel-${task.task_id}`}",
        "动作：取消（任务结束，没有产出）",
        [["task-cancel-"], ["tasks.cancel"]],
        [API, "the request the row makes", "export async function cancelTask("],
      ],
    ]) {
      const p = probe(`task.action.${id}`, TASKS_VIEW, literal, `TasksView row action ${id}`);
      const w = probe(`task.action.${id}`, wiring[0], wiring[2], wiring[1]);
      add({
        id: `task.action.${id}`,
        category: "task_action",
        label,
        present: p.ok && w.ok,
        derived_from: [asSource(p), asSource(w)],
        handles,
      });
    }
  }

  // ---------------------------------------------------------------- 4. the four prompt kinds
  {
    const typesText = mustRead(TYPES, "PromptKind — the four prompt kinds");
    const kindMatch = typesText.match(/export type PromptKind =([^;]*);/);
    const kinds = kindMatch ? uniq([...kindMatch[1].matchAll(/"([a-z]+)"/g)].map((m) => m[1])) : [];
    if (!kinds.length) problems.push("[prompt] types.ts: PromptKind could not be read");
    const eventMapIdx = appText.indexOf("const incomingKind = (");
    const eventMap =
      eventMapIdx >= 0 ? appText.slice(eventMapIdx, appText.indexOf("} as ", eventMapIdx) + 5) : "";
    if (!eventMap) problems.push("[prompt] App.tsx: the event → prompt-kind map could not be read");
    const pairs = [...eventMap.matchAll(/([a-z_]+):\s*"([a-z]+)"/g)].map((m) => [m[1], m[2]]);
    for (const value of kinds) {
      if (!pairs.some(([, v]) => v === value)) {
        problems.push(
          `[prompt] the kind "${value}" is in PromptKind but no websocket event maps to it`,
        );
      }
    }
    for (const [, value] of pairs) {
      if (!kinds.includes(value)) {
        problems.push(`[prompt] App.tsx maps an event to "${value}", which is not a PromptKind`);
      }
    }
    const eventFor = (v) => (pairs.find(([, x]) => x === v) || [""])[0];
    for (const value of kinds) {
      add({
        id: `prompt.kind.${value}`,
        category: "prompt_kind",
        label: `审批/请求卡类型：${value}（websocket ${eventFor(value) || "?"}）`,
        present: true,
        derived_from: [
          { file: TYPES, symbol: "PromptKind", handle: `"${value}"` },
          { file: APP, symbol: "the event → kind map", handle: `${eventFor(value)}: "${value}"` },
        ],
        ws_event: eventFor(value),
        //: The websocket event IS the state's observable in a gate: a spec that emits
        //: `permission_required` is exercising the approval prompt, whatever it asserts next.
        handles: eventFor(value) ? [[eventFor(value)]] : [],
      });
    }
  }

  // ---------------------------------------------------------------- 5. the three card forms
  //
  // Each of the four prompt kinds is enumerated across the three shapes the product actually
  // draws: the full card in the composer head, the §35 compact one-line row, and the parked card
  // in the Inbox. A cell whose shape does not exist in code is recorded as `present: false` with
  // the probe that looked for it — an absent shape is a fact about the product, not an omission.
  {
    const approvalText = mustRead(APPROVAL_CARD, "the approval card and its §35 compact row");
    const inboxText = mustRead(INBOX_CARD, "the parked Inbox card");
    const dirreqText = mustRead(DIRREQ_CARD, "the directory-request card");
    const planText = mustRead(PLAN_CARD, "the plan card");
    const enText = read(EN) ?? "";
    const zhText = read(ZH) ?? "";

    const cardFrom = '  return (\n    <div className={"approval" + (scope.external';
    const rowFrom =
      "if (FILE_WRITES.has(item.name) && !offerStanding && !grants.length && !item.resolved) {";
    const rowSlice = sliceFrom(approvalText, rowFrom, cardFrom);
    const cardSlice = sliceFrom(approvalText, cardFrom, null);
    if (!rowSlice || !cardSlice) {
      problems.push("[prompt] ApprovalCard.tsx: the row / full-card branches could not be sliced apart");
    }

    const liveFrom = (literal) => `!unattended && ${literal} ? (`;
    const appApproval = sliceFrom(
      appText,
      liveFrom('pendingApproval?.kind === "approval"'),
      liveFrom('pendingQuestion?.kind === "question"'),
    );
    const appQuestion = sliceFrom(
      appText,
      liveFrom('pendingQuestion?.kind === "question"'),
      ") : sessionInbox[0] ? (",
    );
    const appDirreq = sliceFrom(
      appText,
      liveFrom('pendingDirReq?.kind === "dirreq"'),
      liveFrom('pendingApproval?.kind === "approval"'),
    );
    const appPlan = sliceFrom(
      appText,
      liveFrom('pendingPlan?.kind === "planreq"'),
      liveFrom('pendingDirReq?.kind === "dirreq"'),
    );
    const questionBranch = sliceFrom(
      inboxText,
      "function QuestionBlock(",
      "{!isQuestion && chip}",
    );
    const parkedApproval = sliceFrom(
      inboxText,
      '{item.kind === "approval" && item.data?.tool ? (',
      "{!isQuestion && chip}",
    );
    const parkedQuestion = sliceFrom(inboxText, ") : isQuestion ? (", ") : item.kind === \"directory\" ? (");
    const parkedDirectory = sliceFrom(
      inboxText,
      ') : item.kind === "directory" ? (',
      ') : item.kind === "plan" ? (',
    );
    const parkedPlan = sliceFrom(inboxText, ') : item.kind === "plan" ? (', ") : (");

    // A component file's JSX tags (`<Markdown`, `<Icon`) are shared primitives and would let an
    // unrelated card's test "cover" this one; for whole component files only the class tokens and
    // testids count. Inside a branch slice the tags DO identify the card (`<QuestionCard`).
    const dirreqTokens = markupHandles(dirreqText, { tags: false });
    const planTokens = pruneShared(markupHandles(planText, { tags: false }), dirreqTokens);
    const marks = (slice, opts) => (slice ? markupHandles(slice, opts).map((h) => [h]) : []);
    const appMarks = (slice) => marks(slice, { dropRoot: true });
    //: The i18n keys a placeholder's text is resolved from, and how many components use each key.
    const componentFiles = walk(path.join(root, `${GUI_DIR}/src/components`)).map((p) =>
      fs.readFileSync(p, "utf8"),
    );
    const keyUseCount = (key) =>
      componentFiles.filter((text) => text.includes(`"${key}"`)).length;
    const placeholders = (slice) =>
      placeholderHandles(slice, [enText, zhText], keyUseCount).map((h) => [h]);
    const all = [
      [appApproval, "App.tsx live approval branch"],
      [appQuestion, "App.tsx live question branch"],
      [appDirreq, "App.tsx live directory branch"],
      [appPlan, "App.tsx live plan branch"],
      [questionBranch, "InboxItemCard question block"],
      [parkedApproval, "InboxItemCard parked approval block"],
      [parkedQuestion, "InboxItemCard parked question block"],
      [parkedDirectory, "InboxItemCard parked directory block"],
      [parkedPlan, "InboxItemCard parked plan block"],
    ];
    for (const [slice, symbol] of all) {
      if (!slice) problems.push(`[prompt] ${symbol} could not be located — re-derive the card forms`);
    }

    //: Every form is gated on the code facts it is derived from. The facts are checked here (not
    //: only written down) so a vanished branch takes its state with it and is named.
    const facts = (id, list) => {
      const sources = [];
      let ok = true;
      for (const [file, symbol, handle] of list) {
        if (!(read(file) ?? "").includes(handle)) {
          ok = false;
          problems.push(
            `PROBE FAILED ${id}: ${file} no longer contains ${JSON.stringify(handle)} (${symbol})`,
          );
        }
        sources.push({ file, symbol, handle });
      }
      return { ok, sources };
    };
    const forms = [];
    const push = (kind, form, label, present, derived, handles, absentBecause) =>
      forms.push({ kind, form, label, present, derived, handles, absentBecause });

    // --- approval: full card / compact row / parked
    {
      const id = "prompt.approval.full_card";
      const f = facts(id, [
        [
          APPROVAL_CARD,
          "the branch after the §35 row predicate — every approval that is not a routine write",
          'return (\n    <div className={"approval" + (scope.external',
        ],
        [
          APPROVAL_CARD,
          "FILE_WRITES — the row predicate (a routine file write is the ONLY thing that becomes a row)",
          "const FILE_WRITES = new Set([",
        ],
        [APP, "composer head renders the live approval", liveFrom('pendingApproval?.kind === "approval"')],
      ]);
      push(
        "approval",
        "full_card",
        "审批卡：approval — 全卡（composer 头部；带评审理由行与来源行）",
        f.ok && Boolean(cardSlice) && Boolean(appApproval),
        f.sources,
        [
          ...marks(cardSlice),
          ...appMarks(appApproval),
          ...placeholders(cardSlice),
        ],
      );
    }
    {
      const id = "prompt.approval.compact_row";
      const f = facts(id, [
        [APPROVAL_CARD, "the §35 compact row branch", 'data-testid="approval-row"'],
        [APPROVAL_CARD, "the row predicate", "FILE_WRITES.has(item.name) && !offerStanding"],
      ]);
      push(
        "approval",
        "compact_row",
        "审批卡：approval — 紧凑行（§35 routine write：一行 + 可展开预览）",
        f.ok && Boolean(rowSlice),
        f.sources,
        [...marks(rowSlice), ...placeholders(rowSlice)],
      );
    }
    {
      const id = "prompt.approval.parked_inbox";
      const f = facts(id, [
        [
          INBOX_CARD,
          "the parked approval block (review reason + source, same components as the live card)",
          '{item.kind === "approval" && item.data?.tool ? (',
        ],
        [APP, "an unattended prompt parks in the Inbox instead of drawing live", "sessionInbox[0]"],
      ]);
      push(
        "approval",
        "parked_inbox",
        "审批卡：approval — 落进收件箱的 parked 卡（同一套评审理由行 / 来源行）",
        f.ok && Boolean(parkedApproval),
        f.sources,
        [...marks(parkedApproval), ...placeholders(parkedApproval), ["inbox", 'kind: "approval"']],
      );
    }

    // --- question: full card / parked (no compact row)
    {
      const id = "prompt.question.full_card";
      const f = facts(id, [
        [APP, "composer head renders the live question", liveFrom('pendingQuestion?.kind === "question"')],
        [INBOX_CARD, "the question block", 'const isQuestion = item.kind === "question";'],
      ]);
      push(
        "question",
        "full_card",
        "审批卡：question — 全卡（选项 + 自由文本；复用 Inbox 卡）",
        f.ok && Boolean(appQuestion) && Boolean(questionBranch),
        f.sources,
        [...appMarks(appQuestion), ...marks(questionBranch), ...placeholders(questionBranch)],
      );
    }
    {
      const id = "prompt.question.parked_inbox";
      const f = facts(id, [
        [INBOX_CARD, "the parked question branch", ') : isQuestion ? ('],
        [INBOX_CARD, "QuestionCard owns the header + stepper", "<QuestionCard"],
      ]);
      push(
        "question",
        "parked_inbox",
        "审批卡：question — 落进收件箱的 parked 卡",
        f.ok && Boolean(parkedQuestion),
        f.sources,
        [...marks(parkedQuestion), ["inbox", 'kind: "question"']],
      );
    }

    // --- directory: full card / parked (no compact row)
    {
      const id = "prompt.directory.full_card";
      const f = facts(id, [
        [APP, "composer head renders the directory request", liveFrom('pendingDirReq?.kind === "dirreq"')],
        [DIRREQ_CARD, "DirectoryRequestCard", 'className="dirreq-card"'],
      ]);
      push(
        "directory",
        "full_card",
        "审批卡：directory — 全卡（路径 + 可写开关）",
        f.ok && Boolean(appDirreq),
        f.sources,
        [
          ...appMarks(appDirreq),
          ...dirreqTokens.map((h) => [h]),
          ...placeholders(dirreqText),
        ],
      );
    }
    {
      const id = "prompt.directory.parked_inbox";
      const f = facts(id, [
        [INBOX_CARD, "the parked directory branch", 'item.kind === "directory" ? ('],
        [INBOX_CARD, "the parked grant buttons", 'inbox.cardGrant'],
      ]);
      push(
        "directory",
        "parked_inbox",
        "审批卡：directory — 落进收件箱的 parked 卡",
        f.ok && Boolean(parkedDirectory),
        f.sources,
        [...marks(parkedDirectory), ...placeholders(parkedDirectory), ["inbox", 'kind: "directory"']],
      );
    }

    // --- plan: full card / parked (no compact row)
    {
      const id = "prompt.plan.full_card";
      const f = facts(id, [
        [APP, "composer head renders the plan", liveFrom('pendingPlan?.kind === "planreq"')],
        [PLAN_CARD, "PlanCard", 'className="dirreq-card plan-card"'],
      ]);
      push(
        "plan",
        "full_card",
        "审批卡：plan — 全卡（批准 / 要求修改）",
        f.ok && Boolean(appPlan),
        f.sources,
        [...appMarks(appPlan), ...planTokens.map((h) => [h]), ...placeholders(planText)],
      );
    }
    {
      const id = "prompt.plan.parked_inbox";
      const f = facts(id, [
        [INBOX_CARD, "the parked plan branch", ') : item.kind === "plan" ? ('],
        [INBOX_CARD, "the parked plan buttons", "inbox.cardApprove"],
      ]);
      push(
        "plan",
        "parked_inbox",
        "审批卡：plan — 落进收件箱的 parked 卡",
        f.ok && Boolean(parkedPlan),
        f.sources,
        [...marks(parkedPlan), ...placeholders(parkedPlan), ["inbox", 'kind: "plan"']],
      );
    }

    // --- the absent shape: no prompt kind other than approval has a compact row
    for (const [kind, file, symbol] of [
      ["question", INBOX_CARD, "InboxItemCard (question)"],
      ["directory", DIRREQ_CARD, "DirectoryRequestCard"],
      ["plan", PLAN_CARD, "PlanCard"],
    ]) {
      const candidate = read(file) ?? "";
      if (candidate.includes("approval-row")) {
        problems.push(
          `[prompt] ${kind} now contains the compact-row markup — re-derive this absent entry`,
        );
      }
      push(
        kind,
        "compact_row",
        `审批卡：${kind} — 紧凑行`,
        false,
        [
          { file, symbol, handle: 'data-testid="approval-row"' },
          {
            file: APPROVAL_CARD,
            symbol: "the §35 row is ApprovalCard-only",
            handle: "approval-row",
          },
        ],
        [],
        `${file} has no single-line row branch: the §35 compact row exists only in ApprovalCard (routine file writes). The probe searched ${file} for the row markup and found none.`,
      );
    }

    for (const f of forms) {
      add({
        id: `prompt.${f.kind}.${f.form}`,
        category: "prompt_form",
        label: f.label,
        present: f.present,
        derived_from: f.derived,
        handles: f.handles,
        ...(f.present ? {} : { absent_because: f.absentBecause }),
      });
    }
  }

  // ---------------------------------------------------------------- 6. the review layer
  {
    const reviewText = mustRead(PY_REVIEW, "ReviewVerdict and the consecutive-refusal breaker");
    const verdictBlock = reviewText.match(/class ReviewVerdict[\s\S]*?\n\n/);
    const verdicts = verdictBlock
      ? uniq([...verdictBlock[0].matchAll(/= "([a-z]+)"/g)].map((m) => m[1]))
      : [];
    if (!verdicts.length) problems.push("[review] review.py: ReviewVerdict could not be read");
    for (const value of verdicts) {
      add({
        id: `review.verdict.${value}`,
        category: "review",
        label: `评审判决：${value}（data-verdict="${value}"）`,
        present: true,
        derived_from: [
          { file: PY_REVIEW, symbol: "ReviewVerdict", handle: `= "${value}"` },
          {
            file: APPROVAL_CARD,
            symbol: "data-verdict={note.verdict}",
            handle: "data-verdict={note.verdict}",
          },
        ],
        handles: [["data-verdict", `"${value}"`]],
      });
    }
    for (const [id, literal, label, handles] of [
      [
        "review.hesitation",
        'data-testid="approval-review"',
        "评审者拿不准（犹豫理由行；verdict != allow 或 degraded）",
        [["approval-review", '"ask"'], ["approval.reviewHesitation"]],
      ],
      [
        "review.no-objection",
        "approval.reviewClear",
        "评审者无异议（verdict = allow，理由行仍在）",
        [["approval-review", '"allow"'], ["approval.reviewClear"]],
      ],
      [
        "review.not-independent",
        'data-testid="approval-review-not-independent"',
        "评审者不是独立模型（配置成 inherit 时的显式降级标记）",
        [["approval-review-not-independent"], ["approval.reviewNotIndependent"]],
      ],
      [
        "review.not-reached",
        "if (!note) return null;",
        "这个动作根本没到评审者手里（卡片上不该有任何评审行）",
        [["renders nothing at all when the action never reached the reviewer"]],
      ],
    ]) {
      const p = probe(id, APPROVAL_CARD, literal, "ApprovalCard's review surface");
      add({ id, category: "review", label, present: p.ok, derived_from: [asSource(p)], handles });
    }
    {
      const p1 = probe(
        "review.breaker.paused",
        PY_REVIEW,
        "independent review is paused",
        "ActionReviewer.paused_outcome — the breaker's answer",
      );
      const p2 = probe(
        "review.breaker.paused",
        PY_REVIEW,
        "REVIEW_BREAKER_DENIAL_LIMIT = 5",
        "the breaker's threshold",
      );
      const p3 = probe(
        "review.breaker.paused",
        PY_ENGINE,
        '"stage": "review_breaker"',
        "the audit rows (paused / resumed / human_decision)",
      );
      add({
        id: "review.breaker.paused",
        category: "review",
        label:
          "连续拒绝断路器暂停态（自动评审停手、回到人；卡片上的理由行来自 paused_outcome，审计里是 stage=review_breaker）",
        present: p1.ok && p2.ok && p3.ok,
        derived_from: [
          asSource(p1),
          asSource(p2),
          asSource(p3),
          {
            file: PY_ENGINE,
            symbol: 'review_status["breaker"]',
            handle: 'review_status["breaker"]',
          },
        ],
        handles: [["independent review is paused"], ["review_breaker"]],
        backend_evidence:
          "kdna-work/tests/test_review_breaker.py (pytest — a backend gate, NOT one of the five UI gates, so it does not count in summary.covered)",
      });
    }
  }

  // ---------------------------------------------------------------- 7. provenance (来源)
  {
    const provText = mustRead(PY_PROVENANCE, "ORIGIN_AGENT / ORIGIN_UNKNOWN / what we cannot see");
    const origins = uniq(
      [...provText.matchAll(/^ORIGIN_[A-Z_]+ = "([a-z_]+)"/gm)].map((m) => m[1]),
    );
    if (!origins.length)
      problems.push("[provenance] provenance.py: the ORIGIN_* constants could not be read");
    for (const value of origins) {
      add({
        id: `provenance.origin.${value}`,
        category: "provenance",
        label: `来源：${value}（data-origin="${value}"）`,
        present: true,
        derived_from: [
          { file: PY_PROVENANCE, symbol: `ORIGIN_${value.toUpperCase()}`, handle: `= "${value}"` },
          {
            file: APPROVAL_CARD,
            symbol: "data-origin={origin}",
            handle: "data-origin={origin}",
          },
        ],
        handles: [["approval-provenance", `"${value}"`], ["data-origin={origin}"]],
      });
    }
    const notObservable = provText.match(
      /ORIGINS_NOT_OBSERVABLE: tuple\[str, \.\.\.\] = \(([^)]*)\)/,
    );
    if (!notObservable) {
      problems.push("[provenance] provenance.py: ORIGINS_NOT_OBSERVABLE could not be read");
    }
    add({
      id: "provenance.origin.not-observable",
      category: "provenance",
      label: "来源：user / import —— 本会话观测不到，代码里显式列为不可观测（不猜）",
      present: Boolean(notObservable),
      derived_from: [
        {
          file: PY_PROVENANCE,
          symbol: "ORIGINS_NOT_OBSERVABLE",
          handle: notObservable ? `(${notObservable[1]})` : "ORIGINS_NOT_OBSERVABLE",
        },
      ],
      handles: [["ORIGINS_NOT_OBSERVABLE"]],
    });
    for (const [id, literal, label, handles, labelKey] of [
      [
        "provenance.unknown.file-absent",
        'tr("approval.provenanceAbsent"',
        "未知之一：文件还不存在（这条写入会创建它）—— 不是「来源未知」",
        [['tr("approval.provenanceAbsent"'], ["provenanceAbsent"]],
        "provenanceAbsent:",
      ],
      [
        "provenance.unknown.no-record",
        'tr("approval.provenanceUnknown"',
        "未知之二：文件在那儿，但本会话没有它的写入记录",
        [['tr("approval.provenanceUnknown"'], ["provenanceUnknown"]],
        "provenanceUnknown:",
      ],
      [
        "provenance.overwrote-existing",
        'tr("approval.provenanceOverwrote"',
        "覆盖了原有文件（existed_before === true）",
        [["entry.existed_before === true"], ["provenanceOverwrote"]],
        "provenanceOverwrote:",
      ],
      [
        "provenance.changed-since-write",
        'tr("approval.provenanceChanged"',
        "写下之后又被改过（changed_since_write === true）",
        [["entry.changed_since_write === true"], ["provenanceChanged"]],
        "provenanceChanged:",
      ],
    ]) {
      const p = probe(id, APPROVAL_CARD, literal, "ProvenanceRow");
      const enLabel = localeValue(read(EN) ?? "", labelKey.replace(/:$/, ""));
      const zhLabel = localeValue(read(ZH) ?? "", labelKey.replace(/:$/, ""));
      for (const [file, what] of [
        [EN, "en"],
        [ZH, "zh"],
      ]) {
        const text = read(file) ?? "";
        if (!text.includes(labelKey)) {
          problems.push(`[provenance] ${what} is missing the ${labelKey} label for ${id}`);
        }
      }
      add({
        id,
        category: "provenance",
        label,
        present: p.ok,
        derived_from: [
          asSource(p),
          { file: EN, symbol: `approval.${labelKey}`, handle: labelKey },
          { file: ZH, symbol: `approval.${labelKey}`, handle: labelKey },
        ],
        //: The sentence the user reads is itself a handle: these states are asserted by their own
        //: wording in the tests (the label comes from the locale file — never typed in here).
        handles: [
          ...handles,
          ...[zhLabel, enLabel].filter(Boolean).map((t) => [t]),
        ],
      });
    }
  }

  // ---------------------------------------------------------------- 8. the D36 regression sample
  {
    const id = "session.dispatched-task.factory-default-thread";
    const p1 = probe(
      id,
      APP,
      "taskThreadRef.current = task.session_id",
      "openTaskSession marks the thread it was asked to open",
    );
    const p2 = probe(
      id,
      APP,
      'if (disabled && !taskThread && agent !== "cowork") {\n      switchAgent("cowork");\n    }',
      "only non-task disabled personas fall back to Cowork; the selected task keeps its session",
    );
    const p3 = probe(
      id,
      APP,
      'task.session_agent || "code"',
      "a task thread opens on its own persona (code)",
    );
    const p4 = probe(id, PY_TASKS, 'TASK_SESSION_PREFIX = "__task__"', "the thread's spelling");
    const p5 = probe(
      id,
      PY_MANAGER,
      '"code": bool(self._prefs.get("show_code", False))',
      "the code surface is opt-in / off by factory default",
    );
    const p6 = probe(
      id,
      APP,
      "const taskThread = taskThreadRef.current === sessionId;",
      "the exemption belongs only to the explicitly selected session, not any previously opened task",
    );
    const p7 = probe(
      id,
      APP,
      'const disabled = registered ? !registered.enabled\n      : (agent === "chat" && !surfaces.chat) || (agent === "code" && !surfaces.code);',
      "ordinary hidden personas still follow the registry, with legacy visibility as fallback",
    );
    add({
      id,
      category: "session",
      label:
        "点「继续」后停在 __task__<id> 线程、agent == code（出厂默认下代码面关闭）—— 阶段 13 D36 的 P0 回归样本",
      present: [p1, p2, p3, p4, p5, p6, p7].every((p) => p.ok),
      derived_from: [p1, p2, p3, p4, p5, p6, p7].map(asSource),
      handles: [["data-session", "__task__"], ["data-agent", '"code"'], ["task-open-", "data-agent"]],
      dom_trace: "data-session / data-agent on [data-testid=app-root] (阶段 13 §1.3)",
    });
  }

  // ---------------------------------------------------------------- coverage
  // The attributes the states above are READ from. They are not states themselves, but every entry
  // in this file assumes they exist — so they are probed too, and a rename goes red by name.
  {
    const attributes = [
      [APP, "the app root publishes data-surface / data-agent / data-session", "data-surface={surface}"],
      [APP, "the app root publishes the active persona as data-agent", "data-agent={agent}"],
      [APP, "the app root publishes the active conversation as data-session", "data-session={sessionId}"],
      [TASKS_VIEW, "the task row publishes its state", "data-task-state={task.state}"],
      [TASKS_VIEW, "the task row publishes its source", "data-task-source={task.source}"],
      [APPROVAL_CARD, "the review line publishes the verdict", "data-verdict={note.verdict"],
      [APPROVAL_CARD, "the source row publishes the origin", "data-origin={origin}"],
    ];
    for (const [file, symbol, literal] of attributes) {
      if (!(read(file) ?? "").includes(literal)) {
        problems.push(`PROBE FAILED dom-attribute: ${file} no longer contains ${JSON.stringify(literal)} (${symbol})`);
      }
    }
  }

  const gateFiles = GATE_FILES.map((g) => ({ name: g.name, files: gateFileList(root, g) }));
  const texts = new Map();
  const textOf = (rel) => {
    if (!texts.has(rel)) {
      const p = path.join(root, rel);
      texts.set(rel, fs.existsSync(p) ? fs.readFileSync(p, "utf8") : "");
    }
    return texts.get(rel);
  };
  states.sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
  // A state whose code facts are gone goes on the record as ABSENT with the reason spelled out —
  // losing a state is a change to be read, never a line that quietly disappears from the file.
  for (const s of states) {
    if (!s.present && !s.absent_because) {
      const missing = s.derived_from.filter((d) => !(read(d.file) ?? "").includes(d.handle));
      s.absent_because =
        missing.length > 0
          ? `the code no longer produces this state: ${missing
              .map((d) => `${d.file} has no ${JSON.stringify(d.handle)}`)
              .join("; ")}`
          : "the code no longer produces this state (see the PROBE lines above)";
    }
  }
  for (const s of states) {
    const covered = {};
    if (s.present) {
      for (const gate of gateFiles) {
        const evidence = [];
        for (const rel of gate.files) {
          const text = textOf(rel);
          let matched = null;
          for (const set of s.handles) {
            if (set.length && set.every((h) => containsHandle(text, h))) {
              matched = set;
              break;
            }
          }
          if (matched) {
            // The census of the most specific literal in the set (the last one), so the evidence
            // counts the discriminating token rather than the first shared prefix — and does not
            // depend on where those occurrences sit (see the header).
            const last = matched[matched.length - 1];
            evidence.push(`${rel} ×${countHandle(text, last)} (handle: ${matched.join(" + ")})`);
          }
          if (evidence.length >= 3) break;
        }
        if (evidence.length) covered[gate.name] = evidence;
      }
    }
    s.covered_by = covered;
    s.uncovered = s.present ? Object.keys(covered).length === 0 : false;
  }

  const presentStates = states.filter((s) => s.present);
  const absentStates = states.filter((s) => !s.present);
  const uncovered = presentStates.filter((s) => s.uncovered);
  const byCategory = {};
  for (const s of states) {
    const c = (byCategory[s.category] ??= {
      enumerated: 0,
      present: 0,
      absent: 0,
      covered: 0,
      uncovered: 0,
    });
    c.enumerated += 1;
    if (s.present) {
      c.present += 1;
      if (s.uncovered) c.uncovered += 1;
      else c.covered += 1;
    } else c.absent += 1;
  }
  const sources = SOURCE_FILES.map((rel) => ({ file: rel, exists: read(rel) !== null }));
  for (const s of sources) if (!s.exists) problems.push(`source file missing: ${s.file}`);

  const summary = {
    enumerated: states.length,
    present: presentStates.length,
    absent: absentStates.length,
    covered: presentStates.length - uncovered.length,
    uncovered: uncovered.length,
    uncovered_ids: uncovered.map((s) => s.id).sort(),
    absent_ids: absentStates.map((s) => s.id).sort(),
    by_category: byCategory,
    gates: Object.fromEntries(
      gateFiles.map((g) => [
        g.name,
        { files: g.files.length, states: presentStates.filter((s) => s.covered_by[g.name]).length },
      ]),
    ),
  };

  return {
    contract: { _generated: header, generated_from: { sources }, states, summary },
    problems,
  };
}

export function serialize(contract) {
  return JSON.stringify(contract, null, 2) + "\n";
}

export function readContractText(root = defaultRepoRoot()) {
  const p = path.join(root, CONTRACT_REL);
  return fs.existsSync(p) ? fs.readFileSync(p, "utf8") : null;
}

//: State-level delta between two serialized contracts: what an inconsistency is *about*, not just
//: which line moved. This is what "点名" means in the negative controls.
export function stateDelta(before, after) {
  const parse = (text) => {
    const map = new Map();
    if (!text) return map;
    try {
      for (const s of JSON.parse(text).states ?? []) map.set(s.id, JSON.stringify(s));
    } catch {
      /* a file that cannot be parsed shows up as a whole-file mismatch elsewhere */
    }
    return map;
  };
  const a = parse(before);
  const b = parse(after);
  return {
    added: [...b.keys()].filter((k) => !a.has(k)).sort(),
    removed: [...a.keys()].filter((k) => !b.has(k)).sort(),
    changed: [...b.keys()].filter((k) => a.has(k) && a.get(k) !== b.get(k)).sort(),
  };
}

export function compareContract(root = defaultRepoRoot()) {
  const { contract, problems } = buildContract(root);
  const regenerated = serialize(contract);
  const onDisk = readContractText(root);
  return {
    ok: onDisk === regenerated && problems.length === 0,
    onDisk,
    regenerated,
    problems,
    delta: stateDelta(onDisk, regenerated),
  };
}

function unifiedDiff(a, b) {
  const tmpA = path.join(os.tmpdir(), `ui-states-a-${process.pid}.json`);
  const tmpB = path.join(os.tmpdir(), `ui-states-b-${process.pid}.json`);
  fs.writeFileSync(tmpA, a);
  fs.writeFileSync(tmpB, b);
  try {
    return execFileSync("diff", ["-u", tmpA, tmpB], { encoding: "utf8" });
  } catch (err) {
    if (typeof err?.stdout === "string" && err.stdout) return err.stdout;
    // No `diff` binary: report the first differing line rather than nothing.
    const al = a.split("\n");
    const bl = b.split("\n");
    for (let i = 0; i < Math.max(al.length, bl.length); i++) {
      if (al[i] !== bl[i]) return `line ${i + 1}:\n- ${al[i] ?? "<eof>"}\n+ ${bl[i] ?? "<eof>"}\n`;
    }
    return "(the files differ but no line does — check the trailing newline)\n";
  } finally {
    fs.rmSync(tmpA, { force: true });
    fs.rmSync(tmpB, { force: true });
  }
}

function printSummary(contract) {
  const s = contract.summary;
  console.log(
    `[contract] ${s.enumerated} states enumerated (${s.present} present / ${s.absent} absent) · ` +
      `covered ${s.covered} · UNCOVERED ${s.uncovered}`,
  );
  for (const [name, g] of Object.entries(s.gates)) {
    console.log(`[contract]   gate ${name}: ${g.files} file(s), ${g.states} state(s)`);
  }
  if (s.uncovered_ids.length) console.log(`[contract]   uncovered: ${s.uncovered_ids.join(", ")}`);
  if (s.absent_ids.length)
    console.log(`[contract]   absent (no such shape in the code): ${s.absent_ids.join(", ")}`);
}

// -- CLI -----------------------------------------------------------------------

function main() {
  const argv = process.argv.slice(2);
  const mode = argv.includes("--write") ? "write" : argv.includes("--check") ? "check" : null;
  const rootIdx = argv.indexOf("--root");
  const root =
    rootIdx >= 0 && argv[rootIdx + 1] ? path.resolve(argv[rootIdx + 1]) : defaultRepoRoot();
  if (!mode) {
    console.error("usage: gui_states_contract.mjs [--write|--check] [--root DIR]");
    process.exit(2);
  }
  const { contract, problems } = buildContract(root);
  const regenerated = serialize(contract);
  const onDisk = readContractText(root);
  printSummary(contract);
  for (const p of problems) console.log(`[contract] PROBLEM ${p}`);

  if (mode === "write") {
    const delta = stateDelta(onDisk, regenerated);
    const target = path.join(root, CONTRACT_REL);
    fs.mkdirSync(path.dirname(target), { recursive: true });
    fs.writeFileSync(target, regenerated);
    console.log(`[contract] wrote ${CONTRACT_REL}`);
    for (const id of delta.removed)
      console.log(`[contract] STATE LOST (on disk, but the code no longer produces it): ${id}`);
    for (const id of delta.added) console.log(`[contract] STATE ADDED: ${id}`);
    for (const id of delta.changed) console.log(`[contract] STATE CHANGED: ${id}`);
    if (problems.length)
      console.log(
        `[contract] ${problems.length} problem(s) above — the contract now follows the CODE; read them before committing.`,
      );
    // A state that disappeared is never acknowledged silently.
    process.exit(delta.removed.length || problems.length ? 1 : 0);
  }

  if (onDisk !== regenerated) {
    console.log("[contract] MISMATCH — the file on disk is not what the code generates.");
    const delta = stateDelta(onDisk, regenerated);
    for (const id of delta.added)
      console.log(`[contract]   state in code but NOT in the file: ${id}`);
    for (const id of delta.removed)
      console.log(`[contract]   state in the file but NOT in code: ${id}`);
    for (const id of delta.changed)
      console.log(`[contract]   state drifted (same id, different code facts): ${id}`);
    console.log(unifiedDiff(onDisk ?? "", regenerated));
    console.log(
      "[contract] run `npm run contract:update` to regenerate — after reading the problems above.",
    );
    process.exit(1);
  }
  if (problems.length) {
    console.log(
      `[contract] the FILE matches, but ${problems.length} code probe(s) failed — see the PROBLEM lines above.`,
    );
    process.exit(1);
  }
  console.log("[contract] OK — the file on disk is exactly what the code generates.");
  process.exit(0);
}

const invokedDirectly =
  process.argv[1] && path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url));
if (invokedDirectly) main();
