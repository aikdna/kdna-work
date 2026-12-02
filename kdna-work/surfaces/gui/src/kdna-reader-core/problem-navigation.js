/* Reader-only navigation: exact text filtering, never semantic classification. */
export const SEARCH_MIN_COUNT = 10;

export function project(issues, selectedIndex, input = "") {
  const searchable = issues.length >= SEARCH_MIN_COUNT;
  const query = searchable ? String(input) : "";
  const needle = query.trim().toLowerCase();
  const matches = issues.flatMap((issue, index) =>
    !needle || issue.question.toLowerCase().includes(needle) ? [{ issue, index }] : []);
  const selectedVisible = matches.some(({ index }) => index === selectedIndex);
  return {
    searchable, query, filtering: Boolean(needle), matches, selectedVisible,
    focusIndex: selectedVisible ? selectedIndex : matches[0]?.index,
    progress: needle ? `${matches.length} 个匹配` : issues.length === 1 ? "1 个问题"
      : `${String(selectedIndex + 1).padStart(2, "0")} / ${String(issues.length).padStart(2, "0")}`,
    progressDescription: needle ? `找到 ${matches.length} 个匹配问题，共 ${issues.length} 个问题`
      : `当前第 ${selectedIndex + 1} 个，共 ${issues.length} 个问题`,
    deferOffscreenRendering: matches.length > 50,
  };
}

const api = Object.freeze({ project, SEARCH_MIN_COUNT });
if (typeof window !== "undefined") {
  window.KDNA_PROBLEM_NAVIGATION = api;
}
export default api;
