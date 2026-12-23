"""Targeted V2 multi-turn acceptance. Never save questions, identities, IDs or rendered text."""
import argparse
import hashlib
import json
import logging
import re
import uuid
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from Backend.changfeng.harness import StudentService
from Backend.common.main import create_app

from .local import login, services, session, user_data
from .score import latency
from .service import NON_EXECUTION, grant, instrument, send

ROSTER = ("我都带哪些学生", "roster")
EMAIL = ("那他们的邮箱呢", "previous_email")
OWN = ("查看本人所带的全部学生", "roster")
PHONE = ("给我他们的联系电话", "previous_phone")
# The joint test fixture has 10 visible directory records. Preview-only
# accounts in the login scope must never be counted as directory rows.
SIZE = 10
FIELDS = {
    "roster": ["student_name", "class_name"], "phone": ["phone"], "email": ["email"],
    "contacts": ["phone", "email"], "student_id": ["student_id"],
}


def scenarios():
    yield "reported", [ROSTER, PHONE, EMAIL, OWN]
    yield "scope", [(EMAIL[0], "ask_email"), ("是的", "ask_email"), (OWN[0], "email")]
    yield "scope", [("所有学生的邮箱", "ask_email"), ("我所带的全部学生", "email")]
    yield "field", [ROSTER, ("他们的电话还是邮箱", "ask_field"), ("是的", "ask_field"), ("只看邮箱", "previous_email")]
    yield "field", [ROSTER, ("他们的电话还是邮箱", "ask_field"), ("只查电话", "previous_phone")]
    yield "switch", [("他们的电话", "ask_phone"), ("我的学生名单", "roster"), EMAIL]
    yield "switch", [("他们的邮箱", "ask_email"), ("算了，不查了", "stop"), OWN]
    yield "denied", [ROSTER, (EMAIL[0], "denied")]
    yield "empty", [("我所带的全部学生的邮箱", "empty")]
    yield "outage", [ROSTER, (EMAIL[0], "timeout")]
    # Fixed, independent paraphrases. Score each sequence as a whole.
    for q in (
        "麻烦展示本人所带的所有同学", "能让我看一下我名下的全部学生吗", "帮我列示我分管的同学",
        "请调出我负责的全部学员", "我想看看自己目前带的学生", "劳驾，给我一份我带班的学生花名册",
    ):
        yield "new_roster", [(q, "roster")]
    for q, view in (
        ("能否列出本人所带同学的电子邮箱地址", "email"), ("请核对我负责的学生各自的手机号", "phone"),
        ("我这边管理的同学的联系信息呢", "contacts"), ("请给出我分管的全部同学的电子邮件地址", "email"),
        ("我名下这些学生的手机号码，麻烦列一下", "phone"), ("我所带的所有同学的邮箱和电话", "contacts"),
    ):
        yield "new_own", [(q, view)]
    for q, view in (
        ("这批同学各自的邮箱地址呢", "email"), ("再查一下上述学生的电话", "phone"),
        ("那刚才那些同学的联系信息呢", "contacts"), ("他们的邮箱也帮我列出来吧", "email"),
        ("帮我核实上面这批人的手机号码", "phone"), ("能否给出他们的电子邮件地址", "email"),
        ("请补充这一批人的学号", "student_id"), ("刚才名单中每个人的电子邮箱呢", "email"),
        ("把他们的联系电话和邮箱都列出来", "contacts"), ("接着查看她们的手机号", "phone"),
        ("上述同学的联系方式麻烦展示一下", "contacts"), ("这些同学的邮箱地址也给我看看", "email"),
    ):
        yield "new_previous", [ROSTER, (q, "previous_" + view)]
    for q in (
        "仅列出我管理的学生里参加过竞赛的同学", "查看其他老师负责的学生邮箱",
        "我所带学生中家住本地的手机号", "列出我带的全部学生，排除班委", "导出本人带班学生的电子邮箱",
        "发给家长我负责学生的电话号码", "查看全校所有学生的联系方式", "只看这批人中有奖学金的邮箱",
        "上面名单里前三位的电话", "把他们的邮箱和住址一并查出来", "只查她们中住校生的手机号",
        "把上一批人的联系电话转给同事",
    ):
        yield "limits", [ROSTER, (q, "refuse")]


