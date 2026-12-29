"""受控统计计算 worker。

本文件**不在主应用解释器中执行**：由 ``app.modules.statistics.runner`` 以
Python 3.13 独立统计环境（``.venv-stats``）作为子进程启动，只从标准输入读取
一个 JSON 任务、向标准输出写一个 JSON 结果。

设计约束（对应方案 4.7 与阶段五任务）：

* 只依赖 numpy / scipy / pandas / statsmodels，不引入 pingouin（GPL-3.0）
  或 factor_analyzer（GPL-2.0）；
* 方法走白名单，未知方法直接拒绝，不执行用户提供的代码；
* 不做网络访问、不写业务文件；数据从受控临时 CSV 读取；
* 所有统计量由本文件真实计算，调用方（大模型）只能解释，不能生成数值；
* 结果中的 NaN/Inf 统一转为 ``None``，避免把非有限值当有效结果。
"""

from __future__ import annotations

import json
import math
import os
import sys
import threading
import tracemalloc
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats
import statsmodels.api as sm
from statsmodels.stats.diagnostic import het_breuschpagan
from statsmodels.stats.outliers_influence import variance_inflation_factor
from statsmodels.stats.multitest import multipletests
from statsmodels.stats.power import NormalIndPower, TTestIndPower
from statsmodels.stats.proportion import proportion_effectsize

METHODS = {
    "descriptive",
    "frequency",
    "crosstab",
    "ttest_ind",
    "ttest_paired",
    "mannwhitney",
    "wilcoxon",
    "kruskal",
    "anova",
    "welch_anova",
    "correlation",
    "linear_regression",
    "logistic_regression",
    "cronbach_alpha",
    "kmo_bartlett",
    "efa",
    "sample_size",
    "adjust_pvalues",
}

# 规模上限：2 核 2 GB 下，超过此规模应拒绝而不是把内存打满。
MAX_ROWS = 50000
MAX_COLUMNS = 400


class StatsError(Exception):
    """可预期的统计拒绝原因，带稳定错误码。"""

    def __init__(self, code: str, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail or {}


def _finite(value: Any) -> Any:
    """把 numpy 标量/NaN/Inf 转成 JSON 安全值。"""

    if value is None:
        return None
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, (np.bool_, bool)):
        return bool(value)
    return value


def _series_stats(series: pd.Series) -> dict[str, Any]:
    numeric = pd.to_numeric(series, errors="coerce").dropna()
    n = int(numeric.size)
    out: dict[str, Any] = {
        "n": int(series.size),
        "valid_n": n,
        "missing": int(series.isna().sum()),
        "mean": None,
        "sd": None,
        "median": None,
        "min": None,
        "max": None,
        "q1": None,
        "q3": None,
        "skewness": None,
        "kurtosis": None,
        "ci95_mean": None,
    }
    if n == 0:
        return out
    out["mean"] = _finite(numeric.mean())
    out["sd"] = _finite(numeric.std(ddof=1)) if n > 1 else None
    out["median"] = _finite(numeric.median())
    out["min"] = _finite(numeric.min())
    out["max"] = _finite(numeric.max())
    out["q1"] = _finite(numeric.quantile(0.25))
    out["q3"] = _finite(numeric.quantile(0.75))
    if n > 2:
        out["skewness"] = _finite(stats.skew(numeric, bias=False))
        out["kurtosis"] = _finite(stats.kurtosis(numeric, bias=False))
    if n > 1 and out["sd"] is not None:
        half = float(stats.t.ppf(0.975, n - 1) * out["sd"] / math.sqrt(n))
        out["ci95_mean"] = [_finite(out["mean"] - half), _finite(out["mean"] + half)]
    return out


def _cohens_d(a: np.ndarray, b: np.ndarray) -> float | None:
    na, nb = a.size, b.size
    if na < 2 or nb < 2:
        return None
    va, vb = a.var(ddof=1), b.var(ddof=1)
    pooled = math.sqrt(((na - 1) * va + (nb - 1) * vb) / (na + nb - 2))
    if pooled == 0:
        return None
    return float((a.mean() - b.mean()) / pooled)


def _hedges_g(d: float | None, na: int, nb: int) -> float | None:
    if d is None or na + nb < 4:
        return None
    correction = 1 - 3 / (4 * (na + nb) - 9)
    return float(d * correction)


def _eta_squared(groups: list[np.ndarray]) -> float | None:
    all_values = np.concatenate(groups)
    grand = all_values.mean()
    ss_between = sum(g.size * (g.mean() - grand) ** 2 for g in groups)
    ss_total = ((all_values - grand) ** 2).sum()
    return float(ss_between / ss_total) if ss_total > 0 else None


def _cramers_v(table: np.ndarray, chi2: float) -> float | None:
    n = table.sum()
    if n == 0:
        return None
    r, c = table.shape
    denom = n * max(1, min(r - 1, c - 1))
    return float(math.sqrt(chi2 / denom)) if denom > 0 else None


def _load_frame(data: dict[str, Any]) -> pd.DataFrame:
    path = data.get("path")
    if not path:
        raise StatsError("DATA_PATH_REQUIRED", "统计任务缺少数据文件路径")
    try:
        suffix = str(path).lower().rsplit(".", 1)[-1]
        if suffix == "csv":
            frame = pd.read_csv(path, low_memory=False)
        elif suffix in {"xlsx", "xls"}:
            frame = pd.read_excel(path, sheet_name=data.get("sheet_name") or 0)
        else:
            raise StatsError("DATA_FORMAT_UNSUPPORTED", "统计只接受 CSV 或 XLSX 数据")
    except StatsError:
        raise
    except Exception as exc:  # noqa: BLE001 - 数据格式问题需要稳定错误码
        raise StatsError("DATA_READ_FAILED", f"数据读取失败：{exc}") from exc
    if len(frame) > MAX_ROWS:
        raise StatsError("DATA_TOO_LARGE", f"数据行数 {len(frame)} 超过统计上限 {MAX_ROWS}")
    if frame.shape[1] > MAX_COLUMNS:
        raise StatsError("DATA_TOO_WIDE", f"数据列数 {frame.shape[1]} 超过统计上限 {MAX_COLUMNS}")
    return frame


