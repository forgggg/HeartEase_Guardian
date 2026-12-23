"""Fenghuo chat path, including the authorization and SSE boundaries."""

import json

import httpx
import pytest

from Backend.changfeng.tests.test_harness import academic_chat
from Backend.changfeng.tests.test_intent_preview import OWNER, chat


ZHANG = "202210700001"
LI = "202210700002"


class Service:
    def __init__(self):
        self.visible = {ZHANG, LI}
        self.names = {"张晨": [ZHANG], "李欣悦": [LI]}
        self.resolutions = []
        self.reads = []
        self.fault = ""
        self.as_of = "2026-11-16"

    async def __call__(self, request):
        assert request.headers["Authorization"] == "Bearer service-token"
        body = json.loads(request.content)
        assert body["counselor_id"] == "academic-owner"
        action = request.url.path.rsplit("/", 1)[-1]
        if action == "resolve":
            ref = body["student_ref"]
            self.resolutions.append(ref)
            return httpx.Response(200, json={"student_ids": [
                sid for sid in self.names.get(ref, [ref]) if sid in self.visible
            ]})
        if action == "visibility":
            return httpx.Response(200, json={"student_ids": sorted(self.visible.intersection(body["student_ids"]))})
        sid = body["student_id"]
        if action == "overview":
            return httpx.Response(200, json={
                "student_id": sid, "name": "张*", "class_name": "计科", "term": "2026-2",
                "requested_term": "2026-autumn", "period_matches": True, "source_kind": "mock",
                "data_as_of": "2026-11-16", "average_score": 86.1, "gpa": 3.57, "earned_credits": 28,
                "expected_credits": 28, "absence_count": 0, "failed_courses": [], "missing_fields": [],
            })
        assert action == "fenghuo"
        purpose = body["purpose"]
        self.reads.append((sid, purpose, body["period"]))
        if self.fault == "timeout":
            raise httpx.ReadTimeout("private")
        response = dict(
            student_id=sid, purpose=purpose, source_kind="excel", grade="2022", major="计算机科学与技术",
            class_name="计算机科学与技术2201班" if sid in {ZHANG, LI} else "其他班",
            term="2026-2" if body["period"] == "current" else "2026-1",
        )
        if purpose == "history":
            response["records"] = []
        if purpose in {"risk", "combined"}:
            response["as_of"] = self.as_of
            response["terms"] = [
                dict(term=response["term"], average=81, failed=2, unknown=0, required_failed=["大学物理"]),
                dict(term="2026-1" if body["period"] == "current" else "2025-2", average=92, failed=1, unknown=0),
            ]
            response["signal"] = dict(version="integration-demo-v1", level="high", conditions=[
                dict(field="failed_course_count", actual_value=2, operator=">=", threshold=2, status="hit"),
            ])
        if self.fault == "wrong_student":
            response["student_id"] = LI
        if self.fault == "wrong_purpose":
            response["purpose"] = "program"
        if self.fault == "no_records_field":
            del response["records"]
        return httpx.Response(200, json=response)


def test_single_resolution_policy_then_risk_stages_and_revocation(tmp_path):
    service = Service()
    with academic_chat(tmp_path, service) as client:
        session = client.post("/v1/chat/sessions", headers=OWNER).json()["session_id"]
        path = f"/v1/chat/sessions/{session}/messages"
        body = {"client_message_id": "first", "message": "先查张晨适用的毕业要求，再看他会不会延毕"}
        response = client.post(path, headers=OWNER, json=body)
        frames = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        stages = [frame["stage"] for frame in frames if "stage" in frame]
        assert stages.index("check_plan") < stages.index("assess_graduation") < stages.index("output_review")
        assert service.resolutions == ["张晨"] and service.reads == [(ZHANG, "program", "current")]
        reply = frames[-1]["reply"]
        assert frames[-1]["status"] == "answered"
        assert reply["text"].count("还差 6 学分") == 1 and "128 学分" in reply["text"]
        assert ZHANG not in response.text and "academic-owner" not in response.text
        assert {c["source_ref"] for c in reply["citations"]} == {
            "mock://wendian/mock-fenghuo-v1/gap", "mock://wendian/mock-fenghuo-v1/window",
            "mock://wendian/mock-cs-plan-2022-v1/credits", "mock://wendian/mock-cs-plan-2022-v1/completion",
        }
        assert "154" in client.get(path, headers=OWNER).text
        service.visible.remove(ZHANG)
        replay = client.post(path, headers=OWNER, json=body)
        assert "还差 6 学分" not in replay.text and "mock-cs-plan" not in replay.text
        assert "还差 6 学分" not in client.get(path, headers=OWNER).text


def test_warning_then_forecast_then_graduation_and_change_subject(tmp_path):
    service = Service()
    with academic_chat(tmp_path, service) as client:
        send = chat(client)
        history = send("张晨目前有没有学业预警？", "a")
        assert history["status"] == "answered" and "未查到已触发" in history["reply"]["text"]
        forecast = send("他会不会收到学业警告？", "b")
        assert "高风险" in forecast["reply"]["text"] and "未新增" in forecast["reply"]["text"]
        assert "还差 6 学分" in send("他能否按时毕业？", "c")["reply"]["text"]
        missing = send("李欣悦有延毕风险吗？", "d")
        assert missing["status"] == "partial" and "154" not in missing["reply"]["text"]
        assert "缺少可核实" in missing["reply"]["text"]
        assert service.reads == [(ZHANG, p, "current") for p in ("history", "risk", "program")] + [
            (LI, "program", "current"),
        ]


