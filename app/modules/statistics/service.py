"""统计分析服务：计划、执行、落库、解释、审核与导出（阶段五）。

分工不可越界：

```
分析计划（结构化，人工可改）
  → 适用条件检查（确定性，不通过就拒绝或降级并写明）
  → 受控统计执行器真实计算（Python 3.13 子进程）
  → StatResult 落库（含计划、诊断、软件版本、数据哈希）
  → 可选：模型只写解释，且解释里的每个数字都要能在 StatResult 里找到
```

任何一步都不允许模型产出统计量。``_ground_interpretation`` 会把解释文本里的数字
抽出来逐一对账，对不上就整体作废——宁可没有解释，也不能有编造的数字。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime
from typing import Any
from uuid import uuid4

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.adapter import LLMAdapter, LLMError
from app.core.config import settings
from app.core.db_models import AnalysisRun, DatasetVersion, Project, Source, SourceVersion, StatResult
from app.modules.statistics import grounding
from app.modules.statistics.cancellation import JobCancelled
from app.modules.statistics.dataset import dataset_profile, infer_variable_schema
from app.modules.statistics.runner import StatisticsError, execute, read_dataset_frame
from app.skills.errors import SkillError
from app.skills.executor import run_skill
from app.skills.loader import load_instructions
from app.skills.registry import enabled_version
from app.skills.schemas.statistical import (
    AnalysisStep,
    StatisticalInterpretationOutput,
)

SKILL_ID = "wenye-statistical-analysis"
PLAN_CONTRACT_INPUT = "stat_plan_input"
PLAN_CONTRACT_OUTPUT = "stat_plan_output"
INTERPRET_CONTRACT_INPUT = "statistical_interpretation_input"
INTERPRET_CONTRACT_OUTPUT = "statistical_interpretation_output"

METHOD_LABELS: dict[str, str] = {
    "descriptive": "描述统计",
    "frequency": "频数分布",
    "crosstab": "交叉分析（卡方）",
    "ttest_ind": "独立样本 t / Welch t",
    "ttest_paired": "配对样本 t",
    "mannwhitney": "Mann-Whitney U",
    "wilcoxon": "Wilcoxon 符号秩",
    "kruskal": "Kruskal-Wallis",
    "anova": "单因素 ANOVA",
    "welch_anova": "Welch ANOVA",
    "correlation": "相关分析",
    "linear_regression": "线性回归",
    "logistic_regression": "Logistic 回归",
    "cronbach_alpha": "Cronbach's α",
    "kmo_bartlett": "KMO 与 Bartlett",
    "efa": "探索性因子分析",
    "sample_size": "样本量计算",
    "adjust_pvalues": "多重比较校正",
}

DEFERRED_METHODS = {"cfa", "sem", "multilevel", "irt", "measurement_invariance", "bayesian", "pingouin"}


class StatError(ValueError):
    def __init__(self, code: str, message: str, *, status_code: int = 400, detail: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.detail = detail or {}


# ---------------------------------------------------------------------------
# 数据集归属与计划
# ---------------------------------------------------------------------------


def _owned_dataset(db: Session, *, user_id: str, project_id: str, dataset_version_id: str) -> tuple[DatasetVersion, Source, SourceVersion]:
    dataset = db.get(DatasetVersion, dataset_version_id)
    version = db.get(SourceVersion, dataset.source_version_id) if dataset else None
    source = db.get(Source, version.source_id) if version else None
    if dataset is None or version is None or source is None:
        raise StatError("DATASET_NOT_FOUND", "数据集版本不存在", status_code=404)
    if source.project_id != project_id or source.owner_user_id != user_id or source.deleted_at is not None:
        raise StatError("DATASET_FORBIDDEN", "数据集不属于当前项目或已删除", status_code=403)
    return dataset, source, version


def _frame_hash(frame: pd.DataFrame) -> str:
    return hashlib.sha256(pd.util.hash_pandas_object(frame, index=True).values.tobytes()).hexdigest()


def _check_deferred(steps: list[dict[str, Any]]) -> None:
    for step in steps:
        method = str(step.get("method") or "")
        if method in DEFERRED_METHODS:
            raise StatError(
                "METHOD_NOT_SUPPORTED",
                f"{method} 属于首期暂缓的高阶模型（CFA/SEM/多层/IRT/测量不变性/贝叶斯），本阶段不提供结果。",
                status_code=422,
            )


def _plan_snapshot(
    *,
    dataset_version_id: str,
    data_hash: str,
    steps: list[dict[str, Any]],
    alpha: float,
    design: str,
    analysis_unit: str,
    estimand: str,
    missing_policy: str,
    multiplicity_family: str,
    random_seed: int | None,
) -> dict[str, Any]:
    return {
        "dataset_version_id": dataset_version_id,
        "data_hash": data_hash,
        "steps": steps,
        "alpha": alpha,
        "design": design,
        "analysis_unit": analysis_unit,
        "estimand": estimand,
        "missing_policy": missing_policy,
        "multiplicity_family": multiplicity_family,
        "random_seed": random_seed,
        "created_at": datetime.utcnow().isoformat(),
        "software_policy": "Python 3.13 + scipy/statsmodels（禁用 pingouin / factor_analyzer）",
    }


def _eligibility(
    frame: pd.DataFrame,
    schema: dict[str, Any],
    step: dict[str, Any],
    *,
    alpha: float,
) -> list[str]:
    """方法适用条件检查。返回问题列表；有问题的方法不执行，不是静默降级。"""

    method = str(step.get("method"))
    params = step.get("params") or {}
    variables = schema.get("variables") or {}
    issues: list[str] = []

    def need(name: str) -> None:
        if name not in frame.columns:
            issues.append(f"变量不存在：{name}")

    if method == "descriptive":
        for name in params.get("variables") or list(frame.columns)[:50]:
            need(str(name))
    elif method == "frequency":
        for name in params.get("variables") or []:
            need(str(name))
    elif method == "crosstab":
        for name in (params.get("row"), params.get("col")):
            need(str(name))
        if params.get("row") and params.get("col"):
            pair = frame[[params["row"], params["col"]]].dropna()
            if pair.shape[0] < 5:
                issues.append("交叉分析有效样本少于 5")
            elif pair[params["row"]].nunique() < 2 or pair[params["col"]].nunique() < 2:
                issues.append("交叉分析的变量至少各需 2 个类别")
    elif method in {"ttest_ind", "mannwhitney", "anova", "welch_anova", "kruskal"}:
        group, outcome = params.get("group"), params.get("outcome")
        need(str(group)); need(str(outcome))
        if group in frame.columns and outcome in frame.columns:
            data = frame[[group, outcome]].dropna()
            counts = data.groupby(group).size()
            if len(counts) < 2:
                issues.append("有效分组少于 2 组")
            if method in {"ttest_ind", "mannwhitney"} and len(counts) != 2:
                issues.append(f"{METHOD_LABELS[method]} 需要恰好 2 组，当前 {len(counts)} 组")
            if method in {"anova", "welch_anova", "kruskal"} and len(counts) < 2:
                issues.append(f"{METHOD_LABELS[method]} 至少需要 2 组")
            if (counts < 2).any():
                issues.append("存在样本量小于 2 的组")
            if method in {"ttest_ind", "anova", "welch_anova"} and len(data) < 6:
                issues.append("参数检验总样本少于 6，结果不稳定")
    elif method == "ttest_paired":
        for name in (params.get("var1"), params.get("var2")):
            need(str(name))
        if params.get("var1") in frame.columns and params.get("var2") in frame.columns:
            if frame[[params["var1"], params["var2"]]].dropna().shape[0] < 3:
                issues.append("有效配对少于 3 对")
    elif method == "wilcoxon":
        for name in (params.get("var1"), params.get("var2")):
            need(str(name))
        if params.get("var1") in frame.columns and params.get("var2") in frame.columns:
            if frame[[params["var1"], params["var2"]]].dropna().shape[0] < 5:
                issues.append("Wilcoxon 有效配对少于 5 对")
    elif method == "correlation":
        variables_list = [str(v) for v in (params.get("variables") or [])]
        if len(variables_list) < 2:
            issues.append("相关分析至少需要两个变量")
        for name in variables_list:
            need(name)
            if name in variables and variables[name].get("measure") == "nominal":
                issues.append(f"变量 {name} 是名义变量，Pearson/Spearman 相关不适用")
    elif method in {"linear_regression", "logistic_regression"}:
        need(str(params.get("outcome")))
        for name in params.get("predictors") or []:
            need(str(name))
        if not params.get("predictors"):
            issues.append("回归至少需要一个自变量")
        if method == "logistic_regression" and params.get("outcome") in frame.columns:
            values = set(pd.to_numeric(frame[params["outcome"]], errors="coerce").dropna().unique())
            if not values.issubset({0.0, 1.0}) or len(values) != 2:
                issues.append("Logistic 回归因变量必须是 0/1 二分类")
        if params.get("outcome") in frame.columns and params.get("predictors"):
            columns = [params["outcome"], *params["predictors"]]
            if all(c in frame.columns for c in columns) and frame[columns].dropna().shape[0] < len(params["predictors"]) + 3:
                issues.append("有效样本不足以估计模型")
    elif method == "cronbach_alpha":
        items = [str(i) for i in (params.get("items") or [])]
        if len(items) < 2:
            issues.append("信度分析至少需要 2 个题项")
        for name in items:
            need(name)
        if len(items) >= 2 and all(i in frame.columns for i in items):
            if frame[items].dropna().shape[0] < 3:
                issues.append("信度分析有效样本少于 3")
    elif method in {"kmo_bartlett", "efa"}:
        items = [str(i) for i in (params.get("items") or [])]
        if len(items) < 3:
            issues.append(f"{METHOD_LABELS[method]} 至少需要 3 个题项")
        for name in items:
            need(name)
        if len(items) >= 3 and all(i in frame.columns for i in items):
            data = frame[items].dropna()
            if data.shape[0] < settings.stats_efa_min_n:
                issues.append(f"有效样本 {data.shape[0]} 少于门槛 {settings.stats_efa_min_n}")
            if data.shape[0] < data.shape[1] * settings.stats_efa_min_item_ratio:
                issues.append(
                    f"样本与题项比 {data.shape[0]}:{data.shape[1]} 低于门槛 {settings.stats_efa_min_item_ratio}:1"
                )
            if method == "efa":
                profile = dataset_profile
                # KMO 在 worker 内计算，这里只做规模门槛；KMO 不达门槛由执行后判定。
                _ = profile
    elif method == "sample_size":
        if not params.get("kind"):
            issues.append("样本量计算需要指定 kind")
    elif method == "adjust_pvalues":
        if not params.get("p_values"):
            issues.append("缺少待校正的 p 值")
    else:
        issues.append(f"不支持的方法：{method}")
    return issues


def _step_result_payload(method: str, result: dict[str, Any]) -> dict[str, Any]:
    return {"method": method, "label": METHOD_LABELS.get(method, method), "result": result}


def plan_analysis(
    db: Session,
    *,
    user_id: str,
    project_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """生成确定性分析计划：变量角色、方法适用条件与门槛，不调用模型。"""

    dataset_version_id = str(payload.get("dataset_version_id") or "")
    _check_deferred(payload.get("steps") or [])
    dataset, source, version = _owned_dataset(db, user_id=user_id, project_id=project_id, dataset_version_id=dataset_version_id)
    frame = read_dataset_frame(dataset.file_path, payload.get("sheet_name"))
    schema = dataset.variable_schema or infer_variable_schema(frame, dataset.field_mapping)
    alpha = float(payload.get("alpha") or 0.05)
    steps = [dict(step) for step in (payload.get("steps") or [])]
    if not steps:
        # 没给步骤时生成最小可执行计划：描述统计 + 每个量表分组信度。
        numeric = [name for name, item in (schema.get("variables") or {}).items() if item.get("measure") == "scale"]
        steps.append({"step_id": "s1", "method": "descriptive", "purpose": "数据概览", "params": {"variables": numeric[:20] or list(frame.columns)[:20]}})
    checks = []
    for step in steps:
        issues = _eligibility(frame, schema, step, alpha=alpha)
        checks.append({"step_id": step.get("step_id"), "method": step.get("method"), "eligible": not issues, "issues": issues})
    return {
        "dataset_version_id": dataset_version_id,
        "data_hash": _frame_hash(frame),
        "rows": int(len(frame)),
        "variable_schema": schema,
        "steps": steps,
        "eligibility": checks,
        "alpha": alpha,
        "design": payload.get("design") or "confirmatory",
        "analysis_unit": payload.get("analysis_unit") or "",
        "estimand": payload.get("estimand") or "",
        "missing_policy": payload.get("missing_policy") or "listwise",
        "multiplicity_family": payload.get("multiplicity_family") or "",
        "warnings": [f"{c['method']}：{'；'.join(c['issues'])}" for c in checks if c["issues"]],
        "notes": [
            "F 检验/ANOVA 显著只说明组间差异，不自动给出具体哪两组不同；需要事后比较请另设步骤并声明多重比较族。",
            "正态性未拒绝不等于满足正态假设；未通过也不自动改用非参数检验，需结合设计与估计目标。",
            "回归与相关结果默认不作因果解释。",
        ],
    }


# ---------------------------------------------------------------------------
# 执行
# ---------------------------------------------------------------------------


def _run_steps(
    frame: pd.DataFrame,
    *,
    steps: list[dict[str, Any]],
    plan: dict[str, Any],
) -> list[dict[str, Any]]:
    outputs: list[dict[str, Any]] = []
    for step in steps:
        method = str(step.get("method"))
        issues = [item for item in (plan.get("eligibility") or []) if item.get("step_id") == step.get("step_id")]
        if issues and issues[0].get("issues"):
            outputs.append({
                "step_id": step.get("step_id"),
                "method": method,
                "label": METHOD_LABELS.get(method, method),
                "status": "not_eligible",
                "reasons": issues[0]["issues"],
                "result": None,
            })
            continue
        params = dict(step.get("params") or {})
        if method == "efa":
            params.setdefault("n_factors", None)
        executed = execute(method, params, frame=frame)
        result = executed["result"]
        if method == "efa":
            kmo = result.get("kmo")
            if kmo is not None and float(kmo) < settings.stats_efa_min_kmo:
                outputs.append({
                    "step_id": step.get("step_id"),
                    "method": method,
                    "label": METHOD_LABELS.get(method, method),
                    "status": "not_eligible",
                    "reasons": [f"KMO={kmo} 低于门槛 {settings.stats_efa_min_kmo}，按方案拒绝执行 EFA"],
                    "result": None,
                })
                continue
        outputs.append({
            "step_id": step.get("step_id"),
            "method": method,
            "label": METHOD_LABELS.get(method, method),
            "status": "completed",
            "result": _step_result_payload(method, result),
            "software_versions": executed.get("software_versions") or {},
            "peak_memory_mb": executed.get("peak_memory_mb"),
            "elapsed_seconds": executed.get("elapsed_seconds"),
            "diagnostics": _diagnostics(method, result),
            "effect_sizes": _effect_sizes(method, result),
            "cautions": _cautions(method, result),
        })
    return outputs


def _diagnostics(method: str, result: dict[str, Any]) -> dict[str, Any]:
    if method in {"ttest_ind", "anova", "welch_anova"}:
        return {"levene_p": result.get("levene_p"), "note": "方差齐性仅作诊断；不因 p 值自动切换检验。"}
    if method == "linear_regression":
        return dict(result.get("diagnostics") or {})
    if method == "logistic_regression":
        return {
            "auc": result.get("auc"),
            "hosmer_lemeshow_p": result.get("hosmer_lemeshow_p"),
            **(result.get("diagnostics") or {}),
        }
    return {}


def _effect_sizes(method: str, result: dict[str, Any]) -> list[dict[str, Any]]:
    mapping = {
        "ttest_ind": [("cohens_d", "Cohen's d"), ("hedges_g", "Hedges' g")],
        "ttest_paired": [("cohens_dz", "Cohen's dz")],
        "mannwhitney": [("rank_biserial", "秩二列相关")],
        "anova": [("eta_squared", "η²")],
        "welch_anova": [("eta_squared", "η²")],
        "kruskal": [("epsilon_squared", "ε²")],
        "crosstab": [("cramers_v", "Cramér's V")],
        "linear_regression": [("r2", "R²"), ("adj_r2", "调整 R²")],
        "logistic_regression": [("mcfadden_r2", "McFadden 伪 R²")],
    }
    items = []
    for key, label in mapping.get(method, []):
        value = result.get(key)
        if value is not None:
            items.append({"name": label, "value": value})
    return items


def _cautions(method: str, result: dict[str, Any]) -> list[str]:
    cautions: list[str] = []
    if method == "crosstab":
        low = result.get("expected_low_ratio")
        if low is not None and float(low) > 0.2:
            cautions.append(f"{round(float(low) * 100, 1)}% 单元格期望频数 < 5；卡方近似不可靠，请参考 Fisher 精确检验或合并类别。")
        if result.get("effective_n") is not None and int(result["effective_n"]) < 40:
            cautions.append("交叉表总样本小于 40，卡方近似不稳定。")
    if method == "ttest_ind":
        levene = result.get("levene_p")
        if levene is not None and float(levene) < 0.05 and result.get("test", "").startswith("Student"):
            cautions.append("Levene 检验提示方差不齐，但当前使用 Student t；请确认是否预先规定 Welch。")
    if method in {"ttest_ind", "ttest_paired", "anova", "welch_anova"}:
        cautions.append("参数检验前提（独立性、近似正态）需结合设计判断；显著不等于实际重要，请优先看效应量与区间。")
    if method == "linear_regression":
        vif = (result.get("diagnostics") or {}).get("vif") or []
        high = [item for item in vif if item.get("vif") is not None and float(item["vif"]) >= 5]
        if high:
            cautions.append("存在 VIF ≥ 5 的自变量：" + "、".join(item["term"] for item in high) + "；系数解释需谨慎。")
        if (result.get("diagnostics") or {}).get("breusch_pagan_p") is not None and float(result["diagnostics"]["breusch_pagan_p"]) < 0.05:
            cautions.append("Breusch-Pagan 检验提示异方差；常规标准误可能低估，请考虑稳健标准误。")
    if method == "logistic_regression":
        if result.get("auc") is not None and float(result["auc"]) < 0.5:
            cautions.append("AUC < 0.5，模型区分度不优于随机，需检查变量方向与数据质量。")
    if method == "cronbach_alpha":
        alpha = result.get("alpha")
        if alpha is not None and float(alpha) < 0.7:
            cautions.append("α 低于 0.7，量表内部一致性不足；不代表量表无效，但不宜据此下强结论。")
    if method == "kmo_bartlett":
        kmo = result.get("kmo")
        if kmo is not None and float(kmo) < 0.6:
            cautions.append("KMO < 0.6，按方案不适合继续做 EFA；本结果只说明可行性，不构成结构效度结论。")
    if method == "efa":
        cautions.append("EFA 是探索性方法，因子数与命名需结合理论与可解释性确认，不能当作验证性证据。")
    return cautions


def _persist_stat_result(
    db: Session,
    *,
    dataset: DatasetVersion,
    plan: dict[str, Any],
    step: dict[str, Any],
    effective_n: int,
    analysis_run_id: str,
) -> StatResult:
    result_block = step.get("result") or {}
    values = {
        "label": result_block.get("label"),
        "result": result_block.get("result"),
        "status": step.get("status"),
        "effect_sizes": step.get("effect_sizes") or [],
        "cautions": step.get("cautions") or [],
    }
    row = StatResult(
        stat_result_id=f"stat_{uuid4().hex[:12]}",
        dataset_version_id=dataset.dataset_version_id,
        query_params={"step_id": step.get("step_id"), **(step.get("params") or {})},
        values=values,
        effective_n=int(effective_n),
        denominator_definition="有效样本按本步骤涉及的变量做列表删除（listwise）后计数。",
        rule_version="v5.0",
        method=str(step.get("method") or ""),
        analysis_plan=plan,
        diagnostics=step.get("diagnostics") or {},
        software_versions=step.get("software_versions") or {},
        dataset_hash=str(plan.get("data_hash") or ""),
        analysis_run_id=analysis_run_id,
    )
    db.add(row)
    db.flush()
    return row


def _effective_n_for(step: dict[str, Any], frame: pd.DataFrame) -> int:
    params = step.get("params") or {}
    columns = []
    for key in ("variables", "predictors", "items"):
        columns.extend(params.get(key) or [])
    for key in ("outcome", "group", "row", "col", "var1", "var2"):
        if params.get(key):
            columns.append(params[key])
    columns = [c for c in columns if c in frame.columns]
    if not columns:
        return int(len(frame))
    return int(frame[columns].dropna().shape[0])


_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")


def _collect_numbers(value: Any, out: list[float]) -> None:
    if isinstance(value, bool) or value is None:
        return
    if isinstance(value, (int, float)):
        number = float(value)
        if math.isfinite(number):
            out.append(number)
        return
    if isinstance(value, dict):
        for item in value.values():
            _collect_numbers(item, out)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_numbers(item, out)


def _ground_interpretation(text: str, allowed: list[float]) -> list[str]:
    """解释文本里的数字必须能在真实结果里找到，否则返回违例描述。"""

    problems: list[str] = []
    for token in _NUMBER_RE.findall(text):
        try:
            number = float(token)
        except ValueError:
            continue
        # 忽略明显的编号、年份、百分比符号外的常规阈值等；阈值需在结果里出现。
        if abs(number) <= 1e-12:
            continue
        matched = False
        for candidate in allowed:
            if abs(candidate - number) <= max(1e-6, abs(candidate) * 0.005):
                matched = True
                break
            # 允许四舍五入后的写法（结果 0.03421 解释里写 0.034）
            if abs(round(candidate, 3) - number) <= 1e-9 or abs(round(candidate, 2) - number) <= 1e-9:
                matched = True
                break
        if not matched:
            problems.append(f"解释中的数值 {token} 未出现在任何 StatResult 中")
    return problems


def _build_interpret_prompt(
    *,
    instructions: str,
    research_question: str,
    plan: dict[str, Any],
    steps: list[dict[str, Any]],
    contract_name: str,
) -> tuple[str, str]:
    facts = []
    for step in steps:
        if step.get("status") != "completed":
            continue
        facts.append({
            "step_id": step.get("step_id"),
            "method": step.get("method"),
            "label": step.get("label"),
            "stat_result_id": step.get("stat_result_id"),
            "result": (step.get("result") or {}).get("result"),
            "effect_sizes": step.get("effect_sizes"),
            "cautions": step.get("cautions"),
            "diagnostics": step.get("diagnostics"),
        })
    system = (
        "你是统计分析解释助手。你面前只有统计执行器已经算好的结果，没有原始数据。\n"
        "硬性规则：\n"
        "1. 只解释给定结果，禁止重新计算、补算、修改任何统计量；解释里出现的每个数字都必须在给定结果里能找到。\n"
        "2. 不得把显著性说成重要性，不得把相关/回归说成因果，不得把 KMO/Bartlett 说成结构效度已成立。\n"
        "3. 每个 step_interpretations 必须引用对应 step_id 与真实 stat_result_id。\n"
        "4. 不确定就写限制，不要补一个看起来合理的数值。\n"
        "5. 只输出一个 JSON 对象，不要 Markdown。\n\n"
        # 字段名里的花括号必须转义：否则 f-string 会把它当成变量元组去求值。
        f"输出契约（{contract_name}）字段：summary, "
        "step_interpretations[{{step_id, stat_result_id, interpretation, caution}}], "
        "method_notes[], conclusion_limits[]。\n"
        f"方法学参考（Skill 指令）：\n{instructions[:6000]}"
    )
    user = json.dumps(
        {
            "research_question": research_question,
            "analysis_plan": {k: plan.get(k) for k in ("dataset_version_id", "alpha", "design", "analysis_unit", "estimand", "missing_policy", "multiplicity_family")},
            "steps": facts,
        },
        ensure_ascii=False,
        indent=2,
    )
    return system, user


async def _interpret(
    db: Session,
    *,
    user_id: str,
    project_id: str,
    research_question: str,
    plan: dict[str, Any],
    steps: list[dict[str, Any]],
    variable_names: list[str] | None = None,
    usage_recorder: Any = None,
) -> dict[str, Any]:
    """调用模型写解释；数值、指标、方向、单位任何一项对不上就整体作废。"""

    try:
        record = enabled_version(db, SKILL_ID)
    except SkillError as exc:
        return {"status": "skipped", "code": exc.code, "message": "统计分析 Skill 未启用，已保留统计表但不生成解释"}
    instructions = load_instructions(record)
    system, user_prompt = _build_interpret_prompt(
        instructions=instructions,
        research_question=research_question,
        plan=plan,
        steps=steps,
        contract_name=INTERPRET_CONTRACT_OUTPUT,
    )
    adapter = LLMAdapter(usage_recorder=usage_recorder)
    if not adapter.enabled:
        return {"status": "skipped", "code": "LLM_NOT_CONFIGURED", "message": "未配置模型服务，统计表照常可用，只是没有文字解释"}
    # 结构不合规允许一次纠正重试（最多 2 次调用）；数值对不上不重试——
    # 那是「编造」，重试只会让模型换个数字继续编。
    parsed: StatisticalInterpretationOutput | None = None
    contract_errors: list[str] = []
    attempts = 0
    prompt = user_prompt
    while attempts < 2 and parsed is None:
        attempts += 1
        try:
            raw = await adapter.generate(system=system, user=prompt, response_format="json_object", max_tokens=settings.llm_extraction_max_tokens)
        except LLMError as exc:
            return {"status": "failed", "code": "LLM_CALL_FAILED", "message": str(exc)}
        if not raw:
            return {"status": "failed", "code": "LLM_EMPTY", "message": "模型未返回内容"}
        try:
            parsed = StatisticalInterpretationOutput(**json.loads(raw))
        except Exception as exc:  # noqa: BLE001
            contract_errors.append(str(exc)[:800])
            prompt = f"{user_prompt}\n\n上一次输出未通过结构校验，请按契约重写：\n{contract_errors[-1]}"
    if parsed is None:
        return {
            "status": "failed",
            "code": "LLM_CONTRACT_INVALID",
            "message": f"模型输出未通过契约（已尝试 {attempts} 次）：{contract_errors[-1] if contract_errors else ''}",
            "issues": contract_errors,
        }
    alpha = float(plan.get("alpha") or 0.05)
    # 逐步骤建指标索引：数字、指标名、方向、单位都只认**该步骤自己**的结果，
    # 不允许「拿别的方法的 p 值给这个 t 值背书」。
    indexes = {str(step.get("step_id")): grounding.build_step_index(step) for step in steps}
    variables = list(variable_names or [])
    problems: list[str] = []
    valid_ids = {str(step.get("step_id")): str(step.get("stat_result_id")) for step in steps if step.get("status") == "completed"}
    for item in parsed.step_interpretations:
        if item.step_id not in valid_ids:
            problems.append(f"引用了不存在的步骤：{item.step_id}")
            continue
        if item.stat_result_id != valid_ids[item.step_id]:
            problems.append(f"步骤 {item.step_id} 引用的 StatResult 不匹配")
        problems.extend(
            grounding.check_text(
                item.interpretation,
                index=indexes[item.step_id],
                variables=variables,
                alpha=alpha,
            )
        )
    summary_index = grounding.global_index([indexes[sid] for sid in valid_ids if sid in indexes], alpha)
    problems.extend(
        grounding.check_text(parsed.summary, index=summary_index, variables=variables, alpha=alpha, semantic=False)
    )
    if problems:
        return {
            "status": "failed",
            "code": "INTERPRETATION_UNGROUNDED",
            "message": "模型解释包含无法在统计结果中找到依据的数值，已整体作废，只保留真实计算结果。",
            "issues": problems[:12],
        }
    return {
        "status": "completed",
        "content": parsed.model_dump(),
        "skill_id": SKILL_ID,
        "skill_version": record.version,
        "contract_attempts": attempts,
    }


async def run_analysis(
    db: Session,
    *,
    user_id: str,
    project: Project,
    payload: dict[str, Any],
    usage_recorder: Any = None,
    with_interpretation: bool = True,
    progress: Any = None,
    is_cancelled: Any = None,
) -> AnalysisRun:
    """执行一次完整的统计分析并落库。

    ``progress(phase, percent)`` 与 ``is_cancelled()`` 供异步任务用：阶段边界上报
    进度，并在每个可中断点检查取消；取消时抛 :class:`JobCancelled`，由任务层回滚
    ——本函数只在最后一次性 commit，中途抛错不会留下半截运行记录。
    """

    def _phase(name: str, percent: int) -> None:
        if progress is not None:
            progress(name, percent)

    def _ensure_alive() -> None:
        if is_cancelled is not None and is_cancelled():
            raise JobCancelled("任务已被取消")

    _phase("validating_inputs", 8)
    project_id = project.project_id
    dataset_version_id = str(payload.get("dataset_version_id") or "")
    steps = [dict(step) for step in (payload.get("steps") or [])]
    _check_deferred(steps)
    dataset, source, version = _owned_dataset(db, user_id=user_id, project_id=project_id, dataset_version_id=dataset_version_id)
    frame = read_dataset_frame(dataset.file_path, payload.get("sheet_name"))
    schema = dataset.variable_schema or infer_variable_schema(frame, dataset.field_mapping)
    plan_preview = plan_analysis(db, user_id=user_id, project_id=project_id, payload=payload)
    plan = _plan_snapshot(
        dataset_version_id=dataset_version_id,
        data_hash=plan_preview["data_hash"],
        steps=steps,
        alpha=float(payload.get("alpha") or 0.05),
        design=str(payload.get("design") or "confirmatory"),
        analysis_unit=str(payload.get("analysis_unit") or ""),
        estimand=str(payload.get("estimand") or ""),
        missing_policy=str(payload.get("missing_policy") or "listwise"),
        multiplicity_family=str(payload.get("multiplicity_family") or ""),
        random_seed=payload.get("random_seed"),
    )
    executed = _run_steps(frame, steps=steps, plan=plan_preview)
    _phase("computing", 55)
    _ensure_alive()
    run_id = f"ar_{uuid4().hex[:12]}"
    persisted: list[dict[str, Any]] = []
    for step in executed:
        if step.get("status") != "completed":
            persisted.append({**step, "stat_result_id": None})
            continue
        source_step = next(item for item in steps if item.get("step_id") == step.get("step_id"))
        n = _effective_n_for(source_step, frame)
        row = _persist_stat_result(db, dataset=dataset, plan=plan, step={**step, "params": source_step.get("params")}, effective_n=n, analysis_run_id=run_id)
        persisted.append({**step, "stat_result_id": row.stat_result_id, "effective_n": n})
    interpretation = {"status": "skipped"}
    if with_interpretation and any(item.get("status") == "completed" for item in persisted):
        _phase("interpreting", 72)
        _ensure_alive()
        interpretation = await _interpret(
            db,
            user_id=user_id,
            project_id=project_id,
            research_question=str(payload.get("research_question") or project.topic or ""),
            plan=plan,
            steps=persisted,
            variable_names=list(schema.keys()),
            usage_recorder=usage_recorder,
        )
    findings = _deterministic_findings(persisted)
    limitations = [
        "所有统计量由 Python 3.13 独立统计环境（scipy/statsmodels）计算；模型只写解释，且解释中的数字已逐一对账。",
        "列表删除后的有效样本逐步记录；缺失机制未检验时，结果可能受缺失影响。",
        "未做因果识别设计，相关与回归不作因果解释。",
        "CFA、SEM、多层模型、IRT、测量不变性与贝叶斯方法暂不支持。",
    ]
    if any(item.get("status") == "not_eligible" for item in persisted):
        limitations.append("存在未通过适用条件检查的方法，相关步骤未执行，原因见各步骤 reasons。")
    output = {
        "status": "completed",
        "analysis_mode": "statistical",
        "research_question": str(payload.get("research_question") or ""),
        "dataset_version_id": dataset_version_id,
        "data_basis": "raw_records",
        "data_hash": plan["data_hash"],
        "rows": int(len(frame)),
        "variable_schema": schema,
        "plan": plan,
        "eligibility": plan_preview["eligibility"],
        "steps": persisted,
        "interpretation": interpretation,
        "core_findings": findings,
        "limitations": limitations,
        "software_versions": next((item.get("software_versions") for item in persisted if item.get("software_versions")), {}),
        "review_status": "PENDING",
    }
    run = AnalysisRun(
        analysis_run_id=run_id,
        project_id=project_id,
        analysis_type="statistical",
        input_versions=[dataset_version_id],
        method=",".join(sorted({str(step.get("method")) for step in steps})),
        parameters={"plan": plan, "steps": steps},
        output_json=output,
        standard_snapshot=None,
        review_status="PENDING",
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    _phase("completed", 100)
    return run


def _deterministic_findings(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """只根据真实结果生成要点，不写任何模型措辞。"""

    findings: list[dict[str, Any]] = []
    for step in steps:
        if step.get("status") != "completed":
            continue
        result = (step.get("result") or {}).get("result") or {}
        method = step.get("method")
        label = step.get("label")
        if method == "crosstab":
            findings.append({"title": f"{label}：χ²({result.get('df')})={result.get('chi2')}", "detail": f"p={result.get('p_value')}，Cramér's V={result.get('cramers_v')}，有效样本 {result.get('effective_n')}。", "stat_result_id": step.get("stat_result_id")})
        elif method in {"ttest_ind", "ttest_paired"}:
            findings.append({"title": f"{label}：t({result.get('df')})={result.get('statistic')}", "detail": f"p={result.get('p_value')}，均值差 {result.get('mean_difference')}，95% CI {result.get('ci95_difference')}。", "stat_result_id": step.get("stat_result_id")})
        elif method in {"anova", "welch_anova"}:
            findings.append({"title": f"{label}：F({result.get('df_between')},{result.get('df_within')})={result.get('statistic')}", "detail": f"p={result.get('p_value')}，η²={result.get('eta_squared')}。", "stat_result_id": step.get("stat_result_id")})
        elif method == "cronbach_alpha":
            findings.append({"title": f"{label}：α={result.get('alpha')}", "detail": f"题项数 {result.get('k_items')}，有效样本 {result.get('n')}。", "stat_result_id": step.get("stat_result_id")})
        elif method == "kmo_bartlett":
            findings.append({"title": f"{label}：KMO={result.get('kmo')}", "detail": f"Bartlett χ²({result.get('df')})={result.get('bartlett_chi2')}，p={result.get('p_value')}。仅表示是否适合继续 EFA。", "stat_result_id": step.get("stat_result_id")})
        elif method == "linear_regression":
            findings.append({"title": f"{label}：R²={result.get('r2')}", "detail": f"F({result.get('df_model')},{result.get('df_resid')})={result.get('f')}，p={result.get('f_p_value')}，n={result.get('n')}。", "stat_result_id": step.get("stat_result_id")})
        elif method == "logistic_regression":
            findings.append({"title": f"{label}：McFadden R²={result.get('mcfadden_r2')}", "detail": f"AUC={result.get('auc')}，n={result.get('n')}，事件数 {result.get('events')}。", "stat_result_id": step.get("stat_result_id")})
        elif method == "correlation":
            pairs = [p for p in (result.get("pairs") or [])][:4]
            if pairs:
                findings.append({"title": f"{label}：{len(result.get('pairs') or [])} 对相关", "detail": "；".join(f"{p['var1']}–{p['var2']} r={p['r']} (p={p['p_value']})" for p in pairs), "stat_result_id": step.get("stat_result_id")})
        elif method == "efa":
            findings.append({"title": f"{label}：{result.get('n_factors')} 个因子", "detail": f"KMO={result.get('kmo')}，累计解释方差 {result.get('cumulative_variance_ratio')}。", "stat_result_id": step.get("stat_result_id")})
        elif method == "descriptive":
            variables = (result.get("variables") or {})
            numeric = [(k, v) for k, v in variables.items() if v.get("mean") is not None][:3]
            if numeric:
                findings.append({"title": f"{label}：{len(variables)} 个变量", "detail": "；".join(f"{k} 均值 {v['mean']}（SD {v['sd']}，n={v['valid_n']}）" for k, v in numeric), "stat_result_id": step.get("stat_result_id")})
        elif method == "frequency":
            findings.append({"title": f"{label}：{len(result.get('variables') or {})} 个变量频数", "detail": "频数只描述本批样本，不能直接推断总体比例。", "stat_result_id": step.get("stat_result_id")})
    return findings


# ---------------------------------------------------------------------------
# 查询、审核与导出
# ---------------------------------------------------------------------------


def _owned_run(db: Session, *, user_id: str, run_id: str) -> tuple[AnalysisRun, Project]:
    run = db.get(AnalysisRun, run_id)
    if run is None:
        raise StatError("ANALYSIS_NOT_FOUND", "分析结果不存在", status_code=404)
    project = db.get(Project, run.project_id)
    if project is None or project.owner_user_id != user_id:
        raise StatError("ANALYSIS_FORBIDDEN", "无权访问该分析结果", status_code=403)
    return run, project


def analyze_payload(run: AnalysisRun) -> dict[str, Any]:
    return {
        "analysis_run_id": run.analysis_run_id,
        "project_id": run.project_id,
        "analysis_type": run.analysis_type,
        "analysis_mode": (run.output_json or {}).get("analysis_mode"),
        "method": run.method,
        "review_status": run.review_status,
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "output": run.output_json,
    }


def review_analysis(db: Session, *, user_id: str, run_id: str, decision: str, note: str = "") -> dict[str, Any]:
    run, _ = _owned_run(db, user_id=user_id, run_id=run_id)
    if decision not in {"ACCEPTED", "REJECTED", "NEEDS_REVISION"}:
        raise StatError("REVIEW_DECISION_INVALID", "审核结论只支持 ACCEPTED / REJECTED / NEEDS_REVISION")
    output = dict(run.output_json or {})
    # 审核时重新核对每一步引用的 StatResult 仍然存在且属于本次运行，避免删除后悬空。
    missing = []
    for step in output.get("steps") or []:
        sid = step.get("stat_result_id")
        if step.get("status") == "completed":
            row = db.get(StatResult, sid) if sid else None
            if row is None or row.analysis_run_id != run_id:
                missing.append(step.get("step_id"))
    if missing:
        raise StatError("STAT_RESULT_MISSING", "以下步骤的统计结果已不存在，不能审核：" + "、".join(missing), status_code=409)
    output["review"] = {"decision": decision, "note": note, "reviewed_at": datetime.utcnow().isoformat()}
    run.output_json = output
    run.review_status = decision
    db.commit()
    db.refresh(run)
    return analyze_payload(run)


def export_markdown(db: Session, *, user_id: str, run_id: str, draft: bool = False) -> tuple[str, str]:
    run, project = _owned_run(db, user_id=user_id, run_id=run_id)
    output = run.output_json or {}
    if not draft and run.review_status not in {"ACCEPTED", "NEEDS_REVISION"}:
        raise StatError("EXPORT_REQUIRES_REVIEW", "正式导出前需人工审核通过（或标记需修订）", status_code=409)
    lines = [
        f"# 统计分析报告：{project.name}",
        "",
        f"> 分析运行：`{run.analysis_run_id}`｜数据版本：`{output.get('dataset_version_id')}`｜数据哈希：`{output.get('data_hash')}`",
        f"> 状态：{run.review_status}｜软件：{json.dumps(output.get('software_versions') or {}, ensure_ascii=False)}",
        *(["> 本文是成果中心归档的**草稿快照**：分析运行尚未审核通过，不得作为正式成果引用。", ""] if draft else []),
        "",
        f"研究问题：{output.get('research_question') or '（未填写）'}",
        "",
        "## 分析计划",
        "",
        f"- 设计类型：{(output.get('plan') or {}).get('design')}",
        f"- 分析单位：{(output.get('plan') or {}).get('analysis_unit') or '—'}",
        f"- 估计目标：{(output.get('plan') or {}).get('estimand') or '—'}",
        f"- 显著性水平：{(output.get('plan') or {}).get('alpha')}",
        f"- 缺失处理：{(output.get('plan') or {}).get('missing_policy')}",
        f"- 多重比较族：{(output.get('plan') or {}).get('multiplicity_family') or '—'}",
        "",
        "## 结果",
        "",
    ]
    for step in output.get("steps") or []:
        lines.append(f"### {step.get('label')}（`{step.get('step_id')}`）")
        lines.append("")
        if step.get("status") != "completed":
            lines.append("未执行：" + "；".join(step.get("reasons") or ["未通过适用条件"]))
            lines.append("")
            continue
        lines.append(f"- StatResult：`{step.get('stat_result_id')}`｜有效样本：{step.get('effective_n')}")
        lines.append(f"- 诊断：{json.dumps(step.get('diagnostics') or {}, ensure_ascii=False)}")
        if step.get("effect_sizes"):
            lines.append("- 效应量：" + "；".join(f"{item['name']}={item['value']}" for item in step["effect_sizes"]))
        if step.get("cautions"):
            lines.append("- 注意：" + "；".join(step["cautions"]))
        lines.append("")
        lines.append("```json")
        lines.append(json.dumps((step.get("result") or {}).get("result"), ensure_ascii=False, indent=2)[:4000])
        lines.append("```")
        lines.append("")
    interpretation = output.get("interpretation") or {}
    lines.append("## 解释（模型辅助，数值已对账）")
    lines.append("")
    if interpretation.get("status") == "completed":
        content = interpretation.get("content") or {}
        lines.append(content.get("summary") or "")
        lines.append("")
        for item in content.get("step_interpretations") or []:
            lines.append(f"- **{item.get('step_id')}**：{item.get('interpretation')} {item.get('caution') or ''}")
        for note in content.get("method_notes") or []:
            lines.append(f"- 方法提示：{note}")
        for limit in content.get("conclusion_limits") or []:
            lines.append(f"- 结论边界：{limit}")
    else:
        lines.append(f"未生成文字解释：{interpretation.get('message') or interpretation.get('code') or '未请求'}")
    lines.append("")
    lines.append("## 限制")
    lines.append("")
    for item in output.get("limitations") or []:
        lines.append(f"- {item}")
    lines.append("")
    lines.append("> 本报告中的统计量来自真实计算并保存为 StatResult；模型只提供解释，不生成数值。")
    return "\n".join(lines), f"{project.name}_统计分析_{run.analysis_run_id}.md"


def list_analyses(db: Session, *, user_id: str, project_id: str) -> list[dict[str, Any]]:
    project = db.get(Project, project_id)
    if project is None or project.owner_user_id != user_id:
        raise StatError("PROJECT_FORBIDDEN", "无权访问该项目", status_code=403)
    rows = db.scalars(
        select(AnalysisRun).where(AnalysisRun.project_id == project_id, AnalysisRun.analysis_type == "statistical").order_by(AnalysisRun.created_at.desc())
    ).all()
    return [analyze_payload(row) for row in rows]


def verify_reproducible(db: Session, *, user_id: str, run_id: str) -> dict[str, Any]:
    """用当前数据重跑计划，对比关键统计量是否一致（数据没换过才应一致）。"""

    run, _ = _owned_run(db, user_id=user_id, run_id=run_id)
    output = run.output_json or {}
    plan = output.get("plan") or {}
    dataset_version_id = str(output.get("dataset_version_id"))
    dataset = db.get(DatasetVersion, dataset_version_id)
    if dataset is None:
        raise StatError("DATASET_NOT_FOUND", "数据集版本已不存在", status_code=404)
    frame = read_dataset_frame(dataset.file_path)
    if _frame_hash(frame) != plan.get("data_hash"):
        return {"reproducible": False, "reason": "数据文件哈希已变化，旧 StatResult 不能按当前数据重放", "current_hash": _frame_hash(frame), "plan_hash": plan.get("data_hash")}
    diffs = []
    for step in output.get("steps") or []:
        if step.get("status") != "completed":
            continue
        row = db.get(StatResult, step.get("stat_result_id"))
        if row is None:
            diffs.append({"step_id": step.get("step_id"), "issue": "StatResult 不存在"})
            continue
        executed = execute(str(row.method), row.query_params, frame=frame)
        old = (row.values or {}).get("result") or {}
        new = executed["result"]
        for key in ("statistic", "p_value", "chi2", "alpha", "kmo", "r2", "auc", "mean_difference"):
            if key in old and key in new and old[key] is not None and new[key] is not None:
                if abs(float(old[key]) - float(new[key])) > max(1e-8, abs(float(old[key])) * 1e-6):
                    diffs.append({"step_id": step.get("step_id"), "field": key, "old": old[key], "new": new[key]})
    return {"reproducible": not diffs, "differences": diffs, "data_hash": plan.get("data_hash")}
