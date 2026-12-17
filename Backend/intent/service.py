import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import monotonic

from pydantic import ValidationError

from ..campus_queries import named_read, notice_topic
from ..performance import record_intent
from ..progress import StepReporter, StepState
from .diagnostics import Failure, Rejected, classify, record_failure
from .models import (
    Candidate, Clarification, Intent, IntentChoice, IntentRequest, IntentResult,
    IntentSnapshot, IntentTask, KnownField, ModelResult, RequiredInput,
)
from .registry import REGISTRY
from .scoped_reads import active_plan_set, scoped_reads
from .rules import (
    GRADUATION_AMBIGUITY, MEETING_TOPICS, NEGATED_TASK, NOT_A_NAME, OUT_OF_SCOPE, POLICY_RISK_SEQUENCE,
    NEW_SUBJECT, PATTERNS, QUESTIONS, TIME, competing_subject, conditional_choice, continues_student, name_reply, refers_to_student,
    rule_candidate, split_parts, stated_name, stated_scope, strip_prefix, student_reference,
)

ModelRecognizer = Callable[[str, dict[str, bool]], Awaitable[ModelResult]]
logger = logging.getLogger(__name__)
NAME_VALUE = re.compile(r"[\u4e00-\u9fff·]{2,12}")
CORRECTION = re.compile(r"^(?:刚才.{0,8}说错了|说错了|更正(?:一下)?|改(?:成|为|查)|我是问)[，,：:\s]*")
LATEST_REPLY = re.compile(r"上条|上一条|刚才|上面(?:这条|的)|这条|之前那条")
GRADUATION_REFERENCE = re.compile(r"延毕|延迟毕业|按时毕业")
GRADUATION_TOPIC = re.compile(r"毕业要求|毕业条件|培养方案|学位授予")
AMBIGUOUS_GRADUATION = re.compile(r"毕业(?:这个|这件|这)?(?:事|问题)")


def build_task(
    candidate: Candidate,
    task_id: str,
    snapshot: IntentSnapshot,
    *,
    depends_on: list[str] | None = None,
    subject_ref: str | None = None,
) -> IntentTask:
    intent = candidate.intent
    spec = REGISTRY[intent]
    fields = dict(candidate.fields)
    ref = subject_ref or (snapshot.subject_ref if candidate.use_subject else None)
    has_student = bool(fields.get("student_name") or ref)
    data = list(spec.data)
    missing: list[RequiredInput] = []

    if intent == "policy_lookup":
        topic = fields.get("policy_topic", "")
        if not topic:
            missing.append("policy_topic")
        if has_student:
            data[:0] = ["student_identity", "student_profile"]
        elif GRADUATION_TOPIC.search(topic) and not (
            fields.get("major") and (fields.get("enroll_year") or active_plan_set(topic))
        ):
            missing.append("policy_scope")
    if spec.individual and not has_student:
        missing.append("student_name")
    if intent == "rewrite_reply":
        if snapshot.reply_message_id:
            fields["reply_message_id"] = snapshot.reply_message_id
        else:
            missing.append("reply_reference")
    if intent == "academic_risk" and depends_on:
        data.remove("applicable_policy")
    return IntentTask(
        id=task_id, intent=intent, target=spec.target, known_fields=fields,
        data_requirements=data, missing_fields=missing, depends_on=depends_on or [],
        subject_ref=None if "student_name" in fields else ref,
    )


def clarification_for(tasks: list[IntentTask]) -> Clarification | None:
    pending = [task for task in tasks if task.missing_fields]
    if not pending:
        return None
    fields = list(dict.fromkeys(field for task in pending for field in task.missing_fields))
    return Clarification(
        question="\n".join(QUESTIONS[field] for field in fields),
        task_ids=[task.id for task in pending], missing_fields=fields,
    )


def clarify_choice(choice: IntentChoice) -> Clarification:
    choices = "，还是".join(REGISTRY[intent].label for intent in choice.options)
    return Clarification(question=f"您是想{choices}？", missing_fields=["intent"], choice=choice)


