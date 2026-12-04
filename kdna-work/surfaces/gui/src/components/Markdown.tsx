import {createContext,useContext,useMemo} from "react";
import ReactMarkdown, { defaultUrlTransform, type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { useTranslation } from "react-i18next";
import type { ArtifactReplyReference } from "../types";
import { Icon } from "./Icon";

// §34 (UX-016): the agent ends a deliverable turn with plain markdown —
// [Title](artifact:relative/path) — and the renderer turns it into a chip that opens the
// artifact viewer in place. Plumbing is a window event (the viewer lives in RightRail;
// this component renders deep inside the transcript): RightRail resolves the path against
// the session's artifact list, App un-hides the rail.
export const ArtifactOpenContext=createContext<((path:string)=>void)|undefined>(undefined);
export const OPEN_ARTIFACT_EVENT = "ocw-open-artifact";

function artifactPathFromUri(path: string): string {
  // ReactMarkdown normalizes non-ASCII names to URI escapes. Decode exactly once:
  // a literal %20 filename is %2520 in the link, not a second decoding opportunity.
  // The existing artifact reader remains the authority for roots and path safety.
  // Preserve malformed percent signs as literal filename characters before the
  // single URI decode, so a Chinese name next to %ZZ still opens correctly.
  try { return decodeURIComponent(path.replace(/%(?![0-9a-f]{2})/gi, "%25")); } catch { return path; }
}

function artifactPathFromHref(href?: string): string | undefined {
  return href?.startsWith("artifact:") ? artifactPathFromUri(href.slice("artifact:".length)) : undefined;
}

function markdownUrl(url: string): string {
  return url.startsWith("artifact:") ? url : defaultUrlTransform(url);
}

export function visibleArtifactPaths(text: string): Set<string> {
  const paths = new Set<string>();
  // Use the synchronous renderer's link pass so link syntax inside code never hides a tool delivery.
  ReactMarkdown({ children: text, remarkPlugins: [remarkGfm], urlTransform: (url, key, node) => {
    const path = key === "href" && node.tagName === "a" ? artifactPathFromHref(url) : undefined;
    if (path !== undefined) paths.add(path);
    return markdownUrl(url);
  } });
  return paths;
}

// Exported (2026-09-26) so the transcript can put the SAME chip on a row where the turn wrote a
// file: until then the only producer of `artifact:` chips was the model remembering to write
// `[name](artifact:path)` in its own answer — a turn could deliver three files and show none.
export function ArtifactChip({ path, title, onOpen, artifactReply }: {
  path: string; title: string; onOpen?: (path:string) => void; artifactReply?: ArtifactReplyReference;
}) {
  const {t}=useTranslation();
  const contextualOpen=useContext(ArtifactOpenContext);
  const open=onOpen||contextualOpen;
  const file = path.split("/").pop() || path;
  return (
    <button
      className="art-chip"
      data-testid="artifact-chip"
      title={path}
      onClick={() => open ? open(path) : window.dispatchEvent(new CustomEvent(OPEN_ARTIFACT_EVENT, { detail: { path, ...artifactReply } }))}
    >
      <span className="art-chip-ico">
        <Icon name="file" size={14} />
      </span>
      <span className="art-chip-meta">
        <b>{title || file}</b>
        {title && title !== file && <span>{file}</span>}
      </span>
      <span className="art-chip-open">{t("rail.open")} ›</span>
    </button>
  );
}

// Assistant messages rendered as GitHub-flavored markdown (headings, lists, tables, code,
// links). Links open externally — never navigate the app shell — except artifact: links,
// which open the session's artifact viewer.
export function Markdown({ text, onOpenArtifact, artifactReply, formattingOnly = false }: {
  text: string; onOpenArtifact?: (path:string) => void; artifactReply?: ArtifactReplyReference;
  formattingOnly?: boolean;
}) {
  const components = useMemo<Components>(() => ({
    ...(formattingOnly && { img: ({ alt }) => alt || null }),
    a: ({ node: _node, href, children, ...props }) => {
      if (formattingOnly) return <>{children}</>;
      const path = artifactPathFromHref(href);
      if (path !== undefined) {
        const title = Array.isArray(children) ? children.join("") : String(children ?? "");
        return <ArtifactChip path={path} title={title} onOpen={onOpenArtifact} artifactReply={artifactReply} />;
      }
      return <a href={href} {...props} target="_blank" rel="noreferrer">{children}</a>;
    },
  }), [formattingOnly, onOpenArtifact, artifactReply]);
  return (
    <div className="md">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        // artifact: is ours — keep it through the sanitizer (everything else gets the default
        // http/https/mailto policy).
        urlTransform={markdownUrl}
        components={components}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}
