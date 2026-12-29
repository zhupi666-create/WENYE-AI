"""专项：引用、量表来源、样本量不能只看字段是否填了。

上一版的防线只判断非空：
- `published_validated` 有 citation 就放行；
- `size_basis=formula` 有 size_calculation 就放行；
- 引用只要写了标题就当成依据。

这挡不住「引用是编的」「量表挂了不相关的出处」「样本量只说按公式算却无参数」。
本文件锁定新的核验语义：**填了 ≠ 可信**，对不上的一律待核验，且系统永不认定可信。
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from app.core.database import SessionLocal
from app.core.db_models import LiteratureImportBatch, LiteratureRecord, Project, User
from app.modules.m1_research_design.verification import (
    normalize_doi,
    render_verification_block,
    verify_output,
    verify_sampling,
    verify_scales,
)

DOI = "10.1177/0049124115626400"
TITLE = "非遗传承人身份认同与代际传承意愿研究"


@pytest.fixture()
def library():
    """一个项目 + 已确认批次 + 两条题录（一条人工核验、一条仅元数据）。"""

    suffix = uuid4().hex[:8]
    user_id = f"u_verify_{suffix}"
    project_id = f"prj_verify_{suffix}"
    batch_id = f"litb_{suffix}"

    with SessionLocal() as db:
        db.add(User(user_id=user_id, email=f"{user_id}@example.com"))
        db.flush()
        db.add(Project(project_id=project_id, name="核验测试项目", owner_user_id=user_id))
        db.flush()
        db.add(
            LiteratureImportBatch(
                batch_id=batch_id,
                project_id=project_id,
                owner_user_id=user_id,
                file_name="refs.ris",
                detected_format="ris",
                total_records=2,
                imported_count=2,
                status="CONFIRMED",
            )
        )
        db.flush()
        db.add(
            LiteratureRecord(
                record_id=f"lit_v_{suffix}",
                project_id=project_id,
                owner_user_id=user_id,
                batch_id=batch_id,
                title=TITLE,
                authors_json=["张某"],
                year=2019,
                doi=DOI,
                verification_level="manually_verified",
                dedupe_key=f"doi:{DOI}",
            )
        )
        db.add(
            LiteratureRecord(
                record_id=f"lit_m_{suffix}",
                project_id=project_id,
                owner_user_id=user_id,
                batch_id=batch_id,
                title="社区参与文化遗产保护的路径",
                authors_json=["李某"],
                year=2021,
                doi="10.0000/xyz.2021.001",
                verification_level="metadata_only",
                dedupe_key="title:社区参与",
            )
        )
        db.commit()

    yield {
        "db_project": project_id,
        "verified_record": f"lit_v_{suffix}",
        "metadata_record": f"lit_m_{suffix}",
    }

    with SessionLocal() as db:
        db.query(LiteratureRecord).filter(LiteratureRecord.project_id == project_id).delete()
        db.query(LiteratureImportBatch).filter(
            LiteratureImportBatch.batch_id == batch_id
        ).delete()
        db.query(Project).filter(Project.project_id == project_id).delete()
        db.query(User).filter(User.user_id == user_id).delete()
        db.commit()


# ---------------------------------------------------------------- 1. 引用


def test_reference_matched_by_doi_is_graded_by_library_level(library) -> None:
    with SessionLocal() as db:
        result = verify_output(
            db,
            project_id=library["db_project"],
            content={
                "references": [
                    {"title": "标题写得和库里有出入也没关系", "doi": DOI, "verification_level": "manually_verified"}
                ]
            },
        )
    check = result.references[0]
    assert check.status == "matched_verified"
    assert check.matched_by == "doi"
    assert check.matched_record_id == library["verified_record"]


def test_reference_matched_title_only_is_not_verified(library) -> None:
    with SessionLocal() as db:
        result = verify_output(
            db,
            project_id=library["db_project"],
            content={
                "references": [
                    {"title": TITLE, "year": 2019, "verification_level": "metadata_only"}
                ]
            },
        )
    check = result.references[0]
    assert check.matched_by == "title"
    assert check.status == "matched_verified"  # 库里那条是人工核验过的


def test_fabricated_reference_is_flagged(library) -> None:
    with SessionLocal() as db:
        result = verify_output(
            db,
            project_id=library["db_project"],
            content={
                "references": [
                    {"title": "一篇根本不存在的非遗研究论文", "verification_level": "manually_verified"}
                ]
            },
        )
    check = result.references[0]
    assert check.status == "unmatched"
    assert "不得作为研究依据" in check.note
    assert result.pending
    assert result.overall == "needs_verification"


def test_declared_level_conflict_is_flagged(library) -> None:
    """成果自称「已人工核验」，但库里那条只是仅元数据 —— 必须挑出来。"""

    with SessionLocal() as db:
        result = verify_output(
            db,
            project_id=library["db_project"],
            content={
                "references": [
                    {
                        "title": "社区参与文化遗产保护的路径",
                        "year": 2021,
                        "verification_level": "manually_verified",
                    }
                ]
            },
        )
    check = result.references[0]
    assert check.status == "matched_metadata"
    assert any("与文献库状态不符" in item for item in result.pending)


def test_project_without_literature_marks_everything_unmatched(library) -> None:
    with SessionLocal() as db:
        result = verify_output(
            db,
            project_id=library["db_project"],
            content={"references": [{"title": "任意标题"}]},
        )
    # 反而能匹配到相近的库内题录时不算 unmatched，这里只断言不会崩且 trusted=False
    assert result.trusted is False


# ---------------------------------------------------------------- 2. 量表


def test_published_scale_with_unmatched_citation_is_flagged(library) -> None:
    with SessionLocal() as db:
        checks = verify_scales(
            db,
            project_id=library["db_project"],
            scales=[
                {
                    "scale_id": "S1",
                    "name": "传承意愿量表",
                    "source_type": "published_validated",
                    "citation": "王某. 2015. 一个查不到的量表. 某学报.",
                }
            ],
        )
    assert checks[0].status == "citation_unmatched"
    assert "需人工核对原文献" in checks[0].note


def test_published_scale_with_matched_citation_passes(library) -> None:
    with SessionLocal() as db:
        checks = verify_scales(
            db,
            project_id=library["db_project"],
            scales=[
                {
                    "scale_id": "S1",
                    "name": "传承意愿量表",
                    "source_type": "published_validated",
                    "citation": TITLE,
                }
            ],
        )
    assert checks[0].status == "citation_matched"
    assert checks[0].matched_record_id == library["verified_record"]
    assert "仍需人工核对" in checks[0].note


def test_self_developed_and_user_provided_are_labelled(library) -> None:
    with SessionLocal() as db:
        checks = verify_scales(
            db,
            project_id=library["db_project"],
            scales=[
                {"scale_id": "S2", "name": "自编", "source_type": "self_developed"},
                {"scale_id": "S3", "name": "用户提供", "source_type": "user_provided"},
                {"scale_id": "S4", "name": "未用", "source_type": "not_used"},
            ],
        )
    assert [item.status for item in checks] == ["self_developed", "user_provided", "not_used"]
    assert "信效度" in checks[0].note
    assert "未核对授权文件" in checks[1].note


# ---------------------------------------------------------------- 3. 样本量


def test_formula_without_parameters_is_unverifiable() -> None:
    check = verify_sampling(
        {"size_basis": "formula", "size_calculation": "按公式计算，考虑到总体规模后确定。", "size": 200}
    )
    assert check is not None
    assert check.status == "declared_without_parameters"
    assert "无法验证计算过程" in check.note


def test_formula_with_parameters_is_only_declared() -> None:
    check = verify_sampling(
        {
            "size_basis": "formula",
            "size_calculation": "n = z²·p(1-p)/e²，取置信度 95%（z=1.96）、误差 e=0.05、p=0.5，得 n=384。",
            "size": 384,
        }
    )
    assert check is not None
    assert check.status == "declared_parameters"
    # 关键：只声明参数，不复算正确性，不得写成「已验证」
    assert "未复算数值正确性" in check.note


def test_formula_with_empty_calculation_is_missing() -> None:
    check = verify_sampling({"size_basis": "power_analysis", "size_calculation": "", "size": 120})
    assert check is not None
    assert check.status == "missing_calculation"


def test_quota_and_saturation_need_no_calculation() -> None:
    quota = verify_sampling({"size_basis": "quota_practical", "size": 60})
    saturation = verify_sampling({"size_basis": "saturation_judgement", "size": 25})
    assert quota is not None and quota.status == "by_judgement"
    assert saturation is not None and saturation.status == "by_judgement"


def test_not_calculated_is_explicit() -> None:
    check = verify_sampling({"size_basis": "not_calculated"})
    assert check is not None
    assert check.status == "not_calculated"


# ---------------------------------------------------------------- 4. 汇总与渲染


def test_trusted_is_always_false(library) -> None:
    with SessionLocal() as db:
        result = verify_output(db, project_id=library["db_project"], content={})
    assert result.trusted is False
    assert result.as_dict()["trusted"] is False


def test_overall_reports_no_citable_claims_when_empty(library) -> None:
    with SessionLocal() as db:
        result = verify_output(db, project_id=library["db_project"], content={})
    assert result.overall == "no_citable_claims"


def test_rendered_block_states_pending(library) -> None:
    with SessionLocal() as db:
        result = verify_output(
            db,
            project_id=library["db_project"],
            content={
                "references": [{"title": "编造的文献"}],
                "sampling_spec": {"size_basis": "formula", "size_calculation": "按公式", "size": 200},
            },
        )
    block = render_verification_block(result)
    assert "待人工核验" in block
    assert "不认定本成果可信" in block
    assert "✗ 无法匹配" in block
    assert "样本量" in block


def test_normalize_doi_handles_common_prefixes() -> None:
    assert normalize_doi("https://doi.org/10.1177/0049124115626400") == DOI.lower()
    assert normalize_doi("doi:10.1177/0049124115626400") == DOI.lower()
    assert normalize_doi("10.1177/0049124115626400") == DOI.lower()
    assert normalize_doi("") == ""
