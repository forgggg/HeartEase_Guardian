"""Check minimal disclosure through the actual chat path, including replay."""
import pytest
from Backend.changfeng.tests.test_harness import AcademicService, academic_chat, chat


@pytest.mark.parametrize("count", [1, 2])
def test_namesake_average_and_revocation(tmp_path, count):
    source = AcademicService()
    source.visible = {"S001", "S002"} if count == 2 else {"S001"}
    question = "请按班级列出同名学生张晨的本学期平均分。"
    with academic_chat(tmp_path, source) as client:
        send = chat(client)
        first = send(question, "same")
        assert first["status"] == "answered"
        body = first["reply"]["text"]
        assert "班级1" in body and ("班级2" in body) == (count == 2)
        assert "张*" not in body and "张晨" not in body
        assert body.count("86.25") == count and "计算机网络" not in body and "学分" not in body
        assert sorted(source.overview_calls) == sorted(source.visible)
        source.visible.remove("S001")
        replay = send(question, "same")
        assert replay["status"] == "denied" and "86.25" not in str(replay)
        assert len(source.overview_calls) == count
