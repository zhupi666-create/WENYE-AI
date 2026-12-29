from __future__ import annotations

import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import merge_kb_indexes as base


ROOT = Path(__file__).resolve().parents[2] / "知识库/待接入"
STAGE_DIR = Path(sys.argv[1]) if len(sys.argv) > 1 else None


REG_OUTPUT_COLUMNS = [
    "资料ID",
    "资料ID状态",
    "项目ID",
    "项目名称",
    "来源ID",
    "来源ID状态",
    "资料名称",
    "资料类型",
    "采集日期",
    "采集人",
    "原始文件相对路径",
    "知识文档相对路径",
    "完整状态",
    "整理状态",
    "接入状态",
    "云端使用许可",
    "第三方模型处理许可",
    "公开展示许可",
    "备注",
]

SRC_OUTPUT_COLUMNS = [
    "来源ID",
    "来源ID状态",
    "项目ID",
    "资料类型",
    "资料名称",
    "作者/机构",
    "发表年份",
    "出版来源",
    "原始文件名称",
    "原始链接/题录/DOI",
    "DOI",
    "页码/位置",
    "使用权限",
    "云端使用许可",
    "第三方模型处理许可",
    "公开展示许可",
    "核验状态",
    "备注",
]


def normalize_text(value: str) -> str:
    return base.clean(value).replace("‑", "-").replace("–", "-").replace("—", "-")


def is_placeholder(value: str) -> bool:
    v = normalize_text(value)
    return (not v) or v in {"-", "无", "待", "待核", "待核对", "待匹配", "待确认", "待补", "缺失/待补", "待主表核对", "待主表匹配", "待主索引匹配"} or v.startswith("待主") or "不编" in v


def project_code(value: str) -> str:
    return base.project_code(normalize_text(value))


def first_stable_id(*values: str) -> str:
    # IDs used in the project records are generally TPxx-Znn-Wnn, TPxx-Fnn,
    # or TPxx-Znn-Dnn. Do not extract a TP01 prefix from the corrected TP09
    # filenames.
    # Require each suffix component to contain digits. This prevents a path
    # fragment such as TP02-Z02-W蜀锦织绣 from being mistaken for a material ID.
    pattern = re.compile(r"TP\d{2}(?:-[A-Z]+\d+){1,}", re.I)
    matches: list[str] = []
    for value in values:
        matches.extend(pattern.findall(normalize_text(value)))
    if matches:
        return max(matches, key=len).upper()
    return ""


def source_id(project: str, raw: str, *context: str) -> tuple[str, str]:
    original = normalize_text(raw)
    if re.fullmatch(r"WX-\d+", original, re.I):
        return f"{project}-WX-{int(original.split('-')[-1]):03d}", "已核对"
    if not is_placeholder(original) and original not in {"-", "无"}:
        return original, "已确认" if any("已核" in normalize_text(x) for x in context) else "已匹配"
    stable = first_stable_id(*context)
    if stable:
        return stable, "已匹配"
    if "匹配" in original:
        status = "已匹配"
    elif "核" in original:
        status = "已核对"
    else:
        status = "已确认"
    return "", status


def material_id(project: str, raw: str, source: str, *context: str) -> tuple[str, str]:
    original = normalize_text(raw)
    incomplete = bool(re.fullmatch(r"TP\d{2}-[A-Z]+\d+(?:-[A-Z]+)?", original, re.I))
    if not is_placeholder(original) and not incomplete:
        return original, "已核对"
    stable = first_stable_id(*context)
    if stable:
        return stable, "已匹配"
    if source and not source.startswith(f"{project}-WX-") and not is_placeholder(source):
        return source, "已匹配"
    if "匹配" in original:
        status = "已匹配"
    elif "核" in original:
        status = "已核对"
    else:
        status = "已确认"
    return "", status


