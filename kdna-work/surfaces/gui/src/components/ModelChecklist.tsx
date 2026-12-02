import { useState } from "react";
import { useTranslation } from "react-i18next";
import {
  addModel,
  getSettings,
  removeModel,
  setDefaultModel,
  type DiscoveredProviderModel,
} from "../api";
import { announceModelsChanged } from "../modelEvents";

// Cloud-account providers dispatch by a family segment baked into the model id
// (`bedrock:claude/…`, `vertex:openweight/…`). The add-model row shows a dropdown so
// users pick the family instead of memorizing the prefix; curated matrix ids already
// carry theirs. Labels are locale keys (resolved at render time via t()).
const MODEL_FAMILIES: Record<string, { value: string; labelKey: string }[]> = {
  bedrock: [
    { value: "claude", labelKey: "models.familyClaude" },
    { value: "other", labelKey: "models.familyOther" },
  ],
  vertex: [
    { value: "gemini", labelKey: "models.familyGemini" },
    { value: "claude", labelKey: "models.familyClaude" },
    { value: "openweight", labelKey: "models.familyOpenWeight" },
  ],
};

// One provider's models as a checklist: tick = shown in the composer's model picker (the
// curated list), the black "default" badge marks the model new sessions use, and hovering any
// other row reveals "Make default". A free-type row below adds models by hand, so brand-new
// releases work without an app update. Shared by Onboarding and Manage → Configure Models.
export function ModelChecklist({
  provider,
  knownProviders,
  suggested,
  curated,
  defaultModel,
  labels,
  discoveredMeta,
  onChanged,
}: {
  provider: string; // decides the id prefix; OpenAI models stay bare
  knownProviders: string[]; // all provider names, to parse prefixes in curated ids
  suggested: string[]; // bare model names suggested by the provider
  curated: string[]; // the full curated list (all providers, full ids)
  defaultModel: string;
  labels?: Record<string, string>; // curated display names (full id → label); raw id when absent
  discoveredMeta?: Record<string, DiscoveredProviderModel>;
  onChanged: (next: { models: string[]; model: string }) => void;
}) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState("");
  const families = MODEL_FAMILIES[provider];
  const [family, setFamily] = useState(families?.[0]?.value || "");

  const provOf = (id: string) => {
    const i = id.indexOf(":");
    return i > 0 && knownProviders.includes(id.slice(0, i)) ? id.slice(0, i) : "openai";
  };
  const prefixed = (m: string) => (provider === "openai" || provOf(m) !== "openai" ? m : `${provider}:${m}`);
  const bare = (id: string) => (id.startsWith(`${provider}:`) ? id.slice(provider.length + 1) : id);
  const formatCtx = (tokens?: number): string | null => {
    if (!tokens || !Number.isFinite(tokens) || tokens <= 0) return null;
    if (tokens >= 1_000_000) return `${(tokens / 1_000_000).toFixed(tokens % 1_000_000 === 0 ? 0 : 1)}M`;
    return `${Math.round(tokens / 1000)}K`;
  };

  const rows = [
    ...suggested.map(prefixed),
    ...curated.filter((id) => provOf(id) === provider),
  ].filter((id, i, a) => a.indexOf(id) === i);

  const checked = (id: string) => curated.includes(id);
  const notifyModels = () => {
    if (typeof announceModelsChanged === "function") announceModelsChanged();
  };
  const refresh = async () => {
    const s = await getSettings();
    onChanged({ models: s.models, model: s.model });
    notifyModels();
  };

  const tick = async (id: string, on: boolean) => {
    const res = on ? await addModel(id) : await removeModel(id);
    if (res.ok) {
      onChanged({ models: res.models, model: res.model });
      notifyModels();
    }
  };
  const makeDefault = async (id: string) => {
    if (!checked(id)) await addModel(id); // defaulting an unticked row ticks it too
    await setDefaultModel(id);
    await refresh();
  };
  const add = async () => {
    let typed = draft.trim();
    if (!typed) return;
    // Fold the family choice into the id unless the user already typed one.
    if (families && !families.some((f) => typed.startsWith(`${f.value}/`))) {
      typed = `${family}/${typed}`;
    }
    const res = await addModel(prefixed(typed));
    if (res.ok) {
      setDraft("");
      onChanged({ models: res.models, model: res.model });
      notifyModels();
    }
  };

  return (
    <div className="mlist">
      {rows.map((id) => {
        const isDefault = id === defaultModel;
        const meta = discoveredMeta?.[id] || discoveredMeta?.[bare(id)];
        const ctxLabel = formatCtx(meta?.context_window);
        return (
          <div className={"mlist-row" + (checked(id) ? "" : " off")} key={id}>
            <label className="mlist-main">
              <input
                type="checkbox"
                checked={checked(id)}
                disabled={isDefault}
                title={isDefault ? t("models.defaultLocked") : undefined}
                onChange={(e) => tick(id, e.target.checked)}
              />
              <span className="mlist-name" title={id}>
                {labels?.[id] || meta?.label || bare(id)}
              </span>
              {ctxLabel && (
                <span className="aik-badge aik-badge-neutral shrink-0">{ctxLabel}</span>
              )}
              {meta?.reasoning && (
                <span className="aik-badge aik-badge-accent shrink-0">{t("models.reasoningTag")}</span>
              )}
            </label>
            {isDefault ? (
              <span className="mlist-default">{t("models.default")}</span>
            ) : (
              <button className="mlist-make" onClick={() => makeDefault(id)}>
                {t("models.makeDefault")}
              </button>
            )}
          </div>
        );
      })}
      <div className="mlist-add">
        {families && (
          <select
            value={family}
            onChange={(e) => setFamily(e.target.value)}
            aria-label={t("models.familyAria")}
            data-testid="mlist-family"
          >
            {families.map((f) => (
              <option key={f.value} value={f.value}>
                {t(f.labelKey)}
              </option>
            ))}
          </select>
        )}
        <input
          placeholder={t("models.addPlaceholder")}
          value={draft}
          spellCheck={false}
          autoComplete="off"
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && add()}
        />
        <button className="btn-primary sm" onClick={add} disabled={!draft.trim()}>
          {t("common.add")}
        </button>
      </div>
    </div>
  );
}
