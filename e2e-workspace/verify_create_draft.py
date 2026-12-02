"""E2E verification: POST /v1/kdna/create/draft (Wave 2 create-side cold start).

Covers the honest-degradation matrix without needing a real LLM key:
  1. no provider on the manager  -> template scaffold (source == "template")
  2. provider returns valid JSON  -> sanitized llm draft (source == "llm")
  3. provider raises              -> honest template fallback
  4. provider returns prose       -> honest template fallback
  5. empty intent                 -> ok == False
  6. an llm draft feeds create()  -> the drafted asset is creatable end-to-end

Uses FastAPI TestClient (no server process). Runs anywhere (no network, no LLM).
"""
import os
import sys
from pathlib import Path

os.environ["COWORKER_API_TOKEN"] = ""  # disable auth for testing

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "kdna-work"))

from unittest.mock import MagicMock
from fastapi.testclient import TestClient

from coworker.server.app import create_app
from coworker import kdna_draft

PASS = []
FAIL = []


def check(label, cond, detail=""):
    (PASS if cond else FAIL).append(label)
    mark = "✓" if cond else "✗"
    print(f"  {mark} {label}" + (f"  — {detail}" if detail and not cond else ""))


class _FakeTurn:
    def __init__(self, text):
        self.text = text


def _client_with(complete=None, model="test-model"):
    manager = MagicMock()
    manager.default_workspace = str(REPO_ROOT / "e2e-workspace")
    if complete is None:
        # Simulate a manager with no usable provider.
        manager.provider_complete = None
    else:
        manager.provider_complete = complete
    manager.model = model
    app = create_app(manager)
    return TestClient(app)


def section(t):
    print(f"\n{'─' * 56}\n  {t}\n{'─' * 56}")


# ── 1. no provider -> template scaffold ───────────────────────────────────── #
section("1. 无 provider → 模板脚手架（诚实降级）")
client = _client_with(complete=None)
r = client.post("/v1/kdna/create/draft", json={"intent": "帮团队做代码评审取舍"})
body = r.json()
check("HTTP 200", r.status_code == 200)
check("ok", body.get("ok") is True)
check("ai_generated 标注", body.get("ai_generated") is True)
check("source == template", body.get("source") == "template")
check("有 note 说明非 AI 推断", bool(body.get("note")))
d = body["draft"]
check("draft 含 asset_id", bool(d.get("asset_id")))
check("draft 含 title", bool(d.get("title")))
check("draft 含 ≥1 axiom（可被 create 消费）", len(d.get("axioms", [])) >= 1)

# ── 2. provider returns valid JSON -> sanitized llm draft ─────────────────── #
section("2. provider 返回合法 JSON → llm 草稿")
good_json = """{
  "asset_id": "kdna:team:code-review",
  "title": "代码评审判断",
  "summary": "帮团队决定代码是否合并",
  "highest_question": "这段代码应该合并进主干吗？",
  "axioms": [
    {"one_sentence": "正确性优先于巧妙性", "full_statement": "宁可要明显正确的实现", "applies_when": ["评审算法"]},
    "安全漏洞绝不能用来换性能"
  ],
  "boundaries": ["不做系统级架构决策"],
  "worldview": ["代码被读远多于被写"],
  "value_order": ["正确性", "安全", "可读性"],
  "judgment_role": {"acts_as": "资深工程师", "does_not_act_as": "linter"},
  "keywords": ["code-review", "合并"]
}"""
client2 = _client_with(complete=lambda m, msgs: _FakeTurn(good_json))
r2 = client2.post("/v1/kdna/create/draft", json={"intent": "帮团队做代码评审取舍"})
b2 = r2.json()
check("ok", b2.get("ok") is True)
check("source == llm", b2.get("source") == "llm")
d2 = b2["draft"]
check("asset_id 来自模型", d2.get("asset_id") == "kdna:team:code-review")
check("字符串 axiom 被规范化为对象", all(isinstance(a, dict) for a in d2["axioms"]))
check("value_order 保留", d2.get("value_order") == ["正确性", "安全", "可读性"])
check("judgment_role 保留", d2["judgment_role"].get("acts_as") == "资深工程师")

# ── 3. provider raises -> honest template fallback ────────────────────────── #
section("3. provider 抛错 → 诚实模板降级")
def _boom(m, msgs):
    raise RuntimeError("provider unavailable")
client3 = _client_with(complete=_boom)
b3 = client3.post("/v1/kdna/create/draft", json={"intent": "帮团队做代码评审取舍"}).json()
check("ok（不报错）", b3.get("ok") is True)
check("source == template", b3.get("source") == "template")
check("note 提到失败原因", "failed" in (b3.get("note") or "").lower() or "LLM" in (b3.get("note") or ""))

# ── 4. provider returns prose -> honest template fallback ─────────────────── #
section("4. provider 返回散文（无 JSON）→ 诚实模板降级")
client4 = _client_with(complete=lambda m, msgs: _FakeTurn("这是一个很好的想法，我来帮你……"))
b4 = client4.post("/v1/kdna/create/draft", json={"intent": "帮团队做代码评审取舍"}).json()
check("source == template", b4.get("source") == "template")
check("draft 仍可创建", len(b4["draft"].get("axioms", [])) >= 1)

# ── 5. empty intent -> error ──────────────────────────────────────────────── #
section("5. 空意图 → 拒绝")
b5 = client.post("/v1/kdna/create/draft", json={"intent": "   "}).json()
check("ok == False", b5.get("ok") is False)
check("有 error", bool(b5.get("error")))

# ── 6. an llm draft feeds create() end-to-end ─────────────────────────────── #
section("6. llm 草稿 → create() 全链路（草稿真的可被创建）")
from coworker.tools import kdna_core as C
created = C.create(
    asset_id=d2["asset_id"],
    title=d2["title"],
    axioms=d2["axioms"],
    highest_question=d2.get("highest_question"),
    boundaries=d2.get("boundaries"),
    value_order=d2.get("value_order"),
    judgment_role=d2.get("judgment_role"),
    summary=d2.get("summary"),
    out=str(REPO_ROOT / "e2e-workspace" / "draft-created.kdna"),
    workspace=str(REPO_ROOT / "e2e-workspace"),
)
check("create 成功", created.get("ok") is True, str(created.get("error")))
check("五门校验通过", (created.get("validation") or {}).get("ok") is True)
# cleanup
try:
    (REPO_ROOT / "e2e-workspace" / "draft-created.kdna").unlink()
except OSError:
    pass

# ── summary ───────────────────────────────────────────────────────────────── #
print(f"\n{'═' * 56}")
print(f"  {len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    print("  FAILED: " + ", ".join(FAIL))
    sys.exit(1)
print("  ALL CREATE-DRAFT TESTS PASSED ✅")
