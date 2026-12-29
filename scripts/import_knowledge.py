"""Import only resources listed by the explicit publication manifest.

Examples (run from the repository root):
    python scripts/import_knowledge.py --dry-run
    python scripts/import_knowledge.py --mode dialect
    python scripts/import_knowledge.py --mode all
"""

import argparse
import json
import sys
from pathlib import Path


# Allow ``python scripts/import_knowledge.py`` to work from the repository
# root as documented, while remaining compatible with the container's
# ``PYTHONPATH=/app`` deployment setting.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.database import SessionLocal, init_db
from app.knowledge.service import import_resources


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["all", "professional", "rules", "case", "dialect", "standards", "cases"], default="all")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--path", help="只导入 manifest 中指定的相对路径")
    args = parser.parse_args()
    mode = {"dialect": "professional", "standards": "rules", "cases": "case"}.get(args.mode, args.mode)
    init_db()
    db = SessionLocal()
    try:
        report = import_resources(db, mode=mode, dry_run=args.dry_run, relative_path=args.path)
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        db.close()


if __name__ == "__main__":
    main()
