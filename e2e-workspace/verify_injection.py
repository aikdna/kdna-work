"""Phase 7 E2E: active KDNA asset → system-prompt injection block.

Flow:
  1. Ensure the demo asset exists in e2e-workspace (create if missing).
  2. Activate it via ActivationLedger (confirmed=True).
  3. Call active_capsule_block(workspace) and assert the block contains
     the asset identity + semantic capsule fields.
  4. Deactivate → assert the block is empty again.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kdna-work"))

from coworker.kdna_injection import active_capsule_block  # noqa: E402
from coworker.tools.kdna_activation import KdnaActivationStore  # noqa: E402
from coworker.tools import kdna_core  # noqa: E402

WS = Path(__file__).resolve().parent
ASSET = WS / "judgment.kdna"


def main() -> None:
    # 1. ensure asset
    if not ASSET.is_file():
        print("▶ demo asset missing — creating via kdna_core.create() …")
        created = kdna_core.create(
            asset_id="kdna:example:content-review",
            title="内容评审判断标准",
            axioms=[
                {
                    "one_sentence": "事实准确性优先于表达流畅性",
                    "full_statement": "当事实与文采冲突时，永远选择事实。",
                    "applies_when": ["涉及数据引用", "涉及人物引述"],
                },
                {
                    "one_sentence": "读者利益高于作者偏好",
                },
            ],
            version="1.0.0",
            highest_question="这篇内容是否应该发布？",
            boundaries=["不做法律合规判断", "不替代人工终审"],
            value_order=["准确性", "安全性", "可读性"],
            judgment_role={"acts_as": "资深内容编辑", "does_not_act_as": "法律审查员"},
            summary="面向内容发布场景的判断资产",
            language="zh",
            out=str(ASSET),
        )
        assert created.get("ok"), f"create failed: {created}"
        print(f"  ✓ created {ASSET.name}")

    # 2. activate
    ledger = KdnaActivationStore(WS)
    result = ledger.activate(str(ASSET), confirmed=True)
    assert result.get("ok"), f"activation failed: {result}"
    print(f"▶ activated: {result.get('asset_id')} (state={result.get('state')})")

    # 3. injection block
    block = active_capsule_block(WS)
    assert block, "expected non-empty injection block after activation"
    print("─" * 60)
    print(block[:1500])
    print("─" * 60)
    checks = {
        "header": "Active KDNA judgment asset" in block,
        "asset_id": "kdna:example:content-review" in block,
        "provenance": "Provenance digest" in block,
    }
    for name, ok in checks.items():
        print(f"  {'✓' if ok else '✗'} {name}")
        assert ok, f"check failed: {name}"

    # 4. deactivate → empty block
    ledger.deactivate()
    block2 = active_capsule_block(WS)
    assert block2 == "", f"expected empty block after deactivate, got {block2[:100]!r}"
    print("  ✓ block empty after deactivate")

    print("\n✅ Phase 7 injection E2E passed")


if __name__ == "__main__":
    main()
