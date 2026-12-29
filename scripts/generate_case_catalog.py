"""Create a sanitized case catalog from the read-only source archive."""

import json
import re
from pathlib import Path
from html.parser import HTMLParser


class TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self.row: list[str] | None = None
        self.parts: list[str] = []
        self.in_cell = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr": self.row = []
        if tag in {"td", "th"} and self.row is not None: self.parts = []; self.in_cell = True

    def handle_data(self, data: str) -> None:
        if self.in_cell: self.parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th"} and self.row is not None and self.in_cell:
            self.row.append(re.sub(r"\s+", " ", "".join(self.parts)).strip()); self.in_cell = False
        if tag == "tr" and self.row is not None:
            if any(self.row): self.rows.append(self.row)
            self.row = None


def parse_tables(path: Path) -> list[dict[str, str]]:
    parser = TableParser(); parser.feed(path.read_text(encoding="utf-8"))
    headers = [re.sub(r"\s+", "", item) for item in parser.rows[0]]
    return [{headers[i]: (row[i] if i < len(row) else "") for i in range(len(headers))} for row in parser.rows[1:]]


SOURCE = Path(__file__).resolve().parents[2] / "知识库/成员1/2项目档案表.md"
TARGET = Path(__file__).resolve().parents[1] / "resources/cases/baijiezhiyi/project_profiles/case_catalog.json"
OVERRIDES = Path(__file__).resolve().parents[1] / "resources/cases/baijiezhiyi/project_profiles/case_review_overrides.json"
MANIFEST = Path(__file__).resolve().parents[1] / "resources/manifest.json"


def value(row: dict[str, str], *names: str) -> str:
    normalized = {"".join(str(k).split()): str(v or "").strip() for k, v in row.items()}
    for name in names:
        if name in normalized:
            return normalized[name]
    return ""


def main() -> None:
    if not SOURCE.exists():
        raise SystemExit(f"source archive not found: {SOURCE}")
    overrides = json.loads(OVERRIDES.read_text(encoding="utf-8")) if OVERRIDES.exists() else {}
    items = []
    for row in parse_tables(SOURCE):
        case_id = value(row, "项目ID")
        if not re.fullmatch(r"TP\d{2}", case_id):
            continue
        override = overrides.get(case_id, {})
        verification = override.get("verification_status") or value(row, "核验状态") or "待核验"
        permission = override.get("permission_status", "case_restricted")
        authorized = bool(override.get("authorized", False))
        items.append(
            {
                "case_id": case_id,
                "title": value(row, "项目名称"),
                "category": value(row, "非遗类别"),
                "level": value(row, "非遗级别（国家级/省级/市级/县级"),
                "province": value(row, "所在省"),
                "city": value(row, "所在市"),
                "town": value(row, "所在乡镇"),
                "region": value(row, "区域(东中西部)"),
                "history": value(row, "历史渊源（80-150字）"),
                "craft": value(row, "技艺特点（100-200字）"),
                "value": value(row, "当代价值（60-120字）"),
                "status": value(row, "存续现状（60-100字）"),
                "source_reference": value(row, "资料来源（方志馆、期刊、报纸等）"),
                "verification_status": verification,
                "verification_basis": override.get("verification_basis", "原始档案状态"),
                "permission_status": permission,
                "authorized": authorized,
                "enabled": verification in {"已核验", "通过", "PASSED"} and authorized and permission in {"公开资料", "公开", "published", "已授权"},
                "summary": value(row, "历史渊源（80-150字）")[:160],
            }
        )
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    if MANIFEST.exists():
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        profile = next((item for item in manifest.get("resources", []) if item.get("relative_path") == "cases/baijiezhiyi/project_profiles/case_catalog.json"), None)
        if profile is not None:
            authorized = any(item["enabled"] for item in items)
            profile["enabled"] = authorized
            profile["permission_status"] = "published" if authorized else "case_restricted"
            profile["verification_status"] = "PASSED"
        MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"records": len(items), "enabled": sum(item["enabled"] for item in items), "target": str(TARGET)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