def resume(request: IntentRequest) -> list[IntentTask]:
    snapshot = request.session_snapshot
    text = request.approved_message
    correction = CORRECTION.match(text)
    name = name_reply(text[correction.end():] if correction else text)
    scope = stated_scope(text) if re.search(r"20\d{2}\s*级", text) else {}
    if not (name or scope):
        return []
    # An explicit business action starts a new task, except a correction to the previous group scope.
    direct = rule_candidate(text, in_sequence=False)
    if direct and not (correction and direct.intent == "policy_lookup"):
        return []
    roots = [
        task for task in snapshot.pending_tasks
        if (name and {"student_name", "policy_scope"}.intersection(task.missing_fields))
        or (scope and "policy_scope" in task.missing_fields)
    ]
    if len(roots) > 1:
        # One answer may fill several reads only if the server linked them to the same missing name.
        if not name or any(t.pending_subject_from != roots[0].id for t in roots[1:]):
            return []
    if not roots:
        if not correction:
            return []
        previous = snapshot.last_student_task if name else snapshot.last_policy
        if not previous or (scope and (previous.subject_ref or "student_name" in previous.known_fields)):
            return []
        roots = [previous]

    original = roots[0]
    resumed = {}
    for task in [original, *(t for t in snapshot.pending_tasks if t.id != original.id)]:
        if task not in roots and not any(dep in resumed for dep in task.depends_on):
            continue
        fields = dict(task.known_fields)
        if name:
            fields["student_name"] = name
        if scope and task.intent == "policy_lookup":
            fields.update(scope)
        dependencies = [dep for dep in task.depends_on if dep in resumed]
        updated = build_task(
            Candidate(intent=task.intent, fields=fields), task.id, snapshot,
            depends_on=dependencies,
        )
        resumed[task.id] = updated.model_copy(update={
            "resume_task_id": task.id,
            "changed_fields": [field for field, value in fields.items() if task.known_fields.get(field) != value],
        })
    return list(resumed.values())


def validate_model_fields(candidate: Candidate, text: str) -> None:
    spec = REGISTRY[candidate.intent]
    for field, value in candidate.fields.items():
        # Model may return the canonical value instead of the spoken equivalent.
        # Do not infer a semester from a different clause or a different period.
        if (field == "time_range" and field in spec.fields and value == "本学期"
                and re.search("这(?:个|一)?学期", text)):
            continue
        if field not in spec.fields or not value or len(value) > 80 or value not in text:
            raise Rejected(Failure.FIELD, "模型字段不属于该意图或无法回溯到提问")
        if field == "student_name" and (not NAME_VALUE.fullmatch(value) or value in NOT_A_NAME):
            raise Rejected(Failure.SUBJECT, "姓名格式无效")
        if field == "enroll_year" and not re.fullmatch(r"20\d{2}", value):
            raise Rejected(Failure.FIELD, "年级格式无效")
    if candidate.use_subject and "student_name" in candidate.fields:
        raise Rejected(Failure.SUBJECT, "候选指定了两个学生对象")
    if candidate.use_subject and "student_name" not in spec.fields:
        raise Rejected(Failure.SUBJECT, "无效的学生指代")


