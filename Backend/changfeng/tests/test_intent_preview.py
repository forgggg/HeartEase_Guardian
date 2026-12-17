import json

from fastapi.testclient import TestClient

from Backend.changfeng.main import Settings, create_app
from Backend.moderation.review import SemanticResult

OWNER = {"Authorization": "Bearer preview-a"}
LIMITED = {"Authorization": "Bearer preview-b"}


def settings(tmp_path, **overrides):
    return Settings(
        _env_file=None, db_path=tmp_path / "chat.sqlite3", intent_preview=True,
        dev_tokens={"preview_teacher": "preview-a", "preview_teacher_limited": "preview-b"},
        **overrides,
    )


def chat(client, credential=OWNER):
    created = client.post("/v1/chat/sessions", headers=credential)
    assert created.status_code == 201
    path = f"/v1/chat/sessions/{created.json()['session_id']}/messages"

    def send(message, key):
        response = client.post(path, json={"client_message_id": key, "message": message}, headers=credential)
        assert response.status_code == 200
        return json.loads(response.text.rsplit("data: ", 1)[-1])

    return send


async def allow_review(request):
    return SemanticResult(verdict="allow", reviewed_fields=request.content.keys(), risk_labels=set())


def test_graduation_gap_keeps_working_without_intent_model(tmp_path):
    async def unavailable_model(*_):
        raise TimeoutError

    app = create_app(settings(tmp_path), semantic_review=allow_review, intent_model=unavailable_model)
    with TestClient(app) as client:
        result = chat(client)("李欣悦本科还差多少才能结束学业？", "1")
        assert result["status"] == "answered"
        assert "样例要求修满 158 学分，当前已修 157 学分，还差 1 学分" in result["reply"]["text"]
        assert "待通过的必修课为计算机网络" in result["reply"]["text"]


def test_sse_follow_up_returns_all_visible_same_names_and_replays(tmp_path):
    with TestClient(create_app(settings(tmp_path), semantic_review=allow_review)) as client:
        send = chat(client)
        first = send("这位同学会不会延毕？", "1")
        assert first["status"] == "needs_info"
        assert first["missing_fields"] == ["student_name"]
        second = send("张晨", "2")
        assert second["status"] == "answered"
        text = second["reply"]["text"]
        assert "2022 级，计科 1 班" in text and "2023 级，计科 2 班" in text
        assert "计科 3 班" not in text
        assert send("张晨", "2") == second
        assert send("他现在有延毕风险吗？", "3")["status"] == "needs_info"


def test_policy_dependency_uses_each_students_own_plan_and_scope(tmp_path):
    with TestClient(create_app(settings(tmp_path), semantic_review=allow_review)) as client:
        result = chat(client)("先查张晨的毕业要求，再看看他会不会延毕", "1")
        text = result["reply"]["text"]
        assert "2022 级，计科 1 班） · 样例要求 160 学分" in text
        assert "2023 级，计科 2 班） · 样例要求 158 学分" in text
        assert "计科 3 班" not in text

        limited = chat(client, LIMITED)
        text = limited("给张晨一些就业建议", "1")["reply"]["text"]
        assert "Java 后端开发" in text
        assert "软件测试" not in text
        assert "在当前可查范围内未找到匹配学生" in limited("查询李欣悦的基本信息", "2")["reply"]["text"]


def test_partial_turn_runs_independent_work_and_resumes_only_pending_policy(tmp_path):
    with TestClient(create_app(settings(tmp_path), semantic_review=allow_review)) as client:
        send = chat(client)
        result = send("查一下毕业要求，也给张晨一些就业建议", "1")
        assert result["status"] == "partial"
        assert "计科 2 班" in result["reply"]["text"]
        assert "想查哪位同学" in result["reply"]["text"]
        result = send("2023级计科专业", "2")
        assert result["status"] == "answered"
        assert "158 学分" in result["reply"]["text"]
        assert "就业" not in result["reply"]["text"]


