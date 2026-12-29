import pytest
from app.modules.qualitative_coding.interviews import (
    PROCEDURAL, Synthesis, check_claims, ground, resolve_method, uncovered_message, validate_synthesis,
)
from app.skills.schemas.qualitative import QualitativeOutput
from app.tools.interview_analysis import (
    AnalysisSegment, is_brief_acknowledgement, is_interview_file, is_placeholder, split_dialogue,
)


def test_selection_and_conflict():
    assert resolve_method("auto", "请用程序化扎根理论") == PROCEDURAL
    assert resolve_method("访谈观点与三级编码辅助分析", "主题分析") == "thematic_analysis"
    assert resolve_method("", "框架分析") == "framework_analysis"
    assert resolve_method("", "建构主义扎根理论") == "constructivist_grounded_theory"
    with pytest.raises(ValueError):
        resolve_method("thematic_analysis", "请执行三级编码")
    with pytest.raises(ValueError):
        resolve_method("auto", "采用扎根理论")


def test_roles():
    assert split_dialogue("受访者摘要：经验")[1] != "respondent"
    assert split_dialogue("整理说明：访谈对象")[1] == "notes"
    assert split_dialogue("未知：不确认")[1] == "unknown"
    assert split_dialogue("| D01 | 第1页 | 受访者01 | 短句 | 更长的翻译 | 整理说明 |")[0] == "短句"
    assert is_placeholder("受访者：[细节已隐去]")
    assert not is_placeholder("师从[姓名已隐去]老师。")
    for file in ("提问.mp3", "视频.mp4", "照片.jpg", "访谈提纲.docx", "问卷.csv"):
        assert not is_interview_file(file)


def test_no_unsupported_assignments_or_claims():
    a = AnalysisSegment("s", "访谈", "interview", "v", "访谈.md", "seg", 1, {}, "只在周末排练", "respondent", "ev")
    output = QualitativeOutput(code_definitions=[dict(code_key="time", name="协调时间", definition="调整安排")],
                               assignments=[dict(code_key="time", segment_id="seg", quote="周末排练", rationale="时间")])
    assert ground(output, [a])[0]["evidence_id"] == "ev"
    output.assignments[0].quote = "每天排练"
    with pytest.raises(ValueError):
        ground(output, [a])
    with pytest.raises(ValueError):
        check_claims("本研究已经达到理论饱和")
    check_claims("不能宣称已达到理论饱和。")


def test_validate_graph_and_reverse_links():
    data = Synthesis(axial_codes=[dict(main_category="参与", sub_category="排练", basis="周末", open_code_ids=["C001"])],
                     selective_code=dict(core_category="协调", relationships="暂定联系"),
                     core_findings=[dict(title="排练安排", detail="仅周末", open_code_ids=["C001"])],
                     limitations=["未评估饱和"])
    codes = [dict(code_id="C001", evidence_id="ev_test")]
    result = validate_synthesis(data, codes)
    assert result["core_findings"][0]["evidence_ids"] == ["ev_test"]
    assert result["axial_codes"][0]["evidence_ids"] == ["ev_test"]
    data.core_findings[0].open_code_ids = ["C002"]
    with pytest.raises(ValueError):
        validate_synthesis(data, codes)


