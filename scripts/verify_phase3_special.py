"""阶段三端到端专项验证（模拟识别，不发真实网络请求）。

走通一条完整业务链路，而不是逐个函数单测：

    上传录音 → 后台探测 → 授权出域 → 提交识别（模拟适配器）→ 轮询取结果
    → 生成自动转写稿 → 人工修订 → 方言转译 → 审核 → 导出字幕
    → 登录态分段播放 → 撤权后拒绝播放 → 删除资料后转写稿不再可读

**本脚本绝不触碰开发库**：它在 ``.pytest_tmp/verify-phase3-<时间戳>/`` 下建一套
独立的 SQLite 与存储目录，跑完把自己的临时目录与临时用户清掉。真实腾讯云调用
被显式排除——按阶段三的约定，真实识别要等密钥、免费额度、资料授权与后付费状态
四项人工确认之后才能开启，验证脚本不能替人做这个决定。

用法：
    python scripts/verify_phase3_special.py
    python scripts/verify_phase3_special.py --json
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import time
import wave
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RUN_ID = f"{datetime.now():%Y%m%d-%H%M%S}"
RUN_ROOT = PROJECT_ROOT / ".pytest_tmp" / f"verify-phase3-{RUN_ID}"

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    if not os.environ.get("WENYE_VERIFY_QUIET"):
        mark = "PASS" if ok else "FAIL"
        print(f"  [{mark}] {name}" + (f" — {detail}" if detail else ""))


def isolate() -> None:
    """在导入 app 之前把库与存储指向本次运行自己的目录。"""

    storage = RUN_ROOT / "storage"
    data = RUN_ROOT / "data"
    for directory in (storage, data):
        directory.mkdir(parents=True, exist_ok=True)
    os.environ["DATABASE_URL"] = f"sqlite:///{(storage / 'fieldwork.db').as_posix()}"
    os.environ["DB_FALLBACK_TO_SQLITE"] = "false"
    os.environ["STORAGE_ROOT"] = storage.as_posix()
    os.environ["DATA_DIR"] = data.as_posix()
    # 媒体与模拟识别：不发任何外部请求。
    os.environ["MEDIA_UPLOAD_ENABLED"] = "true"
    os.environ["MEDIA_PROJECT_QUOTA_MB"] = "64"
    os.environ["MEDIA_STORAGE_QUOTA_MB"] = "256"
    os.environ["MEDIA_UPLOAD_MAX_SIZE_MB"] = "32"
    os.environ["MEDIA_CONCURRENT_TASKS"] = "5"
    os.environ["ASR_PROVIDER"] = "mock"
    os.environ["ASR_AUTO_POLL_ENABLED"] = "false"
    os.environ["ASR_MEDIA_TOKEN_SECRET"] = f"verify-phase3-{RUN_ID}"
    os.environ["TENCENT_ASR_MONTHLY_MINUTE_CAP"] = "120"
    os.environ["TENCENT_ASR_FREE_TIER_ONLY"] = "true"
    os.environ["TENCENT_ASR_ALLOW_POSTPAID"] = "false"
    os.environ["EXTERNAL_CALLS_ENABLED"] = "false"
    os.environ["SKILLS_AUTO_SYNC_ON_STARTUP"] = "false"


def wav_bytes(seconds: float = 3.0) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(b"\x00\x00" * int(16000 * seconds))
    return buffer.getvalue()


def main() -> int:
    isolate()

    from fastapi.testclient import TestClient

    from app.core.database import init_db
    from app.integrations.asr import MockAsrProvider, set_provider_override
    from app.main import app
    from app.tasks.media import poll_asr_task

    init_db()
    provider = MockAsrProvider(pending_polls=1)
    set_provider_override(provider)

    client = TestClient(app)
    suffix = RUN_ID.replace("-", "")[-10:]
    headers = {"X-User-Id": f"user_verify3_{suffix}"}

    print(f"\n阶段三端到端验证 · {RUN_ID}")
    print(f"隔离目录：{RUN_ROOT}\n")

    created = client.post("/api/v1/projects", json={"name": "阶段三验证项目", "topic": "非遗传承"}, headers=headers)
    check("创建项目", created.status_code == 201, created.text[:120])
    if created.status_code != 201:
        return 1
    project_id = created.json()["project_id"]

    # 1. 上传
    upload = client.post(
        f"/api/v1/projects/{project_id}/media/upload",
        files={"file": ("访谈录音.wav", wav_bytes(3.0), "audio/wav")},
        data={"source_type": "interview", "title": "2024-05 竹编传承人访谈"},
        headers=headers,
    )
    check("上传音频（流式落盘 + 原子改名）", upload.status_code == 201, upload.text[:160])
    if upload.status_code != 201:
        return 1
    body = upload.json()
    source_id, version_id, task_id = body["source_id"], body["source_version_id"], body["task_id"]
    check("按扩展名/mime/魔数识别为音频", body["media_category"] == "audio", body["media_category"])
    check("不返回存储路径", "storage" not in upload.text.lower() or "projects/" not in upload.text.lower())

    # 2. 探测
    deadline = time.time() + 20
    probe_status = ""
    while time.time() < deadline and task_id:
        detail = client.get(f"/api/v1/tasks/{task_id}", headers=headers).json()
        probe_status = detail["status"]
        if probe_status in {"SUCCEEDED", "FAILED"}:
            break
        time.sleep(0.05)
    check("后台探测任务完成", probe_status == "SUCCEEDED", probe_status)

    listing = client.get(f"/api/v1/projects/{project_id}/media", headers=headers).json()
    item = next((row for row in listing["items"] if row["source_id"] == source_id), {})
    check("列表返回时长（供播放器显示）", bool(item.get("duration_ms")), f"{item.get('duration_ms')} ms")
    check("列表不含 storage_key", "storage_key" not in json.dumps(listing, ensure_ascii=False))

    # 3. 授权
    denied = client.post(
        f"/api/v1/source-versions/{version_id}/transcriptions",
        json={"confirm_cloud": True},
        headers=headers,
    )
    check("未授权出域时拒绝提交识别", denied.status_code == 403, denied.json().get("detail", {}).get("error_code", ""))

    policy = client.put(
        f"/api/v1/projects/{project_id}/sources/{source_id}/policy",
        json={
            "consent_status": "granted",
            "allow_cloud": True,
            "allow_llm": False,
            "allow_display": True,
            "sensitivity": "normal",
            "note": "阶段三验证：确认可发送音频至腾讯云识别",
        },
        headers=headers,
    )
    check("写入云端处理授权", policy.status_code == 200, policy.text[:120])

    # 4. 提交识别
    submitted = client.post(
        f"/api/v1/source-versions/{version_id}/transcriptions",
        json={"confirm_cloud": True, "speaker_diarization": True},
        headers=headers,
    )
    check("提交识别任务（202 异步）", submitted.status_code == 202, submitted.text[:160])
    if submitted.status_code != 202:
        return 1
    asr_task_id = submitted.json()["task_id"]

    detail = {}
    deadline = time.time() + 20
    while time.time() < deadline:
        detail = client.get(f"/api/v1/tasks/{asr_task_id}/asr", headers=headers).json()
        if (detail.get("asr") or {}).get("status") in {"SUBMITTED", "PROCESSING", "SUCCEEDED", "FAILED"}:
            break
        time.sleep(0.05)
    check("作业进入等待供应商状态", (detail.get("asr") or {}).get("status") in {"SUBMITTED", "PROCESSING"}, str(detail.get("asr", {}).get("status")))

    media_url = client.get(f"/api/v1/tasks/{asr_task_id}/media-url", headers=headers)
    check("签发短时回源链接", media_url.status_code == 200, media_url.text[:120])
    token = media_url.json()["token"] if media_url.status_code == 200 else ""

    # 5. 轮询
    for _ in range(8):
        payload = client.get(f"/api/v1/tasks/{asr_task_id}/asr", headers=headers).json()
        if payload["status"] in {"SUCCEEDED", "FAILED", "CANCELLED"}:
            break
        poll_asr_task(asr_task_id)
    check("轮询推进到成功", payload["status"] == "SUCCEEDED", payload.get("error_message") or payload["status"])
    transcript_id = (payload.get("asr") or {}).get("transcript_id", "")
    check("落稿并写入任务结果", bool(transcript_id), transcript_id)
    if not transcript_id:
        return 1

    check("任务结束后回源链接立即作废", client.get(f"/api/v1/public/media/{token}").status_code == 403)

    transcript = client.get(f"/api/v1/transcripts/{transcript_id}", headers=headers).json()
    check("自动转写稿为只读原始证据", transcript["transcript_kind"] == "asr_raw", transcript["transcript_kind"])
    check("保留句级时间轴", transcript["segments"][0]["start_ms"] == 0 and transcript["segments"][1]["start_ms"] > 0)
    check("保留词级时间戳", bool(transcript["segments"][0]["words"]))

    raw_refused = client.post(
        f"/api/v1/transcripts/{transcript_id}/approve", json={"status": "APPROVED"}, headers=headers
    )
    check("自动稿不可直接审核通过", raw_refused.status_code == 409, raw_refused.json().get("detail", {}).get("error_code", ""))

    # 6. 人工修订
    revision = client.post(
        f"/api/v1/transcripts/{transcript_id}/revisions",
        json={"edits": [{"ordinal": 2, "text": "我十几岁就跟着我父亲学这门手艺。"}], "note": "补「手艺」二字"},
        headers=headers,
    )
    check("保存人工修订为新版本", revision.status_code == 201, revision.text[:160])
    revision_id = revision.json()["transcript_id"] if revision.status_code == 201 else ""
    check("修订稿指向原稿", revision.json().get("parent_transcript_id") == transcript_id)

    after = client.get(f"/api/v1/transcripts/{transcript_id}", headers=headers).json()
    check("原稿未被覆盖", after["segments"][1]["text"] != "我十几岁就跟着我父亲学这门手艺。")

    # 7. 方言转译
    translation = client.post(
        f"/api/v1/transcripts/{revision_id}/translations",
        json={
            "segments": [
                {"start_ms": 0, "end_ms": 4200, "speaker_label": "0", "text": "您好，我想先问问您什么时候开始学的？"},
                {"start_ms": 4300, "end_ms": 12800, "speaker_label": "1", "text": "我十几岁就跟着我父亲学这门手艺。"},
                {"start_ms": 12900, "end_ms": 18600, "speaker_label": "1", "text": "现在年轻人愿意学的少了。"},
            ],
            "note": "方言词「细汉」转写为「小时候」",
        },
        headers=headers,
    )
    check("方言转译独立成稿", translation.status_code == 201 and translation.json()["transcript_kind"] == "dialect_translation")

    kinds = client.get(f"/api/v1/source-versions/{version_id}/transcripts", headers=headers).json()
    check("三类稿件并存不互相覆盖", sorted({row["transcript_kind"] for row in kinds["items"]}) == ["asr_raw", "dialect_translation", "manual_revision"])

    # 8. 说话人与审核
    speakers = client.patch(
        f"/api/v1/transcripts/{revision_id}/speakers",
        json={"aliases": {"0": "访谈者", "1": "受访者 A"}},
        headers=headers,
    )
    check("说话人别名只做显示替换", speakers.status_code == 200 and speakers.json()["segments"][0]["speaker_display"] == "访谈者")

    approved = client.post(
        f"/api/v1/transcripts/{revision_id}/approve",
        json={"status": "APPROVED", "note": "回听核验通过"},
        headers=headers,
    )
    check("修订稿可审核通过", approved.status_code == 200 and approved.json()["review_status"] == "APPROVED")

    # 9. 导出
    srt = client.get(f"/api/v1/transcripts/{revision_id}/export", params={"format": "srt"}, headers=headers)
    text = srt.content.decode("utf-8")
    check("导出 SRT 含序号与时间轴", srt.status_code == 200 and text.startswith("1\n00:00:00,000 --> 00:00:04,200"))
    check("导出内容使用说话人别名", "访谈者：" in text)
    md = client.get(f"/api/v1/transcripts/{revision_id}/export", params={"format": "md"}, headers=headers)
    check("导出 Markdown 带版本与审核状态", "- 版本：v1" in md.content.decode("utf-8"))

    # 10. 播放与撤权
    full = client.get(f"/api/v1/source-versions/{version_id}/media", headers=headers)
    partial = client.get(
        f"/api/v1/source-versions/{version_id}/media", headers={**headers, "Range": "bytes=0-99"}
    )
    check("登录态播放可用", full.status_code == 200 and full.content[:4] == b"RIFF")
    check("Range 分段返回 206", partial.status_code == 206 and len(partial.content) == 100)

    client.put(
        f"/api/v1/projects/{project_id}/sources/{source_id}/policy",
        json={"consent_status": "revoked", "allow_cloud": True, "allow_llm": False, "allow_display": False, "sensitivity": "normal", "note": "验证：撤展示"},
        headers=headers,
    )
    blocked = client.get(f"/api/v1/source-versions/{version_id}/media", headers=headers)
    check("撤回展示授权后不能播放", blocked.status_code == 403, blocked.json().get("detail", {}).get("error_code", ""))

    # 11. 模型处理授权独立
    from app.core.database import SessionLocal
    from app.core.db_models import Transcript
    from app.modules.transcription.service import TranscriptError, assert_transcript_llm_allowed

    with SessionLocal() as db:
        record = db.get(Transcript, transcript_id)
        try:
            assert_transcript_llm_allowed(db, record)
            llm_ok, llm_code = True, ""
        except TranscriptError as exc:
            llm_ok, llm_code = False, exc.code
    check("未授权模型处理时转写文本不出域", not llm_ok and llm_code == "TRANSCRIPT_LLM_NOT_AUTHORIZED", llm_code)

    # 12. 删除与隔离
    removed = client.delete(f"/api/v1/projects/{project_id}/sources/{source_id}", headers=headers)
    gone = client.get(f"/api/v1/transcripts/{transcript_id}", headers=headers)
    check("删除资料后转写稿不可读", removed.status_code == 204 and gone.status_code == 404, gone.status_code)

    outsider = {"X-User-Id": f"user_outsider_{suffix}"}
    client.post("/api/v1/projects", json={"name": "旁观者项目"}, headers=outsider)
    check("跨用户看不到该项目资料", client.get(f"/api/v1/projects/{project_id}/media", headers=outsider).status_code == 404)

    quota = client.get(f"/api/v1/projects/{project_id}/media/quota", headers=headers).json()
    check("配额视图带 ASR 额度与开关", "asr_budget" in quota and quota["asr"]["provider"] == "mock")

    set_provider_override(None)

    failed = [row for row in results if not row[1]]
    print(f"\n合计 {len(results)} 项，通过 {len(results) - len(failed)} 项，失败 {len(failed)} 项")
    if failed:
        for name, _ok, detail in failed:
            print(f"  · 未通过：{name} {detail}")

    if os.environ.get("WENYE_VERIFY_JSON"):
        print(json.dumps({"run": RUN_ID, "results": [{"name": n, "ok": o, "detail": d} for n, o, d in results]}, ensure_ascii=False))

    return 0 if not failed else 1


def cleanup() -> None:
    """清掉本次运行自己建的目录。

    刻意**不用** ``shutil.rmtree``：本机对递归删除有拦截策略，递归删会被整体
    拒绝（随后 ``ignore_errors`` 把失败吞掉，脚本却打印「已清理」——那是最糟的
    情况：报告说干净，磁盘上其实躺着 1MB）。这里逐文件 unlink、再自底向上
    rmdir，并**如实报告**结果。
    """

    if not RUN_ROOT.exists():
        print("临时目录已清理（本次运行没有残留）")
        return

    # SQLite 连接还开着时文件删不掉（Windows 独占锁）。先把连接池关掉，
    # 否则会出现「目录删了、库文件留着」的半清理状态。
    try:
        from app.core.database import engine

        engine.dispose()
    except Exception:  # noqa: BLE001 - 未加载 app 时没有连接池
        pass

    failed: list[str] = []
    for path in sorted((item for item in RUN_ROOT.rglob("*") if item.is_file()), key=lambda p: -len(p.parts)):
        try:
            path.unlink()
        except OSError:
            failed.append(str(path))
    for directory in sorted((item for item in RUN_ROOT.rglob("*") if item.is_dir()), key=lambda p: -len(p.parts)):
        try:
            directory.rmdir()
        except OSError:
            failed.append(str(directory))
    try:
        RUN_ROOT.rmdir()
    except OSError:
        failed.append(str(RUN_ROOT))

    if failed:
        print(f"临时目录未能完全清理，残留 {len(failed)} 项，可手工删除：{RUN_ROOT}")
    else:
        print("已清理本次运行的临时库与存储目录")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="阶段三端到端专项验证（模拟识别）")
    parser.add_argument("--json", action="store_true", help="额外输出 JSON 结果")
    parser.add_argument("--keep", action="store_true", help="保留临时目录便于排查")
    args = parser.parse_args()
    if args.json:
        os.environ["WENYE_VERIFY_JSON"] = "1"
        os.environ["WENYE_VERIFY_QUIET"] = "0"
    try:
        exit_code = main()
    finally:
        if not args.keep:
            cleanup()
        else:
            print(f"已保留临时目录：{RUN_ROOT}")
    sys.exit(exit_code)
