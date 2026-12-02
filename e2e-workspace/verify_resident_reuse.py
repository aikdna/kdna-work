"""Run the isolated experience-consumption regression through the real local engine.

The previous 11 checks proved initial skills/identity reuse only: project B could
have zero memories and still pass. They did NOT prove newly learned experience.
The replacement checks actual provider input/output with an explicitly synthetic,
input-sensitive model, plus missing approval, rollback, owner/domain/identity and
source-removal controls. This is engineering evidence, not customer/model quality.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile


def main() -> int:
    repo = Path(__file__).resolve().parent.parent
    with tempfile.TemporaryDirectory(prefix="kdna-resident-consumption-") as state:
        env = dict(os.environ, COWORKER_STATE_DIR=state)
        return subprocess.run(
            [sys.executable, "-m", "pytest", "kdna-work/tests/test_project_experience_execution.py",
             "-q", "-p", "no:cacheprovider"], cwd=repo, env=env, check=False,
        ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
