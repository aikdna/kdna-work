import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { wallRescue, wallRescueAssets, wallRescueExport, wallRescueDelete, type RescueAsset, type WallStatus } from "../api";
import { AccountSignIn } from "./AccountSignIn";
import { WorkWelcome } from "./WorkWelcome";
import "./WorkWelcome.css";

function assetKey(asset: RescueAsset): string {
  return JSON.stringify([asset.asset_id, asset.version ?? null]);
}

type ExportFeedback = { state: "pending" | "failed" } | { state: "requested"; filename: string };

export function LoginWall({
  onEntered,
  onRescueEntered,
  onSkipLocal,
  cloudSignInEnabled = true,
  phonePairingEnabled = true,
}: {
  onEntered: (status: WallStatus, destination?: "phone") => void;
  onRescueEntered?: () => void;
  onSkipLocal?: () => void;
  cloudSignInEnabled?: boolean;
  phonePairingEnabled?: boolean;
}) {
  const { t } = useTranslation();
  const [rescue, setRescue] = useState(false);
  const [assets, setAssets] = useState<RescueAsset[]>([]);
  const [assetState, setAssetState] = useState<"idle" | "loading" | "loaded" | "error">("idle");
  const [error, setError] = useState("");
  const [deleteKey, setDeleteKey] = useState("");
  const [removingAsset, setRemovingAsset] = useState(false);
  const [exports, setExports] = useState<Record<string, ExportFeedback>>({});
  const connectPhone = useRef(false);
  const active = useRef(true);
  const assetRead = useRef(0);
  const rescueVisit = useRef(0);
  useEffect(() => {
    active.current = true;
    return () => { active.current = false; ++assetRead.current; };
  }, []);
  const loadAssets = async () => {
    const request = ++assetRead.current;
    setAssetState("loading"); setError("");
    const out = await wallRescueAssets().catch(() => null);
    if (!active.current || request !== assetRead.current) return;
    if (out?.ok && Array.isArray(out.assets)) { setAssets(out.assets); setAssetState("loaded"); }
    else { setAssetState("error"); setError(t("wall.rescueFailed")); }
  };
  const removeAsset = async (asset: RescueAsset) => {
    if (removingAsset) return;
    setRemovingAsset(true);
    setError("");
    const out = await wallRescueDelete(asset.asset_id, asset.version).catch(() => null);
    if (!active.current) return;
    setRemovingAsset(false);
    if (!out?.ok) {
      setError(t(out?.code === "KDNA_PROTECTION_UNINSTALL_REFUSED" ? "wall.protectedDeleteRefused" : "wall.rescueFailed"));
      return;
    }
    const removed = assetKey(asset);
    setDeleteKey("");
    setAssets(previous => previous.filter(row => assetKey(row) !== removed));
    await loadAssets();
  };
  const exportAsset = async (asset: RescueAsset) => {
    const key = assetKey(asset);
    if (exports[key]?.state === "pending") return;
    const visit = rescueVisit.current;
    const report = (feedback: ExportFeedback) => {
      if (active.current && visit === rescueVisit.current) {
        setExports(previous => ({ ...previous, [key]: feedback }));
      }
    };
    report({ state: "pending" });
    try {
      const filename = await wallRescueExport(asset);
      report({ state: "requested", filename });
    } catch {
      report({ state: "failed" });
    }
  };
  const openLocalAssets = async () => {
    const out = await wallRescue().catch(() => null);
    if (!active.current) return;
    if (!out) { setError(t("wall.rescueFailed")); return; }
    onRescueEntered?.();
    setRescue(true);
    await loadAssets();
  };
  return <main className="wall-shell" data-tauri-drag-region data-testid="login-wall">
    <div className="wall-card">
      {!rescue && <AccountSignIn recoverExistingSession cloudSignInEnabled={cloudSignInEnabled}
        onDialogClosed={() => { connectPhone.current = false; }}
        onSignedIn={status => {
          if (connectPhone.current) onEntered(status, "phone");
          else onEntered(status);
        }} renderEntry={onChoose => (
        <WorkWelcome
          onChoose={mode => {
            connectPhone.current = false;
            onChoose(mode);
          }}
          onConnectPhone={phonePairingEnabled ? () => {
            connectPhone.current = true;
            onChoose("login");
          } : undefined}
          onRescue={() => void openLocalAssets()}
          onSkipLocal={onSkipLocal}
          cloudSignInEnabled={cloudSignInEnabled}
        />
      )} />}
      {rescue && <div className="wall-rescue-assets">
        <header>
          <h1 className="wall-title">{t("wall.rescueTitle")}</h1>
          <p className="wall-sub">{t("wall.rescueNote")}</p>
        </header>
        {assetState === "loading" && <p role="status">{t("wall.assetsLoading")}</p>}
        {assetState === "loaded" && assets.length === 0 && <p>{t("wall.noAssets")}</p>}
        {assets.map(asset => {
          const key = assetKey(asset);
          const feedback = exports[key];
          return <article key={key}>
            <strong>{asset.title || asset.asset_id}</strong><span>{asset.version}</span>
            <div>
              <button disabled={feedback?.state === "pending"} onClick={() => { void exportAsset(asset); }}>{t("wall.exportAsset")}</button>
              <button disabled={removingAsset} onClick={() => setDeleteKey(key)}>{t("wall.deleteAsset")}</button>
            </div>
            {feedback?.state === "pending" && <p className="wall-note" role="status">{t("wall.exportPreparing")}</p>}
            {feedback?.state === "requested" && <p className="wall-note break-all" role="status">{t("wall.exportRequested", { filename: feedback.filename })}</p>}
            {feedback?.state === "failed" && <p className="wall-error" role="alert">{t("wall.exportFailed")}</p>}
            {deleteKey === key && <div role="alert">
              <p>{asset.version ? t("wall.deleteVersionConfirm", { version: asset.version }) : t("wall.deleteConfirm")}</p>
              <button disabled={removingAsset} onClick={() => { void removeAsset(asset); }}>{t("wall.confirmDelete")}</button>
              <button disabled={removingAsset} onClick={() => { setDeleteKey(""); setError(""); }}>{t("wall.keepAsset")}</button>
            </div>}
          </article>;
        })}
        {assetState === "error" && <button onClick={() => { void loadAssets(); }}>{t("wall.retryAssets")}</button>}
        <button className="wall-cta" disabled={removingAsset} onClick={() => {
          ++assetRead.current;
          ++rescueVisit.current;
          setExports({});
          setDeleteKey("");
          setRescue(false);
          setError("");
        }}>{t("wall.retryLogin")}</button>
      </div>}
      {error && <p role="alert" className="wall-error">{error}</p>}
    </div>
  </main>;
}
