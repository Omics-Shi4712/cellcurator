"""Judge 提示词素材的中英结构测试。"""

from extraction.prompts import (
    JUDGE_RUBRICS,
    JUDGE_RUBRICS_EN,
    judge_input_text,
    judge_prompt,
)

FOUR_TASKS = {
    "discover_experiment_designs",
    "assign_gsms_to_designs",
    "extract_design_relationships",
    "extract_gsm_facts",
}


def test_judge_rubrics_zh_and_en_have_same_four_tasks():
    assert set(JUDGE_RUBRICS) == FOUR_TASKS
    assert set(JUDGE_RUBRICS_EN) == FOUR_TASKS


def test_each_rubric_has_criteria_and_steps():
    for rubrics in (JUDGE_RUBRICS, JUDGE_RUBRICS_EN):
        for name, rubric in rubrics.items():
            assert rubric["criteria"].strip(), name
            assert len(rubric["evaluation_steps"]) >= 3, name


def test_judge_prompt_zh_keeps_chinese_labels_and_criteria():
    text = judge_prompt(
        {"task_name": "extract_gsm_facts", "evidence": {}, "candidate_output": {}}
    )
    assert "评审标准" in text
    assert "固定评估步骤" in text
    assert "单位换算" in text


def test_judge_prompt_en_uses_english_labels_and_criteria():
    text = judge_prompt(
        {"task_name": "extract_gsm_facts", "evidence": {}, "candidate_output": {}},
        language="en",
    )
    assert "Evaluation criteria" in text
    assert "Fixed evaluation steps" in text
    assert "unit conversion" in text


def test_judge_prompt_rejects_unknown_task():
    import pytest

    with pytest.raises(ValueError, match="no judge rubric"):
        judge_prompt({"task_name": "nope", "evidence": {}, "candidate_output": {}})


def test_judge_input_text_renders_both_languages():
    assert judge_input_text("t1", "crit", "GSM1") == "评测任务：t1\n评测标准：crit\n实体：GSM1"
    assert judge_input_text("t1", "crit", "GSM1", language="en") == (
        "Evaluation task: t1\nEvaluation criteria: crit\nEntity: GSM1"
    )
