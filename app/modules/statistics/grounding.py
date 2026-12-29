"""解释文本的指标级核验。

阶段五第一版只检查「解释里的数字能不能在结果里找到」。那挡得住凭空编造，挡不住
**张冠李戴**：把均值差写成 t 值、把 p=0.46 说成「显著」、把 0.36 写成 36%。
这里把核验细到五项：

1. **变量**：``snake_case`` 形态的变量名必须出现在本次数据集的字段里；
2. **指标**：``t=…``、``p=…``、``R²=…`` 里的指标名必须与该步骤真实存在的指标对应；
3. **数值**：数值必须能在该步骤的结果里找到（含四舍五入写法）；
4. **方向**：「高于/低于」「正相关/负相关」必须与差值和系数的符号一致；
5. **单位**：写成百分数的数值必须有对应的比例字段（比例 ×100），反之亦然；
6. **显著性**：文本说「显著/不显著」必须与 p 值相对 alpha 的结论一致。

所有判定都基于**该步骤自己的** StatResult，不用全局数字池——否则一步的 t 值可以
被另一部的 p 值「认证」。
"""

from __future__ import annotations

import re
from typing import Any, Iterable

# 指标名 → 在结果里对应的字段名片段。用片段而不是精确名，是因为不同方法里
# 同一个指标叫法不同（p_value / f_p_value / bartlett_p）。
# 精确字段名，不做子串匹配：``f`` 这类单字母指标若按子串匹配，会把
# ``ci95_difference`` 里的 f 也当成 F 值，核验立刻失效。
METRIC_FIELDS: dict[str, tuple[str, ...]] = {
    "p_value": ("p_value", "bartlett_p", "f_p_value"),
    "t": ("statistic", "t_stat", "t"),
    "f": ("f_stat", "f"),
    "chi2": ("chi2", "bartlett_chi2"),
    "df": ("df", "df_between", "df_within", "df_model", "df_resid"),
    "r": ("r", "pearson_r"),
    "r2": ("r_squared", "r2"),
    "alpha": ("alpha",),
    "cohens_d": ("cohens_d",),
    "eta_squared": ("eta_squared",),
    "kmo": ("kmo",),
    "cramers_v": ("cramers_v",),
    "auc": ("auc",),
    "mcfadden_r2": ("mcfadden_r2",),
    "mean_difference": ("mean_difference",),
    "n": ("n",),
}

# 指标在中文/符号里的写法。顺序有意义：先长后短，避免 "R2" 被 "r" 抢先匹配。
METRIC_PATTERNS: tuple[tuple[str, str], ...] = (
    ("mcfadden_r2", r"McFadden\s*R²?"),
    ("cohens_d", r"Cohen'?s?\s*d"),
    ("cramers_v", r"Cram[ée]r'?s?\s*V"),
    ("eta_squared", r"η²|eta\s*squared"),
    ("mean_difference", r"均值差|均数差|平均数差"),
    ("r2", r"R²|R2|决定系数"),
    ("kmo", r"KMO"),
    ("auc", r"AUC"),
    ("chi2", r"χ²|χ2|卡方"),
    ("alpha", r"Cronbach'?s?\s*α|Cronbach|α|alpha"),
    ("p_value", r"p\s*[-_ ]?值|p\s*value|(?<![A-Za-z])p(?![A-Za-z])"),
    ("cohens_d", r"(?<![A-Za-z])d(?![A-Za-z])"),
    ("t", r"(?<![A-Za-z])t(?![A-Za-z])"),
    ("f", r"(?<![A-Za-z])F(?![A-Za-z])"),
    ("r", r"(?<![A-Za-z])r(?![A-Za-z])"),
    ("df", r"自由度|(?<![A-Za-z])df(?![A-Za-z])"),
    ("n", r"样本量|有效样本"),
)

NUMBER = r"-?\d+(?:\.\d+)?"
# 「指标 = 数值」：允许等号、全角等号、冒号，也允许空格分隔。
METRIC_VALUE_RE = re.compile(
    r"(?P<name>" + "|".join(f"(?:{pattern})" for _, pattern in METRIC_PATTERNS) + r")\s*[=＝:：]?\s*(?P<num>" + NUMBER + r")(?P<pct>\s*%)?"
)
PLAIN_NUMBER_RE = re.compile(NUMBER + r"(?P<pct>\s*%)?")

# 允许出现在解释里的英文标识符（方法名、指标、约定缩写），不算变量名。
IDENTIFIER_WHITELIST = {
    "cohen", "cronbach", "bartlett", "kmo", "efa", "auc", "mcfadden", "cramer",
    "spearman", "pearson", "kendall", "welch", "anova", "mann", "whitney", "wilcoxon",
    "kruskal", "wallis", "logistic", "linear", "bonferroni", "holm", "fdr", "bh",
    "ms", "sd", "se", "ci", "or", "rr", "ols", "vif", "dw", "bp", "stat_result",
}

