"""阶段四质性编码专项测试。

覆盖：编码手册版本化、编码条目证据 grounding、人工裁决状态机
（accept/edit/reject/merge/split）、主题与备忘录、导出，以及关键约束
（无第二编码者不计算一致性、饱和默认 not_assessed、无法定位引文不作证据）。
"""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.db_models import (
    Codebook,
    CodebookVersion,
    CodingEntry,
    Project,
    Source,
    SourcePolicy,
    SourceVersion,
    Transcript,
    TranscriptSegment,
    User,
)
from app.core.database import SessionLocal
from app.modules.qualitative_coding import engine, service


@pytest.fixture()
def qc_studio(api_client: TestClient) -> dict[str, object]:
    """独立用户 + 独立项目 + 一段已审核通过的转写稿。"""
    suffix = uuid4().hex[:8]
    uid = f"user_qc_{suffix}"
    headers = {"X-User-Id": uid}
    created = api_client.post(
        "/api/v1/projects", json={"name": "质性编码测试", "topic": "非遗传承"}, headers=headers
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["project_id"]

    db = SessionLocal()
    try:
        # 直接构造资料 + 版本 + 已审核通过的转写稿，聚焦质性分析逻辑本身。
        source = Source(
            source_id=f"src_{suffix}",
            resource_scope="project",
            owner_user_id=uid,
            project_id=project_id,
            source_type="interview",
            title="测试访谈",
        )
        version = SourceVersion(
            source_version_id=f"sv_{suffix}",
            source_id=source.source_id,
            version_number=1,
            file_name="测试访谈.txt",
            storage_key="",
            content_hash="abc",
            process_status="READY",
        )
        db.add_all([source, version])
        db.add(
            SourcePolicy(
                policy_id=f"pol_{suffix}",
                source_id=source.source_id,
                consent_status="granted",
                allow_cloud=False,
                allow_llm=True,
                allow_display=True,
            )
        )
        db.flush()
        transcript = Transcript(
            transcript_id=f"tr_{suffix}",
            project_id=project_id,
            source_version_id=version.source_version_id,
            transcript_kind="manual_revision",
            version_number=1,
            provider="tencent",
            review_status="APPROVED",
            char_count=40,
        )
        db.add(transcript)
        db.flush()
        seg1 = TranscriptSegment(
            segment_id=f"tseg_{suffix}_1",
            transcript_id=transcript.transcript_id,
            ordinal=1,
            start_ms=0,
            end_ms=2000,
            speaker_label="0",
            text="麒麟舞是我们村的老传统。",
        )
        seg2 = TranscriptSegment(
            segment_id=f"tseg_{suffix}_2",
            transcript_id=transcript.transcript_id,
            ordinal=2,
            start_ms=2000,
            end_ms=4000,
            speaker_label="1",
            text="我从小跟着师傅学。",
        )
        db.add_all([seg1, seg2])
        db.commit()
        seg_ids = [seg1.segment_id, seg2.segment_id]
    finally:
        db.close()

    return {
        "owner": headers,
        "project_id": project_id,
        "source_version_id": version.source_version_id,
        "segments": seg_ids,
    }


def _get_codebook(client: TestClient, qc_studio: dict, method: str = "thematic_analysis") -> dict:
    r = client.get(
        f"/api/v1/projects/{qc_studio['project_id']}/codebooks/{method}",
        headers=qc_studio["owner"],
    )
    assert r.status_code == 200, r.text
    return r.json()


def _create_session(client: TestClient, qc_studio: dict, **overrides) -> dict:
    payload = {
        "method_orientation": "thematic_analysis",
        "coding_strategy": "hybrid",
        "epistemological_stance": "constructivist",
        "second_coder_available": False,
        "source_version_ids": [qc_studio["source_version_id"]],
    }
    payload.update(overrides)
    r = client.post(
        f"/api/v1/projects/{qc_studio['project_id']}/coding-sessions",
        json=payload,
        headers=qc_studio["owner"],
    )
    assert r.status_code == 200, r.text
    return r.json()


def test_codebook_versioning(api_client, qc_studio) -> None:
    book = _get_codebook(api_client, qc_studio)
    assert book["current_version"] == 0

    codes = [
        {"code_key": "TRADITION", "name": "传统传承", "definition": "提及传统技艺传承"},
        {"code_key": "APPRENTICE", "name": "师徒关系", "definition": "提及师徒学习"},
    ]
    saved = api_client.post(
        f"/api/v1/codebooks/{book['codebook_id']}/versions",
        json={"codes": codes, "change_summary": "初始编码手册"},
        headers=qc_studio["owner"],
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["current_version"] == 1

    # 第二次保存（新增一条代码）→ 升版本。
    codes.append({"code_key": "COMMUNITY", "name": "社区认同", "definition": "提及社区共同记忆"})
    saved2 = api_client.post(
        f"/api/v1/codebooks/{book['codebook_id']}/versions",
        json={"codes": codes, "change_summary": "新增社区认同"},
        headers=qc_studio["owner"],
    )
    assert saved2.status_code == 200
    assert saved2.json()["current_version"] == 2

    versions = api_client.get(
        f"/api/v1/codebooks/{book['codebook_id']}/versions", headers=qc_studio["owner"]
    )
    assert versions.status_code == 200
    assert len(versions.json()["items"]) == 2


def test_code_definition_missing_key_rejected(api_client, qc_studio) -> None:
    book = _get_codebook(api_client, qc_studio)
    r = api_client.post(
        f"/api/v1/codebooks/{book['codebook_id']}/versions",
        json={"codes": [{"name": "缺key", "definition": "无code_key"}]},
        headers=qc_studio["owner"],
    )
    assert r.status_code == 400
    assert r.json()["detail"]["error_code"] == "CODE_INVALID"


def test_entry_grounding_and_review_state_machine(api_client, qc_studio) -> None:
    session = _create_session(api_client, qc_studio)
    seg1, seg2 = qc_studio["segments"]

    # 合法引文（能定位）。
    entries = [
        {
            "code_key": "TRADITION",
            "segment_id": seg1,
            "source_version_id": qc_studio["source_version_id"],
            "quote": "麒麟舞是我们村的老传统。",
            "rationale": "明确提及传统",
        },
        {
            "code_key": "APPRENTICE",
            "segment_id": seg2,
            "source_version_id": qc_studio["source_version_id"],
            "quote": "我从小跟着师傅学。",
            "rationale": "提及师徒",
        },
    ]
    r = api_client.post(
        f"/api/v1/coding-sessions/{session['session_id']}/entries",
        json={"entries": entries, "origin": "ai"},
        headers=qc_studio["owner"],
    )
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert len(items) == 2
    assert all(i["review_status"] == "PENDING" for i in items)
    assert all(i["content_hash"] for i in items)  # grounding 成功带哈希

    # 接受第一条。
    eid = items[0]["entry_id"]
    acc = api_client.post(
        f"/api/v1/coding-entries/{eid}/review",
        json={"action": "accept"},
        headers=qc_studio["owner"],
    )
    assert acc.status_code == 200
    assert acc.json()["review_status"] == "ACCEPTED"
    assert acc.json()["reviewed_by"] == qc_studio["owner"]["X-User-Id"]

    # 修改第二条。
    eid2 = items[1]["entry_id"]
    ed = api_client.post(
        f"/api/v1/coding-entries/{eid2}/review",
        json={"action": "edit", "edited_code_key": "APPRENTICE", "edited_quote": "我从小跟着师傅学。"},
        headers=qc_studio["owner"],
    )
    assert ed.status_code == 200
    assert ed.json()["review_status"] == "EDITED"

    # 历史记录 append-only。
    hist = api_client.get(f"/api/v1/coding-entries/{eid}/history", headers=qc_studio["owner"])
    assert hist.status_code == 200
    assert len(hist.json()["items"]) == 1
    assert hist.json()["items"][0]["action"] == "accept"


def test_unlocatable_quote_is_flagged_not_dropped(api_client, qc_studio) -> None:
    session = _create_session(api_client, qc_studio)
    seg1, _seg2 = qc_studio["segments"]
    r = api_client.post(
        f"/api/v1/coding-sessions/{session['session_id']}/entries",
        json={
            "entries": [
                {
                    "code_key": "TRADITION",
                    "segment_id": seg1,
                    "source_version_id": qc_studio["source_version_id"],
                    "quote": "这句话根本不存在于原文中。",  # 无法定位
                }
            ],
            "origin": "ai",
        },
        headers=qc_studio["owner"],
    )
    assert r.status_code == 200, r.text
    item = r.json()["items"][0]
    # 无法定位的引文不得作为有效证据：content_hash 为空，review_note 标记待修正。
    assert item["content_hash"] == ""
    assert "证据未定位" in item["review_note"]


def test_reject_and_merge_and_split(api_client, qc_studio) -> None:
    session = _create_session(api_client, qc_studio)
    seg1, seg2 = qc_studio["segments"]
    # 造三条编码用于 merge/split/reject。
    entries = [
        {"code_key": "TRADITION", "segment_id": seg1, "source_version_id": qc_studio["source_version_id"], "quote": "麒麟舞是我们村的老传统。"},
        {"code_key": "COMMUNITY", "segment_id": seg1, "source_version_id": qc_studio["source_version_id"], "quote": "麒麟舞是我们村的老传统。"},
        {"code_key": "APPRENTICE", "segment_id": seg2, "source_version_id": qc_studio["source_version_id"], "quote": "我从小跟着师傅学。"},
    ]
    r = api_client.post(
        f"/api/v1/coding-sessions/{session['session_id']}/entries",
        json={"entries": entries, "origin": "ai"},
        headers=qc_studio["owner"],
    )
    items = r.json()["items"]

    # reject 第三条。
    rej = api_client.post(
        f"/api/v1/coding-entries/{items[2]['entry_id']}/review",
        json={"action": "reject", "note": "与主题无关"},
        headers=qc_studio["owner"],
    )
    assert rej.json()["review_status"] == "REJECTED"

    # merge 前两条。
    mg = api_client.post(
        "/api/v1/coding-entries/merge",
        json={"entry_ids": [items[0]["entry_id"], items[1]["entry_id"]]},
        headers=qc_studio["owner"],
    )
    assert mg.status_code == 200, mg.text
    # 被合并者状态变为 REJECTED 且注明去向。
    lst = api_client.get(
        f"/api/v1/coding-sessions/{session['session_id']}/entries", headers=qc_studio["owner"]
    ).json()["items"]
    merged = [i for i in lst if i["entry_id"] == items[1]["entry_id"]][0]
    assert merged["review_status"] == "REJECTED"
    assert "已合并入" in merged["review_note"]


def test_split_requires_grounded_quote(api_client, qc_studio) -> None:
    session = _create_session(api_client, qc_studio)
    seg1, _seg2 = qc_studio["segments"]
    r = api_client.post(
        f"/api/v1/coding-sessions/{session['session_id']}/entries",
        json={"entries": [{"code_key": "TRADITION", "segment_id": seg1, "source_version_id": qc_studio["source_version_id"], "quote": "麒麟舞是我们村的老传统。"}]},
        headers=qc_studio["owner"],
    )
    eid = r.json()["items"][0]["entry_id"]

    # 拆分引文无法定位 → 拒绝。
    bad = api_client.post(
        f"/api/v1/coding-entries/{eid}/split",
        json={"new_code_key": "COMMUNITY", "new_quote": "不存在的引文"},
        headers=qc_studio["owner"],
    )
    assert bad.status_code == 400
    assert bad.json()["detail"]["error_code"] == "QUOTE_NOT_GROUNDED"

    # 合法拆分。
    good = api_client.post(
        f"/api/v1/coding-entries/{eid}/split",
        json={"new_code_key": "COMMUNITY", "new_quote": "我们村的老传统"},
        headers=qc_studio["owner"],
    )
    assert good.status_code == 200, good.text
    assert good.json()["code_key"] == "COMMUNITY"
    assert good.json()["review_status"] == "ACCEPTED"


def test_themes_memos_and_export(api_client, qc_studio) -> None:
    session = _create_session(api_client, qc_studio)
    # 主题审核要求支撑编码有效：先录入并接受一条 grounding 成功的编码。
    seg1 = qc_studio["segments"][0]
    created = api_client.post(
        f"/api/v1/coding-sessions/{session['session_id']}/entries",
        json={"entries": [{"code_key": "APPRENTICE", "segment_id": seg1,
                           "source_version_id": qc_studio["source_version_id"],
                           "quote": "麒麟舞是我们村的老传统。"}]},
        headers=qc_studio["owner"],
    ).json()["items"]
    api_client.post(
        f"/api/v1/coding-entries/{created[0]['entry_id']}/review",
        json={"action": "accept"}, headers=qc_studio["owner"],
    )
    # 主题保存 + 审核。
    themes = [
        {
            "theme_key": "T1",
            "name": "传统技艺的代际传承",
            "summary": "传承人通过师徒关系延续技艺",
            "thick_description": "技艺传承依赖口传身授的师徒纽带",
            "supporting_codes": ["APPRENTICE"],
            "counter_examples": [],
            "coverage_source_ids": [qc_studio["source_version_id"]],
            "relations": [],
        }
    ]
    r = api_client.post(
        f"/api/v1/coding-sessions/{session['session_id']}/themes",
        json={"themes": themes},
        headers=qc_studio["owner"],
    )
    assert r.status_code == 200, r.text
    theme_id = r.json()["items"][0]["theme_id"]

    rev = api_client.post(
        f"/api/v1/themes/{theme_id}/review",
        json={"review_status": "APPROVED"},
        headers=qc_studio["owner"],
    )
    assert rev.json()["review_status"] == "APPROVED"

    # 备忘录。
    m = api_client.post(
        f"/api/v1/coding-sessions/{session['session_id']}/memos",
        json={"memos": [{"memo_key": "M1", "content": "师徒传承在访谈中反复出现"}]},
        headers=qc_studio["owner"],
    )
    assert m.status_code == 200
    assert m.json()["items"][0]["memo_key"] == "M1"

    # 导出 markdown。
    exp = api_client.get(
        f"/api/v1/coding-sessions/{session['session_id']}/export?fmt=markdown",
        headers=qc_studio["owner"],
    )
    assert exp.status_code == 200
    assert "质性分析报告" in exp.json()["content"]


def test_second_coder_constraint_in_session(api_client, qc_studio) -> None:
    # 会话记录 second_coder_available，前端据此决定是否显示一致性。
    s1 = _create_session(api_client, qc_studio)
    assert s1["second_coder_available"] is False
    s2 = _create_session(api_client, qc_studio, second_coder_available=True)
    assert s2["second_coder_available"] is True


def test_cross_user_isolation(api_client, qc_studio) -> None:
    session = _create_session(api_client, qc_studio)
    suffix = uuid4().hex[:8]
    outsider = {"X-User-Id": f"user_outsider_{suffix}"}
    api_client.post("/api/v1/projects", json={"name": "旁观者项目"}, headers=outsider)
    r = api_client.get(f"/api/v1/coding-sessions/{session['session_id']}", headers=outsider)
    assert r.status_code == 404


# --------------------------------------------------------------------------- #
# 阶段四收尾验收新增：证据纳入防御 / 分窗 / 方法差异 / 一致性边界
# --------------------------------------------------------------------------- #


def test_unlocated_cannot_be_accepted(api_client, qc_studio) -> None:
    """未定位引文不得被 accept 成有效编码。"""
    session = _create_session(api_client, qc_studio)
    seg1 = qc_studio["segments"][0]
    r = api_client.post(
        f"/api/v1/coding-sessions/{session['session_id']}/entries",
        json={"entries": [{"code_key": "TRADITION", "segment_id": seg1,
                           "source_version_id": qc_studio["source_version_id"],
                           "quote": "原文不存在的伪造引文"}]},
        headers=qc_studio["owner"],
    )
    eid = r.json()["items"][0]["entry_id"]
    acc = api_client.post(
        f"/api/v1/coding-entries/{eid}/review",
        json={"action": "accept"}, headers=qc_studio["owner"],
    )
    assert acc.status_code == 400
    assert acc.json()["detail"]["error_code"] == "QUOTE_NOT_GROUNDED"


def test_export_excludes_invalid_evidence(api_client, qc_studio) -> None:
    """正式导出只纳入已确认+已定位编码与已审核主题；其余进排除区。"""
    session = _create_session(api_client, qc_studio)
    seg1, seg2 = qc_studio["segments"]
    created = api_client.post(
        f"/api/v1/coding-sessions/{session['session_id']}/entries",
        json={"entries": [
            {"code_key": "A", "segment_id": seg1, "source_version_id": qc_studio["source_version_id"],
             "quote": "麒麟舞是我们村的老传统。"},
            {"code_key": "B", "segment_id": seg1, "source_version_id": qc_studio["source_version_id"],
             "quote": "麒麟舞是我们村的老传统。"},
        ]}, headers=qc_studio["owner"],
    ).json()["items"]
    # A 接受；B 拒绝。
    api_client.post(f"/api/v1/coding-entries/{created[0]['entry_id']}/review",
                    json={"action": "accept"}, headers=qc_studio["owner"])
    api_client.post(f"/api/v1/coding-entries/{created[1]['entry_id']}/review",
                    json={"action": "reject"}, headers=qc_studio["owner"])
    # 一条 PENDING（未裁决）
    p = api_client.post(
        f"/api/v1/coding-sessions/{session['session_id']}/entries",
        json={"entries": [{"code_key": "C", "segment_id": seg2,
                           "source_version_id": qc_studio["source_version_id"],
                           "quote": "我从小跟着师傅学。"}]},
        headers=qc_studio["owner"],
    ).json()["items"][0]

    jd = api_client.get(
        f"/api/v1/coding-sessions/{session['session_id']}/export?fmt=json",
        headers=qc_studio["owner"],
    ).json()
    import json as _json
    data = _json.loads(jd["content"])
    assert all(e["review_status"] == "ACCEPTED" and e["content_hash"] for e in data["entries"])
    assert data["evidence_policy"]
    excluded_ids = {e["entry_id"] for e in data["excluded_entries"]}
    assert created[1]["entry_id"] in excluded_ids and p["entry_id"] in excluded_ids


def test_window_planning_and_coverage() -> None:
    """分窗不截断、覆盖核验可检出未覆盖，超长段独占一窗。"""
    from app.modules.qualitative_coding.windows import coverage_report, plan_windows

    segs = [{"segment_id": f"S{i}", "text": "甲" * 60} for i in range(1, 6)]
    wins = plan_windows(segs, max_chars=100)
    assert sum(w["char_count"] for w in wins) == sum(len(s["text"]) for s in segs)
    assert coverage_report(segs, wins)["complete"]
    assert not coverage_report(segs, wins[:-1])["complete"]
    big = [{"segment_id": "BIG", "text": "乙" * 500}]
    w2 = plan_windows(big, max_chars=100)
    assert len(w2) == 1 and w2[0]["char_count"] == 500  # 不截断


def test_methods_have_distinct_protocols() -> None:
    """三种方法取向有不同的执行流程块（非仅切名称）。"""
    from app.modules.qualitative_coding.engine import _method_protocol_block

    blocks = [_method_protocol_block(m) for m in (
        "thematic_analysis", "constructivist_grounded_theory", "framework_analysis")]
    assert len(set(blocks)) == 3
    assert "动名词" in blocks[1] and "框架矩阵" in blocks[2]


def test_agreement_boundary_no_numeric() -> None:
    """一致性：reported 需备忘录；无第二编码者强制 not_assessed；无数值字段。"""
    from app.skills.schemas.qualitative import QualitativeOutput

    with pytest.raises(Exception):
        QualitativeOutput(agreement_status="reported", memos=[])
    import inspect
    src = inspect.getsource(QualitativeOutput)
    assert not any(k in src for k in ("kappa", "cohen", "agreement_score"))


# --------------------------------------------------------------------------- #
# r-stage4.3 最终闭环：AI 落库幂等 / 逐窗汇总 / 支撑证据复核
# --------------------------------------------------------------------------- #


def _evidence(qc_studio, segment_index: int, quote: str, *, bad_hash: bool = False) -> dict:
    import hashlib
    return {
        "source_version_id": qc_studio["source_version_id"],
        "segment_id": qc_studio["segments"][segment_index],
        "quote": quote,
        "content_hash": "0" * 64 if bad_hash else hashlib.sha256(quote.encode("utf-8")).hexdigest(),
        "start_ms": segment_index * 2000,
        "end_ms": (segment_index + 1) * 2000,
    }


def test_persist_generated_is_idempotent_and_preserves_review(api_client, qc_studio) -> None:
    """parse_generated 结果经契约/证据校验落库；重复提交不覆盖人工裁决。"""
    session = _create_session(api_client, qc_studio)
    q1 = "麒麟舞是我们村的老传统。"
    q2 = "我从小跟着师傅学。"
    parsed = {
        "code_definitions": [{"code_key": "TRADITION", "name": "传统", "definition": "传统技艺"}],
        "assignments": [
            {"code_key": "TRADITION", "segment_id": qc_studio["segments"][0], "quote": q1,
             "evidence": _evidence(qc_studio, 0, q1)},
            {"code_key": "APPRENTICE", "segment_id": qc_studio["segments"][1], "quote": q2,
             "evidence": _evidence(qc_studio, 1, q2, bad_hash=True)},
            {"segment_id": qc_studio["segments"][0], "quote": q1},  # 契约非法：缺 code_key
        ],
        "themes": [], "memos": [],
    }
    db = SessionLocal()
    try:
        first = service.persist_generated(
            db, session_id=session["session_id"], user_id=qc_studio["owner"]["X-User-Id"],
            parsed=parsed, generation_key="gen_test_1",
        )
        db.commit()
        assert first["entries_created"] == 2
        assert first["evidence_invalid"] == 1
        assert any("契约校验失败" in i for i in first["issues"])

        eid = first["entries"][0]["entry_id"]
        api_client.post(
            f"/api/v1/coding-entries/{eid}/review",
            json={"action": "accept"}, headers=qc_studio["owner"],
        )
        second = service.persist_generated(
            db, session_id=session["session_id"], user_id=qc_studio["owner"]["X-User-Id"],
            parsed=parsed, generation_key="gen_test_1",
        )
        db.commit()
        assert second["entries_created"] == 0
        assert second["entries_skipped_duplicate"] == 2
        statuses = {e["entry_id"]: e["review_status"] for e in service.list_entries(db, session["session_id"], qc_studio["owner"]["X-User-Id"])}
        assert statuses[eid] == "ACCEPTED" and all(s == "PENDING" or s == "ACCEPTED" for s in statuses.values())
    finally:
        db.close()


def test_theme_review_rechecks_support_and_export_excludes_invalid(api_client, qc_studio) -> None:
    """主题审核/导出重新核验支撑编码，失效证据不得进入正式结论。"""
    session = _create_session(api_client, qc_studio)
    seg1 = qc_studio["segments"][0]
    theme = {
        "theme_key": "T1", "name": "传承", "summary": "师徒延续",
        "supporting_codes": ["APPRENTICE"], "counter_examples": [],
        "coverage_source_ids": [qc_studio["source_version_id"]], "relations": [],
    }
    saved = api_client.post(
        f"/api/v1/coding-sessions/{session['session_id']}/themes",
        json={"themes": [theme]}, headers=qc_studio["owner"],
    ).json()["items"][0]
    bad = api_client.post(
        f"/api/v1/themes/{saved['theme_id']}/review",
        json={"review_status": "APPROVED"}, headers=qc_studio["owner"],
    )
    assert bad.status_code == 400
    assert bad.json()["detail"]["error_code"] == "THEME_EVIDENCE_INVALID"

    entry = api_client.post(
        f"/api/v1/coding-sessions/{session['session_id']}/entries",
        json={"entries": [{"code_key": "APPRENTICE", "segment_id": seg1,
                           "source_version_id": qc_studio["source_version_id"],
                           "quote": "麒麟舞是我们村的老传统。"}]},
        headers=qc_studio["owner"],
    ).json()["items"][0]
    api_client.post(
        f"/api/v1/coding-entries/{entry['entry_id']}/review",
        json={"action": "accept"}, headers=qc_studio["owner"],
    )
    ok = api_client.post(
        f"/api/v1/themes/{saved['theme_id']}/review",
        json={"review_status": "APPROVED"}, headers=qc_studio["owner"],
    )
    assert ok.json()["review_status"] == "APPROVED"

    # 支撑编码被拒绝后，已审核主题在导出时也必须被排除。
    api_client.post(
        f"/api/v1/coding-entries/{entry['entry_id']}/review",
        json={"action": "reject"}, headers=qc_studio["owner"],
    )
    import json as _json
    data = _json.loads(api_client.get(
        f"/api/v1/coding-sessions/{session['session_id']}/export?fmt=json",
        headers=qc_studio["owner"],
    ).json()["content"])
    assert all(t["theme_key"] != "T1" for t in data["themes"])
    assert any(t["theme_key"] == "T1" and "支撑编码" in t["export_exclusion_reason"]
               for t in data["excluded_themes"])


def test_session_segments_endpoint_and_windowed_generation(api_client, qc_studio, skill_state, monkeypatch) -> None:
    """逐窗真实编排（模型调用替身）：自动落库、跨窗汇总、幂等与失败重试。"""
    skill_state.enable("wenye-qualitative-coding", "1.0.0")
    session = _create_session(api_client, qc_studio, window_max_chars=10)
    uid = qc_studio["owner"]["X-User-Id"]
    segments = api_client.get(
        f"/api/v1/coding-sessions/{session['session_id']}/segments",
        headers=qc_studio["owner"],
    ).json()["items"]
    assert len(segments) == 2

    calls = {"coding": 0, "synthesis": 0}

    async def fake_stage(_db, *, stage_note: str, **_kwargs):
        if "阶段一" in stage_note:
            idx = calls["coding"] % 2
            calls["coding"] += 1
            q = ["麒麟舞是我们村的老传统。", "我从小跟着师傅学。"][idx]
            code = ["TRADITION", "APPRENTICE"][idx]
            content = {
                "code_definitions": [{"code_key": code, "name": code, "definition": "由原文归纳"}],
                "assignments": [{
                    "code_key": code, "segment_id": qc_studio["segments"][idx], "quote": q,
                    "review_status": "PENDING", "evidence": _evidence(qc_studio, idx, q),
                }],
                "themes": [], "memos": [],
            }
        else:
            calls["synthesis"] += 1
            content = {
                "code_definitions": [], "assignments": [],
                "themes": [{
                    "theme_key": "T1", "name": "传承", "summary": "师徒延续",
                    "supporting_codes": ["TRADITION", "APPRENTICE", "HALLUCINATED"], "counter_examples": [],
                    "coverage_source_ids": [qc_studio["source_version_id"]], "relations": [],
                }],
                "memos": [{"memo_key": "M1", "content": "逐窗归纳"}],
            }
        return {"content": content, "skill_run_id": f"sr_fake_{sum(calls.values())}"}

    monkeypatch.setattr(engine, "_call_stage", fake_stage)
    db = SessionLocal()
    try:
        first = asyncio.run(engine.generate_session_coding(
            db, session_id=session["session_id"], user_id=uid,
            research_question="测试问题", max_model_calls=10,
        ))
        assert first["analysis_progress"]["status"] == "completed"
        assert first["analysis_progress"]["full_text_analyzed"] is True
        assert first["analysis_progress"]["planned_scope"]["segment_ids"]
        assert first["analysis_progress"]["completed_scope"]["segment_ids"]
        assert calls == {"coding": 2, "synthesis": 1}
        assert len(service.list_entries(db, session["session_id"], uid)) == 2
        themes = service.list_themes(db, session["session_id"], uid)
        assert len(themes) == 1
        # 模型写入的幻觉支撑码被确定性剔除，只保留真实证据支持的代码。
        assert themes[0]["supporting_codes"] == ["TRADITION", "APPRENTICE"]
        assert len(service.list_memos(db, session["session_id"], uid)) == 1

        again = asyncio.run(engine.generate_session_coding(
            db, session_id=session["session_id"], user_id=uid,
            research_question="测试问题", max_model_calls=10,
        ))
        assert again["idempotent_hit"] is True and calls == {"coding": 2, "synthesis": 1}

        # 无新证据的重试不重复综合，避免白白消耗模型调用。
        noop = asyncio.run(engine.generate_session_coding(
            db, session_id=session["session_id"], user_id=uid, retry_failed=True,
            research_question="测试问题", max_model_calls=10,
        ))
        assert noop["analysis_progress"]["status"] == "completed"
        assert calls == {"coding": 2, "synthesis": 1}

        # 人为标记一窗失败后显式重试；成功窗口与人工审核不受影响。
        cs = service.get_session(db, session["session_id"], uid)
        progress = dict(cs.generation_progress)
        progress["windows"][0]["status"] = "FAILED"
        progress["windows"][0]["error_code"] = "INJECTED"
        progress["status"] = "partial"
        cs.generation_progress = progress
        db.commit()
        retried = asyncio.run(engine.generate_session_coding(
            db, session_id=session["session_id"], user_id=uid,
            research_question="测试问题", retry_failed=True, max_model_calls=10,
        ))
        assert retried["analysis_progress"]["status"] == "completed"
        assert calls["coding"] == 3 and calls["synthesis"] == 2
        assert len(service.list_entries(db, session["session_id"], uid)) == 2
    finally:
        db.close()


def test_model_call_budget_counts_repair_calls(api_client, qc_studio, skill_state, monkeypatch) -> None:
    """预算按真实模型调用计数（含契约修复重发），不得静默超额。"""
    skill_state.enable("wenye-qualitative-coding", "1.0.0")
    session = _create_session(api_client, qc_studio, window_max_chars=10)
    uid = qc_studio["owner"]["X-User-Id"]
    q1 = "麒麟舞是我们村的老传统。"

    async def fake_stage(_db, *, stage_note: str, **_kwargs):
        if "阶段一" in stage_note:
            content = {
                "code_definitions": [{"code_key": "TRADITION", "name": "传统", "definition": "传统技艺"}],
                "assignments": [{
                    "code_key": "TRADITION", "segment_id": qc_studio["segments"][0], "quote": q1,
                    "review_status": "PENDING", "evidence": _evidence(qc_studio, 0, q1),
                }],
                "themes": [], "memos": [],
            }
        else:
            content = {"code_definitions": [], "assignments": [], "themes": [], "memos": []}
        # 模拟首轮生成 + 一次契约修复，共两次真实模型调用。
        return {"content": content, "skill_run_id": "sr_budget", "calls_used": 2}

    monkeypatch.setattr(engine, "_call_stage", fake_stage)
    db = SessionLocal()
    try:
        result = asyncio.run(engine.generate_session_coding(
            db, session_id=session["session_id"], user_id=uid,
            research_question="预算测试", max_model_calls=2,
        ))
        progress = result["analysis_progress"]
        assert progress["calls_used"] == 2
        statuses = [w["status"] for w in progress["windows"]]
        assert statuses.count("SUCCEEDED") == 1 and "SKIPPED_BUDGET" in statuses
        assert progress["synthesis"]["status"] != "SUCCEEDED"
        assert progress["status"] == "partial" and progress["full_text_analyzed"] is False
    finally:
        db.close()


def test_consolidation_keeps_distinct_quotes_in_same_segment() -> None:
    """同一段内不同引文不得因段落哈希相同而被错误合并。"""
    from app.modules.qualitative_coding.windows import consolidate_entries

    base = {
        "code_key": "TRADITION", "source_version_id": "sv1", "segment_id": "tseg1",
        "content_hash": "a" * 64, "start_ms": 0, "end_ms": 1000,
    }
    a = {**base, "entry_id": "ce1", "quote": "前半句"}
    b = {**base, "entry_id": "ce2", "quote": "后半句"}
    dup = {**base, "entry_id": "ce3", "quote": "前半句"}
    result = consolidate_entries([a, b, dup])
    assert len(result["unique_entries"]) == 2
    assert result["duplicate_count"] == 1
    assert result["duplicates"][0]["merged_into"] == "ce1"


def test_verify_quote_locks_selected_transcript(api_client, qc_studio) -> None:
    """证据校验必须锁定当前选定转写稿，旧稿段落不得蒙混过关。"""
    db = SessionLocal()
    try:
        text = "麒麟舞是我们村的老传统。"
        old = Transcript(
            transcript_id=f"tr_old_{uuid4().hex[:8]}",
            project_id=qc_studio["project_id"],
            source_version_id=qc_studio["source_version_id"],
            transcript_kind="asr_raw", version_number=1,
            provider="mock", review_status="PENDING", char_count=len(text),
        )
        db.add(old)
        db.flush()
        db.add(TranscriptSegment(
            segment_id=f"tseg_old_{uuid4().hex[:8]}", transcript_id=old.transcript_id,
            ordinal=1, start_ms=999, end_ms=9999, speaker_label="0", text=text,
        ))
        db.commit()
        good = service.verify_quote(
            db, source_version_id=qc_studio["source_version_id"],
            segment_id=qc_studio["segments"][0], quote=text,
        )
        assert good["ok"] is True
        bad = service.verify_quote(
            db, source_version_id=qc_studio["source_version_id"],
            segment_id=qc_studio["segments"][0], quote=text,
            transcript_id=old.transcript_id,
        )
        assert bad == {"ok": False, "reason": "transcript_not_selected"}
    finally:
        db.close()
