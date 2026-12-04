import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import {
  mountSpecimenView,
  renderSpecimenPage,
  type AssetView,
  type JudgmentView,
  type ReadSession,
  type ReaderLanguage,
  type SpecimenController,
  type WholeView,
} from "../../kdna-reader-core";
import { sanitizeReaderHtml } from "./sanitizeReaderHtml";
import { useReaderViewStyle } from "./ReaderViewStyleSettings";

/**
 * Thin React shell over `kdna-reader-core`'s v0.3.7 WebGL 8-style Atlas engine
 * (with Canvas 2D fallback). Supports unified seamless backdrop, 3-axis scrub
 * (barcode + dual-curve waveform + 4 vertical gene bands), fixed-anchor left
 * telemetry focus card, in-app fullscreen (`Esc` exits fullscreen first),
 * progressive off-main-thread profile hydration, live theme + viewStyle sync,
 * and direct handoff to Judgment reading via `onOpenJudgment`.
 */
export function KdnaSpecimenStage({
  asset,
  whole,
  cachedJudgments,
  session,
  theme,
  viewStyle,
  language,
  onInspectJudgment,
  onFocusedJudgmentChange,
}: {
  asset: AssetView;
  whole: WholeView | null;
  cachedJudgments: Map<string, JudgmentView>;
  session: ReadSession<unknown> | null;
  theme: string;
  viewStyle?: string;
  language: ReaderLanguage;
  onInspectJudgment: (judgmentId: string) => void;
  onFocusedJudgmentChange?: (judgmentId: string | null) => void;
}) {
  const { t } = useTranslation();
  const hostRef = useRef<HTMLDivElement | null>(null);
  const controllerRef = useRef<SpecimenController | null>(null);
  const { activeViewStyle } = useReaderViewStyle();
  const effectiveViewStyle = viewStyle || activeViewStyle;

  // Keep latest callbacks accessible without remounting the WebGL/Canvas loop.
  const callbacksRef = useRef({ onInspectJudgment, onFocusedJudgmentChange, session });
  callbacksRef.current = { onInspectJudgment, onFocusedJudgmentChange, session };

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;

    host.innerHTML = sanitizeReaderHtml(
      renderSpecimenPage(asset, whole, {
        cachedJudgments,
      }),
    );

    const abort = new AbortController();
    let controller: SpecimenController | null = null;
    try {
      controller = mountSpecimenView(
        host,
        {
          asset,
          whole,
          cachedJudgments,
        },
        {
          onInspectJudgment: (judgmentId: string) => {
            callbacksRef.current.onFocusedJudgmentChange?.(judgmentId);
            const currentSession = callbacksRef.current.session;
            if (!currentSession) return;
            void currentSession
              .readJudgment(judgmentId, { signal: abort.signal })
              .then((res) => {
                if (abort.signal.aborted || res.status !== "available") return;
                controller?.updateSnapshot({
                  asset,
                  whole: currentSession.snapshot().whole ?? whole ?? undefined,
                  cachedJudgments: currentSession.cachedJudgments(),
                });
              })
              .catch(() => {});
          },
          onOpenJudgment: (judgmentId: string) => {
            callbacksRef.current.onInspectJudgment(judgmentId);
          },
        },
      );
    } catch {
      controller = null;
    }
    controllerRef.current = controller;

    // Capture-phase Esc handler ensures exiting 3D Atlas fullscreen always takes
    // precedence over outer Work chrome / modal Escape listeners.
    const onCaptureKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (typeof document !== "undefined" && document.documentElement?.dataset?.specimenFs === "true") {
        event.preventDefault();
        event.stopPropagation();
        controllerRef.current?.setFullscreen?.(false, { restoreFocus: true });
      }
    };
    if (typeof window !== "undefined") {
      window.addEventListener("keydown", onCaptureKeyDown, { capture: true, signal: abort.signal });
    }

    // Progressive off-main-thread hydration of undecoded specimen profiles (including lead statements).
    const currentSession = callbacksRef.current.session;
    if (controller && currentSession && typeof currentSession.readSpecimenProfiles === "function") {
      const queue = controller.hydrationQueue();
      if (queue.length > 0) {
        void (async () => {
          const BATCH = 6;
          for (let offset = 0; offset < queue.length; offset += BATCH) {
            if (abort.signal.aborted) return;
            const slice = queue.slice(offset, offset + BATCH);
            const outcome = await currentSession.readSpecimenProfiles(slice, {
              signal: abort.signal,
            });
            if (abort.signal.aborted) return;
            if (outcome.status === "available" && outcome.data.length > 0) {
              const merged = new Map(currentSession.cachedJudgments());
              for (const profile of outcome.data) {
                if (!merged.has(profile.id)) {
                  merged.set(profile.id, profile as unknown as JudgmentView);
                }
              }
              controller.updateSnapshot({
                asset,
                whole: currentSession.snapshot().whole ?? whole ?? undefined,
                cachedJudgments: merged,
              });
            }
          }
        })().catch(() => {});
      }
    }

    return () => {
      abort.abort();
      controller?.dispose();
      controllerRef.current = null;
    };
  }, [asset, language]);

  // Push fresh whole / judgment cache updates into the live WebGL stage without resetting rotation.
  useEffect(() => {
    controllerRef.current?.updateSnapshot({
      asset,
      whole: whole ?? undefined,
      cachedJudgments,
    });
  }, [asset, whole, cachedJudgments]);

  // Sync both light/dark theme and L1-L4/D1-D4 viewStyle changes immediately into the Atlas.
  useEffect(() => {
    controllerRef.current?.updateTheme();
  }, [theme, effectiveViewStyle]);

  return (
    <section
      className="kdna-specimen-shell"
      data-testid="kdna-reader-specimen-stage"
      data-view-style-active={effectiveViewStyle}
      aria-label={t("kdnaReader.specimenHeading")}
    >
      <div ref={hostRef} data-testid="kdna-reader-specimen-host" />
    </section>
  );
}
