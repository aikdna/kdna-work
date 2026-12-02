import { useState } from "react";
import { useTranslation } from "react-i18next";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { PageBack, PageShell, PageTitle } from "./PageShell";
import { KdnaWorkspace } from "./KdnaWorkspace";
import { initI18n, syncLocaleResources } from "../i18n";
import { zh } from "../locales/zh";
import { en } from "../locales/en";
import { startWindowDrag } from "../tauri";
vi.mock("../tauri", async importOriginal => ({
  ...await importOriginal<typeof import("../tauri")>(),
  // KDNA now uses the real Composer. Keep this a browser fixture while preserving
  // its bridge exports; only native dragging is under observation in this suite.
  isTauri: () => false,
  startWindowDrag: vi.fn(),
}));
initI18n();
afterEach(() => { cleanup(); vi.clearAllMocks(); vi.unstubAllGlobals(); syncLocaleResources(); });
it("nested title remains a drag target, while back remains a clickable control", () => {
  const back = vi.fn();
  const {container}=render(<PageShell><div><PageTitle>员工</PageTitle><PageBack label="返回" onClick={back}/></div></PageShell>);
  const heading=screen.getByRole("heading",{name:"员工"});
  expect(heading.closest(".page-drag-strip")).not.toBeNull();
  // jsdom lacks PointerEvent; a real MouseEvent supplies the same button field.
  fireEvent(heading,new MouseEvent("pointerdown",{bubbles:true,button:0}));
  expect(startWindowDrag).toHaveBeenCalledTimes(1);
  const button=screen.getByRole("button",{name:"返回"});
  fireEvent(button,new MouseEvent("pointerdown",{bubbles:true,button:0}));fireEvent.click(button);
  expect(back).toHaveBeenCalledTimes(1);expect(startWindowDrag).toHaveBeenCalledTimes(1);
  expect(container.querySelectorAll(".page-back")).toHaveLength(1);
});
it("retained inactive KDNA content removes its header portals without losing the draft",async()=>{
 vi.stubGlobal("fetch",vi.fn(async()=>({ok:true,json:async()=>({ok:true,assets:[],workspace:"/synthetic"})})));
 const request={key:1,view:"create" as const};
 const content=(active:boolean)=><PageShell><div hidden={!active}><KdnaWorkspace active={active} assetRequest={request}/></div></PageShell>;
 const {container,rerender}=render(content(true));
 await waitFor(()=>expect(container.querySelector(".page-back-slot button")).not.toBeNull());
 expect(screen.queryByTestId("kdna-intent-composer")).toBeNull();
 fireEvent.click(screen.getByTestId("kdna-start-interview"));
 const draft=within(screen.getByTestId("kdna-intent-composer")).getByRole("textbox");fireEvent.change(draft,{target:{value:"我的判断草稿"}});
 rerender(content(false));
 expect(container.querySelector(".page-back-slot button")).toBeNull();expect(container.querySelector(".page-title-slot h1")).toBeNull();
 rerender(content(true));expect(within(screen.getByTestId("kdna-intent-composer")).getByRole("textbox")).toHaveProperty("value","我的判断草稿");
});
it("dictionary refresh fixes mounted copy without changing language or draft",()=>{
 function Draft(){const {t}=useTranslation();const [value,setValue]=useState("");return <><span>{t("kdnaStudio.backHome")}</span><input aria-label="草稿" value={value} onChange={e=>setValue(e.target.value)}/></>;}
 render(<Draft/>);fireEvent.change(screen.getByLabelText("草稿"),{target:{value:"保留"}});
 act(()=>syncLocaleResources({zh:{...zh,kdnaStudio:{...zh.kdnaStudio,backHome:"返回欢迎页"}},en}));
 expect(screen.getByText("返回欢迎页")).toBeTruthy();expect((screen.getByLabelText("草稿") as HTMLInputElement).value).toBe("保留");
 expect(initI18n().language).toBe("zh");
});
