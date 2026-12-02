import type { CSSProperties } from "react";
import projectCollaboration from "../assets/illustrations/line/project-collaboration.png";

import taskStart from "../assets/illustrations/line/task-start.png";
import goalPath from "../assets/illustrations/line/goal-path.png";
import automationRhythm from "../assets/illustrations/line/automation-rhythm.png";
import employeeTeam from "../assets/illustrations/line/employee-team.png";
import judgmentCoCreate from "../assets/illustrations/line/judgment-co-create.png";
import judgmentLibrary from "../assets/illustrations/line/judgment-library.png";
import judgmentReading from "../assets/illustrations/line/judgment-reading.png";
import judgmentSelection from "../assets/illustrations/line/judgment-selection.png";
import carefulRevision from "../assets/illustrations/line/careful-revision.png";
import materialDistillation from "../assets/illustrations/line/material-distillation.png";
import voiceAndTone from "../assets/illustrations/line/voice-and-tone.png";
import helpDialogue from "../assets/illustrations/line/help-dialogue.png";
import interviewNotes from "../assets/illustrations/line/interview-notes.png";
import portableJudgment from "../assets/illustrations/line/portable-judgment.png";
import judgmentRevision from "../assets/illustrations/line/judgment-revision.png";
import connectedTools from "../assets/illustrations/line/connected-tools.png";

const illustrations = {
  "task-start": taskStart,
  "goal-path": goalPath,
  "automation-rhythm": automationRhythm,
  "employee-team": employeeTeam,
  "project-collaboration": projectCollaboration,
  "judgment-co-create": judgmentCoCreate,
  "judgment-library": judgmentLibrary,
  "judgment-reading": judgmentReading,
  "judgment-selection": judgmentSelection,
  "material-distillation": materialDistillation,
  "careful-revision": carefulRevision,
  "voice-and-tone": voiceAndTone,
  "help-dialogue": helpDialogue,
  "interview-notes": interviewNotes,
  "portable-judgment": portableJudgment,
  "judgment-revision": judgmentRevision,
  "connected-tools": connectedTools,
} as const;

export type LineIllustrationName = keyof typeof illustrations;

/** One transparent line drawing takes its ink from the current theme. */
export function LineIllustration({ name, className = "", label }: {
  name: keyof typeof illustrations;
  className?: string;
  label?: string;
}) {
  const style: CSSProperties = {
    display: "block",
    aspectRatio: "3 / 1",
    backgroundColor: "currentColor",
    color: "var(--ink)",
    maskImage: `url("${illustrations[name]}")`,
    maskPosition: "center",
    maskRepeat: "no-repeat",
    maskSize: "contain",
    WebkitMaskImage: `url("${illustrations[name]}")`,
    WebkitMaskPosition: "center",
    WebkitMaskRepeat: "no-repeat",
    WebkitMaskSize: "contain",
  };
  return <span className={`line-illustration ${className}`} style={style}
    role={label ? "img" : undefined} aria-label={label} aria-hidden={label ? undefined : true} />;
}
