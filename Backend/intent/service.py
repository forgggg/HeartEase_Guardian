import logging
import re
from collections.abc import Awaitable, Callable
from time import monotonic

from pydantic import ValidationError

from ..campus_queries import (
    group_read, has_roster_scope, masked_contact_lookup, named_read, notice_topic, own_roster_request, profile_read,
    roster_question,
)
from ..moderation.redaction import CONTACT_PLACEHOLDER, MASKED_NOTE
from ..performance import record_intent
from ..progress import StepReporter, StepState
from .conversation import TOPIC_QUESTION, conversation_result, direct_conversation, is_standalone_topic, safe_for_generation
from .clarifications import previous_field_prompt, resolve_reply, roster_prompt
from .context_resolver import academic_metric, resolve_context
from .contracts import (
    describe_task, directory_task, is_directory_proposal, unbound_group_number,
    validate_directory, validate_proposal, verified_risk_category,
)
from .directory_evidence import (
    MissingGroup, group_contact_request, previous_contact_choice, standalone_group_field,
    unresolved_list, unscoped_contacts,
)
from .evidence import canonical_period, projection
from .diagnostics import Failure, Rejected, classify, record_failure
from .models import (
    CONVERSATION_INTENTS, Candidate, Clarification, Intent, IntentChoice, IntentRequest, IntentResult,
    ContextDecision, IntentSnapshot, IntentTask, ModelContext, ModelResult, QueryProposal, QuerySpec, RequiredInput,
)
from .registry import GROUP, METRICS, REGISTRY
from .screening import screening_request
from .semantic_context import describe_question, model_context
from .scoped_reads import active_plan_set, scoped_reads
from .rules import (
    CORRECTION, GRADUATION_AMBIGUITY, MEETING_TOPICS, NEGATED_TASK, NOT_A_NAME, POLICY_RISK_SEQUENCE,
    NEW_SUBJECT, PATTERNS, QUESTIONS, TIME, choice_parts, competing_subject, conditional_choice, continues_student,
    Part, RulePlan, corrected_text, name_reply, refers_to_student, risk_focus, rule_candidate, split_parts,
    stated_name, stated_scope, strip_prefix, student_reference, uncovered_goal,
)
from .session_queries import bind_session_proposal

ModelRecognizer = Callable[[str, ModelContext], Awaitable[ModelResult]]
logger = logging.getLogger(__name__)
NAME_VALUE = re.compile(r"[\u4e00-\u9fff·]{2,12}")
LATEST_REPLY = re.compile(r"上条|上一条|刚才|上面(?:这条|的)|这条|之前那条")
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
    name = name_reply(corrected_text(text))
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
            "profile_view": task.profile_view,
            "query": task.query,
            "metric": task.metric,
            "source_turn_id": snapshot.source_turn_id,
            "changed_fields": [field for field, value in fields.items() if task.known_fields.get(field) != value],
        })
    return list(resumed.values())


def validate_model_fields(candidate: Candidate, text: str) -> None:
    spec = REGISTRY[candidate.intent]
    for field, value in candidate.fields.items():
        # Model may return the canonical value instead of the spoken equivalent.
        # Do not infer a semester from a different clause or a different period.
        if (field == "time_range" and field in spec.fields
                and canonical_period(value) in {canonical_period(p) for p in TIME.findall(text)}):
            continue
        if field not in spec.fields or not value or len(value) > 80 or value not in text:
            raise Rejected(Failure.FIELD, "模型字段不属于该意图或无法回溯到提问")
        if field == "student_name" and (not NAME_VALUE.fullmatch(value) or value in NOT_A_NAME):
            raise Rejected(Failure.SUBJECT, "姓名格式无效")
        if (field == "student_name" and len(value) > 2 and value.endswith(("按", "照", "从", "依"))
                and re.search(re.escape(value) + r"(?:这个|这种|目前|现有|当前)", text)):
            # The last character may be a preposition. Never silently shorten a person's name.
            raise Rejected(Failure.SUBJECT, "姓名与后续条件的边界不明确")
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
    clause: str = "",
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
        if candidate.query and task.intent == "academic_review":
            task.metric = next((key for key, field in METRICS.items()
                                if field in candidate.query.requested_fields), None)
        if (clause and task.intent == "academic_review"
                and (len(candidates) == 1 or len({c.intent for c in candidates}) == 1)
                and not task.metric and not task.known_fields.get("academic_focus")):
            task.metric = academic_metric(corrected_text(clause))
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
        if task.intent == "student_lookup":
            task.query = describe_task(task, clause)
        tasks.append(task)
    return tasks


