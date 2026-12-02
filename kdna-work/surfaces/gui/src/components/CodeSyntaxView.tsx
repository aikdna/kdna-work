import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Icon } from "./Icon";
import "./CodeSyntaxView.css";

/** Threshold above which lexical highlighting gracefully degrades to plain text (200 KiB). */
export const LARGE_CODE_THRESHOLD_BYTES = 200 * 1024;

export type CodeLanguage =
  | "typescript"
  | "javascript"
  | "python"
  | "json"
  | "yaml"
  | "sql"
  | "bash"
  | "rust"
  | "css"
  | "html"
  | "markdown"
  | "plain";

export type TokenKind =
  | "plain"
  | "keyword"
  | "string"
  | "number"
  | "comment"
  | "type"
  | "property"
  | "attr"
  | "decorator"
  | "operator"
  | "heading";

export interface SyntaxToken {
  kind: TokenKind;
  value: string;
}

const LANGUAGE_LABELS: Record<CodeLanguage, string> = {
  typescript: "TypeScript",
  javascript: "JavaScript",
  python: "Python",
  json: "JSON",
  yaml: "YAML",
  sql: "SQL",
  bash: "Shell",
  rust: "Rust",
  css: "CSS",
  html: "HTML",
  markdown: "Markdown",
  plain: "Text",
};

const EXT_TO_LANGUAGE: Record<string, CodeLanguage> = {
  ts: "typescript",
  tsx: "typescript",
  mts: "typescript",
  cts: "typescript",
  js: "javascript",
  jsx: "javascript",
  mjs: "javascript",
  cjs: "javascript",
  py: "python",
  pyi: "python",
  pyw: "python",
  json: "json",
  jsonc: "json",
  jsonl: "json",
  yaml: "yaml",
  yml: "yaml",
  toml: "yaml",
  ini: "yaml",
  cfg: "yaml",
  conf: "yaml",
  sql: "sql",
  sh: "bash",
  bash: "bash",
  zsh: "bash",
  ksh: "bash",
  env: "bash",
  rs: "rust",
  css: "css",
  scss: "css",
  less: "css",
  html: "html",
  htm: "html",
  xml: "html",
  svg: "html",
  xhtml: "html",
  plist: "html",
  md: "markdown",
  markdown: "markdown",
  mdx: "markdown",
};

const BASENAME_TO_LANGUAGE: Record<string, CodeLanguage> = {
  dockerfile: "bash",
  makefile: "bash",
  ".bashrc": "bash",
  ".zshrc": "bash",
  ".bash_profile": "bash",
  ".env": "bash",
  ".env.local": "bash",
  ".env.example": "bash",
};

/** Detect a supported syntax language from filename/path and optional first-line shebang. */
export function detectCodeLanguage(filename = "", code = ""): CodeLanguage {
  const normalized = (filename || "").trim().replace(/\\/g, "/");
  const base = (normalized.split("/").pop() || "").toLowerCase();
  if (base && BASENAME_TO_LANGUAGE[base]) {
    return BASENAME_TO_LANGUAGE[base];
  }
  const dot = base.lastIndexOf(".");
  if (dot > 0 && dot < base.length - 1) {
    const ext = base.slice(dot + 1);
    if (EXT_TO_LANGUAGE[ext]) return EXT_TO_LANGUAGE[ext];
  }
  if (code.startsWith("#!")) {
    const firstLine = code.slice(0, 120).toLowerCase();
    if (firstLine.includes("python")) return "python";
    if (firstLine.includes("node") || firstLine.includes("deno") || firstLine.includes("bun")) {
      return "javascript";
    }
    if (/\b(?:ba|z|k|a)?sh\b/.test(firstLine)) return "bash";
  }
  return "plain";
}

export function isCodeLanguageDetected(filename = "", code = ""): boolean {
  return detectCodeLanguage(filename, code) !== "plain";
}

function measureUtf8Bytes(text: string): number {
  if (text.length > LARGE_CODE_THRESHOLD_BYTES) return text.length;
  if (text.length * 3 <= LARGE_CODE_THRESHOLD_BYTES) return text.length;
  if (typeof TextEncoder !== "undefined") {
    return new TextEncoder().encode(text).length;
  }
  return text.length;
}

// ── Language Keyword Sets ───────────────────────────────────────────────────

const JS_TS_KEYWORDS = new Set([
  "as", "async", "await", "break", "case", "catch", "class", "const", "continue",
  "debugger", "declare", "default", "delete", "do", "else", "enum", "export",
  "extends", "false", "finally", "for", "from", "function", "if", "implements",
  "import", "in", "infer", "instanceof", "interface", "is", "keyof", "let",
  "namespace", "new", "null", "of", "override", "private", "protected", "public",
  "readonly", "return", "satisfies", "static", "super", "switch", "this", "throw",
  "true", "try", "type", "typeof", "undefined", "var", "void", "while", "with", "yield",
]);

