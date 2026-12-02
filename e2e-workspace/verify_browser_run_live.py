#!/usr/bin/env python3
"""B7 §7c-15 — OPTIONAL live smoke for the BYO Browser Run (Kitesurf) fallback.

Requires the user's own Cloudflare API token (with `Browser Rendering - Edit`
permission) + account ID. It is QUOTA-AWARE and never fails the build:

- token / account not provided  -> SKIPPED (exit 0, honest skip)
- Workers Free quota (429 / 503 "No browser available" / time limit) -> SKIPPED
- any real failure in the connector code -> FAIL (exit 1)

Reads the token from `CF_API_TOKEN` / `CF_BROWSER_RUN_ACCOUNT` env (or the
SecretStore profile `browser_run:default` if present). The experiment harness
stores nothing itself; never hardcode credentials here.

Usage:
    CF_API_TOKEN=... CF_BROWSER_RUN_ACCOUNT=... python3 \
        e2e-workspace/verify_browser_run_live.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "kdna-work"))

from coworker.secrets import SecretStore  # noqa: E402
from coworker.web.browser_run import (  # noqa: E402
    PROFILE,
    BrowserRunFetcher,
    BrowserRunUnavailable,
    QuotaError,
)

SKIP_QUOTA_MARKERS = ("429", "no browser available", "time limit exceeded", "quota")


def main() -> int:
    api_key = os.environ.get("CF_API_TOKEN") or ""
    account_id = os.environ.get("CF_BROWSER_RUN_ACCOUNT") or ""
    if not api_key or not account_id:
        # Fall back to the SecretStore profile a user may have saved via Settings.
        try:
            secrets = SecretStore()
            profile = secrets.get(PROFILE) or {}
            api_key = api_key or str(profile.get("api_key") or "")
            account_id = account_id or str(profile.get("account_id") or "")
        except Exception:
            pass
    if not api_key or not account_id:
        print("SKIPPED: no CF_API_TOKEN / CF_BROWSER_RUN_ACCOUNT provided (optional live smoke).")
        return 0

    target = os.environ.get("CF_BROWSER_RUN_LIVE_URL") or "https://example.com"
    fetcher = BrowserRunFetcher(SecretStore(), settle_seconds=6.0)
    try:
        out = fetcher.fetch(target, max_chars=5000)
    except QuotaError as exc:
        print(f"SKIPPED: Browser Run quota/rate condition ({exc}) — optional live smoke not red.")
        return 0
    except BrowserRunUnavailable as exc:
        print(f"SKIPPED: {exc}")
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: Browser Run live fetch error: {exc}")
        return 1

    text = out.get("text") or ""
    if not text.strip():
        print("FAIL: Browser Run returned empty text (connector defect, not quota).")
        return 1
    print(f"✓ Browser Run live fetch OK: {len(text)} chars via {out.get('via')} "
          f"({out.get('wall_ms')}ms) for {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
