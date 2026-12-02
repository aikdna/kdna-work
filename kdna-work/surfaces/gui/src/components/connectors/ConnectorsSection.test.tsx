import {act,cleanup,fireEvent,render,screen,waitFor} from "@testing-library/react";
import {afterEach,expect,it,vi} from "vitest";
import {ConnectorsSection} from "./ConnectorsSection";
import {PageShell} from "../PageShell";
import {initI18n} from "../../i18n";
import {CLOUD_CHANGED} from "../../api";
const api=vi.hoisted(()=>({getConnectors:vi.fn(),getSlackStatus:vi.fn(async()=>null)}));
vi.mock("../../api",async original=>({...await original<typeof import("../../api")>(),...api}));
initI18n();afterEach(()=>{cleanup();vi.clearAllMocks();});
const connector={name:"test",title:"Test service",connected:false,available:true,auth:"none",tools:[],description:"Synthetic service"};
it("first read failure is an error with retry, never an empty catalog",async()=>{
 api.getConnectors.mockRejectedValueOnce(new Error("offline")).mockResolvedValue([connector]);
 const view=render(<PageShell><ConnectorsSection/></PageShell>);
 await screen.findByRole("alert");expect(view.container.querySelector('[data-testid="connector-test"]')).toBeNull();
 fireEvent.click(screen.getByRole("button",{name:"重试"}));await screen.findByTestId("connector-test");
});
it("later failure preserves the opened connector and a way back",async()=>{
 api.getConnectors.mockResolvedValue([connector]);render(<PageShell><ConnectorsSection/></PageShell>);
 fireEvent.click(await screen.findByTestId("connector-test"));await screen.findByTestId("connectors-breadcrumb");
 api.getConnectors.mockRejectedValue(new Error("offline"));await act(async()=>window.dispatchEvent(new Event(CLOUD_CHANGED)));
 await screen.findByRole("alert");expect(screen.getByRole("heading",{level:1,name:"Test service"})).toBeTruthy();
 fireEvent.click(screen.getByTestId("connectors-breadcrumb"));await waitFor(()=>expect(screen.getByTestId("connector-test")).toBeTruthy());
});
