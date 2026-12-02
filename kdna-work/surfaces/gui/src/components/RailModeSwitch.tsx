import { useCallback, useRef } from "react";
import { useTranslation } from "react-i18next";

// The rail's MODE SWITCH (owner direction 2026-09-17, spec §3 D20).
//
// Owner's words: "我准备将这个胶囊，放在左侧侧边栏 kdnawork底部… 命名分别改为 KDNA ｜ WORK，
// kdna 模式下页面显示 kdna 相关的资产创建和资产管理，work 代表了应用，默认显示 work"，and then
// the placement correction: "不是侧边栏底部，而是顶部 kdnawork 下面".
//
// It replaces the first screen's 任务 | KDNA capsule (D2 rev → step 8 moved it into the hero);
// the hero no longer renders a mode control at all, because a mode is a property of the SHELL,
// not of one screen — and two controls writing the same state is the duplication spec §1.5
// forbids.
//
// This is NOT a second KDNA surface: `kdna` lands on the panel the rail has always owned
// (formerly the 「KDNA 资产」nav row, retired in the same step — see D12 rev), and `work` returns
// to the session the user was already in (same id, same transcript, same draft). The component
// owns no state; the caller derives the active segment from the surface it is showing.
//
// Semantics: a radio group — one of two modes is always on, Tab reaches the group, the arrow
// keys move within it, and Space/Enter pick. The selected segment is the one in the tab order
// (roving tabindex), which is how a native radio group behaves; axe audits it in both themes.
export type RailMode = "work" | "kdna";

export function RailModeSwitch({
  mode,
  onChange,
}: {
  mode: RailMode;
  onChange: (mode: RailMode) => void;
}) {
  const { t } = useTranslation();
  const refs = useRef<Record<string, HTMLButtonElement | null>>({});
  // Owner's order: KDNA on the left, WORK on the right.
  const order: RailMode[] = ["kdna", "work"];
  const label = (m: RailMode) => (m === "kdna" ? t("shell.modeKdna") : t("shell.modeWork"));

  const move = useCallback(
    (from: RailMode, delta: number) => {
      const i = order.indexOf(from);
      const next = order[(i + delta + order.length) % order.length];
      onChange(next);
      refs.current[next]?.focus();
    },
    // `order` is a fresh array each render but its contents are constant, so keying the
    // callback on the origin mode is enough.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [onChange, mode],
  );

  return (
    <div
      className="rail-mode"
      role="radiogroup"
      aria-label={t("shell.modeSwitchAria")}
      data-testid="rail-mode-switch"
    >
      <div className="rail-mode-track">
        {order.map((m) => {
          const on = m === mode;
          return (
            <button
              key={m}
              ref={(el) => {
                refs.current[m] = el;
              }}
              type="button"
              role="radio"
              aria-checked={on}
              tabIndex={on ? 0 : -1}
              data-testid={`rail-mode-${m}`}
              className={"rail-mode-seg" + (on ? " on" : "")}
              onClick={() => {
                if (!on) onChange(m);
              }}
              onKeyDown={(e) => {
                if (e.key === "ArrowLeft" || e.key === "ArrowUp") {
                  e.preventDefault();
                  move(m, -1);
                } else if (e.key === "ArrowRight" || e.key === "ArrowDown") {
                  e.preventDefault();
                  move(m, 1);
                } else if (e.key === "Home") {
                  e.preventDefault();
                  onChange(order[0]);
                  refs.current[order[0]]?.focus();
                } else if (e.key === "End") {
                  e.preventDefault();
                  const last = order[order.length - 1];
                  onChange(last);
                  refs.current[last]?.focus();
                } else if (e.key === " " || e.key === "Enter") {
                  e.preventDefault();
                  if (!on) onChange(m);
                }
              }}
            >
              {label(m)}
            </button>
          );
        })}
      </div>
    </div>
  );
}