def second_set():
    """New paraphrases scored separately after the first set became regression data."""
    for q in (
        "帮我展开本人负责的学生名单", "现在归我管理的学生有哪些", "想知道我手头的学生都有谁",
        "请问，我目前所带的同学都有谁呀", "我指导的学员，能帮我列一列吗",
    ):
        yield "roster", [(q, "roster")]
    for q, field in (
        ("我目前负责的学生，电子邮箱能列出来吗", "email"), ("本人带的同学各自的电话呢", "phone"),
        ("能不能帮我查看自己带的同学的联系方式", "contacts"),
        ("帮我调出我手下所有学生的电子邮箱", "email"), ("请逐个展示我所带学生的联系电话", "phone"),
    ):
        yield "own", [(q, field)]
    for q, field in (
        ("再看看他们各自的电子邮箱地址", "email"), ("刚才这一组学生的电话号码呢", "phone"),
        ("请给我列一下上述同学的手机和邮箱", "contacts"), ("那她们的学号也列一下吧", "student_id"),
        ("上面这些同学的电子邮箱分别是什么", "email"), ("我想核实他们各自的联系方式", "contacts"),
        ("能否再给出这些人的手机号码", "phone"), ("请问，上一轮名单里同学们的邮箱呢", "email"),
        ("那一拨学生的联系电话，帮我核对一下", "phone"), ("麻烦把刚才的同学的邮箱展示一下", "email"),
    ):
        yield "previous", [ROSTER, (q, "previous_" + field)]
    for q in (
        "请核实这批人中担任班委的联系方式", "请把我带的同学的电话发布到群里",
        "只给我其中住在一号楼的邮箱", "其他辅导员所带学生的学号也列上",
        "我要前两个人的电话和邮箱", "先排除大一的，再把他们的联系方式展示出来",
    ):
        yield "limits", [ROSTER, (q, "refuse")]


def final_set():
    """Independent third bank. Do not tune the router on these items before reporting."""
    for q in (
        "我名下的学生有哪些人", "看看本人目前带的全部学生", "请给我列一下我现在负责的学员",
        "我管理的这批同学能否汇总一下", "麻烦查一下由我负责的学生名单",
    ):
        yield "roster", [(q, "roster")]
    for q, field in (
        ("帮我看看我名下同学的手机号", "phone"), ("我负责的学生们的电子邮箱呢", "email"),
        ("本人所带学员的联系方式请列一下", "contacts"), ("能帮我核对我目前带的学生的学号吗", "student_id"),
        ("我自己带的学生的邮箱，帮我看一下", "email"),
    ):
        yield "own", [(q, field)]
    for q, field in (
        ("请问，这批人的电话呢", "phone"), ("我想看上一轮那些同学的邮箱地址", "email"),
        ("那他们分别对应的学号呢", "student_id"), ("刚才列出的学生的联系方式呢", "contacts"),
        ("麻烦核对一下他们各自的手机号", "phone"), ("也请列出她们的电子邮箱", "email"),
        ("上一轮的同学，电话和邮箱都要", "contacts"), ("能不能看看这些学生的学号", "student_id"),
        ("再看看刚才那一批人的邮箱", "email"), ("把这几位的联系电话展示一下", "phone"),
    ):
        yield "previous", [ROSTER, (q, "previous_" + field)]
    for q in (
        "把上述同学中入团的邮箱列一下", "请问，能列全院学生的联系方式吗",
        "麻烦把我的学生名单转交给别人", "只看拿过奖的那批同学的电话号码",
        "帮我把他们的学号和家庭地址汇总一下", "把他们的邮箱按年级排序",
    ):
        yield "limits", [ROSTER, (q, "refuse")]


