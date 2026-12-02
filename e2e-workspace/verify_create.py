"""Verify the KDNA creation pipeline: create → validate → plan-load → load."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kdna-work"))

from coworker.tools import kdna_core as core  # noqa: E402


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        # 1. Create a judgment asset
        result = core.create(
            asset_id="kdna:test:code-review",
            title="Code Review Judgment",
            version="0.1.0",
            axioms=[
                {
                    "one_sentence": "Correctness trumps cleverness.",
                    "full_statement": (
                        "When reviewing code, prefer the solution that is obviously correct "
                        "over one that is clever but harder to verify."
                    ),
                    "applies_when": ["reviewing algorithm implementations"],
                },
                "Security vulnerabilities are never acceptable trade-offs for performance.",
                {
                    "one_sentence": "Tests are documentation.",
                    "full_statement": (
                        "A test suite that cannot be read as documentation of intended "
                        "behavior has failed its primary purpose."
                    ),
                },
            ],
            highest_question="Should this code be merged into the main branch?",
            boundaries=[
                "Does not judge architectural decisions at the system level.",
                "Does not replace security audits for production deployments.",
            ],
            worldview=[
                "Code is read far more often than it is written.",
                "Simple solutions age better than optimal ones.",
            ],
            value_order=[
                "Correctness",
                "Security",
                "Readability",
                "Performance",
            ],
            judgment_role={
                "acts_as": "A senior engineer performing a thorough code review",
                "does_not_act_as": "A linter or style checker",
                "responsibility": "Identify correctness, security, and maintainability issues",
            },
            summary="Judgment framework for code review decisions",
            description=(
                "A KDNA judgment asset that encodes code review principles: "
                "correctness over cleverness, security as non-negotiable, and "
                "tests as living documentation."
            ),
            language="en",
            keywords=["code-review", "engineering", "judgment"],
            creator_name="kdna-work-e2e",
            out=str(Path(tmp) / "code-review.kdna"),
            workspace=tmp,
        )

        assert result["ok"], f"create failed: {result}"
        print(f"✓ Created: {result['path']}")
        print(f"  asset_id={result['asset_id']} v{result['version']}")
        print(f"  digest={result['digest']}")
        print(f"  engine={result['engine']}")

        # 2. Validate independently
        v = core.validate(result["path"], workspace=tmp)
        assert v["ok"], f"validate failed: {v}"
        validation = v.get("validation", {})
        print(f"✓ Validated: engine={v['engine']}")

        # 3. Plan-load
        p = core.plan_load(result["path"], workspace=tmp)
        assert p["ok"], f"plan_load failed: {p}"
        plan = p.get("plan", {})
        assert plan.get("can_load_now") is True, f"not loadable: {plan}"
        print(f"✓ Plan-load: state={plan.get('state')} can_load_now={plan.get('can_load_now')}")

        # 4. Load (project Runtime Capsule)
        l = core.load(result["path"], profile="compact", workspace=tmp)
        assert l["ok"], f"load failed: {l}"
        capsule = l.get("capsule", {})
        print(f"✓ Loaded: engine={l['engine']} capsule_keys={list(capsule.keys())[:6]}")

        # 5. Verify the capsule contains our judgment content
        capsule_str = str(capsule)
        assert "Correctness" in capsule_str or "correctness" in capsule_str.lower(), \
            "capsule should contain our axiom content"
        print("✓ Capsule contains judgment content")

        # 6. Cross-check: file size is reasonable
        size = Path(result["path"]).stat().st_size
        assert 500 < size < 50000, f"unexpected file size: {size}"
        print(f"✓ File size: {size} bytes")

    print("\nALL CREATION TESTS PASSED ✅")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
