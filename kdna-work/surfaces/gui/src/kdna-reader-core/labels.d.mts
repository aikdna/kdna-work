export const pages: ReadonlyArray<Readonly<{ id: string; label: string }>>;
export const labels: Readonly<Record<string, string>>;
export function methodLabel(value?: { term: string; extension?: unknown } | null): string;
export function label(value?: string | null): string;
export function stateLabel(value?: string | null): string;
