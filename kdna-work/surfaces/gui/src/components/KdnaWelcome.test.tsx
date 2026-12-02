import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { KdnaWelcome } from "./KdnaWelcome";
import { initI18n } from "../i18n";
initI18n();
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
it("sample failure is retryable, and reading metadata never installs the example", async () => {
  vi.stubGlobal("fetch", vi.fn().mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce({ok:true,json:async () => ({ok:true,available:true})}));
  const install=vi.fn();
  render(<KdnaWelcome onCreate={() => {}} installing={false} onLoadSample={install} />);
  fireEvent.click(await screen.findByTestId("kdna-sample-error-retry"));
  const button=screen.getByRole("button",{name:"载入示例"});
  await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
  expect(install).not.toHaveBeenCalled();
  fireEvent.click(button); expect(install).toHaveBeenCalledTimes(1);
});
