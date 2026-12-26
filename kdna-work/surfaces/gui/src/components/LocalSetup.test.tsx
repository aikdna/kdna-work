// B1c — first-run "run locally" wizard. The recommendation list, pinned digests
// and the param profile are backend-served (B1 measurement); these tests pin the
// UX contract: detection states, digest-pinned pull progress, activation gate and
// the visible "judgment is working" demo turn.
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { LocalSetup } from "./LocalSetup";
import i18n, { initI18n } from "../i18n";

initI18n(); // the error line is a product sentence AROUND the message: resolve real strings

const STATUS_ALIVE = {
  ok: true,
  binary: true,
  binary_version: "ollama version 0.9.9",
  server_alive: true,
  server_version: "0.9.9",
  base_url: "http://127.0.0.1:11434",
  models: [],
  install: { url: "https://ollama.com/download/mac", note: "install it", check_cmd: "ollama --version" },
  recommended: [
    {
      name: "qwen3.5:4b",
      role: "default",
      label_zh: "首选 · 中文判断优",
      label_en: "Primary · strong Chinese judgment",
      size_gb: 3.4,
      manifest_digest: "sha256:81fb60c7daa8",
      verdict: "with_kdna 12/12 · gain +5",
      installed: false,
      digest: null,
    },
    {
      name: "llama3.2:3b",
      role: "low-bandwidth",
      label_zh: "低带宽 · 下载最小",
      label_en: "Low bandwidth · smallest download",
      size_gb: 2.0,
      manifest_digest: "sha256:dde5aa3fc5ff",
      verdict: "with_kdna 11/12 · gain +7",
      installed: false,
      digest: null,
    },
  ],
  param_profile: { think: false, temperature: 0.2, num_predict: 300 },
  param_profile_source: "B1 J-Bench discriminative suite (2026-08-04)",
  activation: { active: null },
  default_model: "",
};

vi.mock("../api", () => ({
  localSetupStatus: vi.fn(),
  localSetupPull: vi.fn(),
  localSetupPullProgress: vi.fn(),
  localSetupFinish: vi.fn(),
  localSetupDemo: vi.fn(),
  localSetupProvenance: vi.fn(),
  localSetupDelete: vi.fn(),
  localSetupSmoke: vi.fn(),
}));

import {
  localSetupDelete,
  localSetupDemo,
  localSetupFinish,
  localSetupProvenance,
  localSetupPull,
  localSetupPullProgress,
  localSetupSmoke,
  localSetupStatus,
} from "../api";

const statusMock = localSetupStatus as ReturnType<typeof vi.fn>;
const pullMock = localSetupPull as ReturnType<typeof vi.fn>;
const progressMock = localSetupPullProgress as ReturnType<typeof vi.fn>;
const finishMock = localSetupFinish as ReturnType<typeof vi.fn>;
const demoMock = localSetupDemo as ReturnType<typeof vi.fn>;
const provMock = localSetupProvenance as ReturnType<typeof vi.fn>;
const deleteMock = localSetupDelete as ReturnType<typeof vi.fn>;
const smokeMock = localSetupSmoke as ReturnType<typeof vi.fn>;

// 17q — the machine block. Readings are the ones a 16 GiB Apple-silicon laptop reports,
// each carrying the command it came from.
const HARDWARE = {
  os: "darwin",
  arch: "arm64",
  mem_total_gb: 16,
  mem_available_gb: 5.5,
  gpu: { kind: "apple_unified", name: "Apple M1", vram_total_bytes: null },
  disk_free_gb: 40.6,
  disk_path: "/Users/someone",
  readings: {
    mem_total: { value: 17179869184, command: "sysctl -n hw.memsize" },
    mem_available: { value: 5905580032, command: "vm_stat" },
    gpu: { value: "Apple M1", command: "system_profiler SPDisplaysDataType" },
    disk_free: { value: 43590000000, command: "df -k <volume>" },
  },
};

const FLOORS = { min_memory_gb: 8, comfort_memory_gb: 16, disk_headroom_gb: 4 };

const REC_FITS = {
  fits: true,
  code: "fits",
  model: "qwen3.5:4b",
  quant: "Q4_K_M",
  expected_gb: 3.2,
  disk_needed_gb: 7.2,
  ram_gb: 16,
  free_gb: 40.6,
  reason: "16 GB RAM and 40.6 GB free disk take qwen3.5:4b",
};

