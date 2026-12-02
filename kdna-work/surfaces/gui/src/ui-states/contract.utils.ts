// Shared helpers for the UI state contract suites (阶段 15 修复单 C).
//
// Deliberately NOT a `*.test.ts` file: importing one test file from another would register its
// suites twice. Both suites drive the real CLI entry point (`scripts/gui_states_contract.mjs`)
// rather than importing internal functions, so what is tested is what the gate runs.
import { execFileSync } from "node:child_process";
import { existsSync } from "node:fs";
import { dirname, join, resolve } from "node:path";

export const GENERATOR_REL = "kdna-work/surfaces/gui/scripts/gui_states_contract.mjs";
export const CONTRACT_REL = "kdna-work/surfaces/gui/src/ui-states/states.contract.json";

/** The five UI gates a state can be covered by. */
export const GATES = ["vitest", "e2e", "visual", "journey", "axe"];

/** The repo root, found from cwd (vitest may run from the gui dir or from the repo root). */
export function findRepoRoot(): string {
  let dir = process.cwd();
  for (let i = 0; i < 8; i++) {
    if (existsSync(resolve(dir, GENERATOR_REL))) return dir;
    const next = dirname(dir);
    if (next === dir) break;
    dir = next;
  }
  throw new Error(`could not locate ${GENERATOR_REL} from ${process.cwd()}`);
}

export const REPO = findRepoRoot();
export const GENERATOR = join(REPO, GENERATOR_REL);
export const CONTRACT = join(REPO, CONTRACT_REL);

export function runContract(args: string[]): { status: number; out: string } {
  try {
    const out = execFileSync(process.execPath, [GENERATOR, ...args], {
      encoding: "utf8",
      cwd: REPO,
    });
    return { status: 0, out };
  } catch (err) {
    const e = err as { status?: number | null; stdout?: string; stderr?: string };
    return { status: e.status ?? -1, out: `${e.stdout ?? ""}${e.stderr ?? ""}` };
  }
}
