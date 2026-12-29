"""阶段四真实 DeepSeek 模型验收（F01–F05 脱敏访谈）。

验证：初始编码 / 编码手册 / 主题建构 / 跨访谈比较 / 反例识别 / 原文证据定位，
全部走真实 DeepSeek（非 mock），每条模型引文做 grounding 校验。

- 脚本内临时把 wenye-qualitative-coding 置为 enabled（否则 engine 拒绝），
  finally 用 status_snapshot/restore_status_snapshot 精确还原，保留原启用状态。
- 五份访谈分两轮调用：轮1=F01（初始编码+手册+主题+反例+定位），轮2=F02–F05
  （跨访谈比较+主题归纳+证据定位）。控制 token，避免截断。

运行：python scripts/verify_phase4_deepseek.py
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
from app.modules.qualitative_coding import service, engine
from app.skills.registry import set_status, status_snapshot, restore_status_snapshot
from app.skills.registry import list_versions

INTERVIEW_DIR = ROOT / "resources/cases/baijiezhiyi/interviews/restricted/TP10_小金口麒麟舞"
SKILL_ID = "wenye-qualitative-coding"


def _parse(path: Path, limit: int | None = None) -> list[str]:
    """解析受访者段落。limit 用于限制单轮输入规模（节选须在 scope 中明示）。"""
    out: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"\|\s*(D\d{3})\s*\|[^|]*\|([^|]*)\|([^|]*)\|", line)
        if m and "受访者" in m.group(2) and m.group(3).strip() and m.group(3).strip() != "—":
            out.append(m.group(3).strip())
    return out[:limit] if limit else out


def _seed(db, interview_nums: list[int]) -> dict:
    suffix = uuid4().hex[:8]
    uid = f"usr_ds_{suffix}"
    db.add(User(user_id=uid, display_name="真实模型验收", role="user"))
    db.flush()
    proj = Project(project_id=f"prj_ds_{suffix}", name="DeepSeek真实验收", topic="麒麟舞", owner_user_id=uid)
    db.add(proj)
    db.flush()
    svids: list[str] = []
    quote_index: dict[str, str] = {}  # quote -> source_version_id
    for n in interview_nums:
        # 每份取前 6 段：控制单轮输入规模，降低推理模型 token 压力；
        # scope 中明确标注"节选"，不宣称完成全文分析。
        texts = _parse(INTERVIEW_DIR / f"TP10-F0{n}_脱敏访谈.md", limit=6)
        sid, svid = f"src_{uuid4().hex[:10]}", f"sv_{uuid4().hex[:10]}"
        db.add(Source(source_id=sid, resource_scope="project", owner_user_id=uid,
                      project_id=proj.project_id, source_type="interview", title=f"TP10-F0{n}"))
        db.add(SourceVersion(source_version_id=svid, source_id=sid, version_number=1,
                             file_name=f"F0{n}.md", storage_key="", content_hash="v", process_status="READY"))
        # 模型处理授权：已获准（见脱敏访谈授权声明）
        db.add(SourcePolicy(policy_id=f"pol_{uuid4().hex[:10]}", source_id=sid,
                            consent_status="granted", allow_cloud=False, allow_llm=True, allow_display=True))
        db.flush()
        tr = Transcript(transcript_id=f"tr_{uuid4().hex[:10]}", project_id=proj.project_id,
                        source_version_id=svid, transcript_kind="manual_revision", version_number=1,
                        provider="tencent", review_status="APPROVED", char_count=sum(len(t) for t in texts))
        db.add(tr)
        db.flush()
        for i, text in enumerate(texts, 1):
            seg = TranscriptSegment(segment_id=f"tseg_{uuid4().hex[:10]}", transcript_id=tr.transcript_id,
                                    ordinal=i, start_ms=(i-1)*10000, end_ms=i*10000,
                                    speaker_label="受访者", text=text)
            db.add(seg)
            quote_index[text] = svid
        svids.append(svid)
    db.commit()
    return {"uid": uid, "project_id": proj.project_id, "svids": svids, "quote_index": quote_index}


def _enable_skill(db) -> tuple[dict, str]:
    snap = status_snapshot(db, skill_ids=[SKILL_ID])
    rec = next((r for r in list_versions(db, SKILL_ID) if r.version == "1.0.0"), None)
    if rec is None:
        raise RuntimeError("wenye-qualitative-coding 1.0.0 未登记")
    set_status(db, rec.skill_version_id, "enabled", reviewer="phase4_real_acceptance")
    db.commit()
    return snap, rec.skill_version_id


def _grounding_stats(out: dict, quote_index: dict[str, str]) -> dict:
    """统计模型输出引文的可定位率（引文须逐字出现在授权原文）。"""
    assignments = out.get("assignments") or []
    themes = out.get("themes") or []
    total = 0
    located = 0
    for a in assignments:
        q = (a.get("quote") or "").strip()
        if not q:
            continue
        total += 1
        if any(q in original for original in quote_index):
            located += 1
    for t in themes:
        for ce in t.get("counter_examples") or []:
            q = (ce.get("quote") or "").strip() if isinstance(ce, dict) else str(ce).strip()
            if q:
                total += 1
                if any(q in original for original in quote_index):
                    located += 1
    return {"total_quotes": total, "located_quotes": located,
            "rate": round(located / total, 3) if total else None}


async def _run_round(db, ctx: dict, nums: list[int], label: str, method: str, rq: str) -> dict:
    svids = ctx["svids"][:len(nums)] if label == "round1" else ctx["svids"][-len(nums):]
    payload = {
        "project_id": ctx["project_id"],
        "research_question": rq,
        "method_orientation": method,
        "source_version_ids": svids,
        "coding_strategy": "hybrid",
        "epistemological_stance": "constructivist",
        "second_coder_available": False,
        "window_max_chars": 0,
        "analysis_scope_note": f"{label}: F{nums} 每份前6段（节选，非全文；全文分析范围为阶段四分窗逻辑另行验收）",
    }
    result = await engine.generate_coding(db, project_id=ctx["project_id"], user_id=ctx["uid"], payload=payload)
    out = result["output"]
    grounding = _grounding_stats(out, ctx["quote_index"])
    return {
        "label": label,
        "method": out.get("method_orientation"),
        "code_definitions": len(out.get("code_definitions") or []),
        "assignments": len(out.get("assignments") or []),
        "themes": len(out.get("themes") or []),
        "with_counter_examples": sum(1 for t in (out.get("themes") or []) if t.get("counter_examples")),
        "memos": len(out.get("memos") or []),
        "saturation_status": out.get("saturation_status"),
        "agreement_status": out.get("agreement_status"),
        "grounding": grounding,
        "skill_run_id": result["skill_run_id"],
    }


async def main() -> int:
    db = SessionLocal()
    original_max_tokens = settings.llm_extraction_max_tokens
    try:
        snap, _ = _enable_skill(db)
        print("[setup] Skill 临时启用（finally 将精确还原）")
        # 验收脚本临时提高输出预算以容纳完整契约 JSON（业务配置不变，finally 恢复）。
        settings.llm_extraction_max_tokens = 16000
        print(f"[setup] 输出预算临时提高 {original_max_tokens} → 16000（finally 恢复）")
        ctx = _seed(db, [1, 2, 3, 4, 5])
        print(f"[setup] 五份访谈已导入：{len(ctx['quote_index'])} 个授权段落")

        r1 = await _run_round(
            db, ctx, [1], "round1", "thematic_analysis",
            "小金口麒麟舞的技艺传承机制是什么？",
        )
        print("[round1 F01 主题分析]", r1)

        r2 = await _run_round(
            db, ctx, [2, 3, 4, 5], "round2", "thematic_analysis",
            "不同受访者对麒麟舞传承的看法有何异同？",
        )
        print("[round2 F02-F05 跨访谈比较]", r2)

        # 真实性硬校验
        problems: list[str] = []
        for r in (r1, r2):
            if r["code_definitions"] < 1 or r["assignments"] < 1:
                problems.append(f"{r['label']}: 未产出编码手册/初始编码")
            if r["grounding"]["total_quotes"] == 0:
                problems.append(f"{r['label']}: 无可校验引文")
            elif r["grounding"]["located_quotes"] == 0:
                problems.append(f"{r['label']}: 引文均无法定位")
            if r["agreement_status"] != "not_assessed":
                problems.append(f"{r['label']}: 无第二编码者却非 not_assessed")
            if r["saturation_status"] not in ("not_assessed", "limited_claim"):
                problems.append(f"{r['label']}: 疑似虚构饱和声明")
        if r1["with_counter_examples"] < 1 and r2["with_counter_examples"] < 1:
            problems.append("两轮均未产出反例")

        print("\n=== 真实 DeepSeek 验收结果 ===")
        print("轮1 主题/编码/反例/定位:", r1["themes"], r1["assignments"], r1["with_counter_examples"], r1["grounding"])
        print("轮2 主题/编码/反例/定位:", r2["themes"], r2["assignments"], r2["with_counter_examples"], r2["grounding"])
        print("问题:", problems if problems else "无")
        print(f"验收项目：{ctx['project_id']}")
        return 0 if not problems else 2
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        print("真实验收异常：", type(exc).__name__, str(exc)[:500])
        return 1
    finally:
        # 精确还原 Skill 启用状态与输出预算，保留原有配置。
        restore_status_snapshot(db, snap)
        settings.llm_extraction_max_tokens = original_max_tokens
        db.commit()
        print("[cleanup] Skill 启用状态与输出预算已还原")
        db.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
