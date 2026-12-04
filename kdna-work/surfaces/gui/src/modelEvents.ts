// Lightweight cross-surface event channel for active model / default-model updates.
// Kept outside `api.ts` so components and unit tests mocking `api.ts` never collide
// on an event-bus export.
export const MODELS_CHANGED = "coworker:models-changed";

export function announceModelsChanged(): void {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent(MODELS_CHANGED));
  }
}
