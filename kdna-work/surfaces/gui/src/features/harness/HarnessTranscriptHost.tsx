import { Transcript, type TranscriptProps } from "../../components/Transcript";
import type { HarnessConversationContext, TranscriptHarnessSlots } from "./types";
import "./harness.css";

export interface HarnessTranscriptHostProps extends TranscriptProps {
  harnessContext: HarnessConversationContext;
  slots?: TranscriptHarnessSlots;
}

/**
 * Extension host for the conversation transcript.
 *
 * Delegates directly to ``Transcript`` by default while exposing
 * ``harnessContext`` and ``harnessSlots`` so virtualization, tool-call grouping,
 * inline diff/checkpoint rollback drawers, and triggered judgment badges can be
 * composed without modifying ``App.tsx``.
 */
export function HarnessTranscriptHost({
  harnessContext: _harnessContext,
  slots,
  harnessSlots,
  ...transcriptProps
}: HarnessTranscriptHostProps) {
  const effectiveSlots = slots ?? harnessSlots;
  return <Transcript {...transcriptProps} harnessSlots={effectiveSlots} />;
}
