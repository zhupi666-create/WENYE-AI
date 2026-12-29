"""解释文本的指标级核验：变量、指标、数值、方向、单位、显著性。

第一版只核对「数字有没有出现过」，挡不住张冠李戴。这里把每一类错误都钉一个用例。
"""

from __future__ import annotations

import pytest

from app.modules.statistics.grounding import build_step_index, check_text, global_index

TTEST_STEP = {
    "step_id": "t1",
    "method": "ttest_ind",
    "result": {
        "result": {
            "statistic": -2.13,
            "p_value": 0.0412,
            "df": 34.2,
            "mean_difference": -0.42,
            "cohens_d": -0.71,
            "n": 40,
            "ci95_difference": [-0.82, -0.02],
        }
    },
    "effect_sizes": {"cohens_d": -0.71},
}

EFA_STEP = {
    "step_id": "e1",
    "method": "efa",
    "result": {
        "result": {
            "n_factors": 2,
            "kmo": 0.573,
            "cumulative_variance_ratio": 0.36,
            "n": 60,
        }
    },
}

ANOVA_STEP = {
    "step_id": "a1",
    "method": "anova",
    "result": {"result": {"f_stat": 4.85, "p_value": 0.0159, "eta_squared": 0.264, "df_between": 2, "df_within": 27}},
}

VARIABLES = ["group", "q1", "q2", "intention_score"]
ALPHA = 0.05


def _check(text: str, step: dict, *, semantic: bool = True) -> list[str]:
    return check_text(
        text,
        index=build_step_index(step),
        variables=VARIABLES,
        alpha=ALPHA,
        semantic=semantic,
    )


def test_correct_sentence_passes() -> None:
    text = "传承人组低于对照组（t=-2.13，p=0.0412），均值差 -0.42，Cohen's d=-0.71，n=40，差异显著。"
    assert _check(text, TTEST_STEP) == []


def test_rounded_number_is_accepted() -> None:
    assert _check("两组差异显著（p≈0.04）。", TTEST_STEP) == []


def test_metric_attached_to_wrong_value_is_caught() -> None:
    """把 p 值写成 t 值：数字在结果里，但挂在错的指标上。"""

    problems = _check("两组差异显著（t=0.0412）。", TTEST_STEP)
    assert problems
    assert any("p_value" in item and "t" in item for item in problems)


def test_metric_absent_from_step_is_caught() -> None:
    problems = _check("模型解释力 R²=0.41，t=-2.13。", TTEST_STEP)
    assert any("R²" in item or "r2" in item for item in problems)


def test_direction_contradiction_is_caught() -> None:
    problems = _check("传承人组显著高于对照组（p=0.0412，t=-2.13）。", TTEST_STEP)
    assert any("方向相反" in item for item in problems)


def test_direction_matches_negative_difference() -> None:
    assert _check("传承人组低于对照组（p=0.0412，均值差 -0.42）。", TTEST_STEP) == []


def test_significance_overclaim_is_caught() -> None:
    step = {
        "step_id": "t2",
        "method": "ttest_ind",
        "result": {"result": {"statistic": 1.02, "p_value": 0.314, "mean_difference": 0.11, "n": 40}},
    }
    problems = _check("两组差异显著（p=0.314，t=1.02）。", step)
    assert any("显著" in item for item in problems)


def test_significance_underclaim_is_caught() -> None:
    problems = _check("两组差异不显著（p=0.0412，t=-2.13）。", TTEST_STEP)
    assert any("不显著" in item for item in problems)


def test_percent_unit_requires_ratio_field() -> None:
    assert _check("两个因子累计解释方差 36%（KMO=0.573）。", EFA_STEP) == []
    problems = _check("两个因子累计解释方差 96%（KMO=0.573）。", EFA_STEP)
    assert any("96" in item for item in problems)


def test_unknown_variable_is_caught() -> None:
    problems = _check("传承意愿 q9_score 在两组间存在差异（t=-2.13）。", TTEST_STEP)
    assert any("q9_score" in item for item in problems)


def test_known_variable_is_accepted() -> None:
    assert _check("intention_score 在两组间存在差异（t=-2.13，p=0.0412）。", TTEST_STEP) == []


def test_anova_eta_and_f_are_matched() -> None:
    assert _check("组间差异显著（F=4.85，p=0.0159，η²=0.264）。", ANOVA_STEP) == []
    problems = _check("组间差异显著（F=0.264）。", ANOVA_STEP)
    assert problems


def test_summary_skips_direction_and_significance() -> None:
    index = global_index([build_step_index(TTEST_STEP), build_step_index(EFA_STEP)], ALPHA)
    text = "整体来看，两组的差异与两个因子的结构都可以在数据里对上（p=0.0412，KMO=0.573）。"
    assert check_text(text, index=index, variables=VARIABLES, alpha=ALPHA, semantic=False) == []


def test_summary_still_checks_numbers() -> None:
    index = global_index([build_step_index(TTEST_STEP)], ALPHA)
    problems = check_text("整体差异明显（p=0.777）。", index=index, variables=VARIABLES, alpha=ALPHA, semantic=False)
    assert problems


@pytest.mark.parametrize("metric_text", ["R²=0.36", "KMO=0.573", "η²=0.264"])
def test_metrics_from_other_steps_do_not_cross_validate(metric_text: str) -> None:
    """每个步骤只认自己的指标：EFA 的 KMO 不能拿来给 t 检验背书。"""

    problems = _check(f"结果如下：{metric_text}。", TTEST_STEP)
    assert problems
