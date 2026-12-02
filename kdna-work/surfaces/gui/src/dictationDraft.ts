import type { ComposerDraft } from "./components/Composer";
import type { DictationResult } from "./tauri";

export const VOICE_TEST_OWNER = "settings:voice-test";
export const conversationVoiceOwner = (context:string,sessionId:string) => JSON.stringify(["conversation",context,sessionId]);
export function voiceConversation(owner:string,context:string):string|null {
  try { const row=JSON.parse(owner); return Array.isArray(row)&&row.length===3&&row[0]==="conversation"&&row[1]===context&&typeof row[2]==="string"&&row[2] ? row[2]:null; }
  catch { return null; }
}
/** Apply before native acknowledgement. Repeated claims (including StrictMode) cannot duplicate text. */
export function applyVoiceResult(draft:{current:ComposerDraft},result:DictationResult):boolean {
  if(draft.current.voiceReceipts?.includes(result.id))return false;
  const text=result.text?.trim();
  draft.current={...draft.current,text:text?(draft.current.text.trim()?`${draft.current.text.trimEnd()} ${text}`:text):draft.current.text,
    voiceReceipts:[...(draft.current.voiceReceipts||[]),result.id]};
  return true;
}
