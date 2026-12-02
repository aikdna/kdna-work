import { useEffect, useState } from "react";
import { artifactStreamUrl, assistantArtifactBlob, isAssistantSession, WALL_CHANGED } from "./api";

/** Protected media uses header-authenticated bytes; account context never enters URLs. */
export function useArtifactStream(sessionId = "", path = "", revision = 0, requireContext = false, history = false, replyId?: string) {
  const protectedSession = requireContext || isAssistantSession(sessionId);
  const [url, setUrl] = useState<string>();
  useEffect(() => {
    setUrl(undefined);
    if (!protectedSession || !path || !sessionId || replyId !== undefined) return;
    const controller = new AbortController();
    let blobUrl = "";
    const clear = () => { controller.abort(); if (blobUrl) URL.revokeObjectURL(blobUrl); setUrl(undefined); };
    window.addEventListener(WALL_CHANGED, clear);
    assistantArtifactBlob(sessionId, path, controller.signal).then((value) => {
      blobUrl = value;
      if (controller.signal.aborted) URL.revokeObjectURL(value); else setUrl(value);
    }).catch(() => {});
    return () => { window.removeEventListener(WALL_CHANGED, clear); clear(); };
  }, [sessionId, path, protectedSession, revision, replyId]);
  return protectedSession ? url : sessionId && path ? artifactStreamUrl(sessionId, path, history, replyId) : undefined;
}
