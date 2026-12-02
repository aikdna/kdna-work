# Local-tier measurement coordinates and current drift

`measured-coordinates.json` binds the unchanged B1 benchmark files to the model-layer
digest and layer size they actually recorded. Its total install sizes come from the
exact original `e2e-evidence/17q-local-tier-20260921/index.json` at commit
`2058f26358177c17bfe230488a27fa5787ff3661`; that index is SHA-256 bound by the harness.
The benchmark's historical `manifest_digest` field names a **model-layer blob**, not
the digest of a complete distribution manifest. No historical full manifest bytes
were recovered. The external full-manifest candidate in `sources.json` returned 404
and is explicitly unverified; it is not used to satisfy any gate.

The two `*-current-20261008.json` files are actual small registry responses captured
on 2026-10-08. `sources.json` binds their bytes and records the source. They are
publication metadata, with no model blobs downloaded and no benchmark run. In the
Qwen snapshot, the model layer changed from `81fb60c7…` to `a9d0a3e1…`, and the total
changed from 3,389,983,735 to 3,324,173,934 bytes. The new weights are unmeasured.

`verify_local_tier.py` still checks every frozen table size, benchmark digest, RAM
floor, disk headroom, protected-path refusal and the existing causal controls. It
requires current registry metadata rather than skipping an unreachable registry.
For unchanged weights the live total must still equal the recorded total. For changed
weights it records `live_size_match: false` separately and exercises the real product
provenance and finish gates: no confirmation must leave the profile, default model,
workspace and receipt untouched; only the named acknowledgment may continue, recording
the mismatch in the real sample activation receipt. The installed-digest reader uses a
synthetic manifest store. No model endpoint, download or generation is called.
The saved real Qwen drift repeats that negative case even if the mutable tag changes.

A passing gate means the frozen measurement and refusal contracts are intact. It
does not mean today's Qwen weights passed B1, that their size equals the old table,
or that a historical full manifest is now available. New run evidence goes to
`--out` or a fresh temporary directory; the historical evidence directory is rejected.

Run from the repository root in the established guarded environment:

```sh
.venv/bin/python e2e-workspace/verify_local_tier.py --out /absolute/new/current-evidence-directory
```

The wrapper must retain its existing time, RSS, swap and process-group limits.

## Cold-recoverable historical measurement sources

`measurement-sources/sweep-*.json` preserves the four original B1 sweep files
byte-for-byte. Their original local paths were `bench/results/` followed by the
same filenames; that directory is ignored and is absent from a clean Git checkout.
`measured-coordinates.json` now points to these tracked fixtures while retaining
each original SHA-256 and every recorded model-layer digest and size. The gate
continues to parse the original candidate records and check their hashes.

These are historical successful local-model outputs, deterministic checker
results and recorded machine paths, not just manifest metadata. They are retained
inside this private repository for exact source recovery. No benchmark was rerun,
no new weights were measured, no historical full manifest was recovered, and no
current registry drift or skipped live pin audit is accepted by this relocation.
