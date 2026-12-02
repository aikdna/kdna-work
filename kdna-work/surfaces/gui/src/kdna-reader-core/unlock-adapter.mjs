// Reader-side container plumbing for the frozen consumer decoder.
//
// The byte-pinned module `kdna-envelope-aead.mjs` (RFC-0018 `kdna.envelope.aead`
// / 0.1.0) owns every cryptographic decision. This file owns only:
//   — locating the protected entry inside a `.kdna` container archive, and
//   — assembling the eight-line AAD context from the container manifest.
// It never re-implements envelope, KDF, key-wrap or AEAD logic.
//
// Container contract (authoritative producer: kdna-core
// `source-protection-producer.js`): a protected asset keeps `kdna.json`,
// deletes the section packs, and stores `payload.kdnab` = `encodeEnvelope(...)`
// — i.e. the entry bytes ARE the canonical CBOR envelope this decoder reads.
// The `.kdna` archive uses stored (uncompressed) members (`encodeStored`);
// this reader therefore rejects deflated or zip64 archives instead of
// guessing at a second container dialect.
import {
  unlockPayload,
  validateEnvelope,
  decodeEnvelopeCbor,
  EnvelopeError,
} from './kdna-envelope-aead.mjs';

const CONTAINER_INVALID = 'READER_CONTAINER_INVALID';
const MANIFEST_MEMBER = 'kdna.json';
const PAYLOAD_MEMBER = 'payload.kdnab';
const ZIP_LOCAL = 0x04034b50;
const ZIP_CENTRAL = 0x02014b50;
const ZIP_EOCD = 0x06054b50;
const textDecoder = new TextDecoder('utf-8', {fatal: true});

function containerFail(message) {
  throw new EnvelopeError(CONTAINER_INVALID, message);
}

export function isContainerBytes(bytes) {
  return (
    bytes instanceof Uint8Array &&
    bytes.length > 3 &&
    bytes[0] === 0x50 && bytes[1] === 0x4b && bytes[2] === 0x03 && bytes[3] === 0x04
  );
}

const u16 = (bytes, at) => bytes[at] | (bytes[at + 1] << 8);
const u32 = (bytes, at) =>
  (bytes[at] | (bytes[at + 1] << 8) | (bytes[at + 2] << 16) | (bytes[at + 3] << 24)) >>> 0;

// Minimal central-directory reader for stored-member archives. Every bound is
// checked before use; malformed archives fail closed with READER_CONTAINER_INVALID.
export function readContainerMembers(bytes) {
  if (!isContainerBytes(bytes)) containerFail('Not a .kdna container archive');
  let eocd = -1;
  const floor = Math.max(0, bytes.length - 65557);
  for (let at = bytes.length - 22; at >= floor; at -= 1) {
    if (u32(bytes, at) === ZIP_EOCD) { eocd = at; break; }
  }
  if (eocd < 0) containerFail('Container is missing its central directory');
  const entries = u16(bytes, eocd + 10);
  const directorySize = u32(bytes, eocd + 12);
  const directoryOffset = u32(bytes, eocd + 16);
  if (entries === 0xffff || directorySize === 0xffffffff || directoryOffset === 0xffffffff) {
    containerFail('Zip64 containers are not supported');
  }
  if (directoryOffset + directorySize > bytes.length || entries === 0) {
    containerFail('Container central directory is out of bounds');
  }
  const members = new Map();
  let cursor = directoryOffset;
  for (let index = 0; index < entries; index += 1) {
    if (cursor + 46 > bytes.length || u32(bytes, cursor) !== ZIP_CENTRAL) {
      containerFail('Container central directory is malformed');
    }
    const flags = u16(bytes, cursor + 8);
    const method = u16(bytes, cursor + 10);
    const compressed = u32(bytes, cursor + 20);
    const uncompressed = u32(bytes, cursor + 24);
    const nameLength = u16(bytes, cursor + 28);
    const extraLength = u16(bytes, cursor + 30);
    const commentLength = u16(bytes, cursor + 32);
    const localOffset = u32(bytes, cursor + 42);
    if (flags & 0x9) containerFail('Encrypted or streamed container members are not supported');
    if (method !== 0) containerFail('Container member compression is not supported');
    if (cursor + 46 + nameLength + extraLength + commentLength > bytes.length) {
      containerFail('Container member name is out of bounds');
    }
    let name;
    try {
      name = textDecoder.decode(bytes.subarray(cursor + 46, cursor + 46 + nameLength));
    } catch {
      containerFail('Container member name is not valid UTF-8');
    }
    cursor += 46 + nameLength + extraLength + commentLength;
    if (localOffset + 30 > bytes.length || u32(bytes, localOffset) !== ZIP_LOCAL) {
      containerFail('Container member header is out of bounds');
    }
    const localNameLength = u16(bytes, localOffset + 26);
    const localExtraLength = u16(bytes, localOffset + 28);
    const dataStart = localOffset + 30 + localNameLength + localExtraLength;
    if (dataStart + compressed > bytes.length || compressed !== uncompressed) {
      containerFail('Container member data is out of bounds');
    }
    if (!members.has(name)) members.set(name, Uint8Array.from(bytes.subarray(dataStart, dataStart + compressed)));
  }
  return members;
}