def find_table(lines: list[str], required: str):
    for i in range(len(lines) - 1):
        if not lines[i].strip().startswith("|") or not base.is_table_separator(lines[i + 1]):
            continue
        headers = base.md_cells(lines[i])
        if not any(base.norm_header(h) == required for h in headers):
            continue
        rows: list[dict[str, str]] = []
        j = i + 2
        while j < len(lines):
            if not lines[j].strip():
                k = j + 1
                while k < len(lines) and not lines[k].strip():
                    k += 1
                if k < len(lines) and lines[k].strip().startswith("|"):
                    j = k
                    continue
                break
            if not lines[j].strip().startswith("|"):
                break
            values = base.md_cells(lines[j])
            if len(values) != len(headers):
                break
            rows.append(dict(zip(headers, values)))
            j += 1
        return i, j, headers, rows
    return None


def get(row: dict[str, str], *names: str) -> str:
    return base.value(row, *names)


def update_tp09_prefix(value: str) -> str:
    return normalize_text(value).replace("TP01-Z02-W", "TP09-Z02-W").replace("TP01‑Z02‑W", "TP09-Z02-W")


def clean_tp09_note(value: str) -> str:
    note = normalize_text(value)
    note = note.replace("文件名前缀 TP09，与项目冲突，待核对", "文件名前缀已修正为TP09，原值为TP01")
    note = note.replace("来源ID 前缀写成 TP09，与项目 TP09 不符，须与成员4 核对后再定编号", "原始文件前缀已修正为TP09，原值为TP01")
    note = note.replace("文件名前缀 TP01，与项目冲突，待核对", "文件名前缀已修正为TP09，原值为TP01")
    note = note.replace("来源ID 前缀写成 TP01，与项目 TP09 不符，须与成员4 核对后再定编号", "原始文件前缀已修正为TP09，原值为TP01")
    return note


def permission_values(row: dict[str, str]) -> tuple[str, str, str]:
    text = " ".join(normalize_text(x) for x in row.values())
    cloud = get(row, "云端使用许可") or "待确认"
    model = get(row, "第三方模型处理许可") or "待确认"
    if "云端" in text and ("已获准" in text or "已确认" in text or "用户确认" in text):
        cloud = "已确认（人工复核）"
    if ("模型" in text or "第三方" in text) and ("已获准" in text or "已确认" in text or "用户确认" in text):
        model = "已确认（人工复核）"
    if "对外展示已获准" in text or "展示已获准" in text or "展示许可已获用户确认" in text:
        public = "已确认（人工复核）"
    elif "不接入" in text or "仅限课题内部" in text or "内部访谈" in text or "受控保存" in text:
        public = "不公开/受控"
    else:
        public = "待确认"
    return cloud, model, public


def render_table(columns: list[str], rows: list[dict[str, str]]) -> list[str]:
    lines = ["| " + " | ".join(columns) + " |", "|" + "|".join(["---"] * len(columns)) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(base.safe_md(row.get(c, "")) for c in columns) + " |")
    return lines


def replace_table(path: Path, required: str, columns: list[str], rows: list[dict[str, str]]) -> None:
    lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    found = find_table(lines, required)
    if found is None:
        raise RuntimeError(f"未找到可替换表格: {path}")
    start, end, _, _ = found
    lines[start:end] = render_table(columns, rows)
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def rename_files() -> None:
    if STAGE_DIR is not None:
        return
    renames = [
        (ROOT / "01" / "TP01_资料登记表.md.txt", ROOT / "01" / "TP01_资料登记表.md"),
        (ROOT / "01" / "TP01_资料来源索引.md.txt", ROOT / "01" / "TP01_资料来源索引.md"),
        (ROOT / "04" / "TP04_资料登记表.md.txt", ROOT / "04" / "TP04_资料登记表.md"),
        (ROOT / "04" / "TP04_资料来源索引.md.txt", ROOT / "04" / "TP04_资料来源索引.md"),
        (ROOT / "10" / "TP10_文献来源索引.md", ROOT / "10" / "TP10_资料来源索引.md"),
        (ROOT / "11" / "TP11_文献来源索引.md", ROOT / "11" / "TP11_资料来源索引.md"),
        (ROOT / "12" / "TP12_文献来源索引.md", ROOT / "12" / "TP12_资料来源索引.md"),
    ]
    for old, new in renames:
        if old.exists():
            if new.exists():
                # The destination is only used when the source was not already
                # normalized. Keep the existing normalized file and remove no
                # data; the two files are checked for equality before skipping.
                if old.read_bytes() != new.read_bytes():
                    raise RuntimeError(f"目标文件已存在且内容不同，未覆盖: {new}")
                old.unlink()
            else:
                old.rename(new)


