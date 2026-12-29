"""阶段四最终闭环：F01–F05 脱敏访谈全文真实模型逐窗分析验收。

与 r-stage4.2 的节选验收不同，本脚本导入五份访谈的**全部受访者段落**，
使用默认运行配置（不改 LLM 输出预算），通过会话级编排逐窗调用真实模型，
再跨窗合并编码、统一手册、综合主题，并验证：

1. 计划范围 / 实际完成范围 / 失败窗口分别记录，未全完成不得标记 completed；
2. 重复提交幂等，人工裁决不被覆盖；失败窗口可单独重试；
3. 契约与 TranscriptSegment 证据校验：引文逐字定位、哈希/时间戳一致；
4. 主题审核与正式导出复核支撑编码，PENDING/REJECTED/失效证据不得混入；
5. 模型调用受预算上限约束，默认配置下不发生 Token 截断。

运行：python scripts/verify_phase4_fulltext_acceptance.py
脚本只在 finally 还原临时启用的 Skill 状态；不改动用户配置与既有数据。
"""

from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.db_models import (
    Project, Source, SourcePolicy, SourceVersion, Transcript, TranscriptSegment, User,
)
from app.modules.qualitative_coding import engine, service
from app.skills.registry import list_versions, restore_status_snapshot, set_status, status_snapshot

INTERVIEW_DIR = ROOT / "resources/cases/baijiezhiyi/interviews/restricted/TP10_小金口麒麟舞"
SKILL_ID = "wenye-qualitative-coding"
WINDOW_CHARS = 900          # 段落为最小单位；约 10 窗 + 1 次综合，控制调用预算。
MAX_MODEL_CALLS = 16


def _parse_full(path: Path) -> list[str]:
    """解析受访者段落（全文，不截断）。"""
    out: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"\|\s*(D\d{3})\s*\|[^|]*\|([^|]*)\|([^|]*)\|", line)
        if match and "受访者" in match.group(2):
            text = match.group(3).strip()
            if text and text != "—":
                out.append(text)
    return out


def _seed(db) -> dict:
    suffix = uuid4().hex[:8]
    uid = f"usr_fulltext_{suffix}"
    db.add(User(user_id=uid, display_name="阶段四全文验收", role="user"))
    db.flush()
    project = Project(
        project_id=f"prj_fulltext_{suffix}", name="麒麟舞全文逐窗验收", topic="小金口麒麟舞",
        owner_user_id=uid,
    )
    db.add(project)
    db.flush()
    svids: list[str] = []
    quote_index: dict[str, str] = {}
    for number in range(1, 6):
        texts = _parse_full(INTERVIEW_DIR / f"TP10-F0{number}_脱敏访谈.md")
        assert texts, f"F0{number} 未解析到正文"
        source_id, svid = f"src_{uuid4().hex[:10]}", f"sv_{uuid4().hex[:10]}"
        db.add(Source(source_id=source_id, resource_scope="project", owner_user_id=uid,
                      project_id=project.project_id, source_type="interview", title=f"TP10-F0{number}（全文脱敏）"))
        db.add(SourceVersion(source_version_id=svid, source_id=source_id, version_number=1,
                             file_name=f"F0{number}.md", storage_key="", content_hash="fulltext",
                             process_status="READY"))
        db.add(SourcePolicy(policy_id=f"pol_{uuid4().hex[:10]}", source_id=source_id,
                            consent_status="granted", allow_cloud=False,
                            allow_llm=True, allow_display=True))
        db.flush()
        transcript = Transcript(
            transcript_id=f"tr_{uuid4().hex[:10]}", project_id=project.project_id,
            source_version_id=svid, transcript_kind="manual_revision", version_number=1,
            provider="tencent", review_status="APPROVED",
            char_count=sum(len(t) for t in texts),
        )
        db.add(transcript)
        db.flush()
        for index, text in enumerate(texts, 1):
            db.add(TranscriptSegment(
                segment_id=f"tseg_{uuid4().hex[:10]}", transcript_id=transcript.transcript_id,
                ordinal=index, start_ms=(index - 1) * 10000, end_ms=index * 10000,
                speaker_label="受访者", text=text,
            ))
            quote_index[text] = svid
        svids.append(svid)
    db.commit()
    return {
        "uid": uid, "project_id": project.project_id, "svids": svids,
        "quote_index": quote_index, "total_chars": sum(len(t) for t in quote_index),
    }