def distinct_queries(tasks: list[IntentTask]) -> list[IntentTask]:
    """Only coalesce complete, independent reads of the very same authorized scope."""
    kept = []
    seen = set()
    referenced = {dep for task in tasks for dep in task.depends_on}
    # One explicitly requested overview already contains its individual metrics.
    # Keep separately requested metrics narrow unless that same scope needs the overview.
    overviews = {
        (task.subject_ref, tuple(sorted(task.known_fields.items())))
        for task in tasks if task.intent == "academic_review" and not task.metric
        and not task.missing_fields and not task.depends_on and task.id not in referenced
        and not task.resume_task_id
    }
    for task in tasks:
        if (task.intent in {"academic_review", "career_advice"}
                and not task.missing_fields and not task.depends_on and task.id not in referenced
                and not task.resume_task_id):
            scope = (task.subject_ref, tuple(sorted(task.known_fields.items())))
            if task.intent == "academic_review" and task.metric and scope in overviews:
                task = task.model_copy(update={"metric": None})
            key = (task.intent, scope, task.metric)
            if key in seen:
                continue
            seen.add(key)
        kept.append(task)
    return kept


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


def choice_label(text: str) -> str:
    """Isolate a topic label without discarding a possible new student or scope."""
    label = strip_prefix(corrected_text(text.strip(" 。，,？！?!")))
    if period := TIME.match(label):
        label = label[period.end():].removeprefix("的")
    return label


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
                    fields = dict(fields, time_range=canonical_period(period[0]))
                # The named-read grammar has already proved that the predicates
                # are shared. Keep two explicitly requested metrics separate.
                predicates = re.split(r"和|与|及|、", read.fields)
                if len(predicates) == 2 and all(projection(p).metric for p in predicates):
                    plan.extend(Part(p, Candidate(intent="academic_review", fields=fields)) for p in predicates)
                else:
                    plan.append(Part(text, Candidate(intent="academic_review", fields=fields)))
            if re.search("岗位|就业|求职", read.fields):
                plan.append(Part(text, Candidate(intent="career_advice", fields={"student_name": name})))
        if plan:
            return plan
    if scoped := scoped_reads(text):
        return [Part(text, task) for task in scoped]
    if request.routing_version == "v2" and standalone_group_field(text):
        return [Part(text, None, "unknown")]
    parts = split_parts(request.approved_message)
    plan = []
    for text in parts:
        if NEGATED_TASK.search(text):
            continue  # Do not give a cancelled action to the fallback model.
        if choice := conditional_choice(text):
            if "academic_review" in choice.options:
                clause = choice_parts(text)[choice.options.index("academic_review")]
                choice.academic_metric = academic_metric(clause.strip("，, "))
            plan.append(Part(text, None, choice=choice))
            continue
        rule = rule_candidate(text, in_sequence=len(parts) > 1)
        if not rule or required_intents(text) or (rule.intent == "student_lookup" and re.search("学号|学生编号", text)):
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
            if (any(p.rule is None or REGISTRY[p.rule.intent].individual for p in plan)
                    and (continues_student(text) or (rule.intent == "warning_lookup" and not NEW_SUBJECT.search(text)))):
                rule.use_subject = True
            if (not rule.use_subject and not NEW_SUBJECT.search(text)
                    and not NO_SUBJECT.fullmatch(strip_prefix(text))):
                reason = "incomplete"
        if rule.intent == "policy_lookup" and "policy_topic" not in rule.fields:
            reason = "incomplete"
        if rule.intent == "academic_risk" and (focus := risk_focus(text)):
            rule.fields["risk_type"] = focus
        if CONDITION.search(text) or UNCERTAIN.search(text) or len(set(TIME.findall(text))) > 1:
            reason = "complex"
        pending = request.session_snapshot.pending_choice
        if (not plan and pending and rule.intent in pending.options and pending.student_name
                and "student_name" in spec.fields and not rule.fields.get("student_name")
                and not NEW_SUBJECT.search(text) and not {"major", "enroll_year"}.intersection(rule.fields)
                and (refers_to_student(text) or NO_SUBJECT.fullmatch(choice_label(text))
                     or re.fullmatch(PATTERNS[rule.intent], choice_label(text)))):
            rule.fields = {**pending.option_fields.get(rule.intent, {}), **rule.fields}
            rule.fields["student_name"] = pending.student_name
            rule.use_subject = False
            if reason == "incomplete":
                reason = None
        if request.routing_version == "v2" and not reason and (split := uncovered_goal(text, rule)):
            plan.append(split)
        else:
            plan.append(Part(text, rule, reason))
    if (request.routing_version == "v2" and len(plan) == 1 and not plan[0].rule
            and group_contact_request(request.approved_message)):
        # Clause splitting may trim transitions. The directory requires the complete source.
        plan[0].text = request.approved_message
    return plan


