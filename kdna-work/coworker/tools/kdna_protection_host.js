'use strict';

/*
 * F4-2a — protected judgment host.
 *
 * One short-lived Node process per protection operation. The Python service
 * resolves the pinned native CLI, Core and Read packages and passes the
 * absolute package directories on argv; this file never probes PATH, npx or a
 * temporary CLI. Secrets arrive only on stdin as JSON and are never written to
 * argv, environment, files, logs or the response.
 *
 * Operations:
 *   create  — protect a normal sections container (device key + optional recovery)
 *   inspect — passwordless inspection of a protected container (digests + slot metadata)
 *   read    — password read through the protected read contract (catalog/whole_asset/exact_selection/expand)
 *   open    — open a protected source for inspection (revision step 1)
 *   revise  — produce a new protected version from explicit edits (step 2)
 *   rewrap  — re-wrap an existing password-protected container into new key slots in memory (zero plaintext on disk)
 *
 * Every result is a single JSON object on stdout. Failure objects carry only a
 * stable code and the core diagnostic; request data and secret bytes never
 * appear in an error.
 */

const fs = require('node:fs');
const path = require('node:path');
const { inflateRawSync } = require('node:zlib');
const { randomUUID } = require('node:crypto');

const MAX_INPUT_BYTES = 64 * 1024 * 1024;

function failure(code, stage, diagnostic) {
  return {
    ok: false,
    code,
    stage: stage || null,
    diagnostic: diagnostic || null,
  };
}

function respond(value) {
  process.stdout.write(JSON.stringify(value));
}

function readRequest() {
  let raw;
  try {
    raw = fs.readFileSync(0, 'utf8');
  } catch {
    return null;
  }
  if (!raw || raw.length > MAX_INPUT_BYTES) return null;
  try {
    const value = JSON.parse(raw);
    return value && typeof value === 'object' && !Array.isArray(value) ? value : null;
  } catch {
    return null;
  }
}

function requireText(value) {
  return typeof value === 'string' && value.length > 0;
}

function requireArray(value) {
  return Array.isArray(value) && value.length > 0;
}

function passwordBytes(value) {
  if (!requireText(value)) return null;
  return Buffer.from(value, 'utf8');
}

function slotsInput(value) {
  if (!Array.isArray(value) || value.length === 0 || value.length > 16) return null;
  const rows = [];
  for (const item of value) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) return null;
    const slot = item.slot;
    const kdf = item.kdf_profile;
    const password = passwordBytes(item.password);
    if (!requireText(slot) || !['scrypt-sha256', 'argon2id'].includes(kdf) || !password) {
      return null;
    }
    rows.push({ slot, kdf_profile: kdf, password });
  }
  return rows;
}

function zero(rows) {
  if (!rows) return;
  for (const row of rows) row.password?.fill(0);
}

function diagnosticOf(result) {
  return result && typeof result.diagnostic === 'object' ? result.diagnostic : null;
}

function codeOf(result) {
  const diagnostic = diagnosticOf(result);
  return diagnostic && typeof diagnostic.code === 'string' ? diagnostic.code : null;
}

function stageOf(result) {
  const diagnostic = diagnosticOf(result);
  return diagnostic && typeof diagnostic.stage === 'string' ? diagnostic.stage : null;
}

function assertToolchain(value) {
  if (!value || typeof value !== 'object') throw new Error('TOOLCHAIN_INVALID');
  for (const key of ['core_dir', 'read_dir', 'binding']) {
    if (!requireText(value[key])) throw new Error('TOOLCHAIN_INVALID');
  }
  if (!fs.existsSync(value.binding)) throw new Error('TOOLCHAIN_INVALID');
}

function loadModules(toolchain) {
  const source = require(path.join(toolchain.core_dir, 'src/public-contract/source-sections-node.js'));
  const protectedSections = require(path.join(toolchain.core_dir, 'src/public-contract/protected-sections-node.js'));
  const readProtected = require(path.join(toolchain.read_dir, 'src/protected-sections-node.js'));
  const binding = JSON.parse(fs.readFileSync(toolchain.binding, 'utf8'));
  if (!binding || typeof binding.tuple !== 'object') throw new Error('TOOLCHAIN_INVALID');
  return { source, protectedSections, readProtected, binding, toolchain };
}

const PROTECTED_PROFILE = 'kdna.protected.logical-payload/0.1.0-candidate';
const PROTECTED_ENVELOPE_PROFILE = 'kdna.envelope.aead';
const PROTECTED_ENVELOPE_VERSION = '0.1.0';
const MAX_INSPECT_BYTES = 25 * 1024 * 1024;
const MAX_MANIFEST_BYTES = 4 * 1024 * 1024;