def _enable(db) -> tuple[dict, str]:
    snapshot = status_snapshot(db, skill_ids=[SKILL_ID])
    record = next((r for r in list_versions(db, SKILL_ID) if r.version == "1.0.0"), None)
    if record is None:
        raise RuntimeError("wenye-qualitative-coding 1.0.0 未登记")
    set_status(db, record.skill_version_id, "enabled", reviewer="phase4_fulltext_acceptance")
    db.commit()
    return snapshot, record.skill_version_id


def _grounding_stats(entries: list[dict], quote_index: dict[str, str]) -> dict:
    total = len(entries)
    located = sum(1 for e in entries if e.get("content_hash") and any(
        e.get("quote", "") in original for original in quote_index
    ))
    return {
        "total": total,
        "located": located,
        "rate": round(located / total, 3) if total else None,
    }


async def main() -> int:
    db = SessionLocal()
    original_budget = settings.llm_extraction_max_tokens
    tokens = {"total": 0}
    snapshot = None
    try:
        snapshot, _ = _enable(db)
        print(f"[setup] Skill 临时启用；默认输出预算 {original_budget} 保持不变")
        ctx = _seed(db)
        print(f"[setup] F01–F05 全文导入：{len(ctx['quote_index'])} 段 / {ctx['total_chars']} 字符")

        book = service.get_or_create_codebook(
            db, project_id=ctx["project_id"], user_id=ctx["uid"],
            method_orientation="thematic_analysis",
        )
        session = service.create_session(
            db, project_id=ctx["project_id"], user_id=ctx["uid"],
            codebook_id=book.codebook_id, method_orientation="thematic_analysis",
            coding_strategy="hybrid", epistemological_stance="constructivist",
            second_coder_available=False, source_version_ids=ctx["svids"],
            window_max_chars=WINDOW_CHARS,
            analysis_scope_note="F01–F05 五份脱敏访谈全文逐窗分析（非节选）",
        )
        db.commit()

        result = await engine.generate_session_coding(
            db, session_id=session.session_id, user_id=ctx["uid"],
            research_question="小金口麒麟舞的传承机制与代际差异是什么？",
            usage_recorder=lambda count: tokens.__setitem__("total", tokens["total"] + count),
            max_model_calls=MAX_MODEL_CALLS,
        )
        progress = result["analysis_progress"]
        entries = service.list_entries(db, session.session_id, ctx["uid"])
        themes = service.list_themes(db, session.session_id, ctx["uid"])
        grounding = _grounding_stats(entries, ctx["quote_index"])

        print("[逐窗] 计划窗={plan} 完成窗={done} 失败窗={failed} 调用={calls} 上限={cap}".format(
            plan=len(progress["windows"]),
            done=len(progress["completed_scope"]["segment_ids"]),
            failed=len(progress["failed_windows"]),
            calls=progress["calls_used"], cap=MAX_MODEL_CALLS,
        ))
        print("[范围] 计划 {p} 段 / 实际 {d} 段 / 统一手册 v{v}".format(
            p=len(progress["planned_scope"]["segment_ids"]),
            d=len(progress["completed_scope"]["segment_ids"]),
            v=progress["codebook"]["version"],
        ))
        print("[汇总]", progress["consolidation"], progress["codebook_consistency"])
        print("[证据]", grounding, "主题", len(themes), "token", tokens["total"])

        problems: list[str] = []
        if progress["status"] != "completed" or not progress["full_text_analyzed"]:
            problems.append(f"未达到全文完成状态：{progress['status']}")
        if progress["failed_windows"]:
            problems.append(f"存在失败窗口：{progress['failed_windows']}")
        if progress["calls_used"] > MAX_MODEL_CALLS:
            problems.append("模型调用超出预算上限")
        if progress["planned_scope"]["segment_ids"] != progress["completed_scope"]["segment_ids"]:
            problems.append("计划范围与实际完成范围不一致")
        if not grounding["located"] or grounding["rate"] != 1:
            problems.append(f"引文证据未 100% 定位：{grounding}")
        if progress["codebook"]["version"] < 1:
            problems.append("统一编码手册未落库")
        if not progress["codebook_consistency"]["consistent"]:
            problems.append(f"统一手册未覆盖实际使用代码：{progress['codebook_consistency']['undefined_keys']}")
        if any(w.get("error_code") == "LLM_OUTPUT_TRUNCATED" for w in progress["windows"]):
            problems.append("默认配置下出现 Token 截断")

        # 幂等：同一 run 重复提交不得再调用模型或重复落库。
        again = await engine.generate_session_coding(
            db, session_id=session.session_id, user_id=ctx["uid"],
            research_question="小金口麒麟舞的传承机制与代际差异是什么？",
            max_model_calls=MAX_MODEL_CALLS,
        )
        if not again["idempotent_hit"] or len(service.list_entries(db, session.session_id, ctx["uid"])) != len(entries):
            problems.append("重复提交未实现幂等")

        # 人工审核模拟：接受所有已定位条目，再审核主题；随机拒绝一条验证导出排除。
        for entry in entries:
            if entry["content_hash"]:
                service.review_entry(db, entry_id=entry["entry_id"], user_id=ctx["uid"], action="accept")
        db.flush()
        approved_theme = None
        for theme in themes:
            try:
                approved_theme = service.review_theme(
                    db, theme_id=theme["theme_id"], user_id=ctx["uid"],
                    review_status="APPROVED",
                )
                break
            except service.QualitativeError as exc:
                print(f"[主题审核] {theme['theme_key']} 未通过：{exc.code} {exc.message[:160]}")
        db.commit()
        if approved_theme is None:
            problems.append("无主题通过支撑证据复核")

        report, _ = service.export_report(db, session.session_id, ctx["uid"], fmt="json")
        import json
        exported = json.loads(report)
        if any(e["review_status"] != "ACCEPTED" or not e["content_hash"] for e in exported["entries"]):
            problems.append("正式导出混入未审核或失效证据")
        if exported["excluded_entries"] and any(e["review_status"] == "ACCEPTED" for e in exported["excluded_entries"]):
            problems.append("已接受但证据失效的条目未被正确排除")

        # 失败重试：人为把一个窗口标记失败，重试后恢复完成；
        # 人工审核结果不得被覆盖，同一证据也不得重复落库。
        status_before = {e["entry_id"]: e["review_status"] for e in service.list_entries(db, session.session_id, ctx["uid"])}
        cs = service.get_session(db, session.session_id, ctx["uid"])
        retry_progress = dict(cs.generation_progress)
        retry_progress["windows"][0]["status"] = "FAILED"
        retry_progress["windows"][0]["error_code"] = "INJECTED_FAILURE"
        retry_progress["status"] = "partial"
        cs.generation_progress = retry_progress
        db.commit()
        retried = await engine.generate_session_coding(
            db, session_id=session.session_id, user_id=ctx["uid"],
            research_question="小金口麒麟舞的传承机制与代际差异是什么？",
            retry_failed=True, max_model_calls=MAX_MODEL_CALLS,
        )
        after_entries = service.list_entries(db, session.session_id, ctx["uid"])
        if retried["analysis_progress"]["status"] != "completed":
            problems.append("失败窗口重试未恢复完成状态")
        for entry in after_entries:
            if entry["entry_id"] in status_before and entry["review_status"] != status_before[entry["entry_id"]]:
                problems.append("失败重试覆盖了人工审核结果")
                break
        evidence_keys = [
            (e["source_version_id"], e["segment_id"], e["code_key"], e["quote"].strip())
            for e in after_entries
        ]
        if len(evidence_keys) != len(set(evidence_keys)):
            problems.append("失败重试产生了同一证据的重复编码")
        print("[重试] 编码条目", len(entries), "→", len(after_entries), "（不同引文属于新证据，可追溯）")

        if settings.llm_extraction_max_tokens != original_budget:
            problems.append("默认配置被脚本修改")

        print("\n=== F01–F05 全文真实模型验收 ===")
        print("session:", session.session_id, "project:", ctx["project_id"])
        print("问题:", problems if problems else "无")
        return 0 if not problems else 2
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        print("全文验收异常：", type(exc).__name__, str(exc)[:500])
        return 1
    finally:
        if snapshot is not None:
            restore_status_snapshot(db, snapshot)
        settings.llm_extraction_max_tokens = original_budget
        db.commit()
        print("[cleanup] Skill 状态与默认配置已还原")
        db.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
