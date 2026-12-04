import { useLayoutEffect, useMemo, useRef, type KeyboardEvent } from "react";
import { useTranslation } from "react-i18next";
import { Icon } from "./Icon";
import { LineIllustration, type LineIllustrationName } from "./LineIllustration";
import { getJourneyCopy } from "../locales/kdnaJourney";
import { getJourneyUi } from "../locales/kdnaJourneyUi";
import { buildJourneyDocument, type JourneyAnswers } from "./KdnaJourneyModel";
import type { JourneyPreviewController } from "./KdnaJourneyPreview";
import type { StudioDocument } from "./KdnaStudioTypes";
import fileMark from "../assets/icons/files/file-kdna.svg";
import "./KdnaJourney.css";

type Choice = { id: string; label: string; detail: string };

function Choices({ items, value, onChange, label }: { items: readonly Choice[]; value: string; onChange: (id: string) => void; label: string }) {
  return <div className="kdna-journey-choices" role="group" aria-label={label}>
    {items.map((item, index) => <button type="button" key={item.id} aria-pressed={value === item.id}
      className={"kdna-journey-choice" + (value === item.id ? " is-selected" : "")}
      onClick={() => onChange(item.id)} data-testid={"journey-choice-" + item.id}>
      <span className="kdna-journey-choice-number" aria-hidden="true">{String(index + 1).padStart(2, "0")}</span>
      <span><strong>{item.label}</strong><small>{item.detail}</small></span>
      <span className="kdna-journey-choice-state" aria-hidden="true"><Icon name="chevronRight" size={15}/></span>
    </button>)}
  </div>;
}

