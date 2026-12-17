"""Run the fixed complex-intent cohort against the configured campus Ollama, without chat or student lookups."""
import argparse
import asyncio
import csv
from pathlib import Path
from time import monotonic

from Backend.changfeng.main import Settings
from Backend.intent.llm import TextModelRecognizer
from Backend.intent.models import IntentRequest
from Backend.intent.service import plan_parts, recognize_intent
from Backend.performance import measure_turn
from Backend.text_model import TextModelClient, TextModelSettings

# Expected tasks are ordered. A = academic, C = career, W = recorded warning, R = risk.
CASES = [
    ("罗景行有哪些岗位可选？如果没有匹配岗位，给他一些求职建议。", "C罗景行"),
    ("张晨现在这种情况，以后找工作会不会比较困难？", "C张晨"),
    ("李欣悦以后适合往哪个行业发展？", "C李欣悦"),
    ("王宇航的就业方向该怎么选，做开发合不合适？", "C王宇航"),
    ("刘思琪找工作难不难？", "C刘思琪"),
    ("陈浩然适不适合投递运维岗位？", "C陈浩然"),
    ("杨雨桐想做后端开发，求职该怎么准备？", "C杨雨桐"),
    ("赵子轩要去企业实习，简历应该突出什么？", "C赵子轩"),
    ("请评价一下黄佳怡上学期的成绩。", "A黄佳怡上学期"),
    ("我想了解周明远在校期间的学习表现。", "A周明远在校期间"),
    ("吴梦瑶这学期各门课考得如何？", "A吴梦瑶本学期"),
    ("徐嘉诚修的课有没有没过的？", "A徐嘉诚"),
    ("孙雅楠大学期间各科的平均分能查一下吗？", "A孙雅楠大学期间"),
    ("胡睿哲是否有不能如期毕业的可能性？", "R胡睿哲"),
    ("朱婉清收到过学校的学业告警吗？", "W朱婉清"),
    ("张晨的成绩怎么样，顺便帮他看看将来更适合去哪个行业？", "A张晨 C张晨"),
    ("李欣悦的学业和就业建议", "A李欣悦 C李欣悦"),
    ("王宇航最近适合往哪个行业发展？查张晨的成绩；李欣悦本科进度走到哪一步了？", "C王宇航 A张晨 A李欣悦"),
    ("先看看高梓涵的就业方向，再看看她修的课通过了没有。", "C高梓涵 A高梓涵"),
    ("马诗涵将来往哪种职业发展更好？郭文博各科考得如何？", "C马诗涵 A郭文博"),
]
CODES = {"academic_review": "A", "career_advice": "C", "warning_lookup": "W", "academic_risk": "R"}


def requests(*, include_rules: bool = False):
    for i, (message, expected) in enumerate(CASES, 1):
        req = IntentRequest(request_id=f"I{i:02d}", approved_message=message)
        if not include_rules and not any(p.reason for p in plan_parts(req)):
            raise ValueError(f"{req.request_id} 已转入规则路径，可指定 --include-rules 分开统计")
        yield req, expected


async def run(path: Path, *, include_rules: bool = False):
    config = Settings()
    if not config.ollama_text_num_ctx or config.env != "dev":
        raise ValueError("需要本地联调模式和原生 Ollama 配置")
    settings = TextModelSettings()
    settings.model = config.text_model or settings.model
    settings.reasoning_effort = config.text_model_reasoning_effort or settings.reasoning_effort
    client = TextModelClient(settings, config.intent_model_timeout_seconds, stage="intent",
                             ollama_num_ctx=config.ollama_text_num_ctx,
                             ollama_keep_alive=config.ollama_keep_alive_seconds)
    try:
        inputs = list(requests(include_rules=include_rules))
        await client.warmup()
        with path.open("x", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(["题号", "模拟问句", "期望任务", "实测任务", "核验", "意图毫秒", "模型毫秒", "输入Token", "输出Token", "请求状态"])
            for req, expected in inputs:
                with measure_turn(req.request_id) as metrics:
                    start = monotonic()
                    result = await recognize_intent(req, model=TextModelRecognizer(client))
                    elapsed = (monotonic() - start) * 1000
                actual = " ".join(CODES.get(t.intent, t.intent) + t.known_fields.get("student_name", "")
                                  + t.known_fields.get("time_range", "") for t in result.tasks)
                if include_rules and not metrics.calls and metrics.intent.get("rule_direct"):
                    call = {"outcome": "rules", "wall_ms": ""}
                    valid = True
                else:
                    call, = metrics.calls
                    valid = call["outcome"] == "ok" and metrics.intent.get("resolved_gaps") == metrics.intent["gaps"]
                passed = actual == expected and not result.clarification and not result.unrecognized_parts and valid
                writer.writerow([req.request_id, req.approved_message, expected, actual, "通过" if passed else "未通过",
                                 round(elapsed, 3), call["wall_ms"], call.get("input_tokens", ""),
                                 call.get("output_tokens", ""), call["outcome"]])
                handle.flush()
                print(req.request_id, round(elapsed), passed, flush=True)
    finally:
        await client.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--include-rules", action="store_true", help="保留已转入规则的题，单独标记并留空模型耗时")
    args = parser.parse_args()
    asyncio.run(run(args.output, include_rules=args.include_rules))