def to_tasks(
    candidates: list[Candidate],
    snapshot: IntentSnapshot,
    earlier: list[IntentTask],
    *,
    link_policy_risk: bool = False,
    ambiguous_subject: bool = False,
) -> list[IntentTask]:
    tasks: list[IntentTask] = []
    for index, candidate in enumerate(candidates):
        if any(dep < 0 or dep >= index for dep in candidate.depends_on):
            raise Rejected(Failure.DEPENDENCY, "依赖必须指向已登记的前置任务")
        parents = [tasks[dep] for dep in dict.fromkeys(candidate.depends_on)]
        previous = tasks[-1] if tasks else earlier[-1] if earlier else None
        previous_name = previous.known_fields.get("student_name") if previous else None
        current_name = candidate.fields.get("student_name")
        source = None
        if candidate.use_subject and not ambiguous_subject:
            previous_students = [
                item for item in earlier + tasks
                if item.subject_ref or "student_name" in item.known_fields or "student_name" in item.missing_fields
            ]
            identities = {(item.known_fields.get("student_name"), item.subject_ref) for item in previous_students}
            ambiguous_subject = len(identities) > 1
            source = previous_students[-1] if previous_students else None
        if candidate.use_subject and ambiguous_subject:
            # A previous session subject must not resolve an ambiguous pronoun in this turn.
            candidate = candidate.model_copy(update={"use_subject": False})
        inherit = source and candidate.use_subject and "student_name" in REGISTRY[candidate.intent].fields
        if inherit:
            if (source.intent == candidate.intent == "academic_review"
                    and "time_range" in source.known_fields and "time_range" not in candidate.fields
                    and "academic_focus" not in candidate.fields):
                candidate = candidate.model_copy(update={
                    "fields": {**candidate.fields, "time_range": source.known_fields["time_range"]},
                })
            if name := source.known_fields.get("student_name"):
                candidate = candidate.model_copy(update={
                    "fields": {**candidate.fields, "student_name": name},
                })
            # An unresolved current student takes precedence over the old conversation.
            candidate = candidate.model_copy(update={"use_subject": False})
        task = build_task(
            candidate, f"t{len(earlier) + index + 1}", snapshot,
            subject_ref=source.subject_ref if inherit else None,
        )
        if inherit and "student_name" in source.missing_fields and "student_name" in task.missing_fields:
            task.pending_subject_from = source.pending_subject_from or source.id
        if link_policy_risk and previous and previous.intent == "policy_lookup" and candidate.intent == "academic_risk":
            same_subject = (
                task.known_fields.get("student_name") == previous_name and task.subject_ref == previous.subject_ref
            )
            if same_subject and (inherit or current_name):
                parents = [previous]
        for parent in parents:
            if (task.intent != "academic_risk" or parent.intent != "policy_lookup"
                    or task.known_fields.get("student_name") != parent.known_fields.get("student_name")
                    or task.subject_ref != parent.subject_ref):
                raise Rejected(Failure.DEPENDENCY, "V1 只允许依赖同一对象的制度查询")
        if parents:
            task = build_task(
                candidate, task.id, snapshot, subject_ref=task.subject_ref,
                depends_on=[parent.id for parent in parents],
            )
        tasks.append(task)
    return tasks


def distinct_queries(tasks: list[IntentTask]) -> list[IntentTask]:
    """Only coalesce complete, independent reads of the very same authorized scope."""
    kept = []
    seen = set()
    referenced = {dep for task in tasks for dep in task.depends_on}
    for task in tasks:
        if (task.intent in {"academic_review", "career_advice"}
                and not task.missing_fields and not task.depends_on and task.id not in referenced
                and not task.resume_task_id):
            key = (task.intent, task.subject_ref, tuple(sorted(task.known_fields.items())))
            if key in seen:
                continue
            seen.add(key)
        kept.append(task)
    return kept


@dataclass
class Part:
    text: str
    rule: Candidate | None
    reason: str | None = None
    choice: IntentChoice | None = None


# Do not guess the outcome of a condition, or treat a choice as two requests.
CONDITION = re.compile(r"如果|假如|要是|仅当|只有|否则|那么|还是|或者|才(?:查|看|给|推荐)")
UNCERTAIN = re.compile(
    r"影响|可能性|取决于|合不合适|有没有必要|该不该|是否应该|适不适合|值不值得|怎么办|"
    r"好找工作|困难|难不难|这种情况|对比|比较一下"
)
NO_SUBJECT = re.compile(
    r"^(?:学生|同学)?的?(?:本学期|上学期|这学期)?的?(?:成绩|学业情况|绩点|就业建议|基本信息|岗位|学籍状态)"
    r"(?:怎么样|如何|是多少|呢|是什么)?$"
)


def required_intents(text: str) -> set[Intent]:
    """Explicitly coordinated questions must not silently lose a domain."""
    intro, comma, topics = text.replace(",", "，").partition("，")
    if (comma and intro.endswith(("聊聊", "面谈", "谈话"))
            and MEETING_TOPICS.fullmatch(topics) and stated_name(text)):
        return {"academic_review", "career_advice"}
    if ((re.search(PATTERNS["academic_review"], text) or re.search(r"学业|学分", text))
            and (re.search(PATTERNS["career_advice"], text) or re.search(r"就业|求职|岗位", text))
            and re.search(r"和|与|还有|同时|以及|并且|能(?:不能)?说明|推断|(?:足以|能否?|是否能)证明|就能保证", text)
            and not CONDITION.search(text)
            and not re.search(r"结合|根据|影响|基于|比较|参考|改写|上条|上一条", text)):
        return {"academic_review", "career_advice"}
    return set()