const REC_NO_FIT = {
  fits: false,
  code: "disk_below_headroom",
  model: null,
  quant: null,
  expected_gb: null,
  ram_gb: 16,
  free_gb: 0.9,
  need_gb: 5.9,
  need_ram_gb: 8,
  detail: "installing llama3.2:3b needs 1.9 GB + 4.0 GB headroom; only 0.9 GB is free",
  next_step: "这台机器建议直接连接你选择的模型服务商：本地档跑不动就不装。",
  honest_path: "cloud_provider",
};

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function renderWizard() {
  return render(<LocalSetup onDone={() => {}} onBack={() => {}} />);
}

describe("LocalSetup detection states", () => {
  it("no binary → install guidance with download link + recheck", async () => {
    statusMock.mockResolvedValue({ ...STATUS_ALIVE, binary: false, server_alive: false });
    renderWizard();
    await screen.findByTestId("local-no-binary");
    const link = screen.getByTestId("local-install-link");
    expect(link.getAttribute("href")).toBe("https://ollama.com/download/mac");
    expect(screen.getByTestId("local-recheck")).toBeTruthy();
  });

  it("binary present but server down → start-Ollama guidance", async () => {
    statusMock.mockResolvedValue({ ...STATUS_ALIVE, server_alive: false });
    renderWizard();
    await screen.findByTestId("local-server-down");
    expect(screen.getByTestId("local-recheck")).toBeTruthy();
  });

  it("recheck flips to the model pane once the server answers", async () => {
    statusMock
      .mockResolvedValueOnce({ ...STATUS_ALIVE, binary: false, server_alive: false })
      .mockResolvedValue(STATUS_ALIVE);
    renderWizard();
    await screen.findByTestId("local-no-binary");
    fireEvent.click(screen.getByTestId("local-recheck"));
    await screen.findByTestId("local-model-pane");
  });
});

