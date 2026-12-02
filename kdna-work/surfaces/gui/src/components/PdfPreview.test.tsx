import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { PdfPreview } from "./PdfPreview";
import i18n, { initI18n } from "../i18n";
import * as pdfjs from "pdfjs-dist";

vi.mock("pdfjs-dist", () => ({ GlobalWorkerOptions: {}, getDocument: vi.fn() }));
initI18n();
const destroy = vi.fn().mockResolvedValue(undefined);
const cancel = vi.fn();
const getPage = vi.fn();
beforeEach(async () => {
  await i18n.changeLanguage("en");
  destroy.mockResolvedValue(undefined);
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({} as CanvasRenderingContext2D);
  getPage.mockResolvedValue({ getViewport: ({ scale }: { scale: number }) => ({ width: 200 * scale, height: 300 * scale }), render: () => ({ promise: Promise.resolve(), cancel }) });
  vi.mocked(pdfjs.getDocument).mockReturnValue({ promise: Promise.resolve({ numPages: 3, getPage }), destroy } as unknown as ReturnType<typeof pdfjs.getDocument>);
});
afterEach(() => { cleanup(); vi.clearAllMocks(); vi.restoreAllMocks(); });

it("navigates a single rendered page, zooms and fits width", async () => {
  render(<PdfPreview dataUrl="data:application/pdf;base64,AA==" />);
  await screen.findByText("1 / 3");
  fireEvent.click(screen.getByRole("button", { name: "Next page" }));
  await waitFor(() => expect(getPage).toHaveBeenCalledWith(2));
  expect(document.querySelectorAll("canvas")).toHaveLength(1);
  fireEvent.change(screen.getByRole("combobox", { name: "PDF zoom" }), { target: { value: "1.5" } });
  expect((screen.getByRole("combobox") as HTMLSelectElement).value).toBe("1.5");
  fireEvent.click(screen.getByRole("button", { name: "Fit width" }));
  expect((screen.getByRole("combobox") as HTMLSelectElement).value).toBe("fit");
});
it("destroys loading tasks on file change and unmount", async () => {
  const view = render(<PdfPreview dataUrl="data:application/pdf;base64,AA==" />);
  await screen.findByText("1 / 3");
  view.rerender(<PdfPreview dataUrl="data:application/pdf;base64,AQ==" />);
  await waitFor(() => expect(destroy).toHaveBeenCalledTimes(1));
  view.unmount(); expect(destroy).toHaveBeenCalledTimes(2);
});
it("offers retry after a PDF loading error", async () => {
  vi.mocked(pdfjs.getDocument).mockReturnValueOnce({ promise: Promise.reject(new Error("bad PDF")), destroy } as unknown as ReturnType<typeof pdfjs.getDocument>);
  render(<PdfPreview dataUrl="data:application/pdf;base64,AA==" />);
  await screen.findByText(/bad PDF/);
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await screen.findByText("1 / 3");
});
it("does not paint a page which resolves after unmount", async () => {
  let resolve!: (value: unknown) => void;
  getPage.mockReturnValueOnce(new Promise((done) => { resolve = done; }));
  const paint = vi.fn();
  const view = render(<PdfPreview dataUrl="data:application/pdf;base64,AA==" />);
  await waitFor(() => expect(getPage).toHaveBeenCalled()); view.unmount();
  await act(async () => resolve({ render: paint }));
  expect(paint).not.toHaveBeenCalled();
});
