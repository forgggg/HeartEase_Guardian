"""Prove that an entire list request is expressible by the directory.

Only the model chooses the proposed operation. The directory has no predicate
executor, so any residue outside ownership, projection and presentation stops
the read. No user text is added to a persisted task or to a diagnostic event.
"""
import re

from ..campus_queries import CONTACT_LABEL
from .diagnostics import Failure, Rejected
from .models import OutputField

_OWNER = re.compile(
    r"(?:我|本人|自己)(?:的|目前|现在|都|正在|在|所|这边|日常)*"
    r"(?:名下|手下|手底下|手头|负责|带班?|管|领|照看|指导|管理|分管|辅导|跟进|班|接手|辖|这儿|这里|"
    r"这边|学生|同学|班级)|(?:归|分到|划给|分配给|划归)我"
)
_PREVIOUS = re.compile(
    r"他们|她们|这些|那些|上述|刚才|刚刚|上面|上一轮|前面|[这那](?:一?(?:批|群|拨|组)|几位)"
    r"|名单里|名单中|你列|对应的学号"
)
_NAMES = re.compile(r"姓名|名字|人名|叫什么|点名")


def contact_fields(text: str) -> tuple[OutputField, ...]:
    """Only literal field labels can support a projection. Never infer a second column."""
    labels = {m.lastgroup for m in CONTACT_LABEL.finditer(text)}
    return tuple(field for field in ("phone", "email") if field in labels or "both" in labels)


def check_contact_fields(text: str, outputs: tuple[OutputField, ...]) -> str:
    fields = contact_fields(text)
    if fields != outputs or re.search(r"姓名|名字|班级|学号|学生编号|或者|还是|仅限|只要其中", text):
        raise Rejected(Failure.FIELD, "联系方式与原文未逐项对应")
    # Preserve a boundary. Deleting a label must never join unrelated words into an owner.
    return CONTACT_LABEL.sub("，", text)


class MissingGroup(Rejected):
    """The whole projection is verified, but no live group can be bound."""

    def __init__(self) -> None:
        super().__init__(Failure.SUBJECT, "缺少已核验的上一批学生")


def own_scope_reply(text: str) -> bool:
    """A scope fragment alone can fill a slot. A new field, filter or task cannot."""
    return bool(re.fullmatch(
        r"(?:就|是|指|只看|查|查询|查看|看|只查|就是|请查|请查看|我指的是)?"
        r"(?:我|本人|自己)(?:自己|所|目前|现在)*(?:带|负责|管理|分管|指导|辅导|名下)的?"
        r"(?:所有|全部)?(?:学生|同学)?(?:就好|就行|吧)?", text,
    ))


def contact_selection(text: str) -> tuple[OutputField, ...]:
    """Explicit field-only reply to a server-issued group question."""
    value = text.strip(" 。，,？！?!")
    value = re.sub(r"^(?:只|就|请|看|查|要|显示|查询|查看)+", "", value)
    value = re.sub(r"(?:就好|就行|即可|吧)$", "", value)
    return contact_fields(value) if CONTACT_LABEL.fullmatch(value) else ()


def unscoped_contacts(text: str) -> tuple[OutputField, ...]:
    """A request for all students does not identify the counselor's scope."""
    value = text.strip(" 。，,？！?!")
    match = re.fullmatch(r"(?:请|帮我|给我|查|查询|查看|列出)*(?:所有|全部)(?:学生|同学)的?(.+?)(?:呢|吗)?", value)
    return contact_selection(match[1]) if match else ()


def group_contact_request(text: str) -> bool:
    """A guard against fallback to an unrelated read, never a grant."""
    return bool(CONTACT_LABEL.search(text) and (_OWNER.search(text) or _PREVIOUS.search(text)
                                               or re.search(r"(?:所有|全部)(?:学生|同学)", text)))


def previous_contact_choice(text: str) -> bool:
    """Two alternatives are not a request for both columns."""
    value = text.strip(" 。，,？！?!")
    parts = re.split("还是|或者|或", value)
    if len(parts) != 2 or {contact_fields(p) for p in parts} != {("phone",), ("email",)}:
        return False
    try:
        plain = check_contact_fields("和".join(parts), ("phone", "email"))
        check_list(plain, "contacts", previous=True)
    except Rejected:
        return False
    return True


