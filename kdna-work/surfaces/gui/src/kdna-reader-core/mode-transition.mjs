// Pure FLIP / Web Animations API dual-mode transition helper extracted from
// KDNA Reader 0.4.0 (Apache-2.0). Supports scoped container transitions inside
// embedded hosts (e.g. KDNA Work) and respects prefers-reduced-motion.

export const MODE_TRANSITION_EASING = 'cubic-bezier(0.22, 1, 0.36, 1)';

export function prefersReducedMotion() {
  return (
    typeof matchMedia === 'function' &&
    matchMedia('(prefers-reduced-motion: reduce)').matches
  );
}

export function captureModeAnchorRect(root, direction) {
  if (!root?.querySelector) return null;
  const sel = direction === 'to-subpage' || direction === 'to-view'
    ? '.reader-sidebar'
    : '.reader-mode-switch';
  const el = root.querySelector(sel);
  return el && typeof el.getBoundingClientRect === 'function'
    ? el.getBoundingClientRect()
    : null;
}

export function animateModeTransitionFallback(root, direction, prevAnchorRect) {
  if (!root?.querySelector || prefersReducedMotion()) return;
  const ease = MODE_TRANSITION_EASING;
  const moveSel = direction === 'to-subpage' || direction === 'to-view'
    ? '.reader-sidebar'
    : '.reader-mode-switch';
  const nextAnchor = root.querySelector(moveSel);
  if (prevAnchorRect && nextAnchor && typeof nextAnchor.animate === 'function') {
    const nextRect = nextAnchor.getBoundingClientRect?.();
    if (nextRect) {
      const dx = prevAnchorRect.left - nextRect.left;
      const dy = prevAnchorRect.top - nextRect.top;
      if (Math.abs(dx) > 1 || Math.abs(dy) > 1) {
        nextAnchor.animate(
          [{ transform: `translate(${dx}px, ${dy}px)` }, { transform: 'translate(0, 0)' }],
          { duration: 380, easing: ease },
        );
      }
    }
  }
  const enter = (sel, fromY, fromX, delay, duration) => {
    const el = root.querySelector(sel);
    if (!el || typeof el.animate !== 'function') return;
    el.animate(
      [
        { opacity: 0, transform: `translate(${fromX}px, ${fromY}px)` },
        { opacity: 1, transform: 'translate(0, 0)' },
      ],
      { duration, delay, easing: ease, fill: 'backwards' },
    );
  };
  if (direction === 'to-issues') {
    enter('.reader-sidebar .problem-column', 22, 0, 50, 360);
    enter('.reader-content', 16, 0, 40, 380);
  } else if (direction === 'to-subpage') {
    enter('.reader-content', 14, 0, 40, 340);
  } else if (direction === 'to-view') {
    enter('.asset-intro', -22, 0, 0, 340);
    enter('.reader-content', 14, 0, 40, 360);
  } else {
    enter('.asset-intro:not([hidden])', -22, 0, 0, 360);
    enter('.reader-asset-nav', 0, 14, 70, 300);
    enter('.reader-content', 16, 0, 40, 380);
  }
}

export async function runModeTransition({
  root,
  direction,
  prevAnchorRect = null,
  commit,
  useViewTransition = false,
}) {
  if (typeof commit !== 'function') return;
  if (!root || prefersReducedMotion()) {
    await commit();
    return;
  }
  const anchorRect = prevAnchorRect ?? captureModeAnchorRect(root, direction);
  const canViewTransition =
    useViewTransition &&
    typeof document !== 'undefined' &&
    typeof document.startViewTransition === 'function';
  if (canViewTransition) {
    if (root.dataset) root.dataset.readerModeTransition = direction;
    let vt = null;
    try {
      vt = document.startViewTransition(async () => {
        await commit();
      });
      vt?.ready?.catch?.(() => {});
      vt?.updateCallbackDone?.catch?.(() => {});
    } catch {
      if (root.dataset) delete root.dataset.readerModeTransition;
      await commit();
      animateModeTransitionFallback(root, direction, anchorRect);
      return;
    }
    try {
      await vt.finished;
    } catch {
      // Ignore cancelled transitions.
    }
    if (root.dataset) delete root.dataset.readerModeTransition;
    return;
  }
  await commit();
  animateModeTransitionFallback(root, direction, anchorRect);
}
