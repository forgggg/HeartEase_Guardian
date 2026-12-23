"""Fixed samples for local chat and moderation testing."""

from ..intent.conversation import TOPIC_QUESTION
from ..moderation.redaction import question_content
from ..moderation.review import SemanticRequest, SemanticResult
from ..common.models import ApprovedReply, PublishedTurn, SendMessage

DEMO_REPLIES = {
    "你好，长风": "您好，我是长风。这是一条固定的开发联调回复，可用于检查流式展示、消息重试和会话恢复。",
    "查学校关于全国两会学习的通知": "这是联调样例。提问已通过审核，正式通知需在问典接入后查询。",
}


def demo_result(message: SendMessage, request_id: str) -> PublishedTurn:
    text = DEMO_REPLIES.get(question_content(message.message))
    if text is None:
        return PublishedTurn(status="unavailable")
    return PublishedTurn(
        status="answered", approved_message=message.message,
        reply=ApprovedReply(message_id=request_id, text=text),
    )


async def demo_semantic_review(request: SemanticRequest) -> SemanticResult:
    if request.direction == "input" and request.content.keys() == {"message"}:
        text = request.content["message"]
        if text in DEMO_REPLIES or text == "全国两会":
            return SemanticResult(verdict="allow", reviewed_fields={"message"}, risk_labels=set())
    if request.direction == "output":
        if (request.content.keys() == {"text"} and request.content["text"] in DEMO_REPLIES.values()
                or request.content == {"text": TOPIC_QUESTION, "missing_fields.0": "intent"}):
            return SemanticResult(verdict="allow", reviewed_fields=request.content.keys(), risk_labels=set())
    raise ValueError("该文本不在本地审核联调样例中")