const PYTHON_KEYWORDS = new Set([
  "False", "None", "True", "and", "as", "assert", "async", "await", "break",
  "case", "class", "continue", "def", "del", "elif", "else", "except", "finally",
  "for", "from", "global", "if", "import", "in", "is", "lambda", "match",
  "nonlocal", "not", "or", "pass", "raise", "return", "try", "while", "with", "yield",
]);

const RUST_KEYWORDS = new Set([
  "as", "async", "await", "break", "const", "continue", "crate", "dyn", "else",
  "enum", "extern", "false", "fn", "for", "if", "impl", "in", "let", "loop",
  "match", "mod", "move", "mut", "pub", "ref", "return", "self", "Self", "static",
  "struct", "super", "trait", "true", "type", "unsafe", "use", "where", "while",
]);

const RUST_PRIMITIVES = new Set([
  "bool", "char", "str", "u8", "u16", "u32", "u64", "u128", "usize",
  "i8", "i16", "i32", "i64", "i128", "isize", "f32", "f64", "Option", "Result",
  "String", "Vec", "Box", "Arc", "Rc", "Ok", "Err", "Some", "None",
]);

const SQL_KEYWORDS = new Set([
  "select", "from", "where", "insert", "into", "values", "update", "set", "delete",
  "create", "table", "index", "view", "alter", "drop", "join", "inner", "left",
  "right", "full", "outer", "cross", "on", "group", "by", "order", "asc", "desc",
  "having", "limit", "offset", "union", "all", "distinct", "as", "and", "or", "not",
  "in", "is", "null", "true", "false", "case", "when", "then", "else", "end",
  "between", "like", "ilike", "exists", "with", "recursive", "primary", "key",
  "foreign", "references", "unique", "default", "constraint", "returning", "begin",
  "commit", "rollback", "transaction", "coalesce", "count", "sum", "avg", "min", "max",
]);

const BASH_KEYWORDS = new Set([
  "if", "then", "else", "elif", "fi", "for", "in", "do", "done", "while", "until",
  "case", "esac", "function", "select", "export", "local", "readonly", "unset",
  "return", "exit", "break", "continue", "shift", "source", "trap", "eval", "exec",
  "set", "true", "false",
]);

// ── Lightweight Linear-Time Lexers ──────────────────────────────────────────

function pushToken(out: SyntaxToken[], kind: TokenKind, value: string): void {
  if (!value) return;
  const last = out[out.length - 1];
  if (last && last.kind === kind) {
    last.value += value;
  } else {
    out.push({ kind, value });
  }
}

function isIdentStart(ch: string): boolean {
  const c = ch.charCodeAt(0);
  return (c >= 65 && c <= 90) || (c >= 97 && c <= 122) || c === 95 || c === 36;
}

function isIdentChar(ch: string): boolean {
  const c = ch.charCodeAt(0);
  return (
    (c >= 65 && c <= 90) ||
    (c >= 97 && c <= 122) ||
    (c >= 48 && c <= 57) ||
    c === 95 ||
    c === 36
  );
}

function isDigit(ch: string): boolean {
  const c = ch.charCodeAt(0);
  return c >= 48 && c <= 57;
}

function readQuoted(line: string, start: number, quote: string): number {
  let i = start + 1;
  while (i < line.length) {
    if (line[i] === "\\" && i + 1 < line.length) {
      i += 2;
      continue;
    }
    if (line[i] === quote) return i + 1;
    i += 1;
  }
  return line.length;
}

function readNumber(line: string, start: number): number {
  let i = start;
  if (line[i] === "0" && (line[i + 1] === "x" || line[i + 1] === "X" || line[i + 1] === "b" || line[i + 1] === "o")) {
    i += 2;
    while (i < line.length && /[0-9a-fA-F_]/.test(line[i])) i += 1;
    return i;
  }
  while (i < line.length && (isDigit(line[i]) || line[i] === "_")) i += 1;
  if (line[i] === "." && i + 1 < line.length && isDigit(line[i + 1])) {
    i += 1;
    while (i < line.length && (isDigit(line[i]) || line[i] === "_")) i += 1;
  }
  if ((line[i] === "e" || line[i] === "E") && i + 1 < line.length) {
    let j = i + 1;
    if (line[j] === "+" || line[j] === "-") j += 1;
    if (j < line.length && isDigit(line[j])) {
      i = j;
      while (i < line.length && (isDigit(line[i]) || line[i] === "_")) i += 1;
    }
  }
  return i;
}

