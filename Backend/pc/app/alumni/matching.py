"""鹏程模块1 · 4.1：历届学生相似匹配打分（确定性、可溯源）。

本次新增文件。当前学生画像复用 app.data.source.profile()（既有模块2的
学生数据源），历届学生取自本包 store —— 两个模块在此互相调用。

打分规则固定为 5 个分项（专业相关 / 经历标签重合 / 绩点接近 / 证书重合 /
地域意向），每项都给出依据 evidence，结果按总分降序、可复现；
供 4.1 生成“岗位方向建议 + 可溯源相似案例”，后续 LLM 润色只读本结果。
"""

from __future__ import annotations

import re

from ..models import StudentProfile
from . import store
from .models import AlumniMatch, AlumniProfile, Destination, MatchDimension

# 城市 → 省份 → 区域；区域归属固定，保证打分可复现
CITY_PROVINCE = {
    "西安": "陕西", "宝鸡": "陕西", "咸阳": "陕西",
    "成都": "四川", "重庆": "重庆",
    "郑州": "河南", "武汉": "湖北", "长沙": "湖南",
    "北京": "北京", "天津": "天津", "石家庄": "河北", "太原": "山西",
    "上海": "上海", "南京": "江苏", "杭州": "浙江", "合肥": "安徽",
    "深圳": "广东", "广州": "广东", "南宁": "广西", "海口": "海南",
}
REGION_PROVINCE = {
    "陕西": "西北", "甘肃": "西北", "宁夏": "西北", "青海": "西北", "新疆": "西北",
    "四川": "西南", "重庆": "西南", "云南": "西南", "贵州": "西南", "西藏": "西南",
    "河南": "华中", "湖北": "华中", "湖南": "华中",
    "北京": "华北", "天津": "华北", "河北": "华北", "山西": "华北", "内蒙古": "华北",
    "上海": "华东", "江苏": "华东", "浙江": "华东", "安徽": "华东",
    "福建": "华东", "江西": "华东", "山东": "华东",
    "广东": "华南", "广西": "华南", "海南": "华南",
    "辽宁": "东北", "吉林": "东北", "黑龙江": "东北",
}
REGIONS = set(REGION_PROVINCE.values())

WEIGHTS = {
    "专业相关": 25,
    "经历标签重合": 30,
    "绩点接近": 15,
    "证书重合": 15,
    "地域意向": 15,
}


def _norm_cert(value: str) -> str:
    """统一英语等级证书的名称，保留四级与六级的区别。"""
    value = value.strip()
    match = re.fullmatch(r"(?:CET[\s-]*([46])|(?:大学英语)?([四六])级)(?:\s+\d{2,3})?", value, re.I)
    if match:
        return "大学英语四级" if (match[1] or match[2]) in {"4", "四"} else "大学英语六级"
    return value.casefold()


def region_of(place: str) -> str:
    if not place:
        return ""
    place = place.strip()
    if place in REGIONS:
        return place
    for city, province in CITY_PROVINCE.items():
        if city in place:
            return REGION_PROVINCE[province]
    for province, region in REGION_PROVINCE.items():
        if province in place:
            return region
    return ""


def _student_features(student: StudentProfile, vocab: set[str]) -> set[str]:
    """学生侧特征：方向 + 技能 + 项目/实习文本中出现的标签词。"""
    text = " ".join(
        [student.major_direction, student.job_category]
        + [p.title for p in student.projects + student.internships]
        + [b.text for p in student.projects + student.internships for b in p.bullets]
    )
    feats = {t for t in vocab if t in text}
    feats |= {s for s in student.skills if s}
    if student.major_direction:
        feats.add(student.major_direction)
    return {f for f in feats if f}


def _primary_destination(a: AlumniProfile) -> Destination | None:
    if not a.destinations:
        return None
    order = {"就业": 0, "升学": 1, "实习": 2}
    return sorted(a.destinations, key=lambda d: order.get(d.type, 9))[0]


def _dim_major(student: StudentProfile, a: AlumniProfile) -> MatchDimension:
    if a.major and a.major == student.major:
        return MatchDimension(
            name="专业相关", score=25, weight=25, evidence=f"专业相同：{a.major}"
        )
    direction = student.major_direction or student.job_category
    direction_pool = set(a.tags) | {d.position for d in a.destinations}
    if direction and any(
        direction in item or item in direction for item in direction_pool
    ):
        return MatchDimension(
            name="专业相关",
            score=12,
            weight=25,
            evidence=f"专业不同（{a.major}），但方向相关：{direction}",
        )
    return MatchDimension(
        name="专业相关", score=0, weight=25, evidence=f"专业不同：{a.major}"
    )


