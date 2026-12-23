import json

from fastapi.testclient import TestClient

from Backend.changfeng.main import Settings, create_app
from Backend.intent.models import ModelResult
from Backend.moderation.review import SemanticResult

OWNER = {"Authorization": "Bearer preview-a"}
LIMITED = {"Authorization": "Bearer preview-b"}


def settings(tmp_path, **overrides):
    return Settings(
        _env_file=None, db_path=tmp_path / "chat.sqlite3", intent_preview=True,
        auth_mode="dev_token", dev_tokens={"preview_teacher": "preview-a", "preview_teacher_limited": "preview-b"},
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


def test_contact_notes_and_lookup_are_reviewed_before_intent(tmp_path):
    reviewed = []

    async def check(request):
        reviewed.append(request)
        assert "13800138000" not in str(request) and "test@example.com" not in str(request)
        return await allow_review(request)

    with TestClient(create_app(settings(tmp_path), semantic_review=check)) as client:
        send = chat(client)
        before = send("李欣悦本科还差多少才能结束学业？", "1")
        after = send("李欣悦本科还差多少才能结束学业？电话 13800138000，邮箱 test@example.com", "2")
        assert before["status"] == after["status"] == "answered"
        assert before["reply"]["text"] == after["reply"]["text"]
        for i, message in enumerate(("用 13800138000 查学生信息", "test@example.com"), 3):
            result = send(message, str(i))
            assert result["status"] == "needs_info" and "姓名" in result["reply"]["text"]
            assert "李欣悦" not in str(result)
            assert "message_code" not in result
            assert {step["step"]: step["state"] for step in result["processing_steps"]}["input_semantic"] == "allowed"
        assert [request.direction for request in reviewed] == ["input", "output"] * 4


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
        result = send("张晨", "2")
        assert result["status"] == "needs_info" and result["missing_fields"] == ["intent"]
        assert "延毕" not in result["reply"]["text"]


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


def test_greetings_are_reviewed_and_do_not_swallow_tasks(tmp_path):
    reviews = []

    async def review(req):
        reviews.append(req.direction)
        return await allow_review(req)

    unknown = []

    async def classify(text, context):
        unknown.append(text)
        return ModelResult(status="out_of_scope")

    with TestClient(create_app(settings(tmp_path), semantic_review=review, intent_model=classify)) as client:
        send = chat(client)
        for key, text in enumerate(("你好", "您好！", "长风，下午好。", "你好，长风", "Hello!")):
            result = send(text, str(key))
            assert result["status"] == "answered"
            assert "您好，我是长风" in result["reply"]["text"]
            assert "联调" not in result["reply"]["text"]
        assert reviews == ["input", "output"] * 5
        mixed = send("你好，帮我查张晨的基本信息", "lookup")
        assert "计算机科学与技术" in mixed["reply"]["text"]
        assert "我是长风" not in mixed["reply"]["text"]
        assert send("您好！帮我写一篇影评", "other")["status"] == "out_of_scope"
        assert len(unknown) == 1 and "帮我写一篇影评" in unknown[0]


def test_conversation_is_reviewed_replayed_and_isolated_from_student_history(tmp_path):
    from unittest.mock import AsyncMock

    reviewed = []

    async def review(req):
        reviewed.append(req.direction)
        return await allow_review(req)

    generate = AsyncMock(return_value="人工智能是让计算机具备学习和推断等能力的技术。")
    with TestClient(create_app(settings(tmp_path), semantic_review=review, conversation_model=generate)) as client:
        send = chat(client)
        assert "计算机科学与技术" in send("nihao，帮我查张晨的基本信息", "1")["reply"]["text"]
        for i, (question, expected) in enumerate([
            ("nihao1", "您好，我是长风"), ("谢谢", "不客气"), ("你能做什么", "辅导员工作台"),
        ]):
            result = send(question, f"chat{i}")
            assert expected in result["reply"]["text"]
        generate.assert_not_called()
        assert send("查张晨的成绩", "2")["status"] == "answered"
        reviewed.clear()
        question = "什么是人工智能？"
        result = send(question, "3")
        assert result["status"] == "answered" and result["reply"]["text"] == generate.return_value
        assert not result["reply"]["citations"] and "张晨" not in str(result)
        assert send(question, "3") == result
        generate.assert_awaited_once_with("general_qa", question)
        assert reviewed == ["input", "output"]
        assert send("他会延毕吗？", "4")["status"] == "needs_info"


def test_non_business_request_never_sends_or_books_and_can_clarify_then_read(tmp_path):
    from unittest.mock import AsyncMock

    generate = AsyncMock(return_value="【班会通知】时间[待填]，地点[待填]。")
    with TestClient(create_app(settings(tmp_path), semantic_review=allow_review, conversation_model=generate)) as client:
        send = chat(client)
        for i, (q, expected) in enumerate([
            ("帮我订张机票", "不能直接下单"),
            ("帮我把通知发给全班", "尚未发出"),
            ("帮我给全班发个通知", "尚未发出"),
            ("帮我安排一个会议", "没有做任何更改"),
            ("帮我预约明天下午三点的会议室", "不能预约"),
            ("帮我新建一项待办", "没有做任何更改"),
            ("今天西安天气怎么样？", "实时"),
        ]):
            result = send(q, f"action{i}")
            assert result["status"] == "out_of_scope" and expected in result["notice"]
            assert "超出" not in result["notice"]
        vague = send("张晨最近怎么样？", "1")
        assert vague["status"] == "needs_info" and "学业" in vague["reply"]["text"]
        assert "计算机科学与技术" in send("基本信息", "2")["reply"]["text"]
        generate.assert_not_called()
        draft = "帮我写一份防诈班会通知"
        assert "待填" in send(draft, "3")["reply"]["text"]
        generate.assert_awaited_once_with("writing_assist", draft)


def test_generated_response_blocked_before_stream_history_and_replay(tmp_path):
    from unittest.mock import AsyncMock

    async def review(req):
        if req.direction == "output":
            return SemanticResult(verdict="risk", reviewed_fields=req.content.keys(), risk_labels={"policy_violation"})
        return await allow_review(req)

    generate = AsyncMock(return_value="不可交付的候选正文")
    with TestClient(create_app(settings(tmp_path), semantic_review=review, conversation_model=generate)) as client:
        session = client.post("/v1/chat/sessions", headers=OWNER).json()["session_id"]
        path = f"/v1/chat/sessions/{session}/messages"
        for _ in range(2):
            response = client.post(path, json={"client_message_id": "1", "message": "什么是计算机？"}, headers=OWNER)
            assert response.status_code == 200
            assert json.loads(response.text.rsplit("data: ", 1)[-1])["status"] == "blocked"
            assert "候选正文" not in response.text
        assert "候选正文" not in client.get(path, headers=OWNER).text
        generate.assert_awaited_once()


def test_generation_failure_and_business_failure_never_swap_paths(tmp_path):
    from unittest.mock import AsyncMock

    generate = AsyncMock(side_effect=TimeoutError)
    with TestClient(create_app(settings(tmp_path), semantic_review=allow_review, conversation_model=generate)) as client:
        send = chat(client)
        no_match = send("查询王浩龙的基本信息", "1")
        assert no_match["status"] == "partial" and "未找到匹配学生" in no_match["reply"]["text"]
        generate.assert_not_called()
        failed = send("介绍一下机器学习", "2")
        assert failed["status"] == "unavailable" and "生成" in failed["notice"]
        assert "reply" not in failed
        generate.assert_awaited_once()


def test_blocked_input_does_not_reach_either_language_model(tmp_path):
    from unittest.mock import AsyncMock

    async def block(req):
        return SemanticResult(verdict="risk", reviewed_fields=req.content.keys(), risk_labels={"policy_violation"})

    classify, generate = AsyncMock(), AsyncMock()
    with TestClient(create_app(settings(tmp_path), semantic_review=block, intent_model=classify,
                               conversation_model=generate)) as client:
        send = chat(client)
        assert send("什么是计算机", "1")["status"] == "blocked"
        assert send("讲讲计算机的发展历程", "2")["status"] == "blocked"
        classify.assert_not_called()
        generate.assert_not_called()


def test_respectful_model_reply_leaves_the_user_message_unchanged(tmp_path):
    from unittest.mock import AsyncMock

    review_inputs = []

    async def review(req):
        review_inputs.append(req.content)
        return await allow_review(req)

    generate = AsyncMock(return_value="你好，你可以先了解基础概念。")
    with TestClient(create_app(settings(tmp_path), semantic_review=review, conversation_model=generate)) as client:
        session = client.post("/v1/chat/sessions", headers=OWNER).json()["session_id"]
        path = f"/v1/chat/sessions/{session}/messages"
        question = "你好，什么是人工智能？"
        response = client.post(path, headers=OWNER, json={"client_message_id": "one", "message": question})
        result = json.loads(response.text.rsplit("data: ", 1)[-1])
        assert result["reply"]["text"] == "您好，您可以先了解基础概念。"
        assert review_inputs[-1]["text"] == result["reply"]["text"]
        item = client.get(path, headers=OWNER).json()["items"][0]
        assert item["message"] == question and item["reply"] == result["reply"]


def test_name_and_task_can_be_supplied_in_either_order(tmp_path):
    with TestClient(create_app(settings(tmp_path), semantic_review=allow_review)) as client:
        for first, missing, second in [
            ("李欣悦", "intent", "学业情况"), ("查询成绩", "student_name", "李欣悦"),
        ]:
            send = chat(client)
            prompt = send(first, "1")
            assert prompt["status"] == "needs_info" and prompt["missing_fields"] == [missing]
            assert "157 学分" not in prompt["reply"]["text"]
            answer = send(second, "2")
            assert answer["status"] == "answered" and "157 学分" in answer["reply"]["text"]
