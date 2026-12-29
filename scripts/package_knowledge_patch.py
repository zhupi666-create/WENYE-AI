"""Package authorized knowledge resources omitted from the current update ZIP.

The manifest is the source of truth for publication and verification.  This
script deliberately includes only enabled, published, verified resources that
exist locally and are not already present in the base update package.
"""

from __future__ import annotations

import argparse
import json
import zipfile
from collections import Counter
from pathlib import Path, PurePosixPath
from time import localtime


PUBLISHED_PERMISSION = {"published", "公开资料", "公开", "已授权"}
VERIFIED_STATUS = {"PASSED", "已核验", "通过", "published"}


def _resource_arcname(relative_path: str) -> str:
    """Return a safe, UTF-8 ZIP path rooted at ``resources/``."""

    rel = PurePosixPath(str(relative_path).replace("\\", "/"))
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError(f"非法资源相对路径：{relative_path}")
    return (PurePosixPath("resources") / rel).as_posix()


def build_patch(root: Path, *, base_package: Path, output: Path) -> dict[str, object]:
    manifest_path = root / "resources" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    resources = list(manifest.get("resources", []))

    base_names: set[str] = set()
    if base_package.exists():
        with zipfile.ZipFile(base_package) as archive:
            base_names = set(archive.namelist())

    eligible = [
        item
        for item in resources
        if bool(item.get("enabled"))
        and str(item.get("permission_status", "")) in PUBLISHED_PERMISSION
        and str(item.get("verification_status", "")) in VERIFIED_STATUS
    ]

    selected: list[tuple[dict[str, object], Path, str]] = []
    already_present: list[str] = []
    missing_local: list[str] = []
    for item in eligible:
        relative = str(item.get("relative_path", ""))
        arcname = _resource_arcname(relative)
        source = root / "resources" / Path(relative)
        if not source.is_file():
            missing_local.append(arcname)
        elif arcname in base_names:
            already_present.append(arcname)
        else:
            selected.append((item, source, arcname))

    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for _, source, arcname in sorted(selected, key=lambda row: row[2]):
            # Set the UTF-8 flag explicitly; ``zipfile`` also marks all
            # non-ASCII names as UTF-8.  The one ASCII-only filename is
            # byte-identical under UTF-8 and needs no flag.
            info = zipfile.ZipInfo(arcname)
            info.date_time = localtime(source.stat().st_mtime)[:6]
            info.compress_type = zipfile.ZIP_DEFLATED
            info.flag_bits |= 0x800
            archive.writestr(info, source.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)

    disabled = [item for item in resources if not bool(item.get("enabled"))]
    disabled_by_type = Counter(str(item.get("resource_type", "unknown")) for item in disabled)
    package_names = base_names | {arcname for _, _, arcname in selected}
    expected_tokens = [("TP01_", number) for number in (1, 3, 4, 5)] + [("TP04_", number) for number in (3, 4, 5, 6, 7)]
    expected_present = [
        any(f"{case}" in name and f"WX-{number:03d}_" in name for name in package_names)
        for case, number in expected_tokens
    ]
    return {
        "manifest_resources": len(resources),
        "eligible_resources": len(eligible),
        "selected_resources": len(selected),
        "already_in_base_package": len(already_present),
        "missing_local_files": len(missing_local),
        "disabled_resources": len(disabled),
        "disabled_by_type": dict(sorted(disabled_by_type.items())),
        "selected_paths": [arcname for _, _, arcname in sorted(selected, key=lambda row: row[2])],
        "missing_local_paths": sorted(missing_local),
        "nine_expected_present": all(expected_present),
        "nine_expected_checks": dict(
            (f"{case}_WX-{number:03d}", present)
            for (case, number), present in zip(expected_tokens, expected_present)
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-package", type=Path, default=Path("wenye_ai_update.zip"))
    parser.add_argument("--output", type=Path, default=Path("wenye_ai_knowledge_patch.zip"))
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    base = args.base_package if args.base_package.is_absolute() else root / args.base_package
    output = args.output if args.output.is_absolute() else root / args.output
    result = build_patch(root, base_package=base, output=output)
    result["output"] = str(output)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
