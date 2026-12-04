// The overview owns status details. Its icon remains available even in an empty conversation.
import { useTranslation } from "react-i18next";
import { Icon } from "./Icon";

export function ResidentHead({ hudOpen, onToggleHud, openLabel, closeLabel, controls }: {
  hudOpen: boolean;
  onToggleHud: () => void;
  /** 这颗钮在**别的面**上说的是别的面板（员工面：他那一栏信息）——词由调用方给，组件不写死。 */
  openLabel?: string;
  closeLabel?: string;
  controls?: string;
}) {
  const { t } = useTranslation();
  const open = openLabel ?? t("hud.open");
  const close = closeLabel ?? t("hud.closeHint");
  return <div className="session-facts" data-testid="resident-head" onPointerDown={e => e.stopPropagation()}>
    <button className="session-action-btn" data-testid="hud-toggle"
      aria-label={hudOpen ? close : open}
      title={hudOpen ? close : open}
      aria-expanded={hudOpen} aria-controls={controls} onClick={event=>{event.currentTarget.focus({preventScroll:true});onToggleHud();}}>
      <Icon name="list" size={18}/>
    </button>
  </div>;
}