@pytest.mark.parametrize("method", ["framework_analysis", "thematic_analysis", PROCEDURAL])
def test_document_analysis_uses_professional_schema(method, monkeypatch, skill_state):
    import json
    from uuid import uuid4
    from app.core.database import SessionLocal
    from app.core.db_models import User, Project, Source, SourcePolicy, SourceVersion, Segment
    from app.modules.qualitative_coding import engine
    from app.modules.m3_analysis_artifacts.service import create_analysis
    from app.schemas.v2 import AnalysisCreateRequest
    from app.core.config import settings

    skill_state.enable("wenye-qualitative-coding", "1.0.0")
    suffix = uuid4().hex[:8]
    title = "原始访谈" + suffix
    version_id = "sv_" + suffix
    seg = "seg_" + suffix
    calls = []

    async def generate(self, *, system, user, **kwargs):
        calls.append(system)
        assert "研究者总结" not in user and "其他版本" not in user
        if len(calls) == 2:
            assert method == PROCEDURAL and "程序化扎根理论综合" in system
            return json.dumps(dict(
                axial_codes=[dict(main_category="参与条件", sub_category="时间安排", basis="周末练习", open_code_ids=["C001"])],
                selective_code=dict(core_category="协调参与", relationships="待验证"),
                core_findings=[dict(title="时间协调", detail="周末集中练习", open_code_ids=["C001"])],
                limitations=["待核验"]))
        assert "SKILL.md" in system and seg in user
        return json.dumps(dict(
            method_orientation="constructivist_grounded_theory" if method == PROCEDURAL else method,
            code_definitions=[dict(code_key="schedule", name="时间安排", definition="安排练习时间")],
            assignments=[dict(code_key="schedule", segment_id=seg, quote="周末排练", rationale="安排在周末")],
            themes=[] if method == PROCEDURAL else [dict(theme_key="time", name="时间协调",
                                                        summary="周末集中练习", supporting_codes=["schedule"])]))

    monkeypatch.setattr(engine.LLMAdapter, "generate", generate)
    monkeypatch.setattr(settings, "external_calls_enabled", True)
    monkeypatch.setattr(settings, "llm_api_key", "test-only")
    with SessionLocal() as db:
        user = User(user_id="u_" + suffix)
        db.add(user)
        db.flush()
        project = Project(project_id="p_" + suffix, name=title, owner_user_id=user.user_id)
        db.add(project)
        db.flush()
        source = Source(source_id="s_" + suffix, project_id=project.project_id, owner_user_id=user.user_id,
                        resource_scope="project", source_type="interview", title=title)
        db.add(source)
        db.flush()
        from app.tools.parsers import parse_document
        from docx import Document
        from io import BytesIO
        document = Document()
        document.add_paragraph("受访者：周末排练")
        stream = BytesIO()
        document.save(stream)
        extension = ".docx" if method == "framework_analysis" else ".md"
        content = stream.getvalue() if extension == ".docx" else "受访者：周末排练".encode()
        parsed = parse_document(title + extension, content)
        for n, version, text in [(1, version_id, parsed.segments[0].text), (2, version_id+"b", "受访者：其他版本")]:
            db.add(SourceVersion(source_version_id=version, source_id=source.source_id, version_number=n,
                                 file_name=title+extension, storage_key="fixture", content_hash="test", process_status="READY"))
            db.flush()
            db.add(Segment(segment_id=seg if n == 1 else seg+"b", source_version_id=version, ordinal=1, original_text=text))
        db.add(Segment(segment_id=seg+"c", source_version_id=version_id, ordinal=2, original_text="研究者总结：提议"))
        db.flush()
        req = AnalysisCreateRequest(analysis_type="qualitative", method=method,
                                    research_question="比较时间安排", source_version_ids=[version_id])
        with pytest.raises(ValueError, match="授权"):
            create_analysis(db, user.user_id, project, req)
        assert not calls
        db.add(SourcePolicy(policy_id="policy_" + suffix, source_id=source.source_id, allow_llm=True, consent_status="granted"))
        db.commit()
        run = create_analysis(db, user.user_id, project, req)
        out = run.output_json
        assert run.review_status == "PENDING" and out["method_key"] == method
        assert out["scope"]["valid_answer_count"] == 1
        assert out["core_findings"][0]["evidence_ids"] == [out["open_codes"][0]["evidence_id"]]
        assert out["skill_output"]["assignments"][0]["evidence"]["content_hash"]
        assert ("selective_code" in out) == (method == PROCEDURAL)
        assert ("framework_matrix" in out) == (method == "framework_analysis")
        assert len(calls) == (2 if method == PROCEDURAL else 1)

        exercise_conversation(db, project, run, user.user_id, monkeypatch, req, seg)