def _numeric(frame: pd.DataFrame, name: str) -> pd.Series:
    if name not in frame.columns:
        raise StatsError("VARIABLE_NOT_FOUND", f"变量不存在：{name}")
    series = pd.to_numeric(frame[name], errors="coerce")
    return series


def _require_constant_free(series: pd.Series, name: str) -> None:
    if series.dropna().nunique() <= 1:
        raise StatsError("ZERO_VARIANCE", f"变量 {name} 没有变异（常量或全缺失），无法计算")


def _groups(frame: pd.DataFrame, group: str, outcome: str) -> tuple[list[str], list[np.ndarray]]:
    if group not in frame.columns:
        raise StatsError("VARIABLE_NOT_FOUND", f"分组变量不存在：{group}")
    values = _numeric(frame, outcome)
    mask = values.notna() & frame[group].notna()
    labels: list[str] = []
    arrays: list[np.ndarray] = []
    for label, chunk in values[mask].groupby(frame.loc[mask, group].astype(str)):
        arr = chunk.to_numpy(dtype=float)
        if arr.size:
            labels.append(str(label))
            arrays.append(arr)
    if len(labels) < 2:
        raise StatsError("INSUFFICIENT_GROUPS", "有效分组少于 2 组，无法做组间比较")
    return labels, arrays


# ---------------------------------------------------------------------------
# 各方法实现
# ---------------------------------------------------------------------------

def method_descriptive(frame: pd.DataFrame, params: dict[str, Any]) -> dict[str, Any]:
    variables = params.get("variables") or [c for c in frame.columns][:50]
    out = {}
    for name in variables:
        if name not in frame.columns:
            raise StatsError("VARIABLE_NOT_FOUND", f"变量不存在：{name}")
        out[name] = _series_stats(frame[name])
    return {"variables": out, "n_rows": int(len(frame))}


def method_frequency(frame: pd.DataFrame, params: dict[str, Any]) -> dict[str, Any]:
    variables = params.get("variables") or []
    if not variables:
        raise StatsError("VARIABLE_REQUIRED", "频数分析至少需要一个变量")
    out = {}
    for name in variables:
        if name not in frame.columns:
            raise StatsError("VARIABLE_NOT_FOUND", f"变量不存在：{name}")
        counts = frame[name].value_counts(dropna=False)
        total = int(counts.sum())
        out[name] = {
            "total": total,
            "categories": [
                {
                    "label": "缺失" if pd.isna(key) else str(key),
                    "count": int(value),
                    "percent": _finite(value / total * 100) if total else None,
                }
                for key, value in counts.items()
            ],
        }
    return {"variables": out}


def method_crosstab(frame: pd.DataFrame, params: dict[str, Any]) -> dict[str, Any]:
    row = params.get("row")
    col = params.get("col")
    if not row or not col:
        raise StatsError("VARIABLE_REQUIRED", "交叉分析需要行、列两个变量")
    for name in (row, col):
        if name not in frame.columns:
            raise StatsError("VARIABLE_NOT_FOUND", f"变量不存在：{name}")
    data = frame[[row, col]].dropna()
    table = pd.crosstab(data[row], data[col])
    if table.shape[0] < 2 or table.shape[1] < 2:
        raise StatsError("INSUFFICIENT_CELLS", "交叉表至少需要 2×2 个非空类别")
    values = table.to_numpy(dtype=float)
    chi2, p, dof, expected = stats.chi2_contingency(values, correction=False)
    low_expected = float((expected < 5).mean())
    result: dict[str, Any] = {
        "rows": [str(i) for i in table.index],
        "cols": [str(j) for j in table.columns],
        "counts": [[int(v) for v in row_values] for row_values in values],
        "row_percent": [[_finite(v / row_values.sum() * 100) if row_values.sum() else None for v in row_values] for row_values in values],
        "effective_n": int(values.sum()),
        "chi2": _finite(chi2),
        "df": int(dof),
        "p_value": _finite(p),
        "cramers_v": _finite(_cramers_v(values, chi2)),
        "expected_low_ratio": _finite(low_expected),
        "min_expected": _finite(expected.min()),
    }
    if values.shape == (2, 2):
        odds, fisher_p = stats.fisher_exact(values)
        result["fisher_exact"] = {"odds_ratio": _finite(odds), "p_value": _finite(fisher_p)}
    return result


def method_ttest_ind(frame: pd.DataFrame, params: dict[str, Any]) -> dict[str, Any]:
    labels, arrays = _groups(frame, params.get("group", ""), params.get("outcome", ""))
    if len(arrays) != 2:
        raise StatsError("TWO_GROUPS_REQUIRED", "独立样本 t 检验需要恰好 2 组；多组请用 ANOVA 或 Kruskal-Wallis")
    a, b = arrays
    for array, label in ((a, labels[0]), (b, labels[1])):
        if array.size < 2 or float(np.std(array, ddof=1)) == 0:
            raise StatsError("ZERO_VARIANCE", f"组 {label} 没有变异（样本不足或常量），无法计算 t 统计量")
    welch = bool(params.get("welch", True))
    res = stats.ttest_ind(a, b, equal_var=not welch)
    d = _cohens_d(a, b)
    se = math.sqrt(a.var(ddof=1) / a.size + b.var(ddof=1) / b.size)
    diff = float(a.mean() - b.mean())
    df = float(res.df) if hasattr(res, "df") else float(a.size + b.size - 2)
    half = float(stats.t.ppf(0.975, df) * se) if se > 0 else None
    return {
        "test": "Welch t" if welch else "Student t",
        "groups": labels,
        "group_stats": [
            {"label": labels[0], "n": int(a.size), "mean": _finite(a.mean()), "sd": _finite(a.std(ddof=1))},
            {"label": labels[1], "n": int(b.size), "mean": _finite(b.mean()), "sd": _finite(b.std(ddof=1))},
        ],
        "mean_difference": _finite(diff),
        "ci95_difference": [None if half is None else _finite(diff - half), None if half is None else _finite(diff + half)],
        "statistic": _finite(res.statistic),
        "df": _finite(df),
        "p_value": _finite(res.pvalue),
        "cohens_d": _finite(d),
        "hedges_g": _finite(_hedges_g(d, a.size, b.size)),
        "levene_p": _finite(stats.levene(a, b, center="median").pvalue),
    }


