export type KdnaNavigationView = "manage" | "create" | "notes" | "insights" | "reader";
export type KdnaDomainSource = { id: string; name: string; location: string; kind: "folder" | "file" | "link" };
export type KdnaDomain = { id: string; name: string; focus: string; sources: KdnaDomainSource[]; documentIds: string[]; example?: boolean };
export type KdnaInsightDraft = { title: string; question: string; judgment: string; why: string; conditions: string; source: string; domainId?: string; targetDocumentId?: string; example: boolean };

export function kdnaNavigationView(view: string): KdnaNavigationView | undefined {
  if (view === "studio" || view === "create-input" || view === "create") return "create";
  if (view === "real-detail" || view === "reader") return "reader";
  if (view === "notes" || view === "insights") return view;
  if (view === "manage" || view === "home" || view === "personal-save" || view === "journey" || view === "journey-preview") return "manage";
  return undefined;
}
