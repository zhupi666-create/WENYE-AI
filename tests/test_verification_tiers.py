"""阶段五第 9 条：样本量确定性复算与文献论断三档分级。

这一层要守住一条边界：**系统只做能算的部分**。

* 参数可解析 → 交给受控统计执行器真算一次，声明值与复算值差超出取整范围就报
  不一致，不通过时进 ``pending``；
* 参数抽不全就明说「未复算」，不拿「看着像写了参数」冒充已核对；
* 论断是否被原文支持属于内容判断，系统只分到
  「题录不存在 / 待语义核验 / 待人工确认」三档，永远不自行认定论断成立。
"""

from __future__ import annotations

import pytest

from app.core.database import SessionLocal
from app.core.db_models import LiteratureImportBatch, LiteratureRecord
from app.modules.m1_research_design import verification
from app.modules.m1_research_design.verification import (
    verify_output,
    verify_references,
    verify_sampling,
)


# ---------------------------------------------------------------------------
# 夹具：独立用户 + 项目，题录走「已确认批次」才被当作依据
# ---------------------------------------------------------------------------


def _project(api_client, *, label: str) -> tuple[str, str]:
    from uuid import uuid4

    suffix = uuid4().hex[:8]
    user_id = f"user_verify_{suffix}"
    created = api_client.post(
        "/api/v1/projects",
        json={"name": f"核验分级-{label}", "topic": "非遗传承人口述"},
        headers={"X-User-Id": user_id},
    )
    assert created.status_code == 201, created.text
    return user_id, created.json()["project_id"]


def _add_record(
    db,
    *,
    user_id: str,
    project_id: str,
    record_id: str,
    title: str,
    verification_level: str = "metadata_only",
    batch_status: str = "CONFIRMED",
) -> None:
    batch = LiteratureImportBatch(
        batch_id=f"lib_{record_id}",
        project_id=project_id,
        owner_user_id=user_id,
        file_name="refs.ris",
        detected_format="ris",
        total_records=1,
        imported_count=1,
        status=batch_status,
    )
    record = LiteratureRecord(
        record_id=record_id,
        project_id=project_id,
        owner_user_id=user_id,
        batch_id=batch.batch_id,
        title=title,
        year=2020,
        verification_level=verification_level,
        dedupe_key=record_id,
    )
    db.add_all([batch, record])
    db.commit()


# ---------------------------------------------------------------------------
# 样本量：确定性复算
# ---------------------------------------------------------------------------


def test_sampling_recalculation_matches_declared_n() -> None:
    """声明 n 与按同样参数复算的结果一致 → 判 match。"""

    check = verify_sampling(
        {
            "size_basis": "formula",
            "size_calculation": "按单比例公式，置信度 95%，允许误差 ±5%，取 p=0.5，需要 385 人",
        }
    )

    assert check is not None
    assert check.status == "recalculated_match"
    assert check.recalculated_n == 385
    assert check.declared_n == 385
    assert check.parameters["alpha"] == 0.05
    assert check.parameters["margin"] == 0.05
    assert check.verification_kind == "deterministic"


def test_sampling_recalculation_mismatch_is_reported() -> None:
    """声明 n 与参数对不上 → 判不一致，并写明不得作为依据。"""

    check = verify_sampling(
        {
            "size_basis": "formula",
            "size_calculation": "置信度 95%，允许误差 ±5%，p=0.5，样本量 200",
        }
    )

    assert check is not None
    assert check.status == "recalculated_mismatch"
    assert check.recalculated_n == 385
    assert check.declared_n == 200
    assert "不得作为样本量依据" in check.note


def test_sampling_recalculation_tolerates_rounding() -> None:
    """取整方式不同造成的 ±2 以内差异不算不一致。"""

    check = verify_sampling(
        {
            "size_basis": "formula",
            "size_calculation": "置信度 95%，误差 5%，p=0.5，样本量 384",
        }
    )

    assert check is not None
    assert check.status == "recalculated_match"


def test_sampling_recalculation_without_declared_n() -> None:
    """参数够算但成果没写计划样本量 → 只复算，不判对错。"""

    check = verify_sampling(
        {
            "size_basis": "formula",
            "size_calculation": "置信度 95%，允许误差 ±5%，按 p=0.5 估计",
        }
    )

    assert check is not None
    assert check.status == "recalculated_no_declared_n"
    assert check.declared_n is None
    assert check.recalculated_n == 385
    assert "无法比对" in check.note


