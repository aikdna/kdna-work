import { useState } from "react";
import { useTranslation } from "react-i18next";
import { type CloudStatus, type Connector } from "../../api";
import { ConnectorBadge } from "../../connectors/ConnectorIcon";
import { AddConnectionModal } from "./AddConnectionModal";
import { FOOT, GRP, GRP_H, PILL_ACCENT, ROW, TAG_QUIET } from "./ui";

// Pre-connect detail page (UX-DECISIONS §38): what a connector is for and what
// access it gets, BEFORE any credentials exist. About paragraph, honest Access
// bullets, and the tool list behind a collapsed disclosure (advanced-reader
// detail — no enable/disable pre-connect; that lever lives on the connected
// page). Connect opens the same add-connection modal as the list's pill.

export function AvailableDetail({
  c,
  cloud,
  onChanged,
}: {
  c: Connector;
  cloud: CloudStatus | null;
  onChanged: () => void;
}) {
  const { t } = useTranslation();
  const [connecting, setConnecting] = useState(false);
  const [showTools, setShowTools] = useState(false);
  const tools = c.tools || [];

  return (
    <div data-testid="available-detail">
      <div className="flex items-center gap-3.5 mb-5">
        <ConnectorBadge connector={c} size={44} title={c.title} />
        <div className="min-w-0 flex-1">
          <h2 className="text-title font-semibold tracking-tight leading-tight">{c.title}</h2>
          <div className="text-caption text-muted">
            {t(`conn.desc.${c.name}`, { defaultValue: c.blurb })}
          </div>
        </div>
        <button
          className={PILL_ACCENT}
          data-testid="available-connect"
          onClick={event => {event.currentTarget.focus({preventScroll:true});setConnecting(true);}}
        >
          {t("conn.connect")}
        </button>
      </div>

      {c.about && <p className="text-body text-ink/90 leading-relaxed mb-1 px-0.5">{c.about}</p>}

      {(c.access?.length ?? 0) > 0 && (
        <>
          <div className={GRP_H}>{t("connDetail.availableAccess")}</div>
          <div className={GRP} data-testid="available-access">
            {c.access!.map((line) => (
              <div key={line} className={ROW + " !min-h-[36px] !py-2 text-body"}>
                {line}
              </div>
            ))}
          </div>
          <div className={FOOT}>
            {t("connDetail.availableKeysFoot")}
          </div>
        </>
      )}

      {tools.length > 0 && (
        <>
          <div className={GRP_H}>{t("connDetail.availableTools")}</div>
          <div className={GRP}>
            <button
              className={ROW + " w-full text-left hover:bg-paper/60 text-body"}
              data-testid="available-tools-toggle"
              onClick={() => setShowTools((v) => !v)}
            >
              <span className="min-w-0 flex-1 text-muted">
                {t("connDetail.availableToolsCount", { count: tools.length })}
              </span>
              <span className="text-faint text-caption shrink-0">
                {showTools ? t("connDetail.hide") : t("connDetail.view")}
              </span>
            </button>
            {showTools &&
              tools.map((tool) => (
                <div key={tool.name} className={ROW + " !min-h-[38px]"}>
                  <span className="min-w-0 flex-1">
                    <span className="text-body">{tool.label}</span>
                    <span className="block text-caption text-muted">{tool.description}</span>
                  </span>
                  {tool.kind !== "read" && <span className={TAG_QUIET}>{t("connDetail.asksFirst")}</span>}
                </div>
              ))}
          </div>
        </>
      )}

      {connecting && (
        <AddConnectionModal
          c={c}
          cloud={cloud}
          onClose={() => setConnecting(false)}
          onChanged={onChanged}
        />
      )}
    </div>
  );
}
