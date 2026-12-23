"""Project only the authorized term overview. Never infer facts outside its scope."""
import re
from decimal import Decimal

from ..intent.models import IntentTask
from .harness import AcademicOverview

SCORE_TARGET = re.compile(r"均分\s*(?:距离|距|离|达到)\s*(\d{1,3}(?:\.\d{1,2})?)\s*分")
ATTENDANCE = re.compile(r"缺勤|出勤|考勤|全勤|缺课|没缺|没.{0,3}缺过|迟到|请假")
COURSES = re.compile(r"挂科|通过|及格|没过|没拿到学分|不合格")


def term_key(term: str) -> str:
    """Use the same calendar codes as the academic Excel adapter."""
    value = term.strip().lower()
    return re.sub(r"^(\d{4})-(spring|autumn)$",
                  lambda m: f"{m[1]}-{1 if m[2] == 'spring' else 2}", value)


def unavailable_period(data: AcademicOverview, task: IntentTask, question: str) -> str | None:
    period = task.known_fields.get("time_range")
    # The clause binding takes precedence over words in a correction or a
    # sibling task. Never substitute a default record for a historical term.
    if period == "上学期" and not data.requested_term:
        return period
    if (re.search(r"上(?:个|一)?学期", question)
            and period != "上学期" and not (period == "本学期" and re.search("本学期|这(?:个|一)?学期", question))):
        return "上学期" if "本学期" not in question else "所问时段"
    if (not data.period_matches
            or (data.requested_term and term_key(data.requested_term) != term_key(data.term))
            or (period and period not in {"本学期", "上学期"})
            or re.search("在校期间|整个大学|历年|所有学期", question)):
        return period or "所问时段"
    if not data.term or data.term == "unknown":
        return period or "所问时段"
    return None


def asks_whole_study_period(question: str) -> bool:
    return bool(re.search("在校期间|大学期间", question) and
                re.search("表现|总体|整体|概况|学业情况|学习情况|学得怎么样", question) and
                not re.search("只查|只看|仅查|只要|仅要|单科|毕业|排名|上学期|本学期|这学期", question))


def period_notice(data: AcademicOverview, period: str, question: str) -> str:
    """Describe the scope of this retrieval without inferring what exists elsewhere."""
    if not data.term or data.term == "unknown":
        return f"现有汇总未标明学期，无法据此评价{period}的学习情况。请核对成绩单上的学期。"
    updated = f"（更新于 {data.data_as_of[:10]}）" if data.data_as_of else ""
    if (period == "上学期" and data.period_matches
            and (not data.requested_term or term_key(data.term) == term_key(data.requested_term))):
        return "暂时无法核实这份成绩单是否对应上学期，无法据此评价上学期的成绩。请核对成绩单的学期。"
    if period in {"上学期", "本学期"}:
        return (f"本次未查到{period}的成绩单。学海返回的是 {data.term} 学期的汇总{updated}，"
                f"与所查学期不匹配，无法据此评价{period}的成绩。"
                f"建议调取{period}的成绩单，再核对课程均分、绩点和未通过课程。")
    # A dated term can contribute to a whole-study overview. It cannot stand in for a
    # different term, establish a trend, or supply a cumulative average.
    if (period in {"在校期间", "大学期间"} and asks_whole_study_period(question)
            and data.period_matches and (not data.requested_term or term_key(data.term) == term_key(data.requested_term))):
        facts = []
        if data.average_score is not None:
            facts.append(f"课程平均分 {data.average_score:g} 分")
        if data.gpa is not None:
            facts.append(f"绩点 {data.gpa:g}")
        if data.earned_credits is not None and data.expected_credits is not None:
            facts.append(f"已获 {data.earned_credits:g} 学分，应获 {data.expected_credits:g} 学分")
        if facts:
            note = "该学期缺少考勤记录，无法判断出勤情况。" if attendance_unavailable(data) else ""
            return (f"目前只能说明 {data.term} 学期的表现，无法据此评价整个在校期间的学习情况。"
                    f"学海该学期汇总{updated}显示，{'，'.join(facts)}。{note}"
                    "要了解整体表现和变化趋势，还需核对其他学期的成绩单及学分记录。")
    return f"本次仅查到 {data.term} 学期的汇总{updated}，无法据此评价{period}的学习情况。请核对对应时段的成绩单。"


