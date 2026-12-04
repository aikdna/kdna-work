import i18n from "../i18n";

const PROVIDER_SECRET_RE =
  /(?:sk-[A-Za-z0-9_-]{8,}|sk-ant-[A-Za-z0-9_-]{8,}|sk-or-[A-Za-z0-9_-]{8,}|Bearer\s+[A-Za-z0-9._-]{8,}|x-api-key\s*[:=]\s*\S+|api[_-]?key\s*[:=]\s*[^\s,;}"']+|authorization\s*[:=]\s*\S+|AIza[0-9A-Za-z_-]{12,})/i;

/** Map raw provider/server errors into clean, user-safe messages without leaking API keys,
 *  auth headers, or raw JSON/HTML upstream provider error bodies. */
export function sanitizeProviderError(raw: string): string {
  const trimmed = (raw || "").trim();
  if (!trimmed) return "";
  const looksRawBody =
    trimmed.startsWith("{") ||
    trimmed.startsWith("[") ||
    /<html|<!doctype/i.test(trimmed) ||
    trimmed.length > 220;
  const hasSecret = PROVIDER_SECRET_RE.test(trimmed);
  if (hasSecret || looksRawBody) {
    const low = trimmed.toLowerCase();
    if (/401|403|unauthor|forbidden|invalid.*key|incorrect.*key|authentication|api.?key/.test(low)) {
      return i18n.t("api.providerAuthFailed");
    }
    if (/429|rate.?limit|quota|too many requests|insufficient.?balance/.test(low)) {
      return i18n.t("api.providerRateLimited");
    }
    if (/timeout|timed out|econnrefused|enotfound|dns|network|unreachable|502|503|504/.test(low)) {
      return i18n.t("api.providerEndpointError");
    }
    return i18n.t("api.providerFailed");
  }
  return trimmed;
}
