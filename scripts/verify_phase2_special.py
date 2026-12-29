"""阶段二专项修复的端到端验证（不调用模型）。

三件事各验一遍：

1. **Word 表格**：真实问卷解析后 27 个量表题全部在，并能一路进入 Skill 输入；
2. **授权链路**：`requires_source_consent=false` 的 Skill，申报了未授权资料时
   `validate` 阶段就会被标记为「出域受阻」，而不是放进生成；
3. **核验标记**：编造引用被判 `unmatched`，成果永不标可信。

脚本结束会删掉自己建的项目、用户、资料与临时启用的 Skill 状态。

用法：
    python scripts/verify_phase2_special.py
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from uuid import uuid4

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from app.core.database import SessionLocal  # noqa: E402
from app.core.db_models import (  # noqa: E402
    LiteratureImportBatch,
    LiteratureRecord,
    Project,
    SkillRun,
    SkillVersion,
    Source,
    SourcePolicy,
    SourceVersion,
    User,
)
from app.modules.m1_research_design.verification import (  # noqa: E402
    render_verification_block,
    verify_output,
)
from app.skills.executor import run_skill  # noqa: E402
from app.skills.registry import (  # noqa: E402
    enabled_version,
    restore_status_snapshot,
    set_status,
    status_snapshot,
)
from app.tools.parsers import parse_document  # noqa: E402

REAL_DIR = PROJECT_ROOT.parent / "第二阶段人工准备资料清单"
SURVEY = REAL_DIR / "百街知遗_调查问卷.docx"
EXPECTED = (
    [f"A{i}" for i in range(1, 5)]
    + [f"B{i}" for i in range(1, 5)]
    + [f"C{i}" for i in range(1, 4)]
    + [f"D{i}" for i in range(1, 17)]
)
CODE_RE = re.compile(r"^([ABCD])(\d{1,2})\s*(.+)$")

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    mark = "PASS" if ok else "FAIL"
    print(f"  [{mark}] {name}" + (f" — {detail}" if detail else ""))


def main() -> int:
    if not SURVEY.exists():
        print(f"找不到真实问卷：{SURVEY}")
        print("按约定，不得以此宣称真实资料验收通过。")
        return 2

    print("=" * 68)
    print("① Word 表格解析")
    print("=" * 68)

    parsed = parse_document(SURVEY.name, SURVEY.read_bytes())
    found: dict[str, dict] = {}
    for segment in parsed.segments:
        match = CODE_RE.match(segment.text.strip())
        if match:
            found.setdefault(f"{match.group(1)}{match.group(2)}", {"text": segment.text, "loc": segment.locator})

    missing = [code for code in EXPECTED if code not in found]
    check("27 个量表题项全部提取", not missing, f"缺失 {missing}" if missing else "A1–A4 / B1–B4 / C1–C3 / D1–D16")
    check("题项定位到表格", all("table" in found[c]["loc"] for c in EXPECTED if c in found), "locator.table")
    check("表格数量识别", parsed.metadata.get("table_count") == "9", f"table_count={parsed.metadata.get('table_count')}")

    survey_text = "\n".join(segment.text for segment in parsed.segments)
    check("正文选择题未丢", all(k in survey_text for k in ("您的性别", "受教育程度", "数字化手段")))
    check("字符量与旧实现有差异", len(survey_text) > 2400, f"{len(survey_text)} 字符（旧实现 45 段约 2080）")

    print()
    print("=" * 68)
    print("② 授权链路（requires_source_consent=false 不再跳过校验）")
    print("=" * 68)

    suffix = uuid4().hex[:8]
    user_id = f"u_special_{suffix}"
    project_id = f"prj_special_{suffix}"
    source_id = f"src_special_{suffix}"
    version_id = f"sv_special_{suffix}"
    batch_id = f"litb_special_{suffix}"
    skill_id = "wenye-survey-design"

    status_snapshot_before: dict[str, str] = {}
    with SessionLocal() as db:
        from sqlalchemy import select

        target = db.execute(
            select(SkillVersion)
            .where(SkillVersion.skill_id == skill_id)
            .order_by(SkillVersion.created_at.desc())
        ).scalars().first()
        if target is None:
            print(f"Skill {skill_id} 未登记，无法验证。")
            return 2

        # 快照必须在启用之前、且覆盖全部版本：set_status(..., "enabled") 会连带把
        # 同门类其他版本置为 disabled，只记一条状态是还原不回来的。
        status_snapshot_before = status_snapshot(db)
        if target.status != "enabled":
            set_status(db, target.skill_version_id, "enabled", reviewer=user_id, note="专项验证临时启用")
            db.commit()
        record = enabled_version(db, skill_id)

        db.add(User(user_id=user_id, email=f"{user_id}@example.com"))
        db.flush()
        db.add(Project(project_id=project_id, name="专项验证项目", owner_user_id=user_id))
        db.flush()
        db.add(
            Source(
                source_id=source_id,
                resource_scope="project",
                owner_user_id=user_id,
                project_id=project_id,
                source_type="survey_instrument",
                title="百街知遗调查问卷",
            )
        )
        db.flush()
        db.add(
            SourceVersion(
                source_version_id=version_id,
                source_id=source_id,
                file_name=SURVEY.name,
                storage_key=f"projects/{project_id}/{SURVEY.name}",
                content_hash=f"hash-{suffix}",
            )
        )
        # 刻意不给这资料开 allow_llm —— 默认拒绝。
        db.add(
            SourcePolicy(
                policy_id=f"pol_{suffix}",
                source_id=source_id,
                consent_status="unknown",
                allow_cloud=False,
                allow_llm=False,
            )
        )
        db.add(
            LiteratureImportBatch(
                batch_id=batch_id,
                project_id=project_id,
                owner_user_id=user_id,
                file_name="refs.ris",
                detected_format="ris",
                total_records=1,
                imported_count=1,
                status="CONFIRMED",
            )
        )
        db.flush()
        db.add(
            LiteratureRecord(
                record_id=f"lit_{suffix}",
                project_id=project_id,
                owner_user_id=user_id,
                batch_id=batch_id,
                title="非遗传承人身份认同与代际传承意愿研究",
                authors_json=["张某"],
                year=2019,
                doi="10.1177/0049124115626400",
                verification_level="metadata_only",
            )
        )
        db.commit()

        # 真实问卷不再以自由文本进契约：登记为项目资料 + 授权后再申报。
        # 这里刻意仍不给该资料 allow_llm，用来验证「登记了也要过策略闸门」。
        from app.modules.s0_shared.materials import register_text_material

        pasted = register_text_material(
            db,
            project_id=project_id,
            user_id=user_id,
            title="百街知遗调查问卷（粘贴登记）",
            text=survey_text,
            allow_llm=False,
            note="专项验证：登记但未授权",
        )
        check("粘贴文本登记为项目资料", bool(pasted.get("source_id")), pasted.get("source_id", ""))
        check("登记未授权时 allow_llm 为假", pasted.get("allow_llm") is False, str(pasted.get("allow_llm")))

        payload = {
            "project_id": project_id,
            "research_question": "百街知遗项目中非遗传承人的传承意愿影响因素",
            "target_population": "非遗代表性传承人",
        }
        declared_payload = {**payload, "authorized_source_ids": [pasted["source_id"]]}

        # 未申报资料：validate 应通过（开关 false 豁免的是「必须申报」，不是「必须校验」）
        plain = run_skill(
            db,
            skill_id=skill_id,
            user_id=user_id,
            payload=payload,
            project_id=project_id,
            mode="validate",
            raise_on_error=False,
        )
        check("未申报资料时 validate 通过", plain.status == "VALIDATED", plain.error_message or "")

        # 申报未授权资料：validate 必须报「出域受阻」
        declared = run_skill(
            db,
            skill_id=skill_id,
            user_id=user_id,
            payload=declared_payload,
            project_id=project_id,
            mode="validate",
            raise_on_error=False,
        )
        blocked = (declared.validation_json or {}).get("blocked_egress_tools") or []
        check(
            "申报未授权资料时被拦下",
            declared.status == "VALIDATED" and bool(blocked),
            blocked[0]["message"] if blocked else "未被拦下（缺陷）",
        )

        # 申报别的项目的资料：必须直接拒绝归属
        declared_missing = run_skill(
            db,
            skill_id=skill_id,
            user_id=user_id,
            payload={**payload, "authorized_source_ids": ["src_not_exist_xyz"]},
            project_id=project_id,
            mode="validate",
            raise_on_error=False,
        )
        check(
            "申报不存在的资料被拒",
            declared_missing.status == "FAILED" and "不存在" in (declared_missing.error_message or ""),
            declared_missing.error_message or "",
        )

        # 用户把版本 id（sv_）填进了 authorized_source_ids：仍要落到正确的策略上
        by_version = run_skill(
            db,
            skill_id=skill_id,
            user_id=user_id,
            payload={**payload, "authorized_source_ids": [version_id]},
            project_id=project_id,
            mode="validate",
            raise_on_error=False,
        )
        policies = (by_version.validation_json or {}).get("source_policies") or []
        check(
            "sv_ 申报解析到 src_ 策略",
            by_version.status == "VALIDATED" and bool(policies) and policies[0]["source_id"] == source_id,
            json.dumps(policies[:1], ensure_ascii=False) if policies else (by_version.error_message or "无策略"),
        )
        blocked_by_version = (by_version.validation_json or {}).get("blocked_egress_tools") or []
        check(
            "sv_ 申报同样触发授权校验",
            bool(blocked_by_version),
            blocked_by_version[0]["message"] if blocked_by_version else "未触发（缺陷）",
        )

    print()
    print("=" * 68)
    print("③ 核验标记（编造引用不得被当作可信成果）")
    print("=" * 68)

    with SessionLocal() as db:
        verification = verify_output(
            db,
            project_id=project_id,
            content={
                "references": [
                    {"title": "非遗传承人身份认同与代际传承意愿研究", "doi": "10.1177/0049124115626400", "verification_level": "metadata_only"},
                    {"title": "一篇完全不存在的论文", "verification_level": "manually_verified"},
                ],
                "scales": [
                    {"scale_id": "S1", "name": "传承意愿量表", "source_type": "published_validated", "citation": "查不到的量表出处"}
                ],
                "sampling_spec": {"size_basis": "formula", "size_calculation": "按公式计算", "size": 200},
            },
        )
        data = verification.as_dict()
        check("真实引用匹配到题录", data["references"][0]["status"] == "matched_metadata", data["references"][0]["status"])
        check("编造引用判 unmatched", data["references"][1]["status"] == "unmatched", data["references"][1]["status"])
        check("无量表来源判 citation_unmatched", data["scales"][0]["status"] == "citation_unmatched")
        check("无参数样本量判 declared_without_parameters", data["sampling"]["status"] == "declared_without_parameters")
        check("trusted 恒为 False", data["trusted"] is False)
        check("overall 为 needs_verification", data["overall"] == "needs_verification")
        block = render_verification_block(verification)
        check("渲染块含待核验提示", "待人工核验" in block and "✗ 无法匹配" in block)

        # 清理：先删本例数据，再把 Skill 状态还原
        db.query(LiteratureRecord).filter(LiteratureRecord.project_id == project_id).delete()
        db.query(LiteratureImportBatch).filter(LiteratureImportBatch.batch_id == batch_id).delete()
        extra_ids = [pasted["source_id"]] if pasted.get("source_id") else []
        for target_source_id in [source_id, *extra_ids]:
            db.query(SourcePolicy).filter(SourcePolicy.source_id == target_source_id).delete()
            db.query(SourceVersion).filter(SourceVersion.source_id == target_source_id).delete()
            db.query(Source).filter(Source.source_id == target_source_id).delete()
        db.query(SkillRun).filter(SkillRun.created_by == user_id).delete()
        db.query(Project).filter(Project.project_id == project_id).delete()
        db.query(User).filter(User.user_id == user_id).delete()
        db.commit()

        restored = restore_status_snapshot(db, status_snapshot_before)
        if restored:
            print(f"  [INFO] 已按快照还原 {len(restored)} 条 Skill 版本状态（不覆盖管理员设置）")

    print()
    failed = [name for name, ok, _ in results if not ok]
    print("=" * 68)
    print(f"合计 {len(results)} 项，通过 {len(results) - len(failed)}，失败 {len(failed)}")
    if failed:
        for name in failed:
            print(f"  - 未通过：{name}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