describe("LocalSetup model pane", () => {
  // 17q — the machine block, the pre-download estimate and the honest path.
  it("shows this machine's readings and what the download will take", async () => {
    statusMock.mockResolvedValue({ ...STATUS_ALIVE, hardware: HARDWARE, recommendation: REC_FITS, floors: FLOORS });
    provMock.mockResolvedValue({
      ok: true,
      license: "Apache-2.0",
      source_url: "https://ollama.com/library/qwen3.5:4b",
      verified: true,
      digest_match: true,
    });
    renderWizard();
    await screen.findByTestId("local-hardware");
    expect(screen.getByTestId("local-hw-ram").getAttribute("data-gb")).toBe("16");
    // the reading is checkable: the command that produced it is on screen
    expect(screen.getByTestId("local-hw-ram-cmd").textContent).toContain("sysctl");
    expect(screen.getByTestId("local-hw-gpu").getAttribute("data-gpu")).toBe("Apple M1");
    expect(screen.getByTestId("local-hw-disk").getAttribute("data-gb")).toBe("40.6");
    // "will use X GB" has to be on screen BEFORE the download button is usable
    const estimate = screen.getByTestId("local-estimate");
    expect(estimate.getAttribute("data-size-gb")).toBe("3.2");
    expect(estimate.getAttribute("data-headroom-gb")).toBe("4");
    expect(estimate.getAttribute("data-disk-needed-gb")).toBe("7.2");
    expect(estimate.getAttribute("data-model")).toBe("qwen3.5:4b");
    expect(screen.getByTestId("local-pull")).toBeTruthy();
  });

  it("a machine that cannot hold the model gets the honest path, never a download button", async () => {
    statusMock.mockResolvedValue({ ...STATUS_ALIVE, hardware: HARDWARE, recommendation: REC_NO_FIT });
    renderWizard();
    await screen.findByTestId("local-no-fit");
    expect(screen.getByTestId("local-no-fit-detail").textContent).toContain("headroom");
    // the red line: no download affordance at all in this state
    expect(screen.queryByTestId("local-pull")).toBeNull();
    expect(screen.getByTestId("local-honest-path")).toBeTruthy();
  });

  it("shows the license and the source, and says whether they were checked", async () => {
    statusMock.mockResolvedValue({ ...STATUS_ALIVE, hardware: HARDWARE, recommendation: REC_FITS, floors: FLOORS });
    provMock.mockResolvedValue({
      ok: true,
      license: "Llama 3.2 Community License Agreement",
      source_url: "https://ollama.com/library/llama3.2:3b",
      verified: true,
    });
    renderWizard();
    await screen.findByTestId("local-model-pane");
    const prov = await screen.findByTestId("local-provenance");
    // the license is a value on the element (bare test envs render the key, not the sentence)
    expect(prov.getAttribute("data-license")).toBe("Llama 3.2 Community License Agreement");
    expect(prov.getAttribute("data-verified")).toBe("true");
    expect((screen.getByTestId("local-source-link") as HTMLAnchorElement).href).toContain(
      "ollama.com/library/llama3.2:3b",
    );
    // i18n 已初始化 ⇒ 该行是**真实句子**（原先断言的是键名，只因裸测试环境下 t() 原样回键）。
    expect(prov.textContent).toContain(i18n.t("shell.localLicenseVerified"));
  });

  it("delete reports what the model store gave back", async () => {
    statusMock.mockResolvedValue({
      ...STATUS_ALIVE,
      hardware: HARDWARE,
      recommendation: REC_FITS,
      models: [{ name: "qwen3.5:4b", recommended: true }],
      recommended: STATUS_ALIVE.recommended.map((m) =>
        m.name === "qwen3.5:4b" ? { ...m, installed: true } : m,
      ),
    });
    deleteMock.mockResolvedValue({ ok: true, code: "deleted", model: "qwen3.5:4b", reclaimed_bytes: 3_389_983_735 });
    renderWizard();
    await screen.findByTestId("local-model-pane");
    await waitFor(() => expect(screen.getByTestId("local-delete")).toBeTruthy());
    fireEvent.click(screen.getByTestId("local-delete"));
    const out = await screen.findByTestId("local-delete-result");
    expect(deleteMock).toHaveBeenCalledWith("qwen3.5:4b");
    // the store measurement, not a free-space delta — 3.39 GB came back
    expect(out.getAttribute("data-reclaimed-mb")).toBe("3390");
  });

  it("lists the backend recommendation, default preselected", async () => {
    statusMock.mockResolvedValue(STATUS_ALIVE);
    renderWizard();
    await screen.findByTestId("local-model-pane");
    expect(screen.getByTestId("local-model-qwen3.5:4b")).toBeTruthy();
    expect(screen.getByTestId("local-model-llama3.2:3b")).toBeTruthy();
    // the measured param-profile source is shown (selection logic stays visible)
    expect(screen.getByText(/B1 J-Bench/)).toBeTruthy();
  });

  it("installed model skips straight to the activate button", async () => {
    statusMock.mockResolvedValue({
      ...STATUS_ALIVE,
      models: [{ name: "qwen3.5:4b", recommended: true, digest: "sha256:81fb60c7daa8", digest_match: true }],
      recommended: STATUS_ALIVE.recommended.map((m) =>
        m.name === "qwen3.5:4b" ? { ...m, installed: true, digest: "sha256:81fb60c7daa8", digest_match: true } : m,
      ),
    });
    renderWizard();
    await screen.findByTestId("local-model-pane");
    await waitFor(() => expect(screen.getByTestId("local-finish")).toBeTruthy());
  });
});

