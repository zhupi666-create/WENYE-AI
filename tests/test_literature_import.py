"""阶段二验收：文献题录导入（解析 / 去重 / 全文配对 / 人工核验）。

只用用户合法导入的本地文件样本；真实 CNKI 导出文件存在时一并验证，
缺失时跳过并明确标注，不伪造「真实资料已验收」的结论。
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.core.db_models import (
    LiteratureImportBatch,
    LiteratureRecord,
    Project,
    Source,
    SourceVersion,
    User,
)
from app.main import app
from app.modules.m0_literature.matching import (
    build_dedupe_key,
    dice_similarity,
    match_fulltext,
    normalize_text,
    score_fulltext_match,
)
from app.modules.m0_literature.parsers import detect_format, parse_records
from app.modules.m0_literature.service import (
    LiteratureError,
    confirm_import,
    delete_record,
    list_records,
    match_fulltext as match_project_fulltext,
    preview_import,
    update_record,
)

client = TestClient(app)

REAL_CNKI_FILE = (
    Path(__file__).resolve().parents[2] / "第二阶段人工准备资料清单/题录对应论文PDF/CNKI-20261212195355895.txt"
)

RIS_SAMPLE = """TY  - JOUR
TI  - 田野调查的方法论反思
AU  - 张三
AU  - 李四
PY  - 2020
JO  - 社会学研究
VL  - 35
IS  - 2
SP  - 10
EP  - 25
DO  - 10.19999/demo.2020.001
KW  - 田野调查;方法论
ER  -\x20

TY  - JOUR
TI  - 社区参与与非遗保护
AU  - 王小明
PY  - 2019
JO  - 民俗研究
DO  - 10.19999/demo.2019.002
ER  -\x20
"""

BIBTEX_SAMPLE = """@article{demo2021,
  author = {王五 and 赵六},
  title = {非物质文化遗产的社区传承},
  journal = {民俗研究},
  year = {2021},
  volume = {40},
  number = {3},
  pages = {55--70},
  doi = {10.19999/demo.2021.002}
}
"""

ENW_SAMPLE = """%0 Journal Article
%A 陈七
%T 村落记忆的保存与再生产
%J 民族研究
%D 2019
%V 12
%N 4
%P 30-44
%K 村落;记忆