SIGNIFICANT_WORDS = re.compile(r"显著")
NEGATED_SIGNIFICANCE = re.compile(r"(不|无|未|没有|谈不上|非)\s*显著|未达显著|边缘显著|边际显著")
HIGHER_WORDS = re.compile(r"高于|大于|更高|偏高|上升")
LOWER_WORDS = re.compile(r"低于|小于|更低|偏低|下降")
POSITIVE_WORDS = re.compile(r"正相关|正向|为正")
NEGATIVE_WORDS = re.compile(r"负相关|负向|为负")


def numeric_leaves(node: Any, prefix: str = "") -> list[tuple[str, float]]:
    """把结果里的数值拍平成 ``(字段路径, 值)``，忽略布尔与字符串。"""

    leaves: list[tuple[str, float]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            leaves.extend(numeric_leaves(value, f"{prefix}.{key}" if prefix else str(key)))
    elif isinstance(node, (list, tuple)):
        for index, value in enumerate(node):
            leaves.extend(numeric_leaves(value, f"{prefix}[{index}]"))
    elif isinstance(node, bool):
        return leaves
    elif isinstance(node, (int, float)):
        leaves.append((prefix, float(node)))
    return leaves


def build_step_index(step: dict[str, Any]) -> dict[str, Any]:
    """为一个步骤建立「指标 → 真实取值」索引。"""

    leaves: list[tuple[str, float]] = []
    leaves.extend(numeric_leaves((step.get("result") or {}).get("result")))
    leaves.extend(numeric_leaves(step.get("effect_sizes")))
    leaves.extend(numeric_leaves(step.get("diagnostics")))

    metrics: dict[str, list[float]] = {}
    for metric, fields in METRIC_FIELDS.items():
        values = [
            value
            for path, value in leaves
            if _leaf_key(path) in fields
        ]
        if values:
            metrics[metric] = values
    # 方法自身没有的指标不能凭空出现：显式记下缺失，供核验时区分「写错指标」与
    # 「这个步骤根本没有该指标」。
    present = set(metrics)
    return {
        "step_id": str(step.get("step_id")),
        "method": str(step.get("method") or ""),
        "metrics": metrics,
        "all_values": [value for _, value in leaves],
        "missing_metrics": sorted(set(METRIC_FIELDS) - present),
    }


def _leaf_key(path: str) -> str:
    """字段路径的最后一段（去掉列表下标），用于精确匹配指标字段名。"""

    tail = re.sub(r"\[\d+\]", "", path).split(".")[-1]
    return tail.strip().lower()


def _close(candidate: float, number: float) -> bool:
    tolerance = max(1e-6, abs(candidate) * 0.005)
    if abs(candidate - number) <= tolerance:
        return True
    # 允许解释里写四舍五入后的位数（0.0412 → 0.04）。
    return any(abs(round(candidate, digits) - number) <= 1e-9 for digits in (4, 3, 2))


def _matches(value: float, number: float, *, percent: bool) -> bool:
    if _close(value, number):
        return True
    # 写成百分数时，必须能对上「比例 ×100」：36% ↔ 0.36。
    if percent and _close(value * 100, number):
        return True
    return False


def _check_metric_mentions(text: str, index: dict[str, Any], problems: list[str]) -> None:
    metrics: dict[str, list[float]] = index["metrics"]
    for match in METRIC_VALUE_RE.finditer(text):
        raw_name = match.group("name")
        number_text = match.group("num")
        percent = bool(match.group("pct"))
        try:
            number = float(number_text)
        except ValueError:
            continue
        metric = _resolve_metric(raw_name)
        if metric is None:
            continue
        if metric in {"n"} and "n" not in metrics:
            continue
        if metric not in metrics:
            # 该步骤没有这个指标，却被写进解释：典型是「把别的方法的统计量搬过来」。
            if metric not in index["missing_metrics"]:
                problems.append(f"解释里的指标「{raw_name}」在本步骤结果中不存在")
            else:
                problems.append(
                    f"步骤 {index['step_id']}（{index['method']}）没有「{raw_name}」，"
                    f"不能出现在该步骤的解释里"
                )
            continue
        values = metrics[metric]
        if any(_matches(value, number, percent=percent) for value in values):
            continue
        # 数值在本步骤里存在，但属于另一个指标 —— 张冠李戴。
        elsewhere = [
            other
            for other, other_values in metrics.items()
            if other != metric and any(_matches(value, number, percent=percent) for value in other_values)
        ]
        if elsewhere:
            problems.append(
                f"解释把 {'、'.join(elsewhere)} 的取值 {number_text} 写成了「{raw_name}」"
            )
        else:
            problems.append(f"解释里「{raw_name}={number_text}」在步骤 {index['step_id']} 的结果中找不到")


def _resolve_metric(raw_name: str) -> str | None:
    name = raw_name.strip()
    lowered = name.lower()
    for metric, pattern in METRIC_PATTERNS:
        if re.fullmatch(pattern, name, flags=re.IGNORECASE) or re.fullmatch(pattern, lowered):
            return metric
    # 「p 值」「自由度」这类带中文的写法
    for metric, pattern in METRIC_PATTERNS:
        if re.search(pattern, name, flags=re.IGNORECASE):
            return metric
    return None


def _check_plain_numbers(text: str, index: dict[str, Any], problems: list[str]) -> None:
    """没有被指标名修饰的数字，只要在本步骤结果里出现过就算对得上。"""

    values = index["all_values"]
    for match in PLAIN_NUMBER_RE.finditer(text):
        try:
            number = float(match.group(0).replace("%", "").strip())
        except ValueError:
            continue
        if abs(number) <= 1e-12:
            continue
        percent = "%" in match.group(0)
        if any(_matches(value, number, percent=percent) for value in values):
            continue
        problems.append(f"解释中的数值 {match.group(0).strip()} 未出现在步骤 {index['step_id']} 的任何结果中")


def _check_direction(text: str, index: dict[str, Any], problems: list[str]) -> None:
    metrics: dict[str, list[float]] = index["metrics"]
    diff = metrics.get("mean_difference")
    if diff:
        value = diff[0]
        if HIGHER_WORDS.search(text) and value < 0:
            problems.append(f"解释称「高于/上升」，但步骤 {index['step_id']} 的均值差为 {value}（方向相反）")
        if LOWER_WORDS.search(text) and value > 0:
            problems.append(f"解释称「低于/下降」，但步骤 {index['step_id']} 的均值差为 {value}（方向相反）")
    for metric in ("r", "cohens_d"):
        values = metrics.get(metric)
        if not values:
            continue
        value = values[0]
        if POSITIVE_WORDS.search(text) and value < 0:
            problems.append(f"解释称「正相关/正向」，但步骤 {index['step_id']} 的 {metric} 为 {value}")
        if NEGATIVE_WORDS.search(text) and value > 0:
            problems.append(f"解释称「负相关/负向」，但步骤 {index['step_id']} 的 {metric} 为 {value}")


def _check_significance(text: str, index: dict[str, Any], alpha: float, problems: list[str]) -> None:
    if not SIGNIFICANT_WORDS.search(text):
        return
    p_values = index["metrics"].get("p_value")
    if not p_values:
        return
    p_value = p_values[0]
    negated = bool(NEGATED_SIGNIFICANCE.search(text))
    if p_value < alpha and negated:
        problems.append(
            f"解释称「不显著」，但步骤 {index['step_id']} 的 p={p_value} < alpha={alpha}"
        )
    if p_value >= alpha and not negated:
        problems.append(
            f"解释称「显著」，但步骤 {index['step_id']} 的 p={p_value} ≥ alpha={alpha}"
        )


def _check_variables(text: str, variables: Iterable[str], problems: list[str]) -> None:
    allowed = {name.lower() for name in variables}
    for token in re.findall(r"(?<![A-Za-z0-9_])([a-z][a-z0-9]*(?:_[a-z0-9]+)+)(?![A-Za-z0-9_])", text):
        if token in allowed or token in IDENTIFIER_WHITELIST:
            continue
        problems.append(f"解释里出现的变量 {token} 不在本次数据集的字段中")


def check_text(
    text: str,
    *,
    index: dict[str, Any],
    variables: Iterable[str],
    alpha: float,
    semantic: bool = True,
) -> list[str]:
    """对一段解释文本做指标级核验，返回违例描述。

    ``semantic=False`` 用于汇总段：汇总会把多个步骤的结论放在一起，方向和显著性
    属于逐步判断的事，放到汇总上核验只会制造假阳性。
    """

    problems: list[str] = []
    _check_variables(text, variables, problems)
    _check_metric_mentions(text, index, problems)
    _check_plain_numbers(text, index, problems)
    if semantic:
        _check_direction(text, index, problems)
        _check_significance(text, index, alpha, problems)
    return problems


def global_index(indexes: list[dict[str, Any]], alpha: float) -> dict[str, Any]:
    """汇总解释（summary）用的索引：数字池是全部步骤，方向与显著性不做判定。"""

    metrics: dict[str, list[float]] = {}
    for index in indexes:
        for metric, values in index["metrics"].items():
            metrics.setdefault(metric, []).extend(values)
    return {
        "step_id": "summary",
        "method": "summary",
        "metrics": metrics,
        "all_values": [value for index in indexes for value in index["all_values"]],
        "missing_metrics": [],
        "alpha": alpha,
    }
