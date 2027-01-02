import { Markdown } from "../../components/Markdown";
import type { HarnessStreamStore } from "./types";

export interface HarnessLiveStreamSlotProps {
  stream: HarnessStreamStore;
  visible: boolean;
  artifactReply?: { sessionId: string; replyId: string | null };
}

/**
 * Isolated live streaming answer slot. Renders the active assistant response
 * bubble using the harness stream store without forcing App-level layout coupling.
 */
export function HarnessLiveStreamSlot({
  stream,
  visible,
  artifactReply,
}: HarnessLiveStreamSlotProps) {
  if (!visible || !stream.hasText) return null;
  return (
    <div className="transcript">
      <div className="bubble-assistant">
        <Markdown text={stream.text} artifactReply={artifactReply} />
        <span className="stream-cursor">▍</span>
      </div>
    </div>
  );
}
