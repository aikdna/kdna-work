// CreateKdnaModal — creation doorway hands off to a CONVERSATION task
// (baseline §3.1): intent + optional source in, session handoff out; the
// manual form is only the secondary link.
import { afterEach, describe, expect, it, vi } from "vitest";
import { useState } from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { CreateKdnaModal } from "./CreateKdnaModal";
import { initI18n } from "../i18n";

initI18n();

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe("CreateKdnaModal", () => {
  it("can cancel by keyboard without starting creation and returns focus to its entry", async () => {
    vi.spyOn(HTMLElement.prototype, "getClientRects").mockReturnValue([{}] as unknown as DOMRectList);
    const start = vi.fn(), manual = vi.fn();
    function Scene() {
      const [open, setOpen] = useState(false);
      return <><button onClick={() => setOpen(true)}>Open creation</button>{open && <CreateKdnaModal onClose={() => setOpen(false)} onStartConversation={start} onManual={manual}/>}</>;
    }
    render(<Scene/>); const trigger = screen.getByText("Open creation"); trigger.focus(); fireEvent.click(trigger);
    const dialog = screen.getByRole("dialog"); expect(dialog.getAttribute("aria-modal")).toBe("true");
    expect(dialog.contains(document.activeElement)).toBe(true);
    fireEvent.change(screen.getByTestId("create-kdna-intent"), { target: { value: "Synthetic unsent intent" } });
    fireEvent.keyDown(document.activeElement!, { key: "Escape" });
    expect(screen.queryByTestId("create-kdna-modal")).toBeNull();
    await waitFor(() => expect(document.activeElement).toBe(trigger));
    expect(start).not.toHaveBeenCalled(); expect(manual).not.toHaveBeenCalled();
  });
  it("starts a conversation task with intent + source", () => {
    const start = vi.fn();
    render(<CreateKdnaModal onClose={() => {}} onStartConversation={start} onManual={() => {}} />);
    fireEvent.change(screen.getByTestId("create-kdna-intent"), {
      target: { value: "代码评审取舍" },
    });
    fireEvent.click(screen.getByTestId("create-kdna-source-obsidian"));
    fireEvent.click(screen.getByTestId("create-kdna-start"));
    expect(start).toHaveBeenCalledWith("代码评审取舍", "obsidian");
  });

  it("defaults to no source and routes manual link separately", () => {
    const start = vi.fn();
    const manual = vi.fn();
    render(<CreateKdnaModal onClose={() => {}} onStartConversation={start} onManual={manual} />);
    fireEvent.click(screen.getByTestId("create-kdna-start"));
    expect(start).toHaveBeenCalledWith("", "none");
    fireEvent.click(screen.getByTestId("create-kdna-manual"));
    expect(manual).toHaveBeenCalled();
  });
});