def test_sampling_declares_parameters_but_cannot_recalculate() -> None:
    """只写了检验力与效应量、没有误差界限时，不硬算，如实标注未复算。"""

    check = verify_sampling(
        {
            "size_basis": "power_analysis",
            "size_calculation": "按检验力 0.8、中等效应量 0.5 估算，参考 Cohen 表取 250 人",
        }
    )

    assert check is not None
    assert check.status == "declared_parameters"
    assert check.recalculated_n is None
    assert "未复算" in check.note


def test_sampling_reports_unavailable_when_executor_down(monkeypatch) -> None:
    """统计环境不可用时，不许假装复算过。"""

    def _boom(_params):
        return None

    monkeypatch.setattr(verification, "_recalculate_sample_size", _boom)

    check = verify_sampling(
        {
            "size_basis": "formula",
            "size_calculation": "置信度 95%，误差 5%，p=0.5，样本量 385",
        }
    )

    assert check is not None
    assert check.status == "recalculation_unavailable"
    assert check.recalculated_n is None
    assert "无法确定性复算" in check.note


def test_sampling_mismatch_enters_pending(api_client) -> None:
    """样本量对不上必须进 pending，而不是悄悄放过。"""

    user_id, project_id = _project(api_client, label="pending")
    db = SessionLocal()
    try:
        result = verify_output(
            db,
            project_id=project_id,
            content={
                "sampling_spec": {
                    "size_basis": "formula",
                    "size_calculation": "置信度 95%，误差 5%，p=0.5，样本量 150",
                }
            },
        )
    finally:
        db.close()

    assert result.sampling is not None
    assert result.sampling.status == "recalculated_mismatch"
    assert any("样本量计算无法核对" in item for item in result.pending)
    assert result.overall == "needs_verification"
    assert result.trusted is False
    assert user_id  # 仅用于说明夹具已建用户


def test_sampling_match_does_not_enter_pending(api_client) -> None:
    """复算一致的样本量不进 pending——确定性能对上的不必再交人工。"""

    _user_id, project_id = _project(api_client, label="match-ok")
    db = SessionLocal()
    try:
        result = verify_output(
            db,
            project_id=project_id,
            content={
                "sampling_spec": {
                    "size_basis": "formula",
                    "size_calculation": "置信度 95%，误差 5%，p=0.5，样本量 385",
                }
            },
        )
    finally:
        db.close()

    assert result.sampling is not None
    assert result.sampling.status == "recalculated_match"
    assert result.pending == []


# ---------------------------------------------------------------------------
# 论断：三档分级
# ---------------------------------------------------------------------------


def test_claim_without_locatable_reference_is_deterministic_unmatched(api_client) -> None:
    """所依据的题录在文献库里根本不存在 → 确定性判为无来源。"""

    user_id, project_id = _project(api_client, label="claim-missing")
    db = SessionLocal()
    try:
        checks, _records, claims = verify_references(
            db,
            project_id=project_id,
            references=[
                {
                    "title": "非物质文化遗产传承人认定制度的法理反思",
                    "claim_supported": "现行传承人认定偏重技艺水平而忽视社区认同",
                }
            ],
        )
    finally:
        db.close()

    assert checks[0].status == "unmatched"
    assert len(claims) == 1
    assert claims[0].tier == "deterministic_unmatched"
    assert "没有可定位的来源" in claims[0].note
    assert user_id


def test_claim_on_metadata_only_record_awaits_semantic_check(api_client) -> None:
    """题录对得上但只有元数据 → 只能算待语义核验，不认定已支持。"""

    user_id, project_id = _project(api_client, label="claim-metadata")
    db = SessionLocal()
    try:
        _add_record(
            db,
            user_id=user_id,
            project_id=project_id,
            record_id="lit_meta",
            title="非物质文化遗产传承人认定制度的法理反思",
            verification_level="metadata_only",
        )
    finally:
        db.close()

    db = SessionLocal()
    try:
        checks, _records, claims = verify_references(
            db,
            project_id=project_id,
            references=[
                {
                    "title": "非物质文化遗产传承人认定制度的法理反思",
                    "claim_supported": "现行传承人认定偏重技艺水平而忽视社区认同",
                }
            ],
        )
    finally:
        db.close()

    assert checks[0].status == "matched_metadata"
    assert claims[0].tier == "ai_semantic_pending"
    assert claims[0].reference_status == "matched_metadata"
    assert "不认定其已被支持" in claims[0].note


