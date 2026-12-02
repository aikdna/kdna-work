// Landing view: three-layer narrative + ONE call to action.
// The assertions pin the design decisions, not just "it renders":
//   - all three narrative layers resolve from the zh dictionary when zh is active
//   - the CTA is the ONLY link on the page (hierarchy is the design)
//   - the CTA points at the real download coordinate
//   - the quiet language affordance flips the whole surface zh⇄en
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { Landing, KDNAWORK_DOWNLOAD_URL } from "./Landing";
import { initI18n, setLanguage } from "../i18n";

initI18n();

beforeEach(() => setLanguage("zh"));
afterEach(cleanup);

describe("three-layer narrative (zh default)", () => {
  it("renders layer 1 — the at-first-glance promise", () => {
    render(<Landing />);
    expect(screen.getByTestId("landing-headline").textContent).toBe(
      "把你的标准、品味和红线装进 AI。",
    );
  });

  it("renders layer 2 — the memorable differentiator", () => {
    render(<Landing />);
    expect(screen.getByTestId("landing-memory").textContent).toBe("换模型，不换判断。");
  });

  it("renders layer 3 — the one-paragraph explanation", () => {
    render(<Landing />);
    const hero = screen.getByTestId("landing-hero");
    expect(hero.textContent).toContain("判断资产");
    expect(hero.textContent).toContain("KDNA");
  });

  it("renders the dark-first canvas scope", () => {
    const { container } = render(<Landing />);
    const root = container.querySelector(".landing");
    expect(root).toBeTruthy();
    expect(root!.className).toContain("landing-enter");
  });
});

describe("the single CTA", () => {
  it("is the only link on the page", () => {
    render(<Landing />);
    const links = screen.getAllByRole("link");
    expect(links).toHaveLength(1);
  });

  it("says download and points at the release coordinate", () => {
    render(<Landing />);
    const cta = screen.getByTestId("landing-cta");
    expect(cta.textContent).toContain("下载");
    expect(cta.textContent).toContain("KDNA Work");
    expect(cta.getAttribute("href")).toBe(KDNAWORK_DOWNLOAD_URL);
    expect(cta.getAttribute("target")).toBe("_blank");
  });

  it("carries a reassurance note, not a second action", () => {
    render(<Landing />);
    const hero = screen.getByTestId("landing-hero");
    // exactly one actionable element inside the hero: the CTA itself
    expect(hero.querySelectorAll("a, button")).toHaveLength(1);
  });
});

describe("audience + footer", () => {
  it("names the launch audience (creators/consultants)", () => {
    render(<Landing />);
    expect(screen.getByTestId("landing").textContent).toContain("创作者");
    expect(screen.getByTestId("landing").textContent).toContain("顾问");
  });

  it("names the local storage and the cloud destination in the footer", () => {
    render(<Landing />);
    const footer = screen.getByRole("contentinfo");
    expect(footer.textContent).toContain("会话和 .kdna 资产保存在本机");
    expect(footer.textContent).toContain("所选服务商会处理你提交的任务材料");
  });
});

describe("language affordance", () => {
  it("flips the whole surface to English and back", async () => {
    render(<Landing />);
    fireEvent.click(screen.getByTestId("landing-lang"));
    expect(
      await screen.findByText("Put your standards, taste and red lines into AI."),
    ).toBeTruthy();
    expect(screen.getByRole("contentinfo").textContent).toContain("that provider processes the task material you submit");
    fireEvent.click(screen.getByTestId("landing-lang"));
    expect(await screen.findByText("把你的标准、品味和红线装进 AI。")).toBeTruthy();
  });
});
