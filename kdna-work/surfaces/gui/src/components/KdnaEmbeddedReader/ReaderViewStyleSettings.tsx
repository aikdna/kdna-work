import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  VIEW_STYLE_CATALOG,
  applyViewStyleToDocument,
  currentDocumentTheme,
  getViewStylePrefs,
  onViewStyleChange,
  resolveViewStyle,
  setLanguage,
  setViewStylePrefs,
  t as readerT,
  type DarkViewStyle,
  type LightViewStyle,
  type ReaderViewStyle,
  type ViewStyleOptionMeta,
} from "../../kdna-reader-core";
import "./kdnaReaderSurface.css";

function normalizeReaderLang(raw: string | undefined): "zh" | "en" {
  return raw && raw.toLowerCase().startsWith("en") ? "en" : "zh";
}

export interface UseReaderViewStyleResult {
  theme: "light" | "dark";
  lightViewStyle: LightViewStyle;
  darkViewStyle: DarkViewStyle;
  activeViewStyle: ReaderViewStyle;
  activeOption: ViewStyleOptionMeta;
  lightOptions: readonly ViewStyleOptionMeta[];
  darkOptions: readonly ViewStyleOptionMeta[];
  setLightViewStyle: (style: LightViewStyle) => void;
  setDarkViewStyle: (style: DarkViewStyle) => void;
  setViewStyle: (style: ReaderViewStyle) => void;
}

/**
 * React hook managing KDNA Reader's 8 Atlas View Styles (`L1-L4` Light +
 * `D1-D4` Dark). Persists `lightViewStyle` and `darkViewStyle` in canonical
 * localStorage (`kdnawork:reader-view-style`) and keeps
 * `document.documentElement.dataset.viewStyle` synchronously updated on both
 * style picks and Light/Dark theme toggles.
 */
export function useReaderViewStyle(): UseReaderViewStyleResult {
  const [theme, setTheme] = useState<"light" | "dark">(currentDocumentTheme);
  const [prefs, setPrefs] = useState(() => getViewStylePrefs());

  const activeViewStyle = useMemo(
    () => resolveViewStyle(theme, prefs),
    [theme, prefs],
  );

  useEffect(() => {
    applyViewStyleToDocument(theme, prefs);
  }, [theme, prefs]);

  useEffect(() => {
    const unsub = onViewStyleChange((next) => {
      setPrefs({
        lightViewStyle: next.lightViewStyle,
        darkViewStyle: next.darkViewStyle,
      });
    });
    if (typeof MutationObserver === "undefined" || typeof document === "undefined") {
      return unsub;
    }
    const observer = new MutationObserver(() => {
      const nextTheme = currentDocumentTheme();
      setTheme((prev) => (prev === nextTheme ? prev : nextTheme));
      applyViewStyleToDocument(nextTheme, getViewStylePrefs());
    });
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme"],
    });
    return () => {
      unsub();
      observer.disconnect();
    };
  }, []);

  const setLightViewStyle = useCallback(
    (style: LightViewStyle) => {
      const updated = setViewStylePrefs({ lightViewStyle: style }, { theme: currentDocumentTheme() });
      setPrefs({
        lightViewStyle: updated.lightViewStyle,
        darkViewStyle: updated.darkViewStyle,
      });
    },
    [],
  );

  const setDarkViewStyle = useCallback(
    (style: DarkViewStyle) => {
      const updated = setViewStylePrefs({ darkViewStyle: style }, { theme: currentDocumentTheme() });
      setPrefs({
        lightViewStyle: updated.lightViewStyle,
        darkViewStyle: updated.darkViewStyle,
      });
    },
    [],
  );

  const setViewStyle = useCallback(
    (style: ReaderViewStyle) => {
      const meta = VIEW_STYLE_CATALOG.find((item) => item.id === style);
      if (!meta) return;
      if (meta.theme === "dark") {
        setDarkViewStyle(style as DarkViewStyle);
      } else {
        setLightViewStyle(style as LightViewStyle);
      }
    },
    [setDarkViewStyle, setLightViewStyle],
  );

  const lightOptions = useMemo(
    () => VIEW_STYLE_CATALOG.filter((item) => item.theme === "light"),
    [],
  );
  const darkOptions = useMemo(
    () => VIEW_STYLE_CATALOG.filter((item) => item.theme === "dark"),
    [],
  );
  const activeOption = useMemo(
    () => VIEW_STYLE_CATALOG.find((item) => item.id === activeViewStyle) ?? VIEW_STYLE_CATALOG[0],
    [activeViewStyle],
  );

  return {
    theme,
    lightViewStyle: prefs.lightViewStyle,
    darkViewStyle: prefs.darkViewStyle,
    activeViewStyle,
    activeOption,
    lightOptions,
    darkOptions,
    setLightViewStyle,
    setDarkViewStyle,
    setViewStyle,
  };
}

export interface ReaderViewStyleSettingsProps {
  className?: string;
  compact?: boolean;
  hideHeading?: boolean;
  onSelectStyle?: (style: ReaderViewStyle) => void;
}

/**
 * 2x2 Light (`L1-L4`) + 2x2 Dark (`D1-D4`) Atlas View Style selector mirroring
 * KDNA Reader v0.3.7's Settings panel. Mountable inside SettingsView or inline
 * inside the Embedded Reader popover.
 */