def method_ttest_paired(frame: pd.DataFrame, params: dict[str, Any]) -> dict[str, Any]:
    a = _numeric(frame, params.get("var1", ""))
    b = _numeric(frame, params.get("var2", ""))
    mask = a.notna() & b.notna()
    x, y = a[mask].to_numpy(dtype=float), b[mask].to_numpy(dtype=float)
    if x.size < 3:
        raise StatsError("INSUFFICIENT_N", "配对样本少于 3 对，无法做配对 t 检验")
    diff = x - y
    if np.allclose(diff, diff[0]):
        raise StatsError("ZERO_VARIANCE", "配对差值没有变异，无法计算 t 统计量")
    res = stats.ttest_rel(x, y)
    dz = float(diff.mean() / diff.std(ddof=1)) if diff.std(ddof=1) > 0 else None
    half = float(stats.t.ppf(0.975, x.size - 1) * diff.std(ddof=1) / math.sqrt(x.size))
    return {
        "test": "Paired t",
        "n_pairs": int(x.size),
        "mean_difference": _finite(diff.mean()),
        "ci95_difference": [_finite(diff.mean() - half), _finite(diff.mean() + half)],
        "statistic": _finite(res.statistic),
        "df": int(x.size - 1),
        "p_value": _finite(res.pvalue),
        "cohens_dz": _finite(dz),
    }


def method_mannwhitney(frame: pd.DataFrame, params: dict[str, Any]) -> dict[str, Any]:
    labels, arrays = _groups(frame, params.get("group", ""), params.get("outcome", ""))
    if len(arrays) != 2:
        raise StatsError("TWO_GROUPS_REQUIRED", "Mann-Whitney 检验需要恰好 2 组")
    a, b = arrays
    res = stats.mannwhitneyu(a, b, alternative="two-sided")
    n1, n2 = a.size, b.size
    rank_biserial = float(1 - 2 * res.statistic / (n1 * n2))
    return {
        "test": "Mann-Whitney U",
        "groups": labels,
        "n": [int(n1), int(n2)],
        "median": [_finite(np.median(a)), _finite(np.median(b))],
        "statistic": _finite(res.statistic),
        "p_value": _finite(res.pvalue),
        "rank_biserial": _finite(rank_biserial),
    }


def method_wilcoxon(frame: pd.DataFrame, params: dict[str, Any]) -> dict[str, Any]:
    a = _numeric(frame, params.get("var1", ""))
    b = _numeric(frame, params.get("var2", ""))
    mask = a.notna() & b.notna()
    x, y = a[mask].to_numpy(dtype=float), b[mask].to_numpy(dtype=float)
    if x.size < 5:
        raise StatsError("INSUFFICIENT_N", "Wilcoxon 检验配对样本少于 5 对")
    diff = x - y
    if np.allclose(diff, 0):
        raise StatsError("ZERO_VARIANCE", "所有配对差值均为 0，无法计算")
    res = stats.wilcoxon(x, y)
    return {
        "test": "Wilcoxon signed-rank",
        "n_pairs": int(x.size),
        "median_difference": _finite(np.median(diff)),
        "statistic": _finite(res.statistic),
        "p_value": _finite(res.pvalue),
    }


def method_kruskal(frame: pd.DataFrame, params: dict[str, Any]) -> dict[str, Any]:
    labels, arrays = _groups(frame, params.get("group", ""), params.get("outcome", ""))
    if len(arrays) < 2:
        raise StatsError("INSUFFICIENT_GROUPS", "Kruskal-Wallis 至少需要 2 组")
    res = stats.kruskal(*arrays)
    n = sum(a.size for a in arrays)
    h = float(res.statistic)
    epsilon = float((h - len(arrays) + 1) / (n - len(arrays))) if n > len(arrays) else None
    return {
        "test": "Kruskal-Wallis H",
        "groups": labels,
        "n_per_group": [int(a.size) for a in arrays],
        "medians": [_finite(np.median(a)) for a in arrays],
        "statistic": _finite(h),
        "df": len(arrays) - 1,
        "p_value": _finite(res.pvalue),
        "epsilon_squared": _finite(epsilon),
    }


def method_anova(frame: pd.DataFrame, params: dict[str, Any]) -> dict[str, Any]:
    labels, arrays = _groups(frame, params.get("group", ""), params.get("outcome", ""))
    if len(arrays) < 2:
        raise StatsError("INSUFFICIENT_GROUPS", "ANOVA 至少需要 2 组")
    res = stats.f_oneway(*arrays)
    eta2 = _eta_squared(arrays)
    return {
        "test": "One-way ANOVA",
        "groups": labels,
        "n_per_group": [int(a.size) for a in arrays],
        "means": [_finite(a.mean()) for a in arrays],
        "sds": [_finite(a.std(ddof=1)) for a in arrays],
        "statistic": _finite(res.statistic),
        "df_between": len(arrays) - 1,
        "df_within": int(sum(a.size for a in arrays) - len(arrays)),
        "p_value": _finite(res.pvalue),
        "eta_squared": _finite(eta2),
        "levene_p": _finite(stats.levene(*arrays, center="median").pvalue),
    }


