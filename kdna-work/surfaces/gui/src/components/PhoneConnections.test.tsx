import { afterEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { initI18n } from "../i18n";
import { getAssistantPhoneDevices, WALL_CHANGED } from "../api";
import { PhoneConnections } from "./PhoneConnections";
vi.mock("../api", async original => ({...await original<typeof import("../api")>(),getAssistantPhoneDevices:vi.fn()}));
initI18n();afterEach(()=>{cleanup();vi.clearAllMocks();});
it("names a registered phone without claiming it is online or ready", async()=>{
 vi.mocked(getAssistantPhoneDevices).mockResolvedValue([{device_id:"d1",display_name:"我的手机",platform:"ios",state:"active",consent_state:"ungranted",revision:"r1"}]);
 render(<PhoneConnections/>);await screen.findByText("我的手机");expect(screen.getByText("已登记")).toBeTruthy();expect(screen.queryByText("已连接")).toBeNull();expect(screen.queryByRole("textbox")).toBeNull();
});
it("an old account's late response cannot repopulate the hub", async()=>{
 let resolve!:(v:any)=>void;vi.mocked(getAssistantPhoneDevices).mockReturnValue(new Promise(r=>resolve=r));render(<PhoneConnections/>);
 fireEvent(window,new Event(WALL_CHANGED));await act(async()=>resolve([{device_id:"old",display_name:"旧账号手机",state:"active"}]));
 expect(screen.queryByText("旧账号手机")).toBeNull();expect(screen.getByRole("status")).toBeTruthy();
});
it("failure is not presented as an empty list",async()=>{
 vi.mocked(getAssistantPhoneDevices).mockRejectedValue(new Error("unavailable"));render(<PhoneConnections/>);await screen.findByRole("status");expect(screen.queryByText("尚无已配对手机")).toBeNull();
});
it("can retry after an account change while the old account response remains invalid", async () => {
 let finishOld!: (value: any) => void;
 vi.mocked(getAssistantPhoneDevices).mockReturnValueOnce(new Promise(resolve => { finishOld = resolve; }));
 render(<PhoneConnections />);
 fireEvent(window, new Event(WALL_CHANGED));
 vi.mocked(getAssistantPhoneDevices).mockResolvedValueOnce([{device_id:"new",display_name:"当前账号手机",platform:"ios",state:"active",consent_state:"ungranted",revision:"r2"}]);
 fireEvent.click(screen.getByRole("button", { name: "刷新" }));
 await screen.findByText("当前账号手机");
 await act(async () => { finishOld([{device_id:"old",display_name:"旧账号手机",state:"active"}]); });
 expect(screen.queryByText("旧账号手机")).toBeNull();
 expect(screen.getByText("当前账号手机")).toBeTruthy();
});