const SIGNATURE_POLICY = Object.freeze({
  requireSignature: false,
  expectedPublicKeyHex: null,
});

function sourceRequest(tuple, operation, expectedA, timeout) {
  return {
    request_id: `work-protection:${randomUUID()}`,
    tuple,
    operation,
    expected_A: expectedA,
    timeout_ms: timeout,
    signature_policy: SIGNATURE_POLICY,
  };
}

function sourceObservation(context, state) {
  const now = Date.now();
  if (!state.contextId) state.contextId = `host-context:${randomUUID()}`;
  if (!state.epoch) state.epoch = `host-epoch:${randomUUID()}`;
  if (context && context.context_id) state.contextId = context.context_id;
  if (context && context.epoch) state.epoch = context.epoch;
  state.assetDigest = context && context.asset_digest ? context.asset_digest : state.assetDigest;
  if (!state.expiresAt) state.expiresAt = now + 30 * 60 * 1000;
  if (now >= state.expiresAt) state.expiresAt = now + 30 * 60 * 1000;
  return {
    context_id: state.contextId,
    epoch: state.epoch,
    asset_digest: state.assetDigest,
    permission: 'allowed',
    scope: 'complete_source',
    current_ms: now,
    expires_at_ms: state.expiresAt,
    revoked: false,
  };
}

