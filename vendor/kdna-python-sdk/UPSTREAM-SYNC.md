# Vendored KDNA Python SDK — upstream sync record

- Upstream: `github.com/aikdna/kdna`, path `python-sdk/` (Apache-2.0)
- Last sync: 2026-08-03, upstream commit
  `3f627cc6a3b062039f80328d6c31352f524fe375` (kdna monorepo HEAD at sync)
- Method: file copy of the `kdna/` and `tests/` trees; after copying, the
  vendored tree is byte-identical to upstream (excluding caches).
- Invariant: the vendored tree carries **no local modifications**. Any drift
  from upstream is a defect, not a customization. `scripts/check_neutrality.py`
  (C5) guards the two drift classes that already happened once: the loader
  CLI-version window vs the setup_dev.sh floor, and the unconditional
  `core_structure` projection.
- Vendor-context test note: `tests/test_core_interop.py` requires the
  upstream repo's JS interop fixtures and fails here for missing fixtures,
  not logic. The interop gate runs in upstream CI (25/25 at the sync commit);
  kdnawork's own gate is `make e2e` + `scripts/conformance_matrix.py` (7/7).
