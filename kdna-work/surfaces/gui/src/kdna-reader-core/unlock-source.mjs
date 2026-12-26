// Bundle entry for the reader's consumer-side unlock capability.
//
// Faithful re-export of the byte-frozen RFC-0018 decoder
// (`kdna-envelope-aead.mjs`, pinned by sha256 9eafdad6…, never edited here)
// plus the reader's container adapter. This file adds no cryptography.
export {
  validateEnvelope,
  deriveKek,
  bytesToBase64,
  EnvelopeError,
} from './kdna-envelope-aead.mjs';
export {
  unlockPayload,
  decodeEnvelopeCbor,
  createUnlockAdapter,
  validateCryptoAdapter,
  inspectUnlock,
  locateProtectedEntry,
  readContainerMembers,
  isContainerBytes,
  MAX_MEMBER_UNCOMPRESSED_BYTES,
  MAX_ARCHIVE_UNCOMPRESSED_BYTES,
  MAX_ENVELOPE_CBOR_BYTES,
} from './unlock-adapter.mjs';