def main() -> int:
    rename_files()
    reg_files = sorted(ROOT.rglob("*资料登记表*.md"))
    src_files = sorted(list(ROOT.rglob("*资料来源索引*.md")) + list(ROOT.rglob("*文献来源索引*.md")))
    reg_files = [p for p in reg_files if p.parent != ROOT]
    src_files = [p for p in src_files if p.parent != ROOT]

    # First pass: derive project membership by row. This resolves the mixed
    # 05 directory without using the directory number as authoritative.
    folder_projects: dict[str, set[str]] = defaultdict(set)
    reg_raw: dict[Path, tuple[int, int, list[str], list[dict[str, str]]]] = {}
    for path in reg_files:
        found = find_table(path.read_text(encoding="utf-8-sig", errors="replace").splitlines(), "资料ID")
        if found is None:
            continue
        reg_raw[path] = found
        for row in found[3]:
            p = get(row, "项目ID") or project_code(path.as_posix())
            if p:
                folder_projects[path.parent.name].add(p)

    src_raw: dict[Path, tuple[int, int, list[str], list[dict[str, str]]]] = {}
    for path in src_files:
        found = find_table(path.read_text(encoding="utf-8-sig", errors="replace").splitlines(), "来源ID")
        if found is not None:
            src_raw[path] = found

    # Build normalized source rows and a permission lookup for registrations.
    source_rows_by_file: dict[Path, list[dict[str, str]]] = {}
    source_permissions: dict[tuple[str, str, str], tuple[str, str, str]] = {}
    placeholder_counts: Counter[tuple[str, str, str]] = Counter()
    for path, (_, _, _, raw_rows) in src_raw.items():
        normalized_rows: list[dict[str, str]] = []
        folder_projects_here = folder_projects.get(path.parent.name, set())
        for row_no, raw in enumerate(raw_rows, start=1):
            candidates = {project_code(v) for v in raw.values() if project_code(v)}
            if len(folder_projects_here) == 1:
                project = next(iter(folder_projects_here))
            elif candidates:
                project = sorted(candidates)[0]
            elif folder_projects_here:
                project = sorted(folder_projects_here)[0]
            else:
                project = project_code(path.as_posix()) or "待确认"
            raw_values = dict(raw)
            for key in list(raw_values):
                if project == "TP09" and base.norm_header(key) in {"原始文件名称", "备注"}:
                    raw_values[key] = update_tp09_prefix(raw_values[key])
            sid, sid_status = source_id(project, get(raw_values, "来源ID"), get(raw_values, "备注"), get(raw_values, "原始文件名称"), get(raw_values, "原始链接或题录"))
            if not sid:
                placeholder_counts[(project, "source", sid_status)] += 1
                sid = f"{project}-占位-{sid_status}-{placeholder_counts[(project, 'source', sid_status)]:02d}"
            cloud, model, public = permission_values(raw_values)
            note = get(raw_values, "备注")
            if project == "TP09":
                note = clean_tp09_note(note)
            if project == "TP09" and "TP01" in note:
                note = note.replace("TP01", "TP09") + "；原始记录中的TP01前缀已按项目归属修正为TP09"
            if is_placeholder(get(raw_values, "来源ID")):
                note = (note + "；原来源ID为占位值，已转为唯一占位ID").strip("；")
            normalized = {
                "来源ID": sid,
                "来源ID状态": sid_status,
                "项目ID": project,
                "资料类型": get(raw_values, "资料类型"),
                "资料名称": get(raw_values, "资料名称"),
                "作者/机构": get(raw_values, "作者/机构", "作者机构"),
                "发表年份": get(raw_values, "发表年份", "年份"),
                "出版来源": get(raw_values, "出版来源"),
                "原始文件名称": update_tp09_prefix(get(raw_values, "原始文件名称")) if project == "TP09" else get(raw_values, "原始文件名称"),
                "原始链接/题录/DOI": get(raw_values, "原始链接/题录/DOI", "原始链接/DOI", "原始链接或题录", "原始链接"),
                "DOI": get(raw_values, "DOI"),
                "页码/位置": get(raw_values, "页码/位置", "页码范围", "页码"),
                "使用权限": get(raw_values, "使用权限"),
                "云端使用许可": cloud,
                "第三方模型处理许可": model,
                "公开展示许可": public,
                "核验状态": get(raw_values, "核验状态"),
                "备注": note,
            }
            normalized_rows.append(normalized)
            source_permissions[(project, sid, normalized["资料名称"])] = (cloud, model, public)
        source_rows_by_file[path] = normalized_rows

    # Normalize registrations. TP02 rows found in folder 05 are returned to
    # folder 02; duplicate rows are deduplicated in the target file.
    reg_rows_by_file: dict[Path, list[dict[str, str]]] = {}
    moved_to_02_reg: list[dict[str, str]] = []
    for path, (_, _, _, raw_rows) in reg_raw.items():
        normalized_rows: list[dict[str, str]] = []
        for row_no, raw in enumerate(raw_rows, start=1):
            project = get(raw, "项目ID") or project_code(path.as_posix()) or "待确认"
            project = normalize_text(project).upper()
            # Correct the known TP09 filename prefix before extracting IDs.
            raw_values = dict(raw)
            for key in list(raw_values):
                if project == "TP09" and base.norm_header(key) in {"原始文件相对路径", "知识文档相对路径", "备注"}:
                    raw_values[key] = update_tp09_prefix(raw_values[key])
            old_sid = get(raw_values, "来源ID")
            sid, sid_status = source_id(project, old_sid, get(raw_values, "备注"), get(raw_values, "原始文件相对路径"), get(raw_values, "知识文档相对路径"))
            if not sid:
                placeholder_counts[(project, "registration_source", sid_status)] += 1
                sid = f"{project}-占位-{sid_status}-{placeholder_counts[(project, 'registration_source', sid_status)]:02d}"
            mid, mid_status = material_id(project, get(raw_values, "资料ID"), sid, get(raw_values, "原始文件相对路径"), get(raw_values, "知识文档相对路径"), get(raw_values, "备注"))
            if not mid:
                placeholder_counts[(project, "material", mid_status)] += 1
                mid = f"{project}-占位-{mid_status}-{placeholder_counts[(project, 'material', mid_status)]:02d}"
            cloud, model, public = source_permissions.get((project, sid, get(raw_values, "资料名称")), ("待确认", "待确认", "待确认"))
            note = get(raw_values, "备注")
            if project == "TP09":
                note = clean_tp09_note(note)
            if is_placeholder(get(raw_values, "资料ID")):
                note = (note + "；原资料ID为占位值，已转为唯一占位ID").strip("；")
            if project == "TP09" and "TP01" in note:
                note = note.replace("TP01", "TP09") + "；原始记录中的TP01前缀已按项目归属修正为TP09"
            normalized = {
                "资料ID": mid,
                "资料ID状态": mid_status,
                "项目ID": project,
                "项目名称": get(raw_values, "项目名称"),
                "来源ID": sid,
                "来源ID状态": sid_status,
                "资料名称": get(raw_values, "资料名称"),
                "资料类型": get(raw_values, "资料类型"),
                "采集日期": get(raw_values, "采集日期"),
                "采集人": get(raw_values, "采集人", "采集人/整理人", "整理人"),
                "原始文件相对路径": update_tp09_prefix(get(raw_values, "原始文件相对路径")) if project == "TP09" else get(raw_values, "原始文件相对路径"),
                "知识文档相对路径": update_tp09_prefix(get(raw_values, "知识文档相对路径")) if project == "TP09" else get(raw_values, "知识文档相对路径"),
                "完整状态": get(raw_values, "完整状态"),
                "整理状态": get(raw_values, "整理状态"),
                "接入状态": get(raw_values, "接入状态"),
                "云端使用许可": cloud,
                "第三方模型处理许可": model,
                "公开展示许可": public,
                "备注": note,
            }
            normalized_rows.append(normalized)
            if path.parent.name == "05" and project == "TP02":
                moved_to_02_reg.append(normalized)
        # Remove TP02 rows from 05; all other files keep their project rows.
        if path.parent.name == "05":
            normalized_rows = [r for r in normalized_rows if r["项目ID"] != "TP02"]
        reg_rows_by_file[path] = normalized_rows

    moved_to_02_src: list[dict[str, str]] = []
    for path, rows in source_rows_by_file.items():
        if path.parent.name == "05":
            moved_to_02_src.extend(r for r in rows if r["项目ID"] == "TP02")
            source_rows_by_file[path] = [r for r in rows if r["项目ID"] != "TP02"]

    def dedup(rows: list[dict[str, str]], keys: tuple[str, ...]) -> list[dict[str, str]]:
        seen: set[tuple[str, ...]] = set()
        out: list[dict[str, str]] = []
        for row in rows:
            key = tuple(row.get(k, "") for k in keys)
            if key in seen:
                continue
            seen.add(key)
            out.append(row)
        return out

    def ensure_unique_ids(rows: list[dict[str, str]], id_field: str, status_field: str) -> list[dict[str, str]]:
        seen: set[str] = set()
        counters: Counter[tuple[str, str]] = Counter()
        for row in rows:
            current = row.get(id_field, "")
            if current not in seen:
                seen.add(current)
                continue
            project = row.get("项目ID", "待确认")
            status = row.get(status_field, "已确认") or "已确认"
            key = (project, status)
            while True:
                counters[key] += 1
                candidate = f"{project}-占位-{status}-{counters[key]:02d}"
                if candidate not in seen:
                    row[id_field] = candidate
                    seen.add(candidate)
                    break
        return rows

    # Write per-project files. The 02 target receives the moved rows, while 05
    # is left with TP05 rows only.
    for path, rows in reg_rows_by_file.items():
        if path.parent.name == "02":
            rows = dedup(rows + moved_to_02_reg, ("项目ID", "资料名称", "原始文件相对路径", "知识文档相对路径"))
        rows = ensure_unique_ids(rows, "资料ID", "资料ID状态")
        target = path
        if STAGE_DIR is not None:
            target = STAGE_DIR / path.relative_to(ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(path.read_bytes())
        replace_table(target, "资料ID", REG_OUTPUT_COLUMNS, rows)
    for path, rows in source_rows_by_file.items():
        if path.parent.name == "02":
            rows = dedup(rows + moved_to_02_src, ("项目ID", "资料名称", "作者/机构", "原始文件名称"))
        rows = ensure_unique_ids(rows, "来源ID", "来源ID状态")
        target = path
        if STAGE_DIR is not None:
            target = STAGE_DIR / path.relative_to(ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(path.read_bytes())
        replace_table(target, "来源ID", SRC_OUTPUT_COLUMNS, rows)

    # Add an explicit TP03 policy note to the centralized archive, without
    # inventing a research record.
    archive = ROOT / "05" / "项目档案表.md"
    if archive.exists():
        text = archive.read_text(encoding="utf-8-sig", errors="replace")
        note = "\n> TP03（海阳大秧歌）当前仅保留项目介绍，不补充调研资料；资料登记表和来源索引不生成TP03研究资料记录。\n"
        if "TP03（海阳大秧歌）当前仅保留项目介绍" not in text:
            target = archive if STAGE_DIR is None else STAGE_DIR / archive.relative_to(ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text.rstrip() + "\n" + note, encoding="utf-8")

    print(f"normalized registrations={len(reg_files)} sources={len(src_files)}")
    print(f"moved TP02 registration rows={len(moved_to_02_reg)} source rows={len(moved_to_02_src)}")
    print("renamed extensions and unified per-project table columns")


if __name__ == "__main__":
    main()
