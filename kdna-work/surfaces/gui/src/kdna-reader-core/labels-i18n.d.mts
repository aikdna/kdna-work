export const ASCII_METHOD_ROLES: Readonly<Record<string, string>>;
export function baseRoleLabel(value?: string | null): string;
export function label(value?: string | null): string;
export function stateLabel(value?: string | null): string;
export function methodLabel(value?: { term: string; extension?: unknown } | null): string;
export function roleLabel(value: unknown): string;
export const pages: ReadonlyArray<Readonly<{ id: string; label: string }>>;
export function pageLabel(page?: { id?: string; label?: string } | null): string;
