import {cleanup,fireEvent,render,screen,waitFor} from "@testing-library/react";
import {afterEach,expect,it,vi} from "vitest";
import {ProjectAuthorityControl} from "./ProjectAuthorityControl";
import {getAssistantProjectAuthorities,grantAssistantProjectAuthority,revokeAssistantProjectAuthority} from "../api";
import {initI18n} from "../i18n";
vi.mock("../api",()=>({getAssistantProjectAuthorities:vi.fn(),grantAssistantProjectAuthority:vi.fn(),revokeAssistantProjectAuthority:vi.fn()}));
initI18n();afterEach(()=>{cleanup();vi.clearAllMocks();});
const trusted={project_id:"p",title:"费用汇总工具",workspace:"/synthetic/expense",execution_policy:"project-local-trusted" as const,running:false,phase:null,can_revoke:true,scope:{writable_roots:["/synthetic/expense"],read_only_roots:[],network:"none",backend:"synthetic"}};

it("a read failure is unknown, never shown as 'asks before every action'",async()=>{
 vi.mocked(getAssistantProjectAuthorities).mockRejectedValueOnce(Error("offline")).mockResolvedValueOnce([trusted]);
 render(<ProjectAuthorityControl projectId="p" managed/>);
 await screen.findByRole("alert");
 expect(screen.queryByText("这个项目目前每条操作都会先问你。")).toBeNull();
 fireEvent.click(screen.getByRole("button",{name:"重试"}));
 await screen.findByText("已授权：这个项目可以在自己的文件夹内连续作业，随时可撤回。");
});

it("shows the project site's own revoke entry and requires confirmation",async()=>{
 vi.mocked(getAssistantProjectAuthorities).mockResolvedValue([trusted]);
 render(<ProjectAuthorityControl projectId="p" managed/>);
 await screen.findByText("已授权：这个项目可以在自己的文件夹内连续作业，随时可撤回。");
 fireEvent.click(screen.getByRole("button",{name:"撤回连续作业授权"}));
 expect(revokeAssistantProjectAuthority).not.toHaveBeenCalled();
 expect(screen.getByText("撤回会停止当前项目的执行。已有成果保留，后续工作需要重新授权。")).toBeTruthy();
});

it("a failed revocation keeps the authorization and never claims success",async()=>{
 vi.mocked(getAssistantProjectAuthorities).mockResolvedValue([trusted]);
 vi.mocked(revokeAssistantProjectAuthority).mockRejectedValueOnce(Error("offline")).mockResolvedValueOnce();
 render(<ProjectAuthorityControl projectId="p" managed/>);
 await screen.findByText("已授权：这个项目可以在自己的文件夹内连续作业，随时可撤回。");
 fireEvent.click(screen.getByRole("button",{name:"撤回连续作业授权"}));
 fireEvent.click(screen.getByRole("button",{name:"停止并撤回"}));
 await screen.findByRole("alert");
 expect(screen.getByText("已授权：这个项目可以在自己的文件夹内连续作业，随时可撤回。")).toBeTruthy();
 fireEvent.click(screen.getByRole("button",{name:"停止并撤回"}));
 await screen.findByText("授权已撤回，活动执行已停止；历史文件与记录保留。");
 expect(screen.getByText("这个项目目前每条操作都会先问你。")).toBeTruthy();
 expect(revokeAssistantProjectAuthority).toHaveBeenLastCalledWith("p");
});

it("a normal wizard project has no continuous authorization to show",()=>{
 render(<ProjectAuthorityControl projectId="p" managed={false}/>);
 expect(screen.queryByTestId("project-authority")).toBeNull();
});

it("an assistant project absent from the list still reads as 'asks before every action'",async()=>{
 vi.mocked(getAssistantProjectAuthorities).mockResolvedValue([]);
 render(<ProjectAuthorityControl projectId="p" managed/>);
 await screen.findByText("这个项目目前每条操作都会先问你。");
});

it("can authorize an ask-per-action project from the same site",async()=>{
 vi.mocked(getAssistantProjectAuthorities).mockResolvedValue([{...trusted,execution_policy:"ask",can_revoke:false}]);
 vi.mocked(grantAssistantProjectAuthority).mockResolvedValue();
 render(<ProjectAuthorityControl projectId="p" managed/>);
 await screen.findByText("这个项目目前每条操作都会先问你。");
 fireEvent.click(screen.getByRole("button",{name:"改为项目内连续作业"}));
 await waitFor(()=>expect(grantAssistantProjectAuthority).toHaveBeenCalledWith("p"));
 await screen.findByRole("button",{name:"撤回连续作业授权"});
});
