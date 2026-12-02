"""REST-level verification of the Phase 8 KDNA MCP bridge endpoints.

These endpoints make the Host side *complete and honest* for the official
three-tool workspace server. The server is now published to npm, so the happy
path is a *real, consent-gated install* — we assert the bridge installs only
when a consent file exists and never fabricates a connection or consent file.

Non-destructive: ``COWORKER_STATE_DIR`` is pointed at a temp dir, so any global
MCP write is isolated from the user's real ``~/.config/coworker`` store.
"""
import os
import stat
import sys
import tempfile
from pathlib import Path

os.environ["COWORKER_API_TOKEN"] = ""  # disable auth for testing
# Isolate any global MCP config write so the test never touches the user's
# real ~/.config/coworker store.
_STATE_TMP = tempfile.mkdtemp(prefix="kdna-mcp-state-")
os.environ["COWORKER_STATE_DIR"] = _STATE_TMP

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kdna-work"))

from fastapi.testclient import TestClient  # noqa: E402
from coworker.server.app import create_app  # noqa: E402
from coworker.server.manager import SessionManager  # noqa: E402

WS = str(Path(__file__).resolve().parents[1] / "e2e-workspace")


def check(cond: bool, label: str) -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        raise SystemExit(f"FAILED: {label}")


def main() -> int:
    manager = SessionManager(workspace=WS)
    app = create_app(manager)
    client = TestClient(app)

    print("KDNA MCP bridge — REST verification")
    print("=" * 55)

    # 1. Readiness probe: structured, honest, never claims a fake connection.
    r = client.get("/v1/kdna/mcp/readiness")
    check(r.status_code == 200, "GET /v1/kdna/mcp/readiness → 200")
    d = r.json()
    check("installable" in d and "checks" in d, "readiness has installable + checks")
    checks = d["checks"]
    check("node_runtime" in checks, "checks include node_runtime")
    check("server_available" in checks, "checks include server_available")
    check("kdna_cli" in checks, "checks include kdna_cli")
    check("workspace_root" in checks, "checks include workspace_root")
    check(checks["workspace_root"]["ok"] is True, "workspace_root validates")
    # The three-tool server is now published to npm → installable when a
    # consent file is present (honest, never fabricated).
    installable = d["installable"]
    print(f"    installable={installable} "
          f"(registry={d.get('registry_version')}, cli={d.get('cli_version')})")

    # 2. Host-dir prep: creates mode-0700 dir, returns consent path, does NOT
    #    fabricate the consent file.
    private_host = Path(_STATE_TMP) / "kdna-host"
    private_host.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(dir=private_host) as tmp:
        host_base = Path(tmp) / "instance"
        r = client.post("/v1/kdna/mcp/host-dir", json={"base": str(host_base)})
        check(r.status_code == 200, "POST /v1/kdna/mcp/host-dir → 200")
        hd = r.json()
        check(Path(hd["host_dir"]) == host_base.resolve(), "prepared directory is the requested private path")
        check(Path(hd["host_dir"]).is_dir(), "host dir created")
        mode = stat.S_IMODE(os.stat(hd["host_dir"]).st_mode)
        check(mode == 0o700, f"host dir mode is 0700 (got {oct(mode)})")
        check(hd["consent_exists"] is False, "consent file NOT fabricated")
        check("host-consent" in hd["note"], "note points at the CLI broker")
        print(f"    host_dir={hd['host_dir']} consent={hd['consent_file']}")

        # 3. Install succeeds when the server is installable AND a consent file
        #    exists (produced by the CLI broker, simulated here). This is the
        #    real happy path now that the server is published to npm.
        consent = Path(hd["consent_file"])
        consent.write_text("{}", encoding="utf-8")  # simulate broker output
        r = client.post("/v1/kdna/mcp/install", json={
            "workspace_root": WS,
            "consent_file": str(consent),
        })
        d = r.json()
        if installable:
            check(d.get("ok") is True, "install succeeds with consent (server published)")
            check("config" in d, "install returns the registered config")
            print("    install succeeded with a valid consent file")
        else:
            # Offline / registry unreachable → honest refusal, still named.
            check(d.get("ok") is False, "install refused while not installable")
            check("not installable" in d.get("error", ""), "refusal names the reason")
            print("    install refused (registry unreachable) — honest")

    # 4. Install refused when consent file is absent (never handcrafted).
    #    Force the installable gate open via a fake server bin to reach the
    #    consent check — proves the consent guard is independent of readiness.
    with tempfile.TemporaryDirectory(dir=private_host) as tmp:
        fake_bin = Path(tmp) / "kdna-mcp.mjs"
        fake_bin.write_text("// stub", encoding="utf-8")
        os.environ["KDNA_MCP_SERVER_BIN"] = str(fake_bin)
        try:
            r = client.post("/v1/kdna/mcp/install", json={
                "workspace_root": WS,
                "consent_file": str(Path(tmp) / "does-not-exist.json"),
            })
            d = r.json()
            check(d.get("ok") is False, "install refused without consent file")
            check("host-consent" in d.get("error", ""), "refusal cites the CLI broker")
            print("    install correctly refused (no handcrafted consent)")
        finally:
            del os.environ["KDNA_MCP_SERVER_BIN"]

    # 5. Status endpoint: reports configured/connection state without connecting.
    r = client.get("/v1/kdna/mcp/status")
    check(r.status_code == 200, "GET /v1/kdna/mcp/status → 200")
    s = r.json()
    check("configured" in s and "server_name" in s, "status has configured + server_name")
    check(s["server_name"] == "kdna", "server_name is 'kdna'")
    print(f"    configured={s['configured']}")

    print("\nALL MCP BRIDGE REST TESTS PASSED ✅")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
