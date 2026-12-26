// Pure, cipher-free RFC-0018 container, canonical CBOR, validation, AAD, and
// diagnostic helpers shared between the built-in pure-JS unlock adapter and the
// host-only native-crypto unlock adapter (`unlock-adapter-host-only.mjs`).
//
// This module MUST remain strictly free of cryptographic libraries (`@noble/*`),
// Node builtins, and `kdna-envelope-aead.mjs` so native hosts (such as iOS
// Swift `NativeCryptoBridge` under UP-01) can enforce every RFC-0018 structural
// check in JS while keeping all KDF/AEAD primitives and key material native.

export const PROFILE = 'kdna.envelope.aead';
export const PROFILE_VERSION = '0.1.0';

const CONTAINER_INVALID = 'READER_CONTAINER_INVALID';
const MANIFEST_MEMBER = 'kdna.json';
const PAYLOAD_MEMBER = 'payload.kdnab';
const ZIP_LOCAL = 0x04034b50;
const ZIP_CENTRAL = 0x02014b50;
const ZIP_EOCD = 0x06054b50;
const ZIP_METHOD_STORED = 0;
const ZIP_METHOD_DEFLATE = 8;
export const MAX_MEMBER_UNCOMPRESSED_BYTES = 16 * 1024 * 1024;
export const MAX_ARCHIVE_UNCOMPRESSED_BYTES = 24 * 1024 * 1024;
export const MAX_ENVELOPE_CBOR_BYTES = 24 * 1024 * 1024;
export const MAX_COMPRESSION_RATIO = 100;
const COMPRESSION_RATIO_THRESHOLD_BYTES = 65_536;
const MAX_ARCHIVE_ENTRIES = 1024;
const MAX_MEMBER_COMPRESSED_BYTES = MAX_MEMBER_UNCOMPRESSED_BYTES + 65_536;
const MAX_PAYLOAD_COMPRESSED_BYTES = MAX_ENVELOPE_CBOR_BYTES + 65_536;
const CBOR_LIMIT = MAX_ENVELOPE_CBOR_BYTES;
const CBOR_MAX_ITEMS = 100000;
const CBOR_MAX_DEPTH = 16;

const KDF_PROFILES = Object.freeze(['scrypt-sha256', 'argon2id']);
const ENVELOPE_FIELDS = Object.freeze([
  'profile',
  'profile_version',
  'alg',
  'key_wrapping',
  'kdf_profile',
  'key_slots',
  'iv',
  'tag',
  'ciphertext',
]);
const SLOT_FIELDS = Object.freeze(['slot', 'kdf_profile', 'kdf_params', 'wrap', 'wrapped_key']);

export const RFC0018_ERROR_CODES = Object.freeze(new Set([
  'KDNA_ENVELOPE_PROFILE_UNSUPPORTED',
  'KDNA_ENVELOPE_VERSION_UNSUPPORTED',
  'KDNA_ENVELOPE_ALG_UNSUPPORTED',
  'KDNA_ENVELOPE_WRAP_UNSUPPORTED',
  'KDNA_ENVELOPE_NO_SLOTS',
  'KDNA_ENVELOPE_KDF_MISMATCH',
  'KDNA_KDF_UNSUPPORTED',
  'KDNA_KDF_PARAMS_INVALID',
  'KDNA_ENVELOPE_FIELD_LENGTH',
  'KDNA_ENVELOPE_SHAPE_INVALID',
  'KDNA_KW_INTEGRITY',
  'KDNA_GCM_AUTH_FAILED',
]));

const textDecoder = new TextDecoder('utf-8', {fatal: true});
const textEncoder = new TextEncoder();

export class EnvelopeError extends Error {
  constructor(code, message, field) {
    super(message);
    this.name = 'EnvelopeError';
    this.code = code;
    if (field !== undefined) this.field = field;
  }
}

function fail(ErrorClass, code, message, field) {
  throw new ErrorClass(code, message, field);
}

export function bytesToBase64(bytes) {
  let binary = '';
  const chunk = 0x8000;
  for (let index = 0; index < bytes.length; index += chunk) {
    binary += String.fromCharCode.apply(null, bytes.subarray(index, index + chunk));
  }
  return btoa(binary);
}

