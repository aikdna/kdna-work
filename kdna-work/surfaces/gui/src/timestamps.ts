/** Session rows use SQLite CURRENT_TIMESTAMP (UTC without a zone suffix). */
export function parseSessionTimestamp(value?: string | null): number {
  if (!value) return NaN;
  const timestamp = value.trim();
  // Normalize only the known store format. An explicit ISO offset stays intact.
  return Date.parse(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?$/.test(timestamp)
    ? `${timestamp.replace(" ", "T")}Z` : timestamp);
}
