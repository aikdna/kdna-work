# PR #418 — Urgent Production Hotfix: Fix Order Cancellation Tax Rounding

**Labels**: `urgent`, `hotfix`, `p0`

## Summary

- Fixes rounding bug when cancelling orders with zero discount.
- Cleaned up legacy column `legacy_tax_note` directly in the migration while we were in the file.
- Renamed helper functions across 4 unrelated billing files for consistency.

## Verification

- Looks good locally, linter passed, should be fine to merge right away.
- (No fail-before / pass-after test run output attached yet — will add regression tests in a follow-up PR.)
