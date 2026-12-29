"""问卷研究助手：确定性选变量、方法识别与缺失分类的单元测试。

这些用例不依赖模型、不依赖数据库：

* 维度识别只按数据字典标签与变量名前缀，必须与人工整理的维度一致；
* 研究问题到方法族的映射必须可预期，不能因措辞略变就换方法；
* 结构性空值（缺失码 / 整列未采集）必须与实际缺失分开计数。

真实统计数值的正确性仍由 ``tests/test_statistics.py`` 的标准数据集对照保证，
这里不重复实现统计公式。
"""

from __future__ import annotations

import pytest

from app.modules.statistics import questionnaire as qa

# 与「问卷_潜在传承人_麒麟舞分组」同构的最小 schema（只保留规划需要的字段）
SCHEMA = {
    "variables": {
        "ich_name": {"name": "ich_name", "label": "非遗项目名称", "kind": "categorical", "measure": "nominal", "role": "grouping", "unique": 7, "missing": 0, "missing_ratio": 0.0, "top_values": [{"label": "小金口麒麟舞", "count": 14}, {"label": "查拳", "count": 10}]},
        "group": {"name": "group", "label": "派生分组：小金口麒麟舞 / 其他项目（按 ich_name 归并）", "kind": "categorical", "measure": "nominal", "role": "grouping", "unique": 2, "missing": 0, "missing_ratio": 0.0, "top_values": [{"label": "其他项目", "count": 20}, {"label": "小金口麒麟舞", "count": 14}]},
        "gender": {"name": "gender", "label": "性别（1 男、2 女）", "kind": "likert", "measure": "ordinal", "role": "outcome", "unique": 2, "missing": 0, "missing_ratio": 0.0},
        "age": {"name": "age", "label": "年龄", "kind": "continuous", "measure": "scale", "role": "outcome", "unique": 19, "missing": 0, "missing_ratio": 0.0},
        "att_cognition": {"name": "att_cognition", "label": "态度：认知（1–7 分）", "kind": "likert", "measure": "ordinal", "role": "outcome", "unique": 4, "missing": 0, "missing_ratio": 0.0},
        "att_value": {"name": "att_value", "label": "态度：价值认同（1–7 分）", "kind": "likert", "measure": "ordinal", "role": "outcome", "unique": 4, "missing": 0, "missing_ratio": 0.0},
        "att_interest": {"name": "att_interest", "label": "态度：兴趣（1–7 分）", "kind": "likert", "measure": "ordinal", "role": "outcome", "unique": 4, "missing": 0, "missing_ratio": 0.0},
        "sn_family": {"name": "sn_family", "label": "主观规范：家人（1–7 分）", "kind": "likert", "measure": "ordinal", "role": "outcome", "unique": 4, "missing": 0, "missing_ratio": 0.0},
        "sn_social": {"name": "sn_social", "label": "主观规范：社会（1–7 分）", "kind": "likert", "measure": "ordinal", "role": "outcome", "unique": 4, "missing": 0, "missing_ratio": 0.0},
        "intention_engage": {"name": "intention_engage", "label": "传承意愿：参与（1–7 分）", "kind": "likert", "measure": "ordinal", "role": "outcome", "unique": 5, "missing": 0, "missing_ratio": 0.0},
        "intention_invest": {"name": "intention_invest", "label": "传承意愿：投入（1–7 分）", "kind": "likert", "measure": "ordinal", "role": "outcome", "unique": 5, "missing": 0, "missing_ratio": 0.0},
        "intention_career": {"name": "intention_career", "label": "传承意愿：以此为业（1–7 分）", "kind": "likert", "measure": "ordinal", "role": "outcome", "unique": 6, "missing": 0, "missing_ratio": 0.0},
    }
}

PROFILE = {
    "dataset_version_id": "dv_test",
    "file_name": "问卷_潜在传承人_麒麟舞分组.csv",
    "variable_schema": SCHEMA,
    "field_mapping": {"group": {"label": "派生分组"}, "att_cognition": {"label": "态度：认知"}},
    "quality": {"rows": 34, "columns": 12, "missing_cells": 0, "duplicate_rows": 0, "constant_columns": [], "missing_code_candidates": {}},
}


def test_dimension_detection_uses_dictionary_labels() -> None:
    dimensions = {dim["label"]: dim for dim in qa.detect_dimensions(SCHEMA)}
    assert set(dimensions) == {"态度", "主观规范", "传承意愿"}
    assert dimensions["态度"]["items"] == ["att_cognition", "att_value", "att_interest"]
    assert dimensions["传承意愿"]["size"] == 3
    # 单题的 gender/age 不应被当成维度
    assert all("gender" not in dim["items"] for dim in dimensions.values())


