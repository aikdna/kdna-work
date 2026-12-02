// kdna-envelope-aead.mjs — RFC-0018 consumer-side decoder (browser-capable, pure ESM).
//
// Implements the `kdna.envelope.aead` / 0.1.0 decryption path for consumer
// readers: derive KEK from the selected slot's KDF, unwrap the CEK with
// AES-256-KW (RFC 3394), then decrypt the entry with AES-256-GCM and the
// RFC-0018 R5 eight-line AAD.
//
// Semantics mirror the draft conformance runner (conformance/envelope-aead.mjs):
// same error codes from the RFC-0018 closed set, same check order (envelope
// checks before any KDF allocation; residual JSON-shape checks after the
// manual checks -> KDNA_ENVELOPE_SHAPE_INVALID), canonical base64 means
// decode -> re-encode round-trip equality. Primitives are pure JS via the
// @noble family (hashes: scrypt/argon2id; ciphers: aeskw/gcm), so behavior is
// provider-independent and identical in browsers and Node — no WebCrypto or
// Node builtins. The RFC 3394 implementation is a third provider next to the
// vector generator (native OpenSSL id-aes256-wrap) and the runner (manual
// AES-ECB rounds): agreement across all three is the interop evidence.
//
// Wire form: CBOR (RFC 8949) is the canonical container encoding. Per the
// authoritative container codec (protection-envelope-codec.js: encodeEnvelope /
// decodeEnvelope), the frozen envelope's domain is {uint, text, array, map}:
// every "byte" field travels as canonical base64 text, and byte strings
// (major 2) are rejected. decodeEnvelopeCbor mirrors the authority's decode
// checks: majors {0,3,4,5} only, minimal-width heads, canonical length-first
// key ordering with unique text keys, depth/count/size bounds, exact byte
// consumption, fatal UTF-8. (D-B1 ruling 2026-10-06: consumers must not be
// wider than the authority.)
//
// Memory-only (R8): no persistence, no logging of key material; working
// buffers are best-effort zeroized after use.

import { scryptAsync } from '@noble/hashes/scrypt.js';
import { argon2idAsync } from '@noble/hashes/argon2.js';
import { aeskw, gcm } from '@noble/ciphers/aes';

const PROFILE = 'kdna.envelope.aead';
const PROFILE_VERSION = '0.1.0';
const KDF_PROFILES = ['scrypt-sha256', 'argon2id'];
const ENVELOPE_FIELDS = [
  'profile',
  'profile_version',
  'alg',
  'key_wrapping',
  'kdf_profile',
  'key_slots',
  'iv',
  'tag',
  'ciphertext',
];
const SLOT_FIELDS = ['slot', 'kdf_profile', 'kdf_params', 'wrap', 'wrapped_key'];
const textDecoder = new TextDecoder('utf-8', { fatal: true });
const textEncoder = new TextEncoder();

export class EnvelopeError extends Error {
  constructor(code, message, field) {
    super(message);
    this.name = 'EnvelopeError';
    this.code = code;
    if (field !== undefined) this.field = field;
  }
}

function fail(code, message, field) {
  throw new EnvelopeError(code, message, field);
}

export function bytesToBase64(bytes) {
  let binary = '';
  const chunk = 0x8000;
  for (let index = 0; index < bytes.length; index += chunk) {
    binary += String.fromCharCode.apply(null, bytes.subarray(index, index + chunk));
  }
  return btoa(binary);
}

// Canonical padded RFC 4648 base64 only: the runner compares decode -> re-encode
// round-trip equality; this mirrors that exactly (atob is lenient by spec, the
// round-trip is what rejects unpadded, whitespace, or non-zero padding bits).
function decodedBase64(value, field, length, code = 'KDNA_ENVELOPE_FIELD_LENGTH') {
  let bytes = null;
  if (typeof value === 'string') {
    try {
      const binary = atob(value);
      bytes = Uint8Array.from(binary, (character) => character.charCodeAt(0));
    } catch {
      bytes = null;
    }
  }
  if (
    !bytes ||
    bytesToBase64(bytes) !== value ||
    (length !== undefined && bytes.length !== length)
  ) {
    fail(
      code,
      `${field} must be canonical base64${length === undefined ? '' : ` of ${length} bytes`}`,
      field,
    );
  }
  return bytes;
}

function checkKdfProfile(profile) {
  if (!KDF_PROFILES.includes(profile)) {
    fail('KDNA_KDF_UNSUPPORTED', `Unsupported KDF profile: ${String(profile)}`);
  }
}

