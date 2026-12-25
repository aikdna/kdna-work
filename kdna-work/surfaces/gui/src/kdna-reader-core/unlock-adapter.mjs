// Reader-side container plumbing for the frozen consumer decoder.
//
// The byte-pinned module `kdna-envelope-aead.mjs` (RFC-0018 `kdna.envelope.aead`
// / 0.1.0) owns every default pure-JS cryptographic decision. Pure container,
// AAD, and diagnostic helpers are shared via `unlock-envelope-core.mjs` (which
// stays zero-@noble so `unlock-adapter-host-only.mjs` can run cipher-free on
// native platforms such as iOS under UP-01).
import { aeskw, gcm } from '@noble/ciphers/aes';
import {
  unlockPayload as frozenUnlockPayload,
  validateEnvelope,
  EnvelopeError,
} from './kdna-envelope-aead.mjs';
import {
  MAX_MEMBER_UNCOMPRESSED_BYTES,
  MAX_ARCHIVE_UNCOMPRESSED_BYTES,
  MAX_ENVELOPE_CBOR_BYTES,
  isContainerBytes,
  readContainerMembers as readCoreContainerMembers,
  locateProtectedEntry as locateCoreProtectedEntry,
  decodeEnvelopeCbor as decodeCoreEnvelopeCbor,
  decodedCanonicalBase64,
  buildCanonicalAad,
  normalizeAdapterError,
  buildUnlockObservation,
} from './unlock-envelope-core.mjs';

const textEncoder = new TextEncoder();

const SHA256_K = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
]);

