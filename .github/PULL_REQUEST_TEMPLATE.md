## Summary

<!-- Describe what this PR changes and why. -->

## Type of change

- [ ] Bug fix
- [ ] New feature
- [ ] Documentation / legal / CI
- [ ] Security hardening

## Verification

<!-- List exact commands run and results (e.g., pytest, vitest, tsc, cargo test, check_public_surface.py). -->

- [ ] `python3 scripts/check_public_surface.py`
- [ ] Backend checks (`make lint` / targeted `pytest`)
- [ ] GUI checks (`npx tsc --noEmit`, `npm run contract:check`, `npm run ui:check:structure`, `npm test`)
- [ ] Rust checks (`cargo test` if `src-tauri/` or `stt/` changed)

## Contributor Checklist

- [ ] My changes contain no secrets, API keys, tokens, or local machine paths.
- [ ] I agree that my contribution is licensed under the Apache License 2.0 (see `LICENSE` and `CONTRIBUTING.md`).