function isPlainObject(value) {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function canonicalJson(value) {
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalJson(item)).join(',')}]`;
  }
  if (isPlainObject(value)) {
    const keys = Object.keys(value).sort();
    return `{${keys.map((k) => `${JSON.stringify(k)}:${canonicalJson(value[k])}`).join(',')}}`;
  }
  return JSON.stringify(value);
}

function validateSelectionObject(value) {
  if (!isPlainObject(value)) return null;
  if (!requireText(value.asset_id) || !requireText(value.asset_version) || !requireArray(value.judgment_ids)) {
    return null;
  }
  if (value.judgment_ids.some((id) => !requireText(id))) return null;
  return {
    asset_id: value.asset_id,
    asset_version: value.asset_version,
    judgment_ids: [...value.judgment_ids],
  };
}

function parseExpandHandle(rawHandle, explicitSelection) {
  if (!isPlainObject(rawHandle)) return null;
  if (!isPlainObject(rawHandle.target) || !requireText(rawHandle.target.kind) || !requireText(rawHandle.target.id)) {
    return null;
  }
  let anchorKind = 'asset';
  let anchorSelection = null;
  if (rawHandle.anchor !== undefined && rawHandle.anchor !== null) {
    if (!isPlainObject(rawHandle.anchor) || !requireText(rawHandle.anchor.kind)) {
      return null;
    }
    if (rawHandle.anchor.kind === 'asset') {
      anchorKind = 'asset';
    } else if (rawHandle.anchor.kind === 'selection_set') {
      const sel = validateSelectionObject(rawHandle.anchor.selection);
      if (!sel) return null;
      anchorKind = 'selection_set';
      anchorSelection = sel;
    } else {
      return null;
    }
  }
  if (explicitSelection !== undefined && explicitSelection !== null) {
    const sel = validateSelectionObject(explicitSelection);
    if (!sel) return null;
    if (anchorKind !== 'selection_set' || canonicalJson(sel) !== canonicalJson(anchorSelection)) {
      return null;
    }
  }
  if (rawHandle.scope !== undefined && rawHandle.scope !== null) {
    if (!Array.isArray(rawHandle.scope) || rawHandle.scope.some((id) => !requireText(id))) {
      return null;
    }
  }
  if (!requireText(rawHandle.asset_id)
      || !requireText(rawHandle.asset_version)
      || !requireText(rawHandle.A)
      || !requireText(rawHandle.C)) {
    return null;
  }
  return {
    target: { kind: rawHandle.target.kind, id: rawHandle.target.id },
    anchorKind,
    anchorSelection,
    assetId: rawHandle.asset_id,
    assetVersion: rawHandle.asset_version,
    expectedA: rawHandle.A,
    expectedC: rawHandle.C,
    scope: Array.isArray(rawHandle.scope) ? [...rawHandle.scope] : null,
    expiresAt: typeof rawHandle.expires_at === 'number' && Number.isFinite(rawHandle.expires_at)
      ? rawHandle.expires_at : null,
  };
}

function readObservation(context, state) {
  const binding = context.binding;
  const handleIssuedAt = context?.request?.handle?.issued_at;
  const now = Number.isSafeInteger(handleIssuedAt) ? Math.max(Date.now(), handleIssuedAt) : Date.now();
  const scopes = new Set(context.projection_scope || []);
  for (const handle of (context.issued_handle_scopes || [])) {
    for (const id of (handle.scope || [])) scopes.add(id);
  }
  return {
    host_id: state.hostId,
    host_epoch: state.hostEpoch,
    decision_id: `decision:${randomUUID()}`,
    request_id: binding.request_id,
    snapshot_id: binding.snapshot_id,
    A: binding.A,
    C: binding.C,
    E: binding.E,
    scope: [...scopes],
    issued_at: now,
    expires_at: now + 10 * 60 * 1000,
    decision: 'allow',
    policy_id: 'policy:kdna-work:protected-read',
    current_ms: now,
    operation_id: binding.operation_id,
    capture_id: binding.capture_id,
    request_digest: binding.request_digest,
    read_intent_digest: binding.read_intent_digest,
    tuple: binding.tuple,
    asset: binding.asset,
  };
}

function writePrivate(file, bytes) {
  fs.writeFileSync(file, bytes, { mode: 0o600, flag: 'wx' });
  fs.chmodSync(file, 0o600);
}

async function operationInspect(modules, request) {
  if (!requireText(request.input)) {
    return failure('KDNA_PROTECTION_INPUT_INVALID', 'input');
  }
  let bytes;
  try {
    const stat = fs.lstatSync(request.input);
    if (!stat.isFile() || stat.isSymbolicLink()) {
      return failure('KDNA_PROTECTION_FILE_INVALID', 'input');
    }
    if (stat.size < 1 || stat.size > MAX_INSPECT_BYTES) {
      return failure('KDNA_PROTECTION_FILE_TOO_LARGE', 'input');
    }
    bytes = fs.readFileSync(request.input);
  } catch {
    return failure('KDNA_PROTECTION_FILE_INVALID', 'input');
  }
  let sectionCommon;
  let container;
  let digests;
  let envelopeCodec;
  try {
    // Passwordless inspection needs the container reader, the core digest
    // definitions and the envelope codec. These are pinned internal files of
    // the same core package used by create/read; a shape change fails closed.
    sectionCommon = require(path.join(modules.toolchain.core_dir, 'src/public-contract/section-common.js'));
    container = require(path.join(modules.toolchain.core_dir, 'src/public-contract/container.js'));
    digests = require(path.join(modules.toolchain.core_dir, 'src/public-contract/digests.js'));
    envelopeCodec = require(path.join(modules.toolchain.core_dir, 'src/public-contract/protection-envelope-codec.js'));
  } catch {
    return failure('KDNA_PROTECTION_INSPECT_UNSUPPORTED', 'inspect');
  }
  try {
    const entries = container.parseContainer(
      new Uint8Array(bytes),
      (raw, maxOutputLength) => inflateRawSync(raw, { maxOutputLength }),
    );
    if (!entries['kdna.json'] || entries['kdna.json'].length > MAX_MANIFEST_BYTES) {
      return failure('KDNA_PROTECTION_MANIFEST_TOO_LARGE', 'inspect');
    }
    const manifest = JSON.parse(Buffer.from(entries['kdna.json']).toString('utf8'));
    if (!manifest || manifest.payload?.encrypted !== true) {
      return failure('KDNA_PROTECTION_NOT_PROTECTED', 'inspect');
    }
    if (manifest.representation_profile !== PROTECTED_PROFILE) {
      return failure('KDNA_PROTECTION_INSPECT_UNSUPPORTED', 'inspect');
    }
    sectionCommon.validate('ProtectedManifest06Candidate', manifest);
    const envelope = envelopeCodec.decodeEnvelope(entries['payload.kdnab']);
    if (!envelope || envelope.profile !== PROTECTED_ENVELOPE_PROFILE
        || envelope.profile_version !== PROTECTED_ENVELOPE_VERSION
        || !Array.isArray(envelope.key_slots) || envelope.key_slots.length < 1) {
      return failure('KDNA_PROTECTION_INSPECT_UNSUPPORTED', 'inspect');
    }
    const slots = [];
    for (let index = 0; index < envelope.key_slots.length; index += 1) {
      const row = envelope.key_slots[index];
      if (!row || typeof row !== 'object' || !requireText(row.slot)
          || !['scrypt-sha256', 'argon2id'].includes(row.kdf_profile)) {
        return failure('KDNA_PROTECTION_INSPECT_UNSUPPORTED', 'inspect');
      }
      slots.push({ index, slot: row.slot, kdf_profile: row.kdf_profile });
    }
    const A = digests.digest(new Uint8Array(bytes));
    const C = digests.digest(digests.contentTreePreimage(entries));
    const E = digests.digest(digests.runtimeEntryPreimage(entries, manifest));
    return {
      ok: true,
      operation: 'inspect',
      protected: true,
      manifest: {
        asset_id: manifest.asset_id,
        version: manifest.version,
        asset_uid: manifest.asset_uid,
      },
      digests: { A, C, E },
      slots,
      has_recovery: slots.some((row) => row.slot === 'recovery'),
    };
  } catch {
    return failure('KDNA_PROTECTION_INSPECT_UNSUPPORTED', 'inspect');
  }
}

async function operationCreate(modules, request) {
  if (!requireText(request.input) || !requireText(request.output) || !requireText(request.asset_uid)) {
    return failure('KDNA_PROTECTION_REQUEST_INVALID', 'input');
  }
  const slots = slotsInput(request.slots);
  if (!slots) return failure('KDNA_PROTECTION_REQUEST_INVALID', 'input');
  const { source, binding } = modules;
  try {
    const admitted = source.admitSourceOperationRequest(
      sourceRequest(binding.tuple, 'protect_source', null, 60_000),
    );
    if (admitted.status !== 'admitted_request') {
      return failure('KDNA_PROTECTION_SOURCE_REJECTED', 'input', diagnosticOf(admitted));
    }
    const authority = source.createNativeSourceOperationAuthority(() => true);
    const options = {
      kind: 'password',
      asset_uid: request.asset_uid,
      entitlement: { profile: 'password' },
      slots: slots.map((row) => ({ slot: row.slot, kdf_profile: row.kdf_profile })),
      checksums: true,
      signature: 'none',
    };
    const produced = await source.protectSectionSourceNode(
      request.input,
      admitted.request,
      authority,
      options,
      () => ({ passwords: slots.map((row) => ({ slot: row.slot, password: row.password })) }),
    );
    if (produced.status !== 'produced') {
      return failure('KDNA_PROTECTION_CREATE_FAILED', 'output', diagnosticOf(produced));
    }
    const bytes = Buffer.from(produced.bytes);
    try {
      writePrivate(request.output, bytes);
    } catch {
      return failure('KDNA_PROTECTION_OUTPUT_WRITE_FAILED', 'output');
    }
    return {
      ok: true,
      operation: 'create',
      output_bytes: bytes.length,
      output_sha256: produced.evidence.output.A,
      evidence: produced.evidence,
      slots: slots.map((row) => ({ slot: row.slot, kdf_profile: row.kdf_profile })),
    };
  } catch (error) {
    return failure('KDNA_PROTECTION_HOST_FAILED', 'internal');
  } finally {
    zero(slots);
  }
}

async function operationRead(modules, request) {
  if (!requireText(request.input) || !requireText(request.request_id)
      || !requireText(request.asset_id) || !requireText(request.asset_version)
      || !['catalog', 'whole_asset', 'exact_selection', 'expand'].includes(request.mode)) {
    return failure('KDNA_PROTECTION_REQUEST_INVALID', 'input');
  }
  const password = passwordBytes(request.password);
  if (!password) return failure('KDNA_PROTECTION_CREDENTIAL_REQUIRED', 'credential');
  const slotIndex = Number.isInteger(request.slot_index) ? request.slot_index : 0;
  const { protectedSections, readProtected, binding } = modules;
  let operation = null;
  try {
    let expandSpec = null;
    let initialMode = request.mode;
    let initialSelection = request.mode === 'exact_selection' ? request.selection : null;
    let initialRequestId = request.request_id;
    let initialBudget = request.budget_bytes;

    if (request.mode === 'exact_selection' && (!initialSelection || !requireArray(initialSelection.judgment_ids))) {
      return failure('KDNA_PROTECTION_REQUEST_INVALID', 'input');
    }
    if (request.mode === 'expand') {
      expandSpec = parseExpandHandle(request.handle, request.selection);
      if (!expandSpec) {
        return failure('KDNA_PROTECTION_REQUEST_INVALID', 'input');
      }
      if (expandSpec.expiresAt !== null && Date.now() >= expandSpec.expiresAt) {
        return failure('KDNA_PROTECTION_READ_FAILED', 'read', { code: 'READ_HANDLE_EXPIRED', stage: 'read' });
      }
      if ((expandSpec.assetId && expandSpec.assetId !== request.asset_id)
          || (expandSpec.assetVersion && expandSpec.assetVersion !== request.asset_version)) {
        return failure('KDNA_PROTECTION_READ_FAILED', 'read', { code: 'READ_HANDLE_ASSET_MISMATCH', stage: 'read' });
      }
      initialMode = expandSpec.anchorKind === 'selection_set' ? 'exact_selection' : 'whole_asset';
      initialSelection = expandSpec.anchorSelection;
      initialRequestId = `${request.request_id}:anchor`;
      initialBudget = Math.max(Number.isSafeInteger(request.budget_bytes) ? request.budget_bytes : 1_000_000, 4_000_000);
    }

    const admitted = protectedSections.admitProtectedPayloadRequest({
      request_id: initialRequestId,
      tuple: binding.tuple,
      budget_bytes: initialBudget,
      mode: initialMode,
      selection: initialSelection,
      handle: null,
    });
    if (admitted.channel !== 'admitted_request') {
      return failure('KDNA_PROTECTION_READ_REJECTED', 'input', diagnosticOf(admitted));
    }
    const authority = protectedSections.createProtectedPayloadReadAuthority(() => true);
    const options = {
      credential: { kind: 'password', password, slotIndex },
      signaturePolicy: SIGNATURE_POLICY,
    };
    const provider = { kind: 'local', clock: () => Date.now() };
    const admission = await protectedSections.admitProtectedSectionNode(
      request.input, admitted.request, authority, options, provider,
    );
    if (admission.status !== 'accepted') {
      return failure(
        'KDNA_PROTECTION_ADMISSION_FAILED',
        'admission',
        diagnosticOf(admission) || (admission.core && admission.core.code ? { code: admission.core.code, stage: admission.stage } : null),
      );
    }
    operation = admission.operation;
    const snapshot = protectedSections.inspectProtectedPayloadSnapshot(admission.snapshot);
    if (expandSpec) {
      if (!snapshot
          || snapshot.asset?.asset_id !== expandSpec.assetId
          || snapshot.asset?.asset_version !== expandSpec.assetVersion) {
        return failure('KDNA_PROTECTION_READ_FAILED', 'read', { code: 'READ_HANDLE_ASSET_MISMATCH', stage: 'read' });
      }
      if (snapshot.digests?.A?.observed !== expandSpec.expectedA
          || snapshot.digests?.C?.observed !== expandSpec.expectedC) {
        return failure('KDNA_PROTECTION_READ_FAILED', 'read', { code: 'READ_HANDLE_STALE', stage: 'read' });
      }
    }

    const hostState = { hostId: 'host:kdna-work:local', hostEpoch: `host-epoch:${randomUUID()}` };
    let captured = null;
    let committed = null;
    const host = readProtected.createTrustedProtectedPayloadHost({
      observe: (context) => readObservation(context, hostState),
      deliver: async (prepared, token) => {
        const result = await readProtected.commitProtectedSectionTransport(operation, token, {
          observeScope: (context) => readObservation(context, hostState),
          commit: (value) => {
            captured = value;
            return true;
          },
        });
        committed = result;
        return result.status === 'committed';
      },
    });
    // The read contract consumes the normalized request that was paired with
    // the issued operation during admission; the pre-admission token is not bound.
    let readResult = await readProtected.readProtectedSectionNode(
      operation, admission.request, authority, host,
    );
    if (readResult.status !== 'read_result') {
      return failure(
        'KDNA_PROTECTION_READ_FAILED',
        'read',
        readResult.diagnostic || null,
      );
    }
    if (!committed || committed.status !== 'committed') {
      return failure('KDNA_PROTECTION_DELIVERY_FAILED', 'delivery');
    }

    if (expandSpec) {
      const minted = readResult.result?.envelope?.content?.expansion_handles || [];
      const freshHandle = minted.find((h) => (
        h && isPlainObject(h.target)
        && h.target.kind === expandSpec.target.kind
        && h.target.id === expandSpec.target.id
      ));
      if (!freshHandle) {
        return failure('KDNA_PROTECTION_READ_FAILED', 'read', { code: 'READ_HANDLE_UNTRUSTED', stage: 'read' });
      }
      if (expandSpec.scope && canonicalJson(freshHandle.scope) !== canonicalJson(expandSpec.scope)) {
        return failure('KDNA_PROTECTION_READ_FAILED', 'read', { code: 'READ_HANDLE_SCOPE_MISMATCH', stage: 'read' });
      }
      const boundExpand = protectedSections.bindProtectedPayloadRequest(operation, {
        request_id: request.request_id,
        tuple: binding.tuple,
        budget_bytes: request.budget_bytes,
        mode: 'expand',
        selection: expandSpec.anchorSelection,
        handle: freshHandle,
      });
      if (boundExpand.channel !== 'admitted_request') {
        return failure('KDNA_PROTECTION_READ_REJECTED', 'input', diagnosticOf(boundExpand));
      }
      captured = null;
      committed = null;
      readResult = await readProtected.readProtectedSectionNode(
        operation, boundExpand.request, authority, host,
      );
      if (readResult.status !== 'read_result') {
        return failure(
          'KDNA_PROTECTION_READ_FAILED',
          'read',
          readResult.diagnostic || null,
        );
      }
      if (!committed || committed.status !== 'committed') {
        return failure('KDNA_PROTECTION_DELIVERY_FAILED', 'delivery');
      }
    }

    const call = readResult.result;
    return {
      ok: true,
      operation: 'read',
      protected: true,
      channel: call.channel,
      status: call.envelope ? call.envelope.status : null,
      result: call,
      admission: {
        snapshot_id: snapshot ? snapshot.snapshot_id : (call.envelope ? call.envelope.snapshot_id : null),
        tuple: snapshot ? snapshot.tuple : (call.envelope ? call.envelope.tuple : null),
        asset: snapshot ? snapshot.asset : (call.envelope ? call.envelope.asset : null),
        digests: snapshot ? snapshot.digests : (call.envelope ? call.envelope.digests : null),
        observation: admission.observation,
        receipt: admission.receipt,
      },
      receipt: readResult.receipt,
      disclosure: readResult.disclosure,
      transport: committed,
      slot_index: slotIndex,
    };
  } catch (error) {
    return failure('KDNA_PROTECTION_HOST_FAILED', 'internal');
  } finally {
    password.fill(0);
    if (operation) {
      try {
        protectedSections.disposeProtectedSectionOperation(operation);
      } catch { /* disposal is best effort after a complete result */ }
    }
  }
}

async function operationOpen(modules, request) {
  if (!requireText(request.input) || !requireText(request.expected_a)) {
    return failure('KDNA_PROTECTION_REQUEST_INVALID', 'input');
  }
  const password = passwordBytes(request.password);
  if (!password) return failure('KDNA_PROTECTION_CREDENTIAL_REQUIRED', 'credential');
  const slotIndex = Number.isInteger(request.slot_index) ? request.slot_index : 0;
  const { source, binding } = modules;
  try {
    const admitted = source.admitSourceOperationRequest(
      sourceRequest(binding.tuple, 'open_protected_source', request.expected_a, 60_000),
    );
    if (admitted.status !== 'admitted_request') {
      return failure('KDNA_PROTECTION_SOURCE_REJECTED', 'input', diagnosticOf(admitted));
    }
    const authority = source.createNativeSourceOperationAuthority(() => true);
    const options = {
      credential: { kind: 'password', password, slotIndex },
      signaturePolicy: SIGNATURE_POLICY,
    };
    const provider = { kind: 'local', clock: () => Date.now() };
    const observationState = {};
    let bundle = null;
    const host = source.createTrustedProtectedSectionSourceHost({
      observe: (context) => sourceObservation(context, observationState),
      deliver: async (value) => {
        bundle = value;
        return true;
      },
    });
    const opened = await source.withProtectedSectionSourceNode(
      request.input, admitted.request, authority, options, provider, host,
    );
    if (opened.status !== 'source_delivered' || !bundle) {
      return failure(
        'KDNA_PROTECTION_OPEN_FAILED',
        'open',
        diagnosticOf(opened) || (opened.core && opened.core.code ? { code: opened.core.code, stage: opened.stage } : null),
      );
    }
    return {
      ok: true,
      operation: 'open',
      status: opened.status,
      source_identity: opened.source_identity,
      manifest: bundle.manifest,
      payload: bundle.payload,
      plaintext_digest: bundle.plaintext_payload.sha256,
      host_observation: bundle.host_observation,
      receipt: opened.receipt,
      disclosure: opened.disclosure,
      slot_index: slotIndex,
    };
  } catch (error) {
    return failure('KDNA_PROTECTION_HOST_FAILED', 'internal');
  } finally {
    password.fill(0);
  }
}

async function operationRevise(modules, request) {
  if (!requireText(request.input) || !requireText(request.output) || !requireText(request.expected_a)
      || !request.edits || typeof request.edits !== 'object' || Array.isArray(request.edits)) {
    return failure('KDNA_PROTECTION_REQUEST_INVALID', 'input');
  }
  const password = passwordBytes(request.password);
  if (!password) return failure('KDNA_PROTECTION_CREDENTIAL_REQUIRED', 'credential');
  const slotIndex = Number.isInteger(request.slot_index) ? request.slot_index : 0;
  const outputSlots = slotsInput(request.output_slots);
  if (!outputSlots) {
    password.fill(0);
    return failure('KDNA_PROTECTION_REQUEST_INVALID', 'input');
  }
  const { source, binding } = modules;
  try {
    const admitted = source.admitSourceOperationRequest(
      sourceRequest(binding.tuple, 'open_protected_source', request.expected_a, 60_000),
    );
    if (admitted.status !== 'admitted_request') {
      return failure('KDNA_PROTECTION_SOURCE_REJECTED', 'input', diagnosticOf(admitted));
    }
    const authority = source.createNativeSourceOperationAuthority(() => true);
    const options = {
      credential: { kind: 'password', password, slotIndex },
      signaturePolicy: SIGNATURE_POLICY,
    };
    const provider = { kind: 'local', clock: () => Date.now() };
    const observationState = {};
    let produced = null;
    let written = false;
    const host = source.createTrustedProtectedSectionSourceHost({
      observe: (context) => sourceObservation(context, observationState),
      deliver: async (bundle, prepared, revisionContext) => {
        const policy = {
          kind: 'password',
          asset_uid: request.asset_uid,
          entitlement: { profile: 'password' },
          slots: outputSlots.map((row) => ({ slot: row.slot, kdf_profile: row.kdf_profile })),
          checksums: true,
          signature: 'none',
        };
        const revision = await source.produceProtectedSectionSourceRevision(
          revisionContext,
          request.edits,
          policy,
          () => ({ passwords: outputSlots.map((row) => ({ slot: row.slot, password: row.password })) }),
        );
        if (revision.status !== 'revision_produced') {
          produced = revision;
          return false;
        }
        produced = revision;
        const bytes = Buffer.from(revision.bytes);
        const committed = await source.commitProtectedSectionSourceTransport(prepared, {
          observeScope: (context) => sourceObservation(context, observationState),
          commit: () => {
            try {
              writePrivate(request.output, bytes);
              written = true;
              return true;
            } catch {
              return false;
            }
          },
        });
        return committed.status === 'source_committed' && written;
      },
    });
    const opened = await source.withProtectedSectionSourceNode(
      request.input, admitted.request, authority, options, provider, host,
    );
    if (opened.status !== 'source_delivered') {
      const diagnostic = produced && produced.status === 'revision_rejected'
        ? produced.diagnostic : diagnosticOf(opened);
      return failure(
        'KDNA_PROTECTION_REVISE_FAILED',
        produced && produced.status === 'revision_rejected' ? 'revision' : 'open',
        diagnostic || (opened.core && opened.core.code ? { code: opened.core.code, stage: opened.stage } : null),
      );
    }
    if (!produced || produced.status !== 'revision_produced' || !written) {
      return failure(
        'KDNA_PROTECTION_REVISE_FAILED',
        'output',
        produced && produced.diagnostic ? produced.diagnostic : null,
      );
    }
    return {
      ok: true,
      operation: 'revise',
      status: produced.status,
      output_bytes: produced.body_bytes,
      output_sha256: produced.evidence.output.A,
      evidence: produced.evidence,
      receipt: opened.receipt,
      disclosure: opened.disclosure,
      slots: outputSlots.map((row) => ({ slot: row.slot, kdf_profile: row.kdf_profile })),
    };
  } catch (error) {
    return failure('KDNA_PROTECTION_HOST_FAILED', 'internal');
  } finally {
    password.fill(0);
    zero(outputSlots);
  }
}

async function operationRewrap(modules, request) {
  if (!requireText(request.input) || !requireText(request.output) || !requireText(request.expected_a)) {
    return failure('KDNA_PROTECTION_REQUEST_INVALID', 'input');
  }
  const password = passwordBytes(request.password);
  if (!password) return failure('KDNA_PROTECTION_CREDENTIAL_REQUIRED', 'credential');
  const slotIndex = Number.isInteger(request.slot_index) ? request.slot_index : 0;
  const outputSlots = slotsInput(request.output_slots);
  if (!outputSlots) {
    password.fill(0);
    return failure('KDNA_PROTECTION_REQUEST_INVALID', 'input');
  }
  const neutralManifest = request.neutral_manifest;
  if (neutralManifest !== undefined && neutralManifest !== null) {
    if (!isPlainObject(neutralManifest)
        || !requireText(neutralManifest.title)
        || !requireText(neutralManifest.summary)
        || !requireText(neutralManifest.history_statement)) {
      password.fill(0);
      zero(outputSlots);
      return failure('KDNA_PROTECTION_REQUEST_INVALID', 'input');
    }
  }
  const { source, binding } = modules;
  try {
    const admitted = source.admitSourceOperationRequest(
      sourceRequest(binding.tuple, 'open_protected_source', request.expected_a, 60_000),
    );
    if (admitted.status !== 'admitted_request') {
      return failure('KDNA_PROTECTION_SOURCE_REJECTED', 'input', diagnosticOf(admitted));
    }
    const authority = source.createNativeSourceOperationAuthority(() => true);
    const options = {
      credential: { kind: 'password', password, slotIndex },
      signaturePolicy: SIGNATURE_POLICY,
    };
    const provider = { kind: 'local', clock: () => Date.now() };
    const observationState = {};
    let produced = null;
    let written = false;
    const host = source.createTrustedProtectedSectionSourceHost({
      observe: (context) => sourceObservation(context, observationState),
      deliver: async (bundle, prepared, revisionContext) => {
        // Keep payload absent from edits so core reuses the authenticated original CBOR bytes
        // purely in memory (and zeroes them in finally) without ever writing plaintext to disk.
        let edits = {};
        if (neutralManifest) {
          const nextManifest = structuredClone(bundle.manifest);
          nextManifest.title = neutralManifest.title;
          nextManifest.summary = neutralManifest.summary;
          delete nextManifest.creator;
          delete nextManifest.description;
          delete nextManifest.keywords;
          nextManifest.history = {
            coverage: (nextManifest.history && typeof nextManifest.history.coverage === 'string')
              ? nextManifest.history.coverage
              : 'complete',
            statement: neutralManifest.history_statement,
            entries: [],
          };
          edits = { manifest: nextManifest };
        }
        const policy = {
          kind: 'password',
          asset_uid: bundle.manifest.asset_uid,
          entitlement: { profile: 'password' },
          slots: outputSlots.map((row) => ({ slot: row.slot, kdf_profile: row.kdf_profile })),
          checksums: true,
          signature: 'none',
        };
        const revision = await source.produceProtectedSectionSourceRevision(
          revisionContext,
          edits,
          policy,
          () => ({ passwords: outputSlots.map((row) => ({ slot: row.slot, password: row.password })) }),
        );
        if (revision.status !== 'revision_produced') {
          produced = revision;
          return false;
        }
        produced = revision;
        const bytes = Buffer.from(revision.bytes);
        const committed = await source.commitProtectedSectionSourceTransport(prepared, {
          observeScope: (context) => sourceObservation(context, observationState),
          commit: () => {
            try {
              writePrivate(request.output, bytes);
              written = true;
              return true;
            } catch {
              return false;
            }
          },
        });
        return committed.status === 'source_committed' && written;
      },
    });
    const opened = await source.withProtectedSectionSourceNode(
      request.input, admitted.request, authority, options, provider, host,
    );
    if (opened.status !== 'source_delivered') {
      const diagnostic = produced && produced.status === 'revision_rejected'
        ? produced.diagnostic : diagnosticOf(opened);
      return failure(
        'KDNA_PROTECTION_REWRAP_FAILED',
        produced && produced.status === 'revision_rejected' ? 'rewrap' : 'open',
        diagnostic || (opened.core && opened.core.code ? { code: opened.core.code, stage: opened.stage } : null),
      );
    }
    if (!produced || produced.status !== 'revision_produced' || !written) {
      return failure(
        'KDNA_PROTECTION_REWRAP_FAILED',
        'output',
        produced && produced.diagnostic ? produced.diagnostic : null,
      );
    }
    return {
      ok: true,
      operation: 'rewrap',
      status: produced.status,
      output_bytes: produced.body_bytes,
      output_sha256: produced.evidence.output.A,
      evidence: produced.evidence,
      receipt: opened.receipt,
      disclosure: opened.disclosure,
      slots: outputSlots.map((row) => ({ slot: row.slot, kdf_profile: row.kdf_profile })),
    };
  } catch (error) {
    return failure('KDNA_PROTECTION_HOST_FAILED', 'internal');
  } finally {
    password.fill(0);
    zero(outputSlots);
  }
}

async function main() {
  const major = Number.parseInt(process.versions.node.split('.')[0], 10);
  if (!Number.isInteger(major) || major < 22) {
    respond(failure('KDNA_PROTECTION_TOOLCHAIN_UNAVAILABLE', 'toolchain'));
    return;
  }
  const [coreDir, readDir, bindingPath] = process.argv.slice(2);
  try {
    assertToolchain({ core_dir: coreDir, read_dir: readDir, binding: bindingPath });
  } catch {
    respond(failure('KDNA_PROTECTION_TOOLCHAIN_UNAVAILABLE', 'toolchain'));
    return;
  }
  let modules;
  try {
    modules = loadModules({ core_dir: coreDir, read_dir: readDir, binding: bindingPath });
  } catch {
    respond(failure('KDNA_PROTECTION_TOOLCHAIN_UNAVAILABLE', 'toolchain'));
    return;
  }
  const request = readRequest();
  if (!request || !requireText(request.op)) {
    respond(failure('KDNA_PROTECTION_REQUEST_INVALID', 'input'));
    return;
  }
  let result;
  if (request.op === 'create') result = await operationCreate(modules, request);
  else if (request.op === 'inspect') result = await operationInspect(modules, request);
  else if (request.op === 'read') result = await operationRead(modules, request);
  else if (request.op === 'open') result = await operationOpen(modules, request);
  else if (request.op === 'revise') result = await operationRevise(modules, request);
  else if (request.op === 'rewrap') result = await operationRewrap(modules, request);
  else result = failure('KDNA_PROTECTION_REQUEST_INVALID', 'input');
  respond(result);
}

main().catch(() => {
  respond(failure('KDNA_PROTECTION_HOST_FAILED', 'internal'));
});
