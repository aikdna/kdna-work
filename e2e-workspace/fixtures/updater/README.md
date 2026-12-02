# Updater e2e fixtures — TEST KEY, NOT PRODUCTION

Everything in this directory exists ONLY for `verify_updater.py` (the update
channel e2e). **`test.key` is a throwaway signing key — it must NEVER sign a
real release.**

- `test.key` / `test.key.pub` — a freshly generated minisign keypair.
  - password: `kdna-work-test-key-password-not-for-production`
  - The production updater signing key is stored exclusively in the release
    signing environment (`TAURI_SIGNING_PRIVATE_KEY` secret) and its public half
    is committed at `docs/updater-pubkey.txt` / `tauri.conf.json`. None of that
    private key material is stored in this repository.
- `artifact-v0.1.0.bin(.sig)` / `artifact-v0.1.1.bin(.sig)` — dummy updater
  payloads pre-signed with `test.key` (via `tauri signer sign`), so the e2e runs
  offline and deterministically. When `tauri signer` is available at test time,
  `verify_updater.py` re-signs a fresh payload to also exercise the live
  sign→verify round-trip.

Do not put production secrets in this repo. Do not reuse `test.key` anywhere.
