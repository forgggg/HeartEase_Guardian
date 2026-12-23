"""Exercise the routing contract with isolated fixtures in development mode."""

from dataclasses import dataclass

from ..intent.models import IntentTask
from ..common.models import Citation, TurnContext


@dataclass(frozen=True)
class DemoStudent:
    ref: str
    name: str
    year: int
    group: str
    passed_credits: int
    missing_course: str | None
    career_direction: str
    city: str

    @property
    def label(self) -> str:
        return f"{self.name}（{self.year} 级，{self.group}）"


STUDENTS = (
    DemoStudent("preview-a", "张晨", 2022, "计科 1 班", 154, None, "Java 后端开发", "西安"),
    DemoStudent("preview-b", "张晨", 2023, "计科 2 班", 160, None, "软件测试", "西安"),
    DemoStudent("preview-c", "李欣悦", 2023, "计科 1 班", 157, "计算机网络", "数据分析", "西安"),
    DemoStudent("preview-d", "张晨", 2024, "计科 3 班", 111, "数据库原理", "数据工程", "咸阳"),
)
SCOPES = {
    "preview_teacher": frozenset({"preview-a", "preview-b", "preview-c"}),
    "preview_teacher_limited": frozenset({"preview-a"}),
}
MAJORS = frozenset({"计科", "计算机科学与技术"})
PLAN_CREDITS = {2022: 160, 2023: 158, 2024: 158}


@dataclass(frozen=True)
class DemoResult:
    text: str
    minimum_credits: int | None = None
    complete: bool = True
    protected_subject_refs: tuple[str, ...] = ()
    citations: tuple[Citation, ...] = ()


def resolve_demo_students(task: IntentTask, owner_id: str) -> tuple[DemoStudent, ...]:
    scope = SCOPES.get(owner_id, frozenset())
    name = task.known_fields.get("student_name")
    return tuple(student for student in STUDENTS if student.ref in scope and (
        student.name == name if name else student.ref == task.subject_ref
    ))


def demo_student_result(task: IntentTask, student: DemoStudent, minimum: int | None) -> DemoResult:
    prefix = f"{student.label} · "
    if task.intent == "student_lookup":
        return DemoResult(prefix + "计算机科学与技术专业，本科。")
    if task.intent == "policy_lookup":
        if minimum is None:
            return DemoResult(prefix + "问典暂无可核验的样例培养方案。", complete=False)
        return DemoResult(prefix + f"问典样例要求修满 {minimum} 学分并通过全部必修课。", minimum)
    if task.intent == "academic_review":
        courses = f"待通过的必修课为{student.missing_course}。" if student.missing_course else "样例未记录未通过的必修课。"
        facts = f"样例累计已修 {student.passed_credits} 学分，{courses}"
        if task.known_fields.get("academic_focus") == "graduation_gap":
            if minimum is None:
                return DemoResult(prefix + facts + "适用培养方案待核实，暂无法计算学分差额。", complete=False)
            remaining = max(0, minimum - student.passed_credits)
            gap = f"还差 {remaining} 学分。" if remaining else "已达到样例学分要求。"
            return DemoResult(prefix + f"样例要求修满 {minimum} 学分，当前已修 {student.passed_credits} 学分，{gap}{courses}")
        if task.known_fields.get("time_range") in {"本学期", "上学期"}:
            return DemoResult(prefix + "样例暂无分学期数据。" + facts, complete=False)
        return DemoResult(prefix + facts)
    if task.intent == "academic_risk":
        if task.known_fields.get("risk_type") in {
            "score_trend", "failure_streak", "required_failures", "required_gap", "retake_schedule", "combined",
        }:
            return DemoResult(prefix + "离线预览缺少本次研判所需的学期或补修资料。", complete=False)
        facts = f"样例已修 {student.passed_credits} 学分。"
        if minimum is None:
            return DemoResult(prefix + facts + "适用毕业条件待核实，暂无法研判。", complete=False)
        if student.missing_course or student.passed_credits < minimum:
            course = f"，{student.missing_course}尚待通过" if student.missing_course else ""
            return DemoResult(prefix + f"样例要求 {minimum} 学分，{facts.rstrip('。')}{course}。"
                              "存在延毕风险，建议核对补修安排与成绩认定时间。")
        return DemoResult(prefix + f"样例要求 {minimum} 学分，{facts.rstrip('。')}，已满足样例中的学分和必修课条件。")
    if task.intent != "career_advice":
        raise ValueError("此任务没有可用的演示答复")
    return DemoResult(prefix + f"样例求职意向为{student.city}的{student.career_direction}。"
                      f"建议整理一段与{student.career_direction}相关的项目经历，并据此筛选岗位。")


def demo_general_result(task: IntentTask, context: "TurnContext") -> DemoResult:
    if task.intent == "policy_lookup":
        fields = task.known_fields
        year = fields.get("enroll_year")
        minimum = PLAN_CREDITS.get(int(year)) if year and fields.get("major") in MAJORS else None
        if minimum is not None:
            return DemoResult(f"问典样例中的 {year} 级计科培养方案要求修满 {minimum} 学分并通过全部必修课。", minimum)
        return DemoResult("问典暂无该事项的可核验材料。", complete=False)
    if task.intent == "rewrite_reply":
        # The preview performs a formatting-only rewrite of the visible approved text.
        for entry in reversed(context.history):
            if entry.reply and entry.reply.message_id == task.known_fields.get("reply_message_id"):
                if entry.profile_view in {"roster", "roster_names", "directory", "student_id"}:
                    return DemoResult("学生名单仅在辅导员工作台展示，未生成转发草稿。", complete=False)
                if entry.profile_view in {"phone", "email", "contacts"}:
                    return DemoResult("联系方式仅在辅导员工作台展示，未生成转发草稿。", complete=False)
                return DemoResult(
                    "同学您好，以下信息供您参考。\n" + entry.reply.text,
                    protected_subject_refs=tuple(entry.protected_subject_refs),
                    citations=tuple(entry.reply.citations),
                )
    raise ValueError("此任务没有可用的演示答复")