def attendance_unavailable(data: AcademicOverview) -> bool:
    return data.absence_count is None or any(
        key == "attendance" or "考勤" in key for key in data.missing_fields
    )


def attendance_facts(data: AcademicOverview) -> str:
    if attendance_unavailable(data):
        return ""
    return "，".join(
        f"{label} {count} 次" for label, count in (
            ("缺勤", data.absence_count), ("迟到", data.late_count), ("请假", data.leave_count),
        ) if count is not None
    )


def exam_facts(data: AcademicOverview) -> str:
    return "，".join(
        f"英语{level}级 {score} 分" for level, score in (("四", data.cet4), ("六", data.cet6)) if score
    )


def course_lines(data: AcademicOverview) -> list[str]:
    lines = []
    for course in data.courses:
        score = f"{course.score:g} 分" if course.score is not None else "成绩待核实"
        credits = f" · {course.credits:g} 学分" if course.credits is not None else ""
        status = {False: " · 未通过", None: " · 通过情况待核实", True: ""}[course.passed]
        lines.append(f"{course.course_name}　{score}{credits}{status}")
    return lines


def single_metric(
    data: AcademicOverview, task: IntentTask, question: str, fields: str,
) -> tuple[str, bool] | None:
    """Only project the selected metric. A missing count must not be interpreted as zero."""
    metric = re.sub(r"^(?:(?:上学期|下学期|本学期|这(?:个|一)?学期|学期)的?)?(?:各自的|分别的)?", "", fields)
    if re.fullmatch(r"有?缺勤(?:次数|记录|情况)?", metric):
        value = None if attendance_unavailable(data) else data.absence_count
        fact = f"缺勤 {value} 次。" if value is not None else "考勤数据未提供，不能记为零缺勤。"
    elif re.fullmatch(r"(?:课程均分|课程平均分|均分|平均分)(?:和学期标识)?", metric):
        value = data.average_score
        fact = f"样例课程平均分 {value:g}。" if value is not None else "未提供课程平均分。"
    elif metric == "已获学分":
        value = data.earned_credits
        fact = f"记录中已获学分 {value:g}。" if value is not None else "未提供已获学分。"
    elif metric == "绩点":
        value = data.gpa
        fact = f"绩点 {value:g}。" if value is not None else "当前记录没有绩点。"
    else:
        return None
    if period := unavailable_period(data, task, question):
        return f"缺少{period}的可核验记录，无法确认该项数据。", True
    return f"数据学期 {data.term}，{fact}", value is None


