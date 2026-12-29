"""阶段二真实资料验证脚本。

默认只做**不产生外部调用**的验证：
  1. 解析用户提供的真实 CNKI 题录导出文件；
  2. 经 API 完成「预览 → 确认入库」；
  3. 把同目录下的真实论文 PDF 注册为项目资料，做全文配对；
  4. 用真实访谈提纲/问卷文本构造输入，验证契约与 Markdown 渲染。

加 ``--with-llm`` 才会真实调用已配置的模型（会消耗少量额度），
并把生成结果渲染出来供人工检查。

用法：
    python scripts/verify_phase2_realdata.py
    python scripts/verify_phase2_realdata.py --with-llm
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from uuid import uuid4

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.core.database import SessionLocal  # noqa: E402
from app.core.db_models import (  # noqa: E402
    DesignDocument,
    DesignDocumentVersion,
    LiteratureImportBatch,
    LiteratureRecord,
    Project,
    SkillRun,
    Source,
    SourceVersion,
    User,
)
from app.main import app  # noqa: E402
from app.modules.m1_research_design import studio  # noqa: E402

DATA_DIR = PROJECT_ROOT.parent / "第二阶段人工准备资料清单"
PDF_DIR = DATA_DIR / "题录对应论文PDF"
CNKI_FILE = PDF_DIR / "CNKI-20261212195355895.txt"
INTERVIEW_DOCX = DATA_DIR / "百街知遗_访谈提纲.docx"
SURVEY_DOCX = DATA_DIR / "百街知遗_调查问卷.docx"

client = TestClient(app)


def read_docx_text(path: Path, limit: int = 4000) -> str:
    if not path.is_file():
        return ""
    try:
        from docx import Document

        document = Document(str(path))
        lines = [item.text.strip() for item in document.paragraphs if item.text.strip()]
        for table in document.tables[:2]:
            for row in table.rows[:6]:
                lines.append(" | ".join(cell.text.strip() for cell in row.cells if cell.text.strip()))
        return "\n".join(lines)[:limit]
    except Exception as exc:  # noqa: BLE001 - 验证脚本只报告问题
        return f"（读取失败：{exc}）"


def section(title: str) -> None:
    print("\n" + "=" * 72)
    print(title)
    print("=" * 72)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--with-llm", action="store_true", help="真实调用已配置的模型（消耗额度）")
    args = parser.parse_args()

    suffix = uuid4().hex[:8]
    user_id = f"u_verify_{suffix}"
    project_id = f"prj_verify_{suffix}"
    headers = {"X-User-Id": user_id}
    findings: list[str] = []
    blocked = False

    with SessionLocal() as db:
        db.add(User(user_id=user_id, email=f"{user_id}@example.com"))
        db.flush()
        db.add(
            Project(
                project_id=project_id,
                name="百街知遗（真实验证）",
                owner_user_id=user_id,
                topic="非遗传承人传承意愿与社区参与",
            )
        )
        db.commit()

    try:
        section("1. 真实题录解析")
        if not CNKI_FILE.is_file():
            print(f"[跳过] 未找到真实题录文件：{CNKI_FILE}")
            findings.append("真实题录文件缺失，文献导入未做真实验证")
        else:
            response = client.post(
                f"/api/v1/projects/{project_id}/literature/imports",
                files={"file": (CNKI_FILE.name, CNKI_FILE.read_bytes(), "text/plain")},
                headers=headers,
            )
            print("HTTP", response.status_code)
            if response.status_code != 200:
                print(response.text[:400])
                findings.append("真实题录导入失败")
                blocked = True
            else:
                body = response.json()
                print("检测格式:", body["batch"]["detected_format"])
                print("解析条数:", len(body["items"]))
                print("疑似重复:", body["duplicate_count"], "| 缺字段:", body["rejected_count"])
                for item in body["items"]:
                    print(f"  · {item['title'][:28]:<30} {item['year']} {item['source_title'][:14]}")
                findings.append(f"真实题录解析 {len(body['items'])} 条，格式识别为 {body['batch']['detected_format']}")

                confirm = client.post(
                    f"/api/v1/projects/{project_id}/literature/imports/{body['batch']['batch_id']}/confirm",
                    json={},
                    headers=headers,
                )
                print("确认入库:", confirm.status_code, confirm.json())

                section("2. 真实 PDF 全文配对")
                pdf_files = sorted(PDF_DIR.glob("*.pdf"))
                print("PDF 文件数:", len(pdf_files))
                with SessionLocal() as db:
                    for index, pdf in enumerate(pdf_files, start=1):
                        source_id = f"srcver_{suffix}_{index}"
                        db.add(
                            Source(
                                source_id=source_id,
                                resource_scope="project",
                                owner_user_id=user_id,
                                project_id=project_id,
                                source_type="literature",
                                title=pdf.name,
                            )
                        )
                        db.flush()
                        db.add(
                            SourceVersion(
                                source_version_id=f"svver_{suffix}_{index}",
                                source_id=source_id,
                                file_name=pdf.name,
                                storage_key=f"verify/{pdf.name}",
                                content_hash=f"hash_{suffix}_{index}",
                            )
                        )
                    db.commit()

                match = client.post(
                    f"/api/v1/projects/{project_id}/literature/match-fulltext?apply_auto=true",
                    headers=headers,
                )
                print("HTTP", match.status_code)
                payload = match.json()
                print("自动配对:", payload.get("matched"), "| 候选:", payload.get("candidate_count"))
                for candidate in payload.get("candidates", []):
                    flag = "自动" if candidate["auto_matched"] else "待确认"
                    print(f"  · {candidate['score']:>3} 分 [{flag}] {candidate['title'][:22]} <- {candidate['file_name'][:34]}")
                findings.append(
                    f"真实 PDF 与题录配对：自动匹配 {payload.get('matched')} 条，共 {payload.get('candidate_count')} 条候选"
                )

        section("3. 真实提纲/问卷文本与契约")
        interview_text = read_docx_text(INTERVIEW_DOCX)
        survey_text = read_docx_text(SURVEY_DOCX)
        print("访谈提纲字符数:", len(interview_text))
        print("调查问卷字符数:", len(survey_text))
        print("提纲首行:", interview_text.splitlines()[0] if interview_text else "（空）")
        print("问卷首行:", survey_text.splitlines()[0] if survey_text else "（空）")
        findings.append(
            f"已读取真实访谈提纲 {len(interview_text)} 字符、调查问卷 {len(survey_text)} 字符，可作为设计输入"
        )

        # 真实提纲不再以自由文本进契约：先登记为项目资料并确认模型处理授权，
        # 再由 authorized_source_ids 申报（本轮收尾后的唯一路径）。
        from app.modules.s0_shared.materials import register_text_material

        with SessionLocal() as db:
            material = register_text_material(
                db,
                project_id=project_id,
                user_id=user_id,
                title="真实访谈提纲（百街知遗）",
                text=interview_text,
                allow_llm=True,
                note="真实资料验证：用户确认可用于模型处理",
            )
        print("真实提纲已登记为项目资料:", material["source_id"], "|", material["chars"], "字")

        input_payload = {
            "fieldwork_context": "百街知遗：非遗传承人传承意愿调查",
            "target_participants": ["代表性传承人", "潜在传承人"],
            "duration_minutes": 75,
            "sensitive_topics": ["收入与补贴"],
            "authorized_source_ids": [material["source_id"]],
        }
        from app.skills.schemas.design_studio import InterviewDesignInput

        validated = InterviewDesignInput.model_validate(
            {"project_id": project_id, "research_question": "非遗传承人的传承意愿受哪些因素影响？", **input_payload}
        )
        print("输入契约校验通过，字段:", list(validated.model_dump().keys()))
        findings.append("真实提纲登记为项目资料后可作为 interview_design_input 的授权资料通过校验")

        section("4. 生成链路")
        with SessionLocal() as db:
            from sqlalchemy import select

            from app.skills.registry import enabled_version

            try:
                record = enabled_version(db, "wenye-interview-design")
                print("已启用版本:", record.skill_id, record.version)
            except Exception as exc:  # noqa: BLE001
                record = None
                print("[未启用]", exc)

        if not args.with_llm:
            print("[跳过] 未加 --with-llm，不做真实模型调用。")
            print("       生成链路已在 tests/test_design_studio.py 用固定 JSON 验证（契约、SkillRun、版本、审核）。")
        elif record is None:
            print("[跳过] Skill 未启用，无法生成。请由管理员在后台启用。")
            findings.append("设计 Skill 尚未启用，真实生成未验证")
        else:
            previous = settings.external_calls_enabled
            settings.external_calls_enabled = True
            try:
                with SessionLocal() as db:
                    result = asyncio.run(
                        studio.generate_design(
                            db,
                            project_id=project_id,
                            user_id=user_id,
                            design_type="interview",
                            payload={
                                "fieldwork_context": "百街知遗：非遗传承人传承意愿调查",
                                "target_participants": ["代表性传承人", "潜在传承人"],
                                "interview_mode": "semi_structured",
                                "duration_minutes": 75,
                                "sensitive_topics": ["收入与补贴"],
                                "authorized_source_ids": [material["source_id"]],
                            },
                        )
                    )
                print("生成成功，版本:", result["current_version"], "| SkillRun:", result["skill_run_id"])
                print("审核状态:", result["review_status"])
                print("正文前 900 字：")
                print(result["markdown"][:900])
                findings.append(
                    f"真实模型生成访谈设计成功（SkillRun {result['skill_run_id']}，待人工审核）"
                )
            except Exception as exc:  # noqa: BLE001
                print("[失败]", type(exc).__name__, exc)
                findings.append(f"真实生成失败：{exc}")
            finally:
                settings.external_calls_enabled = previous

        section("5. 汇总")
        for item in findings:
            print("·", item)
        return 0 if not blocked else 1

    finally:
        with SessionLocal() as db:
            batches = [
                item.batch_id
                for item in db.query(LiteratureImportBatch).filter(LiteratureImportBatch.project_id == project_id).all()
            ]
            if batches:
                db.query(LiteratureRecord).filter(LiteratureRecord.batch_id.in_(batches)).delete(synchronize_session=False)
                db.query(LiteratureImportBatch).filter(LiteratureImportBatch.batch_id.in_(batches)).delete(synchronize_session=False)
            docs = [
                item.document_id
                for item in db.query(DesignDocument).filter(DesignDocument.project_id == project_id).all()
            ]
            if docs:
                db.query(DesignDocumentVersion).filter(DesignDocumentVersion.document_id.in_(docs)).delete(synchronize_session=False)
                db.query(DesignDocument).filter(DesignDocument.document_id.in_(docs)).delete(synchronize_session=False)
            run_ids = [item.skill_run_id for item in db.query(SkillRun).filter(SkillRun.created_by == user_id).all()]
            if run_ids:
                db.query(SkillRun).filter(SkillRun.skill_run_id.in_(run_ids)).delete(synchronize_session=False)
            source_ids = [item.source_id for item in db.query(Source).filter(Source.project_id == project_id).all()]
            if source_ids:
                db.query(SourceVersion).filter(SourceVersion.source_id.in_(source_ids)).delete(synchronize_session=False)
                db.query(Source).filter(Source.source_id.in_(source_ids)).delete(synchronize_session=False)
            db.query(Project).filter(Project.project_id == project_id).delete()
            db.query(User).filter(User.user_id == user_id).delete()
            db.commit()


if __name__ == "__main__":
    raise SystemExit(main())