def merge_remainder(part: Part, candidates: list[Candidate]) -> list[Candidate]:
    """Keep the verified read and accept one independently grounded second goal."""
    rule = part.rule
    name = rule.fields["student_name"]
    other = "career_advice" if rule.intent == "academic_review" else "academic_review"
    if (len(candidates) != 1 or candidates[0].intent != other or competing_subject(part.remainder, name)
            or re.search(r"如果|否则|或者|还是|不要|除外|仅限|不查|不看|别查|不需要", part.remainder)):
        raise Rejected(Failure.DOMAIN, "未能确认另一项独立查询")
    # Validate the isolated suffix before binding its omitted subject on the server.
    extra, = merge_fields(Part(part.remainder, None), candidates)
    if (extra.depends_on or extra.fields.get("student_name", name) != name
            or extra.use_subject and not refers_to_student(part.remainder)):
        raise Rejected(Failure.SUBJECT, "补充任务不能改变对象或依赖")
    fields = dict(extra.fields, student_name=name)
    return [rule, extra.model_copy(update={"fields": fields, "use_subject": False})]


def merge_fields(part: Part, candidates: list[Candidate]) -> list[Candidate]:
    """Fill a gap in the matching task only. No new authority, tools or overwritten facts."""
    if part.remainder:
        return merge_remainder(part, candidates)
    normalized = []
    anchor = stated_name(part.text)
    reference = None if anchor else student_reference(part.text)
    for candidate in candidates:
        if is_directory_proposal(candidate):
            raise Rejected(Failure.DOMAIN, "名册与学号只能作为独立任务")
        if re.search("学号|学生编号", part.text) and len(candidates) == 1:
            raise Rejected(Failure.FIELD, "单项学号查询不能降为其他查询")
        # A pronoun copied verbatim by the model is a reference, never a name lookup.
        if reference and candidate.fields.get("student_name") == reference and not candidate.use_subject:
            candidate = candidate.model_copy(update={
                "fields": {k: v for k, v in candidate.fields.items() if k != "student_name"},
                "use_subject": True,
            })
        if category := verified_risk_category(candidate, part.text):
            literals = {k: v for k, v in candidate.fields.items() if k != "risk_type"}
            validate_model_fields(candidate.model_copy(update={"fields": literals}), part.text)
            candidate = candidate.model_copy(update={"fields": dict(literals, risk_type=category)})
        else:
            validate_model_fields(candidate, part.text)
        if candidate.query:
            validate_proposal(candidate, part.text)
        if candidate.intent == "academic_review":
            focus = projection(part.text)
            if focus.restricted or (focus.unresolved and not candidate.query):
                raise Rejected(Failure.FIELD, "未确认全部学业查询字段")
        if candidate.intent == "academic_risk" and (focus := risk_focus(part.text)):
            candidate = candidate.model_copy(update={"fields": {**candidate.fields, "risk_type": focus}})
        if period := candidate.fields.get("time_range"):
            candidate = candidate.model_copy(update={
                "fields": {**candidate.fields, "time_range": canonical_period(period)}
            })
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
    periods = {canonical_period(value) for value in TIME.findall(part.text)}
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
        academic = [c for c in candidates if c.intent in {"academic_review", "academic_risk", "warning_lookup"}]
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
            "query": candidate.query,
        }))
    return merged