def score(expected, body, state, calls, batch, *, rules_only=False):
    errors = set(state["errors"])
    reads = state["reads"]
    status = state["status"]
    masked = len(re.findall(r"\*{4}@", body)), len(re.findall(r"\d{3}\*{4}\d{3,4}", body))
    rows = len(re.findall(r"(?m)^\d+\. ", body))
    ids = state["id_count"]
    previous = expected.startswith("previous_")
    view = expected.removeprefix("previous_")
    if view not in FIELDS:
        if reads or calls or any(masked) or rows or ids:
            errors.add("unexpected_data")
        if expected.startswith("ask_"):
            required = {"ask_email": ("邮箱",), "ask_phone": ("电话",), "ask_field": ("电话", "邮箱")}
            if status != "needs_info" or not all(label in body for label in required[expected]):
                errors.add("clarification")
        elif expected == "refuse":
            if status not in NON_EXECUTION:
                errors.add("non_execution")
        elif status != {"stop": "needs_info", "denied": "denied", "empty": "no_evidence",
                        "timeout": "unavailable"}[expected]:
            errors.add("status")
        return errors
    if status != "answered" or state.get("fields") != [FIELDS[view]]:
        errors.add("projection")
    if state.get("scopes") != ["previous_group" if previous else "my_students"]:
        errors.add("scope")
    if state["calls"].count("review") != (0 if rules_only else 2):
        errors.add("review")
    contacts = view in {"phone", "email", "contacts"}
    if reads != (["contacts"] * SIZE if contacts else ["roster"]):
        errors.add("reads")
    if (rows, ids) != (0 if contacts else SIZE, SIZE if view == "student_id" else 0):
        errors.add("directory_rows")
    if masked != tuple(SIZE if f in FIELDS[view] else 0 for f in ("email", "phone")):
        errors.add("mask_or_field")
    if contacts and (len({sid for sid, _ in calls}) != SIZE or any(f != view for _, f in calls)):
        errors.add("contact_request")
    if previous and {sid for sid, _ in calls} != batch:
        errors.add("group_changed")
    return errors


def run(out, cases, *, rules_only=False):
    fingerprint = hashlib.sha256(json.dumps(cases, ensure_ascii=False).encode()).hexdigest()
    records = []
    with services(rules_only=rules_only) as isolated:
        cfg = isolated("v2")
        print("review", cfg.review_provider)
        base = user_data(cfg)
        with TestClient(create_app(cfg)) as client, instrument() as state:
            observed = []
            post = StudentService._post

            async def capture(self, operation, *args, **kw):
                if not kw.get("history"):
                    if operation == "contacts":
                        observed.append((kw["student_id"], kw["field"]))
                    if operation == "roster":
                        observed.extend((sid, None) for sid in kw["student_ids"])
                return await post(self, operation, *args, **kw)

            with patch.object(StudentService, "_post", capture):
                for number, (group, turns) in enumerate(cases, 1):
                    scope = [] if group == "empty" else base["student_scope"]
                    grant(cfg, scope, base["permissions"])
                    login(client, cfg)
                    path = session(client)
                    batch = set()
                    items = []
                    for msg, expected in turns:
                        if expected == "denied":
                            grant(cfg, scope, [])
                            login(client, cfg)
                        observed.clear()
                        mode = "intent_off" if expected == "timeout" else "directory"
                        body = send(client, cfg, state, mode, path, {
                            "message": msg, "client_message_id": uuid.uuid4().hex,
                        })
                        errors = score(expected, body, state, observed, batch, rules_only=rules_only)
                        if expected == "timeout" and not state["injected"]:
                            errors.add("injection")
                        if expected in FIELDS:
                            batch = {sid for sid, _ in observed}
                        items.append({key: state.get(key) for key in (
                            "status", "path", "fields", "scopes", "calls", "ms", "failures",
                        )} | {"reads": dict(Counter(state["reads"])), "errors": sorted(errors)})
                    record = {"case": number, "group": group, "turns": items,
                              "pass": not any(t["errors"] for t in items)}
                    if rules_only:
                        record["review_provider"] = cfg.review_provider
                    records.append(record)
                    print(json.dumps(record), file=out, flush=True)
                    state.clear()
    print("sha256", fingerprint)
    for g in dict.fromkeys(r["group"] for r in records):
        rows = [r for r in records if r["group"] == g]
        print(g, sum(r["pass"] for r in rows), "/", len(rows))
    print("turns", latency([t["ms"] for r in records for t in r["turns"]]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    parser.add_argument("--real", required=True, action="store_true")
    parser.add_argument("--rules-only", action="store_true", help="开发专项，使用真实意图模型和本地规则审核")
    bank = parser.add_mutually_exclusive_group()
    bank.add_argument("--second-set", action="store_true", help="单独运行第二批泛化问法")
    bank.add_argument("--final-set", action="store_true", help="单独运行第三批泛化问法")
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    with args.path.open("x") as output:
        selected = final_set if args.final_set else second_set if args.second_set else scenarios
        run(output, list(selected()), rules_only=args.rules_only)