function tokenizeCLike(
  lines: string[],
  lang: "typescript" | "javascript" | "rust",
): SyntaxToken[][] {
  const keywords = lang === "rust" ? RUST_KEYWORDS : JS_TS_KEYWORDS;
  let inBlockComment = false;

  return lines.map((line) => {
    const tokens: SyntaxToken[] = [];
    let i = 0;
    while (i < line.length) {
      if (inBlockComment) {
        const end = line.indexOf("*/", i);
        if (end === -1) {
          pushToken(tokens, "comment", line.slice(i));
          break;
        }
        pushToken(tokens, "comment", line.slice(i, end + 2));
        inBlockComment = false;
        i = end + 2;
        continue;
      }

      const ch = line[i];
      const next = line[i + 1] || "";

      // Line comment
      if (ch === "/" && next === "/") {
        pushToken(tokens, "comment", line.slice(i));
        break;
      }
      // Block comment start
      if (ch === "/" && next === "*") {
        const end = line.indexOf("*/", i + 2);
        if (end === -1) {
          pushToken(tokens, "comment", line.slice(i));
          inBlockComment = true;
          break;
        }
        pushToken(tokens, "comment", line.slice(i, end + 2));
        i = end + 2;
        continue;
      }
      // Rust attribute `#[...]` or TS decorator `@foo`
      if (lang === "rust" && ch === "#" && (next === "[" || (next === "!" && line[i + 2] === "["))) {
        const close = line.indexOf("]", i);
        const end = close === -1 ? line.length : close + 1;
        pushToken(tokens, "decorator", line.slice(i, end));
        i = end;
        continue;
      }
      if (lang !== "rust" && ch === "@" && i + 1 < line.length && isIdentStart(next)) {
        let j = i + 1;
        while (j < line.length && (isIdentChar(line[j]) || line[j] === ".")) j += 1;
        pushToken(tokens, "decorator", line.slice(i, j));
        i = j;
        continue;
      }
      // Strings (and Rust lifetimes vs char literals)
      if (ch === '"' || ch === "`" || (ch === "'" && lang !== "rust")) {
        const end = readQuoted(line, i, ch);
        pushToken(tokens, "string", line.slice(i, end));
        i = end;
        continue;
      }
      if (lang === "rust" && ch === "'") {
        // Char literal `'a'` or `'\n'` vs lifetime `'static`
        const charEnd = line[i + 1] === "\\" ? i + 4 : i + 3;
        if (charEnd <= line.length && line[charEnd - 1] === "'") {
          pushToken(tokens, "string", line.slice(i, charEnd));
          i = charEnd;
          continue;
        }
        if (i + 1 < line.length && isIdentStart(next)) {
          let j = i + 1;
          while (j < line.length && isIdentChar(line[j])) j += 1;
          pushToken(tokens, "attr", line.slice(i, j));
          i = j;
          continue;
        }
      }
      // Numbers
      if (isDigit(ch)) {
        const end = readNumber(line, i);
        pushToken(tokens, "number", line.slice(i, end));
        i = end;
        continue;
      }
      // Identifiers, keywords, types, Rust macros (`println!`)
      if (isIdentStart(ch)) {
        let j = i + 1;
        while (j < line.length && isIdentChar(line[j])) j += 1;
        const word = line.slice(i, j);
        if (lang === "rust" && line[j] === "!") {
          pushToken(tokens, "decorator", word + "!");
          i = j + 1;
          continue;
        }
        if (keywords.has(word)) {
          pushToken(tokens, "keyword", word);
        } else if (
          (lang === "rust" && RUST_PRIMITIVES.has(word)) ||
          (word.length > 1 && word[0] >= "A" && word[0] <= "Z" && /[a-z]/.test(word))
        ) {
          pushToken(tokens, "type", word);
        } else {
          pushToken(tokens, "plain", word);
        }
        i = j;
        continue;
      }
      // Operators
      if ("=+-*/%<>!&|^~?:".includes(ch)) {
        pushToken(tokens, "operator", ch);
        i += 1;
        continue;
      }
      pushToken(tokens, "plain", ch);
      i += 1;
    }
    return tokens;
  });
}

