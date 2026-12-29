"""阶段六A：六项专业 Skill 的清单、契约与双能力。

只检查磁盘上的包与契约注册表，不触碰注册状态——状态核查由
``verification/phase6a/check_skills.py`` 对真实库执行，避免测试改动运行环境。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.skills.registry import compute_content_hash, iter_skill_packages, read_manifest
from app.skills.schemas import get_input_contract, get_output_contract

PROJECT_ROOT = Path(__file__).resolve().parent.parent

SKILLS = {
    "wenye-research-design",
    "wenye-interview-design",
    "wenye-survey-design",
    "wenye-qualitative-coding",
    "wenye-statistical-analysis",
    "wenye-mixed-methods",
}

TEAM_BASELINE = {
    ("wenye-research-design", "1.0.0"): "ea7ddbe6ae50af0f",
    ("wenye-research-design", "1.1.0"): "a67604cb83a4d433",
    ("wenye-interview-design", "1.0.0"): "92c17e4b468c6077",
    ("wenye-qualitative-coding", "1.0.0"): "82da47a132183fcd",
}


def _packages() -> dict[tuple[str, str], Path]:
    return {(package.parent.name, package.name): package for package in iter_skill_packages()}


def test_six_professional_skills_are_present() -> None:
    present = {skill_id for skill_id, _version in _packages()}
    assert SKILLS <= present, f"缺少 Skill：{SKILLS - present}"


def test_every_contract_name_resolves() -> None:
    for (skill_id, version), package in _packages().items():
        manifest = read_manifest(package)
        tasks = [("primary", manifest.input_contract, manifest.output_contract)] + [
            (item.task, item.input_contract, item.output_contract) for item in manifest.contracts
        ]
        for task_name, input_name, output_name in tasks:
            assert get_input_contract(input_name) is not None, f"{skill_id}@{version} 的能力 {task_name} 输入契约未注册"
            assert get_output_contract(output_name) is not None, f"{skill_id}@{version} 的能力 {task_name} 输出契约未注册"


def test_mixed_methods_1_2_0_keeps_both_abilities() -> None:
    package = _packages()[("wenye-mixed-methods", "1.2.0")]
    manifest = read_manifest(package)
    assert set(manifest.contract_tasks) == {"primary", "design"}
    design = manifest.contract_for("design")
    primary = manifest.contract_for("primary")
    assert (design.input_contract, design.output_contract) == (
        "mixed_methods_design_input",
        "mixed_methods_design_output",
    )
    assert (primary.input_contract, primary.output_contract) == (
        "mixed_methods_integration_input",
        "mixed_methods_integration_output",
    )
    skill_md = (package / "SKILL.md").read_text(encoding="utf-8")
    assert "研究设计" in skill_md and "实证整合" in skill_md


def test_mixed_methods_old_versions_keep_single_contract() -> None:
    packages = _packages()
    for version, expected in (("1.0.0", "mixed_methods_design_input"), ("1.1.0", "mixed_methods_integration_input")):
        manifest = read_manifest(packages[("wenye-mixed-methods", version)])
        assert manifest.contract_tasks == ["primary"]
        assert manifest.input_contract == expected


def test_unknown_contract_task_is_rejected() -> None:
    from app.skills.manifest import ManifestInvalid

    manifest = read_manifest(_packages()[("wenye-mixed-methods", "1.2.0")])
    with pytest.raises(ManifestInvalid):
        manifest.contract_for("integration")


def test_team_owned_skill_files_are_unchanged() -> None:
    packages = _packages()
    for (skill_id, version), prefix in TEAM_BASELINE.items():
        digest = compute_content_hash(packages[(skill_id, version)])
        assert digest.startswith(prefix), f"{skill_id}@{version} 内容已变化：{digest[:16]}"


def test_statistical_skill_does_not_promise_unsupported_methods() -> None:
    """统计 Skill 只能写「能做什么」，不能把 CFA/SEM 说成已实现。"""

    text = (_packages()[("wenye-statistical-analysis", "1.0.0")] / "SKILL.md").read_text(encoding="utf-8")
    for keyword in ("CFA", "SEM"):
        if keyword in text:
            assert any(marker in text for marker in ("未实现", "暂缓", "不支持", "not_supported")), (
                f"SKILL.md 提到 {keyword} 却没有标注不支持"
            )