function validateKdfParams(slot) {
  checkKdfProfile(slot?.kdf_profile);
  const params = slot.kdf_params;
  const fixed =
    slot.kdf_profile === 'scrypt-sha256'
      ? { N: 32768, r: 8, p: 1 }
      : { t: 3, m: 65536, p: 4, dkLen: 32 };
  const fields = [...Object.keys(fixed), 'salt'];
  if (
    !params ||
    typeof params !== 'object' ||
    Array.isArray(params) ||
    Object.keys(params).length !== fields.length ||
    Object.keys(params).some((key) => !fields.includes(key)) ||
    Object.entries(fixed).some(([key, value]) => params[key] !== value)
  ) {
    fail('KDNA_KDF_PARAMS_INVALID', `Invalid fixed parameters for ${slot.kdf_profile}`);
  }
  decodedBase64(params.salt, 'salt', 16, 'KDNA_KDF_PARAMS_INVALID');
}

// Residual JSON-shape checks that the runner delegates to its schema pass.
// Manual checks above already reject every missing/wrong-typed required field;
// what remains are unknown keys (additionalProperties: false) and the slot
// name (string, minLength 1).
function shapeResidualValid(envelope) {
  if (Object.keys(envelope).some((key) => !ENVELOPE_FIELDS.includes(key))) return false;
  for (const slot of envelope.key_slots) {
    if (slot === null || typeof slot !== 'object' || Array.isArray(slot)) return false;
    if (Object.keys(slot).some((key) => !SLOT_FIELDS.includes(key))) return false;
    if (typeof slot.slot !== 'string' || slot.slot.length === 0) return false;
  }
  return true;
}

// All envelope and parameter checks happen before either KDF allocates memory.
// Both known KDFs are shape-checked even if this build disables Argon2id.
export function validateEnvelope(envelope, { slotIndex = 0 } = {}) {
  if (envelope?.profile !== PROFILE) {
    fail(
      'KDNA_ENVELOPE_PROFILE_UNSUPPORTED',
      `Unsupported profile: ${String(envelope?.profile)}; supported: ${PROFILE}`,
    );
  }
  if (envelope.profile_version !== PROFILE_VERSION) {
    fail(
      'KDNA_ENVELOPE_VERSION_UNSUPPORTED',
      `Unsupported profile version: ${String(envelope.profile_version)}; supported: ${PROFILE_VERSION}`,
    );
  }
  if (envelope.alg !== 'AES-256-GCM') {
    fail('KDNA_ENVELOPE_ALG_UNSUPPORTED', 'Only AES-256-GCM is supported');
  }
  if (envelope.key_wrapping !== 'AES-256-KW') {
    fail('KDNA_ENVELOPE_WRAP_UNSUPPORTED', 'Only AES-256-KW is supported');
  }
  if (
    !Array.isArray(envelope.key_slots) ||
    envelope.key_slots.length === 0 ||
    !Number.isInteger(slotIndex) ||
    slotIndex < 0 ||
    slotIndex >= envelope.key_slots.length
  ) {
    fail('KDNA_ENVELOPE_NO_SLOTS', 'No key slot exists at the selected index');
  }
  checkKdfProfile(envelope.kdf_profile);
  for (const slot of envelope.key_slots) checkKdfProfile(slot?.kdf_profile);
  if (envelope.kdf_profile !== envelope.key_slots[0].kdf_profile) {
    fail('KDNA_ENVELOPE_KDF_MISMATCH', 'Envelope KDF must match the primary key slot');
  }
  decodedBase64(envelope.iv, 'iv', 12);
  decodedBase64(envelope.tag, 'tag', 16);
  decodedBase64(envelope.ciphertext, 'ciphertext');
  for (const slot of envelope.key_slots) {
    if (slot.wrap !== 'AES-256-KW') {
      fail('KDNA_ENVELOPE_WRAP_UNSUPPORTED', 'Only AES-256-KW slot wrapping is supported');
    }
    decodedBase64(slot.wrapped_key, 'wrapped_key', 40);
    validateKdfParams(slot);
  }
  if (!shapeResidualValid(envelope)) {
    fail('KDNA_ENVELOPE_SHAPE_INVALID', 'Envelope does not match the RFC-0018 schema');
  }
  const slot = envelope.key_slots[slotIndex];
  return { slot, selection: { slotIndex, slot: slot.slot, kdf_profile: slot.kdf_profile } };
}