export function ReaderViewStyleSettings({
  className = "",
  compact = false,
  hideHeading = false,
  onSelectStyle,
}: ReaderViewStyleSettingsProps = {}) {
  const { i18n } = useTranslation();
  setLanguage(normalizeReaderLang(i18n.resolvedLanguage || i18n.language));

  const {
    theme,
    lightViewStyle,
    darkViewStyle,
    lightOptions,
    darkOptions,
    setLightViewStyle,
    setDarkViewStyle,
  } = useReaderViewStyle();

  const handleLightSelect = (id: LightViewStyle) => {
    setLightViewStyle(id);
    onSelectStyle?.(id);
  };

  const handleDarkSelect = (id: DarkViewStyle) => {
    setDarkViewStyle(id);
    onSelectStyle?.(id);
  };

  const renderGroup = (
    groupTheme: "light" | "dark",
    titleText: string,
    selectedId: ReaderViewStyle,
    options: readonly ViewStyleOptionMeta[],
    onChange: (id: ReaderViewStyle) => void,
  ) => {
    const isActiveGroup = theme === groupTheme;
    const radioName = groupTheme === "light" ? "kdnaViewStyleLight" : "kdnaViewStyleDark";
    const headingId = `kdna-view-style-${groupTheme}-title`;
    return (
      <div className="view-style-group" data-view-style-group={groupTheme}>
        <div className="view-style-group-head">
          <span id={headingId}>{titleText}</span>
          {isActiveGroup && (
            <span className="view-style-active-badge" data-view-style-active={groupTheme}>
              {readerT("当前生效")}
            </span>
          )}
        </div>
        <div className="view-style-grid" role="radiogroup" aria-labelledby={headingId}>
          {options.map((option) => {
            const selected = selectedId === option.id;
            return (
              <label
                key={option.id}
                className={`view-style-card${selected ? " is-selected" : ""}`}
                data-view-style-option={option.id}
                data-testid={`reader-view-style-${option.id}`}
              >
                <input
                  type="radio"
                  name={radioName}
                  value={option.id}
                  checked={selected}
                  onChange={() => onChange(option.id)}
                />
                <span className="view-style-head">
                  <span className="view-style-name-wrap">
                    <span className="view-style-code">{option.code}</span>
                    <strong data-view-style-name={option.id}>{readerT(option.nameKey)}</strong>
                  </span>
                  <span className="view-style-swatches" aria-hidden="true">
                    {option.swatches.map((hex, idx) => (
                      <i key={`${option.id}-sw-${idx}`} style={{ background: hex }} />
                    ))}
                  </span>
                </span>
                <span className="view-style-desc" data-view-style-desc={option.id}>
                  {readerT(option.descKey)}
                </span>
              </label>
            );
          })}
        </div>
      </div>
    );
  };

  return (
    <section
      className={`kdna-view-style-settings${compact ? " is-compact" : ""}${className ? ` ${className}` : ""}`}
      data-testid="kdna-reader-view-style-settings"
      aria-label={readerT("视图风格")}
    >
      {!hideHeading && (
        <div className="kdna-view-style-header">
          <h3>{readerT("视图风格")}</h3>
          <p className="kdna-view-style-note">
            {readerT("仅改变「资产 → 视图」的背景与 3D 螺旋，其余界面保持不变。")}
          </p>
        </div>
      )}
      {renderGroup(
        "light",
        readerT("浅色模式风格"),
        lightViewStyle,
        lightOptions,
        (id) => handleLightSelect(id as LightViewStyle),
      )}
      {renderGroup(
        "dark",
        readerT("深色模式风格"),
        darkViewStyle,
        darkOptions,
        (id) => handleDarkSelect(id as DarkViewStyle),
      )}
    </section>
  );
}

/**
 * Compact inline quick-switcher popover button for the Embedded Reader bar,
 * letting users switch between L1-L4 / D1-D4 without leaving the 3D Atlas.
 */
export function ReaderViewStylePopover({ className = "" }: { className?: string } = {}) {
  const { i18n } = useTranslation();
  setLanguage(normalizeReaderLang(i18n.resolvedLanguage || i18n.language));
  const { activeOption } = useReaderViewStyle();
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open || typeof document === "undefined") return;
    const onPointerDown = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  return (
    <div
      ref={rootRef}
      className={`kdna-view-style-popover-wrap${className ? ` ${className}` : ""}`}
      data-testid="kdna-reader-view-style-switcher"
    >
      <button
        type="button"
        className={`kdna-reader-btn kdna-view-style-trigger${open ? " is-active" : ""}`}
        aria-expanded={open}
        aria-haspopup="dialog"
        data-testid="kdna-reader-view-style-trigger"
        title={readerT("视图风格")}
        onClick={() => setOpen((prev) => !prev)}
      >
        <span className="kdna-view-style-trigger-swatches" aria-hidden="true">
          {activeOption.swatches.map((hex, idx) => (
            <i key={`trig-${idx}`} style={{ background: hex }} />
          ))}
        </span>
        <span className="kdna-view-style-trigger-code">{activeOption.code}</span>
        <span className="kdna-view-style-trigger-name">{readerT(activeOption.nameKey)}</span>
      </button>

      {open && (
        <div
          className="kdna-view-style-popover"
          role="dialog"
          aria-label={readerT("视图风格")}
          data-testid="kdna-reader-view-style-popover"
        >
          <ReaderViewStyleSettings compact />
        </div>
      )}
    </div>
  );
}
