"""设计成果的核验：把「字段填了」和「内容可信」分开。

原先的防线只检查字段非空——`published_validated` 有 citation 就算过、
`size_basis=formula` 有 size_calculation 就算过。这挡不住三种典型问题：

1. 引用是模型编的，项目文献库里根本没有这篇；
2. 量表挂了出处，但那篇文献不是该量表的来源；
3. 样本量写了「按公式计算」，实际既没参数也没过程。

这里不判断「对不对」，只判断「能不能在已有资料里对上」。对不上的，一律标记
为待核验，并且**永远不把结果标成可信**——`trusted` 恒为 False，人工审核才有
资格改变结论。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db_models import LiteratureImportBatch, LiteratureRecord
from app.modules.m0_literature.matching import dice_similarity, normalize_text

# 标题归一化后的相似度阈值。低于此值视为「对不上」，宁可判待核验也不放过。
_TITLE_MATCH_THRESHOLD = 0.72

_DOI_RE = re.compile(r"10\.\d{4,9}/[-._;()/:a-zA-Z0-9]+")
_NUMBER_RE = re.compile(r"\d")
_PARAM_HINTS = (
    "置信",
    "置信度",
    "误差",
    "margin",
    "power",
    "检验力",
    "效应量",
    "effect size",
    "比例",
    "方差",
    "z=",
    "z =",
    "p=",
    "p =",
    "n=",
    "n =",
    "n＝",
)

RefStatus = Literal["matched_verified", "matched_fulltext", "matched_metadata", "unmatched", "not_declared"]
ScaleStatus = Literal["user_provided", "self_developed", "citation_matched", "citation_unmatched", "not_used"]
SamplingStatus = Literal[
    "not_calculated",
    "by_judgement",
    "declared_parameters",
    "declared_without_parameters",
    "missing_calculation",
    # 阶段五新增：参数可解析且已由统计执行器确定性复算
    "recalculated_match",
    "recalculated_mismatch",
    "recalculated_no_declared_n",
    "recalculation_unavailable",
]

# 论断核验的三档：确定性核验（系统能判）、AI 辅助语义核验（模型可辅助但不算核验）、
# 人工确认（最终裁决）。任何一档都不自动把成果标为可信。
ClaimTier = Literal[
    "deterministic_matched",
    "deterministic_unmatched",
    "ai_semantic_pending",
    "manual_pending",
]


@dataclass
class ReferenceCheck:
    title: str
    declared_level: str
    status: RefStatus
    matched_record_id: str | None = None
    matched_title: str = ""
    score: float = 0.0
    matched_by: str = ""
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "declared_level": self.declared_level,
            "status": self.status,
            "matched_record_id": self.matched_record_id,
            "matched_title": self.matched_title,
            "score": round(self.score, 3),
            "matched_by": self.matched_by,
            "note": self.note,
        }


@dataclass
class ScaleCheck:
    scale_id: str
    name: str
    source_type: str
    status: ScaleStatus
    matched_record_id: str | None = None
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "scale_id": self.scale_id,
            "name": self.name,
            "source_type": self.source_type,
            "status": self.status,
            "matched_record_id": self.matched_record_id,
            "note": self.note,
        }


@dataclass
class SamplingCheck:
    size_basis: str
    status: SamplingStatus
    note: str = ""
    excerpt: str = ""
    # 确定性复算结果：只放系统真实算出来的数字，不放推测值。
    declared_n: int | None = None
    recalculated_n: int | None = None
    parameters: dict[str, Any] = field(default_factory=dict)
    verification_kind: str = "deterministic"

    def as_dict(self) -> dict[str, Any]:
        return {
            "size_basis": self.size_basis,
            "status": self.status,
            "note": self.note,
            "excerpt": self.excerpt,
            "declared_n": self.declared_n,
            "recalculated_n": self.recalculated_n,
            "parameters": self.parameters,
            "verification_kind": self.verification_kind,
        }


@dataclass
class ClaimCheck:
    """一条「文献支持哪条论断」的核验记录。

    ``tier`` 明确写出这条记录走到了哪一档：系统确定性核验、仍待语义核验、
    还是已进入人工确认。系统从不把语义核验当作已核实。
    """

    claim: str
    reference_title: str
    tier: ClaimTier
    reference_status: str = ""
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "claim": self.claim,
            "reference_title": self.reference_title,
            "tier": self.tier,
            "reference_status": self.reference_status,
            "note": self.note,
        }


@dataclass
class OutputVerification:
    references: list[ReferenceCheck] = field(default_factory=list)
    scales: list[ScaleCheck] = field(default_factory=list)
    sampling: SamplingCheck | None = None
    claims: list[ClaimCheck] = field(default_factory=list)
    literature_total: int = 0
    pending: list[str] = field(default_factory=list)

    @property
    def overall(self) -> str:
        if self.pending:
            return "needs_verification"
        if self.references or self.scales:
            return "matched_but_unreviewed"
        return "no_citable_claims"

    @property
    def trusted(self) -> bool:
        """系统永远不认定成果可信；只有人工审核可以改结论。"""

        return False

    def as_dict(self) -> dict[str, Any]:
        return {
            "overall": self.overall,
            "trusted": self.trusted,
            "note": "系统只做「能否与已有题录对上」的匹配检查，不判断内容对错，也不认定成果可信。",
            "literature_total": self.literature_total,
            "pending": self.pending,
            "references": [item.as_dict() for item in self.references],
            "scales": [item.as_dict() for item in self.scales],
            "sampling": self.sampling.as_dict() if self.sampling else None,
            "claims": [item.as_dict() for item in self.claims],
            "verification_tiers": {
                "deterministic": "题录匹配、参数可解析性、样本量复算——由系统直接判定",
                "ai_semantic": "论断内容是否被原文支持——模型只能辅助，系统不据此认定已核实",
                "manual": "最终裁决——只有研究者可以确认论断成立",
            },
        }


# ---------------------------------------------------------------- 文献匹配


def normalize_doi(value: str) -> str:
    text = (value or "").strip().lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:", "doi "):
        if text.startswith(prefix):
            text = text[len(prefix) :]
    match = _DOI_RE.search(text)
    return match.group(0).lower() if match else ""


def _project_literature(db: Session, project_id: str) -> list[LiteratureRecord]:
    """只取已确认批次、未删除、非重复的题录——暂存区里的不算依据。"""

    return list(
        db.scalars(
            select(LiteratureRecord)
            .join(
                LiteratureImportBatch,
                LiteratureImportBatch.batch_id == LiteratureRecord.batch_id,
            )
            .where(
                LiteratureRecord.project_id == project_id,
                LiteratureRecord.deleted_at.is_(None),
                LiteratureRecord.duplicate_of.is_(None),
                LiteratureImportBatch.status == "CONFIRMED",
            )
        ).all()
    )


def _match_one(
    *,
    title: str,
    doi: str,
    year: int | None,
    records: list[LiteratureRecord],
) -> tuple[LiteratureRecord | None, float, str]:
    if not records:
        return None, 0.0, ""

    target_doi = normalize_doi(doi)
    if target_doi:
        for record in records:
            if normalize_doi(record.doi) == target_doi:
                return record, 1.0, "doi"

    target_title = normalize_text(title)
    if not target_title:
        return None, 0.0, ""

    best: LiteratureRecord | None = None
    best_score = 0.0
    for record in records:
        score = dice_similarity(target_title, normalize_text(record.title or ""))
        if year and record.year and abs(int(record.year) - int(year)) > 1:
            score -= 0.1
        if score > best_score:
            best, best_score = record, score

    if best is not None and best_score >= _TITLE_MATCH_THRESHOLD:
        return best, best_score, "title"
    return None, max(best_score, 0.0), ""


def verify_references(
    db: Session, *, project_id: str, references: list[dict[str, Any]]
) -> tuple[list[ReferenceCheck], list[LiteratureRecord], list[ClaimCheck]]:
    records = _project_literature(db, project_id)
    checks: list[ReferenceCheck] = []
    claims: list[ClaimCheck] = []

    for item in references or []:
        title = str(item.get("title") or "").strip()
        declared = str(item.get("verification_level") or "")
        matched, score, matched_by = _match_one(
            title=title, doi=str(item.get("doi") or ""), year=item.get("year"), records=records
        )

        claim_text = str(item.get("claim_supported") or "").strip()

        if matched is None:
            checks.append(
                ReferenceCheck(
                    title=title,
                    declared_level=declared,
                    status="unmatched",
                    score=score,
                    note="项目文献库中找不到对应题录，可能为模型自行生成；不得作为研究依据引用",
                )
            )
            if claim_text:
                claims.append(
                    ClaimCheck(
                        claim=claim_text,
                        reference_title=title,
                        tier="deterministic_unmatched",
                        reference_status="unmatched",
                        note="所依据的题录在项目文献库中不存在，这条论断目前没有可定位的来源",
                    )
                )
            continue

        level = (matched.verification_level or "").strip()
        if level == "manually_verified":
            status: RefStatus = "matched_verified"
            note = "已在文献库中人工核验"
        elif level == "fulltext_imported":
            status = "matched_fulltext"
            note = "已配对全文，但未经人工核验"
        else:
            status = "matched_metadata"
            note = "仅题录元数据匹配，全文与内容均未核验"

        if declared == "manually_verified" and status != "matched_verified":
            note += "；成果声称「已人工核验」，与文献库状态不符"

        checks.append(
            ReferenceCheck(
                title=title,
                declared_level=declared,
                status=status,
                matched_record_id=matched.record_id,
                matched_title=matched.title,
                score=score,
                matched_by=matched_by,
                note=note,
            )
        )

        if claim_text:
            if status == "matched_verified":
                tier: ClaimTier = "manual_pending"
                claim_note = (
                    "题录已人工核验；但「原文是否支持该论断」属于内容判断，系统不做语义裁决，"
                    "仍需研究者对照原文确认"
                )
            else:
                tier = "ai_semantic_pending"
                claim_note = (
                    "题录可匹配，但全文与内容均未核验；该论断能否成立只能由模型辅助阅读后交人工确认，"
                    "系统不认定其已被支持"
                )
            claims.append(
                ClaimCheck(
                    claim=claim_text,
                    reference_title=title,
                    tier=tier,
                    reference_status=status,
                    note=claim_note,
                )
            )

    return checks, records, claims


# ---------------------------------------------------------------- 量表来源


def verify_scales(
    db: Session,
    *,
    project_id: str,
    scales: list[dict[str, Any]],
    record_ids: set[str] | None = None,
) -> list[ScaleCheck]:
    records = _project_literature(db, project_id)
    checks: list[ScaleCheck] = []

    for item in scales or []:
        scale_id = str(item.get("scale_id") or "")
        name = str(item.get("name") or "")
        source_type = str(item.get("source_type") or "self_developed")
        citation = str(item.get("citation") or "")

        if source_type == "not_used":
            checks.append(
                ScaleCheck(scale_id, name, source_type, "not_used", note="本次未使用量表")
            )
            continue
        if source_type == "self_developed":
            checks.append(
                ScaleCheck(
                    scale_id,
                    name,
                    source_type,
                    "self_developed",
                    note="自编量表；信效度需在预测试中自行报告",
                )
            )
            continue
        if source_type == "user_provided":
            checks.append(
                ScaleCheck(
                    scale_id,
                    name,
                    source_type,
                    "user_provided",
                    note="用户提供的量表；系统未核对授权文件本身",
                )
            )
            continue

        # published_validated：citation 必须能在项目文献库里对上。
        matched, score, matched_by = _match_one(
            title=citation, doi="", year=None, records=records
        )
        if matched is None:
            # citation 可能是「作者. 年份. 量表名」整句，退一步用包含关系再判一次。
            target = normalize_text(citation)
            fuzzy = None
            fuzzy_score = 0.0
            for record in records:
                record_title = normalize_text(record.title or "")
                if record_title and (record_title in target or target in record_title):
                    fuzzy, fuzzy_score = record, 1.0
                    break
            if fuzzy is not None:
                matched, score, matched_by = fuzzy, fuzzy_score, "contains"

        if matched is None:
            checks.append(
                ScaleCheck(
                    scale_id,
                    name,
                    source_type,
                    "citation_unmatched",
                    note=(
                        "声明为公开可用成熟量表，但出处无法在项目文献库中匹配；"
                        "不得视为已确认来源，需人工核对原文献"
                    ),
                )
            )
        else:
            checks.append(
                ScaleCheck(
                    scale_id,
                    name,
                    source_type,
                    "citation_matched",
                    matched_record_id=matched.record_id,
                    note=f"出处匹配到文献库题录（{matched_by}，相似度 {score:.2f}）；量表内容与原文献是否一致仍需人工核对",
                )
            )

    return checks


# ---------------------------------------------------------------- 样本量


_CONFIDENCE_RE = re.compile(r"(?:置信度|置信水平|confidence)[^\d]{0,8}(\d{2}(?:\.\d+)?)\s*%")
_MARGIN_RE = re.compile(r"(?:误差|误差界限|边际误差|margin)[^\d]{0,10}(\d+(?:\.\d+)?)\s*%")
_PROPORTION_RE = re.compile(r"(?:p\s*[=＝]\s*|比例[^\d]{0,6})(0?\.\d+)")
_DECLARED_N_RE = re.compile(r"(?:n\s*[=＝]\s*|样本量[^\d]{0,8}|需要\s*)(\d{2,6})")


def _parse_sample_parameters(text: str) -> dict[str, Any]:
    """从声明的计算过程里抽出可复算的参数；抽不到就不猜。"""

    params: dict[str, Any] = {}
    if match := _CONFIDENCE_RE.search(text):
        confidence = float(match.group(1))
        if 50 <= confidence < 100:
            params["confidence"] = confidence
            params["alpha"] = round(1 - confidence / 100, 6)
    if match := _MARGIN_RE.search(text):
        margin = float(match.group(1))
        if 0 < margin < 100:
            params["margin"] = round(margin / 100, 6)
    if match := _PROPORTION_RE.search(text):
        proportion = float(match.group(1))
        if 0 < proportion < 1:
            params["p"] = proportion
    if match := _DECLARED_N_RE.search(text):
        params["declared_n"] = int(match.group(1))
    return params


def _recalculate_sample_size(params: dict[str, Any]) -> int | None:
    """用受控统计执行器真实复算样本量；环境不可用时如实返回 None。"""

    if "margin" not in params:
        return None
    arguments = {
        "kind": "single_proportion",
        "p": params.get("p", 0.5),
        "margin": params["margin"],
        "alpha": params.get("alpha", 0.05),
    }
    try:
        from app.modules.statistics.runner import StatisticsError, execute

        outcome = execute("sample_size", arguments)
    except StatisticsError:
        return None
    except Exception:  # noqa: BLE001 - 复算失败不能影响核验本身的输出
        return None
    result = outcome.get("result") or {}
    value = result.get("n")
    return int(value) if isinstance(value, (int, float)) else None


def verify_sampling(sampling: dict[str, Any] | None) -> SamplingCheck | None:
    if not sampling:
        return None

    basis = str(sampling.get("size_basis") or "not_calculated")
    calculation = str(sampling.get("size_calculation") or "").strip()

    if basis == "not_calculated":
        return SamplingCheck(
            basis,
            "not_calculated",
            note="未声明样本量计算依据；本设计不提供可核对的样本量",
        )

    if basis in {"quota_practical", "saturation_judgement"}:
        return SamplingCheck(
            basis,
            "by_judgement",
            note="按配额或饱和判断确定规模，不属于公式计算，无需复算；需在报告中说明判断依据",
            excerpt=calculation[:200],
        )

    # formula / power_analysis：必须同时有数字与参数线索，才勉强算「声明了参数」。
    if not calculation:
        return SamplingCheck(
            basis,
            "missing_calculation",
            note="声明按公式/检验力计算，但未给出计算过程",
        )

    hits = [hint for hint in _PARAM_HINTS if hint in calculation]
    has_number = bool(_NUMBER_RE.search(calculation))

    # 参数能解析出来就真复算一次：这是确定性核验，不是「看着像写了参数」。
    parsed = _parse_sample_parameters(calculation)
    planned = sampling.get("planned_size")
    declared_n = parsed.get("declared_n") or (int(planned) if isinstance(planned, (int, float)) and planned else None)
    if "margin" in parsed:
        recalculated = _recalculate_sample_size(parsed)
        if recalculated is None:
            return SamplingCheck(
                basis,
                "recalculation_unavailable",
                note="参数可解析，但统计环境不可用，无法确定性复算；需人工核对",
                excerpt=calculation[:200],
                declared_n=declared_n,
                parameters=parsed,
            )
        common = dict(
            excerpt=calculation[:200],
            declared_n=declared_n,
            recalculated_n=recalculated,
            parameters=parsed,
        )
        if declared_n is None:
            return SamplingCheck(
                basis,
                "recalculated_no_declared_n",
                note=(
                    f"按声明参数复算 n={recalculated}（单比例公式，p={parsed.get('p', 0.5)}，"
                    f"误差 {parsed['margin'] * 100:.1f}%）；成果未写明计划样本量，无法比对，需人工确认"
                ),
                **common,
            )
        # 允许 ±2 的取整与进位差异，超出即判不一致。
        if abs(int(declared_n) - recalculated) <= 2:
            return SamplingCheck(
                basis,
                "recalculated_match",
                note=(
                    f"确定性复算通过：声明 n={declared_n}，按同样参数复算 n={recalculated}，差异在取整范围内"
                ),
                **common,
            )
        return SamplingCheck(
            basis,
            "recalculated_mismatch",
            note=(
                f"确定性复算不一致：声明 n={declared_n}，按声明参数复算 n={recalculated}；"
                "请核对公式、参数与取整方式，未核对前不得作为样本量依据"
            ),
            **common,
        )

    if has_number and len(hits) >= 2:
        return SamplingCheck(
            basis,
            "declared_parameters",
            note=(
                "计算过程中给出了数字与参数线索（"
                + "、".join(hits[:4])
                + "）；参数不完整，系统**未复算数值正确性**"
            ),
            excerpt=calculation[:200],
            declared_n=declared_n,
            parameters=parsed,
        )

    return SamplingCheck(
        basis,
        "declared_without_parameters",
        note="给出了文字说明，但缺少可核对的参数与数字；无法验证计算过程",
        excerpt=calculation[:200],
        declared_n=declared_n,
        parameters=parsed,
    )


# ---------------------------------------------------------------- 汇总


def verify_output(
    db: Session,
    *,
    project_id: str,
    content: dict[str, Any],
) -> OutputVerification:
    """对一份设计成果做核验。任何一项对不上都进 pending。"""

    references = content.get("references") or []
    if not isinstance(references, list):
        references = []
    ref_checks, records, claim_checks = verify_references(
        db, project_id=project_id, references=references
    )

    scales = content.get("scales") or []
    if not isinstance(scales, list):
        scales = []
    scale_checks = verify_scales(db, project_id=project_id, scales=scales)

    sampling_check = verify_sampling(content.get("sampling_spec"))

    pending: list[str] = []
    for check in ref_checks:
        if check.status == "unmatched":
            pending.append(f"引用无法匹配：{check.title[:40]}")
        elif check.status in {"matched_metadata", "matched_fulltext"} and check.declared_level == "manually_verified":
            pending.append(f"引用核验等级自述与文献库状态不符：{check.title[:40]}")
    for check in scale_checks:
        if check.status == "citation_unmatched":
            pending.append(f"量表来源无法匹配：{check.scale_id} {check.name[:20]}")
    if sampling_check and sampling_check.status in {
        "missing_calculation",
        "declared_without_parameters",
        "recalculated_mismatch",
        "recalculated_no_declared_n",
        "recalculation_unavailable",
    }:
        pending.append(f"样本量计算无法核对：{sampling_check.status}")
    for claim in claim_checks:
        if claim.tier == "deterministic_unmatched":
            pending.append(f"论断缺少可定位来源：{claim.claim[:40]}")
        elif claim.tier == "ai_semantic_pending":
            pending.append(f"论断待语义核验与人工确认：{claim.claim[:40]}")

    return OutputVerification(
        references=ref_checks,
        scales=scale_checks,
        sampling=sampling_check,
        claims=claim_checks,
        literature_total=len(records),
        pending=pending,
    )


def render_verification_block(verification: OutputVerification) -> str:
    """在正文前插入核验状态。用引用块，避免打断原有标题层级。"""

    lines: list[str] = [
        "> **核验状态：待人工核验（系统不认定本成果可信）**",
        ">",
        f"> 项目文献库题录 {verification.literature_total} 条；系统只判断能否对上，不判断内容对错。",
    ]

    if verification.references:
        unmatched = [item for item in verification.references if item.status == "unmatched"]
        matched = len(verification.references) - len(unmatched)
        lines.append(
            f"> 文献引用 {len(verification.references)} 条：可匹配 {matched} 条，无法匹配 {len(unmatched)} 条。"
        )
        for item in unmatched[:5]:
            lines.append(f"> - ✗ 无法匹配：{item.title[:60]}")

    if verification.scales:
        bad = [item for item in verification.scales if item.status == "citation_unmatched"]
        lines.append(f"> 量表 {len(verification.scales)} 个：来源无法匹配 {len(bad)} 个。")
        for item in bad[:5]:
            lines.append(f"> - ✗ 来源待核：{item.scale_id} {item.name[:40]}")

    if verification.sampling:
        lines.append(
            f"> 样本量：{verification.sampling.status} —— {verification.sampling.note}"
        )

    if verification.claims:
        unmatched_claims = [item for item in verification.claims if item.tier == "deterministic_unmatched"]
        semantic = [item for item in verification.claims if item.tier == "ai_semantic_pending"]
        lines.append(
            f"> 文献论断 {len(verification.claims)} 条：无来源 {len(unmatched_claims)} 条，"
            f"待语义核验 {len(semantic)} 条，其余待人工确认。"
        )
        for item in unmatched_claims[:5]:
            lines.append(f"> - ✗ 论断无来源：{item.claim[:50]}")

    if verification.pending:
        lines.append(">")
        lines.append(f"> 共 {len(verification.pending)} 项需核实，未核实前不得作为正式成果引用。")

    return "\n".join(lines)
