const FORBIDDEN_TAG_NAMES = new Set([
  "script",
  "iframe",
  "frame",
  "frameset",
  "object",
  "embed",
  "base",
  "meta",
  "link",
  "noscript",
  "applet",
  "form",
  "style",
  "svg",
  "math",
  "template",
  "animate",
  "set",
  "foreignobject",
  "audio",
  "video",
  "source",
  "portal",
  "slot",
]);

const FORBIDDEN_ATTR_NAMES = new Set([
  "srcdoc",
  "formaction",
  "action",
  "xlink:href",
  "srcset",
  "ping",
  "poster",
  "background",
  "dynsrc",
  "lowsrc",
]);

const UNSAFE_INLINE_STYLE_RE =
  /url\s*\(|expression\s*\(|@import|behavior\s*:|-moz-binding|javascript\s*:|vbscript\s*:|position\s*:\s*fixed/i;

const SCHEME_PREFIX_RE = /^[a-z][a-z0-9+.-]*:/i;

function decodeMinimalEntities(raw: string): string {
  return raw
    .replace(/&#x([0-9a-f]+);?/gi, (_, hex) => {
      const code = Number.parseInt(hex, 16);
      return Number.isFinite(code) ? String.fromCodePoint(code) : "";
    })
    .replace(/&#(\d+);?/g, (_, dec) => {
      const code = Number.parseInt(dec, 10);
      return Number.isFinite(code) ? String.fromCodePoint(code) : "";
    })
    .replace(/&colon;/gi, ":")
    .replace(/&tab;/gi, "\t")
    .replace(/&newline;/gi, "\n");
}

/**
 * Strict allowlist URL validator for embedded Reader HTML.
 * - `#` anchors and local relative paths (no scheme, not protocol-relative `//`)
 *   are allowed on `href` / `src`.
 * - `https:`, `http:`, and `mailto:` are allowed ONLY on `a[href]`.
 * - All other schemes (`javascript:`, `vbscript:`, `data:*`, `file:`, `blob:`,
 *   and remote `https://` `<img src>` tracking pixels) are rejected.
 */
export function isAllowedReaderUrl(tagName: string, attrName: string, rawValue: string): boolean {
  const cleaned = decodeMinimalEntities(String(rawValue ?? ""))
    .replace(/[\u0000-\u0020\u007f]+/g, "")
    .trim();
  if (!cleaned) return false;
  // Block protocol-relative URLs (//evil.example) and backslash tricks (\/)
  if (cleaned.startsWith("//") || cleaned.startsWith("\\")) return false;
  if (cleaned.startsWith("#")) return true;

  const lowerTag = tagName.toLowerCase();
  const lowerAttr = attrName.toLowerCase();

  if (SCHEME_PREFIX_RE.test(cleaned)) {
    if (lowerTag === "a" && lowerAttr === "href") {
      const lower = cleaned.toLowerCase();
      return (
        lower.startsWith("https://") ||
        lower.startsWith("http://") ||
        lower.startsWith("mailto:")
      );
    }
    return false;
  }

  // Relative local path without scheme (e.g., "./img.png", "/section", "chapter/1")
  return true;
}

function sanitizeNodeTree(root: DocumentFragment | Element): void {
  const children = Array.from(root.childNodes);
  for (const child of children) {
    if (child.nodeType !== 1) continue;
    const el = child as Element;
    const tag = el.tagName.toLowerCase();
    if (FORBIDDEN_TAG_NAMES.has(tag)) {
      el.remove();
      continue;
    }
    for (const attr of Array.from(el.attributes)) {
      const lower = attr.name.toLowerCase();
      if (lower.startsWith("on") || FORBIDDEN_ATTR_NAMES.has(lower)) {
        el.removeAttribute(attr.name);
        continue;
      }
      if (lower === "style") {
        if (UNSAFE_INLINE_STYLE_RE.test(attr.value)) {
          el.removeAttribute(attr.name);
        }
        continue;
      }
      if (lower === "href" || lower === "src") {
        if (!isAllowedReaderUrl(tag, lower, attr.value)) {
          el.removeAttribute(attr.name);
        }
      }
    }
    sanitizeNodeTree(el);
  }
}

const FALLBACK_FORBIDDEN_TAG_LIST = Array.from(FORBIDDEN_TAG_NAMES).join("|");
const FALLBACK_PAIRED_TAG_RE = new RegExp(
  `<(${FALLBACK_FORBIDDEN_TAG_LIST})\\b[^>]*>[\\s\\S]*?<\\/\\1\\s*>`,
  "gi",
);
const FALLBACK_SINGLE_TAG_RE = new RegExp(
  `<\\/?(${FALLBACK_FORBIDDEN_TAG_LIST})\\b[^>]*\\/?>`,
  "gi",
);

/** Pure-string fallback sanitizer when DOM `document` is unavailable. */
export function sanitizeReaderHtmlFallback(html: string): string {
  if (!html) return "";
  let out = html;
  let prev = "";
  // Iterate to neutralize nested forbidden wrappers (e.g., <scr<script>ipt> or nested templates).
  for (let pass = 0; pass < 5 && out !== prev; pass += 1) {
    prev = out;
    out = out.replace(FALLBACK_PAIRED_TAG_RE, "");
    out = out.replace(FALLBACK_SINGLE_TAG_RE, "");
  }
  // Inspect each remaining opening tag and scrub dangerous or disallowed attributes.
  return out.replace(/<([a-z][a-z0-9:-]*)(\s[^>]*?)?(\/?)>/gi, (full, tagName: string, attrs = "", selfClose = "") => {
    const tag = tagName.toLowerCase();
    if (FORBIDDEN_TAG_NAMES.has(tag)) return "";
    if (!attrs) return full;
    const cleanedAttrs = attrs.replace(
      /\s+([a-z0-9_:-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/gi,
      (attrMatch: string, attrName: string, dq?: string, sq?: string, bare?: string) => {
        const lower = attrName.toLowerCase();
        const val = dq ?? sq ?? bare ?? "";
        if (lower.startsWith("on") || FORBIDDEN_ATTR_NAMES.has(lower)) return "";
        if (lower === "style") {
          return UNSAFE_INLINE_STYLE_RE.test(val) ? "" : attrMatch;
        }
        if (lower === "href" || lower === "src") {
          return isAllowedReaderUrl(tag, lower, val) ? attrMatch : "";
        }
        return attrMatch;
      },
    );
    return `<${tagName}${cleanedAttrs}${selfClose}>`;
  });
}

/**
 * Defense-in-depth HTML sanitizer for embedded Reader rendered markup.
 * - Removes executable, style-injection, SVG/MathML, and template elements.
 * - Strips inline event handlers (`on*`), dangerous attributes (`srcdoc`, `formaction`, `xlink:href`, etc.),
 *   and dangerous inline CSS directives (`url()`, `expression()`, `position:fixed`).
 * - Enforces a strict URL allowlist (`#`/relative paths; `https:`/`http:`/`mailto:` only on `a[href]`).
 */
export function sanitizeReaderHtml(html: string): string {
  if (!html) return "";
  if (typeof document !== "undefined" && typeof document.createElement === "function") {
    const template = document.createElement("template");
    template.innerHTML = html;
    sanitizeNodeTree(template.content);
    return template.innerHTML;
  }
  return sanitizeReaderHtmlFallback(html);
}
