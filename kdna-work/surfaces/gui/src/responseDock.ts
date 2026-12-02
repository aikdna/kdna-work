/** Reveal an operation failure within its own response area, without moving
 * conversation history or focus. A portal may additionally bind its target. */
export function revealResponseError(element: HTMLElement | null, expectedTarget?: HTMLElement | null): boolean {
  if (!element?.isConnected) return false;
  const dock = element.closest<HTMLElement>(".conversation-response-dock");
  if (!dock?.isConnected || !dock.contains(element)) return false;
  if (expectedTarget !== undefined && (!expectedTarget?.isConnected ||
      expectedTarget.closest(".conversation-response-dock") !== dock || !expectedTarget.contains(element))) return false;
  if (element.closest('[hidden], [inert], [aria-hidden="true"]') ||
      !element.getClientRects().length || !dock.getClientRects().length || dock.clientHeight <= 0) return false;
  const style = getComputedStyle(element);
  if (style.visibility === "hidden" || style.visibility === "collapse") return false;
  const rect = element.getBoundingClientRect(), frame = dock.getBoundingClientRect();
  if (rect.height <= 0 || rect.width <= 0) return false;
  const top = frame.top + dock.clientTop + 6, bottom = frame.top + dock.clientTop + dock.clientHeight - 6;
  if (bottom <= top) return false;
  const offset = rect.height > bottom - top || rect.top < top ? rect.top - top
    : rect.bottom > bottom ? rect.bottom - bottom : 0;
  if (!Number.isFinite(offset) || offset === 0) return false;
  dock.scrollTop += offset;
  return true;
}
