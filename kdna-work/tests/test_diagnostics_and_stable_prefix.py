"""Tests for multi-language post-edit diagnostics (Python/TS/JS/Rust/Go) and
prompt-cache stable_prefix=True default while keeping safety defaults intact."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

from coworker.config import Config, load_config
from coworker.server.manager import SessionManager
from coworker.tools import diagnostics as diag


def test_config_enables_stable_prefix_by_default_and_preserves_safety_defaults(tmp_path: Path):
    cfg = Config()
    assert cfg.stable_prefix is True
    assert cfg.edit_diagnostics is True
    assert cfg.workspace_safe_profile == "standard"
    assert cfg.same_class_exec is False

    ws = tmp_path / "ws"
    ws.mkdir()
    loaded = load_config(ws, global_path=tmp_path / "missing.toml")
    assert loaded.stable_prefix is True

    mgr = SessionManager(workspace=ws, data_dir=tmp_path / "state")
    engine = mgr.get_engine("s-stable", agent="cowork", workspace=str(ws))
    assert engine.stable_prefix is True
    outbound = [s["function"]["name"] for s in (engine._outbound_tools() or [])]
    assert outbound == sorted(outbound)


def test_js_and_ts_diagnostics_syntax_and_tsc_single_file_scope(tmp_path: Path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()

    # Real Node --check on broken vs clean JS
    if shutil.which("node"):
        bad_js = ws / "bad.js"
        ok_js = ws / "ok.js"
        bad_js.write_text("function broken( {\n  return 1;\n}\n", encoding="utf-8")
        ok_js.write_text("export function ok(x) { return x + 1; }\n", encoding="utf-8")
        rep_bad = diag.collect(bad_js, workspace=ws)
        assert rep_bad["checker"] == "node"
        assert len(rep_bad["errors"]) == 1
        assert rep_bad["errors"][0]["severity"] == "error"
        assert diag.collect(ok_js, workspace=ws)["errors"] == []

        # Real Node stripTypeScriptTypes fallback on standalone .ts without tsconfig
        bad_ts = ws / "bad.ts"
        ok_ts = ws / "ok.ts"
        bad_ts.write_text("const broken: = ;\n", encoding="utf-8")
        ok_ts.write_text("const good: number = 42;\nexport type Pair = [string, number];\n", encoding="utf-8")
        rep_ts = diag.collect(bad_ts, workspace=ws)
        assert rep_ts["errors"], rep_ts
        assert diag.collect(ok_ts, workspace=ws)["errors"] == []

    # Simulated tsc --noEmit with tsconfig.json enforces strict single-file scope (file A only, not B).
    (ws / "tsconfig.json").write_text('{"compilerOptions": {"strict": true}}\n', encoding="utf-8")
    file_a = ws / "a.ts"
    file_b = ws / "b.ts"
    file_a.write_text("const x: number = 'oops';\n", encoding="utf-8")
    file_b.write_text("const y: number = 'other';\n", encoding="utf-8")

    monkeypatch.setattr(diag, "_find_tsc", lambda _d, _w: "/fake/tsc")
    monkeypatch.setattr(
        diag.subprocess,
        "run",
        lambda cmd, **kw: SimpleNamespace(
            returncode=2,
            stdout=(
                "a.ts(1,7): error TS2322: Type 'string' is not assignable to type 'number'.\n"
                "b.ts(1,7): error TS2322: Type 'string' is not assignable to type 'number'.\n"
            ),
            stderr="",
        ),
    )
    rep = diag.collect(file_a, workspace=ws)
    assert rep["checker"] == "tsc"
    assert len(rep["errors"]) == 1
    assert rep["errors"][0]["file"] == "a.ts"
    assert "TS2322" in rep["errors"][0]["message"]


def test_rust_cargo_check_diagnostics_single_file_scope_and_timeout(tmp_path: Path, monkeypatch):
    ws = tmp_path / "crate"
    src = ws / "src"
    src.mkdir(parents=True)
    (ws / "Cargo.toml").write_text(
        '[package]\nname = "diag_demo"\nversion = "0.1.0"\nedition = "2021"\n',
        encoding="utf-8",
    )
    lib_rs = src / "lib.rs"
    other_rs = src / "other.rs"
    lib_rs.write_text("pub fn bad() -> i32 { \"nope\" }\n", encoding="utf-8")
    other_rs.write_text("pub fn ok() -> i32 { 1 }\n", encoding="utf-8")

    # Mocked cargo check --message-format=short filters strictly to edited file & ignores warnings.
    monkeypatch.setattr(diag, "_find_cargo", lambda: "/fake/cargo")
    monkeypatch.setattr(
        diag.subprocess,
        "run",
        lambda cmd, **kw: SimpleNamespace(
            returncode=101,
            stdout="",
            stderr=(
                "src/lib.rs:1:23: error[E0308]: mismatched types\n"
                "src/lib.rs:1:1: warning: unused function\n"
                "src/other.rs:1:10: error[E0308]: unrelated file\n"
            ),
        ),
    )
    rep = diag.collect(lib_rs, workspace=ws)
    assert rep["checker"] == "cargo"
    assert len(rep["errors"]) == 1
    assert rep["errors"][0]["line"] == 1
    assert rep["errors"][0]["column"] == 23
    assert "E0308" in rep["errors"][0]["message"]

    # Timeout gives up cleanly without blocking or emitting a block.
    def _timeout(*_a, **_k):
        raise subprocess.TimeoutExpired(cmd="cargo", timeout=0.01)

    monkeypatch.setattr(diag.subprocess, "run", _timeout)
    content, trace = diag.attach_to_result(
        "saved", "write_file", {"path": "src/lib.rs"}, workspace=ws, enabled=True, timeout=0.01
    )
    assert content == "saved"
    assert trace["timed_out"] is True and trace["reason"] == "timeout"


def test_go_gofmt_and_go_vet_diagnostics(tmp_path: Path):
    ws = tmp_path / "gomod"
    ws.mkdir()
    (ws / "go.mod").write_text("module example.com/diagdemo\n\ngo 1.22\n", encoding="utf-8")

    if shutil.which("gofmt"):
        bad_go = ws / "bad.go"
        bad_go.write_text("package main\nfunc main( {\n}\n", encoding="utf-8")
        rep = diag.collect(bad_go, workspace=ws)
        assert rep["checker"] == "gofmt"
        assert len(rep["errors"]) >= 1
        bad_go.unlink()

    if shutil.which("gofmt") and shutil.which("go"):
        vet_bad = ws / "main.go"
        vet_bad.write_text(
            'package main\n\nimport "fmt"\n\nfunc main() {\n\tfmt.Printf("%d", "not-a-number")\n}\n',
            encoding="utf-8",
        )
        rep_vet = diag.collect(vet_bad, workspace=ws, timeout=10.0)
        assert rep_vet["checker"] == "go_vet"
        assert len(rep_vet["errors"]) >= 1
        assert rep_vet["errors"][0]["file"] == "main.go"

        vet_bad.write_text('package main\n\nfunc main() {}\n', encoding="utf-8")
        rep_clean = diag.collect(vet_bad, workspace=ws, timeout=10.0)
        assert rep_clean["errors"] == []
