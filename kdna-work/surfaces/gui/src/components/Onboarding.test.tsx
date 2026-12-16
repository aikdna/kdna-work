import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { initI18n } from "../i18n";
import * as api from "../api";
import { Onboarding } from "./Onboarding";

initI18n();

const PROVIDERS = [
  { name: "deepseek", title: "DeepSeek" },
  { name: "anthropic", title: "Claude (Anthropic)" },
  { name: "openai", title: "OpenAI" },
  { name: "gemini", title: "Gemini (Google)" },
  { name: "kimi", title: "Kimi (Moonshot AI)" },
  { name: "qwen", title: "Qwen (Alibaba)" },
  { name: "ollama", title: "Ollama" },
].map((p) => ({
  name: p.name,
  title: p.title,
  configured: false,
  needs_key: p.name !== "ollama",
  fields: [{ key: "api_key", label: "API Key", secret: true, required: true, help: "", placeholder: "sk-…" }],
  values: {},
  suggested_models: [],
  recommended_model: null,
}));

const mockOpenProvider = vi.fn();
const mockBackToGallery = vi.fn();
const mockRunTestAndSave = vi.fn(async () => true);

vi.mock("../providers/ProviderSetup", () => ({
  KEY_HELP: { deepseek: { url: "https://platform.deepseek.com/api_keys", label: "platform.deepseek.com" } },
  ProviderMark: ({ title }: { title: string }) => <span>{title[0]}</span>,
  useProviderSetup: () => ({
    providers: PROVIDERS,
    ordered: PROVIDERS,
    refreshProviders: vi.fn(async () => {}),
    keylessOk: new Set<string>(),
    sel: null,
    info: undefined,
    fields: {},
    setFieldValue: vi.fn(),
    dirty: false,
    credentialed: false,
    savedState: false,
    secretFilled: false,
    secretChanged: false,
    showEndpoint: false,
    setShowEndpoint: vi.fn(),
    verify: { state: "idle" },
    openProvider: mockOpenProvider,
    backToGallery: mockBackToGallery,
    cancelBackTimer: vi.fn(),
    saveField: vi.fn(async () => true),
    saveDirtyFields: vi.fn(async () => true),
    runTestAndSave: mockRunTestAndSave,
  }),
}));

vi.mock("../tauri", () => ({
  chooseFolder: vi.fn(async () => "/Users/test/Documents/Work"),
  openExternal: vi.fn(),
  isTauri: () => true,
  platformOS: () => "macos",
}));

vi.mock("../api", () => ({
  setOnboarded: vi.fn(async () => ({ ok: true })),
  setProvider: vi.fn(async () => ({ ok: true })),
  setDefaultModel: vi.fn(async () => ({ ok: true })),
  openWorkspace: vi.fn(async (path: string) => ({ ok: true, path })),
  localSetupStatus: vi.fn(async () => ({
    ok: true,
    binary: true,
    server_alive: true,
    base_url: "http://127.0.0.1:11434",
    models: [
      { name: "qwen3-coder:30b", recommended: true },
      { name: "gemma3:4b", recommended: false },
    ],
    recommended: [],
    install: { url: "https://ollama.com", note: "", check_cmd: "ollama --version" },
  })),
}));

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("walks cleanly through 3 full-screen steps (name -> local model -> workspace)", async () => {
  const onSaveName = vi.fn(async (name: string) => ({ id: "sa-1", name }));
  const onWorkspaceSelected = vi.fn();
  const onDone = vi.fn();

  render(
    <Onboarding
      needsName
      onSaveAssistantName={onSaveName}
      onWorkspaceSelected={onWorkspaceSelected}
      onDone={onDone}
    />,
  );

  // Step 1: Name assistant
  await screen.findByTestId("ob-step-name");
  expect(screen.getByTestId("ob-progress")).toBeTruthy();
  fireEvent.change(screen.getByTestId("ob-name-input"), { target: { value: "小王" } });
  fireEvent.click(screen.getByTestId("ob-name-submit"));
  await waitFor(() => expect(onSaveName).toHaveBeenCalledWith("小王"));

  // Step 2: Model choice — offers local/cloud setup plus a zero-API-key skip option
  await screen.findByTestId("ob-step-model");
  expect(screen.getByTestId("ob-skip-model")).toBeTruthy();
  expect(screen.getByTestId("ob-local-run")).toBeTruthy();
  expect(screen.getByTestId("ob-cloud-run")).toBeTruthy();

  // Choose local run -> auto-detects Ollama models -> activates selected model -> advances to Step 3
  fireEvent.click(screen.getByTestId("ob-local-run"));
  await screen.findByTestId("ob-local-models");
  expect(screen.getByTestId("ob-local-model-qwen3-coder:30b")).toBeTruthy();
  fireEvent.click(screen.getByTestId("ob-local-use"));

  await waitFor(() => expect(api.setDefaultModel).toHaveBeenCalledWith("ollama:qwen3-coder:30b"));

  // Step 3: Default workspace
  await screen.findByTestId("ob-step-workspace");
  fireEvent.click(screen.getByTestId("ob-pick-folder"));
  await screen.findByText("Work");
  fireEvent.click(screen.getByTestId("ob-start"));

  await waitFor(() => expect(api.openWorkspace).toHaveBeenCalledWith("/Users/test/Documents/Work", true));
  expect(onWorkspaceSelected).toHaveBeenCalledWith("/Users/test/Documents/Work");
  expect(api.setOnboarded).toHaveBeenCalledWith(true);
  expect(onDone).toHaveBeenCalledWith("super-assistant");
});