export async function deriveKek(password, slot, { capabilities = { argon2id: true } } = {}) {
  validateKdfParams(slot);
  if (typeof password !== 'string') {
    fail('KDNA_KDF_PARAMS_INVALID', 'The supplied password must be a UTF-8 string');
  }
  const passwordBytes = textEncoder.encode(password);
  const salt = decodedBase64(slot.kdf_params.salt, 'salt', 16, 'KDNA_KDF_PARAMS_INVALID');
  if (slot.kdf_profile === 'scrypt-sha256') {
    const { N, r, p } = slot.kdf_params;
    return scryptAsync(passwordBytes, salt, { N, r, p, dkLen: 32, maxmem: 128 * 1024 * 1024 });
  }
  if (!capabilities.argon2id) {
    fail('KDNA_KDF_UNSUPPORTED', 'argon2id is unsupported in this build');
  }
  const { t, m, p, dkLen } = slot.kdf_params;
  return argon2idAsync(passwordBytes, salt, { t, m, p, dkLen });
}

function buildAad(context) {
  const lines = [
    PROFILE,
    PROFILE_VERSION,
    context.asset_uid,
    context.asset_id,
    context.asset_version,
    context.entry_path,
    context.access_mode,
    context.entitlement_profile,
  ];
  if (lines.some((line) => typeof line !== 'string')) {
    // RFC-0018 has no dedicated AAD code; an unusable AAD context is a shape error.
    fail('KDNA_ENVELOPE_SHAPE_INVALID', 'AAD context fields must all be strings');
  }
  return textEncoder.encode(lines.join('\n'));
}

// RFC 3394 unwrap via @noble/ciphers aeskw. The library throws on the RFC 3394
// integrity check (A != IV) for a wrong KEK; any unwrap failure maps to
// KDNA_KW_INTEGRITY per the runner's semantics.
function aesKwUnwrap(kek, wrappedKey) {
  if (!(kek instanceof Uint8Array) || kek.length !== 32) {
    fail('KDNA_ENVELOPE_FIELD_LENGTH', 'KEK must be 32 bytes', 'kek');
  }
  let cek;
  try {
    cek = aeskw(kek).decrypt(wrappedKey);
  } catch {
    fail('KDNA_KW_INTEGRITY', 'AES-256-KW integrity check failed');
  }
  kek.fill(0);
  return Uint8Array.from(cek);
}

// Decrypt a protected entry from a `kdna.envelope.aead` envelope.
//
// envelope: parsed envelope object, or Uint8Array/ArrayBuffer holding envelope CBOR.
// password: UTF-8 string for the selected slot's credential.
// context:  { asset_uid, asset_id, asset_version, entry_path, access_mode,
//             entitlement_profile } — or pass a prebuilt `aad` string.
// slotIndex: explicit slot selection (R3); defaults to the primary slot.
export async function unlockPayload({
  envelope,
  password,
  context,
  aad,
  slotIndex = 0,
  capabilities = { argon2id: true },
  now = Date.now,
}) {
  if (envelope instanceof ArrayBuffer) envelope = new Uint8Array(envelope);
  if (envelope instanceof Uint8Array) envelope = decodeEnvelopeCbor(envelope);
  const { slot, selection } = validateEnvelope(envelope, { slotIndex });
  const aadBytes = typeof aad === 'string' ? textEncoder.encode(aad) : buildAad(context ?? {});
  const kek = await deriveKek(password, slot, { capabilities });
  const cek = aesKwUnwrap(kek, decodedBase64(slot.wrapped_key, 'wrapped_key', 40));
  const iv = decodedBase64(envelope.iv, 'iv', 12);
  const tag = decodedBase64(envelope.tag, 'tag', 16);
  const ciphertext = decodedBase64(envelope.ciphertext, 'ciphertext');
  const combined = new Uint8Array(ciphertext.length + tag.length);
  combined.set(ciphertext, 0);
  combined.set(tag, ciphertext.length);
  let plaintext;
  try {
    plaintext = Uint8Array.from(gcm(cek, iv, aadBytes).decrypt(combined));
  } catch {
    fail('KDNA_GCM_AUTH_FAILED', 'AES-256-GCM authentication failed');
  } finally {
    cek.fill(0); // the gcm instance expands its key schedule at construction
  }
  return {
    plaintext,
    observation: {
      kind: 'consumer_unlock_observation',
      profile: PROFILE,
      profile_version: PROFILE_VERSION,
      selection,
      checked_at_ms: now(),
      proof: 'observation_not_authority',
    },
  };
}