async def classify_gaps(
    request: IntentRequest, plan: list[Part], model: ModelRecognizer, indexes: tuple[int, ...],
) -> tuple[dict[int, list[Candidate]], ModelResult]:
    """One call for all gaps. Only the server associates the outputs with the original tasks."""
    prior = {p.rule.fields["student_name"] for p in plan[:indexes[0]]
             if p.rule and "student_name" in p.rule.fields}
    if plan[indexes[0]].remainder:
        prior.add(plan[indexes[0]].rule.fields["student_name"])
    text = "\n".join(plan[i].remainder or plan[i].text for i in indexes)
    response = await model(text, model_context(request, prior=prior))
    if response.status == "clarify_intent" and len(indexes) == 1 and not plan[indexes[0]].rule:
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
    return groups, response


def clarification_reply(request: IntentRequest, decision: ContextDecision | None = None) -> IntentResult | None:
    resolved = resolve_reply(request, decision)
    if not isinstance(resolved, list):
        return resolved
    tasks = to_tasks(resolved, request.session_snapshot, [])
    for task in tasks:
        task.source_turn_id = request.session_snapshot.source_turn_id
        if task.intent == "academic_review" and request.session_snapshot.pending_choice:
            task.metric = request.session_snapshot.pending_choice.academic_metric
    return IntentResult(status="matched", path="model" if decision else "session", tasks=tasks,
                        context_relation="selection", clarification=clarification_for(tasks))


def unsupported_directory(path: str, reason: Failure = Failure.DOMAIN) -> IntentResult:
    # No resumable slot for an unverified field, filter or operation. Continuing
    # with a scope alone could otherwise silently drop part of the request.
    question = {
        Failure.FIELD: "无法确认要显示的字段。请明确查询名单、学号、电话或邮箱，并说明学生范围。",
        Failure.SOURCE: "还无法完整核对这次查询。请将学生范围、需要的字段和限制条件放在同一句中。",
    }.get(reason, "当前无法按这些条件查询学生，未调取名单。工作台支持查看本人所带学生名单，"
                  "暂不支持自定义筛选、导出或外发。查询个人时请写明姓名和字段。")
    return IntentResult(status="clarify_intent", path=path, issue="unsupported",
                        clarification=Clarification(question=question, missing_fields=["query_fields"]))


def model_directory(
    request: IntentRequest, plan: list[Part], predictions: dict[int, list[Candidate]],
) -> IntentResult | None:
    """Projected reads are standalone. Never fall back to a full profile on a bad proposal."""
    # For a mixed request merge_fields rejects only the affected clauses.
    if len(plan) != 1 or plan[0].rule or len(predictions.get(0, [])) != 1:
        return None
    candidate, = predictions[0]
    if not is_directory_proposal(candidate):
        return None
    query = candidate.query
    try:
        read, exclusions = validate_directory(
            candidate, plan[0].text, request.approved_message, listed=request.roster_context == "listed",
            semantic=request.routing_version == "v2",
        )
        validate_model_fields(candidate, plan[0].text)
    except Rejected as exc:
        if query.scope not in GROUP:
            raise
        record_failure(exc.reason)
        record_intent(rejection="grounding")
        if isinstance(exc, MissingGroup) and request.routing_version == "v2":
            return roster_prompt("open", from_model=True, fields=query.requested_fields)
        if exc.reason != Failure.SUBJECT:
            return unsupported_directory("model", exc.reason)
        return roster_prompt("open", from_model=True)
    if query.scope in GROUP:
        task = directory_task(read.view, previous=query.scope == "previous_group", exclusions=exclusions)
    else:
        candidate = candidate.model_copy(update={"use_subject": query.scope == "current_student"})
        task = build_task(candidate, "t1", request.session_snapshot)
        task.profile_view = read.view
        task.query = QuerySpec(operation=read.operation, scope=query.scope, requested_fields=read.outputs,
                               exclusions=exclusions)
    record_intent(resolved_gaps=1)
    return IntentResult(status="matched", path="model", tasks=[task], clarification=clarification_for([task]))


async def _recognize(request: IntentRequest, model: ModelRecognizer | None) -> IntentResult:
    if resumed := resume(request):
        return IntentResult(status="matched", path="session", tasks=resumed, clarification=clarification_for(resumed))

    plan = plan_parts(request)
    decision = RulePlan.assess(plan, check_projection=request.routing_version == "v2")
    result = await resolve_plan(request, model, plan, decision)
    result.rule_state = decision.state
    return result