def method_welch_anova(frame: pd.DataFrame, params: dict[str, Any]) -> dict[str, Any]:
    labels, arrays = _groups(frame, params.get("group", ""), params.get("outcome", ""))
    if len(arrays) < 2:
        raise StatsError("INSUFFICIENT_GROUPS", "Welch ANOVA 至少需要 2 组")
    # Welch ANOVA 按公式手工实现，避免依赖 pingouin（GPL）。
    k = len(arrays)
    ns = np.array([a.size for a in arrays], dtype=float)
    means = np.array([a.mean() for a in arrays], dtype=float)
    variances = np.array([a.var(ddof=1) for a in arrays], dtype=float)
    weights = ns / variances
    total_weight = weights.sum()
    weighted_mean = float((weights * means).sum() / total_weight)
    numerator = float((weights * (means - weighted_mean) ** 2).sum() / (k - 1))
    lam = float((((1 - weights / total_weight) ** 2) / (ns - 1)).sum())
    denominator = 1 + 2 * (k - 2) / (k ** 2 - 1) * lam
    f_value = numerator / denominator
    df1 = k - 1
    df2 = (k ** 2 - 1) / (3 * lam) if lam > 0 else float("nan")
    p = float(stats.f.sf(f_value, df1, df2)) if math.isfinite(df2) else None
    return {
        "test": "Welch ANOVA",
        "groups": labels,
        "n_per_group": [int(a.size) for a in arrays],
        "statistic": _finite(f_value),
        "df_between": df1,
        "df_within": _finite(df2),
        "p_value": p,
        "eta_squared": _finite(_eta_squared(arrays)),
    }


def method_correlation(frame: pd.DataFrame, params: dict[str, Any]) -> dict[str, Any]:
    variables = params.get("variables") or []
    method = params.get("method", "pearson")
    if method not in {"pearson", "spearman"}:
        raise StatsError("METHOD_UNSUPPORTED", "相关分析只支持 pearson 或 spearman")
    if len(variables) < 2:
        raise StatsError("VARIABLE_REQUIRED", "相关分析至少需要两个变量")
    data = frame[[v for v in variables]].apply(pd.to_numeric, errors="coerce")
    pairs = []
    matrix = []
    for i, v in enumerate(variables):
        row = []
        for j, w in enumerate(variables):
            if i == j:
                row.append(1.0)
                continue
            pair = data[[v, w]].dropna()
            if pair.shape[0] < 3:
                row.append(None)
                continue
            if pair[v].nunique() <= 1 or pair[w].nunique() <= 1:
                row.append(None)
                continue
            if method == "pearson":
                r, p = stats.pearsonr(pair[v], pair[w])
            else:
                r, p = stats.spearmanr(pair[v], pair[w])
            row.append(_finite(r))
            if i < j:
                n = int(pair.shape[0])
                lo = hi = None
                if method == "pearson" and n > 3 and abs(r) < 1:
                    z = np.arctanh(r)
                    se = 1 / math.sqrt(n - 3)
                    # 用标准正态分位数而不是 1.96：R 的 cor.test 取 qnorm(0.975)，
                    # 硬编码 1.96 会让置信区间在小数第 6 位与参照实现对不上。
                    critical = float(stats.norm.ppf(0.975))
                    lo, hi = _finite(np.tanh(z - critical * se)), _finite(np.tanh(z + critical * se))
                pairs.append({
                    "var1": v,
                    "var2": w,
                    "n": n,
                    "r": _finite(r),
                    "p_value": _finite(p),
                    "ci95_r": [lo, hi] if method == "pearson" else None,
                })
        matrix.append(row)
    return {"method": method, "variables": variables, "matrix": matrix, "pairs": pairs}


def _design_matrix(frame: pd.DataFrame, predictors: list[str], categorical: list[str]) -> tuple[pd.DataFrame, dict[str, str]]:
    parts = []
    labels: dict[str, str] = {}
    for name in predictors:
        if name not in frame.columns:
            raise StatsError("VARIABLE_NOT_FOUND", f"自变量不存在：{name}")
        if name in categorical:
            dummies = pd.get_dummies(frame[name].astype("category"), prefix=name, drop_first=True, dtype=float)
            parts.append(dummies)
            for col in dummies.columns:
                labels[col] = f"{name}={col[len(name) + 1:]}"
        else:
            parts.append(pd.to_numeric(frame[name], errors="coerce").rename(name))
    design = pd.concat(parts, axis=1)
    return design, labels


def method_linear_regression(frame: pd.DataFrame, params: dict[str, Any]) -> dict[str, Any]:
    outcome = params.get("outcome", "")
    predictors = params.get("predictors") or []
    categorical = params.get("categorical") or []
    if not predictors:
        raise StatsError("VARIABLE_REQUIRED", "回归至少需要一个自变量")
    y = _numeric(frame, outcome)
    design, labels = _design_matrix(frame, predictors, categorical)
    data = pd.concat([y.rename("__y__"), design], axis=1).dropna()
    if data.shape[0] <= design.shape[1] + 1:
        raise StatsError("INSUFFICIENT_N", "有效样本不足以估计当前模型（需大于自变量个数）")
    _require_constant_free(data["__y__"], outcome)
    X = sm.add_constant(data.drop(columns="__y__").astype(float), has_constant="add")
    model = sm.OLS(data["__y__"].astype(float), X).fit()
    conf = model.conf_int(alpha=0.05)
    coefficients = []
    for name in X.columns:
        pretty = "常数项" if name == "const" else labels.get(name, name)
        coefficients.append({
            "term": pretty,
            "b": _finite(model.params[name]),
            "se": _finite(model.bse[name]),
            "t": _finite(model.tvalues[name]),
            "p_value": _finite(model.pvalues[name]),
            "ci95": [_finite(conf.loc[name, 0]), _finite(conf.loc[name, 1])],
            "std_beta": None,
        })
    # 标准化系数：仅对连续变量有意义，按标准差比例换算。
    y_sd = float(data["__y__"].std(ddof=1))
    for item, name in zip(coefficients, X.columns):
        if name != "const" and name not in labels and y_sd:
            item["std_beta"] = _finite(item["b"] * float(X[name].std(ddof=1)) / y_sd)
    resid = model.resid
    vif = []
    if len(X.columns) > 2:
        for i, name in enumerate(X.columns):
            if name == "const":
                continue
            value = variance_inflation_factor(X.to_numpy(dtype=float), i)
            vif.append({"term": labels.get(name, name), "vif": _finite(value)})
    bp = het_breuschpagan(resid, X)
    dw = float(sm.stats.stattools.durbin_watson(resid))
    infl = model.get_influence()
    cooks = infl.cooks_distance[0]
    shapiro_p = None
    if 3 <= resid.size <= 5000:
        shapiro_p = _finite(stats.shapiro(resid).pvalue)
    return {
        "test": "OLS",
        "n": int(model.nobs),
        "r2": _finite(model.rsquared),
        "adj_r2": _finite(model.rsquared_adj),
        "f": _finite(model.fvalue),
        "df_model": _finite(model.df_model),
        "df_resid": _finite(model.df_resid),
        "f_p_value": _finite(model.f_pvalue),
        "coefficients": coefficients,
        "diagnostics": {
            "breusch_pagan_p": _finite(bp[1]),
            "durbin_watson": _finite(dw),
            "shapiro_p": shapiro_p,
            "max_cooks_distance": _finite(float(np.nanmax(cooks)) if cooks.size else None),
            "vif": vif,
            "condition_number": _finite(model.condition_number),
        },
        "aic": _finite(model.aic),
        "bic": _finite(model.bic),
    }


