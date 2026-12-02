# Upstream Provenance — OpenWorker

KDNA Work builds on OpenWorker. This file is the permanent provenance anchor
for the OpenWorker-derived runtime under `kdna-work/`.

**Status (2026-08-04): FULL FORK EXECUTED.** The baseline below is frozen
permanently; upstream OpenWorker is a reference source, not a tracked base.
This file remains the MIT provenance anchor — attribution obligations survive
the fork.

- Upstream: https://github.com/andrewyng/openworker
- License: MIT (Copyright (c) 2024 Andrew Ng) — see `kdna-work/LICENSE`
- Runtime directory: `kdna-work/` (the upstream `.git` history was removed at
  vendor time)
- Python package name: `coworker` (`kdna-work/pyproject.toml`)

## Exact Commit Pin (Established 2026-08-03)

- **Baseline commit: `01b6f83b3927e02912dda84bb392942c13ca70d1`**
  ("Merge pull request #393 from andrewyng/issue/ope-46" — OpenAI Responses
  provider, synced 2026-08-03)
- Sync history:
  1. `70e4610a3ea49ea04d46e1061b8029a2533bba9b` ("Add support for Skills
     (#391)", 2026-08-01) — initial baseline anchor.
  2. `01b6f83b3927e02912dda84bb392942c13ca70d1` — surgical adoption of 8 files.
- Divergence from the baseline is machine-ledgered in
  `scripts/upstream-divergence.json` and checked by
  `scripts/check_upstream_drift.py` (run in `make lint` and CI). If you modify
  an upstream-derived file inside `kdna-work/`, update the ledger with
  `python3 scripts/check_upstream_drift.py --update`.

## Independent Fork Policy

KDNA Work operates as an independent open-source product under Apache-2.0
(preserving OpenWorker's MIT license in `kdna-work/LICENSE` and `NOTICE`). We
are not affiliated with, endorsed by, or sponsored by the OpenWorker project or
Andrew Ng.