def plan_parts(request: IntentRequest) -> list[Part]:
    text = request.approved_message
    if topic := notice_topic(text):
        return [Part(text, Candidate(intent="policy_lookup", fields={"policy_topic": topic}))]
    if read := named_read(text):
        # Explicit names and identical fields form independent reads. Resolve each through its ACL.
        plan = []
        for name in read.names:
            fields = {"student_name": name}
            if re.search("班级|专业", read.fields):
                plan.append(Part(text, Candidate(intent="student_lookup", fields=fields)))
            if re.search("学分|均分|平均分|成绩|绩点|缺勤|出勤|考勤|挂科|学业", read.fields):
                if period := TIME.search(read.fields):
                    fields = dict(fields, time_range="本学期" if period[0].startswith("这") else period[0])
                plan.append(Part(text, Candidate(intent="academic_review", fields=fields)))
            if re.search("岗位|就业|求职", read.fields):
                plan.append(Part(text, Candidate(intent="career_advice", fields={"student_name": name})))
        if plan:
            return plan
    if scoped := scoped_reads(text):
        return [Part(text, task) for task in scoped]
    parts = split_parts(request.approved_message)
    plan = []
    for text in parts:
        if NEGATED_TASK.search(text):
            continue  # Do not give a cancelled action to the fallback model.
        if choice := conditional_choice(text):
            plan.append(Part(text, None, choice=choice))
            continue
        rule = rule_candidate(text, in_sequence=len(parts) > 1)
        if not rule or required_intents(text):
            if OUT_OF_SCOPE.search(text):
                continue
            name = stated_name(text)
            if AMBIGUOUS_GRADUATION.search(text) or text in {"毕业", f"{name}毕业"}:
                choice = GRADUATION_AMBIGUITY.model_copy(update={"student_name": name})
                plan.append(Part(text, None, choice=choice))
            else:
                plan.append(Part(text, None, "unknown"))
            continue

        spec = REGISTRY[rule.intent]
        reason = None
        if spec.individual and not rule.fields.get("student_name"):
            if any(p.rule is None or REGISTRY[p.rule.intent].individual for p in plan) and continues_student(text):
                rule.use_subject = True
            if (not rule.use_subject and not NEW_SUBJECT.search(text)
                    and not NO_SUBJECT.fullmatch(strip_prefix(text))):
                reason = "incomplete"
        if rule.intent == "policy_lookup" and "policy_topic" not in rule.fields:
            reason = "incomplete"
        if rule.intent == "academic_risk" and GRADUATION_REFERENCE.search(text):
            rule.fields["risk_type"] = "graduation_delay"
        if CONDITION.search(text) or UNCERTAIN.search(text) or len(set(TIME.findall(text))) > 1:
            reason = "complex"
        pending = request.session_snapshot.pending_choice
        if (not plan and pending and rule.intent in pending.options and pending.student_name
                and "student_name" in spec.fields and not rule.fields.get("student_name")
                and not NEW_SUBJECT.search(text)):
            rule.fields["student_name"] = pending.student_name
            rule.use_subject = False
            if reason == "incomplete":
                reason = None
        plan.append(Part(text, rule, reason))
    return plan