describe("LocalSetup pull → activate → demo journey", () => {
  it("pull progress to digest-matched done, finish, then visible judgment demo", async () => {
    statusMock.mockResolvedValue(STATUS_ALIVE);
    pullMock.mockResolvedValue({ ok: true, started: true });
    progressMock
      .mockResolvedValueOnce({ ok: true, state: "pulling", status: "downloading", completed: 50, total: 100 })
      .mockResolvedValue({ ok: true, state: "done", digest: "sha256:81fb60c7daa8", digest_match: true });
    finishMock.mockResolvedValue({
      ok: true,
      model: "ollama:qwen3.5:4b",
      asset: "/ws/kdna-samples/judgment.kdna",
      activation: { asset_id: "kdna:example:content-review", state: "active" },
    });
    demoMock.mockResolvedValue({
      ok: true,
      model: "ollama:qwen3.5:4b",
      prompt: "…",
      reply: "选事实。依据：事实准确性优先于表达流畅性。",
      injection: { rendering: "compact", chars: 1490 },
    });

    renderWizard();
    await screen.findByTestId("local-model-pane");

    fireEvent.click(screen.getByTestId("local-pull"));
    await screen.findByTestId("local-pull-progress");
    await waitFor(() => expect(screen.getByTestId("local-digest")).toBeTruthy(), { timeout: 4000 });
    // i18n keys render verbatim in the test env — the digest line is keyed localDigest*
    expect(screen.getByTestId("local-digest").textContent).toMatch(/digest/i);

    fireEvent.click(screen.getByTestId("local-finish"));
    await screen.findByTestId("local-demo-pane");
    expect(finishMock).toHaveBeenCalledWith("qwen3.5:4b");

    fireEvent.click(screen.getByTestId("local-demo-run"));
    await screen.findByTestId("local-demo-reply");
    expect(screen.getByTestId("local-demo-reply").textContent).toContain("选事实");
    // The injection note renders the real sentence (i18n is initialized here now); assert its
    // stable prefix — the `{{chars}}` count is interpolated at render time.
    expect(document.body.textContent).toContain(i18n.t("shell.localDemoInjection").split("{{")[0]);
    // regression pin: the demo turn must use the model finish WIRED — never the stale
    // pre-setup default_model from the mount-time status snapshot (that 404s on Ollama).
    expect(demoMock).toHaveBeenCalledWith("ollama:qwen3.5:4b");
  });

  it("digest mismatch is surfaced as a warning, not silently accepted", async () => {
    statusMock.mockResolvedValue(STATUS_ALIVE);
    pullMock.mockResolvedValue({ ok: true, started: true });
    progressMock.mockResolvedValue({ ok: true, state: "done", digest: "sha256:other", digest_match: false });
    renderWizard();
    await screen.findByTestId("local-model-pane");
    fireEvent.click(screen.getByTestId("local-pull"));
    await waitFor(() => expect(screen.getByTestId("local-digest")).toBeTruthy(), { timeout: 4000 });
    expect(screen.getByTestId("local-digest").className).toContain("text-warn");
  });

  it("finish failure shows the backend error", async () => {
    statusMock.mockResolvedValue({
      ...STATUS_ALIVE,
      recommended: STATUS_ALIVE.recommended.map((m) =>
        m.name === "qwen3.5:4b" ? { ...m, installed: true } : m,
      ),
    });
    finishMock.mockResolvedValue({ ok: false, error: "model not installed yet: qwen3.5:4b" });
    renderWizard();
    await screen.findByTestId("local-model-pane");
    await waitFor(() => expect(screen.getByTestId("local-finish")).toBeTruthy());
    fireEvent.click(screen.getByTestId("local-finish"));
    await screen.findByTestId("local-model-error");
  });

  // 17q — "it works" first: one sentence through the installed local model, with the real
  // numbers the endpoint measured. No judgment asset required for this step.
  it("smoke: one sentence runs before the judgment demo and shows real numbers", async () => {
    statusMock.mockResolvedValue({
      ...STATUS_ALIVE,
      hardware: HARDWARE,
      recommendation: REC_FITS,
      recommended: STATUS_ALIVE.recommended.map((m) =>
        m.name === "qwen3.5:4b" ? { ...m, installed: true } : m,
      ),
    });
    finishMock.mockResolvedValue({ ok: true, model: "ollama:qwen3.5:4b" });
    smokeMock.mockResolvedValue({
      ok: true,
      model: "ollama:qwen3.5:4b",
      prompt: "用一句话说明你现在能做什么。",
      reply: "我可以读取本地文件并帮你整理待办。",
      latency_ms: 1512,
      completion_tokens: 26,
      tokens_per_s: 17.2,
      usage_reported: true,
    });
    renderWizard();
    await screen.findByTestId("local-model-pane");
    await waitFor(() => expect(screen.getByTestId("local-finish")).toBeTruthy());
    fireEvent.click(screen.getByTestId("local-finish"));
    await screen.findByTestId("local-smoke-run");
    fireEvent.click(screen.getByTestId("local-smoke-run"));
    const reply = await screen.findByTestId("local-smoke-reply");
    expect(reply.textContent).toContain("本地文件");
    const numbers = screen.getByTestId("local-smoke-numbers");
    expect(numbers.getAttribute("data-latency-ms")).toBe("1512");
    expect(numbers.getAttribute("data-tokens-per-s")).toBe("17.2");
    expect(numbers.getAttribute("data-completion-tokens")).toBe("26");
    // the judgment demo is still offered (a different claim, unchanged)
    expect(screen.getByTestId("local-demo-run")).toBeTruthy();
  });
});

it("a failed status read shows the error's own words, not String(error)", async () => {
  // R3 语言一致（读于 378cb4d9）：`setError(String(e))` 会把 JS 的 `Error: ` 打印前缀塞进
  // 「出错了：…」这句产品话里。断言剩下的是**错误自己那句话**。
  statusMock.mockRejectedValue(new Error("ollama probe exploded"));
  renderWizard();
  const line = await screen.findByTestId("local-error");
  expect(line.textContent).toContain("ollama probe exploded");
  expect(line.textContent).not.toContain("Error: ");
});
