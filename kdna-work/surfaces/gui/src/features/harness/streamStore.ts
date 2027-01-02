import { useCallback, useMemo, useRef, useState } from "react";
import type {
  HarnessStreamSnapshot,
  HarnessStreamStore,
  HarnessToolOutputDelta,
} from "./types";

const MAX_TOOL_OUTPUT_CHARS = 32_768;

/**
 * External-store-compatible buffer for live assistant text, reasoning deltas,
 * and streaming tool output chunks.
 *
 * Keeps imperative refs in sync for socket event closures while providing a
 * clean subscription interface so transcript and live-stream views can batch
 * high-frequency updates independently of top-level App state.
 */
export function useHarnessStreamStore(): HarnessStreamStore {
  const [text, setTextState] = useState("");
  const textRef = useRef("");
  const reasoningRef = useRef("");
  const toolOutputsRef = useRef<Record<string, string>>({});
  const versionRef = useRef(0);
  const snapshotRef = useRef<HarnessStreamSnapshot>({
    text: "",
    reasoning: "",
    toolOutputs: {},
    version: 0,
  });
  const listenersRef = useRef(new Set<() => void>());

  const emit = useCallback(() => {
    versionRef.current += 1;
    snapshotRef.current = {
      text: textRef.current,
      reasoning: reasoningRef.current,
      toolOutputs: { ...toolOutputsRef.current },
      version: versionRef.current,
    };
    listenersRef.current.forEach((listener) => {
      try {
        listener();
      } catch {
        // Subscriber errors must not interrupt live stream delivery.
      }
    });
  }, []);

  const setText = useCallback(
    (value: string | ((prev: string) => string)) => {
      const next = typeof value === "function" ? value(textRef.current) : value;
      textRef.current = next;
      setTextState(next);
      emit();
    },
    [emit],
  );

  const appendText = useCallback(
    (delta: string) => {
      if (!delta) return;
      textRef.current += delta;
      setTextState(textRef.current);
      emit();
    },
    [emit],
  );

  const appendReasoning = useCallback(
    (delta: string) => {
      if (!delta) return;
      reasoningRef.current += delta;
      emit();
    },
    [emit],
  );

  const appendToolOutput = useCallback(
    (delta: HarnessToolOutputDelta) => {
      if (!delta.toolCallId || !delta.text) return;
      const prev = toolOutputsRef.current[delta.toolCallId] || "";
      const combined = prev + delta.text;
      toolOutputsRef.current[delta.toolCallId] =
        combined.length > MAX_TOOL_OUTPUT_CHARS
          ? combined.slice(-MAX_TOOL_OUTPUT_CHARS)
          : combined;
      emit();
    },
    [emit],
  );

  const reset = useCallback(() => {
    const changed =
      textRef.current !== "" ||
      reasoningRef.current !== "" ||
      Object.keys(toolOutputsRef.current).length > 0;
    textRef.current = "";
    reasoningRef.current = "";
    toolOutputsRef.current = {};
    setTextState("");
    if (changed) emit();
  }, [emit]);

  const getSnapshot = useCallback(() => snapshotRef.current, []);
  const getText = useCallback(() => textRef.current, []);
  const getReasoning = useCallback(() => reasoningRef.current, []);
  const getToolOutput = useCallback(
    (toolCallId: string) => toolOutputsRef.current[toolCallId] || "",
    [],
  );

  const subscribe = useCallback((listener: () => void) => {
    listenersRef.current.add(listener);
    return () => {
      listenersRef.current.delete(listener);
    };
  }, []);

  return useMemo(
    () => ({
      text,
      hasText: text.length > 0,
      scrollSignal: text,
      getSnapshot,
      getText,
      getReasoning,
      getToolOutput,
      appendText,
      appendReasoning,
      appendToolOutput,
      setText,
      reset,
      subscribe,
    }),
    [
      text,
      getSnapshot,
      getText,
      getReasoning,
      getToolOutput,
      appendText,
      appendReasoning,
      appendToolOutput,
      setText,
      reset,
      subscribe,
    ],
  );
}
