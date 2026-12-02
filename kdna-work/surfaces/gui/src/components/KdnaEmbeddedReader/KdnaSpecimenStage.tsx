import { useEffect, useMemo, useRef, useState } from "react";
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

/**
 * Thin React shell over `kdna-reader-core`'s pure Canvas 2D 3D double-helix
 * / prism / astrolabe specimen renderer. Supports progressive profile
 * hydration, theme/language sync, locus focus tracking, and direct handoff to
 * either full judgment reading or Work's "Start task with this judgment".
 */
export function KdnaSpecimenStage({
  asset,
  whole,
  cachedJudgments,
  session,
  theme,
  language,
  onInspectJudgment,
  onStartTaskWithJudgment,
}: {
  asset: AssetView;
  whole: WholeView | null;
  cachedJudgments: Map<string, JudgmentView>;
  session: ReadSession<unknown> | null;
  theme: string;
  language: ReaderLanguage;
  onInspectJudgment: (judgmentId: string) => void;
  onStartTaskWithJudgment?: (judgmentId: string, question: string) => void;
}) {
  const { t } = useTranslation();
  const hostRef = useRef<HTMLDivElement | null>(null);
  const controllerRef = useRef<SpecimenController | null>(null);
  const [focusedId, setFocusedId] = useState<string | null>(asset.catalog?.[0]?.id ?? null);

  const focusedEntry = useMemo(
    () => (focusedId ? asset.catalog.find((row) => row.id === focusedId) ?? null : null),
    [asset.catalog, focusedId],
  );

  // Keep latest callbacks accessible without remounting the Canvas loop.
  const callbacksRef = useRef({ onInspectJudgment, session });
  callbacksRef.current = { onInspectJudgment, session };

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
            setFocusedId(judgmentId);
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
        },
      );
    } catch {
      controller = null;
    }
    controllerRef.current = controller;

    // Track focused locus from specimen barcode / canvas clicks so the Work
    // quick-action bar reflects the exact node the user clicked on the helix.
    const syncActiveLocus = () => {
      const activeBar = host.querySelector<HTMLElement>(".specimen-vbar.is-active");
      const idx = activeBar ? Number(activeBar.dataset.specimenIdx) : 0;
      if (idx > 0 && idx <= asset.catalog.length) {
        setFocusedId(asset.catalog[idx - 1].id);
      }
    };
    const onDoubleClick = (event: MouseEvent) => {
      const bar = (event.target as HTMLElement | null)?.closest<HTMLElement>("[data-specimen-idx]");
      const idx = bar ? Number(bar.dataset.specimenIdx) : 0;
      if (idx > 0 && idx <= asset.catalog.length) {
        callbacksRef.current.onInspectJudgment(asset.catalog[idx - 1].id);
      }
    };
    host.addEventListener("click", syncActiveLocus, { signal: abort.signal });
    host.addEventListener("dblclick", onDoubleClick, { signal: abort.signal });

    // Progressive off-main-thread hydration of undecoded specimen profiles.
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

  // Push fresh whole / judgment cache updates into the live canvas without resetting rotation.
  useEffect(() => {
    controllerRef.current?.updateSnapshot({
      asset,
      whole: whole ?? undefined,
      cachedJudgments,
    });
  }, [asset, whole, cachedJudgments]);

  // Sync light/dark theme changes immediately into the Canvas palette.
  useEffect(() => {
    controllerRef.current?.updateTheme();
  }, [theme]);

  return (
    <section className="kdna-specimen-shell" data-testid="kdna-reader-specimen-stage" aria-label={t("kdnaReader.specimenHeading")}>
      <div ref={hostRef} data-testid="kdna-reader-specimen-host" />
      {focusedEntry && (
        <div className="kdna-specimen-focus-bar" data-testid="kdna-specimen-focus-bar">
          <div>
            <span className="kdna-reader-pill is-accent">{t("kdnaReader.specimenSelectedLabel")}</span>{" "}
            <strong>{focusedEntry.question}</strong>
            <p className="reading-note">{t("kdnaReader.specimenHint")}</p>
          </div>
          <div className="kdna-reader-workbar-actions">
            <button
              type="button"
              className="kdna-reader-btn"
              data-testid="kdna-specimen-open-judgment"
              onClick={() => onInspectJudgment(focusedEntry.id)}
            >
              {t("kdnaReader.specimenInspect")}
            </button>
            {onStartTaskWithJudgment && (
              <button
                type="button"
                className="kdna-reader-btn is-primary"
                data-testid="kdna-specimen-start-task"
                onClick={() => onStartTaskWithJudgment(focusedEntry.id, focusedEntry.question)}
              >
                {t("kdnaReader.specimenStartTask")}
              </button>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
