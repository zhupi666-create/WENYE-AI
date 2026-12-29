"""Build fingerprint for the running backend.

`/api/v1/health` used to answer a bare ``{"status": "ok"}``, which is true for
both a freshly built image and a three-week-old one.  That made it impossible
to tell why the cloud copy lagged behind the local copy: the ZIP had been
extracted, the API was healthy, and yet the new features were simply not
there because nobody had rebuilt the images.

Every health response now carries ``build_id``: a short hash over the normalised
contents of every Python file under ``app/``.  The package builder writes the
same value into ``BUILD_MANIFEST.json``, and ``scripts/deploy_check.py``
compares the three states that can drift apart:

    包内（manifest） -> 服务器磁盘（解压后） -> 运行中的容器（/health）

Line endings and a UTF-8 BOM are normalised before hashing so that a Windows
checkout and a Linux container of identical code produce the identical id.
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path

# Bumped by hand whenever a delivery package ships.  Keep it in sync with
# docs/RELEASE_*.md so the answer to "which build is live?" is one glance.
PACKAGE_VERSION = "2026.12.15-r12"
APP_VERSION = "2.0.0-mvp"


def project_root() -> Path:
    """Repository root, whether run from source or from ``/app`` in Docker."""

    return Path(__file__).resolve().parents[2]


def normalised_digest(path: Path) -> str:
    """Return a 12-char SHA-256 over BOM-free, LF-only file contents."""

    data = path.read_bytes()
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    data = data.replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()[:12]


@lru_cache(maxsize=1)
def backend_hashes() -> dict[str, str]:
    """Hash every ``app/**/*.py`` file, keyed by POSIX relative path."""

    root = project_root()
    app_dir = root / "app"
    if not app_dir.is_dir():
        return {}
    hashes: dict[str, str] = {}
    for path in sorted(app_dir.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        hashes[path.relative_to(root).as_posix()] = normalised_digest(path)
    return hashes


@lru_cache(maxsize=1)
def build_id() -> str:
    """Collapse :func:`backend_hashes` into one comparable identifier."""

    hashes = backend_hashes()
    if not hashes:
        return "unknown"
    payload = "\n".join(f"{name}:{digest}" for name, digest in sorted(hashes.items()))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


@lru_cache(maxsize=1)
def frontend_asset() -> str:
    """Name of the hashed JS bundle in ``frontend/dist`` when it ships along.

    The API image does not carry the frontend, so this is normally ``""`` in
    Docker.  It is filled in for single-process deployments where uvicorn also
    serves ``/assets``.
    """

    index = project_root() / "frontend" / "dist" / "index.html"
    if not index.is_file():
        return ""
    try:
        html = index.read_text(encoding="utf-8")
    except OSError:
        return ""
    marker = "/assets/"
    start = html.find(marker)
    if start == -1:
        return ""
    start += len(marker)
    end = html.find('"', start)
    if end == -1:
        return ""
    return html[start:end]
