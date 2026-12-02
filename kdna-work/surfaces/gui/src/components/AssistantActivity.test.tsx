import {cleanup,fireEvent,render,screen} from "@testing-library/react";
import {afterEach,expect,it,vi} from "vitest";
import {AssistantActivity,assistantActivity} from "./AssistantActivity";
import {initI18n} from "../i18n";
import type {Item} from "../types";
initI18n();afterEach(cleanup);
const items:Item[]=[{kind:"user",text:"开发费用工具"},{kind:"tool",id:"a",name:"write_file",args:{path:"parser.py"},status:"ok"},{kind:"tool",id:"b",name:"run_shell",args:{description:"检查中文账单汇总",command:"python tests.py"},status:"…",phase:"started"}];
it("shows the actual current action and completed action without opening tool history",()=>{
 render(<AssistantActivity items={items} todo={[]} running compacting={false} streaming={false} subagents={0} onRespond={()=>{}}/>);
 expect(screen.getByRole("status").textContent).toContain("检查中文账单汇总");
 expect(screen.getByTestId("assistant-activity-recent").textContent).toContain("parser.py");
 expect(screen.queryByText(/等待 agent/)).toBeNull();
});
it("a pending question is the current state and offers its actual response panel",()=>{
 const respond=vi.fn();render(<AssistantActivity items={items} todo={[]} running pending="question" compacting={false} streaming={false} subagents={0} onRespond={respond}/>);
 expect(screen.getByRole("status").textContent).toContain("需要你补充信息");
 expect(screen.getByRole("status").textContent).not.toContain("检查中文账单");fireEvent.click(screen.getByRole("button",{name:"查看待回应"}));expect(respond).toHaveBeenCalledOnce();
});
it("does not carry an earlier turn or an unconfirmed result into completed progress",()=>{
 expect(assistantActivity([...items,{kind:"user",text:"再改一次"}]).recent).toBeUndefined();
 expect(assistantActivity([{kind:"tool",id:"a",name:"write_file",args:{},status:"unconfirmed"}]).recent).toBeUndefined();
});
it("does not present proposed or phase-unknown calls as executing",()=>{
 for(const phase of ["proposed",undefined] as const){
  const proposed:Item[]=[{kind:"user",text:"Write a note"},{kind:"tool",id:"a",name:"write_file",args:{path:"note.txt"},status:"…",phase}];
  expect(assistantActivity(proposed).current).toBeUndefined();
 }
});
it("uses only the actual started call when another same-name call is proposed",()=>{
 const calls:Item[]=[{kind:"user",text:"Read two notes"},
  {kind:"tool",id:"a",name:"read_file",args:{path:"first.txt"},status:"…",phase:"started"},
  {kind:"tool",id:"b",name:"read_file",args:{path:"second.txt"},status:"…",phase:"proposed"}];
 expect(assistantActivity(calls).current).toMatchObject({id:"a",phase:"started"});
 expect(assistantActivity(calls).recent).toBeUndefined();
});
it("does not carry tool activity across a connector-delivered turn",()=>{
 const next:Item[]=[...items,{kind:"connector",source:{connector:"slack",text:"New request"} as any}];
 expect(assistantActivity(next).current).toBeUndefined();
 expect(assistantActivity(next).proposed).toBeUndefined();
 expect(assistantActivity(next).recent).toBeUndefined();
});