def test_group_candidate_prefers_explicit_grouping_field() -> None:
    candidates = qa._group_candidates(SCHEMA)
    picked = qa._pick_group(candidates, "比较小金口麒麟舞与其他项目的差异", "")
    assert picked is not None and picked["name"] == "group"
    assert picked["levels"] == 2


@pytest.mark.parametrize(
    ("message", "focus"),
    [
        ("数据质量检查", "quality"),
        ("请给出各主要变量的描述性统计", "descriptive"),
        ("各量表题的信度怎么样", "reliability"),
        ("按分组变量做交叉分析", "crosstab"),
        ("态度与传承意愿的相关分析", "correlation"),
        ("比较小金口麒麟舞与其他项目在传承意愿上的差异", "difference"),
        ("传承意愿受哪些因素影响", "regression"),
    ],
)
def test_focus_detection(message: str, focus: str) -> None:
    assert qa._detect_focus(message, qa.Options()) == focus


def test_difference_plan_uses_rank_test_for_ordinal_outcome() -> None:
    steps, selection, notes = qa._build_steps(PROFILE, "比较小金口麒麟舞与其他项目在传承意愿上的差异", qa.Options(), "difference")
    methods = [step["method"] for step in steps]
    assert methods[0] == "frequency"
    assert set(methods[1:]) == {"mannwhitney"}
    outcomes = [step["params"]["outcome"] for step in steps[1:]]
    assert outcomes == ["intention_engage", "intention_invest", "intention_career"]
    assert all(step["params"]["group"] == "group" for step in steps[1:])
    assert selection["group"]["name"] == "group"
    assert selection["dimensions"][0]["label"] == "传承意愿"
    assert any("维度总分" in note for note in notes)


def test_reliability_plan_targets_dimension_items() -> None:
    steps, _, _ = qa._build_steps(PROFILE, "这些量表题的信度怎么样", qa.Options(), "reliability")
    alpha_steps = [step for step in steps if step["method"] == "cronbach_alpha"]
    assert alpha_steps, "信度分析至少要有一步 Cronbach α"
    for step in alpha_steps:
        assert len(step["params"]["items"]) >= 2


def test_correlation_plan_uses_spearman_for_likert() -> None:
    steps, _, _ = qa._build_steps(PROFILE, "态度与传承意愿的相关分析", qa.Options(), "correlation")
    assert steps[0]["method"] == "correlation"
    assert steps[0]["params"]["method"] == "spearman"
    assert len(steps[0]["params"]["variables"]) >= 2


def test_missing_profile_separates_structural_from_actual() -> None:
    quality = {
        "rows": 34,
        "columns": 12,
        "missing_cells": 10,
        "duplicate_rows": 0,
        "constant_columns": [],
        "missing_code_candidates": {"sn_social": 4},
    }
    schema = {
        "variables": {
            "sn_social": {"missing": 4, "missing_ratio": 4 / 34},
            "intention_career": {"missing": 6, "missing_ratio": 1.0},
            "att_value": {"missing": 0, "missing_ratio": 0.0},
        }
    }
    profile = qa._missing_profile(quality, schema)
    assert profile["structural_cells"] == 10  # 4 个缺失码 + 6 个整列未采集
    assert profile["actual_missing_cells"] == 0
    assert profile["all_missing_variables"] == ["intention_career"]


def test_step_sentence_uses_real_numbers_and_labels() -> None:
    step = {
        "step_id": "s2",
        "method": "mannwhitney",
        "label": "Mann-Whitney U",
        "status": "completed",
        "result": {
            "result": {
                "test": "Mann-Whitney U",
                "groups": ["其他项目", "小金口麒麟舞"],
                "n": [20, 14],
                "median": [7.0, 5.0],
                "statistic": 193.5,
                "p_value": 0.045538,
                "rank_biserial": -0.3821,
            }
        },
    }
    text = qa._step_sentence(step)
    assert "193.5" in text and "0.04554" in text
    assert "其他项目=7" in text and "小金口麒麟舞=5" in text


def test_frequency_sentence_reads_categories() -> None:
    step = {
        "step_id": "s1",
        "method": "frequency",
        "label": "频数分布",
        "status": "completed",
        "result": {"result": {"variables": {"group": {"total": 34, "categories": [{"label": "其他项目", "count": 20}, {"label": "小金口麒麟舞", "count": 14}]}}}},
    }
    text = qa._step_sentence(step)
    assert "其他项目=20" in text and "小金口麒麟舞=14" in text and "合计 34" in text


