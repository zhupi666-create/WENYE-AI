"""阶段五专项测试：受控统计执行器、数据管理、StatResult、混合方法整合。

统计正确性用两条独立参照：

1. R 官方文档给出的标准数据集结果（sleep 的 Welch t、PlantGrowth 的 ANOVA、
   mtcars 的 Pearson r、UCBAdmissions 的卡方），数值容差 1e-6～1e-4；
2. 解析式独立复算（Cronbach α、KMO/Bartlett 的公式实现、OLS 的正规方程）。

不依赖模型：模型关闭时统计表必须完整，这是本阶段的硬要求。
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from app.modules.statistics.runner import StatisticsError, execute, stats_environment_status


# ---------------------------------------------------------------------------
# 标准数据集（取自 R datasets 文档，数值逐项核对）
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def sleep_frame() -> pd.DataFrame:
    # R: t.test(extra ~ group, data = sleep) → t = -1.8608, df = 17.776, p = 0.07939
    return pd.DataFrame({
        "extra": [0.7, -1.6, -0.2, -1.2, -0.1, 3.4, 3.7, 0.8, 0.0, 2.0,
                  1.9, 0.8, 1.1, 0.1, -0.1, 4.4, 5.5, 1.6, 4.6, 3.4],
        "group": ["1"] * 10 + ["2"] * 10,
    })


@pytest.fixture(scope="module")
def plant_growth_frame() -> pd.DataFrame:
    # R: summary(aov(weight ~ group, data = PlantGrowth)) → F = 4.846, p = 0.01591, df = 2, 27
    return pd.DataFrame({
        "weight": [4.17, 5.58, 5.18, 6.11, 4.50, 4.61, 5.17, 4.53, 5.33, 5.14,
                   4.81, 4.17, 4.41, 3.59, 5.87, 3.83, 6.03, 4.89, 4.32, 4.69,
                   6.31, 5.12, 5.54, 5.50, 5.37, 5.29, 4.92, 6.15, 5.80, 5.26],
        "group": ["ctrl"] * 10 + ["trt1"] * 10 + ["trt2"] * 10,
    })


@pytest.fixture(scope="module")
def anscombe_frame() -> pd.DataFrame:
    # R: cor(anscombe$x1, anscombe$y1) → 0.8164205（Anscombe 四重奏，公开标准数据集）
    return pd.DataFrame({
        "x1": [10, 8, 13, 9, 11, 14, 6, 4, 12, 7, 5],
        "y1": [8.04, 6.95, 7.58, 8.81, 8.33, 9.96, 7.24, 4.26, 10.84, 4.82, 5.68],
    })


def test_stats_environment_is_python_313():
    status = stats_environment_status()
    assert status["ready"] is True
    assert status["versions"]["python"].startswith("3.13")
    assert {"numpy", "scipy", "pandas", "statsmodels"} <= set(status["versions"])


def test_welch_t_matches_r_sleep(sleep_frame):
    result = execute("ttest_ind", {"group": "group", "outcome": "extra", "welch": True}, frame=sleep_frame)["result"]
    assert result["statistic"] == pytest.approx(-1.860813, abs=1e-5)
    assert result["df"] == pytest.approx(17.77647, abs=1e-4)
    assert result["p_value"] == pytest.approx(0.0793941, abs=1e-6)
    assert result["mean_difference"] == pytest.approx(-1.58, abs=1e-9)
    assert result["cohens_d"] is not None


def test_anova_matches_r_plant_growth(plant_growth_frame):
    result = execute("anova", {"group": "group", "outcome": "weight"}, frame=plant_growth_frame)["result"]
    assert result["statistic"] == pytest.approx(4.846088, abs=1e-5)
    assert result["p_value"] == pytest.approx(0.01590996, abs=1e-7)
    assert (result["df_between"], result["df_within"]) == (2, 27)


def test_pearson_matches_r_anscombe(anscombe_frame):
    result = execute("correlation", {"variables": ["x1", "y1"], "method": "pearson"}, frame=anscombe_frame)["result"]
    pair = result["pairs"][0]
    assert pair["r"] == pytest.approx(0.8164205, abs=1e-7)
    assert pair["n"] == 11
    assert pair["ci95_r"][0] < pair["r"] < pair["ci95_r"][1]


def test_chi_square_matches_r_ucb():
    # UCBAdmissions 的性别×录取边际表（R: chisq.test 边际表）
    # 男 1198 录取 / 1493 未录取；女 557 录取 / 1278 未录取
    # R chisq.test(matrix(c(1198,557,1493,1278), nrow=2)) → X² = 92.205, df = 1
    frame = pd.DataFrame({
        "gender": ["M"] * 2691 + ["F"] * 1835,
        "admit": ["yes"] * 1198 + ["no"] * 1493 + ["yes"] * 557 + ["no"] * 1278,
    })
    result = execute("crosstab", {"row": "gender", "col": "admit"}, frame=frame)["result"]
    assert result["chi2"] == pytest.approx(92.2053, abs=1e-3)
    assert result["df"] == 1
    assert result["p_value"] < 1e-15
    assert result["fisher_exact"]["p_value"] is not None


def test_cronbach_alpha_matches_closed_form():
    rng = np.random.default_rng(11)
    latent = rng.normal(size=200)
    frame = pd.DataFrame({
        "q1": latent + rng.normal(scale=0.5, size=200),
        "q2": latent + rng.normal(scale=0.5, size=200),
        "q3": latent + rng.normal(scale=0.5, size=200),
        "q4": latent + rng.normal(scale=0.5, size=200),
    })
    result = execute("cronbach_alpha", {"items": ["q1", "q2", "q3", "q4"]}, frame=frame)["result"]
    items = frame[["q1", "q2", "q3", "q4"]]
    k = 4
    expected = k / (k - 1) * (1 - items.var(ddof=1).sum() / items.sum(axis=1).var(ddof=1))
    assert result["alpha"] == pytest.approx(float(expected), abs=1e-9)
    assert len(result["item_total"]) == 4


def test_kmo_bartlett_matches_manual_formula():
    rng = np.random.default_rng(5)
    latent = rng.normal(size=300)
    frame = pd.DataFrame({f"i{i}": latent + rng.normal(scale=0.6, size=300) for i in range(1, 7)})
    result = execute("kmo_bartlett", {"items": list(frame.columns)}, frame=frame)["result"]
    corr = np.corrcoef(frame.to_numpy(), rowvar=False)
    inv = np.linalg.inv(corr)
    d = np.sqrt(np.diag(inv))
    partial = -inv / np.outer(d, d)
    np.fill_diagonal(partial, 0)
    off = corr.copy()
    np.fill_diagonal(off, 0)
    expected_kmo = (off ** 2).sum() / ((off ** 2).sum() + (partial ** 2).sum())
    assert result["kmo"] == pytest.approx(float(expected_kmo), abs=1e-9)
    det = np.linalg.det(corr)
    n, p = frame.shape
    expected_chi2 = -((n - 1) - (2 * p + 5) / 6) * math.log(det)
    assert result["bartlett_chi2"] == pytest.approx(float(expected_chi2), abs=1e-8)
    assert result["df"] == 15


def test_ols_matches_normal_equations():
    rng = np.random.default_rng(3)
    x1 = rng.normal(size=120)
    x2 = rng.normal(size=120)
    y = 2.5 + 1.4 * x1 - 0.8 * x2 + rng.normal(scale=0.7, size=120)
    frame = pd.DataFrame({"y": y, "x1": x1, "x2": x2})
    result = execute("linear_regression", {"outcome": "y", "predictors": ["x1", "x2"]}, frame=frame)["result"]
    design = np.column_stack([np.ones(len(frame)), frame["x1"], frame["x2"]])
    beta, *_ = np.linalg.lstsq(design, frame["y"], rcond=None)
    terms = {item["term"]: item for item in result["coefficients"]}
    assert terms["常数项"]["b"] == pytest.approx(float(beta[0]), abs=1e-8)
    assert terms["x1"]["b"] == pytest.approx(float(beta[1]), abs=1e-8)
    assert terms["x2"]["b"] == pytest.approx(float(beta[2]), abs=1e-8)
    resid = frame["y"] - design @ beta
    total = ((frame["y"] - frame["y"].mean()) ** 2).sum()
    assert result["r2"] == pytest.approx(float(1 - (resid ** 2).sum() / total), abs=1e-9)


def test_logistic_regression_returns_or_and_auc():
    rng = np.random.default_rng(9)
    x = rng.normal(size=250)
    p = 1 / (1 + np.exp(-(-0.4 + 1.2 * x)))
    y = (rng.random(250) < p).astype(int)
    frame = pd.DataFrame({"y": y, "x": x})
    result = execute("logistic_regression", {"outcome": "y", "predictors": ["x"]}, frame=frame)["result"]
    term = next(item for item in result["coefficients"] if item["term"] == "x")
    assert term["odds_ratio"] == pytest.approx(math.exp(term["b"]), rel=1e-12)
    assert 0.0 <= result["auc"] <= 1.0
    assert result["n"] == 250


def test_efa_runs_and_reports_loadings():
    rng = np.random.default_rng(21)
    f1 = rng.normal(size=400)
    f2 = rng.normal(size=400)
    frame = pd.DataFrame({
        **{f"a{i}": f1 + rng.normal(scale=0.4, size=400) for i in range(1, 5)},
        **{f"b{i}": f2 + rng.normal(scale=0.4, size=400) for i in range(1, 5)},
    })
    result = execute("efa", {"items": list(frame.columns), "rotation": "varimax"}, frame=frame)["result"]
    assert result["n_factors"] >= 2
    assert result["kmo"] > 0.6
    assert len(result["loadings"]) == 8
    assert result["cumulative_variance_ratio"] > 0.5


def test_sample_size_and_adjust():
    size = execute("sample_size", {"kind": "two_means", "effect_size": 0.5, "alpha": 0.05, "power": 0.8})["result"]
    # G*Power/pwr 对 d=0.5、α=.05、power=.8 的双侧独立 t 给 n≈64/组
    assert size["n_per_group"] == 64
    adjusted = execute("adjust_pvalues", {"p_values": [0.01, 0.04, 0.03], "method": "holm"})["result"]
    assert adjusted["family_size"] == 3
    assert adjusted["adjusted"][0] <= adjusted["adjusted"][1]


def test_constant_outcome_is_rejected():
    frame = pd.DataFrame({"g": ["a"] * 5 + ["b"] * 5, "y": [1.0] * 10})
    with pytest.raises(StatisticsError) as exc:
        execute("ttest_ind", {"group": "g", "outcome": "y"}, frame=frame)
    assert exc.value.code == "ZERO_VARIANCE"


def test_unknown_method_is_rejected():
    frame = pd.DataFrame({"y": [1, 2, 3]})
    with pytest.raises(StatisticsError) as exc:
        execute("cfa", {"items": ["y"]}, frame=frame)
    assert exc.value.code == "METHOD_UNSUPPORTED"


def test_efa_small_sample_is_refused():
    rng = np.random.default_rng(1)
    frame = pd.DataFrame({f"i{i}": rng.normal(size=20) for i in range(1, 8)})
    with pytest.raises(StatisticsError) as exc:
        execute("efa", {"items": list(frame.columns)}, frame=frame)
    assert exc.value.code == "SAMPLE_TOO_SMALL"
