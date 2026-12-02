import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import i18n, { initI18n } from "../i18n";
import { ArtifactViewer } from "./RightRail";
import {
  CodeSyntaxView,
  LARGE_CODE_THRESHOLD_BYTES,
  detectCodeLanguage,
  tokenizeCode,
} from "./CodeSyntaxView";

initI18n();

beforeEach(async () => {
  await i18n.changeLanguage("zh");
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("CodeSyntaxView language detection and tokenization", () => {
  it("detects all supported languages from extensions and shebangs", () => {
    expect(detectCodeLanguage("src/app.tsx")).toBe("typescript");
    expect(detectCodeLanguage("index.mjs")).toBe("javascript");
    expect(detectCodeLanguage("coworker/office_preview.py")).toBe("python");
    expect(detectCodeLanguage("package.json")).toBe("json");
    expect(detectCodeLanguage("config/pipeline.yaml")).toBe("yaml");
    expect(detectCodeLanguage("migrations/init.sql")).toBe("sql");
    expect(detectCodeLanguage("scripts/release.sh")).toBe("bash");
    expect(detectCodeLanguage("src/lib.rs")).toBe("rust");
    expect(detectCodeLanguage("src/styles.css")).toBe("css");
    expect(detectCodeLanguage("public/index.html")).toBe("html");
    expect(detectCodeLanguage("README.md")).toBe("markdown");
    expect(detectCodeLanguage("run", "#!/usr/bin/env python3\nprint(1)")).toBe("python");
    expect(detectCodeLanguage("notes.txt")).toBe("plain");
  });

  it("highlights TypeScript, Python, JSON, YAML, SQL, Bash, Rust, CSS, HTML, and Markdown tokens", () => {
    const ts = tokenizeCode('export const count: number = 42; // total\nconst s = "ok";', "typescript");
    expect(ts[0].some((t) => t.kind === "keyword" && t.value === "export")).toBe(true);
    expect(ts[0].some((t) => t.kind === "number" && t.value === "42")).toBe(true);
    expect(ts[0].some((t) => t.kind === "comment" && t.value.includes("total"))).toBe(true);
    expect(ts[1].some((t) => t.kind === "string" && t.value === '"ok"')).toBe(true);

    const py = tokenizeCode('@dataclass\ndef calc(x: int) -> str:\n    return "hi" # note', "python");
    expect(py[0].some((t) => t.kind === "decorator" && t.value === "@dataclass")).toBe(true);
    expect(py[1].some((t) => t.kind === "keyword" && t.value === "def")).toBe(true);
    expect(py[2].some((t) => t.kind === "string" && t.value === '"hi"')).toBe(true);
    expect(py[2].some((t) => t.kind === "comment")).toBe(true);

    const json = tokenizeCode('{"enabled": true, "limit": 16}', "json");
    expect(json[0].some((t) => t.kind === "property" && t.value === '"enabled"')).toBe(true);
    expect(json[0].some((t) => t.kind === "keyword" && t.value === "true")).toBe(true);
    expect(json[0].some((t) => t.kind === "number" && t.value === "16")).toBe(true);

    const yaml = tokenizeCode("service: kdna-work\nretries: 3 # max", "yaml");
    expect(yaml[0].some((t) => t.kind === "property" && t.value === "service")).toBe(true);
    expect(yaml[1].some((t) => t.kind === "number" && t.value === "3")).toBe(true);
    expect(yaml[1].some((t) => t.kind === "comment")).toBe(true);

    const sql = tokenizeCode("SELECT id FROM tasks WHERE active = 1 -- filter", "sql");
    expect(sql[0].some((t) => t.kind === "keyword" && t.value === "SELECT")).toBe(true);
    expect(sql[0].some((t) => t.kind === "comment")).toBe(true);

    const bash = tokenizeCode('export MODE="safe"\necho $MODE --verbose', "bash");
    expect(bash[0].some((t) => t.kind === "keyword" && t.value === "export")).toBe(true);
    expect(bash[1].some((t) => t.kind === "property" && t.value === "$MODE")).toBe(true);
    expect(bash[1].some((t) => t.kind === "attr" && t.value === "--verbose")).toBe(true);

    const rust = tokenizeCode('#[derive(Debug)]\npub fn main() { println!("ok"); }', "rust");
    expect(rust[0].some((t) => t.kind === "decorator")).toBe(true);
    expect(rust[1].some((t) => t.kind === "keyword" && t.value === "pub")).toBe(true);
    expect(rust[1].some((t) => t.kind === "decorator" && t.value === "println!")).toBe(true);

    const css = tokenizeCode(".card { color: var(--ink); padding: 12px; }", "css");
    expect(css[0].some((t) => t.kind === "property" && t.value === "color")).toBe(true);
    expect(css[0].some((t) => t.kind === "property" && t.value === "--ink")).toBe(true);
    expect(css[0].some((t) => t.kind === "number" && t.value === "12px")).toBe(true);

    const html = tokenizeCode('<div class="panel"><!-- note -->Hi</div>', "html");
    expect(html[0].some((t) => t.kind === "keyword" && t.value === "div")).toBe(true);
    expect(html[0].some((t) => t.kind === "attr" && t.value === "class")).toBe(true);
    expect(html[0].some((t) => t.kind === "comment")).toBe(true);

    const md = tokenizeCode("# Title\nUse `kdna` for **decisions**", "markdown");
    expect(md[0].some((t) => t.kind === "heading")).toBe(true);
    expect(md[1].some((t) => t.kind === "string" && t.value === "`kdna`")).toBe(true);
  });
});

describe("CodeSyntaxView component", () => {
  it("renders line numbers, semantic token spans, and copies code cleanly", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });

    const sample = 'const answer = 42;\nexport default answer;';
    render(<CodeSyntaxView code={sample} filename="answer.ts" />);

    expect(screen.getByTestId("code-syntax-lang").textContent).toBe("TypeScript");
    expect(screen.getByTestId("code-syntax-view").getAttribute("data-degraded")).toBe("false");

    const rows = document.querySelectorAll(".code-syntax-row");
    expect(rows).toHaveLength(2);
    expect(rows[0].querySelector(".code-syntax-ln")?.textContent).toBe("1");
    expect(rows[1].querySelector(".code-syntax-ln")?.textContent).toBe("2");
    expect(document.querySelector('[data-token="keyword"]')?.textContent).toBe("const");
    expect(document.querySelector('[data-token="number"]')?.textContent).toBe("42");

    fireEvent.click(screen.getByTestId("code-syntax-copy"));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(sample));
    expect(screen.getByTestId("code-syntax-copy").textContent).toContain("已复制");
  });

  it("gracefully degrades files over 200 KB to plain text without freezing tokenization", () => {
    const huge = "const x = 1;\n".repeat(Math.ceil((LARGE_CODE_THRESHOLD_BYTES + 2048) / 13));
    render(<CodeSyntaxView code={huge} filename="generated.ts" />);

    expect(screen.getByTestId("code-syntax-view").getAttribute("data-degraded")).toBe("true");
    expect(screen.getByTestId("code-syntax-degraded-notice")).toBeTruthy();
    expect(screen.getByTestId("code-syntax-plain")).toBeTruthy();
    expect(screen.queryByTestId("code-syntax-highlighted")).toBeNull();
    expect(document.querySelectorAll('[data-token="keyword"]')).toHaveLength(0);
  });

  it("renders CodeSyntaxView inside ArtifactViewer for code and YAML config artifacts", () => {
    render(
      <ArtifactViewer
        sessionId="S"
        artifact={{ name: "deploy.yaml", path: "deploy.yaml", kind: "text", size: 32, modified_at: 0 }}
        content={{ ok: true, path: "deploy.yaml", kind: "text", content: "env: prod\nreplicas: 3" }}
        onBack={() => {}}
        onReload={async () => {}}
      />,
    );

    expect(screen.getByTestId("code-syntax-view").getAttribute("data-language")).toBe("yaml");
    expect(document.querySelector('[data-token="property"]')?.textContent).toBe("env");
    expect(document.querySelector('[data-token="number"]')?.textContent).toBe("3");
  });
});