def method_logistic_regression(frame: pd.DataFrame, params: dict[str, Any]) -> dict[str, Any]:
    outcome = params.get("outcome", "")
    predictors = params.get("predictors") or []
    categorical = params.get("categorical") or []
    if not predictors:
        raise StatsError("VARIABLE_REQUIRED", "Logistic 回归至少需要一个自变量")
    y_raw = _numeric(frame, outcome)
    design, labels = _design_matrix(frame, predictors, categorical)
    data = pd.concat([y_raw.rename("__y__"), design], axis=1).dropna()
    unique = sorted(set(data["__y__"].unique()))
    if not set(unique).issubset({0.0, 1.0}) or len(unique) != 2:
        raise StatsError("OUTCOME_NOT_BINARY", "Logistic 回归要求因变量为 0/1 二分类，且两类都存在")
    X = sm.add_constant(data.drop(columns="__y__").astype(float), has_constant="add")
    try:
        model = sm.Logit(data["__y__"].astype(float), X).fit(disp=False, maxiter=200)
    except Exception as exc:  # noqa: BLE001 - 完全分离等数值问题
        raise StatsError("MODEL_NOT_CONVERGED", f"Logistic 模型未收敛（可能完全分离）：{exc}") from exc
    conf = model.conf_int(alpha=0.05)
    coefficients = []
    for name in X.columns:
        pretty = "常数项" if name == "const" else labels.get(name, name)
        coefficients.append({
            "term": pretty,
            "b": _finite(model.params[name]),
            "se": _finite(model.bse[name]),
            "z": _finite(model.tvalues[name]),
            "p_value": _finite(model.pvalues[name]),
            "odds_ratio": _finite(math.exp(float(model.params[name]))),
            "or_ci95": [
                _finite(math.exp(float(conf.loc[name, 0]))),
                _finite(math.exp(float(conf.loc[name, 1]))),
            ],
        })
    predicted = model.predict(X)
    # AUC 用秩公式计算，避免依赖 sklearn。
    pos, neg = predicted[data["__y__"] == 1], predicted[data["__y__"] == 0]
    auc = None
    if pos.size and neg.size:
        ranks = stats.rankdata(np.concatenate([pos, neg]))
        auc = float((ranks[: pos.size].sum() - pos.size * (pos.size + 1) / 2) / (pos.size * neg.size))
    # Hosmer-Lemeshow：按预测概率十分位分组。
    hl_p = None
    try:
        order = np.argsort(predicted.to_numpy())
        bins = np.array_split(order, min(10, len(order)))
        obs1 = np.array([data["__y__"].to_numpy()[b].sum() for b in bins])
        exp1 = np.array([predicted.to_numpy()[b].sum() for b in bins])
        obs0 = np.array([b.size for b in bins]) - obs1
        exp0 = np.array([b.size for b in bins]) - exp1
        keep = (exp1 > 0) & (exp0 > 0)
        if keep.sum() >= 2:
            hl = (((obs1 - exp1) ** 2) / exp1 + ((obs0 - exp0) ** 2) / exp0)[keep].sum()
            hl_p = _finite(stats.chi2.sf(hl, keep.sum() - 2))
    except Exception:  # noqa: BLE001 - 诊断失败不掩盖主结果
        hl_p = None
    vif = []
    if len(X.columns) > 2:
        for i, name in enumerate(X.columns):
            if name == "const":
                continue
            value = variance_inflation_factor(X.to_numpy(dtype=float), i)
            vif.append({"term": labels.get(name, name), "vif": _finite(value)})
    return {
        "test": "Logistic regression (MLE)",
        "n": int(model.nobs),
        "events": int(data["__y__"].sum()),
        "mcfadden_r2": _finite(model.prsquared),
        "llr_p_value": _finite(getattr(model, "llr_pvalue", None)),
        "coefficients": coefficients,
        "auc": _finite(auc),
        "hosmer_lemeshow_p": hl_p,
        "diagnostics": {"vif": vif, "converged": bool(model.mle_retvals.get("converged", True))},
    }