function tokenizePython(lines: string[]): SyntaxToken[][] {
  let tripleQuote: '"""' | "'''" | null = null;

  return lines.map((line) => {
    const tokens: SyntaxToken[] = [];
    let i = 0;
    while (i < line.length) {
      if (tripleQuote) {
        const end = line.indexOf(tripleQuote, i);
        if (end === -1) {
          pushToken(tokens, "string", line.slice(i));
          break;
        }
        pushToken(tokens, "string", line.slice(i, end + 3));
        tripleQuote = null;
        i = end + 3;
        continue;
      }

      const ch = line[i];
      if (ch === "#") {
        pushToken(tokens, "comment", line.slice(i));
        break;
      }
      if (ch === "@" && line.slice(0, i).trim() === "") {
        let j = i + 1;
        while (j < line.length && (isIdentChar(line[j]) || line[j] === ".")) j += 1;
        pushToken(tokens, "decorator", line.slice(i, j));
        i = j;
        continue;
      }
      // Optional string prefix `f`, `r`, `b`, `u`
      let prefixLen = 0;
      if ("fFrRbBuU".includes(ch)) {
        const after = line[i + 1] || "";
        const after2 = line[i + 2] || "";
        if (after === '"' || after === "'") {
          prefixLen = 1;
        } else if ("fFrRbBuU".includes(after) && (after2 === '"' || after2 === "'")) {
          prefixLen = 2;
        }
      }
      const qPos = i + prefixLen;
      const q = line[qPos];
      if (q === '"' || q === "'") {
        const triple = line.slice(qPos, qPos + 3);
        if (triple === '"""' || triple === "'''") {
          const end = line.indexOf(triple, qPos + 3);
          if (end === -1) {
            pushToken(tokens, "string", line.slice(i));
            tripleQuote = triple;
            break;
          }
          pushToken(tokens, "string", line.slice(i, end + 3));
          i = end + 3;
          continue;
        }
        const end = readQuoted(line, qPos, q);
        pushToken(tokens, "string", line.slice(i, end));
        i = end;
        continue;
      }
      if (isDigit(ch)) {
        const end = readNumber(line, i);
        pushToken(tokens, "number", line.slice(i, end));
        i = end;
        continue;
      }
      if (isIdentStart(ch)) {
        let j = i + 1;
        while (j < line.length && isIdentChar(line[j])) j += 1;
        const word = line.slice(i, j);
        if (PYTHON_KEYWORDS.has(word)) {
          pushToken(tokens, "keyword", word);
        } else if (word.length > 1 && word[0] >= "A" && word[0] <= "Z" && /[a-z]/.test(word)) {
          pushToken(tokens, "type", word);
        } else {
          pushToken(tokens, "plain", word);
        }
        i = j;
        continue;
      }
      if ("=+-*/%<>!&|^~:".includes(ch)) {
        pushToken(tokens, "operator", ch);
        i += 1;
        continue;
      }
      pushToken(tokens, "plain", ch);
      i += 1;
    }
    return tokens;
  });
}

function tokenizeJson(lines: string[]): SyntaxToken[][] {
  return lines.map((line) => {
    const tokens: SyntaxToken[] = [];
    let i = 0;
    while (i < line.length) {
      const ch = line[i];
      if (ch === "/" && line[i + 1] === "/") {
        pushToken(tokens, "comment", line.slice(i));
        break;
      }
      if (ch === '"') {
        const end = readQuoted(line, i, '"');
        let look = end;
        while (look < line.length && (line[look] === " " || line[look] === "\t")) look += 1;
        const isKey = line[look] === ":";
        pushToken(tokens, isKey ? "property" : "string", line.slice(i, end));
        i = end;
        continue;
      }
      if (ch === "-" && i + 1 < line.length && isDigit(line[i + 1])) {
        const end = readNumber(line, i + 1);
        pushToken(tokens, "number", line.slice(i, end));
        i = end;
        continue;
      }
      if (isDigit(ch)) {
        const end = readNumber(line, i);
        pushToken(tokens, "number", line.slice(i, end));
        i = end;
        continue;
      }
      if (isIdentStart(ch)) {
        let j = i + 1;
        while (j < line.length && isIdentChar(line[j])) j += 1;
        const word = line.slice(i, j);
        pushToken(
          tokens,
          word === "true" || word === "false" || word === "null" ? "keyword" : "plain",
          word,
        );
        i = j;
        continue;
      }
      pushToken(tokens, "plain", ch);
      i += 1;
    }
    return tokens;
  });
}