async def resolve_plan(
    request: IntentRequest, model: ModelRecognizer | None, plan: list[Part], decision: RulePlan,
) -> IntentResult:
    text = request.approved_message
    snapshot = request.session_snapshot
    reasons = [plan[i].reason for i in decision.gaps]
    record_intent(gaps=len(reasons), trigger=",".join(sorted(set(reasons))) or "none")
    predictions: dict[int, list[Candidate]] = {}
    requested = bool(reasons) and model is not None
    issue = None
    if reasons and model is not None:
        try:
            predictions, response = await classify_gaps(request, plan, model, decision.gaps)
            status = response.status
            if response.session:
                if request.routing_version != "v2" or len(plan) != 1 or plan[0].rule:
                    raise Rejected(Failure.DOMAIN, "会话回顾必须是独立提问")
                resolved = bind_session_proposal(text, response.session)
                record_intent(resolved_gaps=1)
                return resolved
            if response.decision:
                if len(plan) == 1 and not plan[0].rule and (resolved := clarification_reply(request, response.decision)):
                    record_intent(resolved_gaps=int(not resolved.clarification))
                    return resolved
                raise Rejected(Failure.DOMAIN, "该分句没有可回复的待确认事项")
            if status == "own_roster":
                # V1 only offered a field-free suggestion. Apply the same scope checks as V2.
                if len(plan) != 1 or plan[0].rule:
                    raise Rejected(Failure.DOMAIN, "名单建议不能覆盖其他任务")
                if request.routing_version == "v1" and not has_roster_scope(text):
                    return roster_prompt("open", from_model=True)
                predictions = {0: [Candidate(intent="student_lookup", query=QueryProposal(
                    operation="list", scope="my_students", requested_fields=("student_name", "class_name"),
                    evidence=text,
                ))]}
                status = "matched"
            if status == "matched":
                if directory := model_directory(request, plan, predictions):
                    return directory
                if (request.routing_version == "v2" and len(plan) == 1 and not plan[0].rule
                        and group_contact_request(text)):
                    raise Rejected(Failure.FIELD, "群体联系方式须有完整的独立查询")
                # A conversational prediction cannot take over a business clause, or inherit its data.
                candidates = [c for group in predictions.values() for c in group]
                conversations = [c for c in candidates if c.intent in CONVERSATION_INTENTS]
                if conversations:
                    predictions = {i: group for i, group in predictions.items()
                                   if not any(c.intent in CONVERSATION_INTENTS for c in group)}
                    if len(plan) == 1 and not plan[0].rule:
                        candidate = conversations[0]
                        if (len(candidates) != 1 or candidate.fields or candidate.use_subject
                                or candidate.depends_on or required_intents(text)):
                            raise Rejected(Failure.DOMAIN, "非业务任务不能引用业务字段或其他任务")
                        intent = candidate.intent
                        if intent in {"general_qa", "writing_assist", "small_talk"} and not safe_for_generation(text):
                            intent = "unclear"
                        record_intent(resolved_gaps=1)
                        return conversation_result(intent, text, path="model")
                    if not predictions and not any(p.rule or p.choice for p in plan):
                        return conversation_result("unclear", text, path="model")
            if status == "clarify_intent" and len(reasons) != 1:
                record_failure(Failure.NO_CANDIDATE)
            if status == "out_of_scope":
                issue = "unsupported"
                if len(plan) == 1 and not plan[0].rule:
                    return IntentResult(status="out_of_scope", path="model", issue=issue)
                record_failure(Failure.NO_CANDIDATE)
                record_intent(rejection="out_of_scope")
        except Exception as exc:
            predictions = {}
            record_failure(classify(exc))
            reason = "contract" if isinstance(exc, (ValidationError, ValueError)) else "model_error"
            issue = ("conflict" if isinstance(exc, Rejected)
                     else "invalid_candidate" if reason == "contract" else "model_unavailable")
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
                resolved = to_tasks(candidates, turn_snapshot, tasks, link_policy_risk=sequence, clause=part.text,
                                    ambiguous_subject=ambiguous or len(local_names) > 1)
                if part.remainder:
                    for item, source in zip(resolved, (part.text, part.remainder), strict=True):
                        if item.intent == "academic_review":
                            item.metric = item.metric or academic_metric(source)
                tasks.extend(resolved)
                names.update(local_names)
                accepted += 1
                continue
            except ValueError as exc:
                issue = "conflict" if isinstance(exc, Rejected) else "invalid_candidate"
                record_failure(classify(exc))
                record_intent(comparison="invalid_or_failed", rejection="grounding")
        if part.reason == "projection":
            unrecognized += 1
            continue
        if rule:
            fallback = to_tasks([rule], turn_snapshot, tasks, link_policy_risk=sequence, clause=part.text,
                                ambiguous_subject=ambiguous)
            if part.reason != "complex":
                tasks.extend(fallback)
                if part.remainder:
                    unrecognized += 1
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
            issue=(issue or "unresolved") if unrecognized else None,
            clarification=clarification_for(tasks) or (clarify_choice(choice) if choice else None),
        )
    if choice:
        return IntentResult(status="clarify_intent", path=path, clarification=clarify_choice(choice))
    if (request.routing_version == "v2" and issue in {"invalid_candidate", "conflict"} and len(plan) == 1
            and unresolved_list(text)):
        # A malformed suggestion cannot erase an explicit limitation. The
        # backend can still explain that the directory cannot express this read.
        return unsupported_directory(path)
    if any(part.reason == "projection" for part in plan):
        return IntentResult(status="clarify_intent", path=path, issue=issue or "unresolved",
                            clarification=Clarification(
                                question="暂时无法按这些条件准确查询。请确认学期和指标，例如平均分、绩点、已获学分或缺勤次数。",
                                missing_fields=["query_fields"],
                            ))
    return IntentResult(status="unavailable" if unrecognized else "out_of_scope", path=path,
                        issue=issue or "unresolved")


