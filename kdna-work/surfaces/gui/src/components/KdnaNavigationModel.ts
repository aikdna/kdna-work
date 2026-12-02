export type KdnaNavigationView = "create" | "domains" | "insights" | "manage";
export type KdnaDomainSource = { id: string; name: string; location: string; kind: "folder" | "file" | "link" };
export type KdnaDomain = { id: string; name: string; focus: string; sources: KdnaDomainSource[]; documentIds: string[]; example?: boolean };
export type KdnaInsightDraft = { title: string; question: string; judgment: string; why: string; conditions: string; source: string; domainId?: string; targetDocumentId?: string; example: boolean };

export function kdnaNavigationView(view: string): KdnaNavigationView | undefined {
  if (view === "studio") return "create";
  if (view === "detail" || view === "files") return "manage";
  return view === "create" || view === "domains" || view === "insights" || view === "manage" ? view : undefined;
}
