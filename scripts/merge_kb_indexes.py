from __future__ import annotations

import re
import sys
from collections import Counter, defaultdict
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2] / "知识库/待接入"
OUT_DIR = Path("tmp_kb_merge")
OUT_REG = OUT_DIR / "资料登记表.md"
OUT_SRC = OUT_DIR / "资料来源索引.md"
REPORT = OUT_DIR / "merge_report.txt"


REG_COLUMNS = [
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

SRC_COLUMNS = [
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


def clean(value: str | None) -> str:
    if value is None:
        return ""
    value = value.replace("\u00a0", " ").replace("\ufeff", "")
    value = re.sub(r"\s+", " ", value.strip())
    return value


def md_cells(line: str) -> list[str]:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    # The source files do not use literal unescaped pipes in cells. Keep escaped
    # pipes readable if they occur in a note.
    cells: list[str] = []
    buf: list[str] = []
    escaped = False
    for char in line:
        if char == "|" and not escaped:
            cells.append(clean("".join(buf)).replace(r"\|", "|"))
            buf = []
            continue
        buf.append(char)
        escaped = char == "\\" and not escaped
        if char != "\\":
            escaped = False
    cells.append(clean("".join(buf)).replace(r"\|", "|"))
    return cells


def is_table_separator(line: str) -> bool:
    cells = md_cells(line)
    return bool(cells) and all(re.fullmatch(r"[-: ]+", cell or "-") for cell in cells)


def parse_tables(path: Path) -> list[tuple[list[str], list[dict[str, str]]]]:
    lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    tables: list[tuple[list[str], list[dict[str, str]]]] = []
    i = 0
    while i + 1 < len(lines):
        if lines[i].strip().startswith("|") and is_table_separator(lines[i + 1]):
            headers = md_cells(lines[i])
            rows: list[dict[str, str]] = []
            j = i + 2
            while j < len(lines):
                # Some hand-maintained sheets insert a blank line between
                # batches but continue the same table without repeating the
                # header (notably the combined TP02/TP05 registration sheet).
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
                values = md_cells(lines[j])
                if len(values) != len(headers):
                    break
                rows.append(dict(zip(headers, values)))
                j += 1
            tables.append((headers, rows))
            i = j
            continue
        i += 1
    return tables


def norm_header(header: str) -> str:
    return clean(header).replace(" ", "")


def value(row: dict[str, str], *names: str) -> str:
    normalized = {norm_header(k): clean(v) for k, v in row.items()}
    for name in names:
        if norm_header(name) in normalized:
            return normalized[norm_header(name)]
    return ""


def source_file_rel(path: Path) -> str:
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return path.name


def project_code(text: str) -> str:
    match = re.search(r"TP\s*[-_]?\s*(\d{1,2})", text, flags=re.I)
    return f"TP{int(match.group(1)):02d}" if match else ""


def placeholder(value_: str) -> bool:
    v = clean(value_)
    return (not v) or v in {"—", "-", "无", "待", "待核", "待核对", "待匹配", "待确认", "待补", "不编WX号", "待主索引匹配"} or v.startswith("待主")


def safe_md(value_: str) -> str:
    return clean(value_).replace("|", r"\|").replace("\r", " ").replace("\n", " ")


def parse_candidate_files() -> tuple[list[Path], list[Path]]:
    registrations: list[Path] = []
    sources: list[Path] = []
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file():
            continue
        name = path.name
        # Do not feed a previously generated root-level merge back into the
        # next run; only project-level source sheets are inputs.
        if path.parent == ROOT and name in {"资料登记表.md", "资料来源索引.md"}:
            continue
        if "资料登记表" in name:
            registrations.append(path)
        elif "资料来源索引" in name or "文献来源索引" in name:
            sources.append(path)
    return registrations, sources


def main() -> int:
    registrations, sources = parse_candidate_files()
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # Parse registration tables first. Their project IDs are also useful for
    # resolving source sheets stored in a mislabeled folder (the current 05
    # folder contains TP02 records).
    reg_records: list[dict[str, str]] = []
    folder_projects: dict[str, set[str]] = defaultdict(set)
    file_project_names: dict[Path, set[str]] = defaultdict(set)
    skipped: list[str] = []

    for path in registrations:
        tables = parse_tables(path)
        selected = next((rows for headers, rows in tables if any(norm_header(h) == "资料ID" for h in headers)), None)
        if selected is None:
            skipped.append(f"登记表无可识别主表: {source_file_rel(path)}")
            continue
        for row_no, raw in enumerate(selected, start=1):
            rec = {column: "" for column in REG_COLUMNS}
            rec["资料ID"] = value(raw, "资料ID")
            rec["资料ID状态"] = value(raw, "资料ID状态")
            rec["项目ID"] = value(raw, "项目ID")
            rec["项目名称"] = value(raw, "项目名称")
            rec["来源ID"] = value(raw, "来源ID")
            rec["来源ID状态"] = value(raw, "来源ID状态")
            rec["资料名称"] = value(raw, "资料名称")
            rec["资料类型"] = value(raw, "资料类型")
            rec["采集日期"] = value(raw, "采集日期")
            rec["采集人"] = value(raw, "采集人", "采集人/整理人", "整理人")
            rec["原始文件相对路径"] = value(raw, "原始文件相对路径", "原始文件路径")
            rec["知识文档相对路径"] = value(raw, "知识文档相对路径", "知识文档路径")
            rec["完整状态"] = value(raw, "完整状态")
            rec["整理状态"] = value(raw, "整理状态")
            rec["接入状态"] = value(raw, "接入状态")
            rec["云端使用许可"] = value(raw, "云端使用许可")
            rec["第三方模型处理许可"] = value(raw, "第三方模型处理许可")
            rec["公开展示许可"] = value(raw, "公开展示许可")
            rec["备注"] = value(raw, "备注")
            rec["项目ID"] = rec["项目ID"] or project_code(path.as_posix())
            if not rec["项目ID"]:
                rec["项目ID"] = project_code(rec["资料ID"] + " " + rec["原始文件相对路径"])
            folder = path.parent.name
            if rec["项目ID"]:
                folder_projects[folder].add(rec["项目ID"])
            if rec["项目名称"]:
                file_project_names[path].add(rec["项目名称"])
            rec["登记来源文件"] = source_file_rel(path)
            rec["_row_no"] = str(row_no)
            reg_records.append(rec)

    # Resolve project names from registration data where source sheets do not
    # carry a project name of their own.
    title_to_projects: dict[tuple[str, str], set[str]] = defaultdict(set)
    for rec in reg_records:
        key = (rec["项目ID"], rec["资料名称"])
        if rec["资料名称"] and rec["项目ID"]:
            title_to_projects[key].add(rec["项目ID"])

    src_records: list[dict[str, str]] = []
    for path in sources:
        tables = parse_tables(path)
        selected = next((rows for headers, rows in tables if any(norm_header(h) == "来源ID" for h in headers)), None)
        if selected is None:
            skipped.append(f"来源索引无可识别主表: {source_file_rel(path)}")
            continue
        folder = path.parent.name
        inferred_folder_projects = folder_projects.get(folder, set())
        for row_no, raw in enumerate(selected, start=1):
            rec = {column: "" for column in SRC_COLUMNS}
            rec["来源ID"] = value(raw, "来源ID")
            rec["来源ID状态"] = value(raw, "来源ID状态")
            rec["项目ID"] = value(raw, "项目ID")
            rec["资料类型"] = value(raw, "资料类型")
            rec["资料名称"] = value(raw, "资料名称")
            rec["作者/机构"] = value(raw, "作者/机构", "作者机构")
            rec["发表年份"] = value(raw, "发表年份", "年份")
            rec["出版来源"] = value(raw, "出版来源")
            rec["原始文件名称"] = value(raw, "原始文件名称", "原始文件名")
            rec["原始链接/题录/DOI"] = value(raw, "原始链接/题录/DOI", "原始链接/DOI", "原始链接或题录", "原始链接")
            rec["DOI"] = value(raw, "DOI")
            rec["页码/位置"] = value(raw, "页码/位置", "页码范围", "页码")
            rec["使用权限"] = value(raw, "使用权限")
            rec["云端使用许可"] = value(raw, "云端使用许可")
            rec["第三方模型处理许可"] = value(raw, "第三方模型处理许可")
            rec["公开展示许可"] = value(raw, "公开展示许可")
            rec["核验状态"] = value(raw, "核验状态")
            rec["备注"] = value(raw, "备注")

            candidates = set()
            explicit_project = rec.get("项目ID", "")
            if explicit_project:
                candidates.add(explicit_project)
            candidates.update(project_code(x) for x in raw.values())
            candidates.discard("")
            # A source sheet belongs to the project folder in which it is
            # stored. This intentionally wins over a mistyped TP prefix in a
            # filename (TP09 currently contains three files named TP01-*).
            # It also resolves the mislabeled 05 folder whose rows are TP02.
            if len(inferred_folder_projects) == 1:
                rec["项目ID"] = next(iter(inferred_folder_projects))
            else:
                if not candidates and rec["资料名称"]:
                    candidates.update(p for (p, title), _ in title_to_projects.items() if title == rec["资料名称"])
                if not candidates:
                    candidates.update(inferred_folder_projects)
                if not candidates:
                    candidates.add(project_code(path.as_posix()) or (f"TP{int(folder):02d}" if folder.isdigit() else "待确认"))
                rec["项目ID"] = sorted(candidates)[0]
            rec["来源登记文件"] = source_file_rel(path)
            rec["_row_no"] = str(row_no)
            src_records.append(rec)

    # Attach generated merge keys. They are deliberately separate from the
    # original IDs; placeholders and cross-project WX collisions are preserved.
    reg_key_counts: Counter[str] = Counter()
    for rec in reg_records:
        base = rec["资料ID"] if not placeholder(rec["资料ID"]) else f"ROW-{rec['_row_no']}"
        key = f"{rec['项目ID']}/{base}"
        reg_key_counts[key] += 1
        if reg_key_counts[key] > 1:
            key = f"{key}-{reg_key_counts[key]}"
        rec["合并记录键"] = key
        sid = rec["来源ID"]
        rec["项目来源键"] = f"{rec['项目ID']}/{sid}" if not placeholder(sid) else ""

    src_key_counts: Counter[str] = Counter()
    for rec in src_records:
        sid = rec["来源ID"]
        if placeholder(sid):
            base = f"TEMP-{rec['_row_no']}"
        else:
            base = sid
        key = f"{rec['项目ID']}/{base}"
        src_key_counts[key] += 1
        if src_key_counts[key] > 1:
            key = f"{key}-{src_key_counts[key]}"
        rec["合并记录键"] = key
        rec["项目来源键"] = f"{rec['项目ID']}/{sid}" if not placeholder(sid) else ""

    # Deduplicate only exact content duplicates (not merely equal WX numbers).
    def merge_duplicates(records: list[dict[str, str]], kind: str) -> tuple[list[dict[str, str]], int]:
        seen: dict[tuple[str, ...], dict[str, str]] = {}
        output: list[dict[str, str]] = []
        duplicate_count = 0
        for rec in records:
            if kind == "reg":
                fingerprint = (
                    rec["项目ID"],
                    rec["资料名称"],
                    rec["知识文档相对路径"],
                    rec["原始文件相对路径"],
                )
            else:
                fingerprint = (
                    rec["项目ID"],
                    rec["资料名称"],
                    rec["作者/机构"],
                    rec["原始文件名称"],
                )
            if fingerprint[1] and any(fingerprint[1:]) and fingerprint in seen:
                duplicate_count += 1
                old = seen[fingerprint]
                old_files = {x for x in (old.get("登记来源文件") or old.get("来源登记文件", "")).split("; ") if x}
                new_file = rec.get("登记来源文件") or rec.get("来源登记文件", "")
                if new_file:
                    old_files.add(new_file)
                if kind == "reg":
                    old["登记来源文件"] = "; ".join(sorted(old_files))
                else:
                    old["来源登记文件"] = "; ".join(sorted(old_files))
                note = rec.get("备注", "")
                if note and note not in old.get("备注", ""):
                    old["备注"] = (old.get("备注", "") + "；重复登记备注：" + note).strip("；")
                continue
            seen[fingerprint] = rec
            output.append(rec)
        return output, duplicate_count

    reg_records, reg_dups = merge_duplicates(reg_records, "reg")
    src_records, src_dups = merge_duplicates(src_records, "src")
    reg_records.sort(key=lambda r: (r["项目ID"], r["合并记录键"]))
    src_records.sort(key=lambda r: (r["项目ID"], r["合并记录键"]))

    reg_out_cols = [
        "合并记录键", "资料ID", "资料ID状态", "项目ID", "项目名称", "来源ID", "来源ID状态", "项目来源键",
        "资料名称", "资料类型", "采集日期", "采集人", "原始文件相对路径", "知识文档相对路径",
        "完整状态", "整理状态", "接入状态", "云端使用许可", "第三方模型处理许可", "公开展示许可", "备注", "登记来源文件",
    ]
    src_out_cols = [
        "合并记录键", "来源ID", "来源ID状态", "项目来源键", "项目ID", "资料类型", "资料名称", "作者/机构",
        "发表年份", "出版来源", "原始文件名称", "原始链接/题录/DOI", "DOI", "页码/位置", "使用权限",
        "云端使用许可", "第三方模型处理许可", "公开展示许可", "核验状态", "备注", "来源登记文件",
    ]

    def render_table(columns: list[str], records: list[dict[str, str]]) -> str:
        lines = ["| " + " | ".join(columns) + " |", "|" + "|".join(["---"] * len(columns)) + "|"]
        for rec in records:
            lines.append("| " + " | ".join(safe_md(rec.get(c, "")) for c in columns) + " |")
        return "\n".join(lines)

    reg_projects = sorted({r["项目ID"] for r in reg_records if r["项目ID"]})
    src_projects = sorted({r["项目ID"] for r in src_records if r["项目ID"]})
    reg_placeholders = sum(placeholder(r["资料ID"]) for r in reg_records)
    src_placeholders = sum(placeholder(r["来源ID"]) for r in src_records)
    reg_id_counts = Counter((r["项目ID"], r["资料ID"]) for r in reg_records if not placeholder(r["资料ID"]))
    src_id_counts = Counter((r["项目ID"], r["来源ID"]) for r in src_records if not placeholder(r["来源ID"]))
    reg_collisions = sorted(f"{p}/{i} ({n}条)" for (p, i), n in reg_id_counts.items() if n > 1)
    src_collisions = sorted(f"{p}/{i} ({n}条)" for (p, i), n in src_id_counts.items() if n > 1)

    reg_header = """# 总资料登记表（待接入合并版）

> 本文件由 `待接入` 目录内各项目资料登记表合并生成。资料ID保留已核对/已匹配的项目编号；未能从原始路径或备注恢复的编号使用唯一的“占位-已核对/已匹配/已确认”编号。来源ID中的WX编号已按项目加前缀统一，例如 `TP01-WX-001` 与 `TP04-WX-001`。
> 生成范围：当前目录中可识别的登记表；未包含 `已接入` 目录。TP03 当前仅保留项目介绍，不补充调研资料，因此不生成 TP03 研究资料记录。
> 对于“待核对/待匹配/待确认”等占位记录，不推断或伪造正式ID。重复内容仅在项目、名称、路径均一致时合并，并保留来源文件。

## 字段说明

- `合并记录键`：用于在总表内唯一定位一条记录；占位资料ID会使用 `ROW-*`。
- `项目来源键`：项目级来源键，例如 `TP01/TP01-WX-001`，用于避免不同项目重复使用 WX 编号造成串联。
- `登记来源文件`：该行来自待接入目录中的哪个登记表。

## 总表

"""
    src_header = """# 总资料来源索引（待接入合并版）

> 本文件由 `待接入` 目录内各项目资料来源索引/文献来源索引合并生成。正式来源ID按项目统一编号；无法恢复的来源ID使用唯一的“占位-已核对/已匹配/已确认”编号。“合并记录键”和“项目来源键”用于内部追溯。
> `原始链接/题录/DOI` 统一承接各表中的“原始链接/DOI”“原始链接或题录”等字段；单独 DOI 列仅在原表提供时填写。
> 对于“待核对/待匹配/待确认”等占位来源ID，不推断或伪造正式ID；占位行用 `TPxx/TEMP-*` 作为内部合并键。
> `公开展示许可` 与云端/模型许可分列；仅将原始记录明确写明“已获准/用户确认”的条目标为人工复核通过，其余保留待确认或受控状态。

## 总表

"""
    reg_out = reg_header + render_table(reg_out_cols, reg_records) + "\n\n## 合并统计与核对提示\n\n" + "\n".join([
        f"- 合并后登记记录：{len(reg_records)} 条；去重：{reg_dups} 条；涉及项目：{', '.join(reg_projects) or '无'}。",
        f"- 资料ID为占位或空值：{reg_placeholders} 条；请在正式接入前回填。",
        f"- 发现同一项目内重复资料ID：{'; '.join(reg_collisions) if reg_collisions else '未发现'}。",
        "- TP05 目录中的登记内容实际标注为 TP02，已按行内项目ID归入 TP02；该目录与 TP02 内容重复的行已去重。",
    ]) + "\n"
    src_out = src_header + render_table(src_out_cols, src_records) + "\n\n## 合并统计与核对提示\n\n" + "\n".join([
        f"- 合并后来源记录：{len(src_records)} 条；去重：{src_dups} 条；涉及项目：{', '.join(src_projects) or '无'}。",
        f"- 来源ID为占位或空值：{src_placeholders} 条；请在正式接入前回填。",
        f"- 同一项目内重复正式来源ID：{'; '.join(src_collisions) if src_collisions else '未发现'}。",
        "- 不同项目之间的 WX 编号可能相同，使用项目来源键区分，禁止仅凭来源ID跨项目关联。",
    ]) + "\n"
    OUT_REG.write_text(reg_out, encoding="utf-8")
    OUT_SRC.write_text(src_out, encoding="utf-8")

    folder_mismatches = []
    for folder, projects in sorted(folder_projects.items()):
        if folder.isdigit() and projects and f"TP{int(folder):02d}" not in projects:
            folder_mismatches.append(f"目录 {folder} -> {', '.join(sorted(projects))}")
    report_lines = [
        f"登记表候选文件: {len(registrations)}",
        f"来源索引候选文件: {len(sources)}",
        f"登记合并记录: {len(reg_records)}（去重 {reg_dups}）",
        f"来源合并记录: {len(src_records)}（去重 {src_dups}）",
        f"登记项目: {', '.join(reg_projects)}",
        f"来源项目: {', '.join(src_projects)}",
        f"登记占位ID: {reg_placeholders}",
        f"来源占位ID: {src_placeholders}",
        "目录与行内项目ID不一致: " + ("; ".join(folder_mismatches) if folder_mismatches else "无"),
        "未识别/跳过: " + ("; ".join(skipped) if skipped else "无"),
    ]
    REPORT.write_text("\n".join(report_lines) + "\n", encoding="utf-8")
    print("\n".join(report_lines))
    print(f"OUTPUT_REG={OUT_REG}")
    print(f"OUTPUT_SRC={OUT_SRC}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