def exercise_conversation(db, project, run, uid, monkeypatch, req, seg):
    import json
    from app.modules.qualitative_coding import conversation as chat
    from app.modules.m3_analysis_artifacts.report import render_analysis
    from app.modules.m3_analysis_artifacts.service import create_analysis
    from app.core.db_models import SourcePolicy
    pid = project.project_id
    plan = chat.turn(db, pid, uid, chat.Turn(message="用扎根理论分析", source_version_ids=run.input_versions))
    sid = plan["session_id"]
    assert plan["messages"][-1]["intent"] == "clarify"
    resolved = chat.turn(db, pid, uid, chat.Turn(message="程序化", session_id=sid))
    assert resolved["messages"][-1]["plan"]["method"] == PROCEDURAL
    assert resolved["messages"][-1]["plan"]["validated"]
    assert resolved["messages"][-1]["plan"]["answers"] == 1
    assert "用扎根理论分析" in resolved["messages"][-1]["plan"]["question"]
    with pytest.raises(ValueError):
        chat.history(db, "other", uid, sid)
    with pytest.raises(ValueError):
        chat.history(db, pid, "other", sid)
    assert chat.history(db, pid, uid)[0]["id"] == sid
    accepted = chat.change(db, pid, uid, run.analysis_run_id, chat.Change(
        action="accept", target="C001", session_id=sid))
    assert accepted.output_json["open_codes"][0]["review_status"] == "ACCEPTED"
    assert run.output_json["open_codes"][0]["review_status"] == "PENDING"
    assert accepted.output_json["coding_version"] == 2
    assert "已确认" in render_analysis(accepted)
    rejected = chat.change(db, pid, uid, accepted.analysis_run_id, chat.Change(
        action="reject", target="C001", reason="引文太短"))
    assert rejected.output_json["needs_integration"]
    assert not rejected.output_json["open_codes"] and not rejected.output_json["core_findings"]
    assert "周末排练" not in render_analysis(rejected)
    from fastapi import HTTPException
    from app.api.routes.v2 import update_analysis_v2
    from app.schemas.v2 import AnalysisUpdateRequest
    from app.modules.m3_analysis_artifacts import center
    with pytest.raises(center.ArtifactCenterError) as denied:
        center.create_from_analysis(db, user_id=uid, project_id=pid, run_id=rejected.analysis_run_id)
    assert denied.value.status_code == 409
    with pytest.raises(HTTPException) as blocked:
        update_analysis_v2(rejected.analysis_run_id, AnalysisUpdateRequest(review_status="APPROVED"), db, uid)
    assert blocked.value.status_code == 409
    if req.method == PROCEDURAL:
        renamed = chat.change(db, pid, uid, accepted.analysis_run_id,
                              chat.Change(action="rename", target="参与条件", value="排练条件"))
        assert "排练条件" in render_analysis(renamed)
        assert "参与条件" in render_analysis(accepted)
        child = chat.change(db, pid, uid, renamed.analysis_run_id,
                            chat.Change(action="rename_sub", target="时间安排", group="排练条件", value="周末练习"))
        assert "周末练习" in child.output_json["axial_codes"][0]["sub_category"]
    calls = []

    async def respond(self, *, system, user, **kwargs):
        calls.append(user)
        if "研究助手" in system:
            return json.dumps({"answer": "可核验安排", "codes": ["C999" if "错误" in user else "C001"]})
        if "程序化扎根理论综合" in system:
            return json.dumps(dict(
                axial_codes=[dict(main_category="参与条件", sub_category="时间安排", basis="练习时间",
                                  open_code_ids=["C001","C002"])],
                selective_code=dict(core_category="协调参与", relationships="待验证"),
                core_findings=[dict(title="时间协调", detail="周末集中练习", open_code_ids=["C002"])],
                limitations=["待核验"]))
        return json.dumps(dict(
            method_orientation="constructivist_grounded_theory" if req.method == PROCEDURAL else req.method,
            code_definitions=[dict(code_key="practice", name="排练活动", definition="集体排练")],
            assignments=[dict(code_key="practice", segment_id=seg, quote="排练", rationale="原文提及排练")],
            themes=[] if req.method == PROCEDURAL else [dict(theme_key="activity", name="活动",
                                                        summary="集中练习", supporting_codes=["practice"])]))
    monkeypatch.setattr(chat.LLMAdapter, "generate", respond)
    def ask(text):
        return chat.turn(db, pid, uid, chat.Turn(session_id=sid, run_id=accepted.analysis_run_id,
                                                message=text))["messages"][-1]
    assert ask("有哪些安排")["codes"] == ["C001"]
    assert ask("依据呢")["codes"] == ["C001"]
    assert "有哪些安排" in calls[-1] and "可核验安排" in calls[-1]
    with pytest.raises(ValueError, match="无法定位"):
        ask("错误引用")
    msg = ask("请补充编码")
    assert msg["plan"]["parent_id"] == accepted.analysis_run_id
    req.parameters = {"interview_plan_id": msg["id"]}
    with pytest.raises(ValueError, match="变化"):
        chat.bind_plan(db, project, uid, req)
    req.research_question = msg["plan"]["question"]
    child = create_analysis(db, uid, project, req)
    assert child.parent_analysis_id == accepted.analysis_run_id
    assert child.output_json["coding_version"] == 3
    assert child.output_json["scope"]["code_count"] == 2
    assert [c["review_status"] for c in child.output_json["open_codes"]] == ["ACCEPTED","PENDING"]
    added = child.output_json["open_codes"][1]
    assert child.output_json["evidence"][0]["quote"][added["quote_start"]:added["quote_end"]] == "排练"
    assert chat.history(db, pid, uid, sid)[-1]["run_id"] == child.analysis_run_id
    db.query(SourcePolicy).filter_by(source_id=run.output_json["open_codes"][0]["source_id"]).one().allow_llm=False
    db.commit()
    with pytest.raises(ValueError, match="授权"):
        ask("再问")