// Strict canonical CBOR decoder for envelope objects, mirroring the
// authoritative container codec's decodeEnvelope checks. Domain is exactly
// {uint, text, array, map} as produced by encodeEnvelope; everything outside
// it (byte strings, negative integers, tags, floats, booleans, indefinite or
// non-minimal heads, unsorted/duplicate/non-text keys, trailing bytes, depth
// or count beyond the frozen bounds) fails closed as
// KDNA_ENVELOPE_SHAPE_INVALID before any KDF work.
const CBOR_LIMIT = 8 * 1024 * 1024; // encodeEnvelope/decodeEnvelope byte bound
const CBOR_MAX_ITEMS = 100000; // decodeEnvelope total item-count bound
const CBOR_MAX_DEPTH = 16; // decodeEnvelope nesting bound

export function decodeEnvelopeCbor(bytes) {
  if (!(bytes instanceof Uint8Array) || bytes.length === 0 || bytes.length > CBOR_LIMIT) {
    fail('KDNA_ENVELOPE_SHAPE_INVALID', 'CBOR envelope must be a non-empty bounded byte string');
  }
  const view = bytes;
  let offset = 0;
  let items = 0;
  function compareEncoded(a, b) {
    if (a.length !== b.length) return a.length - b.length;
    for (let index = 0; index < a.length; index += 1) {
      if (a[index] !== b[index]) return a[index] - b[index];
    }
    return 0;
  }
  function read(depth) {
    items += 1;
    if (items > CBOR_MAX_ITEMS || depth > CBOR_MAX_DEPTH || offset >= view.length) {
      fail('KDNA_ENVELOPE_SHAPE_INVALID', 'CBOR exceeds the frozen envelope domain');
    }
    const first = view[offset];
    offset += 1;
    const major = first >> 5;
    const additional = first & 31;
    if (![0, 3, 4, 5].includes(major) || additional > 27) {
      fail('KDNA_ENVELOPE_SHAPE_INVALID', 'Unsupported CBOR item in the envelope domain');
    }
    let length = additional;
    if (additional >= 24) {
      const width = 2 ** (additional - 24);
      if (offset + width > view.length) fail('KDNA_ENVELOPE_SHAPE_INVALID', 'Truncated CBOR');
      length = 0;
      for (let index = 0; index < width; index += 1) length = length * 256 + view[offset + index];
      offset += width;
      if (!Number.isSafeInteger(length) || length < (width === 1 ? 24 : 2 ** (8 * (width / 2)))) {
        fail('KDNA_ENVELOPE_SHAPE_INVALID', 'Non-minimal CBOR head');
      }
    }
    if (major === 0) return length;
    if (major === 3) {
      if (length > CBOR_LIMIT || offset + length > view.length) {
        fail('KDNA_ENVELOPE_SHAPE_INVALID', 'Truncated CBOR text');
      }
      let value;
      try {
        value = textDecoder.decode(view.subarray(offset, offset + length));
      } catch {
        fail('KDNA_ENVELOPE_SHAPE_INVALID', 'CBOR text must be valid UTF-8');
      }
      offset += length;
      return value;
    }
    if (length > CBOR_MAX_ITEMS) {
      fail('KDNA_ENVELOPE_SHAPE_INVALID', 'CBOR container exceeds the frozen envelope domain');
    }
    if (major === 4) return Array.from({ length }, () => read(depth + 1));
    const value = {};
    let prior = null;
    for (let index = 0; index < length; index += 1) {
      const start = offset;
      const key = read(depth + 1);
      const encoded = view.subarray(start, offset);
      if (
        typeof key !== 'string' ||
        Object.hasOwn(value, key) ||
        (prior !== null && compareEncoded(prior, encoded) >= 0)
      ) {
        fail('KDNA_ENVELOPE_SHAPE_INVALID', 'CBOR map keys must be unique text in canonical order');
      }
      prior = encoded;
      // defineProperty keeps a '__proto__' text key a plain own member.
      Object.defineProperty(value, key, {
        value: read(depth + 1),
        enumerable: true,
        writable: true,
        configurable: true,
      });
    }
    return value;
  }
  const value = read(0);
  if (offset !== view.length) fail('KDNA_ENVELOPE_SHAPE_INVALID', 'Trailing CBOR bytes');
  return value;
}
