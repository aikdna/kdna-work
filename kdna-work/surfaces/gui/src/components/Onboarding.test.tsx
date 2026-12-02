import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { initI18n } from "../i18n";
import * as api from "../api";
import { Onboarding } from "./Onboarding";

initI18n();

const CONNECTORS = ["outlook", "slack", "github", "notion", "hubspot", "attio", "gmail", "google_calendar"]
  .map((name) => ({ name, title: name, connected: false }));

const MANY_PROVIDERS = [
  "anthropic",
  "openai",
  "gemini",
  "deepseek",
  "qwen",
  "kimi",
  "bedrock",
  "vertex",
  "openrouter",
  "fireworks",
  "together",
  "mistral",
  "xai",
].map((name, i) => ({
  name,
  title: name,
  configured: i === 0,
  needs_key: true,
  fields: [],
  values: {},
  suggested_models: [],
  recommended_model: null,
}));

vi.mock("../providers/ProviderSetup", () => ({
  ProviderCards: ({ ps }: { ps: { ordered?: Array<{ name: string }> } }) => (
    <div data-testid="provider-cards">
      {(ps.ordered || []).map((p) => (
        <span key={p.name} data-testid={`card-${p.name}`}>
          {p.name}
        </span>
      ))}
    </div>
  ),
  ProviderForm: () => <div data-testid="provider-form" />,
  useProviderSetup: () => ({
    providers: MANY_PROVIDERS,
    ordered: MANY_PROVIDERS,
    keylessOk: new Set<string>(),
    sel: null,
    dirty: false,
    credentialed: false,
    secretFilled: false,
    secretChanged: false,
    verify: { state: "idle" },
    cancelBackTimer: vi.fn(),
    saveDirtyFields: vi.fn(async () => true),
    runTestAndSave: vi.fn(async () => true),
  }),
}));

vi.mock("../api", () => ({
  getConnectors: vi.fn(async () => CONNECTORS),
  setOnboarded: vi.fn(async () => ({ ok: true })),
  localSetupStatus: vi.fn(async () => ({
    ok: true,
    binary: true,
    server_alive: true,
    base_url: "http://127.0.0.1:11434",
    models: [
      { name: "qwen2.5:7b", recommended: true },
      { name: "gemma3:4b", recommended: false },
    ],
    install: { url: "https://ollama.com", note: "", check_cmd: "ollama --version" },
  })),
}));

const OLD_ENGLISH = [
  /Connect a tool above/,
  /Replay this setup anytime/,
  /Open a session and just ask/,
  /Check your browser/,
  /Stay on top of email/,
  /Sign in for one-click connections/,
  /A weekly digest, a morning brief/,
];
const noEnglish = () => {
  for (const gone of OLD_ENGLISH) expect(screen.queryByText(gone)).toBeNull();
};

beforeEach(() => {
  vi.clearAllMocks();
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("collapses long-tail model providers, supports one-click Ollama probe, and lands on first-5-minute demo cards", async () => {
  const onDone = vi.fn();
  const onStartJudgment = vi.fn();
  render(<Onboarding onDone={onDone} onStartJudgment={onStartJudgment} />);

  // step 0 — model: curated featured providers shown, long tail collapsed behind toggle
  await screen.findByTestId("ob-step-model");
  expect(screen.getByText("下一步")).toBeTruthy();
  expect(screen.getByText("模型随时可在「设置 ▸ 模型」里启用或隐藏。")).toBeTruthy();
  expect(screen.getByTestId("card-anthropic")).toBeTruthy();
  expect(screen.getByTestId("card-deepseek")).toBeTruthy();
  expect(screen.queryByTestId("card-fireworks")).toBeNull();

  // Expand "More providers" drawer reveals long-tail providers
  fireEvent.click(screen.getByTestId("ob-more-providers-toggle"));
  expect(screen.getByTestId("ob-more-providers")).toBeTruthy();
  expect(screen.getByTestId("card-fireworks")).toBeTruthy();

  // One-click local Ollama probe
  fireEvent.click(screen.getByTestId("ob-ollama-probe"));
  expect((await screen.findByTestId("ob-ollama-probe-result")).textContent).toContain("2 个本地模型");

  // Advance to step 1: straight to zero-jargon first-5-minute demo cards, NO blocking SaaS wall
  fireEvent.click(screen.getByTestId("ob-continue"));
  const done = within(await screen.findByTestId("ob-step-done"));
  expect(done.getByText("直接干活")).toBeTruthy();
  expect(done.getByText("挂载判断资产干活")).toBeTruthy();
  expect(done.getByText("开一个会话，直接说 —— 分析文件、起草、调研、开发。")).toBeTruthy();
  expect(done.getByText("随时可以重跑这个设置：设置 ▸ 外观 ▸ 重新运行设置。")).toBeTruthy();
  // SaaS connectors are collapsed & non-blocking by default
  expect(screen.queryByTestId("ob-step-tools")).toBeNull();
  expect(api.getConnectors).not.toHaveBeenCalled();

  // Expand optional tools drawer on demand
  fireEvent.click(screen.getByTestId("ob-optional-tools-toggle"));
  const tools = within(await screen.findByTestId("ob-step-tools"));
  expect(tools.getByText("聊天只能给建议。连上之后，你的同事才真正动手做事：")).toBeTruthy();
  expect(await tools.findByText("邮件不再积压")).toBeTruthy();
  expect(tools.getByText("Outlook —— 清理收件箱、起草回复、安排日程。")).toBeTruthy();
  expect(tools.getByText("Gmail 与 Google 日历")).toBeTruthy();
  expect(tools.getByText("即将推出 —— 等 Google 的应用验证通过。")).toBeTruthy();
  expect(screen.queryByTestId("ob-cloud-signin")).toBeNull();
  noEnglish();

  // Clicking judgment demo card triggers onStartJudgment
  fireEvent.click(screen.getByTestId("ob-demo-judgment"));
  await vi.waitFor(() => expect(onStartJudgment).toHaveBeenCalledTimes(1));
});

it("shows connected badge for already-connected optional tools without legacy cloud sign-in", async () => {
  vi.mocked(api.getConnectors).mockResolvedValue(
    CONNECTORS.map((c) => (c.name === "slack" ? { ...c, connected: true } : c)) as never,
  );
  render(<Onboarding onDone={vi.fn()} />);
  await screen.findByTestId("ob-step-model");
  fireEvent.click(screen.getByTestId("ob-continue"));
  await screen.findByTestId("ob-step-done");
  fireEvent.click(screen.getByTestId("ob-optional-tools-toggle"));
  const tools = within(await screen.findByTestId("ob-step-tools"));
  expect(await tools.findByText("✓ 已连接")).toBeTruthy();
  expect(screen.queryByTestId("ob-cloud-signin")).toBeNull();
  noEnglish();
});
