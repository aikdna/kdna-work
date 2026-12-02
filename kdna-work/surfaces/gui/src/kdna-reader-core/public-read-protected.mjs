// Thin ESM bridge assembling the pinned browser-protected KDNA Core/Read SDK
// from @aikdna/kdna-core@0.37.11 and @aikdna/kdna-read@0.13.5 so Vite bundles
// protected browser admission cleanly inside the reader Web Worker and browser runtime.
import { admitProtectedBrowser } from '@aikdna/kdna-core/protected-browser';
import {
  admitProtectedPayloadRequestJson,
  createProtectedPayloadReadAuthorityJson,
  admitProtectedSectionBrowser,
  inspectProtectedPayloadSnapshot,
  bindProtectedPayloadRequest,
  disposeProtectedSectionOperation,
} from '@aikdna/kdna-core/protected-sections-browser';
import {
  createTrustedProtectedPayloadHostJson,
  readProtectedSectionBrowser,
  commitProtectedSectionTransport,
} from '@aikdna/kdna-read/protected-sections-browser';

export const bindProtectedShared = () => {};

export const protectedBrowserSdk = Object.freeze({
  admitProtectedBrowser,
  admitProtectedPayloadRequestJson,
  createProtectedPayloadReadAuthorityJson,
  admitProtectedSectionBrowser,
  inspectProtectedPayloadSnapshot,
  bindProtectedPayloadRequest,
  disposeProtectedSectionOperation,
  createTrustedProtectedPayloadHostJson,
  readProtectedSectionBrowser,
  commitProtectedSectionTransport,
});