async def recognize_with_model_first(request: IntentRequest, model: ModelRecognizer) -> IntentResult:
    rules = await _recognize(request, None)
    record_intent(rules_complete=rules.status == "matched" and rules.path == "rules"
                  and not rules.unrecognized_parts and rules.clarification is None)
    if rules.status == "clarify_intent" and rules.issue == "unresolved":
        return await _recognize(request, model)
    if rules.path == "session" or rules.status in {"out_of_scope", "clarify_intent"}:
        return rules
    if rules.status == "unavailable" or rules.unrecognized_parts or rules.clarification:
        return await _recognize(request, model)

    text = request.approved_message
    snapshot = request.session_snapshot
    try:
        result = await model(text, model_context(request))
        if result.status == "matched":
            for candidate in result.tasks:
                validate_model_fields(candidate, text)
                if candidate.query:
                    validate_proposal(candidate, text)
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
    report_step: StepReporter | None = None,
) -> IntentResult:
    start = monotonic()
    model_called = model_failed = False
    if report_step:
        report_step("intent_context", "done")
        report_step("intent_rules", "running")
    if model is not None:
        configured_model = model

        async def observed_model(text: str, context: ModelContext) -> ModelResult:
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

    if reply := clarification_reply(request):
        result = reply
    elif is_standalone_topic(request.approved_message):
        result = IntentResult(status="clarify_intent", path="rules", clarification=Clarification(
            question=TOPIC_QUESTION, missing_fields=["intent"],
        ))
    elif request.approved_message == MASKED_NOTE:
        result = IntentResult(status="clarify_intent", path="rules", clarification=Clarification(
            question="您想办理什么事项？如果要查学生资料，请补充学生姓名和查询内容。", missing_fields=["intent"],
        ))
    elif masked_contact_lookup(request.approved_message) or (
        CONTACT_PLACEHOLDER in request.approved_message
        and re.search(re.escape(CONTACT_PLACEHOLDER) + r"\s*(?:对应|属于|是谁|是哪个|的(?:学生|同学)|查|找|定位)",
                      request.approved_message)
    ):
        # The directory resolves names, not masked identifiers or an unrelated previous subject.
        result = IntentResult(status="clarify_intent", path="rules", clarification=Clarification(
            question="暂不支持按联系方式查找学生。请提供您所带学生的姓名和要查询的事项。", missing_fields=["intent"],
        ))
    elif request.roster_context and re.fullmatch(r"(?:是的?|对的?|没错|嗯嗯?|好的?|可以)[。！!]*", request.approved_message):
        # Acknowledgement neither picks a field nor requests another data read.
        if request.roster_context == "pending":
            result = roster_prompt("open")
        else:
            result = conversation_result("small_talk", request.approved_message, path="rules")
            result.context_relation = "continuation"
    elif request.routing_version == "v2" and (fields := unscoped_contacts(request.approved_message)):
        result = roster_prompt("open", fields=fields)
    elif (request.routing_version == "v2" and request.roster_context == "listed"
          and previous_contact_choice(request.approved_message)):
        result = previous_field_prompt()
    elif group := group_read(request.approved_message):
        if (group.previous and request.roster_context != "listed"
                and (group.view == "student_id" or request.routing_version == "v2")):
            fields = directory_task(group.view, previous=True).query.requested_fields
            result = roster_prompt("open", fields=fields)
        else:
            task = directory_task(group.view, previous=group.previous)
            result = IntentResult(status="matched", path="rules", tasks=[task])
    elif own_roster_request(request.approved_message):
        result = IntentResult(status="matched", path="rules", tasks=[directory_task("roster")])
    elif kind := roster_question(request.approved_message):
        result = roster_prompt(kind)
    elif request.roster_context != "listed" and unbound_group_number(request.approved_message):
        result = roster_prompt("open")
    elif batch := screening_request(request.approved_message):
        focus, page = batch
        data = ["authorized_roster"]
        if focus != "graduation":
            data.append("academic_records")
        if focus in {"graduation", "priority"}:
            data.extend(["applicable_policy", "graduation_progress"])
        task = IntentTask(id="t1", intent="academic_risk", target="fenghuo",
                          screen_focus=focus, screen_page=page, data_requirements=data)
        result = IntentResult(status="matched", path="rules", tasks=[task])
    elif read := profile_read(request.approved_message):
        name = read.name
        pending = request.session_snapshot.pending_choice
        if not name and pending and "student_lookup" in pending.options and read.view == "profile":
            name = pending.student_name
        candidate = Candidate(
            intent="student_lookup", fields={"student_name": name} if name else {},
            use_subject=not name,
        )
        task = build_task(candidate, "t1", request.session_snapshot)
        task.profile_view = read.view
        result = IntentResult(status="matched", path="rules", tasks=[task], clarification=clarification_for([task]))
    elif context_result := resolve_context(request):
        result = context_result
    elif conversation := direct_conversation(request.approved_message):
        result = conversation
    elif (not request.session_snapshot.pending_tasks
          and (name := name_reply(request.approved_message))
          and not rule_candidate(request.approved_message, in_sequence=False)
          and not CORRECTION.match(request.approved_message)):
        # A name can fill an outstanding task, but on its own specifies no operation.
        result = conversation_result("unclear", request.approved_message, path="rules", name=name)
    elif model_first and model:
        result = await recognize_with_model_first(request, model)
    else:
        result = await _recognize(request, model)
    # Never re-parse the complete message after merging clauses. An explicit
    # overview may have subsumed a metric from a different clause.
    if len(result.tasks) == 1 and result.tasks[0].intent == "academic_review":
        task = result.tasks[0]
        if not task.metric and not task.known_fields.get("academic_focus"):
            choice = request.session_snapshot.pending_choice
            if (choice and result.path == "session" and choice.student_name
                    and task.known_fields.get("student_name") == choice.student_name
                    and choice_label(request.approved_message) in {"学业", "学业情况", "成绩"}):
                task.metric = choice.academic_metric
    for task in result.tasks:
        task.query = describe_task(task, request.approved_message)
        if task.profile_view == "student_id" and not task.roster_scope:
            task.data_requirements = ["student_identity"]
    if result.clarification:
        result.clarification.pending = describe_question(result.clarification, result.tasks)
    if any(task.roster_scope == "previous" for task in result.tasks):
        if result.context_relation == "new_task":
            result.context_relation = "continuation"
        for task in result.tasks:
            task.source_turn_id = request.session_snapshot.source_turn_id
    if result.context_relation == "new_task":
        previous = request.session_snapshot.last_student_task
        if result.path == "session" and result.tasks:
            result.context_relation = "correction" if CORRECTION.match(request.approved_message) else "supplement"
        elif any(t.subject_ref for t in result.tasks):
            result.context_relation = ("topic_switch" if previous and any(
                t.subject_ref and t.intent != previous.intent for t in result.tasks
            ) else "continuation")
        for task in result.tasks:
            if task.subject_ref or task.resume_task_id:
                task.source_turn_id = request.session_snapshot.source_turn_id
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
    if result.rule_state == "complete" and result.clarification:
        result.rule_state = "ambiguous" if result.clarification.choice or not result.tasks else "partial"
    record_intent(
        routing_version=request.routing_version, rule_state=result.rule_state, issue=result.issue or "",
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
