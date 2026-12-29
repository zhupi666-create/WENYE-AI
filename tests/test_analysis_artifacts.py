from time import sleep

from fastapi.testclient import TestClient

from app.main import app


client = TestClient(app)


def _wait(task_id: str) -> dict:
    for _ in range(80):
        result = client.get(f"/api/v1/tasks/{task_id}").json()
        if result["status"] in {"SUCCEEDED", "FAILED", "CANCELLED"}:
            return result
        sleep(0.02)
    return result


def test_qualitative_analysis_and_report_exports() -> None:
    project = client.post("/api/v1/projects", json={"name": "质性分析闭环", "topic": "访谈"}).json()
    project_id = project["project_id"]
    source = client.post(
        f"/api/v1/projects/{project_id}/sources",
        files={"file": ("访谈.txt", "采访人：你觉得传承难在哪里？\n受访者：学习时间不足。\n受访者：家人支持会让我继续。", "text/plain")},
        data={"source_type": "interview", "title": "访谈"},
    ).json()
    assert _wait(client.post(f"/api/v1/source-versions/{source['latest_version_id']}/process").json()["task_id"])["status"] == "SUCCEEDED"
    analysis = client.post(
        f"/api/v1/projects/{project_id}/analysis-runs",
        json={"analysis_type": "qualitative", "source_version_ids": [source["latest_version_id"]], "research_question": "归纳主要困难"},
    )
    assert analysis.status_code == 201
    result = analysis.json()
    assert len(result["output"]["views"]) == 2
    assert result["output"]["views"][0]["evidence_id"].startswith("ev_")
    assert not result["output"]["open_codes"]
    report = client.post(
        f"/api/v1/projects/{project_id}/reports",
        json={"artifact_type": "interview_report", "title": "访谈报告", "analysis_run_ids": [result["analysis_run_id"]]},
    )
    assert report.status_code == 201
    version_id = report.json()["artifact_version_id"]
    assert client.get(f"/api/v1/artifact-versions/{version_id}/download?format=markdown").status_code == 200
    assert client.get(f"/api/v1/artifact-versions/{version_id}/download?format=docx").status_code == 200
    assert client.get(f"/api/v1/artifact-versions/{version_id}/download?format=xlsx").status_code == 200


def test_questionnaire_preview_and_python_statistics() -> None:
    project = client.post("/api/v1/projects", json={"name": "定量分析闭环", "topic": "问卷"}).json()
    project_id = project["project_id"]
    csv = "age,group,willing\n20,A,yes\n21,A,no\n30,B,yes\n"
    source = client.post(
        f"/api/v1/projects/{project_id}/sources",
        files={"file": ("问卷.csv", csv, "text/csv")},
        data={"source_type": "questionnaire", "title": "问卷"},
    ).json()
    assert _wait(client.post(f"/api/v1/source-versions/{source['latest_version_id']}/process").json()["task_id"])["status"] == "SUCCEEDED"
    datasets = client.get(f"/api/v1/projects/{project_id}/datasets").json()["datasets"]
    assert len(datasets) == 1
    dataset_id = datasets[0]["dataset_version_id"]
    preview = client.get(f"/api/v1/projects/{project_id}/datasets/{dataset_id}/preview").json()
    assert preview["rows"] == 3
    analysis = client.post(
        f"/api/v1/projects/{project_id}/analysis-runs",
        json={"analysis_type": "quantitative", "dataset_version_id": dataset_id, "research_question": "描述样本", "parameters": {"fields": ["age", "group"], "cross_fields": ["group", "willing"]}},
    )
    assert analysis.status_code == 201
    output = analysis.json()["output"]
    assert output["descriptive"]["age"]["mean"] == 23.666667
    assert output["cross_analysis"]["effective_n"] == 3


def test_questionnaire_upload_accepts_optional_dictionary_and_binds_mapping() -> None:
    project = client.post("/api/v1/projects", json={"name": "问卷字典上传", "topic": "问卷"}).json()
    project_id = project["project_id"]
    csv = "age,group,willing\n20,A,yes\n21,A,no\n"
    dictionary = "变量名,题目,编码,选项\nage,年龄,,\ngroup,组别,A,甲组\ngroup,组别,B,乙组\n"
    source = client.post(
        f"/api/v1/projects/{project_id}/sources",
        files={
            "file": ("问卷字典.csv", csv, "text/csv"),
            "dictionary_file": ("数据字典.csv", dictionary, "text/csv"),
        },
        data={"source_type": "questionnaire", "title": "带字典问卷"},
    ).json()
    task = client.post(f"/api/v1/source-versions/{source['latest_version_id']}/process").json()
    assert _wait(task["task_id"])["status"] == "SUCCEEDED"
    datasets = client.get(f"/api/v1/projects/{project_id}/datasets").json()["datasets"]
    assert datasets[0]["dictionary_status"] == "已配置数据字典"
    assert datasets[0]["field_mapping"]["group"]["options"]["A"] == "甲组"
    preview = client.get(f"/api/v1/projects/{project_id}/datasets/{datasets[0]['dataset_version_id']}/preview").json()
    assert preview["dictionary_status"] == "已保存字段映射"
