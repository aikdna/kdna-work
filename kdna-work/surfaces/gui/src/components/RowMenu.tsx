/**
 * **行菜单（一条，共用）** —— W25 前置 · 2026-09-27 第 68 回合。
 *
 * 第 26 件立的行规范：**1 个常显动作 ＋ hover 才出现的 `⋮` ＋ 右键打开的是同一个菜单**，
 * 且**删除这类不可逆动作在菜单里二次确认**。这条规范原来在 `Sidebar.tsx`（会话行）与
 * `EmployeePanel.tsx`（员工行／项目员工行）里**各写了一遍**；本件把其中**真正的菜单那两件**
 * ——那颗 `⋮`（`RowKebab`）与那个固定定位的菜单面板（`RowMenuPanel`）——抽成**一处**，
 * 两处都改成用它。
 *
 * **只搬位置、不搬行为**：DOM 层级、class 串、`data-testid`、`role`、`aria-*`、
 * 菜单项内容与键盘可达性**逐字不变**；菜单里放哪些项仍由各自的行决定（`children`）。
 * 行的定位口径也收在这里（`rowMenuFromAnchor` / `rowMenuFromPoint`）：
 * 菜单按 `⋮` 量高度、贴窗口底时向上翻（原来那两条经验值只有一处有名字，现在两处都有）。
 *
 * ⚠️ 这不是消息渲染组件（⑮ 禁的是那个），也不引入任何新文案：`label` 由调用方从
 * **既有词条**取（今天两处取的都是 `shell.sessionActions`）。
 */

import { useLayoutEffect, useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";

import { Icon } from "./Icon";

/** `w-40` 的实测宽度：菜单贴右时不越出窗口右沿。 */
export const ROW_MENU_WIDTH = 160;
/** ~4 项 + 分隔线的高度：只在贴近窗口底时用来**向上翻**，不参与布局。 */
export const ROW_MENU_HEIGHT = 150;

export type RowMenuState = { id: string; top: number; left: number };

/** 从**那颗 `⋮`**的位置算菜单坐标（贴窗口底 ⇒ 向上翻）。 */
export function rowMenuFromAnchor(id: string, anchor: HTMLElement, menuHeight = ROW_MENU_HEIGHT): RowMenuState {
  const box = anchor.getBoundingClientRect();
  return {
    id,
    top: Math.max(8, Math.min(window.innerHeight - menuHeight - 8,
      box.bottom + 4 + menuHeight > window.innerHeight ? box.top - menuHeight : box.bottom + 4)),
    left: Math.max(8, Math.min(window.innerWidth - ROW_MENU_WIDTH - 8, box.right - ROW_MENU_WIDTH)),
  };
}

/** 从**指针**的位置算菜单坐标（右键＝同一个菜单，只是坐标来源不同）。 */
export function rowMenuFromPoint(id: string, clientX: number, clientY: number, menuHeight = ROW_MENU_HEIGHT): RowMenuState {
  return { id, top: Math.max(8, Math.min(clientY, window.innerHeight - menuHeight - 8)), left: Math.max(8, Math.min(clientX, window.innerWidth - ROW_MENU_WIDTH - 8)) };
}

/**
 * 那一颗 `⋮`（hover 才显，菜单开着时保持可见）。`children` 是**同一个菜单的面板**——
 * 放在这个 span 里，是为了沿用原来那条"点菜单不吃到行的点击"的口径（`stopPropagation`）。
 */
export function RowKebab({
  open,
  label,
  testId,
  onToggle,
  onOpenAt,
  children,
}: {
  open: boolean;
  /** **既有词条**（今天两处都是 `shell.sessionActions`；员工行再拼上那个人的名字）。 */
  label: string;
  testId: string;
  /** 已开 ⇒ 关；未开 ⇒ 用 `⋮` 自己的位置开。 */
  onToggle: () => void;
  onOpenAt: (anchor: HTMLElement) => void;
  children?: ReactNode;
}) {
  return (
    <span
      /* 菜单开着时保持可见——指针这时可能正在菜单上、已经不在行上。
       *
       * **第 82 回合（可达性）**：原样只有 `hidden group-hover:flex`——**hover 那一档在键盘与触屏下
       * 不可实现**（`group-hover` 只在鼠标悬停时 `flex`；而 `hidden`＝`display:none`，
       * 键盘 **连 Tab 都到不了**那颗 `⋮`）。改后仍是"**不常显**"，但多了两条**既有交互之外的**入口：
       *   · `group-focus-within:flex` ⇒ **键盘**：Tab 到这一行里的任一控件 ⇒ 这一行"有焦点" ⇒ `⋮` 现身
       *     ⇒ **再 Tab 一次就落到真按钮上**（Enter/Space 打开是浏览器对 `<button>` 的既有行为）；
       *   · `no-hover:flex`（`@media (hover: none)`）⇒ **触屏**：那里没有 hover 这回事 ⇒ 直接显示，
       *     否则菜单在触屏上**永远出不来**（鼠标设备上的 hover 语义一字未改）。
       * 二者都**不新增常显按钮**：鼠标设备上这颗 `⋮` 仍然是"悬停才出现"。
       * ⚠️ 两个变体都要求最近的行容器带 `group`（`ProjectsRail` 的两行在第 82 回合补上了；
       * 缺 `group` 时 `group-hover`/`group-focus-within` 是**死类**——第 82 件的读数就是这么发现的）。 */
      className={(open ? "flex" : "hidden group-hover:flex group-focus-within:flex no-hover:flex")
        + " items-center shrink-0"}
      onClick={(event) => event.stopPropagation()}
    >
      <button
        type="button"
        title={open ? undefined : label}
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        data-testid={testId}
        className={
          "w-5 h-5 grid place-items-center rounded hover:bg-paper " +
          (open ? "text-ink bg-paper" : "text-faint hover:text-ink")
        }
        onClick={(event) => (open ? onToggle() : onOpenAt(event.currentTarget as HTMLElement))}
      >
        {/* 竖的 kebab ＝ 横的图标转一下——不额外加一个图标。 */}
        <Icon name="moreHorizontal" size={14} className="rotate-90" />
      </button>
      {children}
    </span>
  );
}

/** 菜单面板（＋点空白处关掉的那层背板）。`role="menu"` 与既有两条逐字相同。 */
export function RowMenuPanel({
  top,
  left,
  testId,
  onClose,
  children,
}: {
  top: number;
  left: number;
  testId?: string;
  onClose: () => void;
  children: ReactNode;
}) {
  const menuRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const trigger = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    menuRef.current?.querySelector<HTMLElement>('button:not(:disabled)')?.focus();
    return () => { if (trigger?.isConnected) trigger.focus(); };
  }, []);
  const panel = (
    <>
      <div
        className="fixed inset-0 z-40"
        onClick={(event) => { event.stopPropagation(); onClose(); }}
        onContextMenu={(event) => { event.preventDefault(); event.stopPropagation(); onClose(); }}
      />
      <div
        className="fixed z-50 w-40 rounded-xl border border-line bg-panel shadow-xl py-1"
        style={{ top, left, maxWidth: "calc(100vw - 16px)", maxHeight: "calc(100vh - 16px)", overflowY: "auto" }}
        ref={menuRef}
        onClick={(event) => event.stopPropagation()}
        onKeyDownCapture={event => { if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); onClose(); } }}
        role="menu"
        data-testid={testId}
      >
        {children}
      </div>
    </>
  );
  return typeof document !== "undefined" ? createPortal(panel, document.body) : panel;
}
