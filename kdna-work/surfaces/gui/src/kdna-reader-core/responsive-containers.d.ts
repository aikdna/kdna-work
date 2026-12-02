export interface ResponsiveContainersController {
  disconnect(): void;
  observe(root: ParentNode): void;
  destroy(): void;
}

export function createResponsiveContainers(options?: {
  ResizeObserver?: typeof ResizeObserver;
}): ResponsiveContainersController;