# Scan once, longest tokens first. Unknown words are not whitespace. In particular,
# neither 的 nor a possessive pronoun can consume the predicate that precedes it.
_WORDS = (
    "长风 烦请 麻烦 劳驾 能否 能不能 可不可以 可以 能 请问 请 你 帮忙 帮我 给我 让我 帮 我想 我需要 我希望 "
    "查询 查查 查看 调出 展示 显示 提供 查 看看 看下 看一下 看 瞧瞧 过一眼 核实 核一核 核对 对一下 "
    "梳理 汇总 整理 拉个 开个 列出来 列出 列一下 列明 列一列 列个 列 补在后头 告诉我 报一下 报 点一下名 "
    "逐个 逐一 各自 分别 对应 每个人 每位 每名 都 全部 所有 目前 现在 日常 正在 在 所想 所 想要 想知道 想 要 "
    "名下 手底下 手下 手头 这边 这里 这儿 管理 管辖 管 照看 负责 带班 带 领 指导 分管 辅导 跟进 接手 辖 "
    "分配给 分到 划给 划归 归 本人 自己 我 就 仅 只 也 的 给个 给 把 将 而言 接 "
    "名单里 名单中 上一轮 刚才 上面 前面 上述 他们 她们 这几位 这 那 一批 批 群 组 拨 些 位 名 "
    "学生 同学 孩子 学员 学子 同窗 班上 班里 班 人 花名册 名册 名单 列表 单子 学号 学生编号 姓名 名字 人名 班级 "
    "哪几位 哪些 有谁 谁 叫什么 什么 几号 一栏 来 一下 下 有 是 和 及 与 就好 即可 别的不用 "
    "呢 呀 吗 呗 吧 谢谢 ， , 、"
    " 再 还 接着 继续 那么 方便 烦劳 有劳 想看 想查 想了解 给出 告知"
    " 展开 列示 列下 看一看 补充 补上 说说 说一下 给一下"
    " 刚刚 那些 那几位 各位 同一批 上一批 刚列的 你列出的 里面 中"
    " 分别为 各是 都是 对应的 跟 还有 一览 一览表"
)
_TOKEN = re.compile(
    # Classifiers for a whole group or a copy of a list, never a person count.
    r"(?:同学|学生|学员|孩子)们|[这那]一?(?:批|群|拨|组)|一份(?=[^，,]*(?:名单|名册|列表))|"
    + "|".join(sorted(_WORDS.split(), key=len, reverse=True))
)


def _covered(text: str) -> bool:
    pos = 0
    while pos < len(text):
        token = _TOKEN.match(text, pos)
        if not token:
            return False
        pos = token.end()
    return True


def standalone_group_field(text: str) -> bool:
    """Bound the inference unit, without choosing a task, group or permission.

    A conjunction inside a field list or a leading courtesy isn't an independent
    task. A genuine second domain, filter or session operation is not covered.
    """
    value = re.sub(r"\s+", "", text).strip("。！？?!，,")
    if len(value) > 100 or not (_OWNER.search(value) or _PREVIOUS.search(value)):
        return False
    remaining, count = CONTACT_LABEL.subn("，", value)
    return bool((count or re.search(r"学号|学生编号", value)) and _covered(remaining))


def unresolved_list(text: str) -> bool:
    value = text.strip(" 。！？!?")
    return bool(group_contact_request(value) or (
        _OWNER.search(value) and re.search(r"名单|名册|列|哪些|都有谁|同学|学生|学员", value)
        and not _covered(value)
    ))


def check_list(text: str, view: str, *, previous: bool, semantic: bool = True) -> None:
    if previous:
        if not _PREVIOUS.search(text) or _OWNER.search(text):
            raise Rejected(Failure.SUBJECT, "缺少上一批学生的指代")
    elif not _OWNER.search(text) or re.search("他们|她们|上一轮|前面那|刚才那|上述|上面列", text):
        raise Rejected(Failure.SUBJECT, "无法确认本人带班范围")
    if not _covered(text):
        raise Rejected(Failure.DOMAIN, "名单存在未覆盖的条件或操作")
    names = bool(_NAMES.search(text))
    if view == "roster_names" and (not names or "班级" in text):
        raise Rejected(Failure.FIELD, "姓名字段不符合原文")
    if view == "roster" and names and "班级" not in text:
        raise Rejected(Failure.FIELD, "仅要求姓名时不能添加班级")
    if view == "roster" and not names and re.search(r"班级(?:是|呢|有哪些|是什么|$)", text):
        raise Rejected(Failure.FIELD, "班级查询不能附加学生名单")
    # In V2 the model supplies the operation. Require a bounded group and account
    # for every qualifier, without asking the user to repeat a particular list verb.
    if view == "roster" and not semantic and not re.search("名册|名单|列表|谁|哪|列|汇总|梳理|姓名|名字|看看", text):
        raise Rejected(Failure.DOMAIN, "没有列出学生的依据")
