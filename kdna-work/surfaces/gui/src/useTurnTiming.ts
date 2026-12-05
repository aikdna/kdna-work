import { useCallback, useRef, useState } from "react";
import type { Item } from "./types";

type Owner = { account: string; sessionId: string; agent: string };
type Answer = Extract<Item, { kind: "assistant" }>;
type Connection = { owner: Owner; turn: number; timing: Timing | null };
type Timing = {
  connection: Connection;
  turn: number;
  startedAt: number;
  answer: Answer | null;
  finishedMs: number | null;
};
const sameOwner = (a: Owner, b: Owner) =>
  a.account === b.account && a.sessionId === b.sessionId && a.agent === b.agent;
const observedAnswerSources = new WeakMap<Answer, Answer>();

// A final engine event can attach evidence to the already-observed answer. Keep that
// local measurement attached to this exact message, including after the immutable update.
export function withTurnEvidence(answer: Answer, evidence: Pick<Answer, "readTrace" | "personalContextTrace">): Answer {
  const updated = { ...answer, ...evidence };
  observedAnswerSources.set(updated, observedAnswerSources.get(answer) ?? answer);
  return updated;
}

/** A local observation of one turn, never a duration inferred from stored history. */
export function useTurnTiming(owner: Owner) {
  const currentOwner = useRef(owner);
  currentOwner.current = owner;
  const connection = useRef<Connection | null>(null);
  const [timing, setTiming] = useState<Timing | null>(null);

  const clear = useCallback(() => {
    if (connection.current) connection.current.timing = null;
    setTiming(null);
  }, []);
  const disconnect = useCallback(() => {
    connection.current = null;
    setTiming(null);
  }, []);
  const connect = useCallback(() => {
    const binding: Connection = { owner: { ...currentOwner.current }, turn: 0, timing: null };
    connection.current = binding;
    setTiming(null);
    const owns = () => connection.current === binding && sameOwner(binding.owner, currentOwner.current);
    const publish = (next: Timing | null) => {
      if (!owns()) return;
      binding.timing = next;
      setTiming(next);
    };
    return {
      reset: () => publish(null),
      start: () => {
        if (!owns()) return;
        publish({ connection: binding, turn: ++binding.turn, startedAt: Date.now(), answer: null, finishedMs: null });
      },
      answer: (answer: Answer | null) => {
        const current = binding.timing;
        if (!owns() || !current || current.finishedMs !== null) return;
        publish({ ...current, answer: answer?.text.trim() ? answer : null });
      },
      finish: () => {
        const current = binding.timing;
        if (!owns() || !current || current.finishedMs !== null) return;
        publish(current.answer ? { ...current, finishedMs: Math.max(0, Date.now() - current.startedAt) } : null);
      },
      close: () => { if (connection.current === binding) disconnect(); },
    };
  }, [disconnect]);

  // This render guard also protects the frame before an old effect's cleanup runs.
  const owned = timing && connection.current === timing.connection &&
    timing.turn === timing.connection.turn && sameOwner(timing.connection.owner, owner) ? timing : null;
  return {
    connect, clear, disconnect,
    startedAt: owned && owned.finishedMs === null ? owned.startedAt : null,
    completedFor: (items: Item[]) => {
      const tail = items[items.length - 1];
      if (!owned?.answer || tail?.kind !== "assistant") return null;
      return (observedAnswerSources.get(tail) ?? tail) === owned.answer ? owned.finishedMs : null;
    },
  };
}
