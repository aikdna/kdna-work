export type ModeTransitionDirection = "to-issues" | "to-asset" | "to-subpage" | "to-view";

export const MODE_TRANSITION_EASING: string;

export function prefersReducedMotion(): boolean;

export function captureModeAnchorRect(
  root: ParentNode | null | undefined,
  direction: ModeTransitionDirection,
): DOMRect | null;

export function animateModeTransitionFallback(
  root: ParentNode | null | undefined,
  direction: ModeTransitionDirection,
  prevAnchorRect: DOMRect | null,
): void;

export function runModeTransition(options: {
  root: HTMLElement | null | undefined;
  direction: ModeTransitionDirection;
  prevAnchorRect?: DOMRect | null;
  commit: () => void | Promise<void>;
  useViewTransition?: boolean;
}): Promise<void>;
