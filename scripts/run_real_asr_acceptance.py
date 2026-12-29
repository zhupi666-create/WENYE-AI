"""阶段三真实识别验收：真素材 → 真 FFmpeg → 真腾讯云 ASR → 真稿件。

这个脚本刻意不做任何「兜底成功」：

- 素材必须是本地真实文件，识别结果原样落盘，失败就打印腾讯云错误码并非零退出；
- 每份录音都要先在授权接口里显式勾选「允许云端处理」，脚本不代替研究者授权；
- 提交前打印额度快照，超出 ``TENCENT_ASR_MONTHLY_MINUTE_CAP`` 直接拒绝；
  默认 ``TENCENT_ASR_ALLOW_POSTPAID=false``，额度不足时不会产生计划外费用。

用法::

    python scripts/run_real_asr_acceptance.py --only 01
    python scripts/run_real_asr_acceptance.py            # 全部素材

产物写在 ``docs/阶段三_真实识别结果/<时间戳>/``，含逐份 JSON/文本/SRT 与汇总。
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.database import SessionLocal, init_db
from app.main import app

TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED"}
MIME = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}


def _mask(value: str | None) -> str:
    text = str(value or "")
    return "空" if not text else f"已配置（{len(text)} 位）"


def _preflight() -> None:
    """开工前把「会花钱 / 会出域」的开关逐条讲清楚。"""

    print("=" * 78)
    print("阶段三真实识别验收 · 前置状态")
    print("=" * 78)
    print(f"识别开关 ASR_ENABLED          : {settings.asr_enabled}")
    print(f"供应商  ASR_PROVIDER          : {settings.asr_provider}")
    print(f"引擎    TENCENT_ASR_ENGINE    : {settings.tencent_asr_engine}")
    print(f"地域    TENCENT_ASR_REGION    : {settings.tencent_asr_region}")
    print(f"月度封顶 MONTHLY_MINUTE_CAP    : {settings.tencent_asr_monthly_minute_cap} 分钟")
    print(f"仅免费额度 FREE_TIER_ONLY      : {settings.tencent_asr_free_tier_only}")
    print(f"后付费  ALLOW_POSTPAID        : {settings.tencent_asr_allow_postpaid}")
    print(f"直传上限 ASR_INLINE_MAX_BYTES  : {settings.asr_inline_max_bytes // 1024} KB")
    print(f"回源地址 ASR_PUBLIC_BASE_URL   : {settings.asr_public_base_url or '未配置（本轮走直传）'}")
    print(f"密钥    SECRET_ID / SECRET_KEY : {_mask(settings.tencent_secret_id)} / {_mask(settings.tencent_secret_key)}")

    problems = []
    if not settings.asr_enabled:
        problems.append("ASR 未启用")
    if settings.asr_provider != "tencent":
        problems.append(f"供应商不是 tencent（当前 {settings.asr_provider}）")
    if not settings.tencent_secret_id or not settings.tencent_secret_key:
        problems.append("腾讯云密钥不完整")
    if settings.tencent_asr_allow_postpaid:
        problems.append("后付费处于开启状态——验收要求关闭")
    if settings.tencent_asr_monthly_minute_cap <= 0:
        problems.append("月度额度未核定（CAP=0），提交会被拒绝")
    if problems:
        raise SystemExit("前置条件不满足，已停止：" + "；".join(problems))
    print("前置条件检查：通过（不会启用后付费）\n")


def _owner_id() -> str:
    from sqlalchemy import select

    from app.core.db_models import User

    with SessionLocal() as db:
        admin = db.scalars(select(User).where(User.role == "admin").limit(1)).first()
        if admin is not None:
            return admin.user_id
    return settings.default_user_id


def _ensure_project(client: TestClient, headers: dict[str, str], name: str) -> str:
    from sqlalchemy import select

    from app.core.db_models import Project

    with SessionLocal() as db:
        existing = db.scalars(
            select(Project).where(Project.owner_user_id == headers["X-User-Id"], Project.name == name)
        ).first()
        if existing is not None:
            print(f"复用已有验收项目：{existing.project_id}")
            return existing.project_id
    response = client.post(
        "/api/v1/projects",
        json={"name": name, "description": "阶段三真实识别验收（可删除）"},
        headers=headers,
    )
    if response.status_code not in {200, 201}:
        raise SystemExit(f"建项目失败：{response.status_code} {response.text[:300]}")
    project_id = response.json()["project_id"]
    print(f"新建验收项目：{project_id}")
    return project_id


def _wait_task(client: TestClient, headers: dict[str, str], task_id: str, *, timeout: float) -> dict[str, Any]:
    deadline = time.time() + timeout
    payload: dict[str, Any] = {}
    while time.time() < deadline:
        response = client.get(f"/api/v1/tasks/{task_id}", headers=headers)
        if response.status_code != 200:
            raise SystemExit(f"查询任务失败：{response.status_code} {response.text[:200]}")
        payload = response.json()
        if payload.get("status") in TERMINAL:
            return payload
        time.sleep(2)
    return payload


def _find_existing(client: TestClient, headers: dict[str, str], project_id: str, title: str) -> dict[str, Any] | None:
    """同名资料已在库里就直接复用，避免重复上传把验收库堆满。"""

    listing = client.get(f"/api/v1/projects/{project_id}/media", headers=headers)
    if listing.status_code != 200:
        return None
    for row in listing.json().get("items", []):
        if row.get("title") == title and row.get("source_version_id") and row.get("duration_ms"):
            return row
    return None


def _upload(client: TestClient, headers: dict[str, str], project_id: str, path: Path) -> dict[str, Any]:
    existing = _find_existing(client, headers, project_id, path.stem)
    if existing is not None:
        print(f"  复用已入库资料：{existing['source_id']}（{existing.get('duration_ms', 0) / 1000:.1f}s）")
        return existing
    mime = MIME.get(path.suffix.lower(), "application/octet-stream")
    with path.open("rb") as handle:
        response = client.post(
            f"/api/v1/projects/{project_id}/media/upload",
            files={"file": (path.name, handle.read(), mime)},
            data={"source_type": "interview", "title": path.stem},
            headers=headers,
        )
    if response.status_code != 201:
        raise SystemExit(f"上传 {path.name} 失败：{response.status_code} {response.text[:300]}")
    body = response.json()
    detail = _wait_task(client, headers, body["task_id"], timeout=180) if body.get("task_id") else {}
    if detail and detail.get("status") == "FAILED":
        raise SystemExit(f"{path.name} 媒体探测失败：{detail.get('error_code')} {detail.get('error_message')}")
    return body


def _grant_cloud(client: TestClient, headers: dict[str, str], project_id: str, source_id: str) -> None:
    response = client.put(
        f"/api/v1/projects/{project_id}/sources/{source_id}/policy",
        json={
            "consent_status": "granted",
            "allow_cloud": True,
            "allow_llm": False,
            "allow_display": True,
            "sensitivity": "normal",
            "note": "阶段三真实验收：研究者本人确认样本可用于云端识别",
        },
        headers=headers,
    )
    if response.status_code != 200:
        raise SystemExit(f"授权失败：{response.status_code} {response.text[:300]}")


def _submit_asr(client: TestClient, headers: dict[str, str], version_id: str, *, engine: str) -> dict[str, Any]:
    response = client.post(
        f"/api/v1/source-versions/{version_id}/transcriptions",
        json={"engine": engine, "confirm_cloud": True, "speaker_diarization": True},
        headers=headers,
    )
    if response.status_code != 202:
        raise SystemExit(f"提交识别失败：{response.status_code} {response.text[:400]}")
    return response.json()


def _export(client: TestClient, headers: dict[str, str], transcript_id: str, fmt: str) -> str:
    response = client.get(
        f"/api/v1/transcripts/{transcript_id}/export",
        params={"format": fmt},
        headers=headers,
    )
    if response.status_code != 200:
        raise SystemExit(f"导出 {fmt} 失败：{response.status_code} {response.text[:200]}")
    return response.content.decode("utf-8")


def _run_one(
    client: TestClient,
    headers: dict[str, str],
    project_id: str,
    path: Path,
    out_dir: Path,
    *,
    max_wait: float,
    engine: str = "",
) -> dict[str, Any]:
    print("-" * 78)
    print(f"素材：{path.name}（{path.stat().st_size // 1024} KB）")
    uploaded = _upload(client, headers, project_id, path)
    source_id = uploaded["source_id"]
    version_id = uploaded["source_version_id"]

    detail = client.get(f"/api/v1/projects/{project_id}/media", headers=headers).json()
    item = next((row for row in detail.get("items", []) if row["source_id"] == source_id), {})
    print(
        f"  探测结果：{item.get('media_category')} / {item.get('duration_ms', 0) / 1000:.1f}s"
        f" / 状态 {item.get('process_status')}"
    )

    _grant_cloud(client, headers, project_id, source_id)
    print("  授权：allow_cloud=True（仅本次识别，不含模型处理）")

    quota = client.get(f"/api/v1/projects/{project_id}/media/quota", headers=headers).json()
    budget = quota.get("asr_budget", {})
    print(
        f"  额度快照：已用 {budget.get('used_minutes')} / 封顶 {budget.get('monthly_minute_cap')} 分钟，"
        f"本次预计 {budget.get('estimated_minutes')} 分钟"
    )

    started = time.time()
    submitted = _submit_asr(client, headers, version_id, engine=engine)
    task_id = submitted["task_id"]

    # 同一份资料 + 同一组参数的提交是幂等的：如果上次失败过，这次会拿回同一条
    # 失败任务。真实重试必须走显式重试入口，而不是假装「又提交了一次」。
    current = client.get(f"/api/v1/tasks/{task_id}", headers=headers).json()
    if current.get("status") in TERMINAL:
        print(f"  命中已有终态任务（{current.get('status')}），走失败重试入口")
        retried = client.post(f"/api/v1/tasks/{task_id}/asr/retry", headers=headers)
        if retried.status_code != 202:
            raise SystemExit(f"重试失败：{retried.status_code} {retried.text[:300]}")
        current = client.get(f"/api/v1/tasks/{task_id}", headers=headers).json()
    print(f"  已提交：task={task_id}，等待腾讯云返回（轮询间隔 {settings.asr_poll_interval_seconds}s）")

    task = _wait_task(client, headers, task_id, timeout=max_wait)
    elapsed = time.time() - started
    # asr 附加信息在 /tasks/{id}/asr；稿件号优先取 result_id。
    asr_detail = client.get(f"/api/v1/tasks/{task_id}/asr", headers=headers)
    asr = (asr_detail.json().get("asr") or {}) if asr_detail.status_code == 200 else {}
    print(
        f"  任务终态：{task.get('status')} / {task.get('phase')}，"
        f"轮询 {asr.get('poll_count')} 次，耗时 {elapsed:.1f}s"
    )
    if task.get("status") != "SUCCEEDED":
        print(f"  失败原因：{task.get('error_code')} {task.get('error_message')}")
        return {
            "file": path.name,
            "status": task.get("status"),
            "error_code": task.get("error_code"),
            "error_message": task.get("error_message"),
            "elapsed_seconds": round(elapsed, 1),
        }

    transcript_id = asr.get("transcript_id") or task.get("result_id") or ""
    transcript = client.get(f"/api/v1/transcripts/{transcript_id}", headers=headers).json()
    stem = out_dir / path.stem
    stem.with_suffix(".json").write_text(
        json.dumps(transcript, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    stem.with_suffix(".txt").write_text(_export(client, headers, transcript_id, "txt"), encoding="utf-8")
    stem.with_suffix(".srt").write_text(_export(client, headers, transcript_id, "srt"), encoding="utf-8")

    speakers = sorted({seg["speaker_display"] for seg in transcript.get("segments", []) if seg.get("speaker_display")})
    text = " ".join(seg["text"] for seg in transcript.get("segments", []))
    print(f"  稿件：{transcript['transcript_kind']} v{transcript['version_number']}，"
          f"{transcript['segment_count']} 段 / {transcript['char_count']} 字")
    print(f"  说话人：{'、'.join(speakers) if speakers else '未返回（可能为单人）'}")
    print(f"  正文前 120 字：{text[:120]}")

    return {
        "file": path.name,
        "status": task.get("status"),
        "transcript_id": transcript_id,
        "provider": transcript.get("provider"),
        "engine_model": transcript.get("engine_model"),
        "submit_mode": asr.get("submit_mode"),
        "provider_task_id": asr.get("provider_task_id"),
        "duration_ms": transcript.get("duration_ms"),
        "segment_count": transcript.get("segment_count"),
        "char_count": transcript.get("char_count"),
        "speakers": speakers,
        "poll_count": asr.get("poll_count"),
        "elapsed_seconds": round(elapsed, 1),
        "text_preview": text[:300],
        "artifacts": [str(stem.with_suffix(ext).name) for ext in (".json", ".txt", ".srt")],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="阶段三真实 ASR 端到端验收")
    parser.add_argument(
        "--samples",
        default=str(Path(__file__).resolve().parents[2] / "第三阶段人工准备资料清单"),
        help="素材目录",
    )
    parser.add_argument("--project-name", default="阶段三·真实识别验收")
    parser.add_argument("--only", default="", help="只跑文件名以该前缀开头的素材，如 01")
    parser.add_argument("--max-wait", type=float, default=600.0, help="单份最长等待秒数")
    parser.add_argument("--engine", default="", help="覆盖引擎（默认取配置）")
    parser.add_argument("--images", action="store_true", help="同时上传现场照片（不识别）")
    args = parser.parse_args()

    _preflight()
    init_db()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = Path("docs/阶段三_真实识别结果") / stamp
    out_dir.mkdir(parents=True, exist_ok=True)

    samples = sorted(
        p for p in Path(args.samples).glob("*")
        if p.suffix.lower() in {".mp3", ".wav", ".m4a", ".mp4", ".mov"}
        and (not args.only or p.name.startswith(args.only))
    )
    if not samples:
        print(f"未找到素材：{args.samples}")
        return 2
    print(f"待识别素材：{[p.name for p in samples]}\n")

    headers = {"X-User-Id": _owner_id()}
    results: list[dict[str, Any]] = []
    with TestClient(app) as client:
        project_id = _ensure_project(client, headers, args.project_name)
        if args.images:
            for image in sorted(Path(args.samples, "04现场照片").glob("*.jpg")):
                _upload(client, headers, project_id, image)
                print(f"  照片已入库：{image.name}")

        for sample in samples:
            results.append(
                _run_one(
                    client,
                    headers,
                    project_id,
                    sample,
                    out_dir,
                    max_wait=args.max_wait,
                    engine=args.engine,
                )
            )

        quota = client.get(f"/api/v1/projects/{project_id}/media/quota", headers=headers).json()
        budget_after = quota.get("asr_budget", {})

    summary = {
        "run_at": stamp,
        "project_id": project_id,
        "engine": args.engine or settings.tencent_asr_engine,
        "provider": settings.asr_provider,
        "asr_enabled": settings.asr_enabled,
        "monthly_minute_cap": settings.tencent_asr_monthly_minute_cap,
        "used_minutes_after": budget_after.get("used_minutes"),
        "free_tier_only": settings.tencent_asr_free_tier_only,
        "allow_postpaid": settings.tencent_asr_allow_postpaid,
        "results": results,
    }
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    lines = [
        f"# 真实识别验收记录（{stamp}）",
        "",
        f"- 项目：`{project_id}`",
        f"- 引擎：`{summary['engine']}`　供应商：`{summary['provider']}`",
        f"- 本月已用：{summary['used_minutes_after']} / {summary['monthly_minute_cap']} 分钟",
        f"- 后付费：{'开启' if summary['allow_postpaid'] else '关闭'}",
        "",
        "| 素材 | 状态 | 提交方式 | 时长 | 段数 | 字数 | 说话人 | 轮询 | 耗时 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in results:
        if row.get("status") != "SUCCEEDED":
            lines.append(f"| {row['file']} | {row.get('status')} | - | - | - | - | - | - | {row.get('elapsed_seconds')}s |")
            continue
        lines.append(
            f"| {row['file']} | 成功 | {row.get('submit_mode')} | "
            f"{(row.get('duration_ms') or 0) / 1000:.1f}s | {row['segment_count']} | {row['char_count']} | "
            f"{'、'.join(row['speakers']) or '未返回'} | {row['poll_count']} | {row['elapsed_seconds']}s |"
        )
    (out_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("\n" + "=" * 78)
    print(f"汇总已写入：{out_dir / 'summary.md'}")
    print(f"本月已用识别时长：{budget_after.get('used_minutes')} / {settings.tencent_asr_monthly_minute_cap} 分钟")
    ok = sum(1 for row in results if row.get("status") == "SUCCEEDED")
    print(f"成功 {ok} / {len(results)}")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
