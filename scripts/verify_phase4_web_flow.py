"""阶段四最终闭环：真实网页操作验证完整流程与刷新持久化。

流程：选择资料 → AI 生成编码 → 服务端自动保存 → 人工审核 → 主题综合/审核
→ 导出报告 → 刷新页面确认数据保留。

脚本仅新增一个验收项目与资料（不删除既有数据），临时启用质性编码 Skill
并在 finally 精确还原；真实模型调用 2 份访谈、受预算约束。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright
from sqlalchemy import select

from app.core.database import SessionLocal
from app.core.db_models import (
    Project, Source, SourcePolicy, SourceVersion, Transcript, TranscriptSegment, User,
)
from app.modules.qualitative_coding import service as qc_service
from app.skills.registry import list_versions, restore_status_snapshot, set_status, status_snapshot

BASE = "http://127.0.0.1:8000/"
OUT = ROOT / "storage/_shots/phase4"
INTERVIEW_DIR = ROOT / "resources/cases/baijiezhiyi/interviews/restricted/TP10_小金口麒麟舞"
SKILL_ID = "wenye-qualitative-coding"
PROJECT_NAME = "阶段四网页全流程验收"


def _parse_full(path: Path) -> list[str]:
    texts: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"\|\s*(D\d{3})\s*\|[^|]*\|([^|]*)\|([^|]*)\|", line)
        if match and "受访者" in match.group(2):
            text = match.group(3).strip()
            if text and text != "—":
                texts.append(text)
    return texts


def _seed(db) -> dict:
    uid = "dev-user"
    if db.get(User, uid) is None:
        db.add(User(user_id=uid, display_name="开发身份", role="user"))
        db.flush()
    project = db.scalar(select(Project).where(Project.name == PROJECT_NAME, Project.owner_user_id == uid))
    if project is None:
        project = Project(project_id=f"prj_web_{uuid4().hex[:8]}", name=PROJECT_NAME,
                          topic="小金口麒麟舞", owner_user_id=uid)
        db.add(project)
        db.flush()
    created: list[str] = []
    for number in (1, 2):
        file_name = f"TP10-F0{number}_脱敏访谈.md"
        existing = db.scalar(
            select(SourceVersion).join(Source).where(
                Source.project_id == project.project_id, SourceVersion.file_name == file_name
            )
        )
        if existing is not None:
            created.append(existing.source_version_id)
            continue
        texts = _parse_full(INTERVIEW_DIR / file_name)
        source_id, svid = f"src_{uuid4().hex[:10]}", f"sv_{uuid4().hex[:10]}"
        db.add(Source(source_id=source_id, resource_scope="project", owner_user_id=uid,
                      project_id=project.project_id, source_type="interview", title=f"F0{number} 麒麟舞访谈"))
        db.add(SourceVersion(source_version_id=svid, source_id=source_id, version_number=1,
                             file_name=file_name, storage_key="", content_hash="web",
                             process_status="READY"))
        db.add(SourcePolicy(policy_id=f"pol_{uuid4().hex[:10]}", source_id=source_id,
                            consent_status="granted", allow_cloud=False,
                            allow_llm=True, allow_display=True))
        db.flush()
        transcript = Transcript(
            transcript_id=f"tr_{uuid4().hex[:10]}", project_id=project.project_id,
            source_version_id=svid, transcript_kind="manual_revision", version_number=1,
            provider="tencent", review_status="APPROVED", char_count=sum(len(t) for t in texts),
        )
        db.add(transcript)
        db.flush()
        for index, text in enumerate(texts, 1):
            db.add(TranscriptSegment(
                segment_id=f"tseg_{uuid4().hex[:10]}", transcript_id=transcript.transcript_id,
                ordinal=index, start_ms=(index - 1) * 10000, end_ms=index * 10000,
                speaker_label="受访者", text=text,
            ))
        created.append(svid)
    db.commit()
    return {"project_id": project.project_id, "svids": created}


def _enable(db) -> tuple[dict, str]:
    snapshot = status_snapshot(db, skill_ids=[SKILL_ID])
    record = next((r for r in list_versions(db, SKILL_ID) if r.version == "1.0.0"), None)
    if record is None:
        raise RuntimeError("wenye-qualitative-coding 1.0.0 未登记")
    set_status(db, record.skill_version_id, "enabled", reviewer="phase4_web_flow")
    db.commit()
    return snapshot, record.skill_version_id


def _click_text(page, text: str, *, timeout: int = 10000, exact: bool = False) -> bool:
    try:
        page.get_by_text(text, exact=exact).first.click(timeout=timeout)
        page.wait_for_timeout(400)
        return True
    except Exception:  # noqa: BLE001
        return False


def _select_project(page, name: str) -> bool:
    try:
        page.locator(".project-select").click(timeout=8000)
        page.get_by_text(name, exact=True).last.click(timeout=8000)
        page.wait_for_timeout(1200)
        return True
    except Exception:  # noqa: BLE001
        return False


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    db = SessionLocal()
    snapshot = None
    try:
        ctx = _seed(db)
        snapshot, _ = _enable(db)
        print("[setup] 网页验收项目", ctx["project_id"], "资料", ctx["svids"])
        problems: list[str] = []
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome", headless=True, args=["--force-device-scale-factor=1"])
            context = browser.new_context(
                viewport={"width": 1600, "height": 1100}, locale="zh-CN",
                extra_http_headers={"X-User-Id": "dev-user"},
                accept_downloads=True,
            )
            page = context.new_page()
            page.set_default_timeout(30000)
            errors: list[str] = []
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("request", lambda req: print("[req]", req.method, req.url, req.post_data)
                    if req.method == "POST" and "coding-sessions" in req.url else None)
            page.on("response", lambda resp: print("[resp]", resp.status, resp.url, resp.text()[:300])
                    if resp.status >= 400 and "coding-sessions" in resp.url else None)

            page.goto(BASE, wait_until="networkidle", timeout=30000)
            page.wait_for_timeout(1200)
            if not _select_project(page, PROJECT_NAME):
                problems.append("未能选择验收项目")
            if not _click_text(page, "研究分析"):
                problems.append("未能进入研究分析")
            if not _click_text(page, "进入专业编码工作台（主题分析 / 扎根 / 框架）"):
                problems.append("未能打开专业编码工作台")

            # 选择资料：el-select 多选。
            try:
                page.locator(".qc-source-select").click(timeout=8000)
                page.get_by_text("TP10-F01_脱敏访谈.md", exact=False).last.click(timeout=8000)
                page.get_by_text("TP10-F02_脱敏访谈.md", exact=False).last.click(timeout=8000)
                page.keyboard.press("Escape")
            except Exception as exc:  # noqa: BLE001
                problems.append(f"资料选择失败：{exc}")
            page.locator(".qc-text-input").last.fill("麒麟舞传承中的师徒关系与社区认同")
            page.screenshot(path=str(OUT / "05-网页验收-选资料.png"), full_page=False)

            if not _click_text(page, "新建会话"):
                problems.append("未能新建会话")
            page.wait_for_timeout(800)
            # 真实模型生成（最多 30 次调用，逐窗 + 综合）。
            try:
                page.get_by_text("AI 生成编码", exact=True).first.click(timeout=12000)
                page.wait_for_function(
                    "() => document.querySelectorAll('.qc-entry').length > 0",
                    timeout=180000,
                )
                page.wait_for_timeout(1000)
            except Exception as exc:  # noqa: BLE001
                problems.append(f"AI 生成超时/失败：{exc}")
            entry_count = page.locator(".qc-entry").count()
            theme_count = page.locator(".qc-theme").count()
            print(f"[page] 生成后编码 {entry_count} 条 / 主题 {theme_count} 个")
            if entry_count == 0:
                problems.append("页面未显示自动保存的待审核编码")
            page.screenshot(path=str(OUT / "06-网页验收-生成落库.png"), full_page=False)

            # 人工审核：逐条接受所有已定位编码，再审核第一个主题。
            for button in page.locator(".qc-entry .qc-action.accept").all():
                try:
                    button.click(timeout=3000)
                    page.wait_for_timeout(250)
                except Exception:  # noqa: BLE001
                    break
            if theme_count:
                # 只通过页面点击「支撑证据复核通过」的主题；其余主题被拒绝审核是预期行为。
                sid = page.evaluate(
                    "() => { const k = Object.keys(localStorage).find(x => x.startsWith('wenye_qc_session_'));"
                    " return k ? localStorage.getItem(k) : '' }"
                )
                db.expire_all()
                session_obj = qc_service.get_session(db, sid, "dev-user")
                valid_keys = [
                    t["theme_key"] for t in qc_service.list_themes(db, sid, "dev-user")
                    if not qc_service.theme_evidence_issues(db, t, session_obj)
                ]
                print("[page] 支撑证据复核通过的主题：", valid_keys)
                clicked = False
                for key in valid_keys:
                    try:
                        page.locator(".qc-theme", has_text=key).locator(".qc-action.accept").first.click(timeout=5000)
                        page.wait_for_timeout(500)
                        clicked = True
                        break
                    except Exception:  # noqa: BLE001
                        continue
                if valid_keys and not clicked:
                    problems.append("有效主题未能在页面完成审核")
            page.screenshot(path=str(OUT / "07-网页验收-人工审核.png"), full_page=False)

            accepted = page.locator(".qc-entry.accepted").count()
            if entry_count and accepted == 0:
                problems.append("人工接受未生效")
            print(f"[page] 已接受编码 {accepted} 条")

            # 导出报告。
            download_path = OUT / "08-网页验收-质性分析报告.md"
            try:
                with page.expect_download(timeout=20000) as download_info:
                    page.get_by_text("导出报告", exact=True).first.click(timeout=8000)
                download_info.value.save_as(str(download_path))
                text = download_path.read_text(encoding="utf-8")
                if "质性分析报告" not in text:
                    problems.append("导出文件内容不完整")
            except Exception as exc:  # noqa: BLE001
                problems.append(f"导出失败：{exc}")

            # 刷新：会话从 localStorage 恢复，数据应来自服务端。
            page.reload(wait_until="networkidle", timeout=30000)
            page.wait_for_timeout(1200)
            _select_project(page, PROJECT_NAME)
            _click_text(page, "研究分析")
            _click_text(page, "进入专业编码工作台（主题分析 / 扎根 / 框架）")
            page.wait_for_timeout(1500)
            refreshed_entries = page.locator(".qc-entry").count()
            refreshed_themes = page.locator(".qc-theme").count()
            refreshed_accepted = page.locator(".qc-entry.accepted").count()
            print(f"[page] 刷新后编码 {refreshed_entries} / 主题 {refreshed_themes} / 已接受 {refreshed_accepted}")
            if refreshed_entries != entry_count or refreshed_themes != theme_count or refreshed_accepted != accepted:
                problems.append("刷新后数据未完整保留")
            page.screenshot(path=str(OUT / "09-网页验收-刷新保留.png"), full_page=False)

            # 浏览器的 favicon 404 只报通用文案（URL 不出现在 message 中），单独排除。
            real_errors = [
                e for e in errors
                if "favicon" not in e.lower() and "404 (Not Found)" not in e
            ]
            if real_errors:
                problems.append(f"控制台错误：{real_errors[:3]}")
            print("[page] 控制台错误（排除 favicon）：", real_errors or "0")
            browser.close()

        print("\n=== 网页全流程验收 ===")
        print("问题:", problems if problems else "无")
        return 0 if not problems else 2
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        print("网页验收异常：", type(exc).__name__, str(exc)[:500])
        return 1
    finally:
        if snapshot is not None:
            restore_status_snapshot(db, snapshot)
        db.commit()
        print("[cleanup] Skill 启用状态已还原")
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
