import { useLayoutEffect, useRef, useState, type RefObject } from "react";

const OPEN_PANEL = "work-context-panel-open";
let releaseActive: (() => void) | undefined;

function canRestoreFocus(element: HTMLElement | null): element is HTMLElement {
  if (!element?.isConnected || element === document.body || element === document.documentElement
      || element.matches(":disabled") || !element.getClientRects().length) return false;
  for (let parent: HTMLElement | null = element; parent; parent = parent.parentElement) {
    if (parent.hidden || parent.inert || parent.getAttribute("aria-hidden") === "true") return false;
    const style = getComputedStyle(parent);
    if (style.display === "none" || style.visibility === "hidden" || style.visibility === "collapse") return false;
  }
  return true;
}

export function usePanelNarrow(ref: RefObject<HTMLElement | null>, selector: string, width: number, enabled = true) {
  const [narrow, setNarrow] = useState(false);
  useLayoutEffect(() => {
    if (!enabled) { setNarrow(false); return; }
    const host = ref.current?.closest<HTMLElement>(selector);
    if (!host || typeof ResizeObserver === "undefined") return;
    const measure = () => { const measured = host.getBoundingClientRect().width; setNarrow(measured > 0 && measured <= width); };
    measure(); const observer = new ResizeObserver(measure); observer.observe(host);
    return () => observer.disconnect();
  }, [ref, selector, width, enabled]);
  return narrow;
}

/** One narrow panel at a time; retain the existing panel body and keyboard return target. */
export function usePanelDialog(ref: RefObject<HTMLElement | null>, active: boolean, id: string, close: () => void) {
  const closeRef = useRef(close); closeRef.current = close;
  const activeRef = useRef(active); activeRef.current = active;
  useLayoutEffect(() => {
    const otherOpened = (event: Event) => {
      if (activeRef.current && (event as CustomEvent).detail !== id) closeRef.current();
    };
    window.addEventListener(OPEN_PANEL, otherOpened);
    return () => window.removeEventListener(OPEN_PANEL, otherOpened);
  }, [id]);
  useLayoutEffect(() => {
    const panel = ref.current;
    if (!active || !panel) return;
    // Entrances explicitly focus their persistent button before opening (WebKit/AX clicks
    // need not do so). Capture before releasing another panel can move focus elsewhere.
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    releaseActive?.();
    window.dispatchEvent(new CustomEvent(OPEN_PANEL, { detail: id }));
    const restored: {element: HTMLElement; inert: boolean}[] = [];
    let branch: HTMLElement = panel;
    while (branch.parentElement) {
      for (const sibling of branch.parentElement.children) {
        if (sibling === branch || !(sibling instanceof HTMLElement) || sibling.dataset.panelBackdrop === id) continue;
        restored.push({ element: sibling, inert: sibling.inert }); sibling.inert = true;
      }
      branch = branch.parentElement;
      if (branch === document.body) break;
    }
    const focusable = () => [...panel.querySelectorAll<HTMLElement>('button, a[href], input, textarea, select, [tabindex]')]
      .filter(element => element.tabIndex >= 0 && !element.hasAttribute("disabled") && element.getClientRects().length > 0);
    (focusable()[0] || panel).focus();
    const key = (event: KeyboardEvent) => {
      if (event.defaultPrevented) return;
      if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); closeRef.current(); }
      if (event.key === "Tab") {
        const candidates = focusable(); const index = candidates.indexOf(document.activeElement as HTMLElement);
        if (!candidates.length) { event.preventDefault(); panel.focus(); }
        else if (event.shiftKey && index <= 0) { event.preventDefault(); candidates[candidates.length - 1].focus(); }
        else if (!event.shiftKey && (index < 0 || index === candidates.length - 1)) { event.preventDefault(); candidates[0].focus(); }
      }
    };
    const keepFocus = (event: FocusEvent) => {
      if (event.target instanceof Node && !panel.contains(event.target)) (focusable()[0] || panel).focus();
    };
    panel.addEventListener("keydown", key);
    document.addEventListener("focusin", keepFocus);
    let released = false;
    const release = () => {
      if (released) return;
      released = true;
      panel.removeEventListener("keydown", key);
      document.removeEventListener("focusin", keepFocus);
      restored.forEach(({element,inert}) => { element.inert = inert; });
      const restoreFocus = () => {
        if (releaseActive || !canRestoreFocus(previous)) return;
        const current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
        // A navigation or another dialog may already have focused its destination during
        // teardown. In particular, the queued retry must not steal that new focus.
        if (current !== previous && current && !panel.contains(current) && canRestoreFocus(current)) return;
        previous.focus({ preventScroll: true });
      };
      if (releaseActive === release) releaseActive = undefined;
      restoreFocus();
      // React can restore its pre-commit focus after layout cleanup when a panel remains
      // mounted but becomes hidden/wide. Restore again after that commit, unless another
      // modal has taken ownership in the meantime.
      queueMicrotask(restoreFocus);
    };
    releaseActive = release;
    return release;
  }, [active, id, ref]);
}
