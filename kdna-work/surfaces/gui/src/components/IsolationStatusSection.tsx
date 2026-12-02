// IsolationStatusSection — Settings ▸ 通用: "我现在到底在不在沙箱里"（Track G · G3, 2026-09-26）.
//
// Why it exists: on a machine with no container runtime every interactive session runs
// unisolated (`decision.fell_back = true`), and the only places that said so were the HTTP
// route and `kdna-work-home executor status` — the GUI said nothing. This surface renders the
// **live** answer (the route probes the host on every read):
//   1. the decision — and when it fell back it says, in words, that this session has no sandbox;
//   2. the runtime  — available or not, with the probe's own name / version / detail;
//   3. the scope    — `covered_scope` copied as-is (no summarising).
// A refusal (when someone has switched the refusal on through the CLI) shows the backend's own
// `reason` and `config_key`, verbatim, so the reader can go and change that key.
//
// Plus one switch: `[executor].interactive_fallback` — "没有沙箱时就不干". It writes through the
// same route the CLI's `executor fallback` uses (`POST /v1/executor/fallback`, which performs the
// CLI's own `update_global_table` write), then re-reads so what is on screen is what the backend
// says now. The sentence beside it states the consequence and promises nothing about being
// sandboxed — turning it on refuses the un-isolated road, it does not create a sandbox.
//
// A FAILED write no longer replaces the whole block with "读不到" (Track G · 下一件, 2026-09-26): the
// three fact lines stay, the failure is stated in place, and the switch stays where it was — clicking
// it again IS the retry. That is the shape `RecoverySection` already uses for "放回"; only a failed
// **read** collapses the block (`if (failed)` below).

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { getIsolationStatus, setExecutorFallback, type IsolationStatus } from "../api";
import { PanelHead } from "./IntegrationsView";
import { Toggle } from "./Toggle";

export function IsolationStatusSection() {
  const { t } = useTranslation();
  const [data, setData] = useState<IsolationStatus | null>(null);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");

  const reload = async () => {
    const snapshot = await getIsolationStatus();
    setData(snapshot);
  };

  // 读失败不该是死路（`g3-merge-checkpoint` §④ 第 2 条）：给一条"再读一次"的路，读到了就回到事实行。
  // 用的是界面里既有的 `common.retry`（与 AssistantProjectUpdates / PdfPreview 同一写法），不新增文案。
  const retryRead = async () => {
    try {
      setData(await getIsolationStatus());
      setFailed(false);
    } catch {
      setFailed(true); // 还是读不到：留在这一屏，按钮也还在
    }
  };

  useEffect(() => {
    let alive = true;
    getIsolationStatus()
      .then((snapshot) => {
        if (alive) setData(snapshot);
      })
      .catch(() => {
        if (alive) setFailed(true);
      });
    return () => {
      alive = false;
    };
  }, []);

  if (failed) {
    return (
      <p className="text-caption text-muted">
        {t("settings.isolationUnreadable")}{" "}
        <button
          type="button"
          className="text-caption"
          onClick={() => {
            void retryRead();
          }}
        >
          {t("common.retry")}
        </button>
      </p>
    );
  }
  if (!data) {
    return <p className="text-caption text-muted">{t("settings.isolationLoading")}</p>;
  }

  const fellBack = Boolean(data.decision?.fell_back);
  const refused = data.refused;
  const runtime = data.runtime;
  const tools = data.sandbox_tools;
  const allowFallback = Boolean(data.interactive_local_fallback_allowed);

  const flip = async (refuseNext: boolean) => {
    setBusy(true);
    setNote(""); // 与 RecoverySection 同形：先清上一条，再动手
    try {
      await setExecutorFallback(!refuseNext); // refuse ON ⇒ allow = false
      await reload();
    } catch {
      // 写失败**不**把事实行整块换成"读不到"：三行事实留在原位、失败在开关下方说清，
      // 开关本身也留在原位（再点一次＝重试）。只有**读**失败才塌整块。
      setNote(t("settings.isolationWriteFailed"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="mt-6">
      <PanelHead level="section" title={t("settings.isolationTitle")} sub={t("settings.isolationSub")} />
      <p className="text-body">
        {fellBack ? t("settings.isolationNoSandbox") : t("settings.isolationSandboxed")}
      </p>
      <p className="text-caption text-muted">
        {t("settings.isolationRuntime")}: {runtime?.name || "—"}
        {runtime?.available ? ` (${runtime.version || "—"})` : ` — ${runtime?.detail || "—"}`}
      </p>
      <p className="text-caption text-muted">
        {t("settings.isolationScope")}: {tools?.covered_scope || "—"}
      </p>
      {refused ? (
        <p className="text-caption text-muted">
          {t("settings.isolationRefused")}: {refused.reason} ({refused.config_key})
        </p>
      ) : null}
      <div className="mt-3 flex items-start justify-between gap-3">
        <div>
          <p className="text-body">{t("settings.isolationRefuseLabel")}</p>
          <p className="text-caption text-muted">{t("settings.isolationRefuseHelp")}</p>
          {/* 写入在飞时说一句（`g3-merge-checkpoint` §④ 第 4 条）：只把开关变灰、不说明在干什么，慢盘上像卡住。 */}
          {busy ? (
            <p className="text-caption text-muted">{t("settings.isolationWriting")}</p>
          ) : null}
        </div>
        <Toggle
          checked={!allowFallback}
          disabled={busy}
          onChange={(refuseNext) => {
            void flip(refuseNext);
          }}
          title={t("settings.isolationRefuseLabel")}
        />
      </div>
      {note ? <p className="text-caption text-muted">{note}</p> : null}
    </section>
  );
}