export function decodedCanonicalBase64(
  value,
  field,
  length,
  code = 'KDNA_ENVELOPE_FIELD_LENGTH',
  ErrorClass = EnvelopeError,
) {
  let bytes = null;
  if (typeof value === 'string') {
    try {
      const binary = atob(value);
      bytes = Uint8Array.from(binary, (character) => character.charCodeAt(0));
    } catch {
      bytes = null;
    }
  }
  if (!bytes || bytesToBase64(bytes) !== value || (length !== undefined && bytes.length !== length)) {
    fail(
      ErrorClass,
      code,
      `${field} must be canonical base64${length === undefined ? '' : ` of ${length} bytes`}`,
      field,
    );
  }
  return bytes;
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

const CRC32_TABLE = new Uint32Array(256);
for (let index = 0; index < 256; index += 1) {
  let value = index;
  for (let bit = 0; bit < 8; bit += 1) {
    value = (value & 1) ? (0xedb88320 ^ (value >>> 1)) : (value >>> 1);
  }
  CRC32_TABLE[index] = value >>> 0;
}

function crc32(bytes) {
  let crc = 0xffffffff;
  for (let index = 0; index < bytes.length; index += 1) {
    crc = CRC32_TABLE[(crc ^ bytes[index]) & 0xff] ^ (crc >>> 8);
  }
  return (crc ^ 0xffffffff) >>> 0;
}

// RFC 1951 raw DEFLATE static tables and bounded synchronous inflater.
const DEFLATE_CODE_LENGTH_ORDER = Object.freeze([
  16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15,
]);
const DEFLATE_LEN_BASE = Object.freeze([
  3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31,
  35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258,
]);
const DEFLATE_LEN_EXTRA = Object.freeze([
  0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2,
  3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0,
]);
const DEFLATE_DIST_BASE = Object.freeze([
  1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193,
  257, 385, 513, 769, 1025, 1537, 2049, 3073, 4097, 6145, 8193, 12289, 16385, 24577,
]);
const DEFLATE_DIST_EXTRA = Object.freeze([
  0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6,
  7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13,
]);

let cachedFixedTables = null;

function buildHuffmanTable(lengths, numSymbols, mode, ErrorClass) {
  const counts = new Int32Array(16);
  let nonZero = 0;
  let maxLen = 0;
  for (let index = 0; index < numSymbols; index += 1) {
    const len = lengths[index];
    if (len < 0 || len > 15) {
      fail(ErrorClass, CONTAINER_INVALID, 'Invalid DEFLATE Huffman code length');
    }
    counts[len] += 1;
    if (len > 0) {
      nonZero += 1;
      if (len > maxLen) maxLen = len;
    }
  }
  if (nonZero === 0) {
    if (mode !== 'allowSingleOrEmpty') {
      fail(ErrorClass, CONTAINER_INVALID, 'Empty DEFLATE Huffman table');
    }
    return {counts, symbols: new Int32Array(0), maxLen: 0, fast: null, fastBits: 0, fastMask: 0};
  }
  let left = 1;
  for (let len = 1; len <= 15; len += 1) {
    left = (left << 1) - counts[len];
    if (left < 0) {
      fail(ErrorClass, CONTAINER_INVALID, 'Over-subscribed DEFLATE Huffman table');
    }
  }
  if (left > 0) {
    if (mode === 'complete' || nonZero !== 1 || counts[1] !== 1) {
      fail(ErrorClass, CONTAINER_INVALID, 'Incomplete DEFLATE Huffman table');
    }
  }
  const offsets = new Int32Array(16);
  for (let len = 1; len < 15; len += 1) {
    offsets[len + 1] = offsets[len] + counts[len];
  }
  const symbols = new Int32Array(nonZero);
  for (let sym = 0; sym < numSymbols; sym += 1) {
    const len = lengths[sym];
    if (len !== 0) {
      symbols[offsets[len]] = sym;
      offsets[len] += 1;
    }
  }
  const fastBits = Math.min(9, maxLen);
  const fastSize = 1 << fastBits;
  const fast = new Int32Array(fastSize);
  let code = 0;
  let symIndex = 0;
  for (let len = 1; len <= fastBits; len += 1) {
    const count = counts[len];
    for (let index = 0; index < count; index += 1) {
      const sym = symbols[symIndex];
      symIndex += 1;
      let reversed = 0;
      for (let bit = 0; bit < len; bit += 1) {
        reversed = (reversed << 1) | ((code >>> bit) & 1);
      }
      const entry = (len << 16) | sym;
      const step = 1 << len;
      for (let slot = reversed; slot < fastSize; slot += step) {
        fast[slot] = entry;
      }
      code += 1;
    }
    code <<= 1;
  }
  return {counts, symbols, maxLen, fast, fastBits, fastMask: fastSize - 1};
}

function getFixedHuffmanTables(ErrorClass) {
  if (!cachedFixedTables) {
    const litLenLengths = new Uint8Array(288);
    litLenLengths.fill(8, 0, 144);
    litLenLengths.fill(9, 144, 256);
    litLenLengths.fill(7, 256, 280);
    litLenLengths.fill(8, 280, 288);
    const distLengths = new Uint8Array(32);
    distLengths.fill(5);
    cachedFixedTables = {
      litLen: buildHuffmanTable(litLenLengths, 288, 'complete', ErrorClass),
      dist: buildHuffmanTable(distLengths, 32, 'complete', ErrorClass),
    };
  }
  return cachedFixedTables;
}

function inflateRaw(input, maxOutput, ErrorClass = EnvelopeError) {
  if (
    !(input instanceof Uint8Array) ||
    input.length === 0 ||
    !Number.isSafeInteger(maxOutput) ||
    maxOutput < 0
  ) {
    fail(ErrorClass, CONTAINER_INVALID, 'Invalid DEFLATE member input');
  }
  const maxRatioOutput = Math.max(COMPRESSION_RATIO_THRESHOLD_BYTES, input.length * MAX_COMPRESSION_RATIO);
  const hardLimit = Math.min(maxOutput, maxRatioOutput);
  let bytePos = 0;
  let bitBuf = 0;
  let bitCount = 0;

  function readBits(count) {
    if (count === 0) return 0;
    while (bitCount < count) {
      if (bytePos >= input.length) {
        fail(ErrorClass, CONTAINER_INVALID, 'Truncated DEFLATE stream');
      }
      bitBuf |= input[bytePos] << bitCount;
      bytePos += 1;
      bitCount += 8;
    }
    const value = bitBuf & ((1 << count) - 1);
    bitBuf >>>= count;
    bitCount -= count;
    return value;
  }

  function alignToByte() {
    const drop = bitCount & 7;
    if (drop > 0) {
      bitBuf >>>= drop;
      bitCount -= drop;
    }
    while (bitCount >= 8) {
      bitCount -= 8;
      bytePos -= 1;
    }
    bitBuf = 0;
    bitCount = 0;
  }

  function decodeSymbol(table) {
    if (table.maxLen === 0) {
      fail(ErrorClass, CONTAINER_INVALID, 'Invalid DEFLATE Huffman symbol');
    }
    while (bitCount < 15 && bytePos < input.length) {
      bitBuf |= input[bytePos] << bitCount;
      bytePos += 1;
      bitCount += 8;
    }
    const fastEntry = table.fast[bitBuf & table.fastMask];
    if (fastEntry !== 0) {
      const len = fastEntry >>> 16;
      if (len <= bitCount) {
        bitBuf >>>= len;
        bitCount -= len;
        return fastEntry & 0xffff;
      }
      fail(ErrorClass, CONTAINER_INVALID, 'Truncated DEFLATE stream');
    }
    let code = 0;
    let first = 0;
    let index = 0;
    for (let len = 1; len <= table.maxLen; len += 1) {
      if (bitCount === 0) {
        if (bytePos >= input.length) {
          fail(ErrorClass, CONTAINER_INVALID, 'Truncated DEFLATE stream');
        }
        bitBuf = input[bytePos];
        bytePos += 1;
        bitCount = 8;
      }
      code |= bitBuf & 1;
      bitBuf >>>= 1;
      bitCount -= 1;
      const count = table.counts[len];
      if (code - count < first) {
        return table.symbols[index + (code - first)];
      }
      index += count;
      first = (first + count) << 1;
      code <<= 1;
    }
    fail(ErrorClass, CONTAINER_INVALID, 'Invalid DEFLATE Huffman code');
  }

  let capacity = Math.min(hardLimit, Math.max(256, input.length * 2));
  let out = new Uint8Array(capacity);
  let outPos = 0;

  function ensureOut(add) {
    const needed = outPos + add;
    if (needed > hardLimit) {
      fail(ErrorClass, CONTAINER_INVALID, 'Container member exceeds uncompressed size or compression ratio limit');
    }
    if (needed <= out.length) return;
    let nextCapacity = out.length === 0 ? 256 : out.length;
    while (nextCapacity < needed) {
      nextCapacity = Math.min(hardLimit, nextCapacity * 2);
    }
    const grown = new Uint8Array(nextCapacity);
    grown.set(out.subarray(0, outPos), 0);
    out = grown;
  }

  let isFinal = 0;
  do {
    isFinal = readBits(1);
    const blockType = readBits(2);
    if (blockType === 0) {
      alignToByte();
      if (bytePos + 4 > input.length) {
        fail(ErrorClass, CONTAINER_INVALID, 'Truncated DEFLATE stored block header');
      }
      const len = input[bytePos] | (input[bytePos + 1] << 8);
      const nlen = input[bytePos + 2] | (input[bytePos + 3] << 8);
      bytePos += 4;
      if ((len ^ 0xffff) !== nlen) {
        fail(ErrorClass, CONTAINER_INVALID, 'Invalid DEFLATE stored block length complement');
      }
      if (bytePos + len > input.length) {
        fail(ErrorClass, CONTAINER_INVALID, 'Truncated DEFLATE stored block payload');
      }
      if (len > 0) {
        ensureOut(len);
        out.set(input.subarray(bytePos, bytePos + len), outPos);
        outPos += len;
        bytePos += len;
      }
    } else if (blockType === 1 || blockType === 2) {
      let litLenTable;
      let distTable;
      if (blockType === 1) {
        const fixed = getFixedHuffmanTables(ErrorClass);
        litLenTable = fixed.litLen;
        distTable = fixed.dist;
      } else {
        const hlit = readBits(5) + 257;
        const hdist = readBits(5) + 1;
        const hclen = readBits(4) + 4;
        if (hlit > 286 || hdist > 30) {
          fail(ErrorClass, CONTAINER_INVALID, 'Invalid DEFLATE dynamic Huffman header');
        }
        const codeLenLengths = new Uint8Array(19);
        for (let index = 0; index < hclen; index += 1) {
          codeLenLengths[DEFLATE_CODE_LENGTH_ORDER[index]] = readBits(3);
        }
        const codeLenTable = buildHuffmanTable(codeLenLengths, 19, 'complete', ErrorClass);
        const totalCodes = hlit + hdist;
        const lengths = new Uint8Array(totalCodes);
        let index = 0;
        while (index < totalCodes) {
          const sym = decodeSymbol(codeLenTable);
          if (sym < 16) {
            lengths[index] = sym;
            index += 1;
          } else if (sym === 16) {
            if (index === 0) {
              fail(ErrorClass, CONTAINER_INVALID, 'Invalid DEFLATE code length repeat');
            }
            const repeat = 3 + readBits(2);
            if (index + repeat > totalCodes) {
              fail(ErrorClass, CONTAINER_INVALID, 'DEFLATE code length repeat out of bounds');
            }
            lengths.fill(lengths[index - 1], index, index + repeat);
            index += repeat;
          } else if (sym === 17) {
            const repeat = 3 + readBits(3);
            if (index + repeat > totalCodes) {
              fail(ErrorClass, CONTAINER_INVALID, 'DEFLATE zero length repeat out of bounds');
            }
            index += repeat;
          } else if (sym === 18) {
            const repeat = 11 + readBits(7);
            if (index + repeat > totalCodes) {
              fail(ErrorClass, CONTAINER_INVALID, 'DEFLATE long zero length repeat out of bounds');
            }
            index += repeat;
          } else {
            fail(ErrorClass, CONTAINER_INVALID, 'Invalid DEFLATE code length symbol');
          }
        }
        if (lengths[256] === 0) {
          fail(ErrorClass, CONTAINER_INVALID, 'DEFLATE dynamic block missing end-of-block symbol');
        }
        litLenTable = buildHuffmanTable(lengths.subarray(0, hlit), hlit, 'allowSingle', ErrorClass);
        distTable = buildHuffmanTable(lengths.subarray(hlit, totalCodes), hdist, 'allowSingleOrEmpty', ErrorClass);
      }

      for (;;) {
        const sym = decodeSymbol(litLenTable);
        if (sym < 256) {
          ensureOut(1);
          out[outPos] = sym;
          outPos += 1;
        } else if (sym === 256) {
          break;
        } else if (sym <= 285) {
          const lenIdx = sym - 257;
          const length = DEFLATE_LEN_BASE[lenIdx] + readBits(DEFLATE_LEN_EXTRA[lenIdx]);
          const distSym = decodeSymbol(distTable);
          if (distSym >= 30) {
            fail(ErrorClass, CONTAINER_INVALID, 'Invalid DEFLATE distance symbol');
          }
          const distance = DEFLATE_DIST_BASE[distSym] + readBits(DEFLATE_DIST_EXTRA[distSym]);
          if (distance > outPos) {
            fail(ErrorClass, CONTAINER_INVALID, 'Invalid DEFLATE back-reference distance');
          }
          ensureOut(length);
          let src = outPos - distance;
          if (distance >= length) {
            out.set(out.subarray(src, src + length), outPos);
            outPos += length;
          } else {
            for (let copy = 0; copy < length; copy += 1) {
              out[outPos] = out[src];
              outPos += 1;
              src += 1;
            }
          }
        } else {
          fail(ErrorClass, CONTAINER_INVALID, 'Invalid DEFLATE literal/length symbol');
        }
      }
    } else {
      fail(ErrorClass, CONTAINER_INVALID, 'Invalid DEFLATE block type');
    }
  } while (!isFinal);

  alignToByte();
  if (bytePos !== input.length) {
    fail(ErrorClass, CONTAINER_INVALID, 'Trailing bytes after DEFLATE stream');
  }
  return outPos === out.length ? out : out.slice(0, outPos);
}

// Strict central-directory reader for STORED (0) and DEFLATE (8) archives.
// Every bound, local header consistency invariant, overlap check, and anti-ZIP-bomb
// limit is enforced fail-closed with READER_CONTAINER_INVALID.
export function readContainerMembers(bytes, ErrorClass = EnvelopeError) {
  if (!isContainerBytes(bytes) || bytes.length < 22) {
    fail(ErrorClass, CONTAINER_INVALID, 'Not a .kdna container archive');
  }
  let eocd = -1;
  const floor = Math.max(0, bytes.length - 65557);
  for (let at = bytes.length - 22; at >= floor; at -= 1) {
    if (u32(bytes, at) === ZIP_EOCD && at + 22 + u16(bytes, at + 20) === bytes.length) {
      eocd = at;
      break;
    }
  }
  if (eocd < 0) fail(ErrorClass, CONTAINER_INVALID, 'Container is missing its central directory');
  const diskNumber = u16(bytes, eocd + 4);
  const centralDisk = u16(bytes, eocd + 6);
  const diskEntries = u16(bytes, eocd + 8);
  const entries = u16(bytes, eocd + 10);
  const directorySize = u32(bytes, eocd + 12);
  const directoryOffset = u32(bytes, eocd + 16);
  if (entries === 0xffff || directorySize === 0xffffffff || directoryOffset === 0xffffffff) {
    fail(ErrorClass, CONTAINER_INVALID, 'Zip64 containers are not supported');
  }
  if (diskNumber !== 0 || centralDisk !== 0 || diskEntries !== entries) {
    fail(ErrorClass, CONTAINER_INVALID, 'Multi-disk containers are not supported');
  }
  const directoryEnd = directoryOffset + directorySize;
  if (entries === 0 || entries > MAX_ARCHIVE_ENTRIES || directoryEnd > eocd) {
    fail(ErrorClass, CONTAINER_INVALID, 'Container central directory is out of bounds');
  }
  const members = new Map();
  const ranges = [];
  let cursor = directoryOffset;
  let totalUncompressed = 0;
  for (let index = 0; index < entries; index += 1) {
    if (cursor + 46 > directoryEnd || u32(bytes, cursor) !== ZIP_CENTRAL) {
      fail(ErrorClass, CONTAINER_INVALID, 'Container central directory is malformed');
    }
    const flags = u16(bytes, cursor + 8);
    const method = u16(bytes, cursor + 10);
    const crc = u32(bytes, cursor + 16);
    const compressed = u32(bytes, cursor + 20);
    const uncompressed = u32(bytes, cursor + 24);
    const nameLength = u16(bytes, cursor + 28);
    const extraLength = u16(bytes, cursor + 30);
    const commentLength = u16(bytes, cursor + 32);
    const diskStart = u16(bytes, cursor + 34);
    const localOffset = u32(bytes, cursor + 42);
    if (compressed === 0xffffffff || uncompressed === 0xffffffff || localOffset === 0xffffffff) {
      fail(ErrorClass, CONTAINER_INVALID, 'Zip64 containers are not supported');
    }
    if (diskStart !== 0) {
      fail(ErrorClass, CONTAINER_INVALID, 'Multi-disk containers are not supported');
    }
    if (flags & 0x9) {
      fail(ErrorClass, CONTAINER_INVALID, 'Encrypted or streamed container members are not supported');
    }
    if (method !== ZIP_METHOD_STORED && method !== ZIP_METHOD_DEFLATE) {
      fail(ErrorClass, CONTAINER_INVALID, 'Container member compression method is not supported');
    }
    if (cursor + 46 + nameLength + extraLength + commentLength > directoryEnd) {
      fail(ErrorClass, CONTAINER_INVALID, 'Container member name is out of bounds');
    }
    const nameBytes = bytes.subarray(cursor + 46, cursor + 46 + nameLength);
    let name;
    try {
      name = textDecoder.decode(nameBytes);
    } catch {
      fail(ErrorClass, CONTAINER_INVALID, 'Container member name is not valid UTF-8');
    }
    if (name.length === 0 || members.has(name)) {
      fail(ErrorClass, CONTAINER_INVALID, 'Container member name is empty or duplicated');
    }
    cursor += 46 + nameLength + extraLength + commentLength;
    if (localOffset + 30 > directoryOffset || u32(bytes, localOffset) !== ZIP_LOCAL) {
      fail(ErrorClass, CONTAINER_INVALID, 'Container member header is out of bounds');
    }
    const localFlags = u16(bytes, localOffset + 6);
    const localMethod = u16(bytes, localOffset + 8);
    const localCrc = u32(bytes, localOffset + 14);
    const localCompressed = u32(bytes, localOffset + 18);
    const localUncompressed = u32(bytes, localOffset + 22);
    const localNameLength = u16(bytes, localOffset + 26);
    const localExtraLength = u16(bytes, localOffset + 28);
    if ((localFlags & 0x9) !== 0 || localMethod !== method) {
      fail(ErrorClass, CONTAINER_INVALID, 'Container local header does not match central directory');
    }
    if (
      localCompressed !== compressed ||
      localUncompressed !== uncompressed ||
      localCrc !== crc
    ) {
      fail(ErrorClass, CONTAINER_INVALID, 'Container local header metadata mismatches central directory');
    }
    const dataStart = localOffset + 30 + localNameLength + localExtraLength;
    const dataEnd = dataStart + compressed;
    if (
      localNameLength !== nameLength ||
      localOffset + 30 + localNameLength > directoryOffset ||
      dataEnd > directoryOffset
    ) {
      fail(ErrorClass, CONTAINER_INVALID, 'Container member data is out of bounds');
    }
    for (let byteIndex = 0; byteIndex < nameLength; byteIndex += 1) {
      if (bytes[localOffset + 30 + byteIndex] !== nameBytes[byteIndex]) {
        fail(ErrorClass, CONTAINER_INVALID, 'Container local member name does not match central directory');
      }
    }
    for (let rangeIndex = 0; rangeIndex < ranges.length; rangeIndex += 1) {
      const [start, end] = ranges[rangeIndex];
      if (localOffset < end && dataEnd > start) {
        fail(ErrorClass, CONTAINER_INVALID, 'Container member entries overlap');
      }
    }
    ranges.push([localOffset, dataEnd]);

    const memberMaxUncompressed = name === PAYLOAD_MEMBER
      ? MAX_ENVELOPE_CBOR_BYTES
      : MAX_MEMBER_UNCOMPRESSED_BYTES;
    const memberMaxCompressed = name === PAYLOAD_MEMBER
      ? MAX_PAYLOAD_COMPRESSED_BYTES
      : MAX_MEMBER_COMPRESSED_BYTES;
    if (compressed > memberMaxCompressed || uncompressed > memberMaxUncompressed) {
      fail(ErrorClass, CONTAINER_INVALID, 'Container member exceeds maximum allowed size');
    }
    const remainingArchiveBudget = MAX_ARCHIVE_UNCOMPRESSED_BYTES - totalUncompressed;
    if (uncompressed > remainingArchiveBudget) {
      fail(ErrorClass, CONTAINER_INVALID, 'Container archive exceeds maximum total uncompressed size');
    }

    let memberBytes;
    if (method === ZIP_METHOD_STORED) {
      if (compressed !== uncompressed) {
        fail(ErrorClass, CONTAINER_INVALID, 'Container stored member size mismatch');
      }
      memberBytes = Uint8Array.from(bytes.subarray(dataStart, dataEnd));
    } else {
      if (compressed === 0) {
        fail(ErrorClass, CONTAINER_INVALID, 'Compressed container member cannot be empty');
      }
      if (
        uncompressed > COMPRESSION_RATIO_THRESHOLD_BYTES &&
        uncompressed > compressed * MAX_COMPRESSION_RATIO
      ) {
        fail(ErrorClass, CONTAINER_INVALID, 'Container member exceeds maximum compression ratio');
      }
      const maxOutput = Math.min(memberMaxUncompressed, remainingArchiveBudget, uncompressed);
      memberBytes = inflateRaw(bytes.subarray(dataStart, dataEnd), maxOutput, ErrorClass);
      if (memberBytes.length !== uncompressed) {
        fail(ErrorClass, CONTAINER_INVALID, 'Inflated container member length mismatches declared size');
      }
    }
    if (crc32(memberBytes) !== crc) {
      fail(ErrorClass, CONTAINER_INVALID, 'Container member CRC-32 verification failed');
    }
    totalUncompressed += memberBytes.length;
    members.set(name, memberBytes);
  }
  if (cursor !== directoryEnd) {
    fail(ErrorClass, CONTAINER_INVALID, 'Container central directory has trailing bytes');
  }
  return members;
}

// Locate the protected entry and derive the AAD context from the container
// manifest, mirroring the Core producer's declaration rules exactly.
export function locateProtectedEntry(bytes, ErrorClass = EnvelopeError) {
  const members = readContainerMembers(bytes, ErrorClass);
  const manifestBytes = members.get(MANIFEST_MEMBER);
  if (!manifestBytes) fail(ErrorClass, CONTAINER_INVALID, 'Container is missing kdna.json');
  const payloadBytes = members.get(PAYLOAD_MEMBER);
  if (!payloadBytes) fail(ErrorClass, CONTAINER_INVALID, 'Container is missing payload.kdnab');
  let manifest;
  try {
    manifest = JSON.parse(textDecoder.decode(manifestBytes));
  } catch {
    fail(ErrorClass, CONTAINER_INVALID, 'Container manifest is not valid UTF-8 JSON');
  }
  if (!manifest || typeof manifest !== 'object' || Array.isArray(manifest)) {
    fail(ErrorClass, CONTAINER_INVALID, 'Container manifest is not an object');
  }
  const declaration = manifest.encryption;
  if (
    manifest.payload?.encrypted !== true ||
    !declaration || typeof declaration !== 'object' || Array.isArray(declaration) ||
    manifest.access !== 'licensed' || typeof manifest.asset_uid !== 'string'
  ) {
    fail(ErrorClass, CONTAINER_INVALID, 'Container manifest does not declare an unlockable protected payload');
  }
  if (declaration.profile !== PROFILE) {
    fail(
      ErrorClass,
      'KDNA_ENVELOPE_PROFILE_UNSUPPORTED',
      `Unsupported protection profile: ${String(declaration.profile)}`,
    );
  }
  if (declaration.profile_version !== PROFILE_VERSION) {
    fail(
      ErrorClass,
      'KDNA_ENVELOPE_VERSION_UNSUPPORTED',
      `Unsupported protection profile version: ${String(declaration.profile_version)}`,
    );
  }
  if (
    JSON.stringify(declaration.encrypted_entries) !== '["payload.kdnab"]' ||
    manifest.entitlement?.profile !== 'password'
  ) {
    fail(ErrorClass, CONTAINER_INVALID, 'Container manifest declares an unsupported protected entry set or entitlement');
  }
  if (typeof manifest.asset_id !== 'string' || typeof manifest.version !== 'string') {
    fail(ErrorClass, CONTAINER_INVALID, 'Container manifest identity fields are incomplete');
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

// Strict canonical CBOR decoder for envelope objects matching RFC-0018
// (`kdna.envelope.aead/0.1.0`): majors {0,3,4,5}, minimal-width heads,
// canonical length-first unique UTF-8 map keys, bounded size/items/depth.
export function decodeEnvelopeCbor(bytes, ErrorClass = EnvelopeError) {
  if (!(bytes instanceof Uint8Array) || bytes.length === 0 || bytes.length > CBOR_LIMIT) {
    fail(ErrorClass, 'KDNA_ENVELOPE_SHAPE_INVALID', 'CBOR envelope must be a non-empty bounded byte string');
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
      fail(ErrorClass, 'KDNA_ENVELOPE_SHAPE_INVALID', 'CBOR exceeds the frozen envelope domain');
    }
    const first = view[offset];
    offset += 1;
    const major = first >> 5;
    const additional = first & 31;
    if (![0, 3, 4, 5].includes(major) || additional > 27) {
      fail(ErrorClass, 'KDNA_ENVELOPE_SHAPE_INVALID', 'Unsupported CBOR item in the envelope domain');
    }
    let length = additional;
    if (additional >= 24) {
      const width = 2 ** (additional - 24);
      if (offset + width > view.length) fail(ErrorClass, 'KDNA_ENVELOPE_SHAPE_INVALID', 'Truncated CBOR');
      length = 0;
      for (let index = 0; index < width; index += 1) length = length * 256 + view[offset + index];
      offset += width;
      if (!Number.isSafeInteger(length) || length < (width === 1 ? 24 : 2 ** (8 * (width / 2)))) {
        fail(ErrorClass, 'KDNA_ENVELOPE_SHAPE_INVALID', 'Non-minimal CBOR head');
      }
    }
    if (major === 0) return length;
    if (major === 3) {
      if (length > CBOR_LIMIT || offset + length > view.length) {
        fail(ErrorClass, 'KDNA_ENVELOPE_SHAPE_INVALID', 'Truncated CBOR text');
      }
      let value;
      try {
        value = textDecoder.decode(view.subarray(offset, offset + length));
      } catch {
        fail(ErrorClass, 'KDNA_ENVELOPE_SHAPE_INVALID', 'CBOR text must be valid UTF-8');
      }
      offset += length;
      return value;
    }
    if (length > CBOR_MAX_ITEMS) {
      fail(ErrorClass, 'KDNA_ENVELOPE_SHAPE_INVALID', 'CBOR container exceeds the frozen envelope domain');
    }
    if (major === 4) return Array.from({length}, () => read(depth + 1));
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
        fail(ErrorClass, 'KDNA_ENVELOPE_SHAPE_INVALID', 'CBOR map keys must be unique text in canonical order');
      }
      prior = encoded;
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
  if (offset !== view.length) fail(ErrorClass, 'KDNA_ENVELOPE_SHAPE_INVALID', 'Trailing CBOR bytes');
  return value;
}

function checkKdfProfile(profile, ErrorClass) {
  if (!KDF_PROFILES.includes(profile)) {
    fail(ErrorClass, 'KDNA_KDF_UNSUPPORTED', `Unsupported KDF profile: ${String(profile)}`);
  }
}

export function validateKdfParams(slot, ErrorClass = EnvelopeError) {
  checkKdfProfile(slot?.kdf_profile, ErrorClass);
  const params = slot.kdf_params;
  const fixed =
    slot.kdf_profile === 'scrypt-sha256'
      ? {N: 32768, r: 8, p: 1}
      : {t: 3, m: 65536, p: 4, dkLen: 32};
  const fields = [...Object.keys(fixed), 'salt'];
  if (
    !params ||
    typeof params !== 'object' ||
    Array.isArray(params) ||
    Object.keys(params).length !== fields.length ||
    Object.keys(params).some((key) => !fields.includes(key)) ||
    Object.entries(fixed).some(([key, value]) => params[key] !== value)
  ) {
    fail(ErrorClass, 'KDNA_KDF_PARAMS_INVALID', `Invalid fixed parameters for ${slot.kdf_profile}`);
  }
  decodedCanonicalBase64(params.salt, 'salt', 16, 'KDNA_KDF_PARAMS_INVALID', ErrorClass);
}

function shapeResidualValid(envelope) {
  if (Object.keys(envelope).some((key) => !ENVELOPE_FIELDS.includes(key))) return false;
  for (const slot of envelope.key_slots) {
    if (slot === null || typeof slot !== 'object' || Array.isArray(slot)) return false;
    if (Object.keys(slot).some((key) => !SLOT_FIELDS.includes(key))) return false;
    if (typeof slot.slot !== 'string' || slot.slot.length === 0) return false;
  }
  return true;
}

export function validateEnvelope(envelope, {slotIndex = 0} = {}, ErrorClass = EnvelopeError) {
  if (envelope?.profile !== PROFILE) {
    fail(
      ErrorClass,
      'KDNA_ENVELOPE_PROFILE_UNSUPPORTED',
      `Unsupported profile: ${String(envelope?.profile)}; supported: ${PROFILE}`,
    );
  }
  if (envelope.profile_version !== PROFILE_VERSION) {
    fail(
      ErrorClass,
      'KDNA_ENVELOPE_VERSION_UNSUPPORTED',
      `Unsupported profile version: ${String(envelope.profile_version)}; supported: ${PROFILE_VERSION}`,
    );
  }
  if (envelope.alg !== 'AES-256-GCM') {
    fail(ErrorClass, 'KDNA_ENVELOPE_ALG_UNSUPPORTED', 'Only AES-256-GCM is supported');
  }
  if (envelope.key_wrapping !== 'AES-256-KW') {
    fail(ErrorClass, 'KDNA_ENVELOPE_WRAP_UNSUPPORTED', 'Only AES-256-KW is supported');
  }
  if (
    !Array.isArray(envelope.key_slots) ||
    envelope.key_slots.length === 0 ||
    !Number.isInteger(slotIndex) ||
    slotIndex < 0 ||
    slotIndex >= envelope.key_slots.length
  ) {
    fail(ErrorClass, 'KDNA_ENVELOPE_NO_SLOTS', 'No key slot exists at the selected index');
  }
  checkKdfProfile(envelope.kdf_profile, ErrorClass);
  for (const slot of envelope.key_slots) checkKdfProfile(slot?.kdf_profile, ErrorClass);
  if (envelope.kdf_profile !== envelope.key_slots[0].kdf_profile) {
    fail(ErrorClass, 'KDNA_ENVELOPE_KDF_MISMATCH', 'Envelope KDF must match the primary key slot');
  }
  decodedCanonicalBase64(envelope.iv, 'iv', 12, 'KDNA_ENVELOPE_FIELD_LENGTH', ErrorClass);
  decodedCanonicalBase64(envelope.tag, 'tag', 16, 'KDNA_ENVELOPE_FIELD_LENGTH', ErrorClass);
  decodedCanonicalBase64(envelope.ciphertext, 'ciphertext', undefined, 'KDNA_ENVELOPE_FIELD_LENGTH', ErrorClass);
  for (const slot of envelope.key_slots) {
    if (slot.wrap !== 'AES-256-KW') {
      fail(ErrorClass, 'KDNA_ENVELOPE_WRAP_UNSUPPORTED', 'Only AES-256-KW slot wrapping is supported');
    }
    decodedCanonicalBase64(slot.wrapped_key, 'wrapped_key', 40, 'KDNA_ENVELOPE_FIELD_LENGTH', ErrorClass);
    validateKdfParams(slot, ErrorClass);
  }
  if (!shapeResidualValid(envelope)) {
    fail(ErrorClass, 'KDNA_ENVELOPE_SHAPE_INVALID', 'Envelope does not match the RFC-0018 schema');
  }
  const slot = envelope.key_slots[slotIndex];
  return {slot, selection: {slotIndex, slot: slot.slot, kdf_profile: slot.kdf_profile}};
}

export function buildCanonicalAad(context, explicitAad, ErrorClass = EnvelopeError) {
  if (typeof explicitAad === 'string') {
    return {aadText: explicitAad, aadBytes: textEncoder.encode(explicitAad)};
  }
  const fields = context ?? {};
  const lines = [
    PROFILE,
    PROFILE_VERSION,
    fields.asset_uid,
    fields.asset_id,
    fields.asset_version,
    fields.entry_path,
    fields.access_mode,
    fields.entitlement_profile,
  ];
  if (lines.some((line) => typeof line !== 'string')) {
    fail(ErrorClass, 'KDNA_ENVELOPE_SHAPE_INVALID', 'AAD context fields must all be strings');
  }
  const aadText = lines.join('\n');
  return {aadText, aadBytes: textEncoder.encode(aadText)};
}

export function normalizeAdapterError(error, fallbackCode, ErrorClass = EnvelopeError) {
  if (error instanceof ErrorClass) return error;
  if (typeof error?.code === 'string' && RFC0018_ERROR_CODES.has(error.code)) {
    return new ErrorClass(error.code, error.message || error.code, error.field);
  }
  return new ErrorClass(fallbackCode, error instanceof Error ? error.message : fallbackCode);
}

export function buildUnlockObservation({selection, now = Date.now}) {
  return {
    kind: 'consumer_unlock_observation',
    profile: PROFILE,
    profile_version: PROFILE_VERSION,
    selection,
    checked_at_ms: now(),
    proof: 'observation_not_authority',
  };
}

export function inspectUnlock(envelopeBytes, ErrorClass = EnvelopeError) {
  let envelope = envelopeBytes;
  let context = null;
  if (isContainerBytes(envelopeBytes)) {
    const located = locateProtectedEntry(envelopeBytes, ErrorClass);
    envelope = located.envelopeBytes;
    context = located.context;
  }
  const parsed = decodeEnvelopeCbor(envelope, ErrorClass);
  validateEnvelope(parsed, {slotIndex: 0}, ErrorClass);
  const slots = parsed.key_slots.map((entry, slotIndex) => ({
    slotIndex,
    slot: entry.slot,
    kdf_profile: entry.kdf_profile,
  }));
  return {slots, context};
}
