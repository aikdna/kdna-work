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
  expect(screen.getByTestId("turn-narration").textContent).toContain("Changed the approach");
  expect(container.textContent).not.toContain("first-declined-step");
  container.querySelectorAll("summary.stepgroup-head").forEach(summary=>fireEvent.click(summary));
  screen.getAllByRole("button",{name:/查看操作详情/}).forEach(button=>fireEvent.click(button));
  const asks=screen.getAllByTestId("turn-ask").map(node=>node.textContent);
  expect(asks[0]).toContain("first-declined-step");
  expect(asks[1]).toContain("second-declined-step");
  expect(asks[2]).toContain("third-declined-step");
  const rows=[...container.querySelectorAll('[data-testid="turn-ask"], [data-testid="turn-narration"]')]
    .map(node=>node.textContent);
  expect(rows).toHaveLength(4);
  expect(rows[2]).toContain("Changed the approach after those decisions.");
  expect(container.textContent).not.toContain("Synthetic private reasoning");
});
