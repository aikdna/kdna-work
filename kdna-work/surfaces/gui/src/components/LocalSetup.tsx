import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  localSetupDelete,
  localSetupDemo,
  localSetupFinish,
  localSetupPull,
  localSetupPullProgress,
  localSetupProvenance,
  localSetupSmoke,
  localSetupStatus,
  type LocalDeleteResult,
  type LocalDemoResult,
  type LocalProvenance,
  type LocalPullStatus,
  type LocalSmokeResult,
  type LocalSetupStatus,
} from "../api";
import { Spinner } from "./AutomationQuickstart";

// B1c — first-run "run locally" wizard. One guided path from a fresh install to
// "judgment is working": detect Ollama → (guide install) → pull a recommended,
// digest-pinned model → apply the measured param profile → activate the official
// judgment pack → run one visible demo turn. The recommendation list, digests and
// param profile are served by the backend (B1 measurement) — never hardcoded here.

type Phase = "detect" | "model" | "demo";

/** A read that may fail without taking the screen down with it: no result and no error are
 *  the same thing to the caller (it renders the "not checked" form). */
async function soft<T>(call: () => Promise<T> | undefined | null): Promise<T | null> {
  try {
    return (await call()) ?? null;
  } catch {
    return null;
  }
}

export function LocalSetup({ onDone, onBack }: { onDone: () => void; onBack: () => void }) {
  const { t } = useTranslation();
  const [phase, setPhase] = useState<Phase>("detect");
  const [status, setStatus] = useState<LocalSetupStatus | null>(null);
  const [checking, setChecking] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // The model the finish step actually wired (fresh — NOT the stale status snapshot,
  // which still carries the pre-setup default model and 404s against Ollama).
  const [activatedModel, setActivatedModel] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    setChecking(true);
    setError(null);
    try {
      const s = await localSetupStatus();
      setStatus(s);
      if (s.ok && s.server_alive) setPhase("model");
    } catch (e) {
      // R3 语言一致：把错误自己的那句话放进产品句式里，不要 `String(Error)` 的 `Error: ` 前缀。
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setChecking(false);
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  return (
    <section data-testid="local-setup" className="flex-1 min-h-0 flex flex-col">
      <h1 className="text-title font-semibold">{t("shell.localTitle")}</h1>
      <p className="text-body text-muted mt-0.5 mb-4">{t("shell.localSubtitle")}</p>

      {error && (
        <p className="text-caption text-err mb-2" data-testid="local-error">
          {t("shell.localError", { error })}
        </p>
      )}

      {phase === "detect" && (
        <DetectPane status={status} checking={checking} onRecheck={refresh} />
      )}
      {phase === "model" && status && (
        <ModelPane
          status={status}
          onBack={onBack}
          onActivated={(model) => {
            setActivatedModel(model);
            setPhase("demo");
          }}
        />
      )}
      {phase === "demo" && status && (
        <DemoPane model={activatedModel || undefined} onDone={onDone} />
      )}

      <div className="flex items-center gap-3 pt-5 mt-auto">
        <button className="text-caption text-faint hover:text-muted" onClick={onBack} data-testid="local-back">
          {t("shell.localBack")}
        </button>
      </div>
    </section>
  );
}

function DetectPane({
  status,
  checking,
  onRecheck,
}: {
  status: LocalSetupStatus | null;
  checking: boolean;
  onRecheck: () => void;
}) {
  const { t } = useTranslation();
  if (checking || !status) {
    return (
      <div className="flex-1 grid place-items-center" data-testid="local-detecting">
        <span className="inline-flex items-center gap-2 text-body text-muted">
          <Spinner />
          {t("shell.localDetecting")}
        </span>
      </div>
    );
  }
  if (!status.binary) {
    return (
      <div className="flex-1 min-h-0" data-testid="local-no-binary">
        <p className="text-body font-semibold mb-1">{t("shell.localNoBinary")}</p>
        <p className="text-caption text-muted mb-4">{status.install.note}</p>
        <div className="flex items-center gap-3">
          <a
            href={status.install.url}
            target="_blank"
            rel="noreferrer"
            className="px-5 py-2 rounded-full bg-ink text-panel text-body"
            data-testid="local-install-link"
          >
            {t("shell.localInstallBtn")} ↗
          </a>
          <button
            className="px-5 py-2 rounded-full border border-line text-body hover:border-lineStrong"
            onClick={onRecheck}
            data-testid="local-recheck"
          >
            {t("shell.localRecheck")}
          </button>
        </div>
      </div>
    );
  }
  // binary present but the server isn't answering yet
  return (
    <div className="flex-1 min-h-0" data-testid="local-server-down">
      <p className="text-body font-semibold mb-1">{t("shell.localServerDown")}</p>
      <p className="text-caption text-muted mb-4">{t("shell.localServerDownHint")}</p>
      <button
        className="px-5 py-2 rounded-full bg-ink text-panel text-body"
        onClick={onRecheck}
        data-testid="local-recheck"
      >
        {t("shell.localRecheck")}
      </button>
    </div>
  );
}

// 17q — "this machine" block. It exists so the offer is *checkable*: the RAM, the GPU and
// the free disk are shown with the command each number came from (`hardware.readings`), and
// the sentence above the button names what the download will take ("will use 3.2 GB, 4 GB
// kept free"). When the verdict is "not this machine", the download button is not rendered
// at all and the honest route (connect a model provider) is what the user sees.
function MachinePane({ status }: { status: LocalSetupStatus }) {
  const { t } = useTranslation();
  const hw = status.hardware;
  const rec = status.recommendation;
  if (!hw || !rec) return null;
  const gpuName = hw.gpu?.name || t("shell.localGpuNone");
  return (
    <div className="rounded-xl border border-line bg-paper px-4 py-3 mb-3" data-testid="local-hardware">
      <p className="text-caption text-faint mb-1">{t("shell.localHardwareTitle")}</p>
      <ul className="text-caption text-muted space-y-0.5">
        <li data-testid="local-hw-ram" data-gb={hw.mem_total_gb ?? ""}>
          {t("shell.localHwRam", { gb: hw.mem_total_gb ?? "?" })}
          {hw.readings?.mem_total?.command ? (
            <code className="ml-2 text-faint" data-testid="local-hw-ram-cmd">
              {hw.readings.mem_total.command}
            </code>
          ) : null}
        </li>
        <li data-testid="local-hw-gpu" data-gpu={gpuName}>
          {t("shell.localHwGpu", { gpu: gpuName })}
        </li>
        <li data-testid="local-hw-disk" data-gb={hw.disk_free_gb ?? ""} data-path={hw.disk_path ?? ""}>
          {t("shell.localHwDisk", { gb: hw.disk_free_gb ?? "?", path: hw.disk_path ?? "" })}
        </li>
      </ul>
      {rec.fits ? (
        // The numbers are also on the element as data attributes: the visible sentence is
        // i18n'd (and renders as its key in a bare test env), while the gate asserts the
        // numbers a user is being promised — "will use 3.2 GB" — as values.
        <p
          className="text-caption text-muted mt-2"
          data-testid="local-estimate"
          data-model={rec.model ?? ""}
          data-size-gb={rec.expected_gb ?? ""}
          data-disk-needed-gb={rec.disk_needed_gb ?? ""}
          data-headroom-gb={status.floors?.disk_headroom_gb ?? ""}
        >
          {t("shell.localEstimate", {
            size: rec.expected_gb ?? "?",
            headroom: status.floors?.disk_headroom_gb ?? "?",
            model: rec.model ?? "",
          })}
        </p>
      ) : (
        <div className="mt-2" data-testid="local-no-fit">
          <p className="text-caption text-warn font-semibold">{t("shell.localNoFit")}</p>
          {/* The sentence a user reads is ours and localized; the numbers come from the
              verdict, not from parsing the backend's English prose. */}
          <p className="text-caption text-muted mt-0.5" data-testid="local-no-fit-sentence">
            {rec.code === "ram_below_local_floor"
              ? t("shell.localNoFitRam", {
                  need: rec.need_ram_gb ?? status.floors?.min_memory_gb ?? "?",
                  have: rec.ram_gb ?? "?",
                })
              : t("shell.localNoFitDisk", {
                  need: rec.need_gb ?? "?",
                  have: rec.free_gb ?? "?",
                })}
          </p>
          <p className="text-caption text-muted mt-0.5" data-testid="local-no-fit-detail">
            {rec.detail || rec.reason || ""}
          </p>
          <p className="text-caption text-muted mt-0.5">{rec.next_step || t("shell.localNoFitHint")}</p>
        </div>
      )}
    </div>
  );
}

function ModelPane({
  status,
  onActivated,
  onBack,
}: {
  status: LocalSetupStatus;
  onActivated: (model: string) => void;
  onBack: () => void;
}) {
  const { t, i18n } = useTranslation();
  const zh = (i18n.language || "zh").startsWith("zh");
  const [selected, setSelected] = useState<string>(
    status.recommended.find((m) => m.role === "default")?.name || status.recommended[0]?.name || "",
  );
  const [pull, setPull] = useState<LocalPullStatus | null>(null);
  const [activating, setActivating] = useState(false);
  const [activated, setActivated] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [prov, setProv] = useState<LocalProvenance | null>(null);
  const [deleted, setDeleted] = useState<LocalDeleteResult | null>(null);
  const pollRef = useRef<number | null>(null);
  const fits = status.recommendation ? status.recommendation.fits : true;

  const sel = status.recommended.find((m) => m.name === selected);
  const ready = !!sel && (sel.installed || pull?.state === "done");

  useEffect(() => {
    // resume progress display if a pull is already in flight for the selection
    const st = status.recommended.find((m) => m.name === selected);
    if (st?.installed) setPull({ state: "done", digest: st.digest, digest_match: st.digest_match });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selected]);

  // The license and the source are read from the registry (not typed into the bundle), so
  // they are fetched when the selection changes. A failed read leaves the verified mark off
  // rather than showing an unverified label as if it had been checked.
  useEffect(() => {
    let alive = true;
    setProv(null);
    void soft(() => localSetupProvenance(selected)).then((p) => {
      if (alive) setProv(p);
    });
    return () => {
      alive = false;
    };
  }, [selected]);

  const removeModel = async () => {
    setError(null);
    const res = await soft(() => localSetupDelete(selected));
    if (!res?.ok) {
      setError(res?.error || "delete failed");
      return;
    }
    setDeleted(res);
    setPull(null);
  };

  useEffect(() => () => {
    if (pollRef.current) window.clearInterval(pollRef.current);
  }, []);

  const startPull = async () => {
    setError(null);
    const res = await localSetupPull(selected);
    if (!res.ok) {
      setError(res.error || "pull failed");
      return;
    }
    if (res.status?.state === "done") {
      setPull(res.status);
      return;
    }
    setPull({ state: "pulling", status: "…" });
    pollRef.current = window.setInterval(async () => {
      const p = await localSetupPullProgress(selected).catch(() => null);
      if (!p) return;
      setPull(p);
      if (p.state === "done" || p.state === "error") {
        if (pollRef.current) window.clearInterval(pollRef.current);
        pollRef.current = null;
        if (p.state === "error") setError(p.error || "pull failed");
      }
    }, 800);
  };

  const finish = async () => {
    setActivating(true);
    setError(null);
    const res = await localSetupFinish(selected);
    setActivating(false);
    if (!res.ok) {
      setError(res.error || "activation failed");
      return;
    }
    setActivated(true);
    onActivated(res.model || `ollama:${selected}`);
  };

  const pct =
    pull && pull.total ? Math.min(100, Math.round(((pull.completed || 0) / pull.total) * 100)) : null;

  return (
    <div className="flex-1 min-h-0 flex flex-col" data-testid="local-model-pane">
      {/* The machine block, the list and the license can be taller than the frame — the
          ACTION row below must stay reachable, so the content scrolls and the buttons do
          not (measured: before this, the footer intercepted clicks on 下载模型). */}
      <div className="flex-1 min-h-0 overflow-y-auto pr-1">
        <MachinePane status={status} />
        {!fits && (
          <button
            className="self-start mb-3 px-5 py-2 rounded-full border border-line text-body hover:border-lineStrong"
            onClick={onBack}
            data-testid="local-honest-path"
          >
            {t("shell.localNoFitAction")}
          </button>
        )}
        <p className="text-caption text-muted mb-2">{t("shell.localPickModel")}</p>
        <div className="space-y-2">
          {status.recommended.map((m) => {
          const isSel = m.name === selected;
          return (
            <button
              key={m.name}
              className={
                "w-full flex items-center gap-3 rounded-xl border px-4 py-3 text-left " +
                (isSel ? "border-accent bg-accentSoft/40" : "border-line hover:border-lineStrong")
              }
              onClick={() => setSelected(m.name)}
              data-testid={`local-model-${m.name}`}
            >
              <span className="min-w-0 flex-1">
                <span className="block text-body font-semibold">
                  {m.name}
                  <span className="ml-2 text-caption font-normal text-muted">
                    {m.role === "default" ? t("shell.localRoleDefault") : t("shell.localRoleLowBw")}
                    {" · "}
                    {t("shell.localSize", { size: m.size_gb })}
                  </span>
                </span>
                <span className="block text-caption text-muted truncate">
                  {zh ? m.label_zh : m.label_en}
                </span>
              </span>
              {m.installed && <span className="text-caption text-ok shrink-0">✓</span>}
            </button>
          );
          })}
        </div>

        {error && (
          <p className="text-caption text-err mt-2" data-testid="local-model-error">
            {t("shell.localError", { error })}
          </p>
        )}

        {/* License + source for the selection, read from the registry when it answers. */}
        {prov && (
          <p
            className="text-caption text-faint mt-2"
            data-testid="local-provenance"
            data-license={prov.license || ""}
            data-verified={prov.verified ? "true" : "false"}
            data-digest-match={prov.digest_match === null ? "" : String(prov.digest_match)}
          >
            {t("shell.localLicense", { license: prov.license || "?" })}
            {" · "}
            <a
              href={prov.source_url}
              target="_blank"
              rel="noreferrer"
              className="underline"
              data-testid="local-source-link"
            >
              {t("shell.localSource")}
            </a>
            {" · "}
            {prov.verified ? t("shell.localLicenseVerified") : t("shell.localLicenseUnverified")}
          </p>
        )}

        {deleted?.ok && (
          <p
            className="text-caption text-ok mt-2"
            data-testid="local-delete-result"
            data-reclaimed-mb={Math.round((deleted.reclaimed_bytes || 0) / 1e6)}
          >
            {t("shell.localDeleteDone", {
              mb: Math.round((deleted.reclaimed_bytes || 0) / 1e6),
            })}
          </p>
        )}

        {pull && pull.state !== "idle" && (
          <div className="mt-3" data-testid="local-pull-progress">
            <div className="flex items-center justify-between text-caption text-muted mb-1">
              <span>
                {pull.state === "done"
                  ? t("shell.localPulled")
                  : pull.state === "error"
                    ? t("shell.localPullError")
                    : pull.state === "verifying"
                      ? t("shell.localVerifying")
                      : t("shell.localPulling")}
                {pull.status && pull.state !== "done" ? ` · ${pull.status}` : ""}
              </span>
              {pct !== null && pull.state === "pulling" && <span>{pct}%</span>}
            </div>
            {pct !== null && pull.state === "pulling" && (
              <div className="h-1.5 rounded-full bg-line overflow-hidden">
                <div className="h-full bg-accent transition-all" style={{ width: `${pct}%` }} />
              </div>
            )}
            {pull.state === "done" && (
              <p className={"text-caption " + (pull.digest_match ? "text-ok" : "text-warn")} data-testid="local-digest">
                {pull.digest_match ? t("shell.localDigestMatch") : t("shell.localDigestMismatch")}
              </p>
            )}
          </div>
        )}
      </div>

      <div className="flex items-center gap-3 mt-4 shrink-0">
        {!ready && fits ? (
          <button
            className="px-6 py-2 rounded-full bg-ink text-panel text-body disabled:opacity-40"
            disabled={!sel || pull?.state === "pulling" || pull?.state === "verifying"}
            onClick={startPull}
            data-testid="local-pull"
          >
            {pull?.state === "pulling" || pull?.state === "verifying"
              ? t("shell.localPulling")
              : t("shell.localPull")}
          </button>
        ) : ready ? (
          <button
            className="px-6 py-2 rounded-full bg-ink text-panel text-body disabled:opacity-40"
            disabled={activating || activated}
            onClick={finish}
            data-testid="local-finish"
          >
            {activating ? t("shell.localFinishing") : t("shell.localFinish")}
          </button>
        ) : null}
        {sel?.installed && (
          <button
            className="text-caption text-faint hover:text-muted"
            onClick={removeModel}
            data-testid="local-delete"
          >
            {t("shell.localDelete")}
          </button>
        )}
      </div>
      <p className="text-caption text-faint mt-3">{status.param_profile_source}</p>
    </div>
  );
}

function DemoPane({ model, onDone }: { model?: string; onDone: () => void }) {
  const { t } = useTranslation();
  const [demo, setDemo] = useState<LocalDemoResult | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // 17q — "it works" comes first and needs no judgment asset: one sentence, real numbers.
  // The judgment demo below stays exactly as it was (it proves a different claim).
  const [smoke, setSmoke] = useState<LocalSmokeResult | null>(null);
  const [smoking, setSmoking] = useState(false);

  const runSmoke = async () => {
    setSmoking(true);
    setError(null);
    const res = await soft(() => localSetupSmoke(model));
    setSmoking(false);
    if (!res?.ok) {
      setError(res?.error || "smoke failed");
      return;
    }
    setSmoke(res);
  };

  const run = async () => {
    setRunning(true);
    setError(null);
    const res = await localSetupDemo(model);
    setRunning(false);
    if (!res.ok) {
      setError(res.error || "demo failed");
      return;
    }
    setDemo(res);
  };

  return (
    <div className="flex-1 min-h-0 flex flex-col" data-testid="local-demo-pane">
      {!demo && !running && (
        <div className="flex-1 grid place-items-center">
          <div className="text-center">
            <div className="w-12 h-12 rounded-full bg-okSoft text-ok grid place-items-center mx-auto mb-3 text-title">
              ✓
            </div>
            {smoke && (
              <div className="mb-4 max-w-lg mx-auto" data-testid="local-smoke-result">
                <div className="rounded-xl border border-line bg-paper px-4 py-3 text-left">
                  <p className="text-caption text-faint mb-1">{smoke.prompt}</p>
                  <p className="text-body leading-relaxed" data-testid="local-smoke-reply">
                    {smoke.reply}
                  </p>
                </div>
                <p
                  className="text-caption text-faint mt-1"
                  data-testid="local-smoke-numbers"
                  data-latency-ms={smoke.latency_ms ?? ""}
                  data-tokens-per-s={smoke.tokens_per_s ?? ""}
                  data-completion-tokens={smoke.completion_tokens ?? ""}
                >
                  {t("shell.localSmokeNumbers", {
                    ms: smoke.latency_ms ?? "?",
                    tps: smoke.tokens_per_s ?? (smoke.usage_reported ? "?" : "n/a"),
                  })}
                </p>
              </div>
            )}
            <p className="text-body text-muted mb-4">{t("shell.localDemoHint")}</p>
            {!smoke && (
              <button
                className="mb-2 px-6 py-2 rounded-full border border-line text-body hover:border-lineStrong"
                disabled={smoking}
                onClick={runSmoke}
                data-testid="local-smoke-run"
              >
                {smoking ? t("shell.localSmokeRunning") : t("shell.localSmokeRun")}
              </button>
            )}
            <button
              className="px-6 py-2 rounded-full bg-ink text-panel text-body"
              onClick={run}
              data-testid="local-demo-run"
            >
              {t("shell.localDemoRun")}
            </button>
          </div>
        </div>
      )}
      {running && (
        <div className="flex-1 grid place-items-center" data-testid="local-demo-running">
          <span className="inline-flex items-center gap-2 text-body text-muted">
            <Spinner />
            {t("shell.localDemoRunning")}
          </span>
        </div>
      )}
      {error && (
        <p className="text-caption text-err mb-2" data-testid="local-demo-error">
          {t("shell.localError", { error })}
        </p>
      )}
      {demo && (
        <div className="flex-1 min-h-0 overflow-y-auto" data-testid="local-demo-result">
          <p className="text-body font-semibold text-ok mb-2">✓ {t("shell.localDemoDone")}</p>
          <div className="rounded-xl border border-line bg-paper px-4 py-3 mb-2">
            <p className="text-caption text-faint mb-1">{demo.prompt}</p>
            <p className="text-body leading-relaxed" data-testid="local-demo-reply">
              {demo.reply}
            </p>
          </div>
          {demo.injection && (
            <p className="text-caption text-faint">
              {t("shell.localDemoInjection", { chars: demo.injection.chars })}
            </p>
          )}
          <button
            className="mt-4 px-6 py-2 rounded-full bg-ink text-panel text-body"
            onClick={onDone}
            data-testid="local-done"
          >
            {t("shell.localDone")}
          </button>
        </div>
      )}
    </div>
  );
}