def test_units_preserve_offsets():
    from app.modules.qualitative_coding.interviews import split_units
    text = "周末排练，但是工作日没有空。后来又参加展演。"
    units = split_units(text)
    assert len(units) == 3
    assert all(text[u["start"]:u["end"]] == u["text"] for u in units)


def test_brief_acknowledgements_are_not_valid_answers():
    from uuid import uuid4
    from app.core.database import SessionLocal
    from app.core.db_models import Project, Segment, Source, SourceVersion, User
    from app.tools.interview_analysis import load_interview_corpus

    for text in ("好的好的。", "对对对。", "对。", "嗯嗯", "可以。", "好的，我知道了。"):
        assert is_brief_acknowledgement(text), text
    for text in ("应该可以吧。", "多宣传吧。", "好的，我觉得应该多办展演。", "师从[姓名已隐去]老师。"):
        assert not is_brief_acknowledgement(text), text

    suffix = uuid4().hex[:8]
    with SessionLocal() as db:
        user = User(user_id="u_" + suffix)
        db.add(user)
        db.flush()
        project = Project(project_id="p_" + suffix, name="访谈" + suffix, owner_user_id=user.user_id)
        db.add(project)
        db.flush()
        source = Source(source_id="s_" + suffix, project_id=project.project_id, owner_user_id=user.user_id,
                        resource_scope="project", source_type="interview", title="访谈" + suffix)
        db.add(source)
        db.flush()
        version = SourceVersion(source_version_id="sv_" + suffix, source_id=source.source_id, version_number=1,
                                file_name="访谈.md", storage_key="fixture", content_hash="test", process_status="READY")
        db.add(version)
        db.flush()
        for ordinal, text in enumerate(("| D001 | 受访者01 | 好的好的。 |",
                                        "| D002 | 受访者01 | 我们每年都进校园教学。 |",
                                        "| D003 | 受访者01 | 对对对。 |"), 1):
            db.add(Segment(segment_id=f"seg_{suffix}_{ordinal}", source_version_id=version.source_version_id,
                           ordinal=ordinal, original_text=text))
        db.flush()
        corpus = load_interview_corpus(db, user_id=user.user_id, project_id=project.project_id,
                                       version_ids=[version.source_version_id], interview_only=True)
        assert [s.speaker for s in corpus.segments] == ["filler", "respondent", "filler"]
        assert corpus.scope["speaker_counts"]["respondent"] == 1
        assert corpus.scope["speaker_counts"]["filler"] == 2


def test_uncovered_message_names_missing_answer():
    answer = AnalysisSegment("s", "访谈", "interview", "v", "访谈.md", "seg", 1,
                             {"row_id": "D002"}, "应该多办展演活动", "respondent", "ev")
    message = uncovered_message([answer])
    assert "有 1 条有效回答未精读" in message
    assert "访谈.md D002" in message and "应该多办展演活动" in message