def merge_fields(part: Part, candidates: list[Candidate]) -> list[Candidate]:
    """Fill a gap in the matching task only. No new authority, tools or overwritten facts."""
    normalized = []
    anchor = stated_name(part.text)
    reference = None if anchor else student_reference(part.text)
    for candidate in candidates:
        # A pronoun copied verbatim by the model is a reference, never a name lookup.
        if reference and candidate.fields.get("student_name") == reference and not candidate.use_subject:
            candidate = candidate.model_copy(update={
                "fields": {k: v for k, v in candidate.fields.items() if k != "student_name"},
                "use_subject": True,
            })
        validate_model_fields(candidate, part.text)
        if candidate.fields.get("time_range") in {"这学期", "这个学期", "这一学期"}:
            candidate = candidate.model_copy(update={"fields": {**candidate.fields, "time_range": "本学期"}})
        if ("student_name" in REGISTRY[candidate.intent].fields and not candidate.fields.get("student_name")
                and reference):
            candidate = candidate.model_copy(update={"use_subject": True})
        normalized.append(candidate.model_copy(deep=True))
    candidates = normalized
    required = required_intents(part.text)
    if required and required != {item.intent for item in candidates}:
        raise Rejected(Failure.DOMAIN, "模型候选与明确的联合查询不符")
    if anchor and required and competing_subject(part.text, anchor):
        raise Rejected(Failure.SUBJECT, "联合查询中存在其他学生对象")
    periods = {"本学期" if value.startswith("这") else value for value in TIME.findall(part.text)}
    if part.rule is None:
        if anchor:
            # A model cannot substitute a substring, a role or an old conversation object.
            anchored = []
            for candidate in candidates:
                if "student_name" in REGISTRY[candidate.intent].fields:
                    if candidate.use_subject or candidate.fields.get("student_name", anchor) != anchor:
                        raise Rejected(Failure.SUBJECT, "候选与分句中明确的学生不一致")
                    if len(candidates) == 1 or required:
                        candidate = candidate.model_copy(update={
                            "fields": {**candidate.fields, "student_name": anchor},
                        })
                anchored.append(candidate)
            candidates = anchored
        # Bind an explicit period only to an unambiguous academic lookup in this clause.
        academic = [c for c in candidates if c.intent == "academic_review"]
        if len(academic) == 1 and len(periods) == 1:
            period, = periods
            if academic[0].fields.get("time_range", period) != period:
                raise Rejected(Failure.PERIOD, "模型字段与查询时间不符")
            academic[0].fields["time_range"] = period
        if academic and len(periods) > 1 and {c.fields.get("time_range") for c in academic} != periods:
            raise Rejected(Failure.PERIOD, "未覆盖全部查询时段")
        return candidates

    rule = part.rule
    if any(c.intent != rule.intent or c.depends_on for c in candidates):
        raise Rejected(Failure.DOMAIN, "未能将模型候选与当前任务对应")
    if len(periods) > 1 and {c.fields.get("time_range") for c in candidates} != periods:
        raise Rejected(Failure.PERIOD, "未覆盖全部查询时段")
    merged = []
    for candidate in candidates:
        fields = dict(rule.fields)
        if len(periods) > 1:
            fields.pop("time_range", None)
        for key, value in candidate.fields.items():
            if key in fields and fields[key] != value:
                kind = {"student_name": Failure.SUBJECT, "time_range": Failure.PERIOD}.get(key, Failure.FIELD)
                raise Rejected(kind, "模型字段与明确条件冲突")
            fields[key] = value
        merged.append(rule.model_copy(update={
            "fields": fields,
            "use_subject": "student_name" not in fields and rule.use_subject,
        }))
    return merged


async def classify_gaps(
    request: IntentRequest, plan: list[Part], model: ModelRecognizer,
) -> tuple[dict[int, list[Candidate]], str]:
    """One call for all gaps. Only the server associates the outputs with the original tasks."""
    indexes = [i for i, part in enumerate(plan) if part.reason]
    snapshot = request.session_snapshot
    prior = {p.rule.fields["student_name"] for p in plan[:indexes[0]]
             if p.rule and "student_name" in p.rule.fields}
    text = "\n".join(plan[i].text for i in indexes)
    response = await model(text, {
        "has_subject": len(prior) == 1 if prior else bool(snapshot.subject_ref),
        "has_approved_reply": bool(snapshot.reply_message_id),
    })
    if response.status == "clarify_intent" and len(indexes) == 1:
        name = response.student_name
        anchor = stated_name(text)
        if name and (name not in text or not NAME_VALUE.fullmatch(name) or name in NOT_A_NAME
                     or (anchor and name != anchor)):
            raise Rejected(Failure.SUBJECT, "澄清对象无法回溯到提问")
        plan[indexes[0]].choice = IntentChoice(options=response.options, student_name=name or anchor)
    groups: dict[int, list[Candidate]] = {}
    for candidate in response.tasks:
        source = candidate.source_part
        if source is None and len(indexes) == 1:
            source = 0
        if source is None or not 0 <= source < len(indexes):
            # Unattributed candidates cannot erase valid independent clauses.
            record_failure(Failure.SOURCE)
            record_intent(comparison="invalid_or_failed", rejection="source_part")
            continue
        groups.setdefault(indexes[source], []).append(candidate)
    return groups, response.status


