"""阶段一 P0 部署缺陷回归测试：Skill 定义必须随镜像发布。

覆盖：
1. Dockerfile 复制 skill_definitions 且 SKILLS_ROOT 指向镜像内路径；
2. .dockerignore 不排除该目录；compose 不使用宿主机挂载；
3. 全量包与增量更新脚本都包含 skill_definitions；
4. 容器内自检脚本能识别「目录缺失」与「目录存在」两种状态；
5. 启动自动登记只登记、不启用；
6. Skill 出域开关不影响原有 DeepSeek 调用路径。
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from app.core.config import PROJECT_ROOT, settings
from app.core.database import SessionLocal
from app.core.db_models import SkillVersion
from app.main import _sync_skills_on_startup
from app.skills.errors import SkillDisabled
from app.skills.registry import set_status, sync_registry


DOCKERFILE = PROJECT_ROOT / "Dockerfile"
DOCKERIGNORE = PROJECT_ROOT / ".dockerignore"
COMPOSE = PROJECT_ROOT / "docker-compose.yml"
VERIFY_SCRIPT = PROJECT_ROOT / "scripts" / "verify_skills_runtime.py"


def test_dockerfile_ships_skill_definitions() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "COPY skill_definitions ./skill_definitions" in text
    assert "SKILLS_ROOT=/app/skill_definitions" in text
    # 构建前必须能编译 app；Skill 目录应在 COPY app 之后一起进入镜像
    assert text.index("COPY app ./app") < text.index("COPY skill_definitions")


def test_dockerignore_does_not_exclude_skill_definitions() -> None:
    lines = [
        line.strip()
        for line in DOCKERIGNORE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert "skill_definitions" not in lines
    assert not any(item.startswith("skill_definitions") for item in lines)


def test_compose_reads_skills_from_image_not_host_mount() -> None:
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    for service_name in ("api", "worker"):
        service = compose["services"][service_name]
        env = service["environment"]
        assert env["SKILLS_ROOT"] == "/app/skill_definitions"
        assert env["SKILLS_ENABLED"] == "${SKILLS_ENABLED:-true}"
        # 出域必须默认关闭，敏感资料仍需授权
        assert env["EXTERNAL_CALLS_ENABLED"] == "${EXTERNAL_CALLS_ENABLED:-false}"
        assert env["DEFAULT_ALLOW_LLM"] == "${DEFAULT_ALLOW_LLM:-false}"
        assert env["DEFAULT_ALLOW_CLOUD"] == "${DEFAULT_ALLOW_CLOUD:-false}"
        volumes = service.get("volumes") or []
        assert not any("skill_definitions" in str(item) for item in volumes), (
            "明确不采用宿主机目录挂载方案"
        )


def test_package_scripts_include_skill_definitions() -> None:
    update_script = (PROJECT_ROOT / "scripts" / "package_update.ps1").read_text(encoding="utf-8")
    assert "'skill_definitions'" in update_script

    deploy_script = (PROJECT_ROOT / "scripts" / "package_deploy.py").read_text(encoding="utf-8")
    assert '"skill_files"' in deploy_script
    excluded = deploy_script.split("EXCLUDED_DIRS = {", 1)[1].split("}", 1)[0]
    assert "skill_definitions" not in excluded


def _run_verify(skills_root: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(VERIFY_SCRIPT), *args],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        env={
            **__import__("os").environ,
            "SKILLS_ENABLED": "true",
            "SKILLS_ROOT": skills_root,
            "PYTHONPATH": str(PROJECT_ROOT),
        },
    )


def test_verify_script_flags_missing_directory() -> None:
    sandbox = settings.storage_path / "_test_deploy" / uuid4().hex
    sandbox.mkdir(parents=True, exist_ok=True)
    try:
        missing = sandbox / "not_there"
        result = _run_verify(str(missing), "--no-db")
        assert result.returncode == 1
        assert "SKILLS_ROOT 不存在" in result.stdout
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)


def test_verify_script_passes_on_real_packages() -> None:
    result = _run_verify(str(settings.skills_path), "--no-db")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "packages=" in result.stdout


def test_startup_sync_registers_without_enabling(monkeypatch: pytest.MonkeyPatch) -> None:
    root = settings.storage_path / "_test_deploy" / uuid4().hex
    skill_id = f"deploy-check-{uuid4().hex[:6]}"
    package = root / skill_id / "1.0.0"
    package.mkdir(parents=True, exist_ok=True)
    (package / "manifest.json").write_text(
        json.dumps(
            {
                "skill_id": skill_id,
                "version": "1.0.0",
                "description": "部署自检用 Skill",
                "methodology": "test",
                "status": "draft",
                "license": "MIT",
                "input_contract": "research_design_input",
                "output_contract": "research_design_output",
                "allowed_tools": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "SKILL.md").write_text("# 部署自检\n", encoding="utf-8")

    monkeypatch.setattr(settings, "skills_root", str(root), raising=False)
    monkeypatch.setattr(settings, "skills_enabled", True, raising=False)
    monkeypatch.setattr(settings, "skills_auto_sync_on_startup", True, raising=False)

    try:
        _sync_skills_on_startup()
        with SessionLocal() as db:
            record = (
                db.query(SkillVersion)
                .filter(SkillVersion.skill_id == skill_id, SkillVersion.version == "1.0.0")
                .one()
            )
            assert record.status == "registered", "启动自动登记不得自动启用 Skill"
            assert record.status != "enabled"

            # 未启用即不可执行：与阶段一“管理员显式启用”规则一致
            with pytest.raises(SkillDisabled):
                from app.skills.registry import enabled_version

                enabled_version(db, skill_id)

            # 管理员启用后状态才变化，且哈希不变
            before_hash = record.content_hash
            set_status(db, record.skill_version_id, "enabled", reviewer="test", note="部署验收")
            db.refresh(record)
            assert record.status == "enabled"
            assert record.content_hash == before_hash

            # 再同步一次应判为 unchanged，不产生冲突
            result = sync_registry(db, root=root)
            assert result.conflicts == []
            assert f"{skill_id}@1.0.0" in (result.unchanged or [])
    finally:
        with SessionLocal() as db:
            db.query(SkillVersion).filter(SkillVersion.skill_id == skill_id).delete()
            db.commit()
        shutil.rmtree(root, ignore_errors=True)


def test_skill_switches_do_not_gate_existing_llm_paths() -> None:
    """新增开关只能约束 Skill 出域，不能拦截原有 DeepSeek 业务调用。"""

    for relative in ("app/agent/adapter.py", "app/modules/m3_analysis_artifacts/service.py"):
        text = (PROJECT_ROOT / relative).read_text(encoding="utf-8")
        for flag in ("external_calls_enabled", "default_allow_llm", "default_allow_cloud"):
            assert flag not in text, f"{relative} 不应读取 Skill 出域开关 {flag}"