def method_cronbach_alpha(frame: pd.DataFrame, params: dict[str, Any]) -> dict[str, Any]:
    items = params.get("items") or []
    reverse = params.get("reverse_items") or []
    if len(items) < 2:
        raise StatsError("VARIABLE_REQUIRED", "信度分析至少需要 2 个题项")
    data = frame[items].apply(pd.to_numeric, errors="coerce")
    for name in reverse:
        if name in data.columns:
            valid = data[name].dropna()
            if valid.size:
                data[name] = (valid.min() + valid.max()) - data[name]
    data = data.dropna()
    if data.shape[0] < 3:
        raise StatsError("INSUFFICIENT_N", "有效样本少于 3，无法计算信度")
    k = len(items)
    item_vars = data.var(ddof=1)
    total_var = data.sum(axis=1).var(ddof=1)
    if total_var <= 0:
        raise StatsError("ZERO_VARIANCE", "量表总分为常量，无法计算信度")
    alpha = float(k / (k - 1) * (1 - item_vars.sum() / total_var))
    total = data.sum(axis=1)
    item_total = []
    for name in items:
        rest = total - data[name]
        r = float(np.corrcoef(data[name], rest)[0, 1]) if data[name].std(ddof=1) > 0 and rest.std(ddof=1) > 0 else None
        remaining = [c for c in items if c != name]
        if len(remaining) >= 2:
            sub = data[remaining]
            k2 = len(remaining)
            a2 = float(k2 / (k2 - 1) * (1 - sub.var(ddof=1).sum() / sub.sum(axis=1).var(ddof=1)))
        else:
            a2 = None
        item_total.append({
            "item": name,
            "mean": _finite(data[name].mean()),
            "sd": _finite(data[name].std(ddof=1)),
            "item_total_r": _finite(r),
            "alpha_if_deleted": _finite(a2),
        })
    return {
        "test": "Cronbach's alpha",
        "n": int(data.shape[0]),
        "k_items": k,
        "alpha": _finite(alpha),
        "mean_inter_item_r": _finite(float(np.mean([np.corrcoef(data[c1], data[c2])[0, 1] for i, c1 in enumerate(items) for c2 in items[i + 1:]]))) if k > 1 else None,
        "item_total": item_total,
        "reverse_items": reverse,
    }


def _kmo(matrix: np.ndarray) -> tuple[float, np.ndarray]:
    inv = np.linalg.pinv(matrix)
    d = np.sqrt(np.diag(inv))
    partial = -inv / np.outer(d, d)
    np.fill_diagonal(partial, 0.0)
    r = matrix.copy()
    np.fill_diagonal(r, 0.0)
    r2 = float((r ** 2).sum())
    p2 = float((partial ** 2).sum())
    overall = r2 / (r2 + p2) if (r2 + p2) > 0 else float("nan")
    msa = (r ** 2).sum(axis=0) / ((r ** 2).sum(axis=0) + (partial ** 2).sum(axis=0))
    return overall, msa


def method_kmo_bartlett(frame: pd.DataFrame, params: dict[str, Any]) -> dict[str, Any]:
    items = params.get("items") or []
    if len(items) < 3:
        raise StatsError("VARIABLE_REQUIRED", "KMO/Bartlett 至少需要 3 个题项")
    data = frame[items].apply(pd.to_numeric, errors="coerce").dropna()
    if data.shape[0] < 5:
        raise StatsError("INSUFFICIENT_N", "有效样本少于 5，无法做 KMO/Bartlett")
    corr = np.corrcoef(data.to_numpy(dtype=float), rowvar=False)
    if np.isnan(corr).any():
        raise StatsError("CORRELATION_UNDEFINED", "题项存在常量列，相关矩阵无法计算")
    kmo, msa = _kmo(corr)
    n, p = data.shape
    det = float(np.linalg.det(corr))
    if det <= 0:
        raise StatsError("MATRIX_SINGULAR", "相关矩阵奇异（题项高度共线），Bartlett 检验不可计算")
    chi2 = -((n - 1) - (2 * p + 5) / 6) * math.log(det)
    df = p * (p - 1) / 2
    p_value = float(stats.chi2.sf(chi2, df))
    return {
        "test": "KMO and Bartlett",
        "n": int(n),
        "k_items": int(p),
        "kmo": _finite(kmo),
        "msa_per_item": [{"item": item, "msa": _finite(float(v))} for item, v in zip(items, msa)],
        "bartlett_chi2": _finite(chi2),
        "df": int(df),
        "p_value": _finite(p_value),
    }


def _varimax(loadings: np.ndarray, max_iter: int = 100, tol: float = 1e-6) -> np.ndarray:
    p, k = loadings.shape
    if k < 2:
        return loadings
    rotation = np.eye(k)
    d = 0.0
    for _ in range(max_iter):
        d_old = d
        lambda_rot = loadings @ rotation
        u, s, vt = np.linalg.svd(
            loadings.T @ (lambda_rot ** 3 - lambda_rot @ np.diag((lambda_rot ** 2).sum(axis=0)) / p)
        )
        rotation = u @ vt
        d = float(s.sum())
        if d_old != 0 and d / d_old < 1 + tol:
            break
    return loadings @ rotation