it("lists cloud providers cleanly (excluding ollama) and drills into selected provider", async () => {
  render(<Onboarding assistantName="小王" onDone={vi.fn()} />);

  await screen.findByTestId("ob-step-model");
  fireEvent.click(screen.getByTestId("ob-cloud-run"));

  await screen.findByTestId("ob-provider-list");
  expect(screen.getByTestId("ob-provider-deepseek")).toBeTruthy();
  expect(screen.getByTestId("ob-provider-anthropic")).toBeTruthy();
  expect(screen.queryByTestId("ob-provider-ollama")).toBeNull();

  fireEvent.click(screen.getByTestId("ob-provider-deepseek"));
  expect(mockOpenProvider).toHaveBeenCalledWith("deepseek");
});

it("allows skipping model configuration with zero API keys to read Whitepaper and manage .kdna files", async () => {
  const onWorkspaceSelected = vi.fn();
  const onDone = vi.fn();

  render(
    <Onboarding
      assistantName="小王"
      defaultWorkspace="/Users/test/Documents/KDNA Work"
      onWorkspaceSelected={onWorkspaceSelected}
      onDone={onDone}
    />,
  );

  await screen.findByTestId("ob-step-model");
  fireEvent.click(screen.getByTestId("ob-skip-model"));

  await screen.findByTestId("ob-step-workspace");
  fireEvent.click(screen.getByTestId("ob-start"));

  await waitFor(() => expect(api.openWorkspace).toHaveBeenCalledWith("/Users/test/Documents/KDNA Work", true));
  expect(onWorkspaceSelected).toHaveBeenCalledWith("/Users/test/Documents/KDNA Work");
  expect(api.setOnboarded).toHaveBeenCalledWith(true);
  expect(onDone).toHaveBeenCalledWith("kdna");
});

it("allows skipping onboarding from zero-Ollama local panel with zero API keys", async () => {
  vi.mocked(api.localSetupStatus).mockResolvedValueOnce({
    ok: true,
    binary: false,
    server_alive: false,
    base_url: "http://127.0.0.1:11434",
    models: [],
    recommended: [],
    install: { url: "https://ollama.com", note: "", check_cmd: "ollama --version" },
    param_profile: { think: false, temperature: 0.2, num_predict: 2048 },
    param_profile_source: "default",
    activation: { active: null, active_record: null },
  });
  const onSaveName = vi.fn(async (name: string) => ({ id: "sa-2", name }));
  const onWorkspaceSelected = vi.fn();
  const onDone = vi.fn();

  render(
    <Onboarding
      needsName
      defaultWorkspace="/Users/test/Documents/KDNA Work"
      onSaveAssistantName={onSaveName}
      onWorkspaceSelected={onWorkspaceSelected}
      onDone={onDone}
    />,
  );

  // Step 0: Name assistant
  await screen.findByTestId("ob-step-name");
  fireEvent.change(screen.getByTestId("ob-name-input"), { target: { value: "LocalUser" } });
  fireEvent.click(screen.getByTestId("ob-name-submit"));
  await waitFor(() => expect(onSaveName).toHaveBeenCalledWith("LocalUser"));

  // Step 1: Enter local Ollama panel -> zero Ollama installed -> skip model setup
  await screen.findByTestId("ob-step-model");
  fireEvent.click(screen.getByTestId("ob-local-run"));
  await screen.findByTestId("ob-local-wizard-open");
  fireEvent.click(screen.getByTestId("ob-skip-model"));

  // Step 2: Workspace -> enter directly into KDNA mode without API key or Ollama
  await screen.findByTestId("ob-step-workspace");
  fireEvent.click(screen.getByTestId("ob-start"));

  await waitFor(() => expect(api.openWorkspace).toHaveBeenCalledWith("/Users/test/Documents/KDNA Work", true));
  expect(onWorkspaceSelected).toHaveBeenCalledWith("/Users/test/Documents/KDNA Work");
  expect(api.setOnboarded).toHaveBeenCalledWith(true);
  expect(onDone).toHaveBeenCalledWith("kdna");
});
