"""鹏程模块1 · 历届学生信息查询：接口与匹配测试（本次新增）。

使用说明（Windows，PowerShell）：
  1. 首次先建虚拟环境并安装依赖（只需一次）：
       cd Backend\\pc
       python -m venv .venv
       .\\.venv\\Scripts\\python.exe -m pip install -r ..\\..\\requirements.txt
  2. 只跑本文件：
       cd Backend\\pc
       .\\.venv\\Scripts\\python.exe -m pytest tests\\test_alumni.py -v
  3. 跑全量测试（含既有模块2测试）：
       cd Backend\\pc
       .\\.venv\\Scripts\\python.exe -m pytest tests -v

依赖环境变量（tests/conftest.py 已统一设置）：
  LLM_API_KEY=""、STORE_BACKEND="json" → 测试永远走离线/文件后端。

覆盖点：
  - 检索：关键词 / 去向类型 / 专业 / 城市 / 标签 / 毕业年份 / 分页
  - 详情与 404；4.1 相似案例匹配（排序、可溯源、确定性、权限）
  - 录入维护（就业指导中心 career 角色）与越权拒绝
  - 审计留痕；mock 文件坏数据启动失败
"""

import json

import pytest
from fastapi.testclient import TestClient

from app.alumni import store
from app.alumni.data import AlumniDataError, load_file
from app.main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def fresh_store():
    """每个用例前后重置内存知识库，避免 CRUD 用例互相污染。"""
    store.reset()
    yield
    store.reset()


# ---------- 检索 ----------

def test_list_alumni_returns_all_seeded_sorted():
    res = client.get("/alumni")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["total"] == 16
    assert len(body["items"]) == 16
    years = [item["grad_year"] for item in body["items"]]
    assert years == sorted(years, reverse=True)


def test_search_by_keyword():
    assert client.get("/alumni", params={"q": "201610700001"}).json()["total"] == 1

    res = client.get("/alumni", params={"q": "华为"}).json()
    assert res["total"] == 1 and res["items"][0]["id"] == "201610700001"

    # 关键词也能命中去向岗位
    assert client.get("/alumni", params={"q": "前端开发工程师"}).json()["total"] == 3


def test_search_filters():
    res = client.get("/alumni", params={"destination_type": "升学"}).json()
    assert res["total"] == 3
    assert all(
        any(d["type"] == "升学" for d in item["destinations"]) for item in res["items"]
    )

    assert client.get("/alumni", params={"major": "软件工程"}).json()["total"] == 3
    assert client.get("/alumni", params={"grad_year": "2020"}).json()["total"] == 5
    assert client.get("/alumni", params={"tag": "后端开发"}).json()["total"] == 5

    res = client.get("/alumni", params={"city": "西安"}).json()
    assert res["total"] == 10
    assert all(
        item["city"] == "西安" or any(d["city"] == "西安" for d in item["destinations"])
        for item in res["items"]
    )


def test_search_pagination():
    page1 = client.get("/alumni", params={"limit": 5, "offset": 0}).json()
    page2 = client.get("/alumni", params={"limit": 5, "offset": 5}).json()
    assert page1["total"] == page2["total"] == 16
    assert len(page1["items"]) == 5 and len(page2["items"]) == 5
    ids = {i["id"] for i in page1["items"]} & {i["id"] for i in page2["items"]}
    assert not ids


# ---------- 详情 ----------

def test_alumni_detail_and_not_found():
    res = client.get("/alumni/201610700001")
    assert res.status_code == 200
    body = res.json()
    assert body["name"] == "陈志远"
    assert body["destinations"][0]["type"] == "就业"
    assert body["tags"] and body["skills"]

    missing = client.get("/alumni/not-exist")
    assert missing.status_code == 404
    assert missing.json()["code"] == "ALUMNI_NOT_FOUND"


# ---------- 4.1 相似案例匹配 ----------

def test_match_requires_known_student():
    res = client.get("/alumni/match/999")
    assert res.status_code == 404
    assert res.json()["code"] == "STUDENT_NOT_FOUND"


def test_match_enforces_student_scope():
    headers = {"X-User-Id": "student_001"}
    res = client.get("/alumni/match/202210700002", headers=headers)
    assert res.status_code == 403
    assert res.json()["code"] == "FORBIDDEN_STUDENT"


def test_match_returns_ranked_explainable_cases():
    res = client.get("/alumni/match/202210700001")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["student_id"] == "202210700001"
    assert len(body["matches"]) == 5

    scores = [m["score"] for m in body["matches"]]
    assert scores == sorted(scores, reverse=True)
    assert 0 <= min(scores) and max(scores) <= 100

    top = body["matches"][0]
    # 张晨：计算机科学与技术、后端开发、西安、绩点 3.57 →
    # 确定性打分下，2020届同专业同方向同城的陈志远应排第一
    assert top["alumni"]["id"] == "201610700001"
    assert top["score"] >= 80

    for match in body["matches"]:
        assert len(match["dimensions"]) == 5
        assert sum(d["score"] for d in match["dimensions"]) == match["score"]
        for dim in match["dimensions"]:
            assert dim["name"] and dim["evidence"], dim
        assert match["summary"]
        assert match["alumni"]["destinations"], "案例必须可溯源到去向"


