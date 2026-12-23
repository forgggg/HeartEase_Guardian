"""Predeclare expected outcomes from design §4.2–4.3 without importing the system."""

from . import save

L, M, H, U = "low", "medium", "high", "unknown"
# Change in mean relative to last term, change in last term, failure counts, attendance.
# Each tuple is an independently specified expectation, not a call to the grading code.
TERM = [
    ("均分持平", L, {}),
    ("均分回升", L, dict(delta=3)),
    ("下降9.99分", L, dict(delta=-9.99)),
    ("单次回落且缺勤4次", L, dict(delta=-4, absence=4)),
    ("前期下降后持平", L, dict(prior_delta=-2)),
    ("上期挂科本期全过", L, dict(previous=1)),
    ("只有一次可比的小幅下降", L, dict(delta=-2, history=1)),
    ("上上期挂科、最近两期全过", L, dict(older=1)),
    ("两期下降后回升", L, dict(prior_delta=-4, delta=1, absence=3)),
    ("缺勤4次且降幅不到阈值", L, dict(delta=-9.9, absence=4)),
    ("下降正好10分", M, dict(delta=-10)),
    ("下降10.01分", M, dict(delta=-10.01)),
    ("连续两次小幅下降", M, dict(delta=-0.01, prior_delta=-0.01)),
    ("选修未通过1门", M, dict(failed=1)),
    ("核心课未标必修", M, dict(failed=1, kind="core")),
    ("中间无挂科", M, dict(failed=1, older=1)),
    ("本期挂科，上期缺档", M, dict(failed=1, skip=True)),
    ("下降10分，缺勤待查", M, dict(delta=-10, absence=None)),
    ("缺勤5次", H, dict(absence=5)),
    ("缺勤6次且均分下降", H, dict(absence=6, delta=-10)),
    ("未通过2门", H, dict(failed=2)),
    ("未通过3门", H, dict(failed=3)),
    ("必修课未通过", H, dict(failed=1, kind="必修课")),
    ("连续两期挂科", H, dict(failed=1, previous=1)),
    ("连续三期挂科", H, dict(failed=1, previous=1, older=1)),
    ("已挂2门，另1门待录入", H, dict(failed=2, pending=True)),
    ("缺勤5次且成绩未出", H, dict(absence=5, missing_score=True)),
    ("仅有本期记录", U, dict(history=0)),
    ("缺勤未知", U, dict(absence=None)),
    ("上期缺档不可跨期比较", U, dict(skip=True, prior_delta=-12)),
    ("本期有缺分", U, dict(missing_score=True)),
    ("通过状态待查", U, dict(pending=True)),
    ("重考记录未定稿", U, dict(failed=2, repeat=True)),
    ("实际学期不符", U, dict(failed=2, different_term=True)),
    ("制度缺失", U, dict(failed=2, missing_policy=True)),
]
PLANS = [
    ("080901", 2022, 160, 128),
    ("080901", 2023, 164, 130),
    ("080901", 2024, 162, 126),
    ("080902", 2022, 158, 122),
]
# Gaps (total and required), situation, and expected level.
GRAD = [
    ("只差总学分", 1, 0, "empty", M),
    ("只差必修学分", 0, 2, "empty", M),
    ("两项均有缺口", 6, 2, "empty", M),
    ("认定早一天", 2, 2, "early", M),
    ("认定与审核同日", 2, 2, "same", M),
    ("报名截止当天", 2, 2, "last", M),
    ("排期矛盾、已知学分差额", 2, 2, "contradict", M),
    ("缺认定日、学分未满", 2, 2, "uncertain", M),
    ("本轮未开课", 0, 2, "closed", H),
    ("错过报名一天", 2, 2, "missed", H),
    ("审核后才开报", 2, 2, "late_open", H),
    ("审核后才考核", 2, 2, "late_exam", H),
    ("认定晚一天", 2, 2, "late", H),
    ("达到学分线、答辩未知", 0, 0, "empty", U),
    ("缺累计修读进度", 0, 0, "absent", U),
    ("无法核实方案", 4, 2, "unverified", U),
]
JOINT = [
    ("同日取较高学期风险", 19, 4, True, H),
    ("同日取较高延毕风险", 1, 13, True, H),
    ("同日两项中风险", 11, 4, True, M),
    ("跨日不能合并定级", 21, 9, False, U),
    ("缺进度不可合并", 1, 15, True, U),
]


def dataset():
    cases = []
    for i, (major, cohort, minimum, required) in enumerate(PLANS):
        term, grad = [], []
        for j, (name, level, settings) in enumerate(TERM, 1):
            term.append(
                dict(
                    id=f"T{j:02}-{i + 1}",
                    group="学期",
                    name=name,
                    expected=level,
                    base=73 + i,
                    period=["2026-2", "2026-spring", "2025-2", "2025-spring"][i],
                    **settings,
                )
            )
        for j, (name, gap, req_gap, scene, level) in enumerate(GRAD, 1):
            grad.append(
                dict(
                    id=f"G{j:02}-{i + 1}",
                    group="延毕",
                    name=name,
                    expected=level,
                    major=major,
                    cohort=cohort,
                    earned=minimum - gap,
                    required_earned=required - req_gap,
                    scene=scene,
                )
            )
        cases.extend(term + grad)
        for j, (name, t, g, aligned, level) in enumerate(JOINT, 1):
            cases.append(
                dict(
                    id=f"J{j:02}-{i + 1}",
                    group="综合",
                    name=name,
                    expected=level,
                    term=term[t - 1]["id"],
                    grad=grad[g - 1]["id"],
                    aligned=aligned,
                )
            )
    return cases


if __name__ == "__main__":
    cases = dataset()
    save("risk-cases.json", cases)
    print(len(cases))