def test_dictionary_parser_reads_chinese_description_column() -> None:
    from app.modules.m2_data_processing.service import parse_data_dictionary

    data = "字段名,含义说明,取值/编码规则\nich_type,非遗项目的类别,1=民间文学\natt_cognition,态度：文化认知,1-7分\n".encode("utf-8-sig")
    mapping = parse_data_dictionary("dictionary.csv", data)
    fields = mapping["fields"]
    assert fields["ich_type"]["label"] == "非遗项目的类别"
    assert fields["att_cognition"]["label"] == "态度：文化认知"


def test_infer_variable_schema_handles_missing_likert_and_constants() -> None:
    import pandas as pd
    from app.modules.statistics.dataset import infer_variable_schema

    frame = pd.DataFrame(
        {
            "ich_type": [3] * 16,
            "ich_level": [2] * 16,
            "att_cognition": [7, 4, 6, None] + [7] * 12,
            "intention_engage": [7, 4, 5, None] + [5] * 12,
        }
    )
    schema = infer_variable_schema(frame, {})
    variables = schema["variables"]
    assert variables["ich_type"]["kind"] == "constant"
    assert variables["ich_type"]["role"] == "descriptive"
    assert variables["att_cognition"]["kind"] == "likert"
    assert variables["att_cognition"]["measure"] == "ordinal"
    assert variables["intention_engage"]["role"] == "outcome"


def test_regression_plan_skips_constant_metadata_and_picks_varying_outcome() -> None:
    schema = {
        "variables": {
            "ich_type": {"name": "ich_type", "label": "非遗项目的类别", "kind": "constant", "measure": "nominal", "role": "descriptive", "unique": 1, "missing_ratio": 0.0},
            "ich_level": {"name": "ich_level", "label": "非遗项目的级别", "kind": "constant", "measure": "nominal", "role": "descriptive", "unique": 1, "missing_ratio": 0.0},
            "att_cognition": {"name": "att_cognition", "label": "态度：文化认知", "kind": "likert", "measure": "ordinal", "role": "outcome", "unique": 3, "missing_ratio": 0.125},
            "att_value": {"name": "att_value", "label": "态度：价值认同", "kind": "likert", "measure": "ordinal", "role": "outcome", "unique": 3, "missing_ratio": 0.125},
            "intention_engage": {"name": "intention_engage", "label": "传承意愿：从事", "kind": "likert", "measure": "ordinal", "role": "outcome", "unique": 4, "missing_ratio": 0.125},
            "intention_invest": {"name": "intention_invest", "label": "传承意愿：投入", "kind": "likert", "measure": "ordinal", "role": "outcome", "unique": 5, "missing_ratio": 0.125},
        }
    }
    profile = {"dataset_version_id": "dv_test", "file_name": "问卷.csv", "variable_schema": schema, "field_mapping": {}, "quality": {"rows": 16, "columns": 6}}
    steps, selection, _ = qa._build_steps(profile, "请分析潜在传承人的参与意愿、职业意愿及其相关因素", qa.Options(), "regression")
    step = steps[0]
    assert step["method"] == "linear_regression"
    assert step["params"]["outcome"] == "intention_engage"
    assert "att_cognition" in step["params"]["predictors"]
    assert "ich_type" not in step["params"]["predictors"]
    assert all(dim["label"] != "ich" for dim in selection["dimensions"])


def test_regression_rejects_constant_explicit_outcome() -> None:
    schema = {
        "variables": {
            "ich_type": {"name": "ich_type", "label": "非遗项目的类别", "kind": "constant", "measure": "nominal", "role": "descriptive", "unique": 1, "missing_ratio": 0.0},
            "att_cognition": {"name": "att_cognition", "label": "态度：文化认知", "kind": "likert", "measure": "ordinal", "role": "outcome", "unique": 3, "missing_ratio": 0.0},
            "att_value": {"name": "att_value", "label": "态度：价值认同", "kind": "likert", "measure": "ordinal", "role": "outcome", "unique": 3, "missing_ratio": 0.0},
        }
    }
    profile = {"dataset_version_id": "dv_test", "file_name": "问卷.csv", "variable_schema": schema, "field_mapping": {}, "quality": {"rows": 16, "columns": 3}}
    with pytest.raises(ValueError) as exc:
        qa._build_steps(profile, "分析影响因素", qa.Options(outcome_variable="ich_type"), "regression")
    assert "没有变异" in str(exc.value)
