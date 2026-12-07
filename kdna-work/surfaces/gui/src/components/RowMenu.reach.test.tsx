// **行菜单的可达性读数**（第 82 回合；V2 复验揪出的候选缺陷）。
//
// 改前：那颗 `⋮` 的容器是 `hidden group-hover:flex` —— **`group-hover` 只在鼠标悬停时 `flex`**，
// 而 `hidden`＝`display:none` ⇒ **键盘连 Tab 都到不了**；**触屏没有 hover** ⇒ 菜单永远出不来。
// 改后：容器多了两档 **`group-focus-within:flex`（键盘：Tab 到这一行 ⇒ `⋮` 现身 ⇒ 再 Tab 落到真按钮）**
// 与 **`no-hover:flex`（`@media (hover: none)`：触屏直接显示）**——**鼠标设备上的 hover 语义一字未改**。
//
// **本文件能机器判的**：① 它是**真 `<button>`**（`aria-haspopup="menu"`）——可 Tab 的前提；
// ② 两档可达性**在渲染出来的 DOM 上真的带着**（class 串里能读到）；③ 聚焦后**点击能开／再点能关**。
// **本文件判不了的（如实标）**：**CSS 级联与"Tab 会不会真的让它 display:flex"、"Enter/Space 的浏览器激活"
// 在 jsdom 里都不实现** ⇒ 那两条的最终结论归 **`instrument: local_chrome`（开窗那条线）**；
// 源码级的耦合（行容器必须带 `group`，否则两档都是死类）由 `ui:check_structure` 的 W15 断言 ＋ 注入负向钉住。

import { afterEach, describe, expect, it } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { RowKebab, RowMenuPanel } from "./RowMenu";

afterEach(cleanup);

function Harness({ open = true }: { open?: boolean }) {
  return (
    <div className="group" data-testid="row">
      <RowKebab
        open={open}
        label="row actions"
        testId="kebab"
        onToggle={() => {}}
        onOpenAt={() => {}}
      >
        {open && (
          <RowMenuPanel top={0} left={0} testId="panel" onClose={() => {}}>
            <button type="button" role="menuitem" data-testid="item">item</button>
          </RowMenuPanel>
        )}
      </RowKebab>
    </div>
  );
}

describe("F-25 行菜单可达性（DOM 级）", () => {
  it("那颗 ⋮ 是**真按钮**且带 menu 语义（可 Tab 的前提）", () => {
    render(<Harness />);
    const kebab = screen.getByTestId("kebab");
    expect(kebab.tagName).toBe("BUTTON");
    expect(kebab.getAttribute("aria-haspopup")).toBe("menu");
    expect(kebab.getAttribute("aria-expanded")).toBe("true");
    // 菜单本身：`role="menu"`，与既有形状逐字一致。
    expect(screen.getByTestId("panel").getAttribute("role")).toBe("menu");
  });

  it("**键盘档与触屏档**在渲染出来的 DOM 上真的带着（不是只写在注释里）", () => {
    // ⚠️ 两档出现在**关着**的那一支 class 里（开着时是 `flex`）——所以这里渲染 closed 形态。
    render(<Harness open={false} />);
    const wrapper = screen.getByTestId("kebab").parentElement as HTMLElement;
    expect(wrapper.className).toContain("group-focus-within:flex");   // 键盘：行内有焦点 ⇒ 现身
    expect(wrapper.className).toContain("no-hover:flex");             // 触屏：没有 hover ⇒ 直接显示
    expect(wrapper.className).toContain("group-hover:flex");          // 鼠标：既有语义未改
    // 行容器带 `group`（否则上面第一、三条是**死类**）——DOM 上也核一次。
    expect((screen.getByTestId("row") as HTMLElement).className).toContain("group");
  });

  it("聚焦之后**点一下能开、再点能关**（＝浏览器里 Enter/Space 对按钮的既有激活行为在 jsdom 里的等价形式）", () => {
    function Live() {
      const [open, setOpen] = useState(false);
      return (
        <div className="group" data-testid="row2">
          <RowKebab open={open} label="row actions" testId="kebab2"
                    onToggle={() => setOpen(false)}
                    onOpenAt={() => setOpen(true)}>
            {open && (
              <RowMenuPanel top={0} left={0} testId="panel2" onClose={() => setOpen(false)}>
                <button type="button" role="menuitem" data-testid="item2">item</button>
              </RowMenuPanel>
            )}
          </RowKebab>
        </div>
      );
    }
    render(<Live />);
    const kebab = screen.getByTestId("kebab2");
    expect(kebab.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByTestId("panel2")).toBeNull();
    fireEvent.focus(kebab);                       // 键盘先落到这颗按钮上（Tab 的终点）
    fireEvent.click(kebab);                       // 浏览器里 Enter/Space 会派发同一个 click
    expect(kebab.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByTestId("panel2")).toBeTruthy();
    fireEvent.click(kebab);                       // 再点一下 ⇒ 关
    expect(screen.queryByTestId("panel2")).toBeNull();
  });
});

it("keeps the shared menu inside the viewport near either edge", async () => {
  const {rowMenuFromPoint, rowMenuFromAnchor, ROW_MENU_WIDTH, ROW_MENU_HEIGHT} = await import("./RowMenu");
  const point = rowMenuFromPoint("file", window.innerWidth - 1, window.innerHeight - 1);
  expect(point.left + ROW_MENU_WIDTH).toBeLessThanOrEqual(window.innerWidth - 8);
  expect(point.top + ROW_MENU_HEIGHT).toBeLessThanOrEqual(window.innerHeight - 8);
  const anchor = document.createElement("button");
  anchor.getBoundingClientRect = () => ({top:1,bottom:2,left:0,right:3,width:3,height:1,x:0,y:1,toJSON:() => ({})});
  const menu = rowMenuFromAnchor("file", anchor);
  expect(menu.left).toBeGreaterThanOrEqual(8); expect(menu.top).toBeGreaterThanOrEqual(8);
});

it("portals RowMenuPanel into document.body so an ancestor row's title tooltip never leaks onto the menu", () => {
  render(
    <div className="group" title="很长的会话标题不应该在菜单打开时盖住选项" data-testid="titled-row">
      <RowKebab open={true} label="row actions" testId="kebab-portal" onToggle={() => {}} onOpenAt={() => {}}>
        <RowMenuPanel top={40} left={40} testId="portal-panel" onClose={() => {}}>
          <button type="button" role="menuitem" data-testid="portal-item">归档</button>
        </RowMenuPanel>
      </RowKebab>
    </div>,
  );
  const panel = screen.getByTestId("portal-panel");
  const row = screen.getByTestId("titled-row");
  // Portal mounts directly under document.body, completely outside the titled row.
  expect(row.contains(panel)).toBe(false);
  expect(panel.parentElement).toBe(document.body);
  expect(panel.closest("[title]")).toBeNull();
  // Backdrop immediately before panel also has no titled ancestor.
  const backdrop = panel.previousElementSibling as HTMLElement | null;
  expect(backdrop).toBeTruthy();
  expect(backdrop?.closest("[title]")).toBeNull();
  // Trigger button suppresses its own title while open.
  expect(screen.getByTestId("kebab-portal").getAttribute("title")).toBeNull();
});
