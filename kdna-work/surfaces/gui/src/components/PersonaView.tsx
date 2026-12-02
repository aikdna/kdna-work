// PersonaView — the persona detail page (§5, mock parity). Identity header + Enable toggle, About,
// Built-in capabilities (tools), "Connections for full benefit" (manifest `recommends`, core/optional
// + reason + connect state), "New sessions get by default" (persona-default connection toggles), and a
// defaults footer (recommended models / default mode / workspace).
//
// Data: fetches GET /v1/personas/{id} on mount; also fetches /v1/connectors to thread real brand
// colors (Phase 1's `brand_color`) into the badges via visualFor(). Toggling a default connection
// POSTs /v1/personas/{id}/connections and applies the returned `default_connections` (re-read).
// Enabling/disabling POSTs /v1/personas/{id}/enable.

import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  getConnectors,
  getPersonaDetail,
  setPersonaConnection,
  setPersonaEnabled,
  type PersonaDetail,
} from "../api";
import { ConnectorBadge } from "../connectors/ConnectorIcon";
import { fullPersonaName, shortPersonaName } from "../personaScope";
import { PersonaGlyph } from "./personaIcon";
import { Toggle } from "./Toggle";
import { PageShell, PageBack, PageTitle } from "./PageShell";
import { AsyncNote, type AsyncState } from "./AsyncState";
import { indexConnectors, labelFor, visualFor, type ConnectorMap } from "../connectors/visuals";

// Shared section-heading + tag + button utility strings (mock parity).
const SEC_H = "text-caption uppercase tracking-[0.05em] text-faint font-semibold";
const TAG_CORE =
  "text-caption px-t2 py-t1 rounded-pill bg-warnSoft/70 text-warnInk border border-warnInk/15";
const TAG_MCP = "text-caption px-t2 py-t1 rounded border border-line text-faint";
const BTN_ACCENT = "text-caption px-t3 py-t2 rounded-tok bg-accent text-white shrink-0";
const BTN_BORDERED =
  "text-caption px-t3 py-t2 rounded-tok border border-line bg-paper hover:border-lineStrong shrink-0";