def test_match_is_deterministic_and_respects_top_n():
    first = client.get("/alumni/match/202210700001", params={"top_n": 3}).json()
    second = client.get("/alumni/match/202210700001", params={"top_n": 3}).json()
    assert first == second
    assert len(first["matches"]) == 3


def test_student_can_match_self():
    headers = {"X-User-Id": "student_001"}
    res = client.get("/alumni/match/202210700001", headers=headers)
    assert res.status_code == 200
    assert res.json()["matches"]


# ---------- 录入维护（就业指导中心） ----------

def test_write_forbidden_for_non_career():
    body = {"name": "测试学生", "major": "计算机科学与技术"}
    for headers in ({"X-User-Id": "student_001"}, {"X-User-Id": "teacher_001"}):
        assert client.post("/alumni", json=body, headers=headers).status_code == 403
        assert (
            client.patch(
                "/alumni/201610700001", json={"note": "x"}, headers=headers
            ).status_code
            == 403
        )
        assert (
            client.delete("/alumni/201610700001", headers=headers).status_code == 403
        )


def test_crud_lifecycle_as_career():
    headers = {"X-User-Id": "career_001"}
    body = {
        "name": "钱多多",
        "major": "计算机科学与技术",
        "grad_year": "2022",
        "gpa": 3.4,
        "skills": ["Java", "Spring Boot"],
        "tags": ["后端开发", "Java"],
        "destinations": [
            {
                "type": "就业",
                "organization": "西安华为技术有限公司",
                "position": "Java 后端开发工程师",
                "city": "西安",
            }
        ],
    }
    created = client.post("/alumni", json=body, headers=headers)
    assert created.status_code == 201, created.text
    profile = created.json()
    assert profile["id"].startswith("alu_")
    assert profile["created_by"] == "career_001"
    assert profile["city"] == "西安" and profile["source"] == "manual"

    # 检索能立即查到新记录
    found = client.get("/alumni", params={"q": "钱多多"}).json()
    assert found["total"] == 1 and found["items"][0]["id"] == profile["id"]

    # 学号冲突 → 409
    dup = client.post(
        "/alumni", json={**body, "id": "201610700001"}, headers=headers
    )
    assert dup.status_code == 409 and dup.json()["code"] == "ALUMNI_EXISTS"

    # 维护：只更新显式字段
    patched = client.patch(
        f"/alumni/{profile['id']}",
        json={"name": "钱多多（改）", "gpa": 3.5},
        headers=headers,
    )
    assert patched.status_code == 200, patched.text
    updated = patched.json()
    assert updated["name"] == "钱多多（改）"
    assert updated["gpa"] == 3.5
    assert updated["updated_by"] == "career_001" and updated["updated_at"]
    assert updated["major"] == "计算机科学与技术"

    # 删除
    deleted = client.delete(f"/alumni/{profile['id']}", headers=headers)
    assert deleted.status_code == 200 and deleted.json()["deleted"] is True
    assert client.get(f"/alumni/{profile['id']}").status_code == 404
    again = client.delete(f"/alumni/{profile['id']}", headers=headers)
    assert again.status_code == 404 and again.json()["code"] == "ALUMNI_NOT_FOUND"


# ---------- 审计留痕 ----------

def test_alumni_actions_leave_audit_trail():
    client.get("/alumni/201610700001")
    client.get("/alumni/match/202210700001")
    headers = {"X-User-Id": "career_001"}
    created = client.post(
        "/alumni",
        json={"name": "审计测试", "major": "计算机科学与技术"},
        headers=headers,
    ).json()
    client.patch(
        f"/alumni/{created['id']}", json={"note": "audit"}, headers=headers
    )
    client.delete(f"/alumni/{created['id']}", headers=headers)

    def audit_entries(action: str, target_id: str) -> list:
        res = client.get(
            "/audit", params={"action": action, "target_id": target_id}
        )
        assert res.status_code == 200, res.text
        return res.json()["items"]

    assert audit_entries("alumni.view", "201610700001")
    assert audit_entries("alumni.match", "202210700001")
    assert audit_entries("alumni.create", created["id"])
    assert audit_entries("alumni.update", created["id"])
    assert audit_entries("alumni.delete", created["id"])

    # 学生不能读审计
    res = client.get("/audit", headers={"X-User-Id": "student_001"})
    assert res.status_code == 403


# ---------- mock 文件校验 ----------

def test_bad_alumni_file_fails_fast(tmp_path):
    bad_json = tmp_path / "alumni.json"
    bad_json.write_text("{ not json", encoding="utf-8")
    with pytest.raises(AlumniDataError):
        load_file(bad_json)

    wrong_shape = tmp_path / "alumni.json"
    wrong_shape.write_text(json.dumps({"students": []}), encoding="utf-8")
    with pytest.raises(AlumniDataError):
        load_file(wrong_shape)

    dup = tmp_path / "alumni.json"
    dup.write_text(
        json.dumps(
            {
                "alumni": [
                    {"id": "x", "name": "甲"},
                    {"id": "x", "name": "乙"},
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(AlumniDataError):
        load_file(dup)

    empty = tmp_path / "alumni.json"
    empty.write_text(json.dumps({"alumni": []}), encoding="utf-8")
    with pytest.raises(AlumniDataError):
        load_file(empty)