def test_claim_on_manually_verified_record_still_needs_human(api_client) -> None:
    """题录已人工核验 ≠ 论断已成立：语义判断仍留给研究者。"""

    user_id, project_id = _project(api_client, label="claim-manual")
    db = SessionLocal()
    try:
        _add_record(
            db,
            user_id=user_id,
            project_id=project_id,
            record_id="lit_manual",
            title="非物质文化遗产传承人认定制度的法理反思",
            verification_level="manually_verified",
        )
    finally:
        db.close()

    db = SessionLocal()
    try:
        checks, _records, claims = verify_references(
            db,
            project_id=project_id,
            references=[
                {
                    "title": "非物质文化遗产传承人认定制度的法理反思",
                    "claim_supported": "现行传承人认定偏重技艺水平而忽视社区认同",
                }
            ],
        )
    finally:
        db.close()

    assert checks[0].status == "matched_verified"
    assert claims[0].tier == "manual_pending"
    assert "仍需研究者对照原文确认" in claims[0].note


def test_unconfirmed_batch_records_are_not_treated_as_sources(api_client) -> None:
    """还在暂存区（PARSED）的题录不能拿来支撑论断。"""

    user_id, project_id = _project(api_client, label="claim-staged")
    db = SessionLocal()
    try:
        _add_record(
            db,
            user_id=user_id,
            project_id=project_id,
            record_id="lit_staged",
            title="非物质文化遗产传承人认定制度的法理反思",
            batch_status="PARSED",
        )
    finally:
        db.close()

    db = SessionLocal()
    try:
        checks, records, claims = verify_references(
            db,
            project_id=project_id,
            references=[
                {
                    "title": "非物质文化遗产传承人认定制度的法理反思",
                    "claim_supported": "现行传承人认定偏重技艺水平而忽视社区认同",
                }
            ],
        )
    finally:
        db.close()

    assert records == []
    assert checks[0].status == "unmatched"
    assert claims[0].tier == "deterministic_unmatched"


def test_pending_lists_unsupported_claims_but_not_manual_pending(api_client) -> None:
    """无来源论断进 pending；已人工核验题录上的论断不再重复催办题录本身。"""

    user_id, project_id = _project(api_client, label="claim-pending")
    db = SessionLocal()
    try:
        _add_record(
            db,
            user_id=user_id,
            project_id=project_id,
            record_id="lit_ok",
            title="非物质文化遗产传承人认定制度的法理反思",
            verification_level="manually_verified",
        )
    finally:
        db.close()

    db = SessionLocal()
    try:
        result = verify_output(
            db,
            project_id=project_id,
            content={
                "references": [
                    {
                        "title": "非物质文化遗产传承人认定制度的法理反思",
                        "verification_level": "manually_verified",
                        "claim_supported": "传承人认定偏重技艺水平",
                    },
                    {
                        "title": "乡村文化振兴中的仪式重构研究",
                        "claim_supported": "仪式重构能提升社区凝聚力",
                    },
                ]
            },
        )
    finally:
        db.close()

    assert len(result.claims) == 2
    tiers = {claim.tier for claim in result.claims}
    assert tiers == {"manual_pending", "deterministic_unmatched"}
    assert any("论断缺少可定位来源" in item for item in result.pending)
    assert not any("论断待语义核验与人工确认" in item for item in result.pending)
    assert result.as_dict()["verification_tiers"]["manual"].startswith("最终裁决")


def test_reference_without_claim_produces_no_claim_check(api_client) -> None:
    """只列题录、不声称支持任何论断时，不产生论断记录。"""

    user_id, project_id = _project(api_client, label="claim-none")
    db = SessionLocal()
    try:
        _checks, _records, claims = verify_references(
            db,
            project_id=project_id,
            references=[{"title": "非物质文化遗产传承人认定制度的法理反思"}],
        )
    finally:
        db.close()

    assert claims == []
    assert user_id


@pytest.mark.parametrize(
    ("calculation", "expected"),
    [
        ("未做样本量计算，按可得性取 30 人", "not_calculated"),
        ("按配额抽 40 人，接近饱和", "not_calculated"),
    ],
)
def test_undeclared_basis_never_looks_calculated(calculation: str, expected: str) -> None:
    """没声明计算依据时，不因为句子里出现数字就当作算过。"""

    check = verify_sampling({"size_basis": "not_calculated", "size_calculation": calculation})

    assert check is not None
    assert check.status == expected
    assert check.recalculated_n is None