// Compact RFC 6234 synchronous SHA-256 (browser/worker/Node pure JS, zero Node builtins).
function sha256HexSync(input) {
  const bytes = input instanceof Uint8Array ? input : new Uint8Array(input || 0);
  const bitLen = bytes.length * 8;
  const padLen = ((bytes.length + 9 + 63) >> 6) << 6;
  const buf = new Uint8Array(padLen);
  buf.set(bytes);
  buf[bytes.length] = 0x80;
  const view = new DataView(buf.buffer);
  view.setUint32(padLen - 8, Math.floor(bitLen / 0x100000000), false);
  view.setUint32(padLen - 4, bitLen >>> 0, false);

  let h0 = 0x6a09e667, h1 = 0xbb67ae85, h2 = 0x3c6ef372, h3 = 0xa54ff53a;
  let h4 = 0x510e527f, h5 = 0x9b05688c, h6 = 0x1f83d9ab, h7 = 0x5be0cd19;
  const w = new Uint32Array(64);

  for (let off = 0; off < padLen; off += 64) {
    for (let i = 0; i < 16; i++) w[i] = view.getUint32(off + i * 4, false);
    for (let i = 16; i < 64; i++) {
      const s0 = ((w[i - 15] >>> 7) | (w[i - 15] << 25)) ^ ((w[i - 15] >>> 18) | (w[i - 15] << 14)) ^ (w[i - 15] >>> 3);
      const s1 = ((w[i - 2] >>> 17) | (w[i - 2] << 15)) ^ ((w[i - 2] >>> 19) | (w[i - 2] << 13)) ^ (w[i - 2] >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }
    let a = h0, b = h1, c = h2, d = h3, e = h4, f = h5, g = h6, h = h7;
    for (let i = 0; i < 64; i++) {
      const S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
      const ch = (e & f) ^ (~e & g);
      const t1 = (h + S1 + ch + SHA256_K[i] + w[i]) >>> 0;
      const S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const t2 = (S0 + maj) >>> 0;
      h = g; g = f; f = e; e = (d + t1) >>> 0;
      d = c; c = b; b = a; a = (t1 + t2) >>> 0;
    }
    h0 = (h0 + a) >>> 0; h1 = (h1 + b) >>> 0; h2 = (h2 + c) >>> 0; h3 = (h3 + d) >>> 0;
    h4 = (h4 + e) >>> 0; h5 = (h5 + f) >>> 0; h6 = (h6 + g) >>> 0; h7 = (h7 + h) >>> 0;
  }
  return [h0, h1, h2, h3, h4, h5, h6, h7].map((v) => v.toString(16).padStart(8, '0')).join('');
}

function computeSlotSaltHash(slotEntry) {
  const rawSalt = slotEntry?.kdf_params?.salt;
  if (typeof rawSalt !== 'string' || !rawSalt.length) return null;
  let saltBytes;
  try {
    saltBytes = decodedCanonicalBase64(rawSalt, 'salt', undefined, EnvelopeError);
  } catch {
    saltBytes = textEncoder.encode(rawSalt);
  }
  return sha256HexSync(saltBytes).slice(0, 16);
}

export {
  isContainerBytes,
  MAX_MEMBER_UNCOMPRESSED_BYTES,
  MAX_ARCHIVE_UNCOMPRESSED_BYTES,
  MAX_ENVELOPE_CBOR_BYTES,
};

export function decodeEnvelopeCbor(bytes) {
  return decodeCoreEnvelopeCbor(bytes, EnvelopeError);
}

export async function unlockPayload({envelope, ...rest} = {}) {
  const rawEnvelopeBytes = envelope instanceof ArrayBuffer
    ? new Uint8Array(envelope)
    : envelope instanceof Uint8Array
      ? envelope
      : null;
  const parsed = rawEnvelopeBytes ? decodeEnvelopeCbor(rawEnvelopeBytes) : envelope;
  return frozenUnlockPayload({envelope: parsed, ...rest});
}

export function readContainerMembers(bytes) {
  return readCoreContainerMembers(bytes, EnvelopeError);
}

export function locateProtectedEntry(bytes) {
  return locateCoreProtectedEntry(bytes, EnvelopeError);
}

// List the credential slots of an envelope (or container) WITHOUT a password,
// so the renderer can offer explicit slot selection (W-1 R3: multi-credential
// assets must be chosen in the UI; the primary slot is never retried
// automatically). Full envelope validation still runs, using slot 0 to drive
// the whole-envelope checks.
export function inspectUnlock(envelopeBytes) {
  let envelope = envelopeBytes;
  let context = null;
  if (isContainerBytes(envelopeBytes)) {
    const located = locateProtectedEntry(envelopeBytes);
    envelope = located.envelopeBytes;
    context = located.context;
  }
  const parsed = decodeEnvelopeCbor(envelope);
  validateEnvelope(parsed, {slotIndex: 0});
  const slots = parsed.key_slots.map((entry, slotIndex) => ({
    slotIndex,
    slot: entry.slot,
    kdf_profile: entry.kdf_profile,
    saltHash: computeSlotSaltHash(entry),
  }));
  return {slots, context};
}

// Validate an optional host-supplied cryptoAdapter (e.g. native Swift or Rust
// KDF/AEAD acceleration). Defaults to null so the byte-frozen pure-JS decoder
// (`kdna-envelope-aead.mjs`) remains the built-in implementation.
export function validateCryptoAdapter(cryptoAdapter) {
  if (cryptoAdapter == null) return null;
  if (typeof cryptoAdapter !== 'object' || Array.isArray(cryptoAdapter)) {
    throw new TypeError('cryptoAdapter must be an object or null');
  }
  const hasUnlockEnvelope = typeof cryptoAdapter.unlockEnvelope === 'function';
  const hasDeriveKek = typeof cryptoAdapter.deriveKek === 'function';
  if (!hasUnlockEnvelope && !hasDeriveKek) {
    throw new TypeError('cryptoAdapter must provide unlockEnvelope or deriveKek');
  }
  for (const key of ['unlockEnvelope', 'deriveKek', 'unwrapKey', 'decryptAesGcm', 'sha256']) {
    if (cryptoAdapter[key] !== undefined && typeof cryptoAdapter[key] !== 'function') {
      throw new TypeError(`cryptoAdapter.${key} must be a function`);
    }
  }
  return cryptoAdapter;
}

async function unlockWithCryptoAdapter({
  cryptoAdapter,
  envelope,
  password,
  context,
  aad,
  slotIndex,
  capabilities,
  now,
}) {
  const rawEnvelopeBytes = envelope instanceof ArrayBuffer
    ? new Uint8Array(envelope)
    : envelope instanceof Uint8Array
      ? envelope
      : null;
  const parsed = rawEnvelopeBytes ? decodeEnvelopeCbor(rawEnvelopeBytes) : envelope;
  // Always run the frozen RFC-0018 structural validator before any KDF or native
  // bridge call so malformed envelopes, unsupported algorithms/KDFs, or
  // out-of-range slot indices fail closed identically across all hosts.
  const {slot, selection} = validateEnvelope(parsed, {slotIndex});
  const {aadText, aadBytes} = buildCanonicalAad(context, aad, EnvelopeError);
  if (typeof password !== 'string') {
    throw new EnvelopeError('KDNA_KDF_PARAMS_INVALID', 'The supplied password must be a UTF-8 string');
  }
  if (slot.kdf_profile === 'argon2id' && !capabilities.argon2id) {
    throw new EnvelopeError('KDNA_KDF_UNSUPPORTED', 'argon2id is unsupported in this build');
  }

  let plaintext;
  if (typeof cryptoAdapter.unlockEnvelope === 'function') {
    let result;
    try {
      result = await cryptoAdapter.unlockEnvelope({
        envelope: parsed,
        envelopeBytes: rawEnvelopeBytes,
        password,
        context,
        aad: aadText,
        aadBytes,
        slot,
        slotIndex,
        selection,
        capabilities,
      });
    } catch (error) {
      throw normalizeAdapterError(error, 'READER_UNLOCK_FAILED', EnvelopeError);
    }
    if (!(result?.plaintext instanceof Uint8Array)) {
      throw new EnvelopeError('READER_UNLOCK_FAILED', 'cryptoAdapter.unlockEnvelope must return a Uint8Array plaintext');
    }
    plaintext = Uint8Array.from(result.plaintext);
  } else {
    const passwordBytes = textEncoder.encode(password);
    const salt = decodedCanonicalBase64(slot.kdf_params.salt, 'salt', 16, 'KDNA_KDF_PARAMS_INVALID', EnvelopeError);
    let kek;
    try {
      kek = await cryptoAdapter.deriveKek({
        password,
        passwordBytes,
        slot,
        salt,
        kdfProfile: slot.kdf_profile,
        kdfParams: slot.kdf_params,
        capabilities,
      });
    } catch (error) {
      throw normalizeAdapterError(error, 'KDNA_KDF_PARAMS_INVALID', EnvelopeError);
    } finally {
      passwordBytes.fill(0);
      salt.fill(0);
    }
    if (!(kek instanceof Uint8Array) || kek.length !== 32) {
      if (kek instanceof Uint8Array) kek.fill(0);
      throw new EnvelopeError('KDNA_ENVELOPE_FIELD_LENGTH', 'KEK must be 32 bytes', 'kek');
    }
    const wrappedKey = decodedCanonicalBase64(slot.wrapped_key, 'wrapped_key', 40, 'KDNA_ENVELOPE_FIELD_LENGTH', EnvelopeError);
    let cek;
    try {
      const unwrapped = typeof cryptoAdapter.unwrapKey === 'function'
        ? await cryptoAdapter.unwrapKey({kek, wrappedKey})
        : aeskw(kek).decrypt(wrappedKey);
      if (!(unwrapped instanceof Uint8Array) || unwrapped.length !== 32) {
        if (unwrapped instanceof Uint8Array) unwrapped.fill(0);
        throw new EnvelopeError('KDNA_KW_INTEGRITY', 'AES-256-KW integrity check failed');
      }
      cek = Uint8Array.from(unwrapped);
      if (unwrapped !== cek) unwrapped.fill(0);
    } catch (error) {
      throw normalizeAdapterError(error, 'KDNA_KW_INTEGRITY', EnvelopeError);
    } finally {
      kek.fill(0);
    }

    const iv = decodedCanonicalBase64(parsed.iv, 'iv', 12, 'KDNA_ENVELOPE_FIELD_LENGTH', EnvelopeError);
    const tag = decodedCanonicalBase64(parsed.tag, 'tag', 16, 'KDNA_ENVELOPE_FIELD_LENGTH', EnvelopeError);
    const ciphertext = decodedCanonicalBase64(parsed.ciphertext, 'ciphertext', undefined, 'KDNA_ENVELOPE_FIELD_LENGTH', EnvelopeError);
    try {
      let decrypted;
      if (typeof cryptoAdapter.decryptAesGcm === 'function') {
        decrypted = await cryptoAdapter.decryptAesGcm({cek, iv, tag, ciphertext, aad: aadText, aadBytes});
      } else {
        const combined = new Uint8Array(ciphertext.length + tag.length);
        combined.set(ciphertext, 0);
        combined.set(tag, ciphertext.length);
        decrypted = gcm(cek, iv, aadBytes).decrypt(combined);
      }
      if (!(decrypted instanceof Uint8Array)) {
        throw new EnvelopeError('KDNA_GCM_AUTH_FAILED', 'AES-256-GCM authentication failed');
      }
      plaintext = Uint8Array.from(decrypted);
    } catch (error) {
      throw normalizeAdapterError(error, 'KDNA_GCM_AUTH_FAILED', EnvelopeError);
    } finally {
      cek.fill(0);
    }
  }

  return {
    plaintext,
    observation: buildUnlockObservation({selection, now}),
  };
}

// Adapter for the renderer seam (`protection.mjs` registerUnlock), matching the
// documented W-1 consumer shape:
//   unlockAsset({ envelopeBytes, password, context, slotIndex }) -> { plaintext, observation }
// A bare CBOR envelope is passed through unchanged; `.kdna` container bytes are
// first reduced to the protected entry, with the AAD context derived from the
// container manifest. Explicit slot selection only — never an automatic fallback.
//
// Optional `cryptoAdapter` lets native hosts supply accelerated KDF/AEAD
// primitives or a single-call `unlockEnvelope` implementation while preserving
// frozen RFC-0018 semantics. For hosts requiring zero `@noble/*` imports
// (e.g. iOS UP-01), use a host-only unlock adapter.
export function createUnlockAdapter({
  capabilities = {argon2id: true},
  cryptoAdapter = null,
  now = Date.now,
} = {}) {
  const adapter = validateCryptoAdapter(cryptoAdapter);
  return Object.freeze({
    async unlockAsset({envelopeBytes, password, context = null, aad, slotIndex = 0}) {
      let envelope = envelopeBytes;
      let aadContext = context;
      if (isContainerBytes(envelopeBytes)) {
        const located = locateProtectedEntry(envelopeBytes);
        envelope = located.envelopeBytes;
        aadContext = located.context;
      }
      if (adapter) {
        return unlockWithCryptoAdapter({
          cryptoAdapter: adapter,
          envelope,
          password,
          context: aadContext,
          aad,
          slotIndex,
          capabilities,
          now,
        });
      }
      return unlockPayload({envelope, password, context: aadContext, aad, slotIndex, capabilities, now});
    },
    async inspect({envelopeBytes}) {
      return inspectUnlock(envelopeBytes);
    },
  });
}
