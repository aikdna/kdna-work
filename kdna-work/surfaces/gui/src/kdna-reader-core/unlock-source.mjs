// Bundle entry for the reader's consumer-side unlock capability.
//
// Faithful re-export of the byte-frozen RFC-0018 decoder
// (`kdna-envelope-aead.mjs`, pinned by sha256 9eafdad6…, never edited here)
// plus the reader's container adapter. This file adds no cryptography.
export {
  unlockPayload,
  validateEnvelope,
  deriveKek,
  decodeEnvelopeCbor,
  bytesToBase64,
  EnvelopeError,
} from './kdna-envelope-aead.mjs';
export {
  createUnlockAdapter,
  inspectUnlock,
  locateProtectedEntry,
  readContainerMembers,
  isContainerBytes,
} from './unlock-adapter.mjs';
