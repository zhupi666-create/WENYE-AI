"""阶段四分窗验收：用真实脱敏访谈验证长访谈分窗 + 跨窗汇总。

验证（脱离模型的确定性逻辑）：
  1. 分窗不切断段落、不截断原文；
  2. 全文覆盖核验（每个段落恰好一窗），未覆盖/重复可被检出；
  3. 跨窗重复编码合并（证据一致才合并），全部条目可追溯；
  4. 编码手册一致性（手册外代码被检出）；
  5. 每条编码证据可定位（content_hash/时间戳）。

运行：python scripts/verify_phase4_windows.py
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
    Project, Source, SourcePolicy, SourceVersion, Transcript, TranscriptSegment, User,
)
from app.modules.qualitative_coding import service, windows

INTERVIEW_DIR = ROOT / "resources/cases/baijiezhiyi/interviews/restricted/TP10_小金口麒麟舞"


def _parse(path: Path) -> list[str]:
    out: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"\|\s*(D\d{3})\s*\|[^|]*\|([^|]*)\|([^|]*)\|", line)
        if m and "受访者" in m.group(2) and m.group(3).strip() and m.group(3).strip() != "—":
            out.append(m.group(3).strip())
    return out


def main() -> int:
    db = SessionLocal()
    try:
        # --- 1. 纯逻辑分窗（最长 F01，500 字符/窗）---
        f01 = _parse(INTERVIEW_DIR / "TP10-F01_脱敏访谈.md")
        segs = [{"segment_id": f"D{i:03d}", "text": t} for i, t in enumerate(f01, 1)]
        windowed = windows.plan_windows(segs, max_chars=500)
        total_chars = sum(len(s["text"]) for s in segs)
        win_chars = sum(w["char_count"] for w in windowed)
        print(f"[1] F01 分窗：{len(segs)} 段 / {total_chars} 字符 → {len(windowed)} 窗 / {win_chars} 字符")
        assert total_chars == win_chars, "分窗不得丢失字符（不截断）"
        assert all(w["char_count"] <= 500 or len(w["segment_ids"]) == 1 for w in windowed), "单段超限时整段独占一窗"

        # --- 2. 全文覆盖核验 ---
        cov = windows.coverage_report(segs, windowed)
        print(f"[2] 全文覆盖：{cov['covered']}/{cov['total']} 段，complete={cov['complete']}")
        assert cov["complete"] and not cov["uncovered_segment_ids"], "必须全文覆盖"

        # 反向：人为丢弃最后一窗 → 应检出未覆盖
        partial = windows.coverage_report(segs, windowed[:-1])
        print(f"[2b] 丢弃末窗后：covered={partial['covered']}/{partial['total']}, complete={partial['complete']}, 未覆盖={len(partial['uncovered_segment_ids'])}")
        assert not partial["complete"] and partial["uncovered_segment_ids"], "不得在截断后宣称完成全文"

        # --- 3-5. 用真实资料落库，验证跨窗编码合并/手册一致/证据追溯 ---
        suffix = uuid4().hex[:8]
        uid = f"usr_window_{suffix}"
        db.add(User(user_id=uid, display_name="分窗验收", role="user"))
        db.flush()
        proj = Project(project_id=f"prj_window_{suffix}", name="分窗验收", topic="麒麟舞", owner_user_id=uid)
        db.add(proj)
        db.flush()
        sid, svid = f"src_{uuid4().hex[:10]}", f"sv_{uuid4().hex[:10]}"
        db.add(Source(source_id=sid, resource_scope="project", owner_user_id=uid,
                      project_id=proj.project_id, source_type="interview", title="TP10-F01 分窗"))
        db.add(SourceVersion(source_version_id=svid, source_id=sid, version_number=1,
                             file_name="F01.md", storage_key="", content_hash="v", process_status="READY"))
        db.add(SourcePolicy(policy_id=f"pol_{uuid4().hex[:10]}", source_id=sid,
                            consent_status="granted", allow_cloud=False, allow_llm=True, allow_display=True))
        db.flush()
        tr = Transcript(transcript_id=f"tr_{uuid4().hex[:10]}", project_id=proj.project_id,
                        source_version_id=svid, transcript_kind="manual_revision", version_number=1,
                        provider="tencent", review_status="APPROVED", char_count=total_chars)
        db.add(tr)
        db.flush()
        seg_ids: list[str] = []
        for i, text in enumerate(f01, 1):
            seg = TranscriptSegment(segment_id=f"tseg_{uuid4().hex[:10]}", transcript_id=tr.transcript_id,
                                    ordinal=i, start_ms=(i-1)*10000, end_ms=i*10000,
                                    speaker_label="受访者01", text=text)
            db.add(seg)
            seg_ids.append(seg.segment_id)
        db.flush()

        # 逐窗"编码"：每个窗口首段打一个码（模拟逐窗产出），重复段跨窗重复打同一码
        # 建立 重编号段(D001..) -> 真实 tseg_id 的干净映射，避免索引推算出错。
        seg_by_key = {s["segment_id"]: s["text"] for s in segs}
        key_to_tseg = {s["segment_id"]: seg_ids[i] for i, s in enumerate(segs)}
        book = service.get_or_create_codebook(db, project_id=proj.project_id, user_id=uid,
                                              method_orientation="thematic_analysis")
        service.save_codebook(db, codebook_id=book.codebook_id, user_id=uid,
                              codes=[{"code_key": "TRADITION", "name": "传统", "definition": "传统技艺"}],
                              change_summary="分窗手册")
        sess = service.create_session(db, project_id=proj.project_id, user_id=uid,
                                      codebook_id=book.codebook_id, method_orientation="thematic_analysis",
                                      coding_strategy="hybrid", epistemological_stance="constructivist",
                                      second_coder_available=False, source_version_ids=[svid],
                                      window_max_chars=500, analysis_scope_note="F01 分窗全文")
        db.flush()
        # 用真实段落文本逐窗落库编码（可定位、带哈希/时间戳）
        payload = []
        for w in windowed:
            sid0 = w["segment_ids"][0]
            payload.append({"code_key": "TRADITION", "segment_id": key_to_tseg[sid0],
                            "source_version_id": svid, "quote": seg_by_key[sid0]})
        # 再加一条完全重复编码（同一段同引文）验证合并
        payload.append(dict(payload[0]))
        created = service.add_entries(db, session_id=sess.session_id, user_id=uid, entries=payload)
        db.commit()
        assert all(e["content_hash"] and e["start_ms"] is not None for e in created), "每条编码须可定位"
        print(f"[3] 逐窗编码落库：{len(created)} 条，全部带哈希+时间戳（证据可追溯）")

        consolidation = windows.consolidate_entries(created)
        print(f"[4] 跨窗合并：{len(created)} → {len(consolidation['unique_entries'])} 条，合并 {consolidation['duplicate_count']} 条重复")
        assert consolidation["duplicate_count"] >= 1, "重复编码应被检出并合并"
        assert len(consolidation["all_entries"]) == len(created), "被合并条目仍须保留可追溯"

        consistency = windows.codebook_consistency(created, ["TRADITION"])
        print(f"[5] 编码手册一致性：consistent={consistency['consistent']}, used={consistency['used_keys']}")
        assert consistency["consistent"]
        # 反向：注入手册外代码应被检出
        bad = [{"code_key": "UNDEFINED_CODE"}]
        bad_cons = windows.codebook_consistency(bad, ["TRADITION"])
        assert not bad_cons["consistent"] and "UNDEFINED_CODE" in bad_cons["undefined_keys"]
        print(f"[5b] 手册外代码检出：{bad_cons['undefined_keys']} ✓")

        print(f"\n分窗验收全部通过。项目：{proj.project_id}")
        return 0
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        print("分窗验收异常：", type(exc).__name__, exc)
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
