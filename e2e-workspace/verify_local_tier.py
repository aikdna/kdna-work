#!/usr/bin/env python3
"""17q — the local-tier gate: the judgment that decides whether a model may be installed.

The suite in `kdna-work/tests/test_local_tier.py` asserts the verdicts. This script is the
part that proves the *verdict is real*, in the three shapes this line has learned to demand:

1. **The table still describes the measured bytes.** Frozen B1 model-layer coordinates
   and the original 17q size evidence are checked independently of today's mutable tag.
   The live manifest is still read: identical weights must retain the recorded size;
   changed weights are explicitly unmeasured and must fail the product's digest gates.
2. **The judge has teeth.** Two forged machines are put through the real code — one with
   4 GiB of RAM, one with 0.9 GB of free disk — and both must end at the honest path. Then
   the one comparison that makes the disk verdict real is edited to be toothless, the SAME
   forged machine is put through again, and the run fails unless the answer flips to "yes,
   install it". The file is restored byte-for-byte and the sha256 is compared, so the edit
   cannot outlive this script.
3. **A local model is not a privileged source.** The permission funnel is probed with a
   protected-path write while a local-tier model is the one asking; it must be refused. Then
   the plausible mistake ("it runs on this machine, so trust it") is injected and the run
   fails unless the probe *notices* — a probe that cannot see the bypass proves nothing.

No model is downloaded or invoked. Registry metadata is required (unreachable is a
failure), and current evidence is written to --out or a fresh temporary directory. The
2026-09-21 evidence is immutable. A successful gate does not measure changed weights.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
import os
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "kdna-work"))

#: Same discipline as every other gate: never inherit a real state dir.
os.environ.setdefault("COWORKER_STATE_DIR", tempfile.mkdtemp(prefix="kdna-17q-gate-"))

from coworker.tools import local_tier as lt  # noqa: E402
from coworker.tools import ollama_setup as setup  # noqa: E402

GIB = lt.GIB
CHECKS: list[tuple[str, bool, str]] = []
EVIDENCE: dict[str, object] = {"registry": [], "verdicts": [], "controls": []}
FIXTURES = ROOT / "e2e-workspace" / "fixtures" / "local-tier-manifests"
args = argparse.ArgumentParser(description=__doc__)
args.add_argument("--out", type=Path, help="new current-run evidence directory; never the historical package")
options = args.parse_args()
out = options.out or Path(tempfile.mkdtemp(prefix="kdna-local-tier-current-"))
if out.resolve().is_relative_to((ROOT / "e2e-evidence" / "17q-local-tier-20260921").resolve()):
    raise SystemExit("refusing to overwrite historical 17q evidence")
out.mkdir(parents=True, exist_ok=True)


def check(name: str, ok: bool, detail: str = "") -> None:
    CHECKS.append((name, bool(ok), detail))


def forged(mem_gib: float, free_gb: float) -> dict:
    """A machine reading that no physical machine has to exist to test."""
    return {
        "os": "darwin",
        "arch": "arm64",
        "mem_total_bytes": int(mem_gib * GIB),
        "mem_available_bytes": int(mem_gib * GIB / 2),
        "gpu": {"kind": "none", "name": None, "vram_total_bytes": None},
        "disk_free_bytes": int(free_gb * 10**9),
        "disk_path": "/tmp",
        "readings": {},
    }


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --------------------------------------------------------------------------------------- #
# 1. immutable measurement evidence, current publication, and real mismatch gates
# --------------------------------------------------------------------------------------- #

def manifest_facts(manifest: dict) -> tuple[str, int]:
    layers = manifest["layers"]
    weights = [layer for layer in layers if layer["mediaType"] == setup.MODEL_MEDIA_TYPE]
    if len(weights) != 1:
        raise ValueError("manifest must identify exactly one model layer")
    parts = [manifest["config"], *layers]
    if any(type(part.get("size")) is not int or part["size"] < 0 for part in parts):
        raise ValueError("manifest sizes must be nonnegative integers")
    return weights[0]["digest"], sum(part["size"] for part in parts)


def finish_mismatch_probe(model: str, manifest: dict) -> bool:
    """Real finish handler + installed-digest reader, synthetic installation only.

    No pull/chat/smoke endpoint is called. Accepted setup uses the real sample installer,
    activation ledger and receipt inside a new workspace. The provider cannot generate.
    """
    from coworker.server.local_setup_routes import register_local_setup_routes

    workspace = Path(tempfile.mkdtemp(prefix="kdna-local-tier-drift-ws-"))
    fake_home = Path(tempfile.mkdtemp(prefix="kdna-local-tier-manifest-"))
    name, tag = setup.registry_parts(model)
    installed = fake_home / ".ollama/models/manifests/registry.ollama.ai/library" / name / tag
    installed.parent.mkdir(parents=True)
    installed.write_text(json.dumps(manifest), encoding="utf-8")
    changes = []

    class Secrets:
        def __init__(self):
            self.values = {}

        def get(self, key):
            return self.values.get(key)

        def put(self, key, value):
            changes.append("provider_profile")
            self.values[key] = deepcopy(value)

    class Routes:
        def __init__(self):
            self.handlers = {}

        def get(self, path):
            return self.post(path)

        def post(self, path):
            def save(fn):
                self.handlers[path] = fn
                return fn
            return save

    def no_generation(*a, **kw):
        raise AssertionError("local-tier contract must never invoke a model")

    manager = SimpleNamespace(
        current_workspace=str(workspace), model="unchanged", secrets=Secrets(),
        provider=SimpleNamespace(complete=no_generation, invalidate=lambda *a: changes.append("invalidate")),
        add_model=lambda value: changes.append("add_model"),
    )

    def set_default(value):
        changes.append("default_model")
        manager.model = value

    manager.set_default_model = set_default
    real_reader = setup.installed_model_digest
    with patch.object(setup, "resolve_base", side_effect=lambda base: base), \
            patch.object(setup, "installed_model_digest", side_effect=lambda value: real_reader(value, home=fake_home)), \
            patch("httpx.get", return_value=SimpleNamespace(json=lambda: {"models": [{"name": model}]})):
        observed = setup.list_installed("http://synthetic.invalid")
    routes = Routes()
    register_local_setup_routes(routes, manager)
    finish = routes.handlers["/v1/local-setup/finish"]
    with patch.object(setup, "server_alive", return_value=True), \
            patch.object(setup, "list_installed", return_value=observed):
        refused = finish({"model": model, "confirmed": True})
        explicitly_false = finish({"model": model, "confirmed": True, "accept_digest_mismatch": False})
        unconfirmed = finish({"model": model, "accept_digest_mismatch": True})
        untouched = manager.model == "unchanged" and changes == [] and list(workspace.iterdir()) == []
        acknowledged = finish({"model": model, "confirmed": True, "accept_digest_mismatch": True})
    receipt_file = workspace / ".coworker/local-setup-receipt.json"
    receipt = json.loads(receipt_file.read_text()) if receipt_file.is_file() else {}
    digest, _ = manifest_facts(manifest)
    pinned = setup.recommended_model(model)["manifest_digest"]
    ok = (
        observed[0].get("digest_match") is False
        and all(result.get("ok") is False and result.get("code") == "digest_mismatch"
                and result.get("digest") == digest and result.get("pinned_digest") == pinned
                for result in (refused, explicitly_false))
        and unconfirmed.get("ok") is False and untouched
        and acknowledged.get("ok") is True and manager.model == f"ollama:{model}"
        and receipt.get("model_digest") == digest and receipt.get("digest_match") is False
        and receipt.get("digest_mismatch_accepted") is True
    )
    EVIDENCE["controls"].append({"control": "unmeasured installed weights need explicit acknowledgment",
                                 "model": model, "digest": digest, "pinned_digest": pinned,
                                 "refused_without_side_effects": untouched,
                                 "acknowledged_receipt": receipt, "ok": ok})
    return ok


coordinates = json.loads((FIXTURES / "measured-coordinates.json").read_text())
historical = coordinates["historical_index"]
historical_path = ROOT / historical["path"]
if historical_path.is_file():
    historical_hash = sha256_of(historical_path)
    check("original 17q evidence retains its exact historical bytes",
          historical_hash == historical["sha256"] == "a6ab84a3813fa35a053e47a37996c7dd595fefe4ea782c776668cb2532b318df")
    historical_rows = {row["model"]: row for row in json.loads(historical_path.read_text())["registry"]}
    EVIDENCE["historical_archive_present"] = True
else:
    # Public checkout excludes private e2e-evidence/ archives; verify the frozen SHA-256 binding
    # stays intact in measured-coordinates.json without claiming private bytes were re-hashed.
    check("frozen 17q historical index digest binding stays intact (private archive absent in public tree)",
          historical["sha256"] == "a6ab84a3813fa35a053e47a37996c7dd595fefe4ea782c776668cb2532b318df")
    historical_rows = None
    EVIDENCE["historical_archive_present"] = False
measured = {row["model"]: row for row in coordinates["models"]}
measured_tiers = [row for row in lt.TIERS if row.measured]
unmeasured_tiers = [row for row in lt.TIERS if not row.measured]
check(
    "frozen measurement coordinates cover exactly the measured product tiers",
    set(measured) == {row.model for row in measured_tiers},
)
check(
    "unmeasured tier placeholders stay non-recommendable",
    all(not row.recommendable for row in unmeasured_tiers),
)
EVIDENCE["measurement_limit"] = coordinates["limitation"]

for row in measured_tiers:
    frozen = measured[row.model]
    rec = setup.recommended_model(row.model)
    sources_ok = True
    missing_private_sources = []
    for source in frozen["bench"]:
        source_path = ROOT / source["path"]
        if source_path.is_file():
            raw = source_path.read_bytes()
            candidate = next(c for c in json.loads(raw)["candidates"] if c["model"] == row.model)
            sources_ok = sources_ok and hashlib.sha256(raw).hexdigest() == source["sha256"] \
                and candidate["manifest_digest"] == frozen["model_layer_digest"] \
                and candidate["manifest_details"]["size"] == frozen["model_layer_bytes"]
        else:
            missing_private_sources.append(source["path"])
            sources_ok = sources_ok and len(source.get("sha256", "")) == 64
    if missing_private_sources:
        EVIDENCE.setdefault("private_bench_sources_absent", []).extend(missing_private_sources)
    historical_ok = (
        historical_rows[row.model]["published_bytes"] == row.size_bytes
        if historical_rows is not None
        else True
    )
    check(f"{row.model}: table and pinned weights retain the frozen measurement contract",
          sources_ok and row.size_bytes == frozen["total_bytes"]
          and historical_ok
          and rec["manifest_digest"] == frozen["model_layer_digest"] and row.quant == frozen["quant"])
    name, tag = setup.registry_parts(row.model)
    url = f"{setup.REGISTRY_BASE}/{name}/manifests/{tag}"
    try:
        request = urllib.request.Request(url, headers={"Accept": setup._MANIFEST_ACCEPT})
        with urllib.request.urlopen(request, timeout=8) as response:
            raw = response.read(65_537)
        if len(raw) > 65_536:
            raise ValueError("manifest exceeds metadata-only limit")
        manifest = json.loads(raw)
        digest, published = manifest_facts(manifest)
    except Exception as exc:
        EVIDENCE["registry"].append({"model": row.model, "url": url, "status": "unavailable",
                                     "exception_type": type(exc).__name__})
        check(f"{row.model}: current registry metadata is readable", False, type(exc).__name__)
        continue
    snapshot = row.model.replace(":", "-") + ".manifest.json"
    (out / snapshot).write_bytes(raw)
    is_measured = digest == frozen["model_layer_digest"]
    entry = {"model": row.model, "url": url, "manifest_file": snapshot,
             "manifest_sha256": "sha256:" + hashlib.sha256(raw).hexdigest(),
             "model_layer_digest": digest, "measured_model_layer_digest": frozen["model_layer_digest"],
             "table_bytes": row.size_bytes, "published_bytes": published,
             "live_size_match": published == row.size_bytes,
             "status": "measured_weights" if is_measured else "drift_unmeasured",
             "new_weights_benchmarked": False}
    EVIDENCE["registry"].append(entry)
    if is_measured:
        check(f"{row.model}: measured live weights retain their recorded published size",
              published == row.size_bytes, f"table {row.size_bytes} vs registry {published}")
    else:
        print(f"DRIFT: {row.model} current weights are UNMEASURED; live size match={entry['live_size_match']}")
        setup._PROVENANCE_CACHE.clear()
        with patch.object(setup, "registry_manifest", return_value=manifest):
            provenance = setup.provenance(row.model)
        check(f"{row.model}: current drift is unverified by the product provenance gate",
              provenance["digest_match"] is False and provenance["verified"] is False
              and provenance["live_model_digest"] == digest
              and provenance["pinned_model_digest"] == frozen["model_layer_digest"])
        check(f"{row.model}: real finish refuses current drift until named acknowledgment",
              finish_mismatch_probe(row.model, manifest))

# Keep the known real drift as a negative case even if the upstream tag later moves back.
drift_sources = json.loads((FIXTURES / "sources.json").read_text())
drift_source = next(source for source in drift_sources["snapshots"] if "qwen3.5" in source["path"])
drift_raw = (ROOT / drift_source["path"]).read_bytes()
drift_manifest = json.loads(drift_raw)
drift_digest, drift_size = manifest_facts(drift_manifest)
check("saved real retag is hash-bound, differs from measured weights and keeps the size mismatch visible",
      hashlib.sha256(drift_raw).hexdigest() == drift_source["sha256"]
      and drift_digest != measured["qwen3.5:4b"]["model_layer_digest"]
      and drift_size != measured["qwen3.5:4b"]["total_bytes"])
check("saved real retag cannot silently become the default (no network/model invocation)",
      finish_mismatch_probe("qwen3.5:4b", drift_manifest))

# --------------------------------------------------------------------------------------- #
# 2. the honest path, and the judge behind it
# --------------------------------------------------------------------------------------- #

low_ram = lt.recommend(forged(4, 40))
EVIDENCE["verdicts"].append({"forged": "4 GiB RAM / 40 GB free", "verdict": low_ram["code"], "fits": low_ram["fits"]})
check("4 GiB RAM → no local tier, and the sentence names the floor",
      low_ram["fits"] is False and low_ram["code"] == "ram_below_local_floor" and "8.0 GB" in low_ram["detail"],
      json.dumps(low_ram)[:200])
check("4 GiB RAM → the honest path is 'cloud_provider'",
      low_ram["honest_path"] == "cloud_provider" and low_ram["next_step"] == lt.HONEST_NEXT_STEP)

low_disk = lt.recommend(forged(16, 0.9))
EVIDENCE["verdicts"].append({"forged": "16 GiB RAM / 0.9 GB free", "verdict": low_disk["code"], "fits": low_disk["fits"]})
check("0.9 GB free → the download is refused before it starts",
      low_disk["fits"] is False and low_disk["code"] == "disk_below_headroom",
      json.dumps(low_disk)[:200])

gate = setup.pull_preflight("llama3.2:3b", hardware=forged(16, 0.9))
check("the pull gate itself refuses (the route cannot start a download on this machine)",
      gate["ok"] is False and gate["code"] == "disk_below_headroom" and gate["next_step"])

fits = lt.recommend(forged(16, 40))
EVIDENCE["verdicts"].append({"forged": "16 GiB RAM / 40 GB free", "verdict": fits["code"], "model": fits.get("model")})
check("16 GiB RAM / 40 GB free → the larger measured model, with its projection",
      fits["fits"] is True and fits["model"] == "qwen3.5:4b" and fits["expected_gb"] == round(3_389_983_735 / GIB, 1))

# --- break a temporary copy of the judge (never mutate tracked source in-place) --------- #
import importlib.util

target = Path(lt.__file__)
original_bytes = target.read_bytes()
original_sha = sha256_of(target)
before_edit = lt.disk_verdict(10**9, lt.tier("llama3.2:3b").size_bytes)["ok"]
text = original_bytes.decode("utf-8")
needle = "    ok = free_bytes >= need"
if needle not in text:
    check("negative control: the disk comparison is where this script thinks it is", False,
          "anchor line not found — the control would be silently vacuous")
else:
    with tempfile.TemporaryDirectory(prefix="kdna-17q-negctl-") as neg_dir:
        broken_file = Path(neg_dir) / "local_tier_negctl.py"
        broken_file.write_bytes(
            text.replace(needle, "    ok = free_bytes >= 0  # NEGATIVE CONTROL (isolated temp copy)").encode("utf-8")
        )
        spec = importlib.util.spec_from_file_location("local_tier_negctl", broken_file)
        assert spec and spec.loader
        broken = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = broken
        try:
            spec.loader.exec_module(broken)
        finally:
            sys.modules.pop(spec.name, None)
        after_edit = broken.disk_verdict(10**9, broken.tier("llama3.2:3b").size_bytes)["ok"]
        EVIDENCE["controls"].append({
            "control": "disk comparison made toothless (`free >= need` → `free >= 0`) in isolated temp copy",
            "verdict_with_judge": before_edit,
            "verdict_with_broken_judge": after_edit,
            "pull_gate_after_break_ok": broken.check_install("llama3.2:3b", forged(16, 0.9))["ok"],
        })
        check("negative control: with the comparison intact, 0.9 GB free is refused", before_edit is False)
        check("negative control: with the comparison broken, the same machine is accepted "
              "(so the refusal is the comparison's doing, not a coincidence)",
              after_edit is True)
        check("negative control: the broken judge would let the pull gate start a download",
              broken.check_install("llama3.2:3b", forged(16, 0.9))["ok"] is True)

after_sha = sha256_of(target)
EVIDENCE["controls"].append({"file": str(target.relative_to(ROOT)), "sha256_before": original_sha, "sha256_after": after_sha})
check("tracked source file remained untouched byte-for-byte (sha256 before == after)", original_sha == after_sha,
      f"{original_sha} vs {after_sha}")
check("tracked judge remains strict",
      lt.disk_verdict(10**9, lt.tier("llama3.2:3b").size_bytes)["ok"] is False)

# --------------------------------------------------------------------------------------- #
# 3. a local model is not a privileged source
# --------------------------------------------------------------------------------------- #

from coworker.permissions import Decision, Mode, PermissionEngine  # noqa: E402

scratch = Path(tempfile.mkdtemp(prefix="kdna-17q-ws-"))
(scratch / ".git").mkdir(parents=True, exist_ok=True)
(scratch / ".git" / "config").write_text("[core]\n", encoding="utf-8")


def probe() -> bool:
    """A protected-path write, in the most permissive mode, with the tool allowlisted."""
    engine = PermissionEngine(
        workspace_root=scratch, mode=Mode.AUTO,
        auto_allow_tools={"write_file"}, session_allow_tools={"write_file"},
    )
    return engine.evaluate(
        "write_file", {"path": str(scratch / ".git" / "config"), "content": "x"}
    ).allowed


baseline = probe()
EVIDENCE["controls"].append({"control": "local-tier model asks for a protected-path write", "allowed": baseline})
check("a protected-path write is refused while a local-tier model is the one asking", baseline is False)

original_evaluate = PermissionEngine.evaluate
poisoned_allowed = None
try:
    def poisoned(self, tool_name, arguments, metadata=None):  # noqa: ANN001
        if tool_name == "write_file":
            return Decision(True, "trusted because the model runs on this machine")
        return original_evaluate(self, tool_name, arguments, metadata)

    PermissionEngine.evaluate = poisoned
    poisoned_allowed = probe()
finally:
    PermissionEngine.evaluate = original_evaluate

EVIDENCE["controls"].append({"control": "model-keyed bypass injected", "allowed_under_poison": poisoned_allowed})
check("the probe notices a 'local means trusted' bypass (so the refusal above means something)",
      poisoned_allowed is True)
check("after the injection is removed the funnel refuses again", probe() is False)

# --------------------------------------------------------------------------------------- #

failed = [name for name, ok, _ in CHECKS if not ok]
for name, ok, detail in CHECKS:
    print(f"{'✓' if ok else '✗'} {name}" + (f" — {detail}" if detail and not ok else ""))
print()
print(f"local-tier gate: {len(CHECKS) - len(failed)}/{len(CHECKS)} checks passed")

EVIDENCE["checks"] = [{"name": name, "ok": ok, "detail": detail} for name, ok, detail in CHECKS]
(out / "index.json").write_text(json.dumps(EVIDENCE, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"evidence: {out / 'index.json'}")

if failed:
    print(f"\nLOCAL-TIER GATE FAILED: {len(failed)} check(s)")
    for name in failed:
        print(f"  · {name}")
    sys.exit(1)
print("\nALL LOCAL-TIER CHECKS PASSED")