export function PersonaView({
  personaId,
  onBack,
  onOpenIntegrations,
}: {
  personaId: string;
  onBack?: () => void;
  onOpenIntegrations?: () => void;
}) {
  const { t } = useTranslation();
  const [detail, setDetail] = useState<PersonaDetail | null>(null);
  const [byName, setByName] = useState<ConnectorMap>({});
  // Detail fetch rides the shared three-piece set: loading first, an honest
  // error with retry on failure — never a bare generic line with no way back.
  const [detailState, setDetailState] = useState<AsyncState>("loading");
  const liveId = useRef(personaId);

  const load = useCallback(() => {
    const id = personaId;
    setDetailState("loading");
    setDetail(null);
    getPersonaDetail(id)
      .then((d) => {
        if (liveId.current !== id) return;
        setDetail(d);
        setDetailState("ready");
      })
      .catch(() => {
        if (liveId.current === id) setDetailState("error");
      });
  }, [personaId]);

  useEffect(() => {
    liveId.current = personaId;
    load();
  }, [personaId, load]);

  useEffect(() => {
    let live = true;
    getConnectors()
      .then((list) => live && setByName(indexConnectors(list)))
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [personaId]);

  const toggleEnabled = async (next: boolean) => {
    setDetail((d) => (d ? { ...d, enabled: next } : d)); // optimistic
    const r = await setPersonaEnabled(personaId, next);
    if (!r.ok) getPersonaDetail(personaId).then(setDetail).catch(() => {});
  };

  const toggleDefault = async (connector: string, next: boolean) => {
    const r = await setPersonaConnection(personaId, connector, next);
    if (r.default_connections) {
      setDetail((d) => (d ? { ...d, default_connections: r.default_connections! } : d));
    } else {
      getPersonaDetail(personaId).then(setDetail).catch(() => {});
    }
  };

  const header = <><PageTitle>{t("persona.headerTitle")}</PageTitle>{onBack && <PageBack label={t("common.back")} onClick={onBack}/>}</>;

  if (detailState !== "ready" || !detail) {
    return (
      <PageShell width="max-w-3xl">{header}
        <div className="p-t12 flex justify-center">
          {detailState === "error" ? (
            <AsyncNote
              kind="error"
              text={t("persona.loadError")}
              onRetry={load}
              testId="persona-detail-error"
            />
          ) : (
            <AsyncNote kind="loading" testId="persona-detail-loading" />
          )}
        </div>
      </PageShell>
    );
  }

  return (
    <PageShell width="max-w-3xl">{header}
      <div className="space-y-6">
        {/* identity + enable */}
        <header className="flex items-start flex-wrap gap-t4">
          <span className="w-12 h-12 rounded-tokcard bg-panel border border-line grid place-items-center text-title">
            <PersonaGlyph icon={detail.icon} size={22} />
          </span>
          <div className="min-w-0">
            <h2 className="text-title font-semibold tracking-tight">
              {fullPersonaName(detail.name, personaId)}
            </h2>
            <p className="text-body text-muted mt-t1">{detail.tagline}</p>
          </div>
          <div className="ml-auto flex items-center gap-2">
            <span className="text-caption text-muted">{detail.enabled ? t("persona.enabled") : t("persona.disabled")}</span>
            <Toggle checked={detail.enabled} onChange={toggleEnabled} title={t("persona.enableTitle")} />
          </div>
        </header>

        {/* about */}
        {detail.description && (
          <section>
            <div className={`${SEC_H} mb-t2`}>{t("persona.about")}</div>
            <p className="text-body leading-relaxed text-ink/90">{detail.description}</p>
          </section>
        )}

        {/* tools */}
        {detail.tools.length > 0 && (
          <section>
            <div className={`${SEC_H} mb-2`}>{t("persona.capabilities")}</div>
            <div className="flex flex-wrap gap-t2">
              {detail.tools.map((t) => (
                <span
                  className="px-2 py-1 rounded-md bg-panel border border-line text-caption font-mono"
                  key={t}
                >
                  {t}
                </span>
              ))}
            </div>
          </section>
        )}

        {/* connections for full benefit (manifest recommends) */}
        {detail.recommends.length > 0 && (
          <section>
            <div className={`${SEC_H} mb-1`}>{t("persona.recommendsTitle")}</div>
            <p className="text-caption text-muted mb-t3">
              {t("persona.recommendsSub", { name: shortPersonaName(detail.name, personaId) })}
            </p>
            <div className="rounded-tokcard border border-line overflow-hidden">
              {detail.recommends.map((r, i) => {
                const isMcp = r.kind === "mcp";
                return (
                  <div
                    className={
                      "flex items-center gap-3 p-3 bg-panel" + (i > 0 ? " border-t border-line" : "")
                    }
                    key={`${r.kind}:${r.ref}`}
                  >
                    <ConnectorBadge connector={visualFor(r.ref, r.kind, byName)} size={32} />
                    <div className="flex-1 min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="text-body font-medium">{labelFor(r.ref, byName)}</span>
                        {isMcp ? (
                          <span className={TAG_MCP}>MCP</span>
                        ) : r.tier === "core" ? (
                          <span className={TAG_CORE}>{t("persona.coreTag")}</span>
                        ) : null}
                      </div>
                      <div className="text-caption text-muted">{r.reason}</div>
                    </div>
                    {r.connected ? (
                      <span className="inline-flex items-center gap-1 text-caption text-ok shrink-0">
                        <span className="w-t2 h-t2 rounded-pill bg-ok" />
                        {t("persona.connected")}
                      </span>
                    ) : (
                      <button
                        className={r.tier === "core" && !isMcp ? BTN_ACCENT : BTN_BORDERED}
                        onClick={onOpenIntegrations}
                      >
                        {isMcp ? t("persona.add") : t("conn.connect")}
                      </button>
                    )}
                  </div>
                );
              })}
            </div>
          </section>
        )}

        {/* persona-default connections (persona → session default) */}
        {detail.default_connections.length > 0 && (
          <section>
            <div className={`${SEC_H} mb-1`}>{t("persona.defaultsTitle")}</div>
            <p className="text-caption text-muted mb-t3">
              {t("persona.defaultsSub", { name: shortPersonaName(detail.name, personaId) })}
            </p>
            <div className="space-y-t2">
              {detail.default_connections.map((c) => (
                <div
                  className={
                    "flex items-center gap-3 p-t3 rounded-tokcard border border-line bg-panel" +
                    (c.connected ? "" : " opacity-50")
                  }
                  key={c.connector}
                >
                  <ConnectorBadge connector={visualFor(c.connector, "connector", byName)} size={32} />
                  <div className="flex-1 text-body font-medium">
                    {labelFor(c.connector, byName)}
                    {!c.connected && (
                      <span className="text-caption text-faint font-normal"> {t("persona.connectToEnable")}</span>
                    )}
                  </div>
                  <Toggle
                    checked={c.enabled}
                    disabled={!c.connected}
                    onChange={(next) => toggleDefault(c.connector, next)}
                    title={c.connected ? t("persona.onByDefault") : t("persona.connectFirst")}
                  />
                </div>
              ))}
            </div>
          </section>
        )}

        {/* defaults footer */}
        <details className="subpage-disclosure"><summary>{t("roster.facts")}</summary><section className="flex flex-wrap gap-x-8 gap-y-2 text-caption">
          {detail.recommended_models.length > 0 && (
            <div>
              <span className="text-faint">{t("persona.modelsLabel")}</span> ·{" "}
              {detail.recommended_models.map((m, i) => (
                <span key={m}>
                  <span className="font-mono">{m}</span>
                  {i < detail.recommended_models.length - 1 ? ", " : ""}
                </span>
              ))}
            </div>
          )}
          {detail.default_permission_mode && (
            <div>
              <span className="text-faint">{t("persona.defaultModeLabel")}</span> · {detail.default_permission_mode}
            </div>
          )}
          {detail.workspace && (
            <div>
              <span className="text-faint">{t("persona.workspaceLabel")}</span> · {detail.workspace}
            </div>
          )}
        </section></details>
      </div>
    </PageShell>
  );
}
