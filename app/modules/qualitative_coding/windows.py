"""长访谈分窗分析、跨窗汇总与覆盖核验（阶段四收尾）。

解决的问题：长访谈不能「直接截断原文后宣称完成全文分析」。本模块把已授权的
转写段落切成可追踪窗口（段落为最小单位，绝不切断一个 segment），逐窗编码后
跨窗汇总时：合并重复编码、校验编码手册一致性、保证每条证据可追溯，并明确记录
实际覆盖范围与未覆盖范围。

模型调用由 engine 逐窗驱动；本模块只承担确定性的编排/核验逻辑，可脱离模型
用真实资料做端到端验证。
"""

from __future__ import annotations

from typing import Any

from app.modules.qualitative_coding.service import QualitativeError


def plan_windows(
    segments: list[dict[str, Any]], *, max_chars: int
) -> list[dict[str, Any]]:
    """把段落切成若干窗口。段落是不可分割的最小单位，不截断原文。

    ``segments`` 每项需含 ``segment_id`` 与 ``text``。返回每个窗口：
    ``window_index``（从 1 起）、``segment_ids``、``char_count``。
    ``max_chars<=0`` 表示单窗（全部段落），仍返回一个窗口以便统一处理。
    """
    if not segments:
        return []
    windows: list[dict[str, Any]] = []
    cur_ids: list[str] = []
    cur_chars = 0

    def _flush() -> None:
        if cur_ids:
            windows.append(
                {
                    "window_index": len(windows) + 1,
                    "segment_ids": list(cur_ids),
                    "char_count": cur_chars,
                }
            )

    for seg in segments:
        sid = str(seg.get("segment_id") or "")
        text = str(seg.get("text") or "")
        if not sid:
            continue
        if max_chars <= 0:
            cur_ids.append(sid)
            cur_chars += len(text)
            continue
        # 单段超过窗口上限：整段独占一窗，绝不截断。
        if cur_ids and cur_chars + len(text) > max_chars:
            _flush()
            cur_ids, cur_chars = [], 0
        cur_ids.append(sid)
        cur_chars += len(text)
    _flush()
    return windows


def coverage_report(
    segments: list[dict[str, Any]], windows: list[dict[str, Any]]
) -> dict[str, Any]:
    """核验全文覆盖：每个段落是否恰好落在一个窗口，记录未覆盖段落。

    返回 ``total`` / ``covered`` / ``uncovered_segment_ids`` / ``complete`` /
    ``duplicate_segment_ids``。``complete=True`` 才允许宣称完成全文分析。
    """
    all_ids = [str(s.get("segment_id") or "") for s in segments if s.get("segment_id")]
    seen: dict[str, int] = {}
    for w in windows:
        for sid in w.get("segment_ids") or []:
            seen[str(sid)] = seen.get(str(sid), 0) + 1
    covered = [sid for sid in all_ids if seen.get(sid, 0) == 1]
    uncovered = [sid for sid in all_ids if seen.get(sid, 0) == 0]
    duplicated = [sid for sid in all_ids if seen.get(sid, 0) > 1]
    return {
        "total": len(all_ids),
        "covered": len(covered),
        "uncovered_segment_ids": uncovered,
        "duplicate_segment_ids": duplicated,
        "complete": not uncovered and not duplicated,
    }


def consolidate_entries(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """跨窗合并重复编码：只有证据六要素完全一致才合并。

    ``content_hash`` 是**整段**文本的哈希，同一段内两条不同引文会共享该哈希；
    因此去重键必须同时包含 source_version_id、segment_id、引文与哈希/时间定位，
    否则会把不同证据错误合并、抹掉原文细节。被合并者仍完整保留在 ``all_entries``
    中以便追溯，``unique_entries`` 才是跨窗汇总使用的正式集合。
    """
    buckets: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    order: list[tuple[Any, ...]] = []
    for e in entries:
        key = (
            str(e.get("code_key") or ""),
            str(e.get("source_version_id") or ""),
            str(e.get("segment_id") or ""),
            str(e.get("quote") or "").strip(),
            str(e.get("content_hash") or ""),
            e.get("start_ms"),
            e.get("end_ms"),
        )
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(e)
    unique: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []
    for key in order:
        group = buckets[key]
        keeper = dict(group[0])
        merged_ids = [str(g.get("entry_id") or "") for g in group[1:]]
        if merged_ids:
            keeper["merged_from_entry_ids"] = merged_ids
        unique.append(keeper)
        for g in group[1:]:
            duplicates.append(
                {
                    "entry_id": g.get("entry_id"),
                    "code_key": g.get("code_key"),
                    "merged_into": keeper.get("entry_id"),
                }
            )
    return {
        "all_entries": list(entries),
        "unique_entries": unique,
        "duplicates": duplicates,
        "duplicate_count": len(duplicates),
    }


def codebook_consistency(
    entries: list[dict[str, Any]], code_keys: list[str]
) -> dict[str, Any]:
    """编码手册一致性：检查跨窗用到的 code_key 是否都在手册内。

    返回 ``used_keys`` / ``undefined_keys`` / ``consistent``。演绎/混合编码中
    出现手册外的代码应提示升版本，而不是静默接受。
    """
    allowed = set(code_keys)
    used = sorted({str(e.get("code_key") or "") for e in entries if e.get("code_key")})
    undefined = [k for k in used if k not in allowed]
    return {
        "used_keys": used,
        "undefined_keys": undefined,
        "consistent": not undefined,
    }
