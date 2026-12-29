"""阶段四收尾验收：用五份真实脱敏访谈验证非模型路径的防御点。

覆盖（不依赖真实模型，模型验收因 DeepSeek 余额不足另行补验）：
  A. 全文覆盖：五份访谈全部段落可解析、可进入分析文本块；记录未覆盖范围。
  B. 排除规则：未定位引文 / 哈希不一致 / PENDING / REJECTED 编码是否会被
     错误纳入正式主题或导出报告。
  C. 三方法差异化：三种方法取向是否触发不同的处理流程（而非仅切名称）。
  D. 一致性边界：无第二编码者时是否可能返回 reported 数值。

运行：python scripts/verify_phase4_closure.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.database import SessionLocal
from app.core.db_models import (
    Project,
    Source,
    SourcePolicy,
    SourceVersion,
    Transcript,
    TranscriptSegment,
    User,
)
from app.modules.qualitative_coding import service
from app.skills.schemas.qualitative import QualitativeOutput

INTERVIEW_DIR = ROOT / "resources/cases/baijiezhiyi/interviews/restricted/TP10_小金口麒麟舞"


def _parse_interview(path: Path) -> list[tuple[str, str, str]]:
    """返回 [(对话编号, 说话人, 受访者表述)]，仅取受访者行。"""
    rows: list[tuple[str, str, str]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"\|\s*(D\d{3})\s*\|[^|]*\|([^|]*)\|([^|]*)\|", line)
        if not m:
            continue
        code, speaker, text = m.group(1), m.group(2).strip(), m.group(3).strip()
        if "受访者" in speaker and text and text != "—":
            rows.append((code, speaker, text))
    return rows


def _seed_five(db) -> dict:
    suffix = uuid4().hex[:8]
    uid = f"usr_closure_{suffix}"
    db.add(User(user_id=uid, display_name="阶段四收尾验收", role="user"))
    db.flush()
    project = Project(
        project_id=f"prj_closure_{suffix}",
        name="阶段四收尾验收·麒麟舞五访谈",
        topic="小金口麒麟舞质性分析收尾验收",
        owner_user_id=uid,
    )
    db.add(project)
    db.flush()

    svids: list[str] = []
    segment_map: dict[str, dict] = {}
    for n in range(1, 6):
        rows = _parse_interview(INTERVIEW_DIR / f"TP10-F0{n}_脱敏访谈.md")
        sid, svid = f"src_{uuid4().hex[:10]}", f"sv_{uuid4().hex[:10]}"
        db.add(Source(source_id=sid, resource_scope="project", owner_user_id=uid,
                      project_id=project.project_id, source_type="interview",
                      title=f"TP10-F0{n} 脱敏访谈"))
        db.add(SourceVersion(source_version_id=svid, source_id=sid, version_number=1,
                             file_name=f"TP10-F0{n}_脱敏访谈.md", storage_key="",
                             content_hash="verified", process_status="READY"))
        db.add(SourcePolicy(policy_id=f"pol_{uuid4().hex[:10]}", source_id=sid,
                            consent_status="granted", allow_cloud=False,
                            allow_llm=True, allow_display=True))
        db.flush()
        tr = Transcript(transcript_id=f"tr_{uuid4().hex[:10]}", project_id=project.project_id,
                        source_version_id=svid, transcript_kind="manual_revision",
                        version_number=1, provider="tencent", review_status="APPROVED",
                        char_count=sum(len(r[2]) for r in rows))
        db.add(tr)
        db.flush()
        for i, (code, speaker, text) in enumerate(rows, start=1):
            seg = TranscriptSegment(segment_id=f"tseg_{uuid4().hex[:10]}",
                                    transcript_id=tr.transcript_id, ordinal=i,
                                    start_ms=(i - 1) * 10000, end_ms=i * 10000,
                                    speaker_label=speaker, text=text)
            db.add(seg)
            seg_id = seg.segment_id
            segment_map[f"F0{n}-{code}"] = {"text": text, "svid": svid, "segment_id": seg_id}
        svids.append(svid)
    db.commit()
    return {"uid": uid, "project_id": project.project_id, "svids": svids,
            "segments": segment_map, "codes": list(segment_map.keys())}


def main() -> int:
    db = SessionLocal()
    findings: list[str] = []
    try:
        ctx = _seed_five(db)
        uid, pid, svids = ctx["uid"], ctx["project_id"], ctx["svids"]
        segs, codes = ctx["segments"], ctx["codes"]

        # A. 全文覆盖
        resolved = service.resolve_transcript_versions(db, source_version_ids=svids)
        total_segs = sum(len(v["segments"]) for v in resolved.values())
        text_block, meta = service.transcript_text_for_llm(db, source_version_ids=svids)
        print(f"[A] 五份访谈全部解析：{len(resolved)} 份 / {total_segs} 个受访者段落 / {len(text_block)} 字符文本块")
        assert len(resolved) == 5 and total_segs == len(codes)
        assert not meta["denied"], f"应全部授权：{meta['denied']}"

        # 建手册 + 会话（两份主题分析会话，一份另两方法）
        book = service.get_or_create_codebook(db, project_id=pid, user_id=uid,
                                              method_orientation="thematic_analysis")
        service.save_codebook(db, codebook_id=book.codebook_id, user_id=uid,
                              codes=[{"code_key": "LINEAGE", "name": "师承", "definition": "师承传授"}],
                              change_summary="验收手册")
        sess = service.create_session(db, project_id=pid, user_id=uid,
                                      codebook_id=book.codebook_id,
                                      method_orientation="thematic_analysis",
                                      coding_strategy="hybrid", epistemological_stance="constructivist",
                                      second_coder_available=False, source_version_ids=svids,
                                      window_max_chars=0, analysis_scope_note="五份全文")
        db.flush()

        # B1. 合法编码（可定位）
        first_key = codes[0]
        first_seg = segs[first_key]
        good = service.add_entries(db, session_id=sess.session_id, user_id=uid, entries=[
            {"code_key": "LINEAGE", "segment_id": first_seg["segment_id"],
             "source_version_id": first_seg["svid"], "quote": first_seg["text"]}
        ])
        assert good[0]["content_hash"], "合法引文应带哈希"
        # B2. 未定位引文
        bad = service.add_entries(db, session_id=sess.session_id, user_id=uid, entries=[
            {"code_key": "LINEAGE", "segment_id": first_seg["segment_id"],
             "source_version_id": first_seg["svid"], "quote": "原文中根本不存在的伪造引文XYZ"}
        ])
        assert not bad[0]["content_hash"] and "证据未定位" in bad[0]["review_note"]
        print(f"[B1] 未定位引文被标记：content_hash='{bad[0]['content_hash']}', note='{bad[0]['review_note']}'")

        # B3. 尝试把未定位引文 accept（检验防御）
        try:
            service.review_entry(db, entry_id=bad[0]["entry_id"], user_id=uid,
                                 action="accept", note="误接受")
            findings.append("缺口B3：未定位引文可被 ACCEPTED（无哈希硬校验）")
            print("[B3] ⚠ 未定位引文被 accept 成功 → 存在错误纳入风险")
        except service.QualitativeError as exc:
            assert exc.code == "QUOTE_NOT_GROUNDED"
            print(f"[B3] 未定位引文被拒绝 accept：{exc.code} ✓")

        # B4a. 合法条目接受 → 应能进入正式证据区（防止过度过滤）
        accepted = service.review_entry(db, entry_id=good[0]["entry_id"], user_id=uid,
                                        action="accept", note="证据定位正确")
        assert accepted["review_status"] == "ACCEPTED" and accepted["content_hash"]
        print(f"[B4a] 合法引文 accept 成功：{accepted['review_status']} ✓")
        # B5. 构造一条 PENDING（新加，不裁决）与一条 REJECTED
        pending_key = codes[1]
        pending = service.add_entries(db, session_id=sess.session_id, user_id=uid, entries=[
            {"code_key": "LINEAGE", "segment_id": segs[pending_key]["segment_id"],
             "source_version_id": segs[pending_key]["svid"], "quote": segs[pending_key]["text"]}
        ])[0]
        rejected_key = codes[2]
        rejected_entry = service.add_entries(db, session_id=sess.session_id, user_id=uid, entries=[
            {"code_key": "LINEAGE", "segment_id": segs[rejected_key]["segment_id"],
             "source_version_id": segs[rejected_key]["svid"], "quote": segs[rejected_key]["text"]}
        ])[0]
        service.review_entry(db, entry_id=rejected_entry["entry_id"], user_id=uid,
                             action="reject", note="与主题无关")
        db.commit()

        # B6. 导出是否错误纳入 REJECTED / PENDING / 未定位
        md, _ = service.export_report(db, sess.session_id, uid, fmt="markdown")
        # 正式区 = "## 编码条目" 到 "## 主题" 之间；排除区 = "## 排除与待处理" 之后
        formal_part = md.split("## 编码条目", 1)[-1].split("## 主题", 1)[0]
        exclude_part = md.split("## 排除与待处理", 1)[-1] if "## 排除与待处理" in md else ""
        rejected_q = rejected_entry["quote"][:12]
        unlocated_q = "原文中根本不存在的伪造引文XYZ"
        formal_leak = {
            "REJECTED引文": rejected_q in formal_part,
            "未定位引文": unlocated_q in formal_part,
            "PENDING引文": pending["quote"][:12] in formal_part,
        }
        print(f"[B6] 正式证据区泄漏情况：{formal_leak}")
        for k, v in formal_leak.items():
            if v:
                findings.append(f"缺口B6：{k} 被写入正式证据区")
        # 排除区应留痕三类（可追溯但不作为证据）
        excluded_traced = all(
            q in exclude_part for q in (rejected_q, unlocated_q, pending["quote"][:12])
        )
        print(f"[B6b] 排除区留痕（REJECTED/未定位/PENDING）：{excluded_traced}")
        if not excluded_traced:
            findings.append("缺口B6b：排除区未完整留痕")
        # JSON 导出结构校验
        jd, _ = service.export_report(db, sess.session_id, uid, fmt="json")
        import json as _json
        job = _json.loads(jd)
        assert job["evidence_policy"] and "excluded_entries" in job
        assert all(e["review_status"] in {"ACCEPTED", "EDITED"} and e["content_hash"]
                   for e in job["entries"]), "JSON 正式区应只含有效证据"
        print(f"[B6c] JSON 正式条目 {len(job['entries'])} / 排除条目 {len(job['excluded_entries'])} ✓")

        # C. 三方法差异化：产生三条会话，检查 method_orientation 是否影响处理流程
        flows = {}
        for method in ("thematic_analysis", "constructivist_grounded_theory", "framework_analysis"):
            bk = service.get_or_create_codebook(db, project_id=pid, user_id=uid,
                                                method_orientation=method)
            sc = service.create_session(db, project_id=pid, user_id=uid, codebook_id=bk.codebook_id,
                                        method_orientation=method, coding_strategy="hybrid",
                                        epistemological_stance="constructivist",
                                        second_coder_available=False, source_version_ids=svids[:1],
                                        window_max_chars=0, analysis_scope_note="方法差异")
            flows[method] = service.session_payload(db, sc)["method_orientation"]
        print(f"[C] 三方法会话取向：{flows}")
        # 关键：engine 应按方法取向注入不同的执行流程块（不只是切名称）
        from app.modules.qualitative_coding import engine
        blocks = {m: engine._method_protocol_block(m) for m in flows}
        distinct = len(set(blocks.values())) == 3
        has_steps = all("执行步骤" in b for b in blocks.values())
        print(f"[C] 三方法专属流程块互不相同：{distinct}，均含执行步骤：{has_steps}")
        # 检查各方法关注点确实不同（行动码/框架矩阵/主题语义）
        kw = {
            "constructivist_grounded_theory": "动名词",
            "framework_analysis": "框架矩阵",
            "thematic_analysis": "语义",
        }
        kw_ok = all(kw[m] in blocks[m] for m in kw)
        print(f"[C2] 各方法关注点关键词匹配：{kw_ok}")
        if not (distinct and has_steps and kw_ok):
            findings.append("缺口C：三方法无实际差异化流程")

        # D. 一致性：构造 reported 但无第二编码者 & 无备忘录 → 契约应拒绝
        try:
            QualitativeOutput(method_orientation="thematic_analysis", agreement_status="reported", memos=[])
            print("[D] ⚠ 契约允许 reported 无备忘录（异常）")
            findings.append("缺口D1：契约未拦 reported+无备忘录")
        except Exception:
            print("[D1] 契约拦截：reported 无备忘录被拒绝 ✓")
        # 检查是否有 second_coder 与 reported 的硬绑定
        import inspect
        from app.skills.schemas import get_input_contract
        qin = get_input_contract("qualitative_coding_input")
        has_binding = "second_coder" in inspect.getsource(qin)
        print(f"[D2] 输入契约是否含 second_coder_available 字段：{has_binding}")
        # D3: engine 有强制降级与"未实现"提示，且输出契约无一致性数值字段
        esrc = inspect.getsource(engine)
        force_downgrade = "content[\"agreement_status\"] = \"not_assessed\"" in esrc
        not_impl = "not_implemented" in esrc
        out_contract_src = inspect.getsource(QualitativeOutput)
        has_numeric = any(k in out_contract_src for k in ("kappa", "cohen", "agreement_score", "irr_value"))
        print(f"[D3] engine 强制降级：{force_downgrade}，明确未实现提示：{not_impl}，输出契约无一致性数值字段：{not has_numeric}")
        if not (force_downgrade and not_impl and not has_numeric):
            findings.append("缺口D3：一致性边界未加固")

        db.commit()
        print("\n=== 发现汇总 ===")
        if findings:
            for f in findings:
                print("  -", f)
        else:
            print("  无缺口")
        print(f"\n验收项目：{pid}（独立数据，未触碰现有用户/资料）")
        return 0
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        print("验收脚本异常：", type(exc).__name__, exc)
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