async def _recognize(request: IntentRequest, model: ModelRecognizer | None) -> IntentResult:
    text = request.approved_message
    snapshot = request.session_snapshot
    if resumed := resume(request):
        return IntentResult(status="matched", path="session", tasks=resumed, clarification=clarification_for(resumed))

    plan = plan_parts(request)
    reasons = [p.reason for p in plan if p.reason]
    record_intent(gaps=len(reasons), trigger=",".join(sorted(set(reasons))) or "none")
    predictions: dict[int, list[Candidate]] = {}
    requested = bool(reasons) and model is not None
    if reasons and model is not None:
        try:
            predictions, status = await classify_gaps(request, plan, model)
            if status == "clarify_intent" and len(reasons) != 1:
                record_failure(Failure.NO_CANDIDATE)
            if status == "out_of_scope":
                if len(plan) == 1 and not plan[0].rule:
                    return IntentResult(status="out_of_scope", path="model")
                record_failure(Failure.NO_CANDIDATE)
                record_intent(rejection="out_of_scope")
        except Exception as exc:
            record_failure(classify(exc))
            reason = "contract" if isinstance(exc, (ValidationError, ValueError)) else "model_error"
            record_intent(comparison="invalid_or_failed", rejection=reason)
            logger.warning("Intent model failed request_id=%s error=%s", request.request_id, type(exc).__name__)

    sequence = bool(POLICY_RISK_SEQUENCE.search(text))
    tasks: list[IntentTask] = []
    names: set[str] = set()
    choice = None
    unrecognized = 0
    used_rules = False
    accepted = 0
    for i, part in enumerate(plan):
        if part.choice:
            choice = part.choice
            continue
        rule = part.rule
        if rule:
            used_rules = True
        if name := stated_name(part.text):
            names.add(name)
        ambiguous = len(names) > 1 or bool(NEW_SUBJECT.search(part.text)) or unrecognized > 0
        turn_snapshot = snapshot
        if rule and rule.intent == "rewrite_reply" and not LATEST_REPLY.search(part.text):
            turn_snapshot = snapshot.model_copy(update={"reply_message_id": None})
        if i in predictions:
            try:
                candidates = merge_fields(part, predictions[i])
                if (any(c.use_subject for c in candidates) and not refers_to_student(part.text)
                        and not (continues_student(part.text) and any(
                            t.subject_ref or "student_name" in t.known_fields for t in tasks
                        ))):
                    raise Rejected(Failure.SUBJECT, "缺少会话对象的明确指代")
                local_names = {c.fields["student_name"] for c in candidates if "student_name" in c.fields}
                resolved = to_tasks(candidates, turn_snapshot, tasks, link_policy_risk=sequence,
                                    ambiguous_subject=ambiguous or len(local_names) > 1)
                tasks.extend(resolved)
                names.update(local_names)
                accepted += 1
                continue
            except ValueError as exc:
                record_failure(classify(exc))
                record_intent(comparison="invalid_or_failed", rejection="grounding")
        if rule:
            fallback = to_tasks([rule], turn_snapshot, tasks, link_policy_risk=sequence,
                                ambiguous_subject=ambiguous)
            if part.reason != "complex":
                tasks.extend(fallback)
                continue
            # A conditional follow-up already covered by the same query needs no new execution.
            if len(distinct_queries(tasks + fallback)) == len(distinct_queries(tasks)):
                continue
        unrecognized += 1

    path = "rules"
    if requested:
        record_intent(resolved_gaps=accepted)
        path = "rules_and_model" if used_rules else "model"
    elif snapshot.pending_choice and tasks and tasks[0].intent in snapshot.pending_choice.options:
        path = "session"
    if tasks:
        tasks = distinct_queries(tasks)
        return IntentResult(
            status="matched", path=path, tasks=tasks, unrecognized_parts=unrecognized,
            clarification=clarification_for(tasks) or (clarify_choice(choice) if choice else None),
        )
    if choice:
        return IntentResult(status="clarify_intent", path=path, clarification=clarify_choice(choice))
    return IntentResult(status="unavailable" if unrecognized else "out_of_scope", path=path)