// Locate the protected entry and derive the AAD context from the container
// manifest, mirroring the Core producer's declaration rules exactly:
// payload.encrypted === true, access === 'licensed', encryption.profile
// 'kdna.envelope.aead' @ 0.1.0, encrypted_entries exactly ['payload.kdnab'],
// entitlement.profile 'password'. Profile/version mismatches surface through
// the RFC-0018 closed codes; structural mismatches use the reader-owned
// READER_CONTAINER_INVALID code.
export function locateProtectedEntry(bytes) {
  const members = readContainerMembers(bytes);
  const manifestBytes = members.get(MANIFEST_MEMBER);
  if (!manifestBytes) containerFail('Container is missing kdna.json');
  const payloadBytes = members.get(PAYLOAD_MEMBER);
  if (!payloadBytes) containerFail('Container is missing payload.kdnab');
  let manifest;
  try {
    manifest = JSON.parse(textDecoder.decode(manifestBytes));
  } catch {
    containerFail('Container manifest is not valid UTF-8 JSON');
  }
  if (!manifest || typeof manifest !== 'object' || Array.isArray(manifest)) {
    containerFail('Container manifest is not an object');
  }
  const declaration = manifest.encryption;
  if (
    manifest.payload?.encrypted !== true ||
    !declaration || typeof declaration !== 'object' || Array.isArray(declaration) ||
    manifest.access !== 'licensed' || typeof manifest.asset_uid !== 'string'
  ) {
    containerFail('Container manifest does not declare an unlockable protected payload');
  }
  if (declaration.profile !== 'kdna.envelope.aead') {
    throw new EnvelopeError(
      'KDNA_ENVELOPE_PROFILE_UNSUPPORTED',
      `Unsupported protection profile: ${String(declaration.profile)}`
    );
  }
  if (declaration.profile_version !== '0.1.0') {
    throw new EnvelopeError(
      'KDNA_ENVELOPE_VERSION_UNSUPPORTED',
      `Unsupported protection profile version: ${String(declaration.profile_version)}`
    );
  }
  if (
    JSON.stringify(declaration.encrypted_entries) !== '["payload.kdnab"]' ||
    manifest.entitlement?.profile !== 'password'
  ) {
    containerFail('Container manifest declares an unsupported protected entry set or entitlement');
  }
  if (typeof manifest.asset_id !== 'string' || typeof manifest.version !== 'string') {
    containerFail('Container manifest identity fields are incomplete');
  }
  return {
    envelopeBytes: payloadBytes,
    manifest,
    context: {
      asset_uid: manifest.asset_uid,
      asset_id: manifest.asset_id,
      asset_version: manifest.version,
      entry_path: PAYLOAD_MEMBER,
      access_mode: 'licensed',
      entitlement_profile: 'password',
    },
  };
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
  }));
  return {slots, context};
}

// Adapter for the renderer seam (`protection.mjs` registerUnlock), matching the
// documented W-1 consumer shape:
//   unlockAsset({ envelopeBytes, password, context, slotIndex }) -> { plaintext, observation }
// A bare CBOR envelope is passed through unchanged; `.kdna` container bytes are
// first reduced to the protected entry, with the AAD context derived from the
// container manifest. Explicit slot selection only — never an automatic fallback.
export function createUnlockAdapter({capabilities = {argon2id: true}} = {}) {
  return Object.freeze({
    async unlockAsset({envelopeBytes, password, context = null, slotIndex = 0}) {
      let envelope = envelopeBytes;
      let aadContext = context;
      if (isContainerBytes(envelopeBytes)) {
        const located = locateProtectedEntry(envelopeBytes);
        envelope = located.envelopeBytes;
        aadContext = located.context;
      }
      return unlockPayload({envelope, password, context: aadContext, slotIndex, capabilities});
    },
    async inspect({envelopeBytes}) {
      return inspectUnlock(envelopeBytes);
    },
  });
}
