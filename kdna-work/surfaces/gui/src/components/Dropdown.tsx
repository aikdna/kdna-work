import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { Icon } from "./Icon";

export interface Option {
  value: string;
  label: string;
  description?: string;
}

export interface DropdownFooterAction {
  label: string;
  onClick: () => void;
  testId?: string;
}

interface Props {
  prefix?: string;
  value: string;
  placeholder?: string;
  options: Option[];
  onChange: (value: string) => void;
  align?: "left" | "right";
  hint?: string;
  footerAction?: DropdownFooterAction;
  // Extra classes appended to the trigger pill (e.g. "chip" for a bordered composer-head chip).
  className?: string;
}

export function Dropdown({ prefix, value, placeholder, options, onChange, align = "left", hint, footerAction, className }: Props) {
  const [open, setOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(0);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const tabDismissal = useRef<ReturnType<typeof setTimeout>>();
  const menuId = useId();
  const hintId = useId();
  const current = options.find((o) => o.value === value);
  const label = (prefix ? `${prefix}: ` : "") + (current?.label || value || placeholder || "");

  const close = (restoreFocus = false) => {
    setOpen(false);
    const anchor = trigger.current;
    if (restoreFocus && anchor?.isConnected && !anchor.matches(":disabled") && !unavailable(anchor)) {
      anchor.focus({ preventScroll: true });
    }
  };
  const show = (index = Math.max(0, options.findIndex(option => option.value === value))) => {
    // WebKit mouse/AX clicks do not reliably focus buttons. Give this menu an owner before
    // focusing a row, so adjacent Composer menus receive a real blur and yield.
    trigger.current?.focus({ preventScroll: true });
    setActiveIndex(index);
    setOpen(true);
  };
  useLayoutEffect(() => {
    if (!open) return;
    menu.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')[activeIndex]?.focus({ preventScroll: true });
  }, [open, activeIndex]);

  useEffect(() => {
    if (!open) return;
    const anchor = trigger.current;
    const outside = (event: Event) => {
      if (event.target instanceof Node && !root.current?.contains(event.target)) close();
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing || !anchor?.isConnected || unavailable(anchor)) return;
      const scope = anchor.closest(".composer-wrap, .assistant-session-settings") || root.current;
      const target = event.target;
      if (target !== document && target !== document.body && target !== document.documentElement && !(target instanceof Node && scope?.contains(target))) return;
      // An unrelated dialog owns even a body-targeted key. Local focused-menu keys are
      // handled below; this bubble listener covers only the native no-focus case.
      if ([...document.querySelectorAll<HTMLElement>('[aria-modal="true"], dialog[open]')].some(dialog => !unavailable(dialog) && !dialog.contains(anchor))) return;
      event.preventDefault();
      event.stopPropagation();
      close(true);
    };
    document.addEventListener("pointerdown", outside, true);
    document.addEventListener("click", outside, true);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", outside, true);
      document.removeEventListener("click", outside, true);
      document.removeEventListener("keydown", escape);
      clearTimeout(tabDismissal.current);
    };
  }, [open]);

  return (
    <div ref={root} className="dd"
      onBlur={event => { if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget as Node)) close(); }}
      onKeyDown={event => {
        if (!open || event.defaultPrevented || event.nativeEvent.isComposing) return;
        if (event.key === "Escape") {
          event.preventDefault(); event.stopPropagation(); close(true);
        } else if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
          event.preventDefault(); event.stopPropagation();
          if (!options.length) return;
          setActiveIndex(index => event.key === "Home" ? 0 : event.key === "End" ? options.length - 1
            : (index + (event.key === "ArrowDown" ? 1 : -1) + options.length) % options.length);
        } else if (event.key === "Tab") {
          // Let native Tab choose its destination before removing the focused row.
          clearTimeout(tabDismissal.current);
          tabDismissal.current = setTimeout(() => close(), 0);
        }
      }}>
      <button
        ref={trigger} type="button" aria-haspopup="menu" aria-expanded={open} aria-controls={open ? menuId : undefined}
        className={"pill" + (className ? " " + className : "")}
        onClick={() => open ? close() : show()}
        onKeyDown={event => {
          if (!open && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
            event.preventDefault(); event.stopPropagation();
            show(event.key === "ArrowUp" ? Math.max(0, options.length - 1) : 0);
          }
        }}
        title={label}
      >
        <span className="pill-label">{label}</span>
        <Icon name="chevronDown" size={13} className="caret" />
      </button>
      {open && (
        <>
          <div className="dd-backdrop" onClick={() => close()} />
          <div ref={menu} className={`dd-menu ${align}${hint ? " has-hint" : ""}`}>
            {hint && <p id={hintId} className="dd-hint">{hint}</p>}
            <div id={menuId} role="menu" aria-label={label} aria-describedby={hint ? hintId : undefined}>
              {options.map((o, index) => (
                <button type="button" role="menuitem"
                  key={o.value}
                  tabIndex={index === activeIndex ? 0 : -1}
                  onFocus={() => setActiveIndex(index)}
                  className={"dd-item" + (o.value === value ? " sel" : "")}
                  onClick={() => {
                    onChange(o.value);
                    close(true);
                  }}
                >
                  <div className="dd-label">
                    {o.label}
                    {o.value === value && <span className="chk">✓</span>}
                  </div>
                  {o.description && <div className="dd-desc">{o.description}</div>}
                </button>
              ))}
            </div>
            {footerAction && (
              <div className="dd-footer">
                <button
                  type="button"
                  className="dd-footer-btn"
                  data-testid={footerAction.testId}
                  onClick={() => {
                    close();
                    footerAction.onClick();
                  }}
                >
                  <span>{footerAction.label}</span>
                  <Icon name="chevronRight" size={13} />
                </button>
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}

function unavailable(element: HTMLElement) {
  for (let node: HTMLElement | null = element; node; node = node.parentElement) {
    if (node.hidden || node.inert || node.getAttribute("aria-hidden") === "true") return true;
    const style = getComputedStyle(node);
    if (style.display === "none" || style.visibility === "hidden") return true;
  }
  return false;
}
