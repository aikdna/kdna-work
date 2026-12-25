import type { AssetView, JudgmentView, SpecimenController, WholeView } from "./types";

export interface SpecimenModel {
  archetype: "helix" | "prism" | "astrolabe";
  n: number;
  nonNullParents: number;
  relations: Array<Record<string, unknown>>;
  rows: Array<Record<string, unknown>>;
  [key: string]: unknown;
}

export function buildSpecimenModel(
  asset: AssetView,
  snap?: unknown,
  whole?: WholeView | null,
  cachedJudgments?: Map<string, JudgmentView> | null,
): SpecimenModel;

export function renderSpecimenPage(
  asset: AssetView,
  whole?: WholeView | null,
  options?: {
    snap?: unknown;
    cachedJudgments?: Map<string, JudgmentView> | null;
    activeChapterId?: number;
    focusedIdx?: number | null;
    deferOverview?: boolean;
  },
): string;

export function rotateVector(
  x: number,
  y: number,
  z: number,
  rotY: number,
  tiltX: number,
): { x: number; y: number; z: number };

export function projectPoint(
  x: number,
  y: number,
  z: number,
  rotY: number,
  tiltX: number,
  cx: number,
  cy: number,
  scale: number,
  fov?: number,
): { x: number; y: number; z: number; depth: number; scale: number };

export function buildTopologyScene(model: SpecimenModel): Record<string, unknown>;

export function renderTopologicalHelix(
  ctx: CanvasRenderingContext2D,
  w: number,
  h: number,
  scene: Record<string, unknown>,
  state?: Record<string, unknown>,
  nowSec?: number,
): Record<string, unknown>;

export const VIEW_STYLE_PROFILES: Readonly<Record<string, Readonly<Record<string, unknown>>>>;

export function buildRibbonModel(model: SpecimenModel): Record<string, unknown>;

export function prewarmSpecimenWebGL(): boolean;

export function mountSpecimenView(
  root: HTMLElement,
  initialData: {
    asset: AssetView;
    snap?: unknown;
    whole?: WholeView | null;
    cachedJudgments?: Map<string, JudgmentView> | null;
    deferOverview?: boolean;
    animateArrival?: boolean;
  },
  callbacks?: {
    onInspectJudgment?: (judgmentId: string) => void;
    onOpenJudgment?: (judgmentId: string) => void;
  },
): SpecimenController | null;
