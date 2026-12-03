import { createContext, useContext, useState, type ReactNode, type ComponentProps } from "react";
import { createPortal } from "react-dom";
import { startWindowDrag } from "../tauri";
import { Icon } from "./Icon";

// Nested routes own their navigation, while the window owns its position.
// Portals keep each route's callback local without creating a second toolbar.
const PageChrome = createContext<{ title: HTMLElement | null; back: HTMLElement | null; actions: HTMLElement | null } | null>(null);
export function PageTitle({ children }: { children: ReactNode }) {
  const chrome = useContext(PageChrome);
  const heading = <h1 className="page-title" onPointerDown={e => { if (e.button === 0) { e.stopPropagation(); startWindowDrag(); } }}>{children}</h1>;
  return chrome?.title ? createPortal(heading, chrome.title) : heading;
}
export function PageBack({ label, onClick, testId }: { label: string; onClick: () => void; testId?: string }) {
  const chrome = useContext(PageChrome);
  const button = <button type="button" className="page-back" onClick={onClick} data-testid={testId} aria-label={label} title={label}>
    <Icon name="arrowLeft" size={16}/>
  </button>;
  return chrome?.back ? createPortal(button, chrome.back) : button;
}
export function PageActions({children}: {children: ReactNode}) {
  const chrome = useContext(PageChrome);
  return chrome?.actions ? createPortal(children, chrome.actions) : <div className="page-actions">{children}</div>;
}
export function PageAction({label, className = "", children, ...props}: ComponentProps<"button"> & {label:string}) {
  return <button type="button" {...props} className={`page-action ${className}`} aria-label={label} title={label}>{children}</button>;
}
export function PageRefresh({label, onClick, disabled, testId}: {label:string; onClick:()=>void; disabled?:boolean; testId?:string}) {
  return <PageActions><button type="button" className="page-action" aria-label={label} title={label} onClick={onClick} disabled={disabled} data-testid={testId}><Icon name="refresh" size={16}/></button></PageActions>;
}
const PAGE_WIDTH_MAX: Record<string, string> = {
  "max-w-xl": "36rem",
  "max-w-2xl": "42rem",
  "max-w-3xl": "48rem",
  "max-w-4xl": "56rem",
  "max-w-5xl": "64rem",
  "max-w-6xl": "72rem",
};

export function PageShell({ lead, trail, subnav, width = "max-w-4xl", testId, children, preserveBodyTop = false, canvas = false, centered = false, fill = false, hidden = false, className = "", style }: {
  lead?: ReactNode; trail?: ReactNode; subnav?: ReactNode; width?: string;
  testId?: string; children: ReactNode; preserveBodyTop?: boolean;
  canvas?: boolean; centered?: boolean; fill?: boolean; hidden?: boolean;
  /** 这一页自己的类/样式（例如"右侧显示区开着时，顶栏也要让开那条宽"）。 */
  className?: string; style?: React.CSSProperties;
}) {
  const [title, setTitle] = useState<HTMLDivElement | null>(null);
  const [back, setBack] = useState<HTMLDivElement | null>(null);
  const [actions, setActions] = useState<HTMLDivElement | null>(null);
  const colMax = PAGE_WIDTH_MAX[width];
  const shellStyle = colMax
    ? ({ "--page-col-max": colMax, ...style } as React.CSSProperties)
    : style;
  return <div hidden={hidden} style={shellStyle} className={`page-shell relative flex-1 min-w-0 flex bg-paper${subnav ? " has-subnav" : ""}${canvas ? " page-canvas" : ""}${centered ? " page-shell-centered" : ""}${fill ? " page-shell-fill" : ""}${className ? ` ${className}` : ""}`}>
    <div className="page-drag-strip" onPointerDown={e => { if (e.button === 0) startWindowDrag(); }}>
      <div className="page-back-slot" ref={setBack} onPointerDown={e => e.stopPropagation()}/>
      {lead && <div className="page-lead" onPointerDown={e => e.stopPropagation()}>{lead}</div>}
      <div className="page-title-slot" ref={setTitle}/>
      <div className="page-actions" ref={setActions} onPointerDown={e => e.stopPropagation()}/>
      {trail && <div className="page-trail" onPointerDown={e => e.stopPropagation()}>{trail}</div>}
    </div>
    <PageChrome.Provider value={{title, back, actions}}>
      {subnav}
      <div className="page-scroll flex-1 min-w-0 overflow-y-auto hairline-scroll">
        <div className={`${width} page-content${preserveBodyTop ? " page-content-preserved" : ""}`} data-testid={testId}>{children}</div>
      </div>
    </PageChrome.Provider>
  </div>;
}