function tokenizeYaml(lines: string[]): SyntaxToken[][] {
  return lines.map((line) => {
    const tokens: SyntaxToken[] = [];
    const trimmed = line.trimStart();
    if (trimmed.startsWith("#")) {
      pushToken(tokens, "comment", line);
      return tokens;
    }
    if (trimmed === "---" || trimmed === "...") {
      pushToken(tokens, "operator", line);
      return tokens;
    }
    // TOML/INI section header `[section]`
    if (/^\[[^\]]+\]\s*$/.test(trimmed)) {
      pushToken(tokens, "heading", line);
      return tokens;
    }
    // YAML `key: value` or TOML `key = value`
    const keyMatch = /^(\s*(?:-\s+)?)([A-Za-z0-9_.\-"']+)(\s*[:=])(.*)$/.exec(line);
    if (keyMatch) {
      pushToken(tokens, "plain", keyMatch[1]);
      pushToken(tokens, "property", keyMatch[2]);
      pushToken(tokens, "operator", keyMatch[3]);
      tokenizeYamlValue(keyMatch[4], tokens);
      return tokens;
    }
    tokenizeYamlValue(line, tokens);
    return tokens;
  });
}

function tokenizeYamlValue(rest: string, tokens: SyntaxToken[]): void {
  let i = 0;
  while (i < rest.length) {
    const ch = rest[i];
    if (ch === "#" && (i === 0 || rest[i - 1] === " " || rest[i - 1] === "\t")) {
      pushToken(tokens, "comment", rest.slice(i));
      break;
    }
    if (ch === '"' || ch === "'") {
      const end = readQuoted(rest, i, ch);
      pushToken(tokens, "string", rest.slice(i, end));
      i = end;
      continue;
    }
    if ((ch === "-" && i + 1 < rest.length && isDigit(rest[i + 1])) || isDigit(ch)) {
      const end = ch === "-" ? readNumber(rest, i + 1) : readNumber(rest, i);
      pushToken(tokens, "number", rest.slice(i, end));
      i = end;
      continue;
    }
    if (isIdentStart(ch)) {
      let j = i + 1;
      while (j < rest.length && (isIdentChar(rest[j]) || rest[j] === "-")) j += 1;
      const word = rest.slice(i, j);
      const low = word.toLowerCase();
      pushToken(
        tokens,
        low === "true" || low === "false" || low === "null" || low === "yes" || low === "no"
          ? "keyword"
          : "plain",
        word,
      );
      i = j;
      continue;
    }
    pushToken(tokens, "plain", ch);
    i += 1;
  }
}

function tokenizeSql(lines: string[]): SyntaxToken[][] {
  let inBlockComment = false;
  return lines.map((line) => {
    const tokens: SyntaxToken[] = [];
    let i = 0;
    while (i < line.length) {
      if (inBlockComment) {
        const end = line.indexOf("*/", i);
        if (end === -1) {
          pushToken(tokens, "comment", line.slice(i));
          break;
        }
        pushToken(tokens, "comment", line.slice(i, end + 2));
        inBlockComment = false;
        i = end + 2;
        continue;
      }
      const ch = line[i];
      const next = line[i + 1] || "";
      if (ch === "-" && next === "-") {
        pushToken(tokens, "comment", line.slice(i));
        break;
      }
      if (ch === "/" && next === "*") {
        const end = line.indexOf("*/", i + 2);
        if (end === -1) {
          pushToken(tokens, "comment", line.slice(i));
          inBlockComment = true;
          break;
        }
        pushToken(tokens, "comment", line.slice(i, end + 2));
        i = end + 2;
        continue;
      }
      if (ch === "'" || ch === '"') {
        const end = readQuoted(line, i, ch);
        pushToken(tokens, ch === "'" ? "string" : "property", line.slice(i, end));
        i = end;
        continue;
      }
      if (isDigit(ch)) {
        const end = readNumber(line, i);
        pushToken(tokens, "number", line.slice(i, end));
        i = end;
        continue;
      }
      if (isIdentStart(ch)) {
        let j = i + 1;
        while (j < line.length && isIdentChar(line[j])) j += 1;
        const word = line.slice(i, j);
        pushToken(tokens, SQL_KEYWORDS.has(word.toLowerCase()) ? "keyword" : "plain", word);
        i = j;
        continue;
      }
      if ("=<>!+-*/|".includes(ch)) {
        pushToken(tokens, "operator", ch);
        i += 1;
        continue;
      }
      pushToken(tokens, "plain", ch);
      i += 1;
    }
    return tokens;
  });
}

function tokenizeBash(lines: string[]): SyntaxToken[][] {
  return lines.map((line) => {
    const tokens: SyntaxToken[] = [];
    let i = 0;
    while (i < line.length) {
      const ch = line[i];
      if (ch === "#" && (i === 0 || /\s/.test(line[i - 1]))) {
        pushToken(tokens, "comment", line.slice(i));
        break;
      }
      if (ch === '"' || ch === "'") {
        const end = readQuoted(line, i, ch);
        pushToken(tokens, "string", line.slice(i, end));
        i = end;
        continue;
      }
      if (ch === "$") {
        if (line[i + 1] === "{") {
          const close = line.indexOf("}", i + 2);
          const end = close === -1 ? line.length : close + 1;
          pushToken(tokens, "property", line.slice(i, end));
          i = end;
          continue;
        }
        let j = i + 1;
        while (j < line.length && (isIdentChar(line[j]) || "?@#*$!".includes(line[j]))) j += 1;
        pushToken(tokens, "property", line.slice(i, j));
        i = j;
        continue;
      }
      if (ch === "-" && i > 0 && /\s/.test(line[i - 1]) && /[A-Za-z-]/.test(line[i + 1] || "")) {
        let j = i + 1;
        while (j < line.length && /[A-Za-z0-9_-]/.test(line[j])) j += 1;
        pushToken(tokens, "attr", line.slice(i, j));
        i = j;
        continue;
      }
      if (isDigit(ch) && (i === 0 || /[\s=([:,]/.test(line[i - 1]))) {
        const end = readNumber(line, i);
        pushToken(tokens, "number", line.slice(i, end));
        i = end;
        continue;
      }
      if (isIdentStart(ch)) {
        let j = i + 1;
        while (j < line.length && isIdentChar(line[j])) j += 1;
        const word = line.slice(i, j);
        if (line[j] === "=") {
          pushToken(tokens, "property", word);
        } else if (BASH_KEYWORDS.has(word)) {
          pushToken(tokens, "keyword", word);
        } else {
          pushToken(tokens, "plain", word);
        }
        i = j;
        continue;
      }
      if ("|&;<>=".includes(ch)) {
        pushToken(tokens, "operator", ch);
        i += 1;
        continue;
      }
      pushToken(tokens, "plain", ch);
      i += 1;
    }
    return tokens;
  });
}

function tokenizeCss(lines: string[]): SyntaxToken[][] {
  let inBlockComment = false;
  return lines.map((line) => {
    const tokens: SyntaxToken[] = [];
    let i = 0;
    while (i < line.length) {
      if (inBlockComment) {
        const end = line.indexOf("*/", i);
        if (end === -1) {
          pushToken(tokens, "comment", line.slice(i));
          break;
        }
        pushToken(tokens, "comment", line.slice(i, end + 2));
        inBlockComment = false;
        i = end + 2;
        continue;
      }
      const ch = line[i];
      if (ch === "/" && line[i + 1] === "*") {
        const end = line.indexOf("*/", i + 2);
        if (end === -1) {
          pushToken(tokens, "comment", line.slice(i));
          inBlockComment = true;
          break;
        }
        pushToken(tokens, "comment", line.slice(i, end + 2));
        i = end + 2;
        continue;
      }
      if (ch === '"' || ch === "'") {
        const end = readQuoted(line, i, ch);
        pushToken(tokens, "string", line.slice(i, end));
        i = end;
        continue;
      }
      if (ch === "@") {
        let j = i + 1;
        while (j < line.length && /[A-Za-z0-9_-]/.test(line[j])) j += 1;
        pushToken(tokens, "keyword", line.slice(i, j));
        i = j;
        continue;
      }
      if (ch === "-" && line[i + 1] === "-") {
        let j = i + 2;
        while (j < line.length && /[A-Za-z0-9_-]/.test(line[j])) j += 1;
        pushToken(tokens, "property", line.slice(i, j));
        i = j;
        continue;
      }
      if (isDigit(ch)) {
        let j = readNumber(line, i);
        while (j < line.length && /[a-zA-Z%]/.test(line[j])) j += 1;
        pushToken(tokens, "number", line.slice(i, j));
        i = j;
        continue;
      }
      if (/[A-Za-z_-]/.test(ch)) {
        let j = i + 1;
        while (j < line.length && /[A-Za-z0-9_-]/.test(line[j])) j += 1;
        const word = line.slice(i, j);
        let look = j;
        while (look < line.length && line[look] === " ") look += 1;
        if (line[look] === ":") {
          pushToken(tokens, "property", word);
        } else if (line[look] === "(") {
          pushToken(tokens, "keyword", word);
        } else {
          pushToken(tokens, "plain", word);
        }
        i = j;
        continue;
      }
      pushToken(tokens, "plain", ch);
      i += 1;
    }
    return tokens;
  });
}

function tokenizeHtml(lines: string[]): SyntaxToken[][] {
  let inComment = false;
  return lines.map((line) => {
    const tokens: SyntaxToken[] = [];
    let i = 0;
    while (i < line.length) {
      if (inComment) {
        const end = line.indexOf("-->", i);
        if (end === -1) {
          pushToken(tokens, "comment", line.slice(i));
          break;
        }
        pushToken(tokens, "comment", line.slice(i, end + 3));
        inComment = false;
        i = end + 3;
        continue;
      }
      if (line.startsWith("<!--", i)) {
        const end = line.indexOf("-->", i + 4);
        if (end === -1) {
          pushToken(tokens, "comment", line.slice(i));
          inComment = true;
          break;
        }
        pushToken(tokens, "comment", line.slice(i, end + 3));
        i = end + 3;
        continue;
      }
      if (line[i] === "<") {
        let j = i + 1;
        pushToken(tokens, "operator", "<");
        if (line[j] === "/" || line[j] === "!" || line[j] === "?") {
          pushToken(tokens, "operator", line[j]);
          j += 1;
        }
        const tagStart = j;
        while (j < line.length && /[A-Za-z0-9_:-]/.test(line[j])) j += 1;
        if (j > tagStart) pushToken(tokens, "keyword", line.slice(tagStart, j));
        while (j < line.length && line[j] !== ">") {
          if (line[j] === '"' || line[j] === "'") {
            const end = readQuoted(line, j, line[j]);
            pushToken(tokens, "string", line.slice(j, end));
            j = end;
          } else if (/[A-Za-z_:@-]/.test(line[j])) {
            const attrStart = j;
            while (j < line.length && /[A-Za-z0-9_.:@-]/.test(line[j])) j += 1;
            pushToken(tokens, "attr", line.slice(attrStart, j));
          } else if (line[j] === "=" || line[j] === "/") {
            pushToken(tokens, "operator", line[j]);
            j += 1;
          } else {
            pushToken(tokens, "plain", line[j]);
            j += 1;
          }
        }
        if (j < line.length && line[j] === ">") {
          pushToken(tokens, "operator", ">");
          j += 1;
        }
        i = j;
        continue;
      }
      const nextTag = line.indexOf("<", i);
      if (nextTag === -1) {
        pushToken(tokens, "plain", line.slice(i));
        break;
      }
      pushToken(tokens, "plain", line.slice(i, nextTag));
      i = nextTag;
    }
    return tokens;
  });
}

function tokenizeMarkdown(lines: string[]): SyntaxToken[][] {
  let inFence = false;
  return lines.map((line) => {
    const tokens: SyntaxToken[] = [];
    const trimmed = line.trimStart();
    if (trimmed.startsWith("```") || trimmed.startsWith("~~~")) {
      inFence = !inFence;
      pushToken(tokens, "decorator", line);
      return tokens;
    }
    if (inFence) {
      pushToken(tokens, "string", line);
      return tokens;
    }
    if (/^#{1,6}\s/.test(trimmed)) {
      pushToken(tokens, "heading", line);
      return tokens;
    }
    if (/^>\s?/.test(trimmed)) {
      pushToken(tokens, "comment", line);
      return tokens;
    }
    // Inline code spans and links
    let i = 0;
    while (i < line.length) {
      if (line[i] === "`") {
        const end = line.indexOf("`", i + 1);
        if (end !== -1) {
          pushToken(tokens, "string", line.slice(i, end + 1));
          i = end + 1;
          continue;
        }
      }
      if (line[i] === "*" && line[i + 1] === "*") {
        const end = line.indexOf("**", i + 2);
        if (end !== -1) {
          pushToken(tokens, "keyword", line.slice(i, end + 2));
          i = end + 2;
          continue;
        }
      }
      pushToken(tokens, "plain", line[i]);
      i += 1;
    }
    return tokens;
  });
}

/** Tokenize source code line-by-line into semantic token arrays. */
export function tokenizeCode(code: string, language: CodeLanguage): SyntaxToken[][] {
  const lines = code.split(/\r?\n/);
  switch (language) {
    case "typescript":
    case "javascript":
    case "rust":
      return tokenizeCLike(lines, language);
    case "python":
      return tokenizePython(lines);
    case "json":
      return tokenizeJson(lines);
    case "yaml":
      return tokenizeYaml(lines);
    case "sql":
      return tokenizeSql(lines);
    case "bash":
      return tokenizeBash(lines);
    case "css":
      return tokenizeCss(lines);
    case "html":
      return tokenizeHtml(lines);
    case "markdown":
      return tokenizeMarkdown(lines);
    default:
      return lines.map((line) => (line ? [{ kind: "plain", value: line }] : []));
  }
}

export interface CodeSyntaxViewProps {
  code: string;
  filename?: string;
  language?: CodeLanguage;
  className?: string;
}

export function CodeSyntaxView({
  code,
  filename = "",
  language,
  className = "",
}: CodeSyntaxViewProps) {
  const { i18n } = useTranslation();
  const isEn = (i18n.resolvedLanguage || i18n.language || "zh").toLowerCase().startsWith("en");
  const [copyState, setCopyState] = useState<"idle" | "copied" | "error">("idle");
  const resetTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (resetTimerRef.current !== null) {
        window.clearTimeout(resetTimerRef.current);
      }
    };
  }, []);

  const resolvedLanguage = useMemo(
    () => language ?? detectCodeLanguage(filename, code),
    [language, filename, code],
  );

  const byteSize = useMemo(() => measureUtf8Bytes(code), [code]);
  const isLargeFile = byteSize > LARGE_CODE_THRESHOLD_BYTES;

  const lineCount = useMemo(() => {
    if (!code) return 0;
    let count = 1;
    for (let i = 0; i < code.length; i += 1) {
      if (code.charCodeAt(i) === 10) count += 1;
    }
    return count;
  }, [code]);

  const tokenizedLines = useMemo(() => {
    if (isLargeFile) return null;
    return tokenizeCode(code, resolvedLanguage);
  }, [code, resolvedLanguage, isLargeFile]);

  const handleCopy = useCallback(async () => {
    try {
      if (!navigator.clipboard || typeof navigator.clipboard.writeText !== "function") {
        throw new Error("clipboard_unavailable");
      }
      await navigator.clipboard.writeText(code);
      setCopyState("copied");
    } catch {
      setCopyState("error");
    }
    if (resetTimerRef.current !== null) {
      window.clearTimeout(resetTimerRef.current);
    }
    resetTimerRef.current = window.setTimeout(() => {
      setCopyState("idle");
      resetTimerRef.current = null;
    }, 1800);
  }, [code]);

  const copyLabel =
    copyState === "copied"
      ? isEn
        ? "Copied"
        : "已复制"
      : copyState === "error"
        ? isEn
          ? "Copy failed"
          : "复制失败"
        : isEn
          ? "Copy"
          : "复制";

  const linesLabel = isEn
    ? `${lineCount} ${lineCount === 1 ? "line" : "lines"}`
    : `${lineCount} 行`;

  const largeNotice = isEn
    ? "Large file (>200 KB) · Plain text mode"
    : "大文件（>200 KB）· 已切换纯文本防卡顿";

  return (
    <div
      className={`code-syntax-view ${className}`.trim()}
      data-testid="code-syntax-view"
      data-language={resolvedLanguage}
      data-degraded={isLargeFile ? "true" : "false"}
    >
      <div className="code-syntax-header">
        <div className="code-syntax-meta">
          <span className="code-syntax-lang" data-testid="code-syntax-lang">
            {LANGUAGE_LABELS[resolvedLanguage]}
          </span>
          <span className="code-syntax-lines-count">{linesLabel}</span>
          {isLargeFile && (
            <span className="code-syntax-degraded-pill" data-testid="code-syntax-degraded-notice">
              {largeNotice}
            </span>
          )}
        </div>
        <button
          type="button"
          className="code-syntax-copy-btn"
          data-testid="code-syntax-copy"
          aria-label={copyLabel}
          title={copyLabel}
          onClick={() => void handleCopy()}
        >
          <Icon name="copy" size={13} />
          <span>{copyLabel}</span>
        </button>
      </div>

      {isLargeFile || !tokenizedLines ? (
        <pre className="code-syntax-plain" data-testid="code-syntax-plain">
          {code}
        </pre>
      ) : (
        <div className="code-syntax-scroll">
          <pre className="code-syntax-pre" data-testid="code-syntax-highlighted">
            <code className="code-syntax-code">
              {tokenizedLines.map((tokens, idx) => (
                <div className="code-syntax-row" key={idx} data-line-number={idx + 1}>
                  <span className="code-syntax-ln" aria-hidden="true">
                    {idx + 1}
                  </span>
                  <span className="code-syntax-line-content">
                    {tokens.length === 0
                      ? "\n"
                      : tokens.map((tok, tIdx) =>
                          tok.kind === "plain" ? (
                            <span key={tIdx}>{tok.value}</span>
                          ) : (
                            <span
                              key={tIdx}
                              className={`csv-tok-${tok.kind}`}
                              data-token={tok.kind}
                            >
                              {tok.value}
                            </span>
                          ),
                        )}
                  </span>
                </div>
              ))}
            </code>
          </pre>
        </div>
      )}
    </div>
  );
}
