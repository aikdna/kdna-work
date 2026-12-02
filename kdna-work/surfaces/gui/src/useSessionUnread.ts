import {useEffect, useMemo, useRef, useState, type RefObject} from "react";
import {getSessionHistory} from "./api";
import type {Item, SessionInfo} from "./types";

const prefixFor = (scope: string) => `coworker:reply-reading:${encodeURIComponent(scope)}:`;
const ordinal = (revision: string) => Number(revision.split(":", 1)[0]) || 0;
const readValue = (key: string) => { try { return localStorage.getItem(key); } catch { return null; } };
const writeValue = (key: string, value: string) => { try { localStorage.setItem(key, value); } catch { /* Still usable in memory. */ } };
const hasSeen = (seen: string | undefined | null, revision: string) =>
  seen === revision || !!seen && ordinal(seen) > ordinal(revision);

/** Device-local reading state; the server's revision changes only for actual assistant replies. */
export function useSessionUnread({scope, owner, sessions, listReady, sessionId, items, visible, scrollRef}: {
  scope: string | null; owner: string; sessions: SessionInfo[]; listReady: boolean;
  sessionId: string; items: Item[]; visible: boolean; scrollRef: RefObject<HTMLDivElement | null>;
}) {
  const prefix = scope ? prefixFor(scope) : "";
  const [memory, setMemory] = useState<{prefix: string; initialized: boolean; seen: Record<string, string>}>({prefix:"", initialized:false, seen:{}});
  const [activity, setActivity] = useState(0);
  const [proof, setProof] = useState<{prefix:string; request:number; owner:string; sid:string; revision:string; text:string} | null>(null);
  const proofRequest = useRef(0);
  const seen = memory.prefix === prefix ? memory.seen : {};

  useEffect(() => {
    if (!prefix || !listReady || sessions.some(session => session.response_revision === undefined)) return;
    setMemory(previous => {
      const known = previous.prefix === prefix ? previous : {prefix, initialized:false, seen:{}};
      const initialized = known.initialized || readValue(prefix + "initialized") === "1";
      const next = {...known.seen};
      for (const session of sessions) {
        const revision = session.response_revision;
        if (!revision) continue;
        const key = prefix + "session:" + encodeURIComponent(session.session_id);
        const stored = readValue(key);
        if (stored) next[session.session_id] = stored;
        // There was no read history before this feature existed. Seed the first successful
        // list once instead of declaring every historical conversation newly unread.
        if (!initialized && !next[session.session_id]) {
          next[session.session_id] = revision; writeValue(key, revision);
        }
      }
      if (!initialized) writeValue(prefix + "initialized", "1");
      if (known.initialized && JSON.stringify(known.seen) === JSON.stringify(next)) return previous;
      return {prefix, initialized:true, seen:next};
    });
  }, [prefix, listReady, sessions, activity]);

  useEffect(() => {
    const changed = () => setActivity(value => value + 1);
    const storage = (event: StorageEvent) => {if (event.key === null || event.key.startsWith(prefix)) changed();};
    window.addEventListener("focus", changed); window.addEventListener("blur", changed);
    document.addEventListener("visibilitychange", changed); window.addEventListener("storage", storage);
    return () => {
      window.removeEventListener("focus", changed); window.removeEventListener("blur", changed);
      document.removeEventListener("visibilitychange", changed); window.removeEventListener("storage", storage);
    };
  }, [prefix]);

  const unread = useMemo(() => new Set(sessions.filter(session =>
    listReady && memory.prefix === prefix && memory.initialized && session.response_revision &&
    !hasSeen(seen[session.session_id], session.response_revision)).map(session => session.session_id)),
    [sessions, listReady, memory, prefix]);
  const revision = sessions.find(session => session.session_id === sessionId)?.response_revision;
  const needsProof = !!prefix && listReady && unread.has(sessionId) && visible;
  useEffect(() => {
    const request = ++proofRequest.current;
    if (!needsProof || !revision || document.visibilityState !== "visible" || !document.hasFocus()) return;
    let current = true;
    getSessionHistory(sessionId).then(snapshot => {
      if (!current || snapshot.response_revision !== revision || !snapshot.latest_response) return;
      setProof({prefix, request, owner, sid:sessionId, revision, text:snapshot.latest_response.text});
    }).catch(() => { /* A failed read never clears the unread marker. */ });
    return () => {current = false;};
  }, [owner, prefix, sessionId, revision, needsProof, sessions, activity]);

  useEffect(() => {
    if (!needsProof || !proof || proof.prefix !== prefix || proof.request !== proofRequest.current || proof.owner !== owner || proof.sid !== sessionId || proof.revision !== revision) return;
    const replies = items.filter(item => item.kind === "assistant" && typeof item.text === "string" && item.text.trim());
    const last = replies[replies.length - 1];
    if (replies.length !== ordinal(proof.revision) || last?.kind !== "assistant" || last.text !== proof.text) return;
    const port = scrollRef.current;
    const mark = () => {
      if (proof.request !== proofRequest.current || document.visibilityState !== "visible" || !document.hasFocus() || !port ||
        port.clientHeight <= 0 || port.scrollHeight - port.scrollTop - port.clientHeight > 32) return;
      const key = prefix + "session:" + encodeURIComponent(sessionId);
      const stored = readValue(key);
      // A stale window cannot replace a later reply's receipt.
      const next = stored && ordinal(stored) > ordinal(proof.revision) ? stored : proof.revision;
      writeValue(key, next);
      setMemory(previous => previous.prefix !== prefix || previous.seen[sessionId] === next ? previous :
        {...previous, seen:{...previous.seen, [sessionId]:next}});
    };
    const frame = requestAnimationFrame(mark);
    port?.addEventListener("scroll", mark);
    return () => {cancelAnimationFrame(frame);port?.removeEventListener("scroll", mark);};
  }, [needsProof, proof, owner, revision, sessionId, items, prefix, scrollRef, activity]);
  return unread;
}
