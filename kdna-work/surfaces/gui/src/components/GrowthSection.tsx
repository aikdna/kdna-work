// GrowthSection — Settings ▸ 通用: 背景复盘这一路现在是什么状态（Track G · G4）.
//
// Why it exists: the loop, its gates and its proposals have existed since 阶段 12 — `GET /v1/growth`
// and `kdna-work-home growth status` both read them — but **no GUI surface consumed that payload**,
// so in the app a person could not tell whether background reflection was on, what was stopping it
// (a running/parked session, the usage ceiling), how full the two bounded memory files are, or how
// many parked ideas are waiting. This block renders those facts, read-only, from the existing route.
//
// Plus one switch: 开/关 (G4, 指挥裁决 2026-09-26 · A 限幅版). It posts `{enabled}` to `POST
// /v1/growth`, which performs the CLI's own `update_global_table("growth", …)` write, then re-reads
// so the line above is what the backend says now. **节拍与模型不在这里**——它们直接决定后台花多少
// 预算，属待 Owner 裁的 O-4，路由也会拒绝它们。Also not here: the store's own file paths (they are
// not on this surface) and the proposal cap number (the payload does not carry it — writing "50"
// would be a guess).
//
// A FAILED write no longer replaces the whole block with "读不到" (Track G · 下一件, 2026-09-26): the
// facts stay, the failure is stated in place, and the switch stays operable — clicking it again IS the
// retry. Same shape `RecoverySection` uses for "放回"; only a failed **read** collapses the block.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { getGrowthStatus, setGrowthEnabled, type GrowthStatus } from "../api";
import { PanelHead } from "./IntegrationsView";
import { Toggle } from "./Toggle";

export function GrowthSection() {
  const { t } = useTranslation();
  const [data, setData] = useState<GrowthStatus | null>(null);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");

  const reload = async () => {
    setData(await getGrowthStatus());
  };

  useEffect(() => {
    let alive = true;
    getGrowthStatus()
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

  // 读失败不该是死路（`g3-merge-checkpoint` §④ 第 2 条，同一形状三个面都有）：给一条"再读一次"的路。
  // 用界面里既有的 `common.retry`（与 AssistantProjectUpdates / PdfPreview 同一写法），不新增文案。
  const retryRead = async () => {
    try {
      setData(await getGrowthStatus());
      setFailed(false);
    } catch {
      setFailed(true); // 还是读不到：留在这一屏，按钮也还在
    }
  };

  if (failed) {
    return (
      <p className="text-caption text-muted">
        {t("settings.growthUnreadable")}{" "}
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
    return <p className="text-caption text-muted">{t("settings.growthLoading")}</p>;
  }

  const reflection = data.reflection ?? {};
  const gates = data.reflection_gates ?? {};
  const proposals = data.proposals ?? [];
  const memoryFiles = data.bounded_memory?.files ?? [];
  const skips = Object.keys(gates.last_skips ?? {}).length;
  // 观测到的真实形状（2026-09-26 跑 `manager.growth_status()`）：节拍在 `reflection.config` 下，
  // 顶层**没有** `every_n_turns`；顶层只有 `model`。这里以 `config` 为准，顶层字段仅作兼容回退。
  const cadence = reflection.config?.every_n_turns ?? reflection.every_n_turns;

  const flip = async (enabled: boolean) => {
    setBusy(true);
    setNote(""); // 与 RecoverySection 同形：先清上一条，再动手
    try {
      await setGrowthEnabled(enabled);
      await reload();
    } catch {
      // 写失败**不**把事实行整块换成"读不到"：上面几行留在原位、失败在开关下方说清，
      // 开关本身也留在原位（再点一次＝重试）。只有**读**失败才塌整块。
      setNote(t("settings.growthWriteFailed"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="mt-6">
      <PanelHead level="section" title={t("settings.growthTitle")} sub={t("settings.growthSub")} />
      <p className="text-body">
        {t("settings.growthReflection")}:{" "}
        {reflection.enabled ? t("settings.growthOn") : t("settings.growthOff")}
        {cadence ? ` · ${t("settings.growthCadence")} ${cadence}` : ""}
        {reflection.model ? ` · ${reflection.model}` : ""}
      </p>
      <p className="text-caption text-muted">
        {t("settings.growthGates")}: {t("settings.growthGateRunning")}
        {" · "}
        {t("settings.growthGateParked")}
        {gates.budget_blocked ? ` · ${t("settings.growthGateBudget")}` : ""}
      </p>
      {skips > 0 ? (
        <p className="text-caption text-muted">
          {t("settings.growthSkips", { count: skips })}
        </p>
      ) : null}
      <p className="text-caption text-muted">
        {t("settings.growthMemory")}:{" "}
        {memoryFiles.length === 0
          ? t("settings.growthNone")
          : memoryFiles
              .map(
                (file) =>
                  `${file.title || file.kind || "—"} ${file.entries ?? 0}/${file.char_limit ?? 0}` +
                  (file.full ? ` (${t("settings.growthFull")})` : ""),
              )
              .join(" · ")}
      </p>
      <p className="text-caption text-muted">
        {t("settings.growthProposals", { count: proposals.length })} —{" "}
        {t("settings.growthProposalsInert")}
      </p>
      <div className="mt-3 flex items-start justify-between gap-3">
        <div>
          <p className="text-body">{t("settings.growthSwitchLabel")}</p>
          <p className="text-caption text-muted">{t("settings.growthSwitchHelp")}</p>
          {/* 写入在飞时说一句（`g3-merge-checkpoint` §④ 第 4 条）：只把开关变灰、不说明在干什么，慢盘上像卡住。 */}
          {busy ? (
            <p className="text-caption text-muted">{t("settings.growthWriting")}</p>
          ) : null}
        </div>
        <Toggle
          checked={Boolean(reflection.enabled)}
          disabled={busy}
          onChange={(next) => {
            void flip(next);
          }}
          title={t("settings.growthSwitchLabel")}
        />
      </div>
      {note ? <p className="text-caption text-muted">{note}</p> : null}
    </section>
  );
}