def _dim_tags(
    student: StudentProfile, a: AlumniProfile, vocab: set[str]
) -> MatchDimension:
    student_feats = _student_features(student, vocab)
    alumni_feats = {t for t in a.tags if t} | {s for s in a.skills if s}
    shared = sorted(student_feats & alumni_feats)
    score = min(30, round(30 * len(shared) / max(1, len(alumni_feats))))
    evidence = (
        f"共同标签：{'、'.join(shared[:6])}（{len(shared)}/{len(alumni_feats)}）"
        if shared
        else "无重合标签"
    )
    return MatchDimension(name="经历标签重合", score=score, weight=30, evidence=evidence)


def _dim_gpa(student: StudentProfile, a: AlumniProfile) -> MatchDimension:
    if student.gpa is None or a.gpa is None:
        return MatchDimension(name="绩点接近", score=0, weight=15, evidence="绩点缺失，不计分")
    diff = abs(student.gpa - a.gpa)
    if diff <= 0.15:
        score = 15
    elif diff <= 0.30:
        score = 9
    elif diff <= 0.50:
        score = 4
    else:
        score = 0
    return MatchDimension(
        name="绩点接近",
        score=score,
        weight=15,
        evidence=f"绩点 {student.gpa} 与 {a.gpa} 相差 {diff:.2f}",
    )


def _dim_cert(student: StudentProfile, a: AlumniProfile) -> MatchDimension:
    student_certs = {_norm_cert(c) for c in student.certificates if c}
    alumni_certs = {_norm_cert(c) for c in a.certificates if c}
    shared = sorted(student_certs & alumni_certs)
    score = round(15 * len(shared) / max(1, len(alumni_certs)))
    evidence = (
        f"共同证书：{'、'.join(shared[:6])}（{len(shared)}/{len(alumni_certs)}）"
        if shared
        else "无重合证书"
    )
    return MatchDimension(name="证书重合", score=score, weight=15, evidence=evidence)


def _dim_region(
    student: StudentProfile, a: AlumniProfile, preferred_cities: list[str] | None,
) -> MatchDimension:
    if preferred_cities is not None:
        preferred_regions = {region_of(city) for city in preferred_cities} - {""}
        destination_cities = sorted({d.city for d in a.destinations if d.city} or ({a.city} - {""}))
        matching_cities = [city for city in destination_cities if region_of(city) in preferred_regions]
        if matching_cities:
            return MatchDimension(
                name="地域意向", score=15, weight=15,
                evidence=f"求职意向与案例去向同区域：{'、'.join(matching_cities)}",
            )
        evidence = "求职城市或案例去向待确认" if not preferred_regions or not destination_cities else "求职城市与案例去向不同区域"
        return MatchDimension(name="地域意向", score=0, weight=15, evidence=evidence)

    student_region = region_of(student.hometown)
    alumni_city = a.city or next((d.city for d in a.destinations if d.city), "")
    alumni_region = region_of(alumni_city)
    if a.region_intent in REGIONS:
        alumni_region = alumni_region or a.region_intent

    if student_region and alumni_region and student_region == alumni_region:
        return MatchDimension(
            name="地域意向",
            score=15,
            weight=15,
            evidence=f"生源地 {student.hometown} 与去向 {alumni_city} 同属{alumni_region}",
        )
    if not student_region or not alumni_region:
        return MatchDimension(name="地域意向", score=0, weight=15, evidence="地域信息缺失，不计分")
    return MatchDimension(
        name="地域意向",
        score=0,
        weight=15,
        evidence=f"生源地（{student_region}）与去向（{alumni_region}）不同",
    )


def score_pair(
    student: StudentProfile, a: AlumniProfile, vocab: set[str],
    preferred_cities: list[str] | None = None,
) -> AlumniMatch:
    dimensions = [
        _dim_major(student, a),
        _dim_tags(student, a, vocab),
        _dim_gpa(student, a),
        _dim_cert(student, a),
        _dim_region(student, a, preferred_cities),
    ]
    total = sum(d.score for d in dimensions)

    dest = _primary_destination(a)
    if dest:
        verb = {"就业": "就业于", "升学": "升学至", "实习": "实习于"}[dest.type]
        dest_text = f"{verb}{dest.organization}（{dest.position or dest.city}）"
    else:
        dest_text = "去向待维护"
    summary = f"{a.name}（{a.grad_year}届，{dest_text}）与{student.name}经历相近"

    return AlumniMatch(alumni=a, score=total, dimensions=dimensions, summary=summary)


def similar_students(
    student: StudentProfile, top_n: int | None = 5, *,
    preferred_cities: list[str] | None = None,
) -> list[AlumniMatch]:
    """与当前学生比对全部历届学生，返回按匹配度降序的相似案例。"""
    profiles = store.all_items()
    vocab = {t for a in profiles for t in a.tags} | {
        s for a in profiles for s in a.skills
    }
    matches = [score_pair(student, a, vocab, preferred_cities) for a in profiles]
    matches.sort(
        key=lambda m: (m.score, m.alumni.grad_year, m.alumni.id), reverse=True
    )
    return matches[:top_n]
