import {cleanup,fireEvent,render,screen,waitFor} from "@testing-library/react";
import {afterEach,expect,it,vi} from "vitest";
import {AssistantProjectAuthorities} from "./AssistantProjectAuthorities";
import {getAssistantProjectAuthorities,grantAssistantProjectAuthority,revokeAssistantProjectAuthority} from "../api";
import {initI18n} from "../i18n";
vi.mock("../api",()=>({getAssistantProjectAuthorities:vi.fn(),grantAssistantProjectAuthority:vi.fn(),revokeAssistantProjectAuthority:vi.fn()}));
initI18n();afterEach(()=>{cleanup();vi.clearAllMocks();});
const project={project_id:"p",title:"费用汇总工具",workspace:"/synthetic/expense",execution_policy:"project-local-trusted" as const,running:true,phase:"implementation" as const,can_revoke:true,scope:{writable_roots:["/synthetic/expense"],read_only_roots:[],network:"none",backend:"synthetic"}};
it("read failure is not reported as no active permissions",async()=>{
 vi.mocked(getAssistantProjectAuthorities).mockRejectedValueOnce(Error("offline")).mockResolvedValueOnce([project]);
 render(<AssistantProjectAuthorities/>);await screen.findByRole("alert");expect(screen.queryByText("目前没有持续授权的项目。")).toBeNull();
 fireEvent.click(screen.getByRole("button",{name:"刷新"}));await screen.findByText("费用汇总工具");
});
it("stopping and revoking requires confirmation, failed revocation keeps the project available for retry",async()=>{
 vi.mocked(getAssistantProjectAuthorities).mockResolvedValue([project]);
 vi.mocked(revokeAssistantProjectAuthority).mockRejectedValueOnce(Error("offline")).mockResolvedValueOnce();
 render(<AssistantProjectAuthorities/>);await screen.findByText("费用汇总工具");
 fireEvent.click(screen.getByRole("button",{name:"撤回授权"}));expect(revokeAssistantProjectAuthority).not.toHaveBeenCalled();
 fireEvent.click(screen.getByRole("button",{name:"停止并撤回"}));await screen.findByRole("alert");expect(screen.getByText("费用汇总工具")).toBeTruthy();
 fireEvent.click(screen.getByRole("button",{name:"停止并撤回"}));await waitFor(()=>expect(screen.queryByText("费用汇总工具")).toBeNull());
  expect(screen.getByRole("status").textContent).toContain("授权已撤回");expect(revokeAssistantProjectAuthority).toHaveBeenLastCalledWith("p");
});
it("a project that still asks for every action can be authorized in one place",async()=>{
 vi.mocked(getAssistantProjectAuthorities).mockResolvedValue([{...project,execution_policy:"ask",can_revoke:false}]);
 vi.mocked(grantAssistantProjectAuthority).mockResolvedValue();
 render(<AssistantProjectAuthorities/>);await screen.findByText("费用汇总工具");
 expect(screen.getByText("这个项目目前每条操作都会先问你。")).toBeTruthy();
 expect(screen.queryByRole("button",{name:"撤回授权"})).toBeNull();
 fireEvent.click(screen.getByTestId("authority-grant"));
 await waitFor(()=>expect(grantAssistantProjectAuthority).toHaveBeenCalledWith("p"));
 // The row now offers revocation, so the same surface can undo it.
 await screen.findByRole("button",{name:"撤回授权"});
 expect(screen.getByRole("status").textContent).toContain("已授权");
});
it("a failed grant keeps asking per action and never claims success",async()=>{
 vi.mocked(getAssistantProjectAuthorities).mockResolvedValue([{...project,execution_policy:"ask",can_revoke:false}]);
 vi.mocked(grantAssistantProjectAuthority).mockRejectedValue(Error("offline"));
 render(<AssistantProjectAuthorities/>);await screen.findByText("费用汇总工具");
 fireEvent.click(screen.getByTestId("authority-grant"));
 await screen.findByRole("alert");
 expect(screen.queryByRole("status")).toBeNull();
 expect(screen.getByText("这个项目目前每条操作都会先问你。")).toBeTruthy();
});
