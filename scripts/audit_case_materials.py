"""生成非遗案例库逐案例资料盘点报告。

统计口径：
* 登记表 = 知识库中的 case_material_registry 条目（项目原始资料登记）。
* 整理文档 = manifest 中该案例的资源条目，对应 resources/cases/ 下的实际 Markdown。
* 公开资料 = public_materials_summary() 的结果，即前端案例页真正显示的资料。
  该函数只统计 enabled=True 且权限/核验达标的条目，并按 resource_id 合并去重。

用法（项目根目录）：
    python scripts/audit_case_materials.py
    python scripts/audit_case_materials.py --output docs/盘点.md
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

from app.core.database import SessionLocal  # noqa: E402
from app.core.db_models import KnowledgeEntry  # noqa: E402
from app.modules.m4_case_library.public_materials import public_materials_summary  # noqa: E402

MATERIAL_TYPES = {"case_literature_document", "case_interview_document", "case_attachment"}


def main() -> None:
    parser = argparse.ArgumentParser(description="盘点 12 个非遗案例的资料")
    parser.add_argument("--output", default=str(ROOT / "docs" / "非遗案例库资料盘点.md"))
    args = parser.parse_args()

    catalog = json.loads((ROOT / "resources" / "cases" / "baijiezhiyi" / "project_profiles" / "case_catalog.json").read_text(encoding="utf-8"))
    manifest = json.loads((ROOT / "resources" / "manifest.json").read_text(encoding="utf-8"))["resources"]
    db = SessionLocal()
    try:
        registry_rows = db.query(KnowledgeEntry).filter(KnowledgeEntry.entry_type == "case_material_registry").all()
        lines: list[str] = [
            "# 非遗案例库资料盘点",
            "",
            "口径：登记表=项目原始登记；整理文档=已进入 resources 的实际文件；公开资料=案例页当前可见（仅统计已启用条目，同一文件合并为一份）。",
            "",
            "| 案例 | 名称 | 登记表资料 | 整理文档 | 清单启用 | 公开可见 | 判定 |",
            "|---|---|---:|---:|---:|---:|---|",
        ]
        detail: list[str] = ["", "## 逐案例明细", ""]
        summary: dict[str, list[str]] = {}

        for item in catalog:
            case_id = item["case_id"]
            title = item["title"]
            reg = [r for r in registry_rows if r.case_id == case_id]
            docs = [x for x in manifest if x.get("case_id") == case_id and x.get("resource_type") in MATERIAL_TYPES]
            enabled = [x for x in docs if x.get("enabled")]
            summary_result = public_materials_summary(db, case_id)
            public = summary_result["materials"]
            # 文档元数据里常写短形式 WX-001，登记表写全形式 TP01-WX-001，
            # 两种都登记，避免把已显示的资料误判为未显示。
            public_sources: set[str] = set()
            for material in public:
                sid = material["source_id"]
                if not sid:
                    continue
                public_sources.add(sid)
                public_sources.add(f"{case_id}/{sid}")
                if sid.startswith("TP") and "-" in sid:
                    public_sources.add(sid.split("-", 1)[1])

            if not docs:
                verdict = "无资料文件（仅案例档案）"
            elif len(public) == len(docs):
                verdict = "正常"
            elif not public:
                verdict = "0 资料：文档已入库但未启用"
            else:
                verdict = f"部分可见：{len(docs) - len(public)} 份受限/无授权保持锁定"

            source_short: dict[str, dict] = {}
            for doc in docs:
                sid = str(doc.get("source_id") or "").split("/")[-1]
                if not sid:
                    continue
                source_short[sid] = doc
                if sid.startswith("TP") and "-" in sid:
                    source_short[sid.split("-", 1)[1]] = doc
            registry_notes: list[str] = []
            for row in sorted(reg, key=lambda r: r.original_id or ""):
                structured = row.structured_json or {}
                source_id = str(structured.get("来源ID") or row.original_id or "")
                short = source_id.split("/")[-1]
                if short.startswith("TP") and "-" in short:
                    short = short.split("-", 1)[1]
                manifest_row = source_short.get(short) or source_short.get(source_id)
                if source_id in public_sources or short in public_sources:
                    state = "公开可见"
                elif manifest_row and manifest_row.get("enabled"):
                    state = "已启用但未显示"
                elif manifest_row:
                    meta = manifest_row.get("ingest_metadata") or {}
                    flag = "需授权" if manifest_row.get("authorization_required") else "其他"
                    state = f"已入库·未启用（{flag}／{meta.get('ingest_status', '未注明')}）"
                else:
                    state = "无整理文档（登记表中待整理）"
                name = structured.get("资料名称") or row.title or row.original_id
                file_state = structured.get("文件状态", "")
                registry_notes.append(
                    f"| {row.original_id} | {name} | {structured.get('资料类型', '')} | {file_state} | {state} |"
                )

            lines.append(
                f"| {case_id} | {title} | {len(reg)} | {len(docs)} | {len(enabled)} | {len(public)} | {verdict} |"
            )
            detail.extend(
                [
                    f"### {case_id} {title}",
                    "",
                    f"- 登记表资料 {len(reg)} 条；整理文档 {len(docs)} 份；启用 {len(enabled)} 份；案例页可见 {len(public)} 份。",
                    f"- 清单禁用 {len(docs) - len(enabled)} 份，其中 "
                    f"{sum(1 for x in docs if not x.get('enabled') and x.get('authorization_required'))} 份标记 "
                    f"`authorization_required=true`；来源索引授权见下方资料明细。",
                    "",
                ]
            )
            if registry_notes:
                detail.extend(
                    [
                        "| 资料ID | 资料名称 | 类型 | 文件状态 | 当前状态 |",
                        "|---|---|---|---|---|",
                        *registry_notes,
                        "",
                    ]
                )
            else:
                detail.extend(["- 资料登记表无条目；`literature/TP03_海阳大秧歌/` 仅有 `.gitkeep`。", ""])
            if docs:
                detail.extend(["整理文档（manifest）:", ""])
                for doc in docs:
                    meta = doc.get("ingest_metadata") or {}
                    detail.append(
                        f"- `{doc['relative_path']}` — 启用={doc.get('enabled')}，"
                        f"authorization_required={doc.get('authorization_required')}，"
                        f"ingest_status={meta.get('ingest_status', '未注明')}"
                    )
                detail.append("")

        lines.extend(detail)
        target = Path(args.output)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"报告已写入 {target}")
        print("\n".join(lines[:20]))
    finally:
        db.close()


if __name__ == "__main__":
    main()