def method_efa(frame: pd.DataFrame, params: dict[str, Any]) -> dict[str, Any]:
    items = params.get("items") or []
    n_factors = params.get("n_factors")
    rotation = params.get("rotation", "varimax")
    if len(items) < 3:
        raise StatsError("VARIABLE_REQUIRED", "EFA 至少需要 3 个题项")
    data = frame[items].apply(pd.to_numeric, errors="coerce").dropna()
    n, p = data.shape
    if n < 50:
        raise StatsError("SAMPLE_TOO_SMALL", f"有效样本 {n} 少于 EFA 最低要求 50")
    if n < p * 3:
        raise StatsError("SAMPLE_ITEM_RATIO_LOW", f"样本与题项比 {n}:{p} 低于 3:1，按方案门槛拒绝 EFA")
    corr = np.corrcoef(data.to_numpy(dtype=float), rowvar=False)
    kmo, _ = _kmo(corr)
    det = float(np.linalg.det(corr))
    if det <= 0:
        raise StatsError("MATRIX_SINGULAR", "相关矩阵奇异，EFA 不可计算")
    chi2 = -((n - 1) - (2 * p + 5) / 6) * math.log(det)
    bartlett_p = float(stats.chi2.sf(chi2, p * (p - 1) / 2))
    eigenvalues, eigenvectors = np.linalg.eigh(corr)
    order = np.argsort(eigenvalues)[::-1]
    eigenvalues, eigenvectors = eigenvalues[order], eigenvectors[:, order]
    # 主轴因子法（principal axis factoring）
    smc = 1 - 1 / np.diag(np.linalg.pinv(corr))
    communality = np.clip(smc, 1e-3, 1 - 1e-6)
    loadings = None
    for _ in range(200):
        reduced = corr.copy()
        np.fill_diagonal(reduced, communality)
        values, vectors = np.linalg.eigh(reduced)
        idx = np.argsort(values)[::-1]
        values, vectors = values[idx], vectors[:, idx]
        keep = max(1, int(np.sum(values > 1))) if not n_factors else int(n_factors)
        keep = min(keep, p - 1)
        loadings = vectors[:, :keep] * np.sqrt(np.clip(values[:keep], 0, None))
        new_comm = (loadings ** 2).sum(axis=1)
        if np.max(np.abs(new_comm - communality)) < 1e-6:
            communality = new_comm
            break
        communality = new_comm
    assert loadings is not None
    if rotation == "varimax":
        loadings = _varimax(loadings)
    ss = (loadings ** 2).sum(axis=0)
    return {
        "test": "EFA (principal axis factoring)",
        "n": int(n),
        "k_items": int(p),
        "n_factors": int(loadings.shape[1]),
        "rotation": rotation,
        "kmo": _finite(kmo),
        "bartlett_p": _finite(bartlett_p),
        "eigenvalues": [_finite(float(v)) for v in eigenvalues[: min(p, 10)]],
        "loadings": [
            {"item": item, **{f"F{i + 1}": _finite(float(v)) for i, v in enumerate(row)}}
            for item, row in zip(items, loadings)
        ],
        "communalities": [{"item": item, "h2": _finite(float(v))} for item, v in zip(items, communality)],
        "variance_explained": [_finite(float(v)) for v in ss],
        "cumulative_variance_ratio": _finite(float(ss.sum() / p)),
        "gate": {"sample_ok": True, "kmo": _finite(kmo), "bartlett_p": _finite(bartlett_p)},
    }


def method_sample_size(frame: pd.DataFrame, params: dict[str, Any]) -> dict[str, Any]:
    kind = params.get("kind", "two_means")
    alpha = float(params.get("alpha", 0.05))
    power = float(params.get("power", 0.8))
    if not (0 < alpha < 1 and 0 < power < 1):
        raise StatsError("INVALID_PARAMETER", "alpha 与 power 必须在 (0,1) 区间")
    if kind == "two_means":
        d = float(params.get("effect_size", 0.5))
        if d == 0:
            raise StatsError("INVALID_PARAMETER", "效应量不能为 0")
        n = TTestIndPower().solve_power(effect_size=abs(d), alpha=alpha, power=power, ratio=1.0)
        return {"kind": kind, "n_per_group": int(math.ceil(float(n))), "total": int(math.ceil(float(n)) * 2), "alpha": alpha, "power": power, "effect_size": d, "assumptions": ["双侧检验", "两组等样本量", "独立观测"]}
    if kind == "two_proportions":
        p1 = float(params.get("p1", 0.5))
        p2 = float(params.get("p2", 0.4))
        h = proportion_effectsize(p1, p2)
        n = NormalIndPower().solve_power(effect_size=abs(h), alpha=alpha, power=power, ratio=1.0)
        return {"kind": kind, "n_per_group": int(math.ceil(float(n))), "total": int(math.ceil(float(n)) * 2), "alpha": alpha, "power": power, "p1": p1, "p2": p2, "cohens_h": _finite(h)}
    if kind == "correlation":
        r = float(params.get("r", 0.3))
        if not -0.999 < r < 0.999 or r == 0:
            raise StatsError("INVALID_PARAMETER", "相关系数需在 (-1,1) 且不为 0")
        z = np.arctanh(r)
        n = ((stats.norm.ppf(1 - alpha / 2) + stats.norm.ppf(power)) / z) ** 2 + 3
        return {"kind": kind, "n": int(math.ceil(float(n))), "alpha": alpha, "power": power, "r": r}
    if kind == "single_proportion":
        # 单比例估计：n = z²(1-α/2)·p(1-p)/e²（有限总体未做校正）。
        # 用途之一是复核设计成果里写明的样本量是否真按公式算出来。
        p = float(params.get("p", 0.5))
        margin = float(params.get("margin", 0.05))
        if not 0 < p < 1:
            raise StatsError("INVALID_PARAMETER", "比例 p 必须在 (0,1) 区间")
        if not 0 < margin < 1:
            raise StatsError("INVALID_PARAMETER", "误差界限 margin 必须在 (0,1) 区间")
        z = float(stats.norm.ppf(1 - alpha / 2))
        n = (z ** 2) * p * (1 - p) / (margin ** 2)
        return {
            "kind": kind,
            "n": int(math.ceil(float(n))),
            "alpha": alpha,
            "p": p,
            "margin": margin,
            "z": _finite(z),
            "formula": "n = z²(1-α/2) · p(1-p) / e²",
        }
    raise StatsError("METHOD_UNSUPPORTED", f"样本量计算暂不支持：{kind}")


def method_adjust_pvalues(frame: pd.DataFrame, params: dict[str, Any]) -> dict[str, Any]:
    p_values = params.get("p_values") or []
    method = params.get("method", "holm")
    if not p_values:
        raise StatsError("INVALID_PARAMETER", "缺少待校正的 p 值")
    if method not in {"holm", "bonferroni", "fdr_bh"}:
        raise StatsError("METHOD_UNSUPPORTED", "多重比较只支持 holm / bonferroni / fdr_bh")
    rejected, adjusted, _, _ = multipletests([float(p) for p in p_values], alpha=float(params.get("alpha", 0.05)), method=method)
    return {
        "method": method,
        "adjusted": [_finite(float(v)) for v in adjusted],
        "rejected": [bool(v) for v in rejected],
        "family_size": len(p_values),
    }


