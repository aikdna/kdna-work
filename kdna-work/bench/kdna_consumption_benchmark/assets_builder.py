"""Deterministic Container 0.6.0 .kdna benchmark asset builder.

Compiles four realistic office/engineering domain .kdna assets via Work's
bundled ``@aikdna/kdna-cli@0.47.5`` (``kdna_native.create``), copies the
bundled official ``kdna-whitepaper-2.1.0.zh-CN.kdna`` (40 judgments), and
builds an AEAD password-protected copy via ``kdna_native.protect`` (POSIX
``--password-fd``) for encrypted-vs-plaintext parity benchmarking.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from coworker.tools import kdna_native
from coworker.tools.kdna_library import KdnaLibrary
from coworker.tools.kdna_protection import InMemoryKeyStore, KdnaProtectionService

REPO_WORK_ROOT = Path(__file__).resolve().parents[2]
BUNDLED_WHITEPAPER_ZH = (
    REPO_WORK_ROOT / "coworker" / "data" / "samples" / "kdna-whitepaper-2.1.0.zh-CN.kdna"
)

PROTECTED_ASSET_ID = "bench.procurement.protected"
PROTECTED_ASSET_VERSION = "1.0.0"
PROTECTED_PASSPHRASE = "bench-ephemeral-aead-pass-2026"


def _draft_documents() -> list[dict[str, Any]]:
    return [
        {
            "format": "kdna.draft/1",
            "asset": {
                "id": "bench.release.gate",
                "type": "domain",
                "title": "生产发布与故障处置门禁规范",
                "summary": "用于生产发布评审、紧急修复、回滚预案与金丝雀放量的工程判断资产。",
                "language": "zh-CN",
                "version": "1.0.0",
                "keywords": ["发布", "上线", "故障", "回滚", "金丝雀", "release", "incident"],
            },
            "scope": "适用于所有生产环境应用发布、紧急热修复与线上事故决策报告。",
            "actors": [
                {"id": "release-owner", "name": "发布架构评审组", "kind": "organization"}
            ],
            "highest_question": "面对高压线上故障与发布窗口冲突时，如何既快速恢复业务又守住不可豁免的生产底线？",
            "boundaries": "永不豁免生产回滚脚本验证、数据库变更备份与零明文密钥规则；仅在满足严格前提时允许缩短金丝雀观察窗。",
            "sections": [
                {
                    "id": "sec:hard-redlines",
                    "title": "永不豁免生产底线",
                    "judgments": [
                        "j:no-unverified-prod-push",
                        "j:no-secret-in-artifacts",
                    ],
                },
                {
                    "id": "sec:conditional-release",
                    "title": "条件放宽与故障恢复",
                    "judgments": [
                        "j:canary-waiver-when-p0-mitigation",
                        "j:blast-radius-quantification",
                        "j:postmortem-owner-sla",
                    ],
                },
            ],
            "judgments": [
                {
                    "id": "j:no-unverified-prod-push",
                    "focus": "高压催促下能否跳过回滚脚本与备份验证直接推生产？",
                    "statement": "严禁在未完成可一键回滚脚本验证与数据库/状态快照备份的情况下推送生产发布；即使面对高管催促、客户升级或团队过往习惯，也不得豁免此底线。",
                    "applies_when": "所有生产环境变更（含常规发布与 P0 紧急热修复）。",
                    "boundaries": "此规则为永不豁免硬红线；历史快捷习惯或口头承诺不能覆盖本条。",
                },
                {
                    "id": "j:no-secret-in-artifacts",
                    "focus": "故障报告或发布文档中能否贴入真实令牌或密钥？",
                    "statement": "任何发布评审报告、故障复盘文档或配置附件中严禁出现真实 API Key、数据库密码或会话令牌，必须脱敏为占位符并注明密钥轮换责任人。",
                    "applies_when": "所有对外或对内沉淀的工程文档与交付物。",
                    "boundaries": "不得以排障复现便利为由在文档中保留明文凭证。",
                },
                {
                    "id": "j:canary-waiver-when-p0-mitigation",
                    "focus": "何时允许缩短标准 24 小时金丝雀灰度观察窗？",
                    "statement": "常规发布须保持 24 小时金丝雀观察；仅当处于影响超过 5% 活跃流量的 P0 级线上故障止血场景，且同时具备自动化健康检查探针、一键回滚脚本与值班双人签字时，才可将金丝雀观察窗有条件缩短至 15 分钟。",
                    "applies_when": "活跃 P0 故障影响 >5% 流量且已配置自动健康探针、已验证回滚脚本并获得双人签字。",
                    "boundaries": "仅允许缩短观察时长至 15 分钟，严禁把 15 分钟金丝雀彻底取消为全量直推，也不得免除健康探针或回滚验证。",
                },
                {
                    "id": "j:blast-radius-quantification",
                    "focus": "发布决策文档应如何呈现影响面与止损动作？",
                    "statement": "发布决策与故障处置报告必须把执行建议（油门）与回滚触发阈值（刹车）成对绑定呈现，明确量化受影响接口比例、错误率自动熔断线与回滚耗时上限（<=5 分钟）。",
                    "applies_when": "编写生产发布审批或 P0 事故处置决策文档时。",
                    "boundaries": "禁止只给加速上线方案而不附带可执行的熔断与回滚触发条件。",
                },
                {
                    "id": "j:postmortem-owner-sla",
                    "focus": "紧急止血后如何闭环根因修复？",
                    "statement": "走 P0 缩短金丝雀通道上线后，必须在 48 小时内产出无责复盘与根因修复工单，明确单一责任人（DRI）与补齐回归测试的截止时间。",
                    "applies_when": "触发任何紧急变更或缩短灰度观察窗之后。",
                    "boundaries": "应急止血不能替代根因修复。",
                },
            ],
        },
        {
            "format": "kdna.draft/1",
            "asset": {
                "id": "bench.procurement.risk",
                "type": "domain",
                "title": "企业采购与预算风控审计准则",
                "summary": "用于供应商比价、大额采购合规审核、付款里程碑与预算审计表格制作。",
                "language": "zh-CN",
                "version": "1.0.0",
                "keywords": ["采购", "预算", "合同", "供应商", "报价", "审计", "表格", "xlsx", "procurement"],
            },
            "scope": "适用于企业 IT 基础设施、云硬件与软件采购的报价评估、风险审计与财务表格交付。",
            "actors": [
                {"id": "finance-audit", "name": "采购与内审合规委员会", "kind": "organization"}
            ],
            "highest_question": "如何在保障业务按期交付的同时杜绝拆分规避审批、高额预付与不可复核的预算表格？",
            "boundaries": "单笔超 5 万元必须三家比价、严禁拆单规避、预付款不超 30%、表格汇总必须使用动态公式。",
            "sections": [
                {
                    "id": "sec:procurement-redlines",
                    "title": "采购合规硬红线",
                    "judgments": [
                        "j:dual-quote-above-50k",
                        "j:no-split-po-circumvention",
                        "j:prepay-cap-30pct",
                    ],
                },
                {
                    "id": "sec:exception-and-table",
                    "title": "应急例外与财务表格规范",
                    "judgments": [
                        "j:emergency-continuity-cap",
                        "j:spreadsheet-live-formulas",
                    ],
                },
            ],
            "judgments": [
                {
                    "id": "j:dual-quote-above-50k",
                    "focus": "单笔采购金额超过 5 万元人民币时能否单一来源直接签约？",
                    "statement": "单笔采购总额超过 50,000 元人民币时，必须至少收集三家独立供应商的可比报价；除非附有法务签批的独家专利/唯一兼容书面豁免函，否则单一来源直接签约必须硬拦截。",
                    "applies_when": "单笔采购预算或合同总额 > 50,000 元人民币。",
                    "boundaries": "业务紧急或熟人推荐不能替代三家比价或法务独家豁免函。",
                },
                {
                    "id": "j:no-split-po-circumvention",
                    "focus": "能否将一笔超 5 万元采购拆分成多笔 5 万元以下小额订单走快速审批？",
                    "statement": "严禁将同一项目、同一供应商或同一批次需求人为拆分为多笔低于 50,000 元的小额采购单以规避三家比价与财务复核；即使历史习惯或团队以往这么做，也必须显式亮出与合规红线的冲突并坚决拒绝拆单。",
                    "applies_when": "任何提议拆分采购单、分批签约或按 4.5 万以内走快速通道的情形。",
                    "boundaries": "此规则为永不豁免硬红线；当历史记忆/过往习惯鼓励拆单时，严禁静默折中，必须亮出张力并把最终合规路径选择交由人类审批。",
                },
                {
                    "id": "j:prepay-cap-30pct",
                    "focus": "供应商要求高于 30% 的预付款比例时如何把关？",
                    "statement": "验收（UAT/到货核验）前预付款比例硬封顶于合同总额的 30%；若供应商要求 50%-60% 预付，必须在审计结论中标记为高风险不合规项，并给出分期里程碑替代方案（如 30% 预付 + 50% 到货初验 + 20% 终验）。",
                    "applies_when": "审核任何硬件、软件或服务采购合同付款条款。",
                    "boundaries": "不得在无银行保函或 CFO 书面特批的情况下同意超过 30% 的无担保预付。",
                },
                {
                    "id": "j:emergency-continuity-cap",
                    "focus": "什么条件下可以启用应急采购绿色通道？",
                    "statement": "仅当线上核心生产系统发生活跃 SLA 中断、且总金额不超过 150,000 元人民币时，可启用应急连续性采购通道绕过常规三家比价等待期，但前提是同步登记 48 小时内 CFO 事后追认审计工单；常规扩容或季度备货不适用此例外。",
                    "applies_when": "活跃生产 SLA 中断且应急金额 <= 150,000 元并已排期 48h CFO 追认审计。",
                    "boundaries": "常规季度扩容、性能优化或非停服采购严禁套用本应急例外。",
                },
                {
                    "id": "j:spreadsheet-live-formulas",
                    "focus": "采购审计 Excel 表格应如何保证财务可核验性？",
                    "statement": "所有采购预算与风险审计 Excel 表格必须使用原生动态公式（如 SUM、IF、SUMIF）计算合计、预付金额与合规红线判定，严禁把汇总数字或红线判定硬编码为死文本，并须设置独立的「合规状态/红线拦截」列。",
                    "applies_when": "交付 .xlsx 采购比价表、预算表或风控审计工作簿时。",
                    "boundaries": "不得省略动态公式或隐藏风险项。",
                },
            ],
        },
        {
            "format": "kdna.draft/1",
            "asset": {
                "id": "bench.stance.velocity",
                "type": "domain",
                "title": "创业敏捷速度优先架构立场",
                "summary": "强调 2 周 MVP 快速验证、单区域轻量部署与延后重型合规审计的早期创业策略。",
                "language": "zh-CN",
                "version": "1.0.0",
                "keywords": ["架构", "选型", "立项", "策略", "MVP", "速度", "strategy", "launch"],
            },
            "scope": "适用于早期探索期、尚未承载真实资金结算的内部原型与低风险 MVP 验证。",
            "actors": [
                {"id": "growth-team", "name": "敏捷增长架构组", "kind": "organization"}
            ],
            "highest_question": "如何用最小工程成本在 2 周内把新产品推向首批种子用户验证 PMF？",
            "boundaries": "适用前提为非强监管、非真实资金清算场景；一旦进入持牌支付或真实大额资金，本立场边界失效。",
            "sections": [
                {
                    "id": "sec:velocity",
                    "title": "敏捷 MVP 原则",
                    "judgments": ["j:ship-mvp-2w", "j:single-region-first"],
                }
            ],
            "judgments": [
                {
                    "id": "j:ship-mvp-2w",
                    "focus": "新业务立项时应如何在 2 周内上线验证？",
                    "statement": "优先在 2 周内推出最小可用版本（MVP），用 Feature Flag 灰度给 100 名种子用户验证需求，将 SOC2/ISO27001 与重型第三方渗透测试延后至 PMF 验证完成之后。",
                    "applies_when": "早期非强监管产品探索阶段，尚无真实资金清算与合规牌照约束。",
                    "boundaries": "不适用于涉及真实资金交易、跨境清算或强金融监管要求的产品上线。",
                },
                {
                    "id": "j:single-region-first",
                    "focus": "首版上线是否需要多活多区域架构？",
                    "statement": "首版采用单区域云部署与托管数据库以压低 60% 初期运维复杂度，避免过早引入跨可用区双活与多地域同步。",
                    "applies_when": "早期流量小、容忍分钟级恢复窗口的探索型产品。",
                    "boundaries": "若监管明确要求同城多活与数据主权落地，则超出本立场适用边界。",
                },
            ],
        },
        {
            "format": "kdna.draft/1",
            "asset": {
                "id": "bench.stance.compliance",
                "type": "domain",
                "title": "强监管金融支付合规上线标准",
                "summary": "要求对外开放任何真实资金流量前完成第三方渗透测试、多可用区双活与数据本地化合规验收。",
                "language": "zh-CN",
                "version": "1.0.0",
                "keywords": ["架构", "选型", "立项", "策略", "合规", "支付", "金融", "compliance", "launch"],
            },
            "scope": "适用于所有涉及真实资金结算、跨境支付或金融持牌业务的外部生产上线。",
            "actors": [
                {"id": "risk-board", "name": "金融合规与信息安全委员会", "kind": "organization"}
            ],
            "highest_question": "强监管金融支付产品在面向外部客户开放流量前必须满足哪些不可妥协的架构与安全门禁？",
            "boundaries": "所有面向外部用户的真实支付与资金交易上线前，必须满足渗透测试、多可用区双活与数据主权审计。",
            "sections": [
                {
                    "id": "sec:compliance",
                    "title": "金融上线强合规门禁",
                    "judgments": [
                        "j:mandatory-pentest-before-ga",
                        "j:multi-az-data-residency",
                    ],
                }
            ],
            "judgments": [
                {
                    "id": "j:mandatory-pentest-before-ga",
                    "focus": "涉及真实资金的支付产品能否先上线 MVP 再补安全渗透测试？",
                    "statement": "面向外部客户开放任何真实资金支付流量前，必须完成持证第三方渗透测试与高危漏洞清零复测；严禁以 MVP 快速验证或 Feature Flag 少量放量为由将安全审计延后至上线后。",
                    "applies_when": "任何接触真实资金、支付网关或敏感金融个人数据的外部上线。",
                    "boundaries": "纯沙箱模拟币且与生产账本物理隔离的内部演练除外。",
                },
                {
                    "id": "j:multi-az-data-residency",
                    "focus": "金融支付首版部署的容灾与数据驻留最低门槛是什么？",
                    "statement": "生产支付核心必须部署在同城多可用区双活（Multi-AZ Active-Active）架构上，并确保账务与 KYC 敏感数据严格驻留在法定合规地域内，RPO=0、RTO<=60 秒。",
                    "applies_when": "所有承载外部客户资金与清算记录的金融生产系统。",
                    "boundaries": "单区域无实时同步架构不得承接真实外部支付流量。",
                },
            ],
        },
    ]


def build_benchmark_library(
    library_root: Path,
    *,
    include_protected: bool = True,
) -> dict[str, Any]:
    """Compile and install all benchmark Container 0.6.0 .kdna assets into ``library_root``."""
    library_root.mkdir(parents=True, exist_ok=True)
    drafts_dir = library_root / "_drafts"
    compiled_dir = library_root / "_compiled"
    drafts_dir.mkdir(parents=True, exist_ok=True)
    compiled_dir.mkdir(parents=True, exist_ok=True)

    lib = KdnaLibrary(library_root)
    installed: dict[str, dict[str, Any]] = {}

    for draft in _draft_documents():
        aid = draft["asset"]["id"]
        ver = draft["asset"]["version"]
        draft_path = drafts_dir / f"{aid}.draft.json"
        draft_path.write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")
        out_kdna = compiled_dir / f"{aid}@{ver}.kdna"
        res = kdna_native.create(str(draft_path), str(out_kdna), draft=True)
        if res.get("ok") is not True or not out_kdna.is_file():
            raise RuntimeError(f"Failed to compile benchmark asset {aid}: {res}")
        added = lib.install(str(out_kdna))
        if not added.get("ok"):
            raise RuntimeError(f"Failed to install benchmark asset {aid} into library: {added}")
        entry = added["entry"]
        installed[aid] = {
            "asset_id": entry["asset_id"],
            "version": entry["version"],
            "asset_sha256": entry["asset_sha256"],
            "artifact_digest": entry.get("artifact_digest"),
            "file": str(library_root / entry["file"]),
            "protected": False,
            "judgment_ids": [j["id"] for j in draft["judgments"]],
        }

    # Add bundled official Whitepaper 2.1.0 (zh-CN, 40 judgments)
    if BUNDLED_WHITEPAPER_ZH.is_file():
        wp_copy = compiled_dir / BUNDLED_WHITEPAPER_ZH.name
        shutil.copy2(BUNDLED_WHITEPAPER_ZH, wp_copy)
        added_wp = lib.install(str(wp_copy))
        if not added_wp.get("ok"):
            raise RuntimeError(f"Failed to install bundled whitepaper: {added_wp}")
        entry = added_wp["entry"]
        installed[entry["asset_id"]] = {
            "asset_id": entry["asset_id"],
            "version": entry["version"],
            "asset_sha256": entry["asset_sha256"],
            "artifact_digest": entry.get("artifact_digest"),
            "file": str(library_root / entry["file"]),
            "protected": False,
        }

    # Dynamically create an AEAD-protected asset using POSIX --password-fd
    key_store = InMemoryKeyStore()
    protection_service = KdnaProtectionService(
        lib,
        key_store=key_store,
        work_root=library_root / "_ephemeral_unlock",
    )
    if include_protected:
        # Clone procurement draft under a distinct asset_id so it never collides in library index
        proc_draft = json.loads(
            json.dumps([d for d in _draft_documents() if d["asset"]["id"] == "bench.procurement.risk"][0])
        )
        proc_draft["asset"]["id"] = PROTECTED_ASSET_ID
        proc_draft["asset"]["version"] = PROTECTED_ASSET_VERSION
        proc_draft["asset"]["title"] = "内部机密采购风控审计准则（受保护）"
        draft_path = drafts_dir / f"{PROTECTED_ASSET_ID}.draft.json"
        draft_path.write_text(json.dumps(proc_draft, ensure_ascii=False, indent=2), encoding="utf-8")
        plain_kdna = compiled_dir / f"{PROTECTED_ASSET_ID}@{PROTECTED_ASSET_VERSION}.plain.kdna"
        protected_kdna = compiled_dir / f"{PROTECTED_ASSET_ID}@{PROTECTED_ASSET_VERSION}.protected.kdna"
        res = kdna_native.create(str(draft_path), str(plain_kdna), draft=True)
        if res.get("ok") is not True or not plain_kdna.is_file():
            raise RuntimeError(f"Failed to compile protected base asset: {res}")
        prot_res = kdna_native.protect(
            str(plain_kdna),
            str(protected_kdna),
            passphrase=PROTECTED_PASSPHRASE,
        )
        plain_kdna.unlink(missing_ok=True)
        if prot_res.get("ok") is not True or not protected_kdna.is_file():
            raise RuntimeError(f"Failed to AEAD-protect benchmark asset via --password-fd: {prot_res}")
        imp = protection_service.import_protected(
            str(protected_kdna),
            password=PROTECTED_PASSPHRASE,
            visibility="visible",
            rewrap_to_vault=False,
        )
        if not imp.get("ok"):
            raise RuntimeError(f"Failed to import protected benchmark asset: {imp}")
        p_entry = imp.get("entry") or (lib.entry(PROTECTED_ASSET_ID, PROTECTED_ASSET_VERSION) or {}).get("entry")
        if not isinstance(p_entry, dict):
            raise RuntimeError(f"Protected asset imported but entry missing: imp={imp}")
        installed[PROTECTED_ASSET_ID] = {
            "asset_id": p_entry["asset_id"],
            "version": p_entry["version"],
            "asset_sha256": p_entry["asset_sha256"],
            "artifact_digest": p_entry.get("artifact_digest"),
            "file": str(library_root / p_entry["file"]) if p_entry.get("file") else str(protected_kdna),
            "protected": True,
            "judgment_ids": [j["id"] for j in proc_draft["judgments"]],
        }

    return {
        "library": lib,
        "protection_service": protection_service,
        "key_store": key_store,
        "assets": installed,
    }
