import re

from app.core.exam_subjects import EXAM_PURPOSES

PURPOSE_PATTERNS = {
    "课程学习": r"课程(?!考试)|上课|课堂|教材|课内|课后作业",
    "考试备考": r"考试|备考|应试|考研|考证|期末|考级|刷题|真题|复习考点",
    "项目实践": r"项目|实战|实训|毕设|毕业设计|动手实践|动手做|上机实践",
    "工具查阅": r"查阅|速查|查找命令|查手册|当工具书|查接口|查资料手册",
    "学术工作支持": (
        r"学术工作支持|(?:写|撰写|完成|修改|排版)(?:毕业)?论文|论文(?:写作|排版|撰写)"
        r"|文献(?:管理|检索|综述)|研究方法|学术写作"
    ),
    "通识了解": r"通识|科普|兴趣阅读|兴趣了解|增长见识|开阔眼界|了解(?:一下|基本概念|背景|发展)",
}
# Keep the six existing dialogue choices until the 408 intent path is enabled.
PURPOSE_LABELS = tuple(PURPOSE_PATTERNS)
BOOK_PURPOSE_LABELS = (*PURPOSE_LABELS, *EXAM_PURPOSES)
PURPOSE_COLUMNS = ("用途", "用途标签")


def parse_book_purposes(value: str | None) -> list[str]:
    labels = {part.strip() for part in re.split(r"[；;、，,]", value or "") if part.strip()}
    if unknown := labels.difference(BOOK_PURPOSE_LABELS):
        raise ValueError(f"未知用途标签：{'、'.join(sorted(unknown))}")
    return [label for label in BOOK_PURPOSE_LABELS if label in labels]


def combine_book_purposes(left: list[str], right: list[str]) -> list[str]:
    labels = set(left).union(right)
    return [label for label in BOOK_PURPOSE_LABELS if label in labels]


def requested_book_purposes(goal: str) -> tuple[str, ...]:
    clauses = re.split(r"[，,。；;！？!?\n]|而是|但我?想", goal)
    positive = [
        clause
        for clause in clauses
        if not re.search(r"不是|并非|不(?:用|想|需要|打算|准备|考虑|为)|无需|不做", clause)
    ]
    return tuple(
        label
        for label, pattern in PURPOSE_PATTERNS.items()
        if any(re.search(pattern, clause) for clause in positive)
    )