%0 Journal Article
%A 刘八
%T 访谈中的信任建立
%J 社会学评论
%D 2022
"""

CSV_SAMPLE = """题名,作者,年份,文献来源,DOI,关键词
测试文献一,张三;李四,2018,社会,10.1000/demo.2018.003,关键词一;关键词二
测试文献二,周九,2017,开放时代,10.1000/demo.2017.004,基层治理
"""


class Workspace:
    def __init__(self, user_id: str, project_id: str) -> None:
        self.user_id = user_id
        self.project_id = project_id


@pytest.fixture()
def workspace():
    suffix = uuid4().hex[:8]
    user_id = f"u_lit_{suffix}"
    project_id = f"prj_lit_{suffix}"
    with SessionLocal() as db:
        db.add(User(user_id=user_id, email=f"{user_id}@example.com"))
        db.flush()
        db.add(Project(project_id=project_id, name="文献导入测试项目", owner_user_id=user_id, topic="非遗传承"))
        db.commit()

    yield Workspace(user_id=user_id, project_id=project_id)

    with SessionLocal() as db:
        batches = [
            item.batch_id
            for item in db.query(LiteratureImportBatch).filter(LiteratureImportBatch.project_id == project_id).all()
        ]
        if batches:
            db.query(LiteratureRecord).filter(LiteratureRecord.batch_id.in_(batches)).delete(synchronize_session=False)
            db.query(LiteratureImportBatch).filter(LiteratureImportBatch.batch_id.in_(batches)).delete(synchronize_session=False)
        # 先按项目清理资料版本与资料，避免外键挡住项目删除。
        source_ids = [
            item.source_id
            for item in db.query(Source).filter(Source.project_id == project_id).all()
        ]
        if source_ids:
            db.query(SourceVersion).filter(SourceVersion.source_id.in_(source_ids)).delete(synchronize_session=False)
            db.query(Source).filter(Source.source_id.in_(source_ids)).delete(synchronize_session=False)
        db.query(Project).filter(Project.project_id == project_id).delete()
        db.query(User).filter(User.user_id == user_id).delete()
        db.commit()


# ---------------------------------------------------------------- 解析层


def test_detects_all_supported_formats() -> None:
    assert detect_format(RIS_SAMPLE) == "ris"
    assert detect_format(BIBTEX_SAMPLE, "x.bib") == "bibtex"
    assert detect_format(ENW_SAMPLE) == "enw"
    assert detect_format(CSV_SAMPLE, "x.csv") == "csv"
    assert detect_format("SrcDatabase-来源库: 期刊\nTitle-题名: 某文\n") == "cnki"


def test_parse_ris_keeps_authors_and_doi() -> None:
    result = parse_records(RIS_SAMPLE.encode("utf-8"), "demo.ris")
    assert len(result.records) == 2
    first = result.records[0].as_dict()
    assert first["title"] == "田野调查的方法论反思"
    assert first["authors"] == ["张三", "李四"]
    assert first["year"] == 2020
    assert first["pages"] == "10-25"
    assert first["doi"] == "10.19999/demo.2020.001"
    assert first["problems"] == []


def test_parse_bibtex_handles_and_joined_authors() -> None:
    result = parse_records(BIBTEX_SAMPLE.encode("utf-8"), "demo.bib")
    assert len(result.records) == 1
    record = result.records[0].as_dict()
    assert record["title"] == "非物质文化遗产的社区传承"
    assert record["authors"] == ["王五", "赵六"]
    assert record["pages"] == "55-70"
    assert record["publication_type"] == "期刊论文"


def test_parse_endnote_splits_records_by_blank_line() -> None:
    result = parse_records(ENW_SAMPLE.encode("utf-8"), "demo.enw")
    assert len(result.records) == 2
    assert result.records[0].as_dict()["authors"] == ["陈七"]
    assert result.records[1].as_dict()["year"] == 2022


def test_parse_csv_maps_chinese_headers() -> None:
    result = parse_records(CSV_SAMPLE.encode("utf-8"), "demo.csv")
    assert len(result.records) == 2
    first = result.records[0].as_dict()
    assert first["title"] == "测试文献一"
    assert first["authors"] == ["张三", "李四"]
    assert first["year"] == 2018


def test_parse_marks_missing_title_as_problem() -> None:
    result = parse_records(b"TY  - JOUR\nAU  - \xe6\x9f\x90\xe4\xba\xba\nER  - \n", "bad.ris")
    assert result.records[0].problems, "缺题名必须被标记，而不是被静默接受"


def test_gbk_encoded_file_is_decoded() -> None:
    text = "题名,作者,年份\n编码测试,张三,2020\n"
    result = parse_records(text.encode("gb18030"), "gbk.csv")
    assert result.records[0].as_dict()["title"] == "编码测试"
    assert any("GB18030" in item for item in result.warnings)


def test_real_cnki_file_if_available() -> None:
    if not REAL_CNKI_FILE.is_file():
        pytest.skip("真实 CNKI 导出文件不在本机，跳过真实资料解析验证（不得据此宣称已验收）")
    result = parse_records(REAL_CNKI_FILE.read_bytes(), REAL_CNKI_FILE.name)
    assert result.detected_format == "cnki"
    assert len(result.records) == 6
    titles = [item.as_dict()["title"] for item in result.records]
    assert "将心比心：论中国社会学的田野调查" in titles
    assert all(not item.problems for item in result.records)
    comma_split = [item for item in result.records if item.as_dict()["authors"] == ["马翀炜", "张帆"]]
    assert comma_split, "CNKI 用逗号分隔作者，应拆为两位作者"


# ---------------------------------------------------------------- 归一化与配对


def test_normalize_removes_punctuation_and_width() -> None:
    assert normalize_text("将心比心：论中国社会学的田野调查") == normalize_text("将心比心: 论中国社会学的田野调查")
    assert normalize_text("ＡＢＣ　１２３") == "abc123"


def test_dedupe_prefers_doi_then_title_year() -> None:
    assert build_dedupe_key("任意", 2020, ["张三"], "10.1/ABC").key == "doi:10.1/abc"
    assert build_dedupe_key("某题名", 2020, ["张三"], "").basis == "title_year"
    assert build_dedupe_key("某题名", None, ["张三"], "").basis == "title_author"


def test_fulltext_score_prefers_exact_title() -> None:
    score, _ = score_fulltext_match("将心比心：论中国社会学的田野调查", ["周飞舟"], "将心比心：论中国社会学的田野调查_周飞舟.pdf")
    assert score >= 90
    low, _ = score_fulltext_match("将心比心：论中国社会学的田野调查", ["周飞舟"], "完全无关的文件名.pdf")
    assert low < 40


def test_match_fulltext_returns_best_candidate_only() -> None:
    candidates = match_fulltext(
        [("r1", "村落记忆的保存", ["陈七"])],
        ["村落记忆的保存_陈七.pdf", "村落记忆的保存_陈七_修订版.pdf"],
    )
    assert len(candidates) == 1
    assert candidates[0].record_id == "r1"


def test_dice_similarity_bounds() -> None:
    assert dice_similarity("abc", "abc") == 1.0
    assert dice_similarity("", "abc") == 0.0
    assert 0 < dice_similarity("田野调查", "田野调查研究") < 1


# ---------------------------------------------------------------- 服务流程


def test_preview_detects_duplicates_within_batch(workspace: Workspace) -> None:
    duplicated = RIS_SAMPLE + RIS_SAMPLE.split("ER  - ")[0] + "ER  - \n"
    with SessionLocal() as db:
        result = preview_import(
            db,
            project_id=workspace.project_id,
            user_id=workspace.user_id,
            file_name="dup.ris",
            raw=duplicated.encode("utf-8"),
        )
    assert result["duplicate_count"] >= 1
    assert result["batch"]["status"] == "PARSED"


def test_confirm_then_list_excludes_duplicates(workspace: Workspace) -> None:
    raw = RIS_SAMPLE + "\n" + RIS_SAMPLE.split("ER  - ")[0] + "ER  - \n"
    with SessionLocal() as db:
        preview = preview_import(
            db,
            project_id=workspace.project_id,
            user_id=workspace.user_id,
            file_name="dup2.ris",
            raw=raw.encode("utf-8"),
        )
        confirm = confirm_import(db, batch_id=preview["batch"]["batch_id"], user_id=workspace.user_id)
        assert confirm["status"] == "CONFIRMED"
        listing = list_records(db, project_id=workspace.project_id, user_id=workspace.user_id)
        assert listing["total"] == len(listing["items"])
        assert all(item["duplicate_of"] is None for item in listing["items"])
        assert listing["counts"]["metadata_only"] >= 2


def test_manually_verified_requires_note(workspace: Workspace) -> None:
    with SessionLocal() as db:
        preview = preview_import(
            db,
            project_id=workspace.project_id,
            user_id=workspace.user_id,
            file_name="note.ris",
            raw=RIS_SAMPLE.encode("utf-8"),
        )
        confirm_import(db, batch_id=preview["batch"]["batch_id"], user_id=workspace.user_id)
        record_id = preview["items"][0]["record_id"]
        with pytest.raises(LiteratureError) as excinfo:
            update_record(db, record_id=record_id, user_id=workspace.user_id, payload={"verification_level": "manually_verified"})
        assert excinfo.value.code == "LITERATURE_NOTE_REQUIRED"

        updated = update_record(
            db,
            record_id=record_id,
            user_id=workspace.user_id,
            payload={"verification_level": "manually_verified", "review_note": "已对照 PDF 首页核对题名、作者与年份"},
        )
        assert updated["verification_level"] == "manually_verified"


def _seed_fulltext_source(db, workspace: Workspace, suffix: str, file_name: str) -> tuple[str, str]:
    source_id = f"sclit_{suffix}"
    version_id = f"svlit_{suffix}"
    db.add(
        Source(
            source_id=source_id,
            resource_scope="project",
            owner_user_id=workspace.user_id,
            project_id=workspace.project_id,
            source_type="literature",
            title=file_name,
        )
    )
    db.flush()
    db.add(
        SourceVersion(
            source_version_id=version_id,
            source_id=source_id,
            file_name=file_name,
            storage_key=f"storage/{file_name}",
            content_hash=f"hash_{suffix}",
        )
    )
    db.flush()
    return source_id, version_id


def test_match_fulltext_upgrades_to_fulltext_imported(workspace: Workspace) -> None:
    suffix = uuid4().hex[:6]
    with SessionLocal() as db:
        preview = preview_import(
            db,
            project_id=workspace.project_id,
            user_id=workspace.user_id,
            file_name="match.ris",
            raw=RIS_SAMPLE.encode("utf-8"),
        )
        confirm_import(db, batch_id=preview["batch"]["batch_id"], user_id=workspace.user_id)
        _seed_fulltext_source(db, workspace, suffix, "田野调查的方法论反思_张三.pdf")
        db.commit()

        result = match_project_fulltext(db, project_id=workspace.project_id, user_id=workspace.user_id)
        assert result["matched"] >= 1
        listing = list_records(db, project_id=workspace.project_id, user_id=workspace.user_id)
        matched = [item for item in listing["items"] if item["fulltext_status"] == "MATCHED"]
        assert matched, "标题与文件名一致时应自动配对"
        assert matched[0]["verification_level"] == "fulltext_imported"


def test_delete_record_is_soft_delete(workspace: Workspace) -> None:
    with SessionLocal() as db:
        preview = preview_import(
            db,
            project_id=workspace.project_id,
            user_id=workspace.user_id,
            file_name="del.ris",
            raw=RIS_SAMPLE.encode("utf-8"),
        )
        confirm_import(db, batch_id=preview["batch"]["batch_id"], user_id=workspace.user_id)
        record_id = preview["items"][0]["record_id"]
        delete_record(db, record_id=record_id, user_id=workspace.user_id)
        listing = list_records(db, project_id=workspace.project_id, user_id=workspace.user_id)
        assert record_id not in {item["record_id"] for item in listing["items"]}
        row = db.get(LiteratureRecord, record_id)
        assert row is not None and row.deleted_at is not None


# ---------------------------------------------------------------- 接口层


def test_api_import_preview_and_confirm(workspace: Workspace) -> None:
    headers = {"X-User-Id": workspace.user_id}
    response = client.post(
        f"/api/v1/projects/{workspace.project_id}/literature/imports",
        files={"file": ("demo.ris", RIS_SAMPLE.encode("utf-8"), "text/plain")},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["batch"]["detected_format"] == "ris"
    assert len(body["items"]) == 2

    batch_id = body["batch"]["batch_id"]
    confirm = client.post(
        f"/api/v1/projects/{workspace.project_id}/literature/imports/{batch_id}/confirm",
        json={},
        headers=headers,
    )
    assert confirm.status_code == 200, confirm.text
    assert confirm.json()["status"] == "CONFIRMED"

    listing = client.get(
        f"/api/v1/projects/{workspace.project_id}/literature", headers=headers
    )
    assert listing.status_code == 200
    assert listing.json()["total"] == 2


def test_api_rejects_other_users_project(workspace: Workspace) -> None:
    response = client.get(
        f"/api/v1/projects/{workspace.project_id}/literature",
        headers={"X-User-Id": "someone-else"},
    )
    assert response.status_code == 404


def test_api_confirm_unknown_batch_returns_404(workspace: Workspace) -> None:
    response = client.post(
        f"/api/v1/projects/{workspace.project_id}/literature/imports/litb_missing/confirm",
        json={},
        headers={"X-User-Id": workspace.user_id},
    )
    assert response.status_code == 404