def academic_facts(data: AcademicOverview, task: IntentTask, question: str) -> tuple[list[str], bool, tuple[str, ...]]:
    """Return the full facts, whether sources are incomplete, and safe choices for the short answer."""
    if period := unavailable_period(data, task, question):
        # No other term's numbers in the answer, the model evidence, or a second student's section.
        notice = period_notice(data, period, question)
        return [notice], True, (notice,)
    missing = set(data.missing_fields)
    details: list[str] = []
    focus: list[str] = []

    def add(text: str, relevant: bool = False) -> None:
        details.append(text)
        if relevant:
            focus.append(text)

    if data.average_score is not None:
        add(f"样例课程平均分 {data.average_score:g}。", bool(re.search("成绩|均分", question)))
        if "哪个学期" in question:
            add(f"这份记录的学期为 {data.term}。", True)
        target = SCORE_TARGET.search(question)
        if target:
            delta = Decimal(target[1]) - Decimal(str(data.average_score))
            if delta > 0:
                add(f"课程平均分距 {target[1]} 分还差 {delta:f} 分。", True)
            elif delta < 0:
                add(f"课程平均分高于 {target[1]} 分 {-delta:f} 分。", True)
            else:
                add(f"课程平均分正好是 {target[1]} 分。", True)
    elif re.search("成绩|均分", question):
        add("当前记录没有课程平均分。", True)
    if data.gpa is not None:
        add(f"绩点 {data.gpa:g}。", "绩点" in question)
    elif "绩点" in question:
        add("当前记录没有绩点。", True)

    earned, expected = data.earned_credits, data.expected_credits
    if earned is not None and expected is not None:
        credits = f"记录中已获学分 {earned:g}，对应应获学分 {expected:g}"
        if "学分" in question:
            gap = Decimal(str(expected)) - Decimal(str(earned))
            credits += f"，该学期还差 {gap:f} 学分" if gap > 0 else "，该学期没有学分缺口"
        add(credits + "。", "学分" in question)
    elif earned is not None:
        add(f"记录中已获学分 {earned:g}，应获学分待核实。", "学分" in question)
    elif "学分" in question:
        add("缺少已获学分，无法计算学分差额。", True)
    graduation = task.known_fields.get("academic_focus") == "graduation_gap" or bool(
        re.search("毕业学分|累计学分|毕业要求", question)
    )
    if graduation:
        add("仅凭学期学分无法判断毕业资格。请核对累计有效学分和适用培养方案。", True)
    overview = bool(re.search("学习情况|学业情况|学业表现|学习表现|学业概况|学习成绩|成绩单", question))
    rank_requested = bool(re.search("排名|名次|排第", question))
    scoped_rank = rank_requested and bool(re.search("班级|班里|全班|专业|学院|年级|全校", question))
    if data.rank and (overview or rank_requested):
        add(f"排名记录 {data.rank}，未标明排名范围。", rank_requested)
    elif rank_requested:
        add("这份学业汇总没有班级排名，不能根据个人均分推算名次。", True)
    if (overview or re.search("四级|六级|四六级", question)) and (exams := exam_facts(data)):
        add(exams + "。")
    individual_scores = bool(re.search("单科|某门|每门|各门|逐科|各科|成绩单|课程成绩", question))
    if individual_scores and not data.courses:
        add("这份汇总没有逐门课程的成绩，课程平均分不能当作单科分数。请查课程成绩明细。", True)

    attendance_asked = bool(ATTENDANCE.search(question))
    attendance_missing = attendance_unavailable(data)
    if attendance_missing:
        if attendance_asked:
            add("考勤数据未提供，不能记为零缺勤。请核对该学期的原始考勤记录。", True)
        else:
            add("考勤数据未提供。")
    else:
        attendance = attendance_facts(data) if overview or attendance_asked else f"缺勤 {data.absence_count} 次"
        add(attendance + "。", attendance_asked)
    courses_unknown = data.failed_courses is None or bool({"course_pass_status", "courses"} & missing)
    if data.failed_courses:
        names = data.failed_courses[:12]
        suffix = f"等 {len(data.failed_courses)} 门" if len(data.failed_courses) > len(names) else ""
        add("已确认未通过的课程为" + "、".join(names) + suffix + "。", bool(COURSES.search(question)))
    elif not courses_unknown:
        add("该批记录未发现未通过课程。", bool(COURSES.search(question)))
    if courses_unknown:
        add("部分课程的通过情况待核实。" if data.failed_courses else "课程通过情况待核实。", True)
    if data.courses and (overview or individual_scores) and not re.search("简短|一句|小结|两行|2行", question):
        add(f"\n课程成绩 · {len(data.courses)} 门\n" + "\n".join(course_lines(data)) + "\n")

    if data.data_as_of:
        add(f"资料日期 {data.data_as_of[:10]}。", bool(re.search("日期|更新|哪天", question)))
    elif re.search("日期|更新|哪天", question):
        add("该记录没有标明更新日期。", True)
    if not details:
        add("暂无可核实的学业指标。")
    incomplete = bool(missing or attendance_missing or courses_unknown
                      or graduation or (rank_requested and not data.rank) or scoped_rank
                      or (individual_scores and (not data.courses or any(c.score is None for c in data.courses)))
                      or (data.gpa is None and "绩点" in question)
                      or (data.average_score is None and re.search("成绩|均分", question))
                      or ((earned is None or expected is None) and "学分" in question))
    return details, incomplete, tuple(focus or details)


def academic_brief(
    data: AcademicOverview, task: IntentTask, question: str, details: list[str], focus: tuple[str, ...],
) -> str | None:
    """Format focused, single-student answers without repeating the roster or unrelated fields."""
    if not focus:
        return None
    if period := unavailable_period(data, task, question):
        return period_notice(data, period, question)
    if re.search(r"两行|2\s*行", question) and len(focus) == 2:
        return f"{data.term} 学期 · " + "\n".join(s.removeprefix("记录中") for s in focus)
    if not re.search(r"一句|写句|学期小结|简短小结", question):
        return None
    selected = focus
    if "小结" in question:
        selected = tuple(s for s in details if not s.startswith("资料日期") or re.search("日期|更新|哪天", question))
    if not selected:
        return None
    text = "，".join(s.removeprefix("样例").removeprefix("记录中").removesuffix("。") for s in selected)
    return f"{data.term} 学期，{text}。"
