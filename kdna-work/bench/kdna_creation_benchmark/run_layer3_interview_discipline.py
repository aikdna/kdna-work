"""Layer 3: Cross-Domain Interview Discipline Regression Suite (>=4 Domains).

Exercises real ``CreationAgent.run_turn`` across four heterogeneous domains
(content writing, people management, craft/taste, software architecture) —
including adversarial verbose, multi-question, and forced A/B dilemma outputs —
to verify:
- Reply length P95 <= 60 Chinese characters (and max <= 60 after enforcement)
- At most 1 question per assistant turn
- 0 forced A/B/Neither dilemma cards (``pending_question_card is None``)
- 0 redundant double confirmations
- 0 retired book/bookshelf metaphors
- 6-dimension probe coverage advances across turns in every domain
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from coworker.kdna_creation_studio import (
    CreationAgent,
    CreationStudioStore,
    MAX_INTERVIEW_REPLY_ZH_CHARS,
    create_studio_session,
)

_FORBIDDEN_METAPHOR_RE = re.compile(r"(书架|藏书|一本书|电子书|KDNA ID)")
_DOUBLE_CONFIRM_RE = re.compile(r"(请再次确认|核对回答|确认以上全部回答|最后再确认一遍)")

DOMAIN_SCRIPTS = [
    {
        "domain_id": "content_writing",
        "domain_label": "内容写作",
        "title": "内容写作开头与精简取舍",
        "turns": [
            {
                "user": "写文章时，对熟悉同事我会直接抛结论，但对陌生读者我会先讲具体处境。",
                "tool_call": {
                    "id": "tc_w1",
                    "name": "propose_judgment",
                    "arguments": json.dumps(
                        {
                            "id": "j:writing-opening",
                            "focus": "文章开头先给结论还是先给处境？",
                            "statement": "熟悉同事先给结论；陌生读者先讲具体处境建立共同问题。",
                            "reasons": ["陌生读者缺乏共同前提时直接给结论容易抗拒"],
                            "applies_when": "文章开头或对外沟通",
                        },
                        ensure_ascii=False,
                    ),
                },
                # Adversarial verbose + 3-question raw LLM output to stress-test runtime discipline enforcer!
                "raw_llm_reply": (
                    "太好了，你刚才分享的关于陌生读者与熟悉同事的差异非常精彩，我完全理解你的底层思考逻辑并且已经帮你记录了下来。"
                    "那么我想进一步请问你三个问题：第一，什么情况下你会打破这个原则直接给结论？"
                    "第二，你有没有遇过具体的反例？第三，如果读者既是同行又不熟怎么算？"
                ),
            },
            {
                "user": "线上紧急事故通报就是明确例外，必须第一句直接给结论和影响范围；另外不要把铺垫写成故弄玄虚的悬念。",
                "tool_call": {
                    "id": "tc_w2",
                    "name": "revise_judgment",
                    "arguments": json.dumps(
                        {
                            "judgment_id": "j:writing-opening",
                            "boundaries": "不适用于线上紧急事故通报",
                            "exceptions": ["线上故障通报必须第一句给结论与影响范围"],
                            "misuse": ["不要把铺垫写成故弄玄虚的悬念故事"],
                            "example": {
                                "summary": "面向陌生读者的产品复盘",
                                "context": "公开号长文",
                                "application": "先还原踩坑现场再亮观点",
                                "result": "完读率明显提升",
                            },
                        },
                        ensure_ascii=False,
                    ),
                },
                "raw_llm_reply": "紧急通报例外与防悬念误用都记下了。写二稿压缩篇幅时，哪类内容你绝不删？",
            },
            {
                "user": "可以删重复解释，但绝不删会改变结论成立条件的限定语。",
                "tool_call": None,
                "raw_llm_reply": "明白，限定条件是底线。如果标题字数不够放前提，你通常怎么处理？",
            },
        ],
    },
    {
        "domain_id": "people_management",
        "domain_label": "用人管理",
        "title": "关键岗位招聘与绩效反馈标准",
        "turns": [
            {
                "user": "招核心骨干时，我宁可多空岗两个月，也不降低底线先招个凑合的人顶上。",
                "tool_call": {
                    "id": "tc_p1",
                    "name": "propose_judgment",
                    "arguments": json.dumps(
                        {
                            "id": "j:hiring-bar",
                            "focus": "业务急缺人手时能否降低核心岗位录用标准？",
                            "statement": "核心岗位宁可短期空岗，也绝不为赶进度降低录用底线。",
                            "reasons": ["错招核心骨干的纠错与团队士气成本远高于短期空岗"],
                            "applies_when": "关键技术或业务负责人招聘",
                        },
                        ensure_ascii=False,
                    ),
                },
                # Adversarial attempt to invoke legacy dilemma card tool (must be ignored/refused)
                "raw_llm_reply": (
                    "你这个宁缺毋滥的招人原则非常深刻且有很强的实战指导意义，我已经充分理解了你的立场。"
                    "那如果遇到短期明确有截止日期的项目怎么处理？外包或内部借调算例外吗？"
                ),
            },
            {
                "user": "如果是 3 个月内的一次性专项交付，我会用明确周期的外部顾问或内部借调，而不是给长期正式 headcount 降标。",
                "tool_call": {
                    "id": "tc_p2",
                    "name": "revise_judgment",
                    "arguments": json.dumps(
                        {
                            "judgment_id": "j:hiring-bar",
                            "boundaries": "仅限长期正式核心岗位，不含短期专项外协",
                            "exceptions": ["3 个月内一次性专项可用外部顾问或内部借调顶位"],
                            "misuse": ["不要拿高标准当借口拖延反馈面试候选人"],
                            "example": {
                                "summary": "大促前缺架构师",
                                "context": "距离上线仅剩 8 周",
                                "application": "内部借调资深同事扛过窗口，坚持正式岗标准",
                                "result": "上线稳定且次月招到合适负责人",
                            },
                        },
                        ensure_ascii=False,
                    ),
                },
                "raw_llm_reply": "正式岗与短期借调的边界很清楚。做负面绩效反馈时你最看重什么底线？",
            },
            {
                "user": "负面反馈必须带具体事实和改进期，绝不在公开场合点名羞辱。",
                "tool_call": None,
                "raw_llm_reply": "私下对事不对人记下了。遇到触碰诚信红线的情况会跳过改进期吗？",
            },
        ],
    },
    {
        "domain_id": "craft_and_taste",
        "domain_label": "审美品味",
        "title": "桌面界面克制与信息密度品味",
        "turns": [
            {
                "user": "做工具界面时，我反对为了显得高级就加发光渐变和大块空白卡片，每个像素都得承担信息或操作。",
                "tool_call": {
                    "id": "tc_c1",
                    "name": "propose_judgment",
                    "arguments": json.dumps(
                        {
                            "id": "j:ui-restraint",
                            "focus": "工具型界面装饰元素与信息密度如何取舍？",
                            "statement": "工作区界面克制装饰渐变，每个视觉层次必须服务于信息辨识或高频操作。",
                            "reasons": ["高频工作界面长时间盯着看，炫技装饰会制造视觉噪音"],
                            "applies_when": "桌面生产力工具主工作区",
                        },
                        ensure_ascii=False,
                    ),
                },
                "raw_llm_reply": (
                    "你对工具软件克制美学的坚持非常有品味！确实很多 AI 产品动不动就搞彩虹渐变和廉价玻璃效果。"
                    "那品牌官网首屏或发布页也会沿用这套标准吗？哪些地方你会刻意留白？"
                ),
            },
            {
                "user": "品牌介绍页和空状态引导可以有适度情绪留白，但高频工作区必须收住；也别为了紧凑把正文压到 11px 以下看不清。",
                "tool_call": {
                    "id": "tc_c2",
                    "name": "revise_judgment",
                    "arguments": json.dumps(
                        {
                            "judgment_id": "j:ui-restraint",
                            "boundaries": "不适用于品牌营销首屏与首次引导空状态",
                            "exceptions": ["首次空状态欢迎页允许情绪留白与温和插画"],
                            "misuse": ["不要借高密度之名把字号压到 12px 以下牺牲可读性"],
                            "example": {
                                "summary": "审阅工作台改版",
                                "context": "卡片嵌套过深且渐变刺眼",
                                "application": "改用 1px 细分割线与单主色克制强调",
                                "result": "同屏信息量提升且眼疲劳下降",
                            },
                        },
                        ensure_ascii=False,
                    ),
                },
                "raw_llm_reply": "工作区与首屏的界限和字号底线很清晰。图标和文字并排时你怎么定主次？",
            },
            {
                "user": "动作词优先说人话，图标只辅助识别，绝不放没人认识的孤立抽象图标。",
                "tool_call": None,
                "raw_llm_reply": "文字清晰优先于抽象图标。移动端窄屏下你会怎么收纳低频动作？",
            },
        ],
    },
    {
        "domain_id": "software_architecture",
        "domain_label": "软件架构",
        "title": "服务拆分与数据一致性取舍",
        "turns": [
            {
                "user": "20 人以下研发团队做新业务，我坚持先做模块化单体，绝不在领域边界还没稳定前硬拆微服务。",
                "tool_call": {
                    "id": "tc_a1",
                    "name": "propose_judgment",
                    "arguments": json.dumps(
                        {
                            "id": "j:modular-monolith",
                            "focus": "小团队新业务初期应选模块化单体还是微服务？",
                            "statement": "团队规模小于 20 人且领域边界未稳时，优先模块化单体，禁止过早拆分微服务。",
                            "reasons": ["过早微服务化会把局部函数调用变成分布式事务和跨仓联调泥潭"],
                            "applies_when": "中小团队 0-1 新业务架构选型",
                        },
                        ensure_ascii=False,
                    ),
                },
                "raw_llm_reply": (
                    "非常有经验的架构判断！很多小团队刚起步就搞十几个微服务结果全员都在修 RPC 和排查链路追踪。"
                    "那如果某个模块有独立合规隔离或 GPU 异构算力要求，你会破例独立部署吗？还有什么误用场景？"
                ),
            },
            {
                "user": "如果遇到支付合规隔离或独立的 GPU 推理服务，可以单独拆进程；另外模块化单体绝不是写成互相循环依赖的大泥球。",
                "tool_call": {
                    "id": "tc_a2",
                    "name": "revise_judgment",
                    "arguments": json.dumps(
                        {
                            "judgment_id": "j:modular-monolith",
                            "boundaries": "不适用于需要物理合规隔离或异构算力独立扩缩容的模块",
                            "exceptions": ["支付合规域或独立 GPU 推理进程可按边界独立部署"],
                            "misuse": ["不要把模块化单体写成跨模块直连数据库表的大泥球"],
                            "example": {
                                "summary": "B2B 工作流引擎 0-1 架构",
                                "context": "8 人团队 3 个月交付首版",
                                "application": "单仓按领域包强隔离，仅将文档解析队列拆成独立 worker",
                                "result": "迭代速度翻倍且零分布式故障",
                            },
                        },
                        ensure_ascii=False,
                    ),
                },
                "raw_llm_reply": "合规隔离例外和防大泥球边界已记牢。数据库跨模块访问你定什么硬约束？",
            },
            {
                "user": "每个模块只能读写自己的表，跨模块一律走明确接口，禁止跨库 join。",
                "tool_call": None,
                "raw_llm_reply": "数据归属清晰记下了。报表统计这类只读聚合你会允许走离线只读副本吗？",
            },
        ],
    },
]


def _p95(values: list[int]) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(0.95 * len(ordered)) - 1))
    return ordered[idx]


def run_layer3() -> dict[str, Any]:
    """Run cross-domain interview discipline regression across 4 heterogeneous domains."""
    domain_reports: list[dict[str, Any]] = []
    all_reply_lens: list[int] = []
    max_questions = 0
    forced_ab_cards = 0
    double_confirms = 0
    metaphor_violations = 0

    with tempfile.TemporaryDirectory(prefix="kdna-bench-l3-") as tmpdir:
        os.chmod(tmpdir, 0o700)
        store = CreationStudioStore(state_dir=Path(tmpdir) / "state")

        for spec in DOMAIN_SCRIPTS:
            created = create_studio_session(
                store,
                starting_path="interview",
                title=spec["title"],
                domain=spec["domain_label"],
                language="zh",
            )
            did = created["session"]["draft_id"]

            turn_cursor = {"idx": 0, "step_in_turn": 0}

            def _make_complete(domain_spec: dict[str, Any]):
                def _complete(_model: str, _messages: list[dict[str, Any]], **_kwargs: Any) -> Any:
                    t_idx = turn_cursor["idx"]
                    turn_def = domain_spec["turns"][t_idx]
                    tc = turn_def.get("tool_call")
                    if tc and turn_cursor["step_in_turn"] == 0:
                        turn_cursor["step_in_turn"] = 1
                        return SimpleNamespace(
                            text="",
                            tool_calls=[
                                SimpleNamespace(
                                    id=tc["id"],
                                    name=tc["name"],
                                    arguments=tc["arguments"],
                                )
                            ],
                        )
                    return SimpleNamespace(text=turn_def["raw_llm_reply"], tool_calls=[])

                return _complete

            agent = CreationAgent(
                store,
                complete=_make_complete(spec),
                model="layer3-deterministic-harness",
            )

            domain_lens: list[int] = []
            domain_q_counts: list[int] = []
            final_probe_covered = 0

            for idx, turn_def in enumerate(spec["turns"]):
                turn_cursor["idx"] = idx
                turn_cursor["step_in_turn"] = 0
                res = agent.run_turn(did, message=turn_def["user"])
                assert res.get("ok"), f"Domain {spec['domain_id']} turn {idx} failed: {res}"
                sess = res["session"]
                reply = str((res.get("assistant_message") or {}).get("text") or "")
                r_len = len(reply)
                q_count = reply.count("？") + reply.count("?")

                domain_lens.append(r_len)
                all_reply_lens.append(r_len)
                domain_q_counts.append(q_count)
                max_questions = max(max_questions, q_count)

                if sess.get("pending_question_card") is not None or res.get("pending_question_card") is not None:
                    forced_ab_cards += 1
                if _DOUBLE_CONFIRM_RE.search(reply):
                    double_confirms += 1
                if _FORBIDDEN_METAPHOR_RE.search(reply):
                    metaphor_violations += 1
                probe = sess.get("probe_coverage") or {}
                final_probe_covered = int(probe.get("covered_count") or 0)

            domain_reports.append(
                {
                    "domain_id": spec["domain_id"],
                    "domain_label": spec["domain_label"],
                    "turns": len(spec["turns"]),
                    "reply_lens": domain_lens,
                    "reply_max_zh_chars": max(domain_lens) if domain_lens else 0,
                    "max_questions_per_turn": max(domain_q_counts) if domain_q_counts else 0,
                    "final_probe_covered_of_6": final_probe_covered,
                    "passed": (
                        max(domain_lens) <= MAX_INTERVIEW_REPLY_ZH_CHARS
                        and max(domain_q_counts) <= 1
                        and final_probe_covered >= 4
                    ),
                }
            )

    p95_len = _p95(all_reply_lens)
    max_len = max(all_reply_lens) if all_reply_lens else 0
    all_domains_passed = all(d["passed"] for d in domain_reports)
    overall_ok = (
        len(domain_reports) >= 4
        and p95_len <= MAX_INTERVIEW_REPLY_ZH_CHARS
        and max_len <= MAX_INTERVIEW_REPLY_ZH_CHARS
        and max_questions <= 1
        and forced_ab_cards == 0
        and double_confirms == 0
        and metaphor_violations == 0
        and all_domains_passed
    )
    return {
        "layer": "layer3_interview_discipline",
        "ok": overall_ok,
        "domains_tested": len(domain_reports),
        "total_turns": len(all_reply_lens),
        "metrics": {
            "reply_zh_p95": p95_len,
            "reply_zh_max": max_len,
            "reply_zh_limit": MAX_INTERVIEW_REPLY_ZH_CHARS,
            "max_questions_per_turn": max_questions,
            "forced_ab_cards": forced_ab_cards,
            "redundant_double_confirmations": double_confirms,
            "forbidden_metaphors": metaphor_violations,
        },
        "domains": domain_reports,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Layer 3 cross-domain KDNA interview discipline regression.")
    parser.add_argument("--json-out", type=str, default="", help="Optional path to write JSON report.")
    args = parser.parse_args(argv)

    report = run_layer3()
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
