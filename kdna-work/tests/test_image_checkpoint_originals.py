"""The report-only copy must fail clearly, without running or rebuilding engines."""
import json
from pathlib import Path
import subprocess
import sys


def test_missing_original_material_is_not_reported_as_verified(tmp_path):
    script = Path(__file__).resolve().parents[2]/'scripts/verify_image_checkpoint_originals.py'
    result = subprocess.run([sys.executable, '-B', str(script), '--run-root', str(tmp_path)],
                            capture_output=True, text=True)
    assert result.returncode == 2
    report = json.loads(result.stdout)
    assert report['status'] == 'ORIGINAL_MATERIAL_UNAVAILABLE'
    assert report['clean_clone_recomputable'] is False
    assert report['renders'] == 0
    assert not list(tmp_path.iterdir())