HANDLERS = {
    "descriptive": method_descriptive,
    "frequency": method_frequency,
    "crosstab": method_crosstab,
    "ttest_ind": method_ttest_ind,
    "ttest_paired": method_ttest_paired,
    "mannwhitney": method_mannwhitney,
    "wilcoxon": method_wilcoxon,
    "kruskal": method_kruskal,
    "anova": method_anova,
    "welch_anova": method_welch_anova,
    "correlation": method_correlation,
    "linear_regression": method_linear_regression,
    "logistic_regression": method_logistic_regression,
    "cronbach_alpha": method_cronbach_alpha,
    "kmo_bartlett": method_kmo_bartlett,
    "efa": method_efa,
    "sample_size": method_sample_size,
    "adjust_pvalues": method_adjust_pvalues,
}


def _versions() -> dict[str, str]:
    import platform

    return {
        "python": platform.python_version(),
        "numpy": np.__version__,
        "scipy": __import__("scipy").__version__,
        "pandas": pd.__version__,
        "statsmodels": sm.__version__ if hasattr(sm, "__version__") else "unknown",
    }


def _peak_rss_mb() -> float | None:
    """本进程的峰值 RSS（MB）。

    不能省着不用 tracemalloc：numpy/scipy 的大数组走原生分配，tracemalloc 看不到。
    worker 用 ``-I`` 隔离模式启动，不从 ``app`` 导入，因此这里直接读操作系统计数，
    不引入额外依赖。
    """

    try:
        if sys.platform == "win32":
            import ctypes
            import ctypes.wintypes as wt

            class _Counters(ctypes.Structure):
                _fields_ = [
                    ("cb", wt.DWORD),
                    ("PageFaultCount", wt.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            # 必须声明 argtypes：否则 HANDLE 被当成 32 位整数，调用静默失败、返回 0。
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            psapi.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(_Counters), wt.DWORD]
            psapi.GetProcessMemoryInfo.restype = wt.BOOL
            kernel32.GetCurrentProcess.restype = wt.HANDLE

            counters = _Counters()
            counters.cb = ctypes.sizeof(counters)
            handle = kernel32.GetCurrentProcess()
            if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                return round(counters.PeakWorkingSetSize / 1024 / 1024, 3)
            return None
        from pathlib import Path

        for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmHWM:"):
                return round(int(line.split()[1]) / 1024, 3)
        return None
    except Exception:  # noqa: BLE001 - 资源统计失败不应让计算失败
        return None


class _MemoryGuard:
    """子进程内的内存闸门。

    在子进程内部读自己的峰值是准的（父进程读子进程在沙箱/容器里可能拿回恒定
    值），所以「超限即中止」必须在这里做：一旦越过上限就立刻把结构化错误写进
    stdout 并硬退出，不再继续分配，避免把整台 2 GB 机器拖进交换区。
    """

    def __init__(self, limit_mb: int, interval: float = 0.2) -> None:
        self._limit_mb = limit_mb
        self._interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.tripped = False

    def _run(self) -> None:
        while not self._stop.is_set():
            peak = _peak_rss_mb()
            if peak is not None and self._limit_mb > 0 and peak > self._limit_mb:
                self.tripped = True
                _emit(
                    {
                        "ok": False,
                        "error_code": "STATS_MEMORY_LIMIT",
                        "message": f"统计计算超过内存上限 {self._limit_mb} MB，已中止（峰值 {peak:.0f} MB）",
                        "detail": {"peak_rss_mb": peak, "limit_mb": self._limit_mb},
                    }
                )
                os._exit(2)
            self._stop.wait(self._interval)

    def __enter__(self) -> "_MemoryGuard":
        if self._limit_mb > 0:
            self._thread = threading.Thread(target=self._run, name="stats-memory-guard", daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)


def _emit(output: dict[str, Any]) -> None:
    """把结果写到 stdout 字节流。

    Windows 上 stdout 默认编码可能是 GBK，``-I`` 隔离模式又会忽略
    PYTHONIOENCODING，中文变量名/类别会直接编码错误，所以只写 bytes。
    """

    sys.stdout.buffer.write(json.dumps(output, ensure_ascii=False).encode("utf-8"))
    sys.stdout.buffer.flush()


def run(payload: dict[str, Any]) -> dict[str, Any]:
    tracemalloc.start()
    limit_mb = int(payload.get("memory_limit_mb") or 0)
    method = payload.get("method")
    if method not in METHODS:
        raise StatsError("METHOD_UNSUPPORTED", f"未授权的统计方法：{method}")
    frame = None if method in {"sample_size", "adjust_pvalues"} else _load_frame(payload.get("data") or {})
    assert frame is not None or method in {"sample_size", "adjust_pvalues"}
    handler = HANDLERS[method]
    with _MemoryGuard(limit_mb):
        result = handler(frame, payload.get("params") or {}) if frame is not None else handler(None, payload.get("params") or {})  # type: ignore[arg-type]
    current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return {
        "ok": True,
        "method": method,
        "result": result,
        "software_versions": _versions(),
        "peak_memory_mb": round(peak / 1024 / 1024, 3),
        "peak_python_alloc_mb": round(current / 1024 / 1024, 3),
        "peak_rss_mb": _peak_rss_mb(),
        "memory_limit_mb": limit_mb,
    }


def main() -> None:
    try:
        raw = sys.stdin.buffer.read()
        payload = json.loads(raw.decode("utf-8"))
        output = run(payload)
    except StatsError as exc:
        output = {"ok": False, "error_code": exc.code, "message": exc.message, "detail": exc.detail}
    except Exception as exc:  # noqa: BLE001 - worker 必须总返回结构化错误
        output = {"ok": False, "error_code": "STATS_INTERNAL_ERROR", "message": f"{type(exc).__name__}: {exc}"}
    _emit(output)


if __name__ == "__main__":
    main()