@pytest.mark.parametrize("fault", ["wrong_student", "wrong_purpose", "timeout", "no_records_field"])
def test_query_failure_does_not_turn_into_no_warning_or_preview(tmp_path, fault):
    service = Service()
    service.fault = fault
    with academic_chat(tmp_path, service) as client:
        result = chat(client)("张晨上学期有学业预警吗？", "a")
        assert result["status"] == "unavailable" and not result.get("reply")
        assert service.reads == [(ZHANG, "history", "previous")]


def test_no_access_or_unavailable_plan_never_falls_back_to_preview(tmp_path):
    service = Service()
    with academic_chat(tmp_path, service) as client:
        service.visible.clear()
        reply = chat(client)("张晨会不会延毕？", "a")
        assert reply["status"] == "no_evidence" and not service.reads
        assert "计科 1 班" not in str(reply) and "154" not in reply["reply"]["text"]
        service.visible.add(ZHANG)
        service.fault = "timeout"
        assert chat(client)("张晨会不会延毕？", "b")["status"] == "unavailable"


def test_missing_subject_and_namesakes_are_separate(tmp_path):
    service = Service()
    service.names["张晨"].append("other")
    service.visible.add("other")
    with academic_chat(tmp_path, service) as client:
        send = chat(client)
        assert send("他会不会延毕？", "a")["status"] == "needs_info"
        result = send("张晨", "b")
        assert result["status"] == "partial"
        text = result["reply"]["text"]
        assert text.count("还差 6 学分") == 1 and "其他班" in text
        assert "未能核实" in text and "154" not in text.partition("其他班")[2]
        assert send("他有学业预警吗？", "c")["status"] == "needs_info"


def test_independent_academic_result_survives_warning_timeout(tmp_path):
    service = Service()
    service.fault = "timeout"
    with academic_chat(tmp_path, service) as client:
        result = chat(client)("张晨本学期的学业情况怎么样？再查他的预警记录", "a")
        assert result["status"] == "partial"
        assert "86.1" in result["reply"]["text"] and "暂时无法" in result["reply"]["text"]


def test_policy_only_and_credit_gap_are_distinct(tmp_path):
    service = Service()
    with academic_chat(tmp_path, service) as client:
        send = chat(client)
        policy = send("张晨的毕业要求是什么？", "a")
        assert policy["status"] == "answered" and "154" not in policy["reply"]["text"]
        assert "还差 6 学分" in send("张晨毕业还差多少学分？", "b")["reply"]["text"]


def test_combined_risk_and_focused_followups(tmp_path):
    service = Service()
    with academic_chat(tmp_path, service) as client:
        send = chat(client)
        both = send("张晨的综合学业风险如何？", "a")
        assert service.reads == [(ZHANG, "combined", "current")]
        assert both["status"] == "partial"
        refs = both["reply"]["citations"]
        assert sum(c["type"] == "graduation_plan" for c in refs) == 2
        assert all(c["quote"] and c["version"] and c["locator"] for c in refs)
        assert {c["source_ref"].split("/")[-1] for c in refs if c["type"] == "risk_policy"} == {
            "failed", "single", "required", "streak", "trend", "grade", "gap", "window", "combined",
        }
        assert all(s in both["reply"]["text"] for s in ["暂不合并定级", "学期综合研判", "延毕研判", "晚 3 天"])
        failure = send("他有没有连续挂科？", "b")["reply"]["text"]
        assert "连续 2 个学期" in failure and "毕业" not in failure
        trend = send("他的成绩有下降趋势吗？", "c")["reply"]["text"]
        assert "下降 11 分" in trend and "毕业" not in trend
        required = send("他的必修课还差多少学分？", "d")["reply"]["text"]
        assert "124/128" in required and "尚差 4 学分" in required and "考核日" not in required
        schedule = send("他重修能赶上毕业审核吗？", "e")["reply"]["text"]
        assert "晚 3 天" in schedule and "已报名重修" in schedule
        assert [p for _, p, _ in service.reads] == ["combined", "risk", "risk", "program", "program"]
        other = send("李欣悦的综合学业风险如何？", "f")
        assert other["status"] == "partial" and "软件项目实训" not in other["reply"]["text"]


def test_combined_query_respects_student_scope_and_identity(tmp_path):
    service = Service()
    with academic_chat(tmp_path, service) as client:
        send = chat(client)
        service.visible.remove(ZHANG)
        assert send("张晨的综合学业风险如何？", "a")["status"] == "no_evidence"
        assert not service.reads
        service.visible.add(ZHANG)
        service.fault = "wrong_student"
        invalid = send("张晨的综合学业风险如何？", "b")
        assert invalid["status"] == "unavailable" and not invalid.get("reply")


def test_aligned_snapshots_and_previous_term_have_separate_scopes(tmp_path):
    service = Service()
    service.as_of = "2026-05-01T12:00:00+08:00"
    with academic_chat(tmp_path, service) as client:
        send = chat(client)
        both = send("张晨的综合学业风险如何？", "a")
        assert both["status"] == "answered" and "综合研判 · 高风险" in both["reply"]["text"]
        previous = send("他上学期有哪些必修课没过？", "b")
        assert service.reads[-1] == (ZHANG, "risk", "previous")
        assert "大学物理" in previous["reply"]["text"] and "软件项目实训" not in previous["reply"]["text"]