def test_unapproved_clarification_does_not_become_pending(tmp_path):
    async def review(request):
        if request.direction == "output" and "哪位同学" in request.content["text"]:
            return SemanticResult(
                verdict="risk", reviewed_fields=request.content.keys(), risk_labels={"policy_violation"},
            )
        return await allow_review(request)

    with TestClient(create_app(settings(tmp_path), semantic_review=review)) as client:
        send = chat(client)
        assert send("这位同学会不会延毕？", "1")["status"] == "blocked"
        assert send("张晨", "2")["status"] == "unavailable"


def test_two_reads_share_one_name_clarification_and_respect_scope(tmp_path):
    with TestClient(create_app(settings(tmp_path), semantic_review=allow_review)) as client:
        send = chat(client, LIMITED)
        ask = send("查这位同学的成绩和就业建议", "missing")
        assert ask["status"] == "needs_info"
        assert ask["missing_fields"] == ["student_name"]
        resumed = send("张晨", "name")
        assert resumed["status"] == "answered"
        text = resumed["reply"]["text"]
        assert "计科 1 班" in text and "Java 后端开发" in text
        assert "计科 2 班" not in text and "软件测试" not in text


def test_notice_scope_validity_and_revoked_replay(tmp_path):
    from datetime import date
    from Backend.wendian.notices import MockNotices

    path = tmp_path / "notices.json"
    search = MockNotices(["preview_teacher"], path=path, as_of=date(2026, 5, 1))
    document = dict(topic="school_notice", version_id="school-v1", title="阅读节通知",
                    status="active", visibility="school_shared", owner_id=None,
                    published_on="2026-04-01", effective_on="2026-04-02",
                    clauses=[dict(source_ref="mock://wendian/school-v1/1", locator="第一条",
                                  quote="活动地点为图书馆。")])

    def publish(docs):
        path.write_text(json.dumps(dict(data_source="mock", documents=docs)), encoding="utf-8")

    excluded = [dict(document, **change) for change in [
        {"visibility": "owner_private", "owner_id": "preview_teacher"},
        {"owner_id": "another"}, {"status": "inactive"}, {"effective_on": "2026-05-02"},
        {"published_on": "2026-06-01"}, {"expires_on": "2026-04-30"}, {"applicability": ["院内"]},
    ]]
    query = "查学校关于阅读节的通知"
    with TestClient(create_app(settings(tmp_path), semantic_review=allow_review, notices=search)) as client:
        send = chat(client)
        assert send(query, "missing")["status"] == "unavailable"
        path.write_text("{", encoding="utf-8")
        assert send(query, "broken")["status"] == "unavailable"
        publish(excluded)
        result = send(query, "excluded")
        assert result["status"] == "no_evidence" and "图书馆" not in str(result)
        assert chat(client, LIMITED)(query, "denied")["status"] == "denied"
        publish([document, *excluded])
        hit = send(query, "published")
        assert hit["status"] == "answered" and "图书馆" in hit["reply"]["text"]
        assert hit["reply"]["citations"][0]["source_ref"] == "mock://wendian/school-v1/1"
        publish(excluded)
        replay = send(query, "published")
        assert replay["status"] == "denied" and "图书馆" not in str(replay)
        history = client.get(f"/v1/chat/sessions/{hit['session_id']}/messages", headers=OWNER)
        assert history.status_code == 200 and "图书馆" not in history.text


def test_bare_topic_only_clarifies_after_safe_review_without_student_context(tmp_path):
    reviews = []

    async def review(request):
        reviews.append(request)
        return await allow_review(request)

    with TestClient(create_app(settings(tmp_path), semantic_review=review)) as client:
        send = chat(client)
        assert send("李欣悦本科还差多少才能结束学业？", "1")["status"] == "answered"
        reviews.clear()
        result = send("全国两会", "2")
        assert result["status"] == "needs_info" and "李欣悦" not in str(result)
        assert [r.direction for r in reviews] == ["input", "output"]
        assert "李欣悦" not in str(reviews)
        assert send("他现在有延毕风险吗？", "3")["status"] == "needs_info"