export function KdnaJourney({ controller, onClose, onOpen, onSavePersonal }: {
  controller: JourneyPreviewController; onClose: () => void; onOpen: (document: StudioDocument, edit: boolean) => void;
  onSavePersonal?: (document: StudioDocument) => void;
}) {
  const { t, i18n } = useTranslation();
  const copy = getJourneyCopy(i18n.language);
  const ui = getJourneyUi(i18n.language);
  const { state, update } = controller;
  const step = Math.min(8, Math.max(0, state.step));
  const answers = state.answers;
  const heading = useRef<HTMLHeadingElement>(null);
  const body = useRef<HTMLDivElement>(null);
  const source = copy.steps[step];
  const candidate = useMemo(() => buildJourneyDocument(answers, i18n.language, {
    id: state.documentId || "journey-preview", version: "0.1", updated: "",
  }), [answers, i18n.language, state.documentId]);
  const gift = state.documents[0] || candidate;
  const previewIssue = candidate.issues.find(issue => issue.id === ["", "first", "ambiguity", "directions", "presentation", "disagreement", "directions", "principle"][step])
    || (step === 6 ? candidate.issues[0] : undefined);

  useLayoutEffect(() => { body.current?.scrollTo({ top: 0 }); heading.current?.focus({ preventScroll: true }); }, [step]);

  const answer = <K extends keyof JourneyAnswers>(key: K, value: JourneyAnswers[K]) => {
    update(previous => ({ ...previous, status: "progress", answers: { ...previous.answers, [key]: value } }));
  };
  const later = () => {
    update(previous => ({ ...previous, status: previous.status === "complete" ? "complete" : "deferred" }));
    onClose();
  };
  const next = () => {
    if (step < 7) { update(previous => ({ ...previous, status: "progress", step: previous.step + 1 })); return; }
    const id = state.documentId || "personal-" + crypto.randomUUID();
    const revisions = state.documents.map((document) => Number(/^0\.(\d{1,6})$/.exec(document.version)?.[1] || 0));
    const version = `0.${Math.max(0, ...revisions) + 1}`;
    const document = buildJourneyDocument(answers, i18n.language, { id, version, updated: new Date().toISOString() });
    update(previous => ({
      ...previous, status: "complete", step: 8, documentId: id,
      documents: [document, ...previous.documents],
    }), { preserveOnFailure: state.documents.length > 0 });
  };
  const valid = [
    Boolean(answers.scope && (answers.scope !== "other" || answers.customScope.trim())),
    Boolean(answers.first), Boolean(answers.ambiguity), answers.directions !== null || answers.flexibleDirections,
    Boolean(answers.presentation && (answers.presentation !== "other" || answers.ownPresentation.trim())),
    Boolean(answers.disagreement),
    Boolean(answers.exception && (answers.exception !== "other" || answers.ownException.trim())),
    Boolean(answers.principle.trim()), true,
  ][step];

  const keydown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") { event.stopPropagation(); event.preventDefault(); later(); }
  };

  const textField = (label: string, value: string, placeholder: string, key: "customScope" | "ownPresentation" | "ownException" | "principle", multiline = false) =>
    <label className="kdna-journey-field"><span>{label}</span>{multiline
      ? <textarea value={value} placeholder={placeholder} maxLength={1000} onChange={event => answer(key, event.target.value)} data-testid={"journey-input-" + key}/>
      : <input value={value} placeholder={placeholder} maxLength={300} onChange={event => answer(key, event.target.value)} data-testid={"journey-input-" + key}/>}
    </label>;

  return <div className={"kdna-journey" + (step === 8 ? " is-gift" : "")} role="region" aria-labelledby="kdna-journey-heading"
    onKeyDown={keydown} data-testid="kdna-journey" data-step={step + 1}>
    <header className="kdna-journey-header">
      <div className="kdna-journey-identity"><span className="kdna-journey-file-mark" aria-hidden="true" style={{maskImage:`url("${fileMark}")`,WebkitMaskImage:`url("${fileMark}")`}}/><span>{ui.identity}</span><small>{ui.previewBadge}</small></div>
      <button type="button" className="kdna-journey-quiet" onClick={later} data-testid="journey-later">{step === 8 ? ui.giftHome : ui.later}<Icon name="x" size={16}/></button>
    </header>
    <div className="kdna-journey-body" ref={body}>
      {step < 8 ? <div className="kdna-journey-scene" key={step}>
        <div className="kdna-journey-introduction">
          <p className="kdna-journey-chapter"><span/><span className="kdna-journey-chapter-name">{source.eyebrow}</span></p>
          <h1 id="kdna-journey-heading" ref={heading} tabIndex={-1}>{source.title}</h1>
          <p className="kdna-journey-description">{source.description}</p>
          <LineIllustration name={source.illustration as LineIllustrationName} className={"kdna-journey-illustration" + (valid ? " is-answered" : "")}/>
        </div>
        <div className="kdna-journey-interaction">
          {step === 0 && <><Choices items={copy.scopes} value={answers.scope} onChange={value => answer("scope", value)} label={source.title}/>
            {answers.scope === "other" && textField(ui.ownScope, answers.customScope, ui.ownScopeHint, "customScope")}</>}
          {step === 1 && <Choices items={copy.firsts} value={answers.first} onChange={value => answer("first", value)} label={source.title}/>}
          {step === 2 && <Choices items={copy.ambiguities} value={answers.ambiguity} onChange={value => answer("ambiguity", value)} label={source.title}/>}
          {step === 3 && <div className="kdna-journey-range-scene">
            <div className="kdna-journey-range-number"><span>{answers.flexibleDirections ? "—" : answers.directions ?? "?"}</span><small>{ui.directionUnit}</small></div>
            <p>{ui.directionHint}</p>
            <label className="kdna-journey-range"><span className="sr-only">{ui.directions}</span>
              <input type="range" min={1} max={3} step={1} value={answers.directions ?? 2} aria-valuetext={answers.directions === null ? ui.directionHint : String(answers.directions)}
                onChange={event => update(previous => ({ ...previous, status: "progress", answers: { ...previous.answers, directions: Number(event.target.value), flexibleDirections: false } }))}/>
            </label>
            <div className="kdna-journey-range-stops">{[1, 2, 3].map(count => <button key={count} type="button" aria-pressed={answers.directions === count && !answers.flexibleDirections}
              onClick={() => update(previous => ({ ...previous, status: "progress", answers: { ...previous.answers, directions: count, flexibleDirections: false } }))}>{count}</button>)}</div>
            <button type="button" className={"kdna-journey-flexible" + (answers.flexibleDirections ? " is-selected" : "")} aria-pressed={answers.flexibleDirections}
              onClick={() => update(previous => ({ ...previous, status: "progress", answers: { ...previous.answers, directions: null, flexibleDirections: true } }))}>{ui.flexible}</button>
          </div>}
          {step === 4 && <><p className="kdna-journey-material-label">{ui.exampleMaterial}</p><Choices items={copy.presentations} value={answers.presentation} onChange={value => answer("presentation", value)} label={source.title}/>
            {answers.presentation === "other" && textField(ui.ownStyle, answers.ownPresentation, ui.ownStyleHint, "ownPresentation", true)}</>}
          {step === 5 && <Choices items={copy.disagreements} value={answers.disagreement} onChange={value => answer("disagreement", value)} label={source.title}/>}
          {step === 6 && <><Choices items={copy.exceptions} value={answers.exception} onChange={value => answer("exception", value)} label={source.title}/>
            {answers.exception === "other" && textField(ui.ownException, answers.ownException, ui.ownExceptionHint, "ownException", true)}</>}
          {step === 7 && <div className="kdna-journey-personal-words">{textField(ui.principle, answers.principle, ui.principleHint, "principle", true)}<p>{ui.optional}</p></div>}
          {previewIssue && <div className="kdna-journey-forming" aria-live="polite"><span>{ui.forming}</span><p>{step === 6 ? previewIssue.conditions : previewIssue.judgment}</p></div>}
        </div>
      </div> : <div className="kdna-journey-gift-scene">
        <div className="kdna-journey-gift-intro"><p className="kdna-journey-chapter"><span/>{ui.giftLabel}</p>
          <h1 id="kdna-journey-heading" ref={heading} tabIndex={-1}>{ui.giftTitle.split("\n").map((line, index) => <span key={line}>{index > 0 && <br/>}{line}</span>)}</h1>
          <p className="kdna-journey-description">{gift.issues.length ? ui.giftBody : ui.giftEmpty}</p>
          <LineIllustration name="portable-judgment" className="kdna-journey-illustration"/>
        </div>
        <div className="kdna-journey-gift"><div className="kdna-journey-gift-mark"><span className="kdna-journey-file-mark" aria-hidden="true" style={{maskImage:`url("${fileMark}")`,WebkitMaskImage:`url("${fileMark}")`}}/></div>
          <p className="kdna-journey-gift-version">{t("kdnaLibrary.version", { version: gift.version })}</p><h2>{gift.title}</h2>
          <p className="kdna-journey-gift-scope">{gift.domain}</p>
          <div className="kdna-journey-gift-excerpt">{gift.issues.slice(0, 3).map(issue => <p key={issue.id}>{issue.judgment}</p>)}</div>
          <div className="kdna-journey-gift-meta"><span>{gift.issues.length} {ui.giftCount}</span><span>{gift.personalSave ? `${ui.personalSaved} · v${gift.personalSave.version}` : ui.previewBadge}</span></div>
        </div>
      </div>}
    </div>
    <footer className="kdna-journey-footer">
      {step < 8 ? <><div className="kdna-journey-progress" aria-label={ui.stepLabel}><span>{String(step + 1).padStart(2, "0")}<i>/ 09</i></span><div aria-hidden="true">{Array.from({ length: 9 }, (_, index) => <span className={index <= step ? "is-current" : ""} key={index}/>)}</div></div>
        {controller.storageError === "save" && <span className="kdna-journey-storage" role="status">{ui.saveError}</span>}
        <div className="kdna-journey-footer-actions">{step > 0 && <button type="button" className="kdna-journey-quiet" onClick={() => update(previous => ({ ...previous, step: previous.step - 1 }))}><Icon name="arrowLeft" size={15}/>{ui.back}</button>}
          <button type="button" className="kdna-journey-quiet kdna-journey-skip" onClick={next}>{ui.skip}</button>
          <button type="button" className="kdna-journey-primary" disabled={!valid} onClick={next} data-testid="journey-next">{step === 7 ? ui.reveal : ui.next}<Icon name="chevronRight" size={16}/></button>
        </div></> : <><div className="kdna-journey-storage"><span>{controller.storageError ? ui.saveError : gift.personalSave ? `${ui.personalSaved} · v${gift.personalSave.version}` : controller.persistence === "account" ? ui.giftAccount : ui.giftWindow}</span><small>{ui.integration}</small></div>
        <div className="kdna-journey-footer-actions"><button type="button" className="kdna-journey-quiet" onClick={() => onOpen(gift, true)}><Icon name="pencil" size={16}/>{ui.giftEdit}</button>
          <button type="button" className="kdna-journey-quiet" onClick={() => onOpen(gift, false)} data-testid="journey-open-gift">{ui.giftOpen}<Icon name="chevronRight" size={16}/></button>
          {onSavePersonal && gift.issues.length > 0 && <button type="button" className="kdna-journey-primary" onClick={() => onSavePersonal(gift)} data-testid="journey-save-personal">{gift.personalSave ? ui.revisePersonal : ui.savePersonal}<Icon name="chevronRight" size={16}/></button>}</div></>}
    </footer>
  </div>;
}
