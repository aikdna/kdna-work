import {afterEach,expect,it,vi} from "vitest";
import {cleanup,fireEvent,render,screen} from "@testing-library/react";
import {initI18n} from "../i18n";
import {Transcript} from "./Transcript";
import type {Item} from "../types";

initI18n();
afterEach(cleanup);

it("keeps consecutive declined approvals and intervening narration in original order",()=>{
  const items:Item[]=[
    {kind:"user",text:"Review the proposed steps"},
    {kind:"assistant",text:"",reasoning:"Synthetic private reasoning"},
    {kind:"approval",name:"run_shell",args:{command:"first-declined-step"},reason:"",resolved:"deny"},
    {kind:"approval",name:"run_shell",args:{command:"second-declined-step"},reason:"",resolved:"deny"},
    {kind:"assistant",text:"Changed the approach after those decisions."},
    {kind:"approval",name:"run_shell",args:{command:"third-declined-step"},reason:"",resolved:"deny"},
    {kind:"assistant",text:"Stopped without executing any of them."},
  ];
  const {container}=render(<Transcript items={items} onApprove={vi.fn()}/>);
  expect(screen.queryByText("Changed the approach after those decisions.")).toBeNull();
  expect(container.textContent).not.toContain("first-declined-step");
  fireEvent.click(screen.getByTestId("completed-turn-process").querySelector("summary")!);
  screen.getAllByTestId("turn-process-step").forEach(step=>fireEvent.click(step.querySelector("summary")!));
  screen.getAllByRole("button",{name:/查看操作详情/}).forEach(button=>fireEvent.click(button));
  const asks=screen.getAllByTestId("turn-ask").map(node=>node.textContent);
  expect(asks[0]).toContain("first-declined-step");
  expect(asks[1]).toContain("second-declined-step");
  expect(asks[2]).toContain("third-declined-step");
  const [first, second]=screen.getAllByTestId("turn-process-step");
  expect(first.textContent).toContain("second-declined-step");
  expect(second.querySelector("summary")!.textContent).toBe("Changed the approach after those decisions.");
  expect(second.textContent).toContain("third-declined-step");
  expect(container.textContent).not.toContain("Synthetic private reasoning");
});