async def recognize_with_model_first(request: IntentRequest, model: ModelRecognizer) -> IntentResult:
    rules = await _recognize(request, None)
    record_intent(rules_complete=rules.status == "matched" and rules.path == "rules"
                  and not rules.unrecognized_parts and rules.clarification is None)
    if rules.path == "session" or rules.status in {"out_of_scope", "clarify_intent"}:
        return rules
    if rules.status == "unavailable" or rules.unrecognized_parts or rules.clarification:
        return await _recognize(request, model)

    text = request.approved_message
    snapshot = request.session_snapshot
    try:
        result = await model(text, {
            "has_subject": bool(snapshot.subject_ref),
            "has_approved_reply": bool(snapshot.reply_message_id),
        })
        if result.status == "matched":
            for candidate in result.tasks:
                validate_model_fields(candidate, text)
            names = {task.fields["student_name"] for task in result.tasks if "student_name" in task.fields}
            tasks = distinct_queries(to_tasks(
                result.tasks, snapshot, [], link_policy_risk=bool(POLICY_RISK_SEQUENCE.search(text)),
                ambiguous_subject=len(names) > 1 or bool(NEW_SUBJECT.search(text)),
            ))
            model_targets = [(task.intent, task.known_fields.get("student_name"), task.subject_ref) for task in tasks]
            rule_targets = [(task.intent, task.known_fields.get("student_name"), task.subject_ref) for task in rules.tasks]
            if model_targets == rule_targets:
                record_intent(comparison="agree")
                return rules.model_copy(update={"path": "rules_and_model"})
        record_intent(comparison="disagree")
        logger.info("Intent model request_id=%s outcome=rule_override", request.request_id)
    except Exception as exc:
        record_intent(comparison="invalid_or_failed")
        logger.warning("Intent model failed request_id=%s error=%s", request.request_id, type(exc).__name__)
    return rules


async def recognize_intent(
    request: IntentRequest, *, model: ModelRecognizer | None = None, model_first: bool = False,
    report_step: StepReporter | None = None, topic_only: bool = False,
) -> IntentResult:
    start = monotonic()
    model_called = model_failed = False
    if report_step:
        report_step("intent_context", "done")
        report_step("intent_rules", "running")
    if model is not None:
        configured_model = model

        async def observed_model(text: str, context: dict[str, bool]) -> ModelResult:
            nonlocal model_called, model_failed
            if not model_called and report_step:
                report_step("intent_rules", "done")
                report_step("intent_model", "running")
            model_called = True
            try:
                return ModelResult.model_validate(await configured_model(text, context))
            except Exception:
                model_failed = True
                raise

        model = observed_model

    if topic_only:
        result = IntentResult(status="clarify_intent", path="rules", clarification=Clarification(
            question="你想查学校发布的相关通知，还是了解某项具体安排？", missing_fields=["intent"],
        ))
    elif model_first and model:
        result = await recognize_with_model_first(request, model)
    else:
        result = await _recognize(request, model)
    if report_step:
        if model_called:
            if result.status == "unavailable":
                report_step("intent_model", "unavailable")
            elif model_failed or result.unrecognized_parts:
                report_step("intent_model", "fallback")
            elif result.path in {"model", "rules_and_model"}:
                report_step("intent_model", "done")
            else:
                report_step("intent_model", "fallback")
        else:
            report_step("intent_rules", "done")
        status: StepState = "done"
        if result.clarification:
            status = "needs_info"
        elif result.status == "out_of_scope":
            status = "empty"
        elif result.status == "unavailable":
            status = "unavailable"
        elif result.unrecognized_parts:
            status = "partial"
        report_step("intent_decision", status)
    record_intent(
        path=result.path, status=result.status, task_count=len(result.tasks),
        rule_direct=result.path == "rules" and not model_called and result.status == "matched"
                    and not result.clarification and not result.unrecognized_parts,
        clarification=bool(result.clarification), unrecognized_parts=result.unrecognized_parts,
        duration_ms=round(1000 * (monotonic() - start), 3),
    )
    logger.info(
        "Intent request_id=%s path=%s status=%s tasks=%s missing_fields=%s duration_ms=%d",
        request.request_id, result.path, result.status, [task.intent for task in result.tasks],
        result.clarification.missing_fields if result.clarification else [], 1000 * (monotonic() - start),
    )
    return result
